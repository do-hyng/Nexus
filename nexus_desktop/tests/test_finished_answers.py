"""An answer that was complete stays, and what the user says after it reaches the next AI once and in order."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import sys
import threading
import time
import unittest
from unittest import mock

from nexus_desktop import engine, handover, room
from nexus_desktop.engine import Archive, DesktopSession, edit_preferences
from nexus_desktop.tests.test_delivery import CODE, Chat
from nexus_desktop.widgets import TextView
from nexus_terminal import team, workers
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, Superseded, writing
from nexus_terminal.transport import Clock, Interrupted

MAINS = ("codex", "claude", "agy")
ANSWER, DRAFT, REPORT = "ANSWER-932", "DRAFT-118", "REPORT-4417"
WHOLE = "Complete answers it had given before that"
FIRST, SECOND, NEWER = "Set the color to RED-209", "Make the corners ROUND-77", "Ignore red. Use BLUE-531 only"


class Answers(Chat):
    def other(self, main):
        return "claude" if main == "codex" else "codex"

    def shown(self, text):
        """In the conversation, or below it while it still waits for the AI."""
        return sum(v.toPlainText().count(text) for v in self.win.chat.findChildren(TextView))

    def recorded(self, text):
        """How often it is part of the conversation. The summary for the next AI does not count."""
        return sum(repr((t["request"], t.get("added"), t["events"], [a.get("text") for a in t["answers"]])).count(text)
                   for t in Archive.read(self.win.session)[0])

    def begin(self, *, history=True):
        w = self.launch(*MAINS)
        w.save(lambda d: edit_preferences(d, history=history))
        return w

    def reopen(self):
        sid = self.win.active_id
        self.win.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        return w

    def ask(self, who, text="What happened?"):
        self.send(text, provider=who)
        self.idle()
        return self.turns(who)[-1]["prompt"]

    def waiting(self, main, *, delay=12, history=True, **extra):
        """The main AI has answered. Only its helper is still at work."""
        helper = self.other(main)
        wait = {"wait_for_release": True} if delay is None else {"delay": delay}
        self.state(**{main: {"text": ANSWER, "handoffs": [{**CODE, "background": True}], "delay": .35, **extra},
                      helper: {"text": REPORT, **wait}})
        w = self.begin(history=history)
        w.save(lambda d: team.set_helper(d, "code", provider=helper))
        self.send("Make a button", provider=main)
        self.wait(lambda: w.accept and (crew := w.session.crew) and crew._idle and not crew.waiters and crew.active())
        until = time.monotonic() + .4
        self.wait(lambda: time.monotonic() > until)
        return w


class RecoveryBoundaries(Answers):
    def test_a_correction_keeps_its_place_through_a_failed_followup_and_restart(self):
        w = self.waiting("codex", history=False, delay=None, then={"mode": "quota", "text": ""})
        self.send(SECOND)
        self.wait(lambda: not w.adding)
        (self.bin / "release").touch()
        self.idle()
        (self.bin / "release").unlink()
        self.assertTrue(w.session.retryable)
        self.state(codex={"text": NEWER})
        w = self.reopen()
        row = Archive.read(w.session)[0][-1]
        words = [body for _, body in room.messages(row) if body in (ANSWER, SECOND)]
        self.assertEqual(words, [ANSWER, SECOND])
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            w.prompt.yes.click()
        self.idle()
        text = self.ask("claude")
        self.assertEqual([text.count(t) for t in (ANSWER, SECOND, NEWER)], [1, 1, 1])
        self.assertLess(text.index(ANSWER), text.index(SECOND))
        self.assertLess(text.index(SECOND), text.index(NEWER))

    def test_a_long_answer_before_a_stopped_correction_is_not_repeated_as_progress(self):
        first = "password=ExampleOnly812\n" + "A" * 2600 + " END-984"
        w = self.waiting("claude", history=False, text=first, delay=None,
                         then={"update": DRAFT, "text": "never", "delay": 12})
        self.send(SECOND)
        self.wait(lambda: not w.adding)
        (self.bin / "release").touch()
        self.wait(lambda: self.shown(DRAFT))
        w.stop()
        self.idle()
        self.state()
        self.reopen()
        self.assertEqual(self.shown("ExampleOnly812"), 0)
        text = self.ask("codex")
        self.assertEqual(text.count("END-984"), 1)
        self.assertLess(text.index("END-984"), text.index(SECOND))
        self.assertEqual(text.count(DRAFT), 1)

    def test_a_full_answer_before_a_correction_is_not_capped_by_the_short_recovery_note(self):
        for main in MAINS:
            for length in (2400, 2401, 5000):
                with self.subTest(main=main, length=length):
                    marker = "Already applied. Do not repeat."
                    first = ("A" * 1211 + marker).ljust(length, "B")
                    events = [(0, main, first), (0, room.COMPLETE, {"messages": 1}), (0, "", SECOND), (0, main, DRAFT)]
                    turn = dict(request=FIRST, provider=main, stopped=True, events=events, by_user=True)
                    turn["progress"] = handover.progress(turn, 2400)
                    text = handover.recap([turn], 1, numbers=[1], search=True, request="Was this applied?")
                    self.assertEqual(text.count(first), 1, len(text))
                    self.assertLess(text.index(marker), text.index(SECOND))

    def test_short_history_places_the_completed_answer_before_the_correction(self):
        after_report = "Checked the report REPORT-827"
        expected = (ANSWER, SECOND, NEWER, after_report)
        for main in MAINS:
            with self.subTest(main=main):
                before = len(self.turns(main))
                w = self.waiting(main, history=False, delay=None,
                                 then={"text": NEWER, "then": {"text": after_report}})
                self.send(SECOND)
                # The correction and report can travel together. Make them separate prompts
                # here so each real answer has its own marker, regardless of machine speed.
                self.wait(lambda: any(SECOND in t["prompt"] for t in self.turns(main)[before:]))
                (self.bin / "release").touch()
                self.idle()
                (self.bin / "release").unlink()
                prompts = [t["prompt"] for t in self.turns(main)[before:]]
                self.assertEqual(len(prompts), 3)
                self.assertIn(SECOND, prompts[1])
                self.assertIn(REPORT, prompts[2])
                self.state()
                w = self.reopen()
                row = Archive.read(w.session)[0][-1]
                self.assertTrue(row["short"])
                for text in ("\n".join(body for _, body in room.messages(row) if body), self.ask(self.other(main))):
                    for value in expected:
                        self.assertEqual(text.count(value), 1, text)
                    positions = [text.index(value) for value in expected]
                    self.assertEqual(positions, sorted(positions), text)
                w.close()

    def test_a_refused_writer_keeps_the_previous_retry_and_returns_the_new_draft(self):
        for main in MAINS:
            with self.subTest(main=main):
                self.state(**{main: {"mode": "quota"}})
                w = self.begin()
                self.ask(main, FIRST)
                self.assertTrue(w.session.retryable)
                before = len(self.turns(main))
                self.state()
                with writing(w.session.cwd):
                    self.send(SECOND, provider=main)
                    self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), SECOND)
                self.assertEqual(len(self.turns(main)), before)
                self.assertTrue(w.session.retryable)
                w.composer.editor.clear()
                w = self.reopen()
                self.assertTrue(w.session.retryable)
                self.assertEqual(w.session.pending[0].request, FIRST)
                self.assertEqual(w.session.journal.rounds, 0)
                w.close()


class InterruptedAnswer(Answers):
    def test_stop_keeps_the_last_delta_once_for_the_window_and_the_next_ai(self):
        words = "    " + DRAFT + " password=Example789\n계속 쓰는 중 abc"
        for main in MAINS:
            with self.subTest(main=main):
                self.state(**{main: {"mode": "await_interrupt", "partial": "<title>Notes</title>\n" + words}})
                w = self.begin()
                self.send(FIRST, provider=main)
                self.wait(lambda: w.chat.draft_panel)
                w.stop()
                self.idle()
                self.assertTrue(any(c.get("cancelled") == main for c in self.calls(main)))
                self.assertEqual((self.shown(DRAFT), self.shown("Example789")), (1, 0))
                self.assertIsNone(w.chat.draft_panel)
                self.state()
                w = self.reopen()
                self.assertEqual((self.shown(DRAFT), self.shown("Example789"), self.recorded(DRAFT)), (1, 0, 1))
                row = Archive.read(w.session)[0][-1]
                self.assertEqual([t for _, who, t in row["events"] if who == main], [words])
                self.assertFalse(any(link.get("untitled") for link in w.session.journal.links.values()))
                self.assertNotIn("Example789", room.recall({"turn": 1}, [(1, row)]))
                prompt = self.ask(self.other(main))
                self.assertEqual(prompt.count(DRAFT), 1, prompt)
                self.assertIn("Last progress:\n" + words, prompt)
                self.assertNotIn(WHOLE, prompt)
                w.close()

    def test_interruption_while_naming_the_chat_has_no_answer_yet(self):
        for main in MAINS:
            with self.subTest(main=main):
                self.state(**{main: {"mode": "noend", "partial": "<title>" + DRAFT}})
                w = self.begin()
                self.send(FIRST, provider=main)
                self.idle()
                self.assertEqual((self.shown(DRAFT), self.recorded(DRAFT)), (0, 0))
                w.close()

    def test_limit_without_history_and_disconnect_before_retry(self):
        for main in MAINS:
            for mode in ("quota", "noend"):
                with self.subTest(main=main, mode=mode):
                    self.state(**{main: {"mode": mode, "partial": DRAFT, "text": ""}})
                    w = self.begin(history=mode != "quota")
                    self.send(FIRST, provider=main)
                    self.idle()
                    self.assertTrue(w.session.retryable)
                    self.assertEqual(self.shown(DRAFT), 1)
                    self.state(**{main: {"text": ANSWER}})
                    w = self.reopen()
                    if mode == "quota":
                        self.assertIn("Last progress:\n" + DRAFT, self.ask(self.other(main)))
                    else:
                        self.assertEqual(self.shown(DRAFT), 1)
                        w.chat.retry()
                        self.wait(lambda: w.prompt is not None or w.state == "idle")
                        if w.prompt:
                            w.prompt.yes.click()
                        self.idle()
                        self.assertNotIn(DRAFT, self.turns(main)[-1]["prompt"])
                        self.assertEqual((self.shown(DRAFT), self.shown(ANSWER)), (1, 1))
                        self.assertNotIn(DRAFT, self.ask(self.other(main)))
                    w.close()

    def test_an_addition_replaces_only_the_codex_draft(self):
        first = DRAFT + " so far"
        for main in MAINS:
            with self.subTest(main=main):
                case = {"mode": "slow_steer", "taken": True, "replacement": NEWER} if main == "codex" else {
                    "mode": "await_interrupt" if main == "agy" else "queued", "delay": 15}
                self.state(**{main: {**case, "partial": first}})
                w = self.begin()
                self.send(FIRST, provider=main)
                self.wait(lambda: w.chat.draft_panel)
                place = w.thread_body.indexOf(w.chat.draft_panel)
                self.send(SECOND)
                self.wait(lambda: w.received and not w.adding)
                if main == "codex":
                    self.wait(lambda: w.chat.draft_panel and "Ignore red" in w.chat.draft_panel.view.toPlainText())
                w.stop()
                self.idle()
                if main != "codex":
                    view = w.thread_body.itemAt(place).widget().findChild(TextView)
                    self.assertTrue(view.isVisible())
                    self.assertEqual(view.toPlainText(), first)
                self.state()
                w = self.reopen()
                expected = NEWER if main == "codex" else first
                self.assertEqual(self.shown(expected), 1)
                if main == "codex":
                    self.assertEqual(self.shown(DRAFT), 0)
                else:
                    events = [t for _, who, t in Archive.read(w.session)[0][-1]["events"] if who in ("", main)]
                    self.assertEqual(events, [first, SECOND])
                prompt = self.ask(main, "Carry on")
                self.assertNotIn(expected, prompt)
                self.assertEqual(prompt.count(SECOND), int(main != "codex"))
                w.close()

    def test_stop_after_steer_before_codex_starts_the_replacement(self):
        first = DRAFT + " so far"
        self.state(codex={"mode": "slow_steer", "taken": True, "partial": first})
        w = self.begin()
        self.send(FIRST)
        self.wait(lambda: w.chat.draft_panel)
        time.sleep(.15)  # Let the next delta through the display throttle.
        self.send(SECOND)
        self.wait(lambda: w.received and not w.adding and w.chat.draft_panel and
                  w.chat.draft_panel.view.toPlainText().endswith("and more"))
        self.assertEqual(w.chat.draft_panel.view.toPlainText(), first + " and more")
        w.stop()
        self.idle()
        self.assertEqual((self.shown(DRAFT), self.recorded(DRAFT)), (1, 1))
        self.assertIn("Last progress:\n" + first + " and more", self.ask("claude"))

    def test_a_published_update_survives_a_disconnect_just_once(self):
        for main in MAINS:
            with self.subTest(main=main):
                # ACP already streams the update before the tool call.
                self.state(**{main: {"mode": "noend", "update": DRAFT, "partial": DRAFT if main != "agy" else ""}})
                w = self.begin()
                self.send(FIRST, provider=main)
                self.idle()
                self.assertEqual((self.shown(DRAFT), self.recorded(DRAFT)), (1, 1))
                self.assertEqual(self.ask(self.other(main)).count(DRAFT), 1)
                w.close()

    def test_a_helpers_interrupted_answer_is_never_the_mains_progress(self):
        for helper in MAINS:
            with self.subTest(helper=helper):
                main = self.other(helper)
                self.state(**{main: {"handoffs": [CODE], "text": ANSWER}, helper: {"mode": "noend", "partial": DRAFT}})
                w = self.begin()
                w.save(lambda d: team.set_helper(d, "code", provider=helper))
                self.send(FIRST, provider=main)
                self.idle()
                self.assertTrue(self.turns(helper))
                self.assertEqual((self.shown(DRAFT), self.recorded(DRAFT)), (0, 0))
                w.close()

    def test_a_question_replaces_its_streamed_text(self):
        for main in ("codex", "claude"):
            with self.subTest(main=main):
                self.state(**{main: {"mode": "native_question", "partial": DRAFT}})
                w = self.begin()
                self.send(FIRST, provider=main)
                self.wait(lambda: w.chat.inquiry)
                w.stop()
                self.idle()
                self.assertEqual((self.shown(DRAFT), self.recorded(DRAFT)), (0, 0))
                w.close()

    def test_stop_as_the_completed_answer_arrives(self):
        turn = workers.Worker.turn
        for main in MAINS:
            with self.subTest(main=main):
                self.state(**{main: {"partial": ANSWER, "text": "" if main == "agy" else ANSWER}})
                w = self.begin()
                here, go = threading.Event(), threading.Event()

                def complete(*args):
                    turn(*args)
                    here.set()
                    go.wait(60)

                with mock.patch.object(workers.Worker, "turn", complete):
                    try:
                        self.send(FIRST, provider=main)
                        self.wait(here.is_set)
                        w.stop()
                    finally:
                        go.set()
                    self.idle()
                self.assertEqual((self.shown(ANSWER), self.recorded(ANSWER)), (1, 1))
                self.state()
                prompt = self.ask(self.other(main))
                self.assertEqual(prompt.count(ANSWER), 1)
                self.assertIn(WHOLE, prompt)
                w.close()


class WhileAHelperWorks(Answers):
    def test_claude_answers_before_its_own_background_agents_finish(self):
        for history in (True, False):
            for stop in (False, True):
                with self.subTest(history=history, stop=stop):
                    self.state(claude={"background": 2, "endless": stop, "text": ANSWER, "plain_end": not history})
                    w = self.begin(history=history)
                    self.send("Check both parts", provider="claude")
                    if stop:
                        self.wait(lambda: any(e[1] == handover.COMPLETE for e in w.session.chat_events))
                        w.stop()
                    self.idle()
                    replies = [ANSWER] if stop else [ANSWER, "task-0 완료", "task-1 완료"]
                    self.assertEqual([self.shown(t) for t in replies], [1] * len(replies))
                    self.state()
                    w = self.reopen()
                    self.assertEqual([self.shown(t) for t in replies], [1] * len(replies))
                    prompt = self.ask("agy")
                    self.assertEqual([prompt.count(t) for t in replies], [1] * len(replies), prompt)
                    self.assertEqual(sorted(replies, key=prompt.index), replies)
                    w.close()

    def test_waiting_for_a_second_helper_does_not_turn_progress_into_an_answer(self):
        w = self.waiting("claude", background=1, update=DRAFT)
        w.stop()
        self.idle()
        self.state()
        self.reopen()
        prompt = self.ask("codex")
        self.assertEqual(prompt.count(ANSWER), 1, prompt)
        self.assertEqual(prompt.count("task-0 완료"), 1, prompt)
        self.assertIn("Last progress:\n" + DRAFT, prompt)

    def stopped(self, main, *, history, plain=False):
        with self.subTest(main=main, history=history, plain=plain):
            w = self.waiting(main, history=history, plain_end=plain)
            self.assertEqual(self.shown(ANSWER), 1)
            w.stop()
            self.idle()
            self.assertEqual((w.session.pending, w.session.retryable, self.shown(ANSWER)), (None, False, 1))
            self.state()
            w = self.reopen()
            if history:
                self.assertEqual((self.shown(ANSWER), self.recorded(ANSWER)), (1, 1))
            prompt = self.ask(self.other(main))
            self.assertEqual(prompt.count(ANSWER), 1, prompt)
            self.assertIn(WHOLE, prompt)  # it is no note on the way
            w.close()

    def test_stopped_answers_keep_literals_only_for_the_next_main(self):
        for main in MAINS:
            with self.subTest(main):
                answer = 'private String password = "Synthetic123";'
                note = 'Checking password=Example789'
                w = self.waiting(main, text="\x1b[31m" + answer + "\x1b[0m", update=note)
                kept = Archive.attempt(w.session)
                self.assertEqual(self.shown("Synthetic123") + self.shown("Example789"), 0)
                w.stop()
                self.idle()
                self.state()
                w = self.reopen()
                self.assertEqual(self.shown("Synthetic123") + self.shown("Example789"), 0)
                turn = Archive.read(w.session)[0][-1]
                recall = room.recall({"turn": 1}, [(1, turn)])
                prompt = self.ask(self.other(main), "Save the code")
                for raw in (answer, note):
                    self.assertIn(raw, [body for _, who, body in kept["events"] if who == main])
                    self.assertNotIn(raw, recall)
                    self.assertEqual(prompt.count(raw), 1, prompt)
                self.assertIn(answer, kept["progress"])
                self.assertNotIn("Synthetic123", handover.snapshot("", {1: turn}, {"request": "Continue"}))
                self.assertIn("<secret>", recall)
                w.close()

    def test_short_record_masks_an_earlier_answer_only_on_display(self):
        first = "First part password=Example555"
        w = self.waiting("codex", text=first, history=False, delay=2, then={"text": "Done", "handoffs": []})
        self.idle()
        self.assertIn(first, w.session.history[-1][1])
        self.assertFalse(self.shown("Example555"))
        self.state()
        w = self.reopen()
        self.assertFalse(self.shown("Example555"))
        self.assertEqual(self.shown("First part"), 1)
        self.assertEqual(self.ask("claude").count(first), 1)
        w.close()

    def test_a_stop_keeps_the_answer(self):
        for main in MAINS:
            self.stopped(main, history=True)

    def test_a_stop_keeps_the_answer_without_a_full_record(self):
        for main in MAINS:
            self.stopped(main, history=False)

    def test_a_stop_keeps_an_answer_without_a_sign_that_it_is_the_last(self):
        for main in ("codex", "claude"):
            self.stopped(main, history=True, plain=True)

    def test_the_turn_ends_without_a_second_copy(self):
        for main in MAINS:
            for plain in (False, True) if main != "agy" else (False,):
                with self.subTest(main=main, plain=plain):
                    w = self.waiting(main, delay=2, plain_end=plain, then={"text": "SECOND-555", "handoffs": []})
                    self.idle()
                    self.assertIsNone(w.session.pending)
                    self.assertEqual([self.shown(t) for t in (ANSWER, "SECOND-555")], [1, 1])
                    w = self.reopen()
                    self.assertEqual([self.shown(t) for t in (ANSWER, "SECOND-555")], [1, 1])
                    self.assertEqual([self.recorded(t) for t in (ANSWER, "SECOND-555")], [1, 1])
                    self.state()
                    prompt = self.ask(self.other(main))
                    self.assertEqual([prompt.count(t) for t in (ANSWER, "SECOND-555")], [1, 1], prompt)
                    w.close()

    def test_an_answer_survives_nexus_being_cut_off(self):
        """The store is read as another start would find it while the turn is still open."""
        for main in MAINS:
            with self.subTest(main):
                w = self.waiting(main)
                kept = Archive.attempt(w.session)
                self.assertEqual(repr(kept.get("events")).count(ANSWER), 1)
                self.assertEqual(kept["progress"].count(ANSWER), 1)
                self.assertIn(WHOLE, kept["progress"])
                w.stop()
                self.idle()
                w.close()


    def test_a_stop_before_the_window_drew_the_answer(self):
        """The engine has it on record, and the user stops before the window has read that event."""
        for main in MAINS:
            for plain in (False, True) if main != "agy" else (False,):
                with self.subTest(main=main, plain=plain):
                    helper = self.other(main)
                    self.state(**{main: {"text": ANSWER, "handoffs": [{**CODE, "background": True}], "delay": .35, "plain_end": plain},
                                  helper: {"text": REPORT, "delay": 12}})
                    w = self.begin()
                    w.save(lambda d, h=helper: team.set_helper(d, "code", provider=h))
                    here, go, said, answered = threading.Event(), threading.Event(), w.session.public_message, w.session.answered
                    self.addCleanup(go.set)

                    def held(call, here=here, go=go):
                        def first(provider, text):
                            if ANSWER in text:
                                here.set()
                                go.wait(60)
                            return call(provider, text)
                        return first

                    with mock.patch.object(w.session.pool, "on_message", held(said)), \
                            mock.patch.object(w.session.pool, "on_answer", held(answered)):
                        self.send("Make a button", provider=main)
                        self.wait(here.is_set)
                        go.set()
                        end = time.monotonic() + 12
                        while not any(e[1] == handover.COMPLETE for e in w.session.chat_events) and time.monotonic() < end:
                            time.sleep(.01)  # the window reads nothing meanwhile
                        self.assertEqual(self.shown(ANSWER), 0)
                        w.stop()
                        self.idle()
                    self.assertEqual((self.shown(ANSWER), self.recorded(ANSWER)), (1, 1))
                    self.state()
                    w.close()


class MoreWork(Answers):
    def two_prompts(self, main, *, history=True, **second):
        self.state(**{main: {"mode": "queued", "text": ANSWER, "wait_for_release": main != "codex",
                             "then": {"wait_for_release": False, "text": REPORT, **second}}})
        w = self.begin(history=history)
        before = len(self.turns(main))
        if main == "codex":
            # Before the first answer Codex would steer the current prompt instead.
            incoming, late = Journal.incoming, []

            def once(journal, close=False):
                if close and not late:
                    late.append(1)
                    journal.enqueue(SECOND)
                return incoming(journal, close)

            with mock.patch.object(Journal, "incoming", once):
                self.send(FIRST, provider=main)
                self.idle()
        else:
            self.send(FIRST, provider=main)
            self.wait(lambda: w.accept and len(self.turns(main)) > before)
            self.send(SECOND)
            self.wait(lambda: not w.adding)
            (self.bin / "release").touch()
            self.idle()
            (self.bin / "release").unlink()
        self.assertEqual(len(self.turns(main)), before + 2)
        return w

    def test_progress_between_answers_does_not_double_the_first_one(self):
        for main in MAINS:
            with self.subTest(main):
                self.two_prompts(main, update=DRAFT)
                for count in (self.shown, self.recorded):
                    self.assertEqual([count(t) for t in (ANSWER, DRAFT, REPORT)], [1, 1, 1])
                self.state()
                w = self.reopen()
                self.assertEqual([self.shown(t) for t in (ANSWER, DRAFT, REPORT)], [1, 1, 1])
                prompt = self.ask(self.other(main))
                self.assertEqual([prompt.count(t) for t in (ANSWER, REPORT)], [1, 1], prompt)
                self.assertLess(prompt.index(ANSWER), prompt.index(REPORT))
                w.close()

    def test_identical_results_without_a_second_assistant_block(self):
        self.two_prompts("claude", text=ANSWER, plain_end=True)
        self.assertEqual((self.shown(ANSWER), self.recorded(ANSWER)), (2, 2))
        self.state()
        self.reopen()
        self.assertEqual(self.ask("codex").count(ANSWER), 2)

    def retry_and_switch(self, main):
        self.state(**{main: {"text": REPORT}})
        w = self.reopen()
        self.assertTrue(w.session.retryable)
        self.assertEqual(self.shown(ANSWER), 1)
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            w.prompt.yes.click()
        self.idle()
        self.assertFalse(w.session.retryable)
        prompt = self.ask(self.other(main))
        self.assertEqual([prompt.count(t) for t in (ANSWER, REPORT)], [1, 1], prompt)
        self.assertLess(prompt.index(ANSWER), prompt.index(REPORT))
        self.assertNotIn(DRAFT, prompt)
        w.close()

    def test_limit_on_the_next_prompt_keeps_the_finished_answer_through_retry(self):
        for main in MAINS:
            for history in (True, False):
                with self.subTest(main=main, history=history):
                    w = self.two_prompts(main, history=history, mode="quota", text="")
                    self.assertTrue(w.session.retryable)
                    self.assertEqual(self.shown(ANSWER), 1)
                    self.retry_and_switch(main)

    def test_close_while_waiting_keeps_the_complete_answer_without_retry(self):
        for enable in (False, True):
            with self.subTest(enable_history=enable):
                self.state(claude={"background": 1, "endless": True, "update": DRAFT, "text": ANSWER})
                w = self.begin(history=False)
                self.send(FIRST, provider="claude")
                self.wait(lambda: self.shown(ANSWER) and any(e[1] == handover.COMPLETE for e in w.session.chat_events))
                sid = w.active_id
                w.close()
                self.wait(lambda: w.bus.closed)
                self.state()
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertFalse(w.session.retryable)
                self.assertEqual(self.shown(ANSWER), 1)
                if enable:
                    w.save(lambda d: edit_preferences(d, history=True))
                self.assertEqual(self.ask("codex").count(ANSWER), 1)
                w.close()

    def test_a_stop_during_the_next_part_keeps_the_answer_and_not_the_draft_as_one(self):
        """The first answer is there, then a message of the user is worked on, and that part is stopped halfway."""
        for main in MAINS:
            for history in (True, False):
                with self.subTest(main=main, history=history):
                    self.state(**{main: {"text": ANSWER, "delay": 1, "then": {"text": "never", "update": DRAFT, "delay": 9}}})
                    w = self.begin(history=history)
                    incoming, late = Journal.incoming, []

                    def once(journal, close=False, incoming=incoming, late=late):
                        if close and not late:
                            late.append(1)
                            journal.enqueue(FIRST)
                        return incoming(journal, close)

                    before = len(self.turns(main))
                    with mock.patch.object(Journal, "incoming", once):
                        self.send("Make a button", provider=main)
                        self.wait(lambda: w.accept and len(self.turns(main)) == before + 2 and self.shown(DRAFT))
                        until = time.monotonic() + .5
                        self.wait(lambda: time.monotonic() > until)
                        w.stop()
                        self.idle()
                    self.assertFalse(w.session.retryable)
                    self.assertEqual(self.shown(ANSWER), 1)
                    self.state()
                    w = self.reopen()
                    prompt = self.ask(self.other(main))
                    self.assertEqual([prompt.count(t) for t in (ANSWER, FIRST, DRAFT)], [1, 1, 1], prompt)
                    heading = WHOLE
                    if history:
                        turn = Archive.read(w.session)[0][-2]
                        order = [body for _, body in room.messages(turn) if body in (ANSWER, FIRST)]
                        self.assertEqual(order, sorted((ANSWER, FIRST), key=prompt.index))
                        if order[0] == ANSWER:
                            heading = room.LABELS[main] + " answered: "
                    whole = prompt.partition(heading)[2].partition("Last progress")[0]
                    self.assertIn(ANSWER, whole)
                    self.assertNotIn(DRAFT, whole)
                    w.close()

    def test_a_newer_record_elsewhere_is_not_answered_over(self):
        for main in MAINS:
            with self.subTest(main):
                self.state(**{main: {"text": ANSWER, "delay": 1, "plain_end": True}})
                w = self.begin()
                incoming, save, late = Journal.incoming, Journal.save, []

                def once(journal, close=False, incoming=incoming, late=late):
                    if close and not late:
                        late.append(1)
                        journal.enqueue(FIRST)
                    return incoming(journal, close)

                def newer(journal, state, history, pending, options, save=save, late=late, **more):
                    if late and state == "running":
                        raise Superseded("newer")
                    return save(journal, state, history, pending, options, **more)

                with mock.patch.object(Journal, "incoming", once), mock.patch.object(Journal, "save", newer), \
                        mock.patch.object(DesktopSession, "record_turns", autospec=True) as recorded:
                    self.send("Make a button", provider=main)
                    self.idle()
                self.assertFalse([c for c in recorded.call_args_list if len(c.args) > 1 and c.args[1].get("open")])
                self.assertFalse(w.session.retryable)
                w.close()

    def test_a_long_list_of_answers_is_shortened_and_none_is_left_out(self):
        events = []
        for n in range(12):
            events += [(0, "codex", f"A{n:02d} " + "word " * 400), (0, handover.COMPLETE, {"messages": 1})]
        events += [(0, "codex", f"note {n}") for n in range(5)]
        text = handover.progress({"stopped": True, "events": events}, 2_400)
        self.assertTrue(all(f"A{n:02d}" in text for n in range(12)))
        self.assertEqual([f"note {n}" in text for n in range(5)], [False, False, True, True, True])
        self.assertLess(len(text), 4_000)
        # A damaged or foreign mark never breaks the hand-over.
        for mark in ({}, None, {"messages": 0}, {"messages": 99}, {"messages": "x"}):
            self.assertIn("A00", handover.progress({"stopped": True, "events": [*events[:1], (0, handover.COMPLETE, mark)]}))

    def test_an_ordinary_answer_costs_no_extra_save(self):
        for main in MAINS:
            with self.subTest(main):
                self.state(**{main: {"text": ANSWER}})
                w = self.begin()
                with mock.patch.object(DesktopSession, "answered", autospec=True) as answered:
                    self.assertEqual(self.ask(main, "Hello").count("Hello"), 1)
                    self.assertEqual(self.ask(main, "Again"), "Again")
                answered.assert_not_called()
                w.close()


class AfterTheAnswer(Answers):
    """The inbox cannot be closed at the end of the answer, and it still holds what the user sent meanwhile."""

    def left_over(self, main, texts, *, saves=0, wait=60):
        """``saves``: how many attempts to read it fail."""
        self.state(**{main: {"text": ANSWER, "delay": .4}})
        w = self.begin()
        at, go, failed, incoming = threading.Event(), threading.Event(), [], Journal.incoming
        self.addCleanup(go.set)
        self.locked = lambda: len(failed) <= saves

        def close(journal, close=False):
            if close and not at.is_set():
                at.set()
                go.wait(wait)
            if close and self.locked():
                failed.append(1)
                with closing(sqlite3.connect(journal.db, timeout=1, isolation_level=None)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    return incoming(journal, close)
            return incoming(journal, close)

        patched = mock.patch.object(Journal, "incoming", close)
        patched.start()
        self.unpatch = patched.stop
        self.addCleanup(mock.patch.stopall)
        self.send("Make a button", provider=main)
        self.wait(lambda: w.accept and at.is_set())
        for text in texts:
            self.send(text)
            self.wait(lambda: not w.adding)
        go.set()
        self.idle()
        self.assertEqual(self.shown(ANSWER), 1)
        return w

    def inbox(self):
        with self.win.session.journal.connect() as db:
            return db.execute("SELECT count(*) FROM inbox WHERE sid=?", (self.win.session.journal.sid,)).fetchone()[0]

    def heard(self):
        """Everything that went to an AI, one entry for each time."""
        said = [c.get("prompt") or c.get("addition") or "" for c in self.calls()]
        return [m for row in said for _, m in sorted((row.index(m), m) for m in (FIRST, SECOND, NEWER) for _ in range(row.count(m)))]

    def in_order(self, main, who, texts, *, reopen):
        for file in (self.bin / "calls").glob("*.json"):
            file.unlink()
        with self.subTest(main=main, who=who, texts=len(texts), reopen=reopen):
            w = self.left_over(main, texts)
            self.unpatch()
            if reopen:
                w = self.reopen()
                for text in texts:
                    self.assertEqual(self.shown(text), 1)  # before anything new is sent
            self.state(**{who: {"text": "Second answer", "delay": .5}})
            prompt = self.ask(who, NEWER)
            self.assertEqual(self.heard(), [*texts, NEWER])
            self.assertTrue(prompt.endswith(NEWER))
            self.assertEqual(self.inbox(), 0)
            self.assertEqual(self.ask(who, "Again"), "Again")
            w = self.reopen()
            self.assertEqual([self.recorded(t) for t in (*texts, NEWER)], [1] * (len(texts) + 1))
            third = next(p for p in MAINS if p not in (main, who))
            text = self.ask(third)  # one who knows nothing yet hears it once, and in this order as well
            self.assertEqual([text.count(t) for t in (*texts, NEWER)], [1] * (len(texts) + 1), text)
            w.close()

    def test_the_same_ai_hears_the_older_words_first(self):
        for main in MAINS:
            self.in_order(main, main, [FIRST], reopen=False)

    def test_another_ai_hears_the_older_words_first(self):
        self.in_order("claude", "codex", [FIRST, SECOND], reopen=False)
        self.in_order("agy", "claude", [FIRST], reopen=False)

    def test_the_same_ai_hears_them_after_a_restart(self):
        self.in_order("codex", "codex", [FIRST, SECOND], reopen=True)
        self.in_order("agy", "agy", [FIRST], reopen=True)

    def test_another_ai_hears_them_after_a_restart(self):
        self.in_order("claude", "agy", [FIRST, SECOND], reopen=True)
        self.in_order("codex", "claude", [FIRST], reopen=True)

    def test_nothing_goes_out_while_the_older_words_cannot_be_read(self):
        """The store stays locked: the new request waits, behind the message that came before it."""
        for main, who in (("codex", "codex"), ("claude", "codex")):
            for file in (self.bin / "calls").glob("*.json"):
                file.unlink()
            with self.subTest(main=main, who=who), mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
                w = self.left_over(main, [FIRST], saves=99)
                before = len(self.turns(who))
                self.state()
                self.send(NEWER, provider=who)
                self.idle()
                self.assertEqual(len(self.turns(who)), before)
                self.assertTrue(w.session.unstored)
                self.assertTrue(w.notice_label.text())
                self.locked = lambda: False
                self.assertTrue(w.session.save_again())
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.state == "idle")
                if w.prompt is not None:
                    w.prompt.yes.click()
                self.idle()
                self.assertEqual(self.heard(), [FIRST, NEWER])
                self.assertEqual(self.inbox(), 0)
                self.unpatch()
                w.close()


class BeforeAnythingStarts(Answers):
    def first_save(self, *, stop, earlier, fail=True):
        """The very first save of a request is held up. The user may stop meanwhile."""
        w = self.begin()
        if earlier:
            self.ask("claude", "Old request")
        at, go, save, hits = threading.Event(), threading.Event(), Journal.save, []

        def storing(journal, state, *args, **more):
            if state == "ready" and not hits:
                hits.append(1)
                at.set()
                go.wait(60)
                if fail:
                    raise ConfigError("세션 저장소 오류(OperationalError)")
            return save(journal, state, *args, **more)

        with mock.patch.object(Journal, "save", storing), mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
            try:
                self.send("New request", provider="codex")
                self.wait(lambda: w.state == "running" and at.is_set())
                if stop:
                    w.stop()
            finally:
                go.set()
            self.idle()
            if w.session.unstored:
                self.assertTrue(w.session.save_again())
        self.assertEqual(self.turns("codex"), [])
        return w

    def test_a_stop_counts_although_the_first_save_fails(self):
        for earlier in (False, True):
            for fail in (False, True):
                with self.subTest(earlier=earlier, fail=fail):
                    for file in (self.bin / "calls").glob("*.json"):
                        file.unlink()
                    w = self.first_save(stop=True, earlier=earlier, fail=fail)
                    self.assertFalse(w.session.retryable)
                    w = self.reopen()
                    self.assertFalse(w.session.retryable)
                    self.assertEqual(self.shown("New request"), 1)  # what the user wrote is not lost
                    prompt = self.ask("claude", "Go on")
                    self.assertEqual((prompt.count("New request"), prompt.endswith("Go on")), (1, True), prompt)
                    self.assertEqual(self.turns("codex"), [])
                    w.close()

    def test_a_failed_first_save_alone_can_be_tried_again(self):
        w = self.first_save(stop=False, earlier=True)
        self.assertTrue(w.session.retryable)
        w = self.reopen()
        self.assertTrue(w.session.retryable)
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt is not None:
            w.prompt.yes.click()
        self.idle()
        self.assertEqual(self.turns("codex")[-1]["prompt"].count("New request"), 1)
        w.close()


class AHelperOfTheLastTask(Answers):
    def late(self, moment, held):
        """Hold a helper's thread at ``moment`` for longer than its task waits, and start the next task."""
        self.state(claude={"handoffs": [{**CODE, "background": True}], "delay": 9}, codex={"text": REPORT})
        w = self.begin()
        if moment == "approval":
            self.access("manual")
        w.save(lambda d: team.set_helper(d, "code", provider="codex"))
        entered, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def hold():
            if threading.current_thread().name.startswith("code-") and not entered.is_set():
                entered.set()
                go.wait(30)

        record, config = engine.usage_record, w.session.config

        def recording(answer):
            hold() if moment == "record" else None
            return record(answer)

        def reading(*args, **more):
            if moment == "approval" and sys._getframe(1).f_code.co_name == "allowed":
                hold()
            return config(*args, **more)

        self.enterContext(mock.patch.object(engine, "usage_record", recording))
        self.enterContext(mock.patch.object(w.session, "config", reading))
        self.enterContext(mock.patch("nexus_terminal.crew.CLOSING", held))
        self.send("Build it", provider="claude")
        self.wait(lambda: w.accept and entered.is_set())
        return w, next(iter(w.session.crew.jobs.values())), go

    def next_task(self, w, job, go):
        self.state(claude={"delay": 2})
        before = len(self.turns("claude"))
        self.send("What is 1+1?", provider="claude")
        self.wait(lambda: w.accept and len(self.turns("claude")) > before)
        prompts = []
        ask = w.chat.request_permission
        with mock.patch.object(w.chat, "request_permission", lambda ticket: (ask(ticket), prompts.append(w.prompt))):
            go.set()
            self.wait(lambda: not job.thread.is_alive())
            self.idle()
        self.assertEqual([p for p in prompts if p is not None], [])

    def test_its_record_never_shows_up_in_the_next_one(self):
        w, job, go = self.late("record", .3)
        w.stop()
        self.idle()
        self.next_task(w, job, go)
        turns = Archive.read(w.session)[0]
        self.assertEqual([len([e for e in t["events"] if e[1] == "helper"]) for t in turns][-1], 0)
        self.assertEqual([t.get("helpers") or [] for t in turns][-1], [])
        self.assertNotIn(REPORT, repr(turns[-1]))
        w.close()

    def test_one_that_is_done_still_notes_what_it_did_in_its_own_task(self):
        """Its state says done, and only its notes are missing. The task waits for them, within the usual time."""
        w, job, go = self.late("record", 12)
        self.assertEqual(job.state, "done")
        w.stop()
        timer = threading.Timer(1, go.set)
        timer.start()
        self.idle()
        self.assertFalse(job.thread.is_alive())
        w = self.reopen()
        turn = Archive.read(w.session)[0][-1]
        self.assertEqual(len([e for e in turn["events"] if e[1] == "helper"]), 1)
        self.assertEqual([h["provider"] for h in turn["helpers"]].count("codex"), 1)
        w.close()

    def test_its_question_never_shows_up_in_the_next_one(self):
        w, job, go = self.late("approval", .3)
        w.stop()
        self.idle()
        self.next_task(w, job, go)
        self.assertEqual(self.turns("codex"), [])
        w.close()

    def test_a_question_that_is_already_on_its_way_is_checked_when_it_is_read(self):
        w = self.begin()
        gone, request = [], mock.Mock(provider="codex", categories=("tool",))
        ticket = engine.Ticket(request, None, lambda: bool(gone))
        gone.append(1)
        w.chat.set_state("running", "")
        w.chat.request_permission(ticket)
        self.assertIsNone(w.prompt)
        w.chat.set_state("idle")
        w.close()


