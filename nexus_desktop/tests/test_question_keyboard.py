"""Type through the actual focus owner after each transition in a set of questions."""
from itertools import product

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_editor import compose
from nexus_desktop.tests.test_question_flow import STAGE, question

K, M = Qt.Key, Qt.KeyboardModifier


class QuestionKeyboard(DesktopFixture):
    def begin(self):
        w = self.launch("codex", language="en")
        w.resize(1200, 800)
        self.activate_window()
        w.chat.show_chat(True)
        w.set_state("running")
        self.addCleanup(w.chat.set_state, "idle")
        self.addCleanup(w.chat.end_inquiry)
        return w.chat

    def type_here(self, target):
        QT.processEvents()
        w = self.win
        draft, panel = w.composer.editor, w.chat.choices
        fields = [draft] + ([panel.editor] if panel and panel.editor.isVisible() else [])
        self.assertIn(target, fields)
        self.assertTrue(target.isVisible())
        expected = {field: field.toPlainText() for field in fields}
        for letter in "가나 2 abc":
            self.assert_focus(target)
            if letter.isascii():
                QTest.keyClicks(w.focusWidget(), letter)
            else:
                compose(w.focusWidget(), letter)
                compose(w.focusWidget(), "", letter)
            expected[target] += letter
            self.assertEqual({f: f.toPlainText() for f in fields}, expected)

    def test_focus_table(self):
        p = self.begin()
        w = self.win
        other = w.create_chat(w.session.cwd)
        p.caption, other.caption = "Colours", "Fonts"
        w.pages.addWidget(other)
        other.set_state("running")
        self.addCleanup(other.set_state, "idle")
        events = ("open", "decision", "chat", "settings", "next", "answer", "withdrawn")
        for key in ("enter", "ctrl"):
            w.save(lambda data: edit_preferences(data, send_key=key))
            for case in product(events, ("other", "several", "fixed", "free"), ("mouse", "key"), ("", "Draft ")):
                with self.subTest(key=key, case=case):
                    try:
                        self.transition(p, other, key, *case)
                    finally:
                        if w.settings:
                            w.close_settings()
                        if p.prompt:
                            p.prompt.reject()
                        w.switch_chat(p)
                        p.show_chat(False)
                        p.composer.editor.take()
                        QT.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def transition(self, p, other, key, event, kind, by, words):
        w, draft = self.win, p.composer.editor
        p.show_chat(True)
        if by == "mouse":
            self.mouse(draft)
        else:
            draft.setFocus()
        QTest.keyClicks(draft, words)
        first = question(kind, 1, 2 if event == "next" else 1)
        p.handle("inquiry", first)
        panel = p.choices
        target = panel.editor if first.request.custom and not words else draft
        if event == "withdrawn":
            p.end_inquiry()
            target = draft
        elif event == "decision":
            card = RetryPrompt(p, STAGE)
            p.present(card, lambda result: None)
            button = card.no if key == "enter" else card.yes
            if by == "mouse":
                self.mouse(button)
            else:
                button.setFocus()
                QTest.keyClick(button, K.Key_Space)
            self.assertIsNone(p.prompt)
        elif event == "chat":
            for page in (other, p):
                item = w.recents.show_rows[page.key]
                if by == "mouse":
                    self.mouse(w.recents.itemWidget(item))
                else:
                    w.recents.setFocus()
                    w.recents.setCurrentItem(item)
                    QTest.keyClick(w.recents, K.Key_Return)
                self.assertIs(w.chat, page)
        elif event == "settings":
            if by == "mouse":
                self.mouse(w.settings_button)
                self.mouse(w.settings.back)
            else:
                w.open_settings()
                QTest.keyClick(w.focusWidget(), K.Key_Escape)
            self.assertIsNone(w.settings)
        elif event in ("answer", "next"):
            if by == "mouse" or kind == "fixed" and words:
                # On a fixed question the keyboard edits a nonempty draft. Only a click can answer.
                if kind != "free":
                    self.mouse(panel.rows[1][0])
                if kind == "several":
                    self.assert_focus(panel.editor)
                    QTest.keyClick(w.focusWidget(), K.Key_Return)
                if kind == "free":
                    self.mouse(panel.editor)
                    QTest.keyClicks(w.focusWidget(), "Blue")
                    self.mouse(panel.send)
            else:
                if kind != "fixed" and words:
                    QTest.keyClick(draft, K.Key_Tab)
                if kind == "free":
                    QTest.keyClicks(w.focusWidget(), "Blue")
                else:
                    QTest.keyClick(w.focusWidget(), K.Key_Down)
                QTest.keyClick(w.focusWidget(), K.Key_Return, M.ControlModifier if key == "ctrl" else M.NoModifier)
            self.assertEqual(first.answer, ["Blue"])
            target = draft
            if event == "next":
                p.handle("inquiry", question(kind, 2, 2))
                if first.request.custom:
                    target = panel.editor
        self.assertEqual(draft.toPlainText(), words)
        self.type_here(target)

    def test_search_keeps_focus_until_the_user_clicks_the_answer(self):
        p = self.begin()
        QTest.keyClicks(p.composer.editor, "Draft ")
        self.mouse(self.win.search)
        p.handle("inquiry", question("other"))
        panel = p.choices
        card = RetryPrompt(p, STAGE)
        p.present(card, lambda result: None)
        self.assert_focus(self.win.search)
        self.mouse(panel.editor)
        self.type_here(panel.editor)
        self.assertFalse(panel.send.isEnabled())
        self.mouse(card.no)
        self.type_here(panel.editor)
        self.mouse(panel.send)
        self.type_here(p.composer.editor)

    def test_click_between_options_or_send_and_continue_typing(self):
        p = self.begin()
        draft = p.composer.editor
        for n, part in enumerate(("margin", "option", "arrow"), 1):
            draft.setFocus()
            p.handle("inquiry", question("other", n, 4))
            panel = p.choices
            self.mouse(draft)
            if part == "margin":
                self.mouse(panel, QPoint(4, 4))
            elif part == "option":
                self.mouse(panel.rows[0][0])
            else:
                self.mouse(panel.send)
            self.type_here(panel.editor)
            if part == "margin":
                self.mouse(panel.send)
            self.assertIsNone(p.inquiry)
        p.handle("inquiry", question("other", 4, 4))
        self.assertEqual(p.choices.editor.toPlainText(), "가나 2 abc")
        self.mouse(p.choices.send)
        self.type_here(draft)
