"""Evidence is per assignment and stays out of the persistent report queue."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from nexus_terminal.evidence import Evidence, LIMIT


class Changes(unittest.TestCase):
    def setUp(self):
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.root = Path(home.name)

    def test_changes_from_commands_and_old_uncommitted_work(self):
        old = self.root / "old.py"
        old.write_text("local = 75\ncommon\n")
        first = Evidence(self.root, ["old.py", "new.py"])
        old.rename(self.root / "new.py")
        text = first.report([])
        self.assertIn("-local = 75", text)
        self.assertIn("+local = 75", text)
        self.assertIn("old.py", text)
        self.assertIn("new.py", text)

    def test_no_secrets_links_binary_or_unrelated_edits(self):
        first = Evidence(self.root, ["settings.py", ".env", "bad.py", "bin.dat", "alias.py", "../outside.py"])
        sample = os.urandom(12).hex()
        (self.root / "settings.py").write_text(f"API_KEY = '{sample}'\ncount = 34\n")
        (self.root / "bad.py").write_bytes(b"HI\x00secretvalue")
        (self.root / ".env").write_text("private")
        (self.root / "bin.dat").write_bytes(b"binary")
        source = self.root / "out.py"
        source.write_text("hidden")
        os.link(source, self.root / "alias.py")
        text = first.report(["out.py"])
        self.assertIn("+count = 34", text)
        for value in ("private", ".env", sample, "secretvalue", "hidden", "binary"):
            self.assertNotIn(value, text)

    def test_only_verified_successful_edits_and_limit(self):
        first = Evidence(self.root, [])
        (self.root / "ok.md").write_text("current\n" * 2)
        for state, line in (("failed", "never"), ("ok", "current"), ("ok", "stale")):
            first.step(dict(kind="edit", state=state, title="ok.md", diff=[["+", 1, line]]))
        text = first.report(["ok.md"])
        self.assertIn("+current", text)
        self.assertNotIn("stale", text)
        self.assertNotIn("never", text)
        first = Evidence(self.root, ["big.md"])
        (self.root / "big.md").write_text(("x" * 200 + "\n") * 50)
        text = first.report([])
        self.assertLessEqual(len(text), LIMIT)
        self.assertIn("partial", text)
