"""A navigation action chooses an editor. A later worker callback respects the user's next choice."""
from itertools import product
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMenu

from nexus_desktop.tests import test_typing
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_library import seed
from nexus_desktop.tests.test_question_flow import question
from nexus_desktop.tests.test_recent import intercept
from nexus_desktop.window import DeleteDialog

K = Qt.Key


class NavigationKeys(DesktopFixture):
    def begin(self):
        w = self.launch("codex", language="en")
        w.resize(1200, 800)
        return self.activate_window()

    def shortcut(self, key):
        w = self.win
        if w.isActiveWindow():
            QTest.keyClick(w.windowHandle(), key, Qt.KeyboardModifier.ControlModifier)
        else:
            next(s for s in w.keys if s.key()[0].key() == key).activated.emit()

    def go(self, how, key, button):
        if how == "key":
            self.shortcut(key)
        else:
            self.mouse(button)

    def type_here(self, editor):
        w = self.win
        QT.processEvents()
        self.assert_focus(editor)
        for ch in "abc":
            QTest.keyClick(w.windowHandle(), ch)
        self.assertEqual(editor.take(), "abc")
        self.assertEqual(w.search.text(), "")

    def origin(self, state, field):
        w = self.win
        p = w.chat
        if state != "idle":
            p.show_chat(True)
            p.set_state("running")
        if state == "question":
            p.composer.editor.typed_at = 0.  # a while ago
            p.handle("inquiry", question("other"))
        if field == "search":
            self.shortcut(K.Key_K)
            self.assert_focus(w.search)
        elif field == "settings":
            self.shortcut(K.Key_Comma)
            w.settings.edit_instructions()
            self.assert_focus(w.settings.instructions)
        else:
            self.mouse(p.choices.editor if field == "answer" else p.composer.editor)

    def row_action(self, sid, how, *, delete=False):
        w = self.win
        item = w.recents.show_rows[sid]
        if how == "key":
            w.recents.setCurrentItem(item)
            w.recents.setFocus()
            QTest.keyClick(w.windowHandle(), K.Key_Delete if delete else K.Key_Return)
        else:
            entry = w.recents.itemWidget(item)
            if delete:
                entry.hold(True)  # Keep the row's hover button visible on the offscreen platform.
                with intercept(QMenu, lambda menu, pos: menu.actions()[-1], "recent"):
                    self.mouse(entry.more)
            else:
                self.mouse(entry)

    def navigate(self, action, how):
        w = self.win
        if action == "settings":
            if not w.settings:
                self.go(how, K.Key_Comma, w.settings_button)
            if how == "key":
                if w.focusWidget() is w.settings.instructions:
                    QTest.keyClick(w.focusWidget(), K.Key_Escape)
                QTest.keyClick(w.focusWidget(), K.Key_Escape)
            else:
                self.mouse(w.settings.back)
            self.assertIsNone(w.settings)
        elif action == "new":
            self.go(how, K.Key_N, w.fresh)
        elif action == "project":
            path = self.folder if w.session.cwd != str(self.folder) else self.project
            with (patch("nexus_desktop.workspace.QFileDialog.getExistingDirectory", return_value=str(path)),
                  intercept(QMenu, lambda menu, pos: menu.actions()[2], "workspace")):
                self.go(how, K.Key_O, w.project)
            self.idle()
            self.assertEqual(w.session.cwd, str(path))
        else:
            self.row_action(self.saved, how)

    def test_navigation(self):
        w = self.begin()
        self.folder = self.project / "Project"
        self.folder.mkdir()
        for state in ("idle", "working", "question"):
            fields = ["search", "input"]
            if state == "idle":
                fields.append("settings")  # only the guide is available during work
            if state == "question":
                fields[1] = "answer"
            for action, how, field in product(("settings", "new", "project", "saved"), ("key", "mouse"), fields):
                with self.subTest(state=state, action=action, how=how, field=field):
                    p = w.chat
                    try:
                        if action == "saved":
                            p.caption = "Current"
                            self.saved = seed(self.config, w.session.cwd, "Saved").sid
                            w.reload_list()
                            self.wait(lambda: self.saved in w.recents.show_rows)
                        self.origin(state, field)
                        if w.settings and action != "settings" and (how == "mouse" or action == "saved"):
                            self.navigate("settings", how)
                        self.navigate(action, how)
                        if action == "settings":
                            self.type_here(p.choices.editor if p.choices else p.composer.editor)
                            continue
                        self.idle()
                        self.assertEqual(w.active_id, self.saved if action == "saved" else None)
                        self.type_here(w.composer.editor)
                        if action == "saved":
                            self.shortcut(K.Key_K)
                            if p.busy:
                                self.row_action(p.key, how)
                                self.assertIs(w.chat, p)
                            else:
                                with intercept(DeleteDialog, lambda _: QDialog.DialogCode.Accepted):
                                    self.row_action(self.saved, how, delete=True)
                                    self.idle()
                                self.assertIsNone(w.active_id)
                            self.type_here(p.choices.editor if p.choices else w.composer.editor)
                    finally:
                        if w.settings:
                            w.close_settings()
                        if p.busy:
                            p.end_inquiry()
                            p.set_state("idle")
                        if p is not w.chat:
                            w.forget_chat(p)

    def test_deliberate_search_after_opening_started(self):
        w = self.begin()
        gate = test_typing.Typing.pause(self, w.session, "reset")
        self.shortcut(K.Key_K)
        self.shortcut(K.Key_N)
        self.assert_focus(w.composer.editor)
        self.shortcut(K.Key_K)
        QTest.keyClicks(w.focusWidget(), "Find")
        gate.set()
        self.idle()
        QTest.keyClicks(w.focusWidget(), " me")
        self.assertEqual(w.search.text(), "Find me")
        self.navigate("settings", "key")
        QTest.keyClicks(w.focusWidget(), "Write")
        self.assertEqual((w.search.text(), w.composer.editor.toPlainText()), ("Find me", "Write"))
