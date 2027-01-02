"""A concurrent chat may change a file without sending a structured file event."""
import os
from threading import Event
import time
from unittest.mock import patch

from nexus_desktop.outputs import Capture, Removal, SHARED, UNCERTAIN
from nexus_terminal.sessions import Journal
from nexus_terminal.tests.test_nexus_terminal import Base


class ParallelOutputs(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.a, self.b = (Journal(self.config, self.project) for _ in range(2))
        for journal in (self.a, self.b):
            with journal.own():
                journal.save("done", [], None, {})
        self.removal = Removal(self.config, self.project)

    def records(self, journal):
        return {f.name: f for f in self.removal.preview(journal.sid).files}

    def test_only_explicit_reports_survive_and_the_bytes_cannot_be_claimed(self):
        shared = Event()
        with self.a.own(), self.b.own():
            first = Capture(self.a, self.project, overlapping=shared.is_set)
            shared.set()
            second = Capture(self.b, self.project, overlapping=shared.is_set)
            time.sleep(.022)
            folder = self.project / "new"
            folder.mkdir()
            (folder / "task.py").write_text("a")
            (folder / "task.py").write_text("b overwrote the file using a shell")
            (folder / "other.txt").write_text("sibling")
            (self.project / "test-screen.png").write_text("image")
            (self.project / "build.exe").write_text("package")
            (self.project / "note.md").write_text("hint")
            second.finish({"files": ["test-screen.png"], "ok": True})
            self.assertEqual(first.finish({"files": ["new/task.py"], "text": "`note.md`", "ok": True}), [])
        for journal, capture, name in ((self.a, first, "new/task.py"), (self.b, second, "test-screen.png")):
            records = self.records(journal)
            self.assertEqual(list(records), [name])
            self.assertFalse(records[name].enabled)
            self.assertEqual(records[name].reason, UNCERTAIN)
            self.assertFalse(capture.created)
            self.assertFalse(capture.copy_evidence)

    def test_overlap_during_signature_collection_also_discards_guesses(self):
        shared = Event()
        with self.a.own():
            stage = Capture(self.a, self.project, overlapping=shared.is_set)
            time.sleep(.022)
            (self.project / "one.py").write_text("original")
            (self.project / "test-screen.png").write_text("capture")
            evidence = stage._evidence

            def late(*args):
                result = evidence(*args)
                shared.set()
                return result

            with patch.object(stage, "_evidence", side_effect=late):
                stage.finish({"files": ["one.py"], "ok": True})
            self.assertTrue(shared.is_set())
        records = self.records(self.a)
        self.assertEqual(list(records), ["one.py"])
        self.assertFalse(records["one.py"].enabled)
        self.assertFalse(stage.created or stage.copy_evidence)

    def test_an_older_snapshot_cannot_undo_protection_written_by_another_chat(self):
        with self.a.own():
            first = Capture(self.a, self.project)
            time.sleep(.022)
            (self.project / "file.py").write_text("original")
            (self.project / "second.py").write_text("original")
            first.finish({"files": ["file.py", "second.py"], "ok": True})
        self.assertTrue(self.records(self.a)["file.py"].enabled)
        with self.a.own():
            stale = Capture(self.a, self.project)
            with self.b.own():
                other = Capture(self.b, self.project)
                other.finish({"files": ["file.py", "second.py"], "ok": True})
            # Forget the other chat. Its update to the first chat's ledger is the only protection left.
            self.removal.commit(self.removal.preview(self.b.sid))
            (self.project / "next.py").write_text("another file")
            stale.finish({"files": ["next.py", "second.py"], "ok": True})
        records = self.records(self.a)
        self.assertEqual(records["file.py"].reason, SHARED)
        self.assertEqual(records["second.py"].reason, SHARED)
