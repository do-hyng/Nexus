"""Full history can be switched while a task is still open. Each attempt keeps to the setting that it began with."""
from __future__ import annotations

from unittest import mock

from nexus_desktop import questions, room
from nexus_desktop.engine import Archive, edit_preferences, unseal
from nexus_desktop.tests import test_finished_answers as cases, test_meeting_flow, test_retry_identity
from nexus_terminal import planner, team
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal

REQUEST = "Make a button"


def long(mark):
    """Too long for the recovery summary, which leaves out the middle."""
    return f"{mark} {'a' * 3000} MIDDLE-{mark} {'b' * 3000} END-{mark}"


def work(provider, mark, *, refused=False):
    """What a client reports on its way: a message, a command with its output, and a command that somebody refused."""
    said, ran, output = f"SPEECH-{mark}", f"echo COMMAND-{mark}", f"OUTPUT-{mark}"
    no = "Permission to use Bash denied."
    if provider == "codex":
        items = [{"type": "agentMessage", "id": f"say-{mark}", "phase": "commentary", "text": said},
                 {"type": "commandExecution", "id": f"run-{mark}", "status": "completed", "command": ran, "exitCode": 0,
                  "aggregatedOutput": output, "commandActions": []},
                 {"type": "fileChange", "id": f"edit-{mark}", "status": "completed", "changes": [{"path": f"FILE-{mark}.txt"}]}]
        if refused:
            items.append({"type": "commandExecution", "id": f"no-{mark}", "status": "declined", "command": ran, "commandActions": []})
        return [{"method": "item/completed", "params": {"item": item}} for item in items]
    calls = [(f"run-{mark}", "Bash", {"command": ran}, {"content": output}),
             *([(f"no-{mark}", "Bash", {"command": ran}, {"content": no, "is_error": True})] if refused else [])]
    events = [{"type": "assistant", "message": {"content": [{"type": "text", "text": said}]}}]
    for ident, name, given, result in calls:
        events += [{"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ident, "name": name, "input": given}]}},
                   {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": ident, **result}]}}]
    return events


class Switched(cases.Answers):
    retry = test_retry_identity.RetryIdentity.retry

    def open(self, main, *, history):
        self.main, self.helper = main, self.other(main)
        w = self.launch(main, self.helper)
        w.save(lambda d: team.set_helper(d, "code", provider=self.helper))
        self.switch(history)
        return w

    def switch(self, on):
        self.win.save(lambda d: edit_preferences(d, history=on))

    def attempt(self, mark, *, refused=False, **ending):
        """The next attempt: the main AI and its helper both speak and run something. Every piece has a name of its own."""
        own = {"update": f"SPEECH-main-{mark}"} if self.main == "agy" else {"events": work(self.main, f"main-{mark}", refused=refused)}
        self.state(**{self.main: {**own, "handoffs": [{**cases.CODE, "task": f"TASK-{mark}"}], **ending},
                      self.helper: {"events": work(self.helper, f"helper-{mark}"), "text": f"REPORT-{mark}"}})

    def cut_short(self, mark):
        self.attempt(mark, mode="quota", text="")
        self.send(REQUEST, provider=self.main)
        self.idle()
        self.assertTrue(self.win.session.retryable)

    def details(self, mark):
        """All that the screen showed of an attempt apart from its answer."""
        own = ("SPEECH",) if self.main == "agy" else ("SPEECH", "COMMAND", "OUTPUT")
        return [f"{kind}-main-{mark}" for kind in own] + [f"{kind}-helper-{mark}" for kind in ("SPEECH", "COMMAND", "OUTPUT")] + [
            f"REPORT-{mark}"]

    def rows(self):
        """The full record exactly as it is stored."""
        journal = self.win.session.journal
        with journal.connect() as db:
            return [unseal(body) for body, in db.execute("SELECT body FROM desktop_turns WHERE sid=? ORDER BY round", (journal.sid,))
                    ] if Archive.exists(db) else []

    def check(self, text, kept=(), left_out=()):
        for piece in kept:
            self.assertIn(piece, text)
        for piece in left_out:
            self.assertNotIn(piece, text)


class RecordedFirst(Switched):
    """On when the task failed, off when a retry answered it."""

    def late_addition(self, history, next_turn):
        w = self.open("claude", history=True)
        self.cut_short("ON")
        self.switch(history)
        self.state(claude={"text": "Done"})
        incoming, failures = Journal.incoming, []
        text = long("LATE")

        def delayed(journal, close=False):
            if close and journal.state == "running" and len(failures) < 2:
                if not failures:
                    journal.enqueue(text)
                failures.append(1)
                raise ConfigError("busy")
            return incoming(journal, close)

        with mock.patch.object(Journal, "incoming", delayed), mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
            self.retry(w)
        self.assertTrue(w.session.unclosed)
        self.switch(not history)
        if next_turn:
            self.assertIn(text, self.ask("claude", cases.NEWER))
        else:
            self.assertTrue(w.session.save_again())
            self.assertIn(text, [item["text"] for item in w.session.journal.unread])
        row = self.rows()[0]
        self.assertIn("SPEECH-main-ON", repr(row))
        self.assertIn("END-LATE", repr(row))
        self.assertEqual("MIDDLE-LATE" in repr(row), history)
        w.close()
        self.wait(lambda: w.bus.closed)

    def test_a_late_private_addition_stays_short_after_a_failed_save(self):
        for history in (False, True):
            for next_turn in (False, True):
                with self.subTest(history=history, next_turn=next_turn):
                    self.late_addition(history, next_turn)

    def test_private_addition_folded_into_a_retry_keeps_only_its_excerpt(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                self.main, self.helper = "codex", "claude"
                w = self.waiting(self.main, delay=None, then={"mode": "quota", "text": ""})
                self.say(long("PUBLIC"))
                self.assertTrue(w.session.retryable)
                self.switch(False)
                self.state(codex={"text": "Wait here", "handoffs": [{**cases.CODE, "background": True}], "delay": .35,
                                  "then": {"mode": "quota", "text": "", "handoffs": []}},
                           claude={"wait_for_release": True, "text": "Report"})
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.accept)
                if w.prompt:
                    w.prompt.yes.click()
                self.wait(lambda: w.accept and (crew := w.session.crew) and crew._idle and not crew.waiters and crew.active())
                self.say(long("PRIVATE"))
                self.assertTrue(w.session.retryable)
                if restart:
                    w = self.reopen()
                    self.switch(True)
                self.assertIn(long("PRIVATE"), w.session.pending[0].request)  # delivery still needs the original
                self.state(codex={"text": "Done"})
                self.retry(w)
                self.assertIsNone(w.session.pending)
                w = self.reopen()
                row, = self.rows()
                start, public, private = planner.split_request(row["request"], row["sizes"])
                self.assertEqual((start, public), (REQUEST, long("PUBLIC")))
                self.assertEqual(row["sizes"], [len(public), len(private)])
                self.check(repr(row), ("END-PRIVATE", "Done"), ("MIDDLE-PRIVATE",))
                self.assertEqual([text for who, text in room.messages(row) if who == "User"], [start, public, private])
                self.switch(True)
                before = len(self.calls("claude"))
                self.state(claude={"handoffs": [{"recall": {"query": "MIDDLE-"}}]})
                self.ask("claude", "Find the earlier instructions")
                found, = [call["report"] for call in self.calls("claude")[before:] if call.get("recall")]
                self.check(found, ("MIDDLE-PUBLIC",), ("MIDDLE-PRIVATE",))
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_a_private_question_does_not_regain_its_choices_after_another_retry(self):
        w = self.open("agy", history=True)
        self.cut_short("ON")
        self.switch(False)
        self.state(agy={"mode": "quota", "form": [["Which style?", ["Minimal", "Bold"], False],
                                                  ["Which pages?", ["About", "Home"], True]]})
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.chat.inquiry is not None)
        if w.prompt:
            w.prompt.yes.click()
        self.reply_to_both("Bold", "")
        self.idle()
        self.assertTrue(w.session.retryable)
        w = self.reopen()
        self.switch(True)
        self.state(agy={"text": "Done"})
        self.retry(w)
        self.assertIsNone(w.session.pending)
        row, = self.rows()
        self.check(repr(row), ("Which style?", "Bold", "Which pages?", "About", "Done"), ("Minimal", "Home"))

    def survives(self, main, *, restart=False, again=False):
        w = self.open(main, history=True)
        self.cut_short("ON")
        self.switch(False)
        if restart:
            w = self.reopen()
        if again:  # one more attempt fails, and nothing of it is kept either
            self.attempt("AGAIN", mode="quota", text="")
            self.retry(w)
            self.assertTrue(w.session.retryable)
        spent = list(w.session.pending[0].spent)
        self.attempt("OFF", refused=main != "agy", text=long("ANSWER"))
        self.retry(w)
        self.assertIsNone(w.session.pending)

        w = self.reopen()
        (turn,), missing = Archive.read(w.session)
        row, = self.rows()
        self.assertFalse(missing or turn.get("short") or turn.get("stopped") or row.get("open"))
        self.check(repr(row), self.details("ON"), (
            *self.details("OFF"), *self.details("AGAIN"), "TASK-OFF", "TASK-AGAIN", "FILE-main-OFF", "FILE-helper-OFF",
            "FILE-main-AGAIN", "FILE-helper-AGAIN", "MIDDLE-ANSWER"))
        # Nothing but the summary that is there without full history as well.
        self.assertEqual(turn["answers"], Archive.turns(w.session, saved=False)[0][1]["answers"])
        self.check(turn["answers"][0]["text"], ("ANSWER ", "END-ANSWER"))
        self.assertEqual((turn["request"], turn["helpers"]), (REQUEST, spent))
        self.assertEqual(room.blocked(turn), main != "agy")
        self.assertEqual([self.shown(text) for text in (REQUEST, "SPEECH-main-ON", "END-ANSWER", "SPEECH-main-OFF")], [1, 1, 1, 0])

        self.switch(True)  # whoever works next reads it from the record
        self.state()
        self.check(self.ask(self.helper), ("END-ANSWER",), ("MIDDLE-ANSWER", *self.details("OFF")))

    def test_codex_after_a_restart(self):
        self.survives("codex", restart=True)

    def test_claude_after_another_failure(self):
        self.survives("claude", again=True)

    def test_antigravity_after_another_failure_and_a_restart(self):
        self.survives("agy", restart=True, again=True)

    def test_a_correction_and_an_earlier_answer_stay_in_order(self):
        for main in ("codex", "claude"):
            with self.subTest(main=main):
                self.main, self.helper = main, self.other(main)
                w = self.waiting(main, history=True, delay=None, then={"mode": "quota", "text": ""})
                self.say("Recorded correction")
                self.idle()
                self.assertTrue(w.session.retryable)
                self.switch(False)
                before = len(self.turns(main))
                self.state(**{main: {"text": long("FIRST"), "handoffs": [{**cases.CODE, "background": True}], "delay": .35,
                                     "then": {"text": long("LAST"), "handoffs": []}},
                              self.helper: {"text": "REPORT-OFF", "wait_for_release": True}})
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.accept)
                if w.prompt:
                    w.prompt.yes.click()
                self.wait(lambda: w.accept and (crew := w.session.crew) and crew._idle and not crew.waiters and crew.active())
                self.say(long("CORRECTION"))
                self.idle()
                self.assertIsNone(w.session.pending)

                w = self.reopen()
                row, = self.rows()
                self.assertFalse(row.get("open"))
                self.check(repr(row), left_out=("MIDDLE-", "REPORT-OFF"))
                said = [body for _, body in room.messages(Archive.read(w.session)[0][0]) if isinstance(body, str)]
                places = [[i for i, body in enumerate(said) if mark in body] for mark in (
                    cases.ANSWER, "Recorded correction", "END-FIRST", "END-CORRECTION", "END-LAST")]
                # The main AI answers the correction and then the helper's report. Each answer is there as often as it was given.
                self.assertEqual([len(found) for found in places], [1, 1, 1, 1, len(self.turns(main)) - before - 1])
                self.assertEqual(sum(places, []), sorted(sum(places, [])))
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_questions_keep_their_place_but_not_their_options(self):
        for main, last in (("codex", "Gallery"), ("claude", "About")):
            with self.subTest(main=main):
                w = self.open(main, history=True)
                self.cut_short("ON")
                self.switch(False)
                self.state(**{main: {"mode": "native_question", "text": long("ANSWER")}})
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.chat.inquiry is not None)
                if w.prompt:
                    w.prompt.yes.click()
                self.reply_to_both("Bold", "Gallery" if main == "codex" else "")
                self.idle()
                w = self.reopen()
                row, = self.rows()
                self.assertFalse(row.get("open"))
                self.check(repr(row), (*self.details("ON"), "END-ANSWER"), ("MIDDLE-ANSWER", "Keep it simple", "About this project"))
                self.assertEqual([answer["text"] for answer in row["answers"][:-1]], ["Which style?", "Which pages?"])
                said = [body for _, body in room.messages(Archive.read(w.session)[0][0]) if isinstance(body, str)]
                places = [[i for i, body in enumerate(said) if mark in body] for mark in (
                    "SPEECH-main-ON", "Which style?", "Bold", "Which pages?", last, "END-ANSWER")]
                self.assertEqual([len(found) for found in places], [1] * 6)
                self.assertEqual(sum(places, []), sorted(sum(places, [])))
                w.close()
                self.wait(lambda: w.bus.closed)

    def say(self, text):
        """A message while only the helper still works, and then the helper ends."""
        self.send(text)
        self.wait(lambda: not self.win.adding)
        (self.bin / "release").touch()
        self.wait(lambda: self.win.state == "idle")
        (self.bin / "release").unlink()

    def test_an_attempt_that_could_not_be_stored_yet(self):
        """Its record waits in memory, and full history is off by the time a retry or a new request ends the turn."""
        record = Archive.record

        def refuses(journal, row, *args, **more):
            if row.get("open"):
                raise ConfigError("database is locked")
            return record(journal, row, *args, **more)

        for again in (True, False):
            with self.subTest(retry=again):
                w = self.open("codex", history=True)
                with mock.patch.object(Archive, "record", refuses):
                    self.cut_short("ON")
                    self.assertEqual((len(w.session.unrecorded), self.rows()), (1, []))
                    self.switch(False)
                    self.attempt("OFF", text=long("ANSWER"))
                    if again:
                        self.retry(w)
                    else:
                        self.ask("codex", "Something else")
                self.wait(lambda: not w.session.unstored)
                self.reopen()
                row, = self.rows()
                self.assertFalse(row.get("open"))
                self.assertEqual(bool(row["stopped"]), not again)
                self.check(repr(row), self.details("ON"), (*self.details("OFF"), "MIDDLE-ANSWER"))
                self.win.close()
                self.wait(lambda: self.win.bus.closed)

    def test_a_failed_save_is_caught_up(self):
        record, save = Archive.record, Journal.save

        def breaks(real, due):
            def call(*args, **more):
                if not failed and due(*args):
                    failed.append(1)
                    raise ConfigError("disk I/O error")
                return real(*args, **more)
            return call

        for owner, name, real, due in (
                (Archive, "record", record, lambda journal, row, *_: not row.get("open")),
                (Journal, "save", save, lambda journal, state, *_: state == "done")):
            with self.subTest(name):
                failed = []
                w = self.open("codex", history=True)
                self.cut_short("ON")
                self.switch(False)
                self.attempt("OFF", text=long("ANSWER"))
                with mock.patch.object(owner, name, breaks(real, due)):
                    self.retry(w)
                    self.assertTrue(failed)
                    self.wait(lambda: not w.session.unstored)
                self.reopen()
                row, = self.rows()
                self.assertFalse(row.get("open"))
                self.check(repr(row), (*self.details("ON"), "END-ANSWER"), (*self.details("OFF"), "MIDDLE-ANSWER"))
                self.win.close()
                self.wait(lambda: self.win.bus.closed)


