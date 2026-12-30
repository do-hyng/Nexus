"""Qt can crash while releasing a reopened conversation after the last assertion."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class Shutdown(unittest.TestCase):
    def test_reopen_after_followups_and_a_helper_exits_cleanly(self):
        child = subprocess.run(
            [sys.executable, "-B", "-m", "nexus_desktop.tests.test_shutdown"],
            cwd=Path(__file__).resolve().parents[2], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
            capture_output=True, timeout=60)
        self.assertEqual(child.returncode, 0, (child.stdout, child.stderr))


if __name__ == "__main__":
    from PySide6.QtTest import QTest

    from nexus_desktop.tests.test_delivery import Chat, CODE
    from nexus_terminal import team

    class Reopen(Chat):
        def runTest(self):
            self.state(codex={"mode": "native_question", "handoffs": [CODE], "text": "Done", "await_addition_at": [2, 3, 4]},
                       claude={"text": "Helper finished."})
            window = self.launch("codex", "claude")
            window.save(lambda cfg: team.set_helper(cfg, "code", provider="claude"))
            self.send("Make the page", provider="codex")
            QTest.keyClicks(window.composer.editor, "Keep the logo")
            self.wait(lambda: window.chat.inquiry is not None)
            self.assertEqual(window.composer.editor.toPlainText(), "Keep the logo")
            self.reply_to_both("Bold", "Gallery")
            self.idle()
            self.assertEqual(window.composer.editor.toPlainText(), "Keep the logo")
            self.assertTrue(self.turns("claude"))
            for n in range(3):
                self.send(f"Update {n}", provider="codex")
                self.wait(lambda: window.accept)
                self.send(f"Correction {n}")
                self.idle()
                self.assertTrue(window.received)
            sid = window.active_id
            window.new()
            self.idle()
            window.restore(sid)
            self.idle()
            self.assertEqual(window.active_id, sid)
            window.close()
            self.wait(lambda: window.bus.closed)

    result = unittest.TextTestRunner().run(Reopen())
    sys.exit(not result.wasSuccessful())
