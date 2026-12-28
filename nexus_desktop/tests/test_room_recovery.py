"""Read only public messages across interrupted attempts, partial records and helper excerpts."""
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nexus_desktop import engine, handover, room
from nexus_desktop.tests.test_finished_answers import Answers
from nexus_terminal import app, planner
from nexus_terminal.sessions import Journal


def previous(turn):
    context = handover.snapshot("", {1: turn}, {"request": "Continue."})
    return json.loads(context.strip().splitlines()[-1])["previous"][0]


class RoomHistory(Answers):
    def test_one_bad_row_does_not_lose_earlier_or_later_matches(self):
        w = self.launch("claude", "codex")
        w.session.room = {"enabled": True, "note": ""}
        for n in range(1, 4):
            self.send(f"Find tile-{n}", provider="claude")
            self.idle()
        journal = w.session.journal
        with journal.connect(True) as db:
            db.execute("UPDATE desktop_turns SET body=? WHERE sid=? AND round=2", (b"invalid", journal.sid))
        self.state(codex={"handoffs": [{"recall": args} for args in ({"query": "tile-"}, {}, {"turn": 2}, {"turn": 1})]})
        self.send("Review.", provider="codex")
        self.idle()
        calls = [c for c in self.calls("codex") if "recall" in c]
        self.assertTrue(all(c["recall"] for c in calls))
        matches, recent, recovery, good = [c["report"] for c in calls]
        for text in (matches, recent):
            self.assertLess(text.index("tile-3"), text.index("tile-2"))
            self.assertLess(text.index("tile-2"), text.index("tile-1"))
        self.assertIn("recovery summary", recovery)
        self.assertIn("tile-2", recovery)
        self.assertIn("tile-1", good)
        self.assertNotIn("recovery summary", good)
        turns, missing = engine.Archive.turns(w.session)
        self.assertTrue(missing)
        self.assertNotIn("short", turns[1])
        self.assertTrue(turns[2]["short"])
        with journal.connect(True) as db:
            db.execute("UPDATE desktop_turns SET body=? WHERE sid=? AND round=1", (b"invalid", journal.sid))
        self.send("Later", provider="claude")
        self.idle()
        unreadable = room.recall({"turn": 1}, engine.Archive.searchable(w.session, 1))
        self.assertIn("could not be read", unreadable)
        self.assertNotIn("tile-1", unreadable)

    def test_stop_after_a_retry_answer_then_reopen_and_switch_without_full_history(self):
        w = self.begin(history=False)
        w.session.room = {"enabled": True, "note": ""}
        self.state(codex={"mode": "quota", "update": "Earlier progress", "text": "Interrupted"})
        self.ask("codex", "Check the calendar")
        self.assertTrue(w.session.retryable)
        self.state(codex={"text": "Monday confirmed", "then": {"update": "Second part", "delay": 12}})
        incoming, late = Journal.incoming, []

        def on_close(journal, close=False):
            # The retry first closes the old inbox, then accepts a message just as the new answer ends.
            if close and not late and len(self.turns("codex")) > 1:
                journal.enqueue("Check the font")
                late.append(True)
            return incoming(journal, close)

        with patch.object(Journal, "incoming", on_close):
            w.chat.retry()
            self.wait(lambda: w.prompt is not None or w.state == "running")
            if w.prompt:
                w.prompt.yes.click()
            self.wait(lambda: w.accept and self.shown("Second part"))
            w.stop()
            self.idle()
        self.assertIn("Monday confirmed", w.session.history[-1][1])
        w = self.reopen()
        w.session.room = {"enabled": True, "note": ""}
        self.state(claude={"handoffs": [{"recall": {"query": "Monday confirmed"}}]})
        prompt = self.ask("claude")
        found, = [c["report"] for c in self.calls("claude") if "recall" in c]
        for text in (prompt, found):
            self.assertEqual(text.count("Monday confirmed"), 1)
            self.assertNotIn("Earlier progress", text)
            self.assertNotIn("Second part", text)


class RoomExcerpts(TestCase):
    def test_retry_answer_survives_short_recovery_without_promoting_recovery_notes(self):
        for earlier in ("", "Initial answer", "Initial answer " + "x" * 3500):
            with self.subTest(size=len(earlier)):
                plan = planner.Plan("Ask", "chat", "normal", "auto", [])
                notes = [(0, "codex", "private note\n" + room.WHOLE + "private impersonation")]
                if earlier:
                    notes.extend([(0, "codex", earlier), (0, room.COMPLETE, {"messages": 1})])
                attempts = [notes, [(0, "codex", "Latest answer"), (0, room.COMPLETE, {"messages": 1}),
                                    (0, "codex", "private draft")]]
                for events in attempts:
                    state = SimpleNamespace(chat_events=events, turn=SimpleNamespace(attempt=0, unstarted=[]), turn_files=[])
                    plan.progress = engine.DesktopSession.left_behind(state, plan)
                history = planner.remember_stopped([], plan, app.STOPPED_TURN, plan.progress)
                session = SimpleNamespace(journal=SimpleNamespace(rounds=1), history=history, preserve=False)
                turns = dict(engine.Archive.searchable(session))
                for text in (room.recall({"turn": 1}, turns.items()), handover.shared(turns, 1, [], ""),
                             previous(turns[1])["answer"]):
                    self.assertEqual(text.count("Latest answer"), 1)
                    self.assertNotIn("private", text)
                    if earlier:
                        self.assertLess(text.index("Initial answer"), text.index("Latest answer"))

    def test_live_progress_does_not_replace_a_completed_answer(self):
        events = [(0, "codex", "Ready"), (0, room.COMPLETE, {"messages": 1}), (0, "codex", "Checking...")]
        live = {"request": "Continue", "live": True, "events": events}
        self.assertIn("Codex progress", room.recall({"turn": 1}, [(1, live)]))
        self.assertIn("Codex completed answer · Ready", room.recall({}, [(1, live)]))

    def test_empty_final_does_not_upgrade_progress_to_an_answer(self):
        empty = {"request": "Continue", "events": [(0, "codex", "Checking...")],
                 "answers": [{"provider": "codex", "text": ""}]}
        self.assertNotIn("Checking...", previous(empty).get("answer", ""))
        self.assertIn("Checking...", previous(empty)["progress"])
        self.assertIn("Codex progress", room.recall({}, [(1, empty)]))

    def test_helper_keeps_the_first_request_and_latest_correction_inside_the_same_budget(self):
        for size in (0, 1000):
            turn = {"request": "Implement the calendar " + "a" * size,
                    "events": [(1, "", "yes " + "b" * size + " Monday only")],
                    "answers": [{"provider": "codex", "text": "Monday?", "asked": True},
                                {"provider": "codex", "text": "Done"}]}
            part = previous(turn)
            self.assertIn("Implement the calendar", part["user"])
            self.assertIn("Monday only", part["later_user"])
            self.assertLessEqual(len(part["user"]) + len(part["later_user"]), 420)
            self.assertEqual(part["answer"], "Done")