class NothingRecorded(Switched):
    """Without anything to keep from before, a retry with full history off leaves no full record."""

    def answer(self, w):
        self.attempt("OFF", text=long("ANSWER"))
        self.retry(w)
        self.assertIsNone(w.session.pending)
        w = self.reopen()
        turn, = Archive.read(w.session)[0]
        self.assertTrue(turn["short"])
        self.check(repr(turn), ("END-ANSWER",), (*self.details("OFF"), "MIDDLE-ANSWER"))

    def test_an_attempt_that_left_nothing(self):
        w = self.open("codex", history=True)
        self.state(codex={"mode": "quota", "text": ""})
        self.send(REQUEST, provider="codex")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.switch(False)
        self.answer(w)
        self.assertFalse([row for row in self.rows() if not row.get("open")])

    def test_off_from_the_start(self):
        w = self.open("claude", history=False)
        self.cut_short("LOST")
        self.answer(w)
        self.assertEqual(self.rows(), [])


class UnrecordedFirst(Switched):
    """Off when the task failed. Turning it on later must not bring back what was said and done until then."""

    def test_enabling_after_a_restart_does_not_publish_the_original_private_request(self):
        self.open("codex", history=False)
        self.state(codex={"mode": "quota", "text": ""})
        self.send(long("ORIGINAL"), provider="codex")
        self.idle()
        w = self.reopen()
        self.switch(True)
        self.state(codex={"text": long("NEW")})
        self.retry(w)
        row, = self.rows()
        self.check(repr(row), ("END-ORIGINAL", "MIDDLE-NEW"), ("MIDDLE-ORIGINAL",))

    def starts_off(self, main):
        w = self.open(main, history=False)
        self.cut_short("OFF")
        self.assertEqual(self.rows(), [])
        self.switch(True)
        self.attempt("ON", text="ANSWER-ON")
        return w

    def test_a_retry_records_only_itself(self):
        for main in cases.MAINS:
            with self.subTest(main=main):
                self.retry(self.starts_off(main))
                w = self.reopen()
                row, = self.rows()
                self.check(repr(row), (*self.details("ON"), "ANSWER-ON"), self.details("OFF"))
                self.assertEqual([self.shown(text) for text in (REQUEST, "SPEECH-main-ON", "SPEECH-main-OFF")], [1, 1, 0])
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_a_new_request_leaves_only_the_recovery_note_of_the_old_one(self):
        for main in cases.MAINS:
            with self.subTest(main=main):
                self.starts_off(main)
                self.ask(main, "Something else")
                w = self.reopen()
                old, new = self.rows()
                note = old.pop("progress")
                self.assertTrue(old["stopped"])
                self.check(repr(old), (REQUEST,), self.details("OFF"))
                # How far the main AI came is what the next AI needs. The helper's words and outputs are not part of that.
                self.check(note, ("SPEECH-main-OFF",), [piece for piece in self.details("OFF") if piece != "SPEECH-main-OFF"])
                self.check(repr(new), (*self.details("ON"), "ANSWER-ON"), self.details("OFF"))
                w.close()
                self.wait(lambda: w.bus.closed)


