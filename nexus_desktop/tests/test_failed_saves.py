"""Storing the state fails while a task runs. What the AI did, said and used stays, and nothing runs a second time."""
from __future__ import annotations

from contextlib import closing
import sqlite3
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from nexus_desktop.engine import Archive, Capture, DesktopSession
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests import test_helpers
from nexus_desktop.tests.test_delivery import CODE, Chat
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, Superseded
from nexus_terminal.transport import Clock, Interrupted
from nexus_terminal.workers import Worker

MAINS = ("codex", "claude", "agy")
CUT = "The task ended early"
ANSWER = "FINAL-421"


class Saving(Chat):
    """Break ``Journal.save`` at one moment and note what the window's side hears about the result."""

    def setUp(self):
        super().setUp()
        self.results, self.closed, self.cols, self.hits = [], [], [], []
        self.due = lambda state, pending: False  # whether this save is the one that goes wrong
        self.fault, self.expire, self.before = "", threading.Event(), lambda: None
        self.save, turn, receive, notify, finish = (Journal.save, Worker.turn, Clock.receive, DesktopSession.notify, Capture.finish)

        def turned(worker, prompt, clock, col):
            if worker.stage.kind == "chat":
                self.cols.append(col)
            return turn(worker, prompt, clock, col)

        def received(clock, pipe):
            if clock.crew and self.expire.is_set():
                raise Interrupted("timeout", "deadline-marker")
            return receive(clock, pipe)

        def told(session, event, **data):
            if event == "result":
                self.results.append(data["result"])
            return notify(session, event, **data)

        def tracked(capture, *args, **more):
            self.closed.append(1)
            return finish(capture, *args, **more)

        for owner, name, new in ((Journal, "save", self.stored), (Worker, "turn", turned), (Clock, "receive", received),
                                 (DesktopSession, "notify", told), (Capture, "finish", tracked)):
            def wrapper(*args, _new=new, **more):
                return _new(*args, **more)
            self.enterContext(mock.patch.object(owner, name, wrapper))

    def stored(self, journal, state, history, pending, options, **more):
        real = lambda: self.save(journal, state, history, pending, options, **more)  # noqa: E731
        if self.hits and self.fault == "for good" or not self.hits and self.fault and self.due(state, pending):
            first = not self.hits
            self.hits.append(state)
            if first:
                self.before()
            if self.fault in ("disk", "for good"):
                raise ConfigError("세션 저장소 오류(OperationalError)") from sqlite3.OperationalError("disk I/O error")
            with closing(sqlite3.connect(journal.db, timeout=1, isolation_level=None)) as db:
                if self.fault == "newer":
                    db.execute("UPDATE sessions SET rev=rev+5, state='done' WHERE id=?", (journal.sid,))
                elif self.fault == "version":
                    db.execute("PRAGMA user_version=9")
                else:  # another program holds the file for longer than Nexus waits
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        return real()
                    finally:
                        db.execute("ROLLBACK")
        return real()

    def begin(self, fault, due, *, before=lambda: None):
        self.results.clear(), self.closed.clear(), self.cols.clear(), self.hits.clear(), self.expire.clear()
        self.fault, self.due, self.before = fault, due, before
        for file in (self.bin / "calls").glob("*.json"):
            file.unlink()

    def used(self, session):
        return sum(row["usage"].get("input", 0) for row in session.helper_usage if row["role"] == "대화")

    def reopened(self, w):
        sid = w.active_id
        w.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        return w


