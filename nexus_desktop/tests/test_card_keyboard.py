"""Clicking the conversation selects it for scrolling. Clicking a decision leaves typing alone."""
from itertools import product

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop.permission_ui import RetryPrompt, ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_question_flow import STAGE, question
from nexus_desktop.widgets import TextView
from nexus_terminal.approvals import ToolRequest


class CardKeyboard(DesktopFixture):
    def begin(self):
        w = self.launch("codex", language="en")
        w.resize(1200, 960)
        self.activate_window()
        p = w.chat
        p.show_chat(True)
        p.set_state("running")
        self.addCleanup(p.set_state, "idle")
        self.addCleanup(p.end_inquiry)
        return p

    def test_click_or_tab_to_scroll_before_and_after_a_card(self):
        p = self.begin()
        w, area, editor = self.win, p.thread_area, p.composer.editor
        p.app_line("Progress", "\n".join(f"Line {n}" for n in range(200)))
        editor.setPlainText("Keep this draft")
        bar = area.verticalScrollBar()
        QT.processEvents()
        QT.processEvents()
        self.assertGreater(bar.maximum(), 2 * bar.pageStep())
        for after in (False, True):
            if after:
                card = RetryPrompt(p, STAGE)
                p.present(card, lambda allowed: None)
                self.mouse(card.no)
            editor.setFocus()
            bar.setValue(bar.maximum() // 2)
            self.mouse(area.viewport(), QPoint(8, area.viewport().height() // 2))
            self.assert_focus(area)
            for key, delta in ((Qt.Key.Key_PageUp, -bar.pageStep()), (Qt.Key.Key_PageDown, bar.pageStep()),
                               (Qt.Key.Key_Up, -bar.singleStep()), (Qt.Key.Key_Down, bar.singleStep())):
                before = bar.value()
                QTest.keyClick(w.windowHandle(), key)
                self.assertEqual(bar.value(), before + delta)
            self.assertEqual(editor.toPlainText(), "Keep this draft")
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Backtab)
            self.assertIsNot(w.focusWidget(), area)
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Tab)
            self.assert_focus(area)

    def copy_word(self, view, word):
        QT.processEvents()
        cursor = view.textCursor()
        cursor.setPosition(view.toPlainText().index(word) + 2)
        pos = view.cursorRect(cursor).center()
        self.mouse(view.viewport(), pos)
        handle = self.win.windowHandle()
        QTest.mouseDClick(handle, Qt.MouseButton.LeftButton, pos=view.viewport().mapTo(self.win, pos))
        self.assertEqual(view.textCursor().selectedText(), word)
        if QT.platformName() == "offscreen":  # Keep the desktop clipboard untouched.
            QT.clipboard().clear()
            QTest.keyClick(handle, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            self.assertEqual(QT.clipboard().text(), word)
        self.assert_focus(view)

    def test_copy_answer_and_approval_command_then_resume_typing(self):
        p = self.begin()
        w, draft = self.win, p.composer.editor
        p.append_message({"text": "Testing the build", "provider": "codex"})
        self.copy_word(p.thread_view.findChild(TextView), "Testing")
        p.handle("inquiry", question("free"))
        req = ToolRequest("codex", "command", ".", '{"command": "python tools/build.py"}', "", ("command",))
        for text in ("", "Draft"):
            with self.subTest(draft=text):
                draft.setPlainText(text)
                card = ToolPrompt(p, req)
                p.present(card, lambda allowed: None)
                try:
                    self.mouse(card.more)
                    self.copy_word(card.details, "python")
                finally:
                    self.mouse(card.no)
                self.assert_focus(draft if text else p.choices.editor)
                QTest.keyClick(w.windowHandle(), "x")
                self.assertEqual((draft.toPlainText(), p.choices.editor.take()), ("xDraft", "") if text else ("", "x"))

    def test_card_clicks_keep_typing_in_the_chosen_editor(self):
        p = self.begin()
        w, draft = self.win, p.composer.editor
        p.handle("inquiry", question("free"))
        reply = p.choices.editor
        req = ToolRequest("codex", "read", ".", '{"file_path": "report.csv"}', "", ("read",))
        fields = {"draft": draft, "reply": reply, "search": w.search}
        for tool, name, text in product((False, True), fields, ("", "Keep")):
            field = fields[name]
            for action in ("no", "yes", "repeat", "esc") if tool else ("no", "yes", "esc"):
                with self.subTest(tool=tool, field=name, text=text, action=action):
                    draft.setPlainText(text)
                    reply.setPlainText("Answer")
                    w.search.clear()
                    self.mouse(field)
                    card = ToolPrompt(p, req, can_repeat=True) if tool else RetryPrompt(p, STAGE)
                    decided = []
                    p.present(card, decided.append)
                    try:
                        self.assert_focus(field)
                        self.mouse(card, QPoint(7, 7))
                        self.assert_focus(field)
                        for label in card.findChildren(QLabel):
                            if label.isVisible() and label.text():
                                self.mouse(label)
                                self.assert_focus(field)
                        if tool:
                            self.mouse(card.more)
                            self.assertTrue(card.details.isVisible())
                            self.assert_focus(field)
                        if action == "esc":
                            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Escape)
                        else:
                            button = getattr(card, action)
                            pos = button.mapTo(w, button.rect().center())
                            QTest.mousePress(w.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)
                            self.assert_focus(field)
                            QTest.mouseRelease(w.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)
                        self.assertEqual(decided, [action in ("yes", "repeat")])
                        self.assert_focus(field)
                        QTest.keyClick(w.windowHandle(), "x")
                        expected = {"draft": text, "reply": "Answer", "search": ""}
                        expected[name] += "x"
                        self.assertEqual({"draft": draft.toPlainText(), "reply": reply.toPlainText(),
                                          "search": w.search.text()}, expected)
                    finally:
                        if p.prompt:
                            card.reject()