class Assembled(Switched):
    replies, start = test_meeting_flow.MeetingFlow.replies, test_meeting_flow.MeetingFlow.start

    def test_only_the_recorded_contributions_stay(self):
        w = self.start(agy={"mode": "quota"})
        self.send("Compare approaches")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.switch(False)
        w = self.reopen()
        self.replies(**{name: {"text": long(f"LATER-{name}") + "\nREPLY: none"} for name in cases.MAINS})
        self.retry(w)
        self.assertIsNone(w.session.pending)
        w = self.reopen()
        row, = self.rows()
        self.assertFalse(row.get("open"))
        # Claude gives the final answer. What the three said to each other before it belongs to the attempt without full history.
        self.check(repr(row), ("answer-codex", "answer-claude", "END-LATER-claude"), ("MIDDLE-", "LATER-codex", "LATER-agy"))
        self.assertEqual(row["answers"], Archive.turns(w.session, saved=False)[0][1]["answers"])


class LastWords(Switched):
    """An AI can end with a message on its way instead of an answer. The window counts it, whatever full history may keep."""

    def ends(self, main, recorded, **said):
        w = self.open(main, history=recorded)
        if recorded:
            self.cut_short("ON")
            self.switch(False)
        with mock.patch.object(w.chat, "unanswered_marker", wraps=w.chat.unanswered_marker) as silent:
            if said:
                self.state(**{main: said})
            else:
                self.attempt("OFF", text="")
            if recorded:
                self.retry(w)
            else:
                self.ask(main, REQUEST)
        self.assertIsNone(w.session.pending)
        w = self.reopen()
        return silent.called, Archive.read(w.session)[0][0], Archive.turns(w.session, saved=False)[0][1]

    def test_they_are_no_silent_end(self):
        for main in cases.MAINS:
            for recorded in (False, True):
                with self.subTest(main=main, recorded=recorded):
                    silent, turn, short = self.ends(main, recorded)
                    self.assertFalse(silent)
                    self.assertFalse(questions.unanswered(turn))
                    self.assertEqual(turn["answers"], short["answers"])
                    self.check(repr(turn), ("SPEECH-main-OFF",), [piece for piece in self.details("OFF") if piece != "SPEECH-main-OFF"])
                    self.assertEqual("SPEECH-helper-ON" in repr(turn), recorded)
                    self.win.close()
                    self.wait(lambda: self.win.bus.closed)

    def test_silence_is_still_named(self):
        for recorded in (False, True):  # what the recorded attempt said is no answer either
            with self.subTest(recorded=recorded):
                silent, turn, _ = self.ends("codex", recorded, text="")
                self.assertTrue(silent)
                self.assertTrue(questions.unanswered(turn))
                self.win.close()
                self.wait(lambda: self.win.bus.closed)