class DuringTheTask(Saving):
    def with_a_helper(self, end, fault, main="claude"):
        helper = "claude" if main == "codex" else "codex"
        self.state(**{main: {"handoffs": [{**CODE, "background": True}], "update": "Go", "delay": 9},
                      helper: {"text": "REPORT-4417", "delay": 12}})
        w = self.launch(*MAINS)
        w.save(lambda d: team.set_helper(d, "code", provider=helper))
        self.begin(fault, lambda state, pending: state == "running" and pending
                   and any(CUT in row["text"] for row in pending[0].stages[0].owed))
        self.send("Build it", provider=main)
        self.wait(lambda: w.accept and self.turns(helper) and self.cols)
        self.cols[0].files.append("probe.txt")
        self.cols[0].usage = {"input": 123}
        if end == "stop":
            w.stop()
        else:
            self.expire.set()
        self.idle()
        self.expire.clear()
        self.assertEqual(bool(self.hits), bool(fault))
        return w, helper

    def check_end(self, w, end):
        """The same as without any trouble."""
        s = w.session
        self.assertEqual([r.kind for r in self.results], ["cancel" if end == "stop" else "timeout"])
        self.assertEqual(len(self.closed), 1)
        self.assertGreaterEqual(self.used(s), 123)
        self.assertIn("probe.txt", s.turn_files)
        self.assertEqual((s.by_user, s.retryable), (end == "stop", end != "stop"))
        if end != "stop":
            self.assertIn("deadline-marker", s.pending[0].stop_reason)

    def test_a_failed_note_about_a_helper_does_not_change_a_stop(self):
        self.note_fails("stop")

    def test_a_failed_note_about_a_helper_does_not_change_a_timeout(self):
        self.note_fails("timeout")

    def note_fails(self, *ends):
        for end in ends:
            for fault in ("", "locked", "disk"):
                with self.subTest(end=end, fault=fault):
                    w, helper = self.with_a_helper(end, fault, main="codex" if fault == "disk" else "claude")
                    self.check_end(w, end)
                    self.assertFalse(w.session.unsaved)
                    w = self.reopened(w)
                    self.assertEqual(w.session.retryable, end != "stop")
                    if end != "stop":
                        self.assertIn("deadline-marker", w.session.pending[0].stop_reason)
                        self.assertGreaterEqual(sum(r["usage"].get("input", 0) for r in w.session.pending[0].spent), 123)
                    self.state()
                    self.send("What happened?", provider="agy")
                    self.idle()
                    self.assertEqual(self.turns("agy")[-1]["prompt"].count(CUT), 1)
                    self.assertEqual(len(self.turns(helper)), 1)
                    w.close()

    def test_a_store_that_stays_broken_only_waits_for_the_save(self):
        for end in ("stop", "timeout"):
            with self.subTest(end), mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
                w, helper = self.with_a_helper(end, "for good")
                self.check_end(w, end)
                self.assertTrue(w.session.unsaved)
                self.assertFalse(w.session.save_again())
                self.fault = ""
                self.assertTrue(w.session.save_again())
                self.assertFalse(w.session.unsaved)
                self.assertEqual([len(self.turns(p)) for p in (helper, "claude")], [1, 1])  # no AI ran again
                w = self.reopened(w)
                self.assertEqual(w.session.retryable, end != "stop")
                w.close()

    def test_a_newer_or_unknown_store_is_left_alone(self):
        for fault in ("newer", "version"):
            with self.subTest(fault), mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
                w, _ = self.with_a_helper("stop", fault)
                with closing(sqlite3.connect(w.session.journal.db)) as db:
                    state, = db.execute("SELECT state FROM sessions ORDER BY updated DESC LIMIT 1").fetchone()
                    self.assertEqual(state, "done" if fault == "newer" else "running")
                    self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9 if fault == "version" else 1)
                    db.execute("PRAGMA user_version=1")
                self.assertFalse(w.session.retryable)
                w.close()

    def alone(self, main, fault, stop):
        """No helper. The save fails that notes a message the user added."""
        self.state(**{main: {"update": "Go", "delay": 9}})
        w = self.launch(*MAINS)
        entered, go = threading.Event(), threading.Event()

        def before():
            self.cols[0].files.append("probe.txt")
            self.cols[0].usage = {"input": 123}
            entered.set()
            go.wait(60)

        self.begin(fault, lambda state, pending: state == "running" and pending and pending[0].added, before=before)
        try:
            self.send("Build it", provider=main)
            self.wait(lambda: w.accept and self.turns(main) and self.cols)
            self.send("Add docs")
            self.wait(entered.is_set)
            if stop:
                w.stop()
        finally:
            go.set()
        self.idle()
        return w

    def test_without_a_helper_a_stop_keeps_what_was_done(self):
        self.message_fails(True)

    def test_without_a_helper_a_failed_save_keeps_what_was_done(self):
        self.message_fails(False)

    def message_fails(self, *stops):
        for main, fault in (("codex", "disk"), ("claude", "locked")):
            for stop in stops:
                with self.subTest(main=main, stop=stop):
                    w = self.alone(main, fault, stop)
                    s = w.session
                    self.assertEqual((len(self.results), len(self.closed), self.used(s)), (1, 1, 123))
                    self.assertIn("probe.txt", s.turn_files)
                    self.assertEqual((s.by_user, s.retryable, s.journal.state), (stop, not stop, "paused" if stop else "uncertain"))
                    if not stop:
                        self.assertIn("세션 저장소 오류", s.pending[0].stop_reason)
                    w = self.reopened(w)
                    self.assertEqual(w.session.retryable, not stop)
                    if not stop:
                        self.assertEqual(sum(r["usage"].get("input", 0) for r in w.session.pending[0].spent), 123)
                        w.chat.retry()
                        self.wait(lambda: w.prompt is not None or w.state == "idle")
                        self.assertIsInstance(w.prompt, RetryPrompt)
                        w.prompt.reject()
                        self.idle()
                    self.assertEqual(len(self.turns(main)), 1)
                    self.state()
                    self.send("Go on", provider="agy")
                    self.idle()
                    self.assertEqual(self.turns("agy")[-1]["prompt"].count("Add docs"), 1)
                    w.close()

    def test_a_service_turned_off_meanwhile_is_no_failed_save(self):
        self.state(codex={"update": "Go", "delay": 9})
        w = self.launch(*MAINS)
        self.begin("", lambda *_: False)
        self.send("Build it", provider="codex")
        self.wait(lambda: w.accept and self.turns("codex") and self.cols)
        self.cols[0].usage = {"input": 123}
        w.session.store.update(lambda d: d["providers"]["codex"].update(enabled=False))
        self.send("Add docs")
        self.idle()
        self.assertEqual((len(self.results), self.used(w.session)), (1, 123))
        self.assertTrue(w.session.pending[0].stop_reason.startswith("서비스가 꺼져"))
        w.close()

    def test_close_stops_main_and_helper_even_if_the_first_save_fails(self):
        for fault in ("", "disk"):
            with self.subTest(fault=fault):
                self.state(claude={"handoffs": [{**CODE, "background": True}], "update": "Go", "delay": 9}, codex={"delay": 12})
                w = self.launch(*MAINS)
                w.save(lambda d: team.set_helper(d, "code", provider="codex"))
                # Closing now saves a stopped snapshot before waiting for the helper.
                # No later running checkpoint may overwrite it.
                self.begin(fault, lambda state, pending: state == "paused")
                self.send("Build it", provider="claude")
                self.wait(lambda: w.accept and self.turns("codex"))
                sid = w.active_id
                self.dialog.reset_mock()
                w.close()
                self.wait(lambda: w.bus.closed)
                self.dialog.assert_not_called()
                w.bus.lane.shutdown(wait=True)
                self.assertEqual(bool(self.hits), bool(fault))
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertFalse(w.session.retryable)
                self.assertEqual(w.session.journal.state, "paused")
                self.state()
                self.send("What happened?", provider="agy")
                self.idle()
                self.assertEqual(self.turns("agy")[-1]["prompt"].count(CUT), 1)
                self.assertEqual(len(self.turns("codex")), 1)
                w.close()


