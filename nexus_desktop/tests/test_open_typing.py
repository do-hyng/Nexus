"""Opening or deleting a chat can finish while the user is already typing elsewhere."""
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QGuiApplication, QInputMethodEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox

from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_typing
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.window import DeleteDialog, Removal


class OpenTyping(DesktopFixture):
    pause = test_typing.Typing.pause

    def saved(self):
        w = self.launch("codex")
        self.send("First")
        self.idle()
        return w

    def check_search(self, gate):
        w = self.win
        w.focus_search()
        QTest.keyClicks(w.focusWidget(), "Find")
        gate.set()
        self.idle()
        QTest.keyClicks(w.focusWidget(), "What")
        self.assertEqual((w.search.text(), w.composer.editor.toPlainText()), ("FindWhat", ""))

    def test_new_does_not_clear_a_newer_search(self):
        w = self.saved()
        gate = self.pause(w.session, "reset")
        w.new()
        self.check_search(gate)

    def test_open_does_not_interrupt_search(self):
        w = self.saved()
        sid = w.active_id
        w.new()
        self.idle()
        gate = self.pause(w.session, "open_saved")
        w.restore(sid)
        self.check_search(gate)

    def test_deleting_active_chat_does_not_interrupt_search(self):
        w = self.saved()
        gate = self.pause(Removal, "commit")
        with (patch.object(DeleteDialog, "exec", return_value=QDialog.DialogCode.Accepted) as confirm,
              patch.object(DeleteDialog, "selected", return_value=())):
            w.confirm_removal(w.entries[0])
            self.wait(lambda: confirm.called)
            self.check_search(gate)
        self.assertIsNone(w.active_id)

    def startup(self):
        w = self.saved()
        w.new()
        self.idle()
        gate = self.pause(Archive, "index")
        w.reload_list(auto=True)
        return gate

    def test_automatic_open_does_not_interrupt_search(self):
        self.check_search(self.startup())
        self.assertIsNotNone(self.win.active_id)

    def compose(self):
        editor = self.win.composer.editor
        QCoreApplication.sendEvent(editor, QInputMethodEvent("인", []))

        def commit():
            event = QInputMethodEvent()
            event.setCommitString(editor.textCursor().block().layout().preeditAreaText())
            QCoreApplication.sendEvent(editor, event)

        self.enterContext(patch.object(QGuiApplication.inputMethod(), "reset", commit))
        return editor

    def test_automatic_open_does_not_take_the_first_uncommitted_syllable(self):
        gate = self.startup()
        editor = self.compose()
        gate.set()
        self.idle()
        self.assertIsNone(self.win.active_id)
        self.assertEqual(editor.committed(), "인")

    def test_new_asks_before_discarding_the_first_uncommitted_syllable(self):
        w = self.saved()
        sid = w.active_id
        editor = self.compose()
        self.dialog.reset_mock()
        self.dialog.return_value = QMessageBox.StandardButton.No
        w.new()
        self.idle()
        self.dialog.assert_called_once()
        self.assertEqual(w.active_id, sid)
        self.assertEqual(editor.committed(), "인")
