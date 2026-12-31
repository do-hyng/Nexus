"""Long gaps between assignments must not hide a writer's public work."""
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

from nexus_desktop import engine
from nexus_desktop.tests.test_role_handover import turn
from nexus_terminal.config import ConfigStore
from nexus_terminal.sessions import seal
from nexus_terminal.tests.test_nexus_terminal import Base


class RoleLookup(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.chat = engine.DesktopSession(ConfigStore(self.config), str(self.project), lambda *_: None)
        self.addCleanup(self.chat.close)

    def history(self, length, work):
        self.chat.reset()
        journal = self.chat.journal
        with journal.own():
            journal.rounds = length
            journal.save("done", [], None, {})
        engine.Archive.record(journal, {"request": "Start", "answers": []}, number=1)
        with journal.connect(True) as db:
            db.executemany("INSERT INTO desktop_turns VALUES (?, ?, ?)", (
                (journal.sid, i, seal(work.get(i, {"request": f"Question {i}", "answers": []})))
                for i in range(2, length + 1)))
        self.chat.open_saved(journal.sid)
        self.chat.preserve = True
        self.chat.crew = SimpleNamespace(closed=False, finish=lambda: None)
        self.chat.attach_record(self.chat.crew, self.chat.turn)
        return self.chat.crew.snapshot

    def test_switched_writer_can_continue_turn_four_at_turn_twenty_six(self):
        code = turn(request="Change the rate.", report="Updated the freight rate.")
        code["events"].append((0, "", "Leave customs unchanged."))
        docs = turn("docs", "agy", request="Write a guide.", report="Guide saved.")
        snapshot = self.history(25, {4: code, 6: docs})
        text = snapshot(role="code")
        for fragment in ("Change the rate.", "Updated the freight rate.", "Leave customs unchanged.", "Question 25"):
            self.assertEqual(text.count(fragment), 1)
        for fragment in ("Write a guide.", "Guide saved.", "private-"):
            self.assertNotIn(fragment, text)
        self.assertIn("Guide saved.", snapshot(role="docs"))
        self.assertNotIn("freight", snapshot(role="docs"))
        for role in ("review", "research"):
            self.assertNotIn("freight", snapshot(role=role))
        self.chat.preserve = False
        self.assertNotIn("freight", snapshot(role="code"))

    def test_reopened_chat_keeps_first_latest_and_corrections_without_rescanning(self):
        work = {i: turn(request=f"Rule {i}.", report=f"Report {i}.") for i in (3, 27, 46, 64, 79)}
        work[86] = dict(turn(report="Internal."), private=True)
        snapshot = self.history(129, work)
        first = snapshot(role="code")
        for fragment in ("Rule 3.", "Rule 46.", "Rule 64.", "Rule 79.", "Report 3.", "Report 79."):
            self.assertIn(fragment, first)
        for fragment in ("Rule 27.", "Report 64.", "Internal."):
            self.assertNotIn(fragment, first)
        with patch.object(engine, "unseal", wraps=engine.unseal) as decrypt:
            self.assertEqual(snapshot(role="code"), first)
            self.assertLess(decrypt.call_count, 26)
        # An index is a hint only. The archived body may no longer be readable.
        journal = self.chat.journal
        with journal.connect(True) as db:
            db.execute("UPDATE desktop_turns SET body=? WHERE sid=? AND round=79", (b"bad", journal.sid))
        later = snapshot(role="code")
        self.assertNotIn("Report 79.", later)
        self.assertIn("Report 64.", later)
        other = self.history(129, {13: turn(report="New project.")})
        self.assertIsNone(snapshot(role="code"))
        self.assertNotIn("Report 3.", other(role="code"))
        self.assertIn("New project.", other(role="code"))

    def test_pending_transcript_and_new_turns_can_fill_a_later_gap(self):
        snapshot = self.history(25, {5: turn(report="First report."), 23: turn(report="Recent report.")})
        journal = self.chat.journal
        self.chat.unrecorded.append((journal, journal.sid, 5, turn(report="Local report.")))
        first = snapshot(role="code")
        self.assertIn("Local report.", first)
        self.assertNotIn("First report.", first)
        journal.rounds = 62
        with journal.connect(True) as db:
            db.executemany("INSERT INTO desktop_turns VALUES (?, ?, ?)", (
                (journal.sid, i, seal({"request": f"Question {i}", "answers": []})) for i in range(26, 63)))
        later = snapshot(role="code")
        self.assertEqual(later.count("Local report."), 1)
        self.assertEqual(later.count("Recent report."), 1)

    def test_failed_or_cancelled_scan_is_retried_and_parallel_writers_share_one_scan(self):
        snapshot = self.history(52, {4: turn(report="New rate."), 8: turn("docs", report="New guide.")})
        saved = engine.Archive.saved
        attempts = []

        def observe(journal, since, limit, until=None, **kwargs):
            if not since and until and until > 1:
                attempts.append(until)
                if len(attempts) == 1:
                    raise engine.ConfigError("busy")
                if len(attempts) == 2:
                    self.chat.cancel.set()
            yield from saved(journal, since, limit, until, **kwargs)

        with patch.object(engine.Archive, "saved", observe):
            self.assertIn("Question 52", snapshot(role="code"))
            self.assertIsNone(snapshot(role="docs"))
            self.chat.cancel.clear()
            with ThreadPoolExecutor(max_workers=2) as pool:
                code, docs = pool.map(lambda role: snapshot(role=role), ("code", "docs"))
        self.assertEqual(len(attempts), 3)
        self.assertIn("New rate.", code)
        self.assertIn("New guide.", docs)
        self.assertNotIn("New guide.", code)
        self.assertNotIn("New rate.", docs)

    def test_unpacking_a_long_role_history_leaves_the_inbox_writable(self):
        self.history(70, {4: turn()})
        journal = self.chat.journal
        rows = engine.Archive.saved(journal, 0, -1, indexing=True)
        try:
            self.assertEqual(next(rows)[0], 70)
            with journal.connect(True) as db:
                db.execute("PRAGMA busy_timeout=0")
                db.execute("INSERT INTO inbox VALUES (NULL, ?, ?, 1)", (journal.sid, seal("new")))
        finally:
            rows.close()

    def test_unavailable_key_does_not_cache_the_absence_of_a_writer(self):
        snapshot = self.history(52, {4: turn(request="Rate", report="Latest report.")})
        journal = self.chat.journal
        with journal.connect(True) as db:
            db.execute("UPDATE desktop_turns SET body=? WHERE sid=? AND round=5", (b"bad", journal.sid))
        unseal = engine.unseal

        def unavailable(blob):
            row = unseal(blob)
            if row.get("request") == "Rate":
                raise engine.ConfigError("unavailable")
            return row

        with patch.object(engine, "unseal", unavailable):
            self.assertNotIn("Latest report.", snapshot(role="code"))
        self.assertIn("Latest report.", snapshot(role="code"))