class AroundTheAnswer(Saving):
    def answered(self, main, fault, due):
        self.state(**{main: {"text": ANSWER}})
        w = self.launch(*MAINS)
        self.begin(fault, due)
        self.send("Return a marker", provider=main)
        self.idle()
        return w

    def check_complete(self, w, main):
        s = w.session
        self.assertEqual((s.journal.state, bool(s.pending), len(self.turns(main))), ("done", False, 1))
        self.assertEqual([r.ok for r in self.results], [True])
        w = self.reopened(w)
        self.assertIsNone(w.session.pending)
        self.assertEqual(repr(Archive.read(w.session)[0]).count(ANSWER), 1)
        self.assertIn(ANSWER, repr(w.session.history))
        w.close()

    def test_nothing_starts_when_the_first_save_fails(self):
        for main in MAINS:
            with self.subTest(main):
                w = self.answered(main, "disk", lambda state, pending: state == "running")
                self.assertEqual((self.turns(main), w.session.journal.state, w.session.retryable), ([], "paused", True))
                self.assertEqual(w.session.pending[0].request, "Return a marker")
                w.close()

    def test_an_answer_that_is_also_the_receipt_stays_complete(self):
        """The client shows with its answer for the first time that it had the request."""
        receive = Clock.receive

        def late(clock, pipe):
            event = receive(clock, pipe)
            return None if event and event.get("type") == "user" and event.get("isReplay") else event

        for fault in ("disk", "locked"):
            with self.subTest(fault), mock.patch.object(Clock, "receive", late):
                w = self.answered("claude", fault, lambda state, pending: state == "running" and self.cols and self.cols[0].done)
                self.assertEqual(len(self.hits), 1)
                self.check_complete(w, "claude")

    def test_an_answer_stays_complete_when_the_inbox_cannot_be_closed(self):
        incoming = Journal.incoming

        def broken(journal, close=False):
            if close and not self.hits:
                self.hits.append("inbox")
                raise ConfigError("세션 저장소 오류(OperationalError)")
            return incoming(journal, close)

        for main in MAINS:
            with self.subTest(main), mock.patch.object(Journal, "incoming", broken):
                w = self.answered(main, "", lambda *_: False)
                self.assertEqual(self.hits, ["inbox"])
                self.check_complete(w, main)

    def test_a_real_failure_keeps_its_own_reason(self):
        """The time is up right after the client took the request, and storing that receipt fails at the same time."""
        receive = Clock.receive

        def last(clock, pipe):
            event = receive(clock, pipe)
            if event and event.get("type") == "user" and event.get("isReplay"):
                self.expire.set()
            return event

        self.state(claude={"delay": 3})
        w = self.launch(*MAINS)
        self.begin("disk", lambda state, pending: state == "running" and self.expire.is_set())
        with mock.patch.object(Clock, "receive", last):
            self.send("Build it", provider="claude")
            self.idle()
        self.assertEqual((len(self.hits), [r.kind for r in self.results]), (1, ["timeout"]))
        self.assertIn("deadline-marker", w.session.pending[0].stop_reason)
        w.close()

    def test_a_finished_answer_is_shown_when_a_later_message_cannot_go_out(self):
        """The first answer is there. Then the message that came meanwhile cannot be stored as taken."""
        for main in ("codex", "claude", "agy"):
            with self.subTest(main):
                self.state(**{main: {"text": ANSWER, "delay": 1}})
                w = self.launch(*MAINS)
                incoming, late = Journal.incoming, []

                def once(journal, close=False, incoming=incoming, late=late):
                    # It arrives at the very end of the answer.
                    if close and not late:
                        late.append(1)
                        journal.enqueue("One more thing")
                    return incoming(journal, close)

                self.begin("disk", lambda state, pending: state == "running" and pending and pending[0].added)
                with mock.patch.object(Journal, "incoming", once):
                    self.send("Return a marker", provider=main)
                    self.idle()
                self.assertEqual((len(self.hits), len(self.turns(main)), w.session.retryable), (1, 1, True))
                w = self.reopened(w)
                self.state()
                other = "claude" if main == "codex" else "codex"
                self.send("Go on", provider=other)
                self.idle()
                prompt = self.turns(other)[-1]["prompt"]
                self.assertEqual((prompt.count(ANSWER), prompt.count("One more thing")), (1, 1), prompt)
                w.close()


