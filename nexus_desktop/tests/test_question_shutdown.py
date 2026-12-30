"""Exercise Qt destruction past the end of the last test, including an unanswered background card."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


class Shutdown(unittest.TestCase):
    def test_questions_and_background_retry_exit_cleanly(self):
        for case in ("writing", "questions", "background"):
            with self.subTest(case=case):
                child = subprocess.run(
                    [sys.executable, "-B", "-m", "nexus_desktop.tests.test_question_shutdown", case],
                    cwd=Path(__file__).resolve().parents[2], env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
                    capture_output=True, timeout=60)
                self.assertEqual(child.returncode, 0, (child.stdout, child.stderr))


if __name__ == "__main__":
    from PySide6.QtCore import QCoreApplication, Qt
    from PySide6.QtGui import QInputMethodEvent
    from PySide6.QtTest import QTest

    from nexus_desktop.tests.test_desktop import DesktopFixture

    class Close(DesktopFixture):
        def writing(self):
            self.state(codex={"mode": "native_question"})
            w = self.launch("codex")
            self.send("Choose", provider="codex")
            editor = w.composer.editor
            QTest.keyClicks(editor, "Draft")
            QCoreApplication.sendEvent(editor, QInputMethodEvent("네", []))
            self.wait(lambda: w.chat.inquiry)
            self.assertTrue(editor.composing)
            w.close()
            self.assertFalse(w.isVisible())
            self.dialog.assert_not_called()
            self.wait(lambda: w.bus.closed)
            self.assertEqual(editor.toPlainText(), "Draft")

        def questions(self):
            for draft in ("", "Draft"):
                for second, composing in ((False, False), (True, False), (True, True)):
                    self.state(codex={"mode": "native_question"})
                    w = self.launch("codex")
                    self.send("Choose", provider="codex")
                    editor = w.composer.editor
                    editor.setPlainText(draft)
                    self.wait(lambda: w.chat.inquiry and editor.toPlainText() == draft)
                    if second:
                        self.mouse(w.chat.choices.rows[0][0])
                        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                    if composing:
                        QCoreApplication.sendEvent(w.chat.choices.editor, QInputMethodEvent("네", []))
                        self.assertTrue(w.chat.choices.editor.composing)
                    w.close()
                    self.assertFalse(w.isVisible())
                    self.dialog.assert_not_called()
                    self.wait(lambda: w.bus.closed)
                    self.assertEqual(editor.toPlainText().strip(), draft)

        def background(self):
            self.state(codex={"mode": "noend", "text": ""})
            w = self.launch("codex", "claude")
            self.send("First", provider="codex")
            self.idle()
            w.chat.retry()
            self.wait(lambda: w.prompt)
            first = w.chat
            w.new()
            self.send("Second", provider="claude")
            self.idle()
            sid = w.active_id
            w.restore(first.key)
            QTest.keyClicks(w.composer.editor, "Draft")
            w.restore(sid)
            QTest.keyClicks(w.composer.editor, "Notes")
            self.idle()
            self.assertIsNotNone(first.prompt)
            # Like an interrupted test, leave the window open for the fixture to close.

    result = unittest.TextTestRunner().run(Close(sys.argv[1]))
    sys.exit(not result.wasSuccessful())