class WordsOfAHelper(Answers):
    def test_a_quoted_sentence_of_nexus_stays_as_it_was_written(self):
        """The report repeats, word for word, a sentence that Nexus itself uses about helpers it halted."""
        quote = f"SOURCE QUOTE: {team.ONLY_IF_ASKED} END"
        receive, expire = Clock.receive, threading.Event()

        def received(clock, pipe):
            if clock.crew and expire.is_set():
                raise Interrupted("timeout")
            return receive(clock, pipe)

        for main in ("claude", "codex"):
            with self.subTest(main), mock.patch.object(Clock, "receive", received):
                expire.clear()
                helper = self.other(main)
                self.state(**{main: {"handoffs": [{**CODE, "background": True}, {**CODE, "role": "research", "background": True}],
                                     "update": "Go", "delay": 9},
                              helper: {"text": quote}, "agy": {"delay": 12}})
                w = self.begin()
                w.save(lambda d: team.set_helper(d, "code", provider=helper))
                w.save(lambda d: team.set_helper(d, "research", provider="agy"))
                self.send("Inspect the text", provider=main)
                self.wait(lambda: w.accept and (crew := w.session.crew) and len(crew.jobs) == 2
                          and any(j.state == "done" for j in crew.jobs.values()) and self.turns("agy"))
                expire.set()
                self.idle()
                expire.clear()
                self.state()
                w = self.reopen()
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.state == "running")
                if w.prompt is not None:
                    w.prompt.yes.click()
                self.idle()
                prompt = self.turns(main)[-1]["prompt"]
                self.assertEqual(prompt.count(quote), 1, prompt)
                # The note of Nexus about the other one, which was halted, follows what the user wants now.
                self.assertEqual((prompt.count(team.ASKED), prompt.count(team.ONLY_IF_ASKED)), (1, 1), prompt)
                w.close()


if __name__ == "__main__":
    unittest.main()