class ClosingTheCrew(unittest.TestCase):
    """Two saves belong to the end of the helpers: the reports so far, and what became of those still open."""
    new, call, release = (getattr(test_helpers.CrewRules, name) for name in ("new", "call", "release"))

    def ending(self, *errors):
        self.gates, self.log, saves, shut = {}, [], [], []
        crew = self.crew = self.new()
        errors = list(errors)

        def store():
            saves.append([row["text"] for row in crew.owed])
            if errors and (error := errors.pop(0)):
                raise error

        crew.record([], store)
        self.call({"parts": [{**CODE, "task": "first"}, {"role": "research", "task": "second"}], "background": True})
        first, second = crew.jobs.values()
        second.started = True
        self.release(first)
        crew.seats.append(SimpleNamespace(pool=SimpleNamespace(close=lambda force: shut.append(force))))
        caught = None
        with mock.patch("nexus_terminal.crew.CLOSING", .1):
            try:
                crew.finish()
            except ConfigError as error:
                caught = error
        self.assertEqual(shut, [True])  # cleaning up never depends on a save
        self.assertEqual(len(crew.owed), 2)
        return caught, saves

    def test_a_conflict_is_not_hidden_by_a_later_failure(self):
        caught, saves = self.ending(Superseded("newer"), ConfigError("busy"))
        self.assertIsInstance(caught, Superseded)
        self.assertEqual(len(saves), 1)  # and nothing more is written over the newer state

    def test_a_conflict_at_the_second_save_is_told_as_well(self):
        self.assertIsInstance(self.ending(ConfigError("busy"), Superseded("newer"))[0], Superseded)

    def test_a_second_save_makes_up_for_the_first(self):
        caught, saves = self.ending(ConfigError("busy"))
        self.assertIsNone(caught)
        self.assertEqual([len(save) for save in saves], [1, 2])


if __name__ == "__main__":
    unittest.main()
