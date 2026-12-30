"""The draft and the reply share a keyboard, never their contents."""
from itertools import product
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nexus_desktop.engine import InputTicket, edit_preferences
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_editor import compose, select
from nexus_terminal import app, inquiries, planner

K, M = Qt.Key, Qt.KeyboardModifier
STAGE = planner.Stage(planner.CHAT, "chat", "codex", None, None)
KINDS = ("fixed", "fixed_many", "several", "free", "other", "secret")
ENDS = ("answer", "stop", "finished", "withdrawn", "next", "approval", "background")


def question(kind, n=1, count=1):
    labels = () if kind == "free" else ("Red", "Blue")
    q = inquiries.Inquiry(str(n), "Colour?", labels, labels, kind in ("several", "fixed_many"),
                          not kind.startswith("fixed"))
    return InputTicket(STAGE, q, n, count)


class Questions(DesktopFixture):
    def begin(self, key="enter"):
        w = self.launch("codex", language="en")
        if key != "enter":
            w.save(lambda data: edit_preferences(data, send_key=key))
        w.chat.show_chat(True)
        w.chat.stopped_reason = ""
        w.set_state("running")
        self.addCleanup(self.end, w.chat)
        e = w.composer.editor
        e.setFocus()
        return w, e

    @staticmethod
    def end(page):
        page.end_inquiry()
        page.set_state("idle")

    def test_interrupted_answer_continues_at_its_own_end(self):
        w, e = self.begin()
        QTest.keyClicks(e, "Also add a map.")
        w.chat.handle("inquiry", question("free"))
        field = w.chat.choices.editor
        field.setFocus()
        QTest.keyClicks(field, "Keep the ")
        w.chat.finished(app.CANCELLED, "Disconnected")
        self.assertIs(w.focusWidget(), e)
        QTest.keyClicks(e, "logo")
        self.assertEqual(e.toPlainText(), "Also add a map.\n\nKeep the logo")

    def test_cursor_movement_and_letters_are_never_an_answer(self):
        w, e = self.begin()
        QTest.keyClicks(e, "Use here")
        t = question("fixed")
        w.chat.handle("inquiry", t)
        for _ in range(4):
            QTest.keyClick(e, K.Key_Left)
        QTest.keyClicks(e, "main ")
        QTest.keyClick(e, K.Key_Return)
        self.assertIsNone(t.answer)
        self.assertEqual(w.chat.messages.waiting, "Use main here")
        self.assertTrue(w.chat.messages.early)

    def test_typing_between_questions_and_during_approval(self):
        w, e = self.begin()
        w.chat.handle("inquiry", question("fixed", 1, 3))
        panel = w.chat.choices
        panel.rows[0][0].click()
        card = RetryPrompt(w.chat, STAGE)
        w.chat.present(card, lambda result: None)
        self.assertIs(w.focusWidget(), panel.editor)
        QTest.keyClicks(w.focusWidget(), "Keep the ")
        QTest.keyClick(panel.editor, K.Key_Return)
        card.reject()
        t = question("other", 2, 3)
        w.chat.handle("inquiry", t)
        QTest.keyClicks(panel.editor, "logo")
        QTest.keyClick(panel.editor, K.Key_Return)
        self.assertEqual(t.answer, ["Keep the logo"])
        self.assertFalse(e.has_text)

    def test_side_arrows_choose_and_tab_reaches_own_words(self):
        w, e = self.begin()
        for kind in ("fixed", "several"):
            w.chat.handle("inquiry", question(kind))
            panel = w.chat.choices
            for key, index in ((K.Key_Right, 1), (K.Key_Left, 0)):
                with self.subTest(kind=kind, key=key):
                    QTest.keyClick(w.focusWidget(), key)
                    self.assertEqual(panel.index, index)
            if kind == "fixed":
                self.assertIs(w.focusWidget(), e)
                w.chat.end_inquiry()
        QTest.keyClick(w.focusWidget(), K.Key_Tab)
        self.assertIs(w.focusWidget(), panel.editor)
        QTest.keyClicks(w.focusWidget(), "2 columns")
        QTest.keyClick(w.focusWidget(), K.Key_Left)
        self.assertEqual(panel.editor.toPlainText(), "2 columns")
        self.assertEqual(panel.editor.textCursor().position(), 8)
        self.assertFalse(panel.selected)

    def test_up_moves_in_a_blank_draft_before_it_can_recall(self):
        w, e = self.begin()
        w.chat.handle("inquiry", question("fixed"))
        QTest.keyClicks(e, "Keep the logo")
        QTest.keyClick(e, K.Key_Return)
        QTest.keyClick(e, K.Key_Return, M.ShiftModifier)
        QTest.keyClick(e, K.Key_Up)
        self.assertEqual(e.textCursor().blockNumber(), 0)
        self.assertEqual(e.take(), "\n")
        QTest.keyClick(e, K.Key_Up)
        self.assertEqual(e.toPlainText(), "Keep the logo")

    def test_command_tab_still_completes(self):
        w, e = self.begin()
        QTest.keyClicks(e, "/per")
        w.chat.handle("inquiry", question("fixed"))
        QTest.keyClick(e, K.Key_Tab)
        self.assertEqual(e.toPlainText(), "/permissions")

    def test_permissions_during_approval_between_questions(self):
        w, e = self.begin()
        w.chat.handle("inquiry", question("fixed", 1, 2))
        w.chat.choices.rows[0][0].click()
        card = RetryPrompt(w.chat, STAGE)
        w.chat.present(card, lambda result: None)
        with patch.object(w, "run_command") as run:
            QTest.keyClicks(e, "/permissions")
            QTest.keyClick(e, K.Key_Return)
            run.assert_called_once_with("/permissions")
        card.reject()

    def test_shift_enter_keeps_the_newline_in_the_draft(self):
        w, e = self.begin()
        QTest.keyClicks(e, "One")
        w.chat.handle("inquiry", question("other"))
        QTest.keyClick(e, K.Key_Return, M.ShiftModifier)
        QTest.keyClicks(e, "Two")
        self.assertEqual(e.toPlainText(), "One\nTwo")

    def test_indentation_makes_digits_text(self):
        w, _ = self.begin()
        t = question("other")
        w.chat.handle("inquiry", t)
        f = w.chat.choices.editor
        QTest.keyClicks(f, "  2 columns")
        QTest.keyClick(f, K.Key_Return)
        self.assertEqual(t.answer, ["  2 columns"])

    def test_field_is_a_row_even_when_empty_again(self):
        w, _ = self.begin("ctrl")
        for how in ("end", "down", "click", "erase"):
            with self.subTest(how=how):
                t = question("several")
                w.chat.handle("inquiry", t)
                panel = w.chat.choices
                f = panel.editor
                QTest.keyClick(f, K.Key_Space)
                if how == "end":
                    QTest.keyClick(f, K.Key_End)
                elif how == "down":
                    for _ in panel.rows:
                        QTest.keyClick(f, K.Key_Down)
                elif how == "click":
                    QT.processEvents()
                    QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=f.mapTo(w, f.rect().center()))
                else:
                    QTest.keyClicks(f, "x")
                    QTest.keyClick(f, K.Key_Backspace)
                QTest.keyClicks(f, " 2 columns")
                self.assertEqual(f.toPlainText(), " 2 columns")
                QTest.keyClick(f, K.Key_Return, M.ControlModifier)
                self.assertEqual(t.answer, ["Red", " 2 columns"])
            w.chat.end_inquiry()

    def test_enter_on_empty_field_only_sends_ticked_options(self):
        w, _ = self.begin("ctrl")
        t = question("several")
        w.chat.handle("inquiry", t)
        f = w.chat.choices.editor
        QTest.keyClick(f, K.Key_End)
        QTest.keyClick(f, K.Key_Return)
        self.assertIsNone(t.answer)
        QTest.keyClick(f, K.Key_Up)
        QTest.keyClick(f, K.Key_Space)
        QTest.keyClick(f, K.Key_Down)
        QTest.keyClick(f, K.Key_Return)
        self.assertEqual(t.answer, ["Blue"])

    def test_fixed_question_keeps_messages_and_waiting_shortcuts(self):
        w, e = self.begin()
        p = w.chat
        t = question("fixed")
        p.handle("inquiry", t)
        QTest.keyClicks(w.focusWidget(), "Keep the logo")
        QTest.keyClick(w.focusWidget(), K.Key_Return)
        self.assertIsNone(t.answer)
        self.assertEqual(p.messages.waiting, "Keep the logo")
        QTest.keyClick(e, K.Key_Up)
        self.assertEqual(e.take(), "Keep the logo")
        p.messages.waiting, p.messages.early = "Next", False
        p.show_waiting()
        QTest.keyClick(e, K.Key_Return, M.ControlModifier)
        self.assertTrue(p.handing_over)
        self.assertIsNone(t.answer)

    def test_fixed_question_ctrl_enter_with_an_early_message(self):
        w, e = self.begin()
        t = question("fixed")
        w.chat.handle("inquiry", t)
        QTest.keyClicks(e, "Keep the logo")
        QTest.keyClick(e, K.Key_Return)
        self.assertTrue(w.chat.messages.early)
        self.assertNotIn("↑", w.chat.choices.hint.text())
        QTest.keyClick(e, K.Key_Return, M.ControlModifier)
        self.assertEqual(t.answer, ["Red"])

    def test_fixed_question_arrow_answers_while_typing_a_message(self):
        w, e = self.begin()
        t = question("fixed")
        w.chat.handle("inquiry", t)
        QTest.keyClick(e, K.Key_Down)
        QTest.keyClicks(e, "Draft")
        self.mouse(w.chat.choices.send)
        self.assertEqual(t.answer, ["Blue"])
        self.assertEqual(e.toPlainText(), "Draft")

    def test_selected_and_custom_share_the_send_shortcut(self):
        w, _ = self.begin("ctrl")
        t = question("several")
        w.chat.handle("inquiry", t)
        panel = w.chat.choices
        panel.rows[0][0].click()
        QTest.keyClicks(panel.editor, "Other")
        self.assertIn("Ctrl", panel.hint.text())
        QTest.keyClick(panel.editor, K.Key_Return)
        self.assertIsNone(t.answer)
        QTest.keyClicks(panel.editor, "idea")
        QTest.keyClick(panel.editor, K.Key_Return, M.ControlModifier)
        self.assertEqual(t.answer, ["Red", "Other\nidea"])

    def test_ctrl_enter_sends_the_highlight_or_my_words_with_either_shortcut(self):
        w, e = self.begin()
        for key in ("enter", "ctrl"):
            w.save(lambda data: edit_preferences(data, send_key=key))
            for own in ("", "own words"):
                with self.subTest(key=key, own=own):
                    QTest.keyClicks(e, "Draft")
                    t = question("other")
                    w.chat.handle("inquiry", t)
                    panel = w.chat.choices
                    panel.editor.setFocus()
                    QTest.keyClick(panel.editor, K.Key_Down)
                    QTest.keyClicks(panel.editor, own)
                    self.assertTrue(panel.send.isEnabled())
                    QTest.keyClick(panel.editor, K.Key_Return, M.ControlModifier)
                    self.assertEqual(t.answer, [own or "Blue"])
                    self.assertEqual(e.toPlainText(), "Draft")
                    self.assertEqual(w.chat.state, "running")
                w.chat.end_inquiry()
                e.take()

    def test_reply_starts_at_the_option_text_or_the_hint(self):
        w, _ = self.begin()
        w.resize(w.minimumWidth(), 630)
        for n, kind in enumerate(("other", "free"), 1):
            w.chat.handle("inquiry", question(kind, n, 2))
            panel = w.chat.choices
            field = panel.editor
            for theme, lang in (("light", "en"), ("dark", "ko")):
                w.save(lambda data: edit_preferences(data, theme=theme, language=lang, font_size=21))
                QT.processEvents()
                target = panel.rows[0][0].layout().itemAt(1).widget() if panel.rows else panel.hint
                with self.subTest(kind=kind, theme=theme):
                    start = field.viewport().mapTo(panel, field.cursorRect().topLeft())
                    self.assertEqual(start.x(), target.mapTo(panel, QPoint()).x())
            QTest.keyClicks(field, "Reply")
            panel.send.click()

    def test_ctrl_enter_commits_a_pending_syllable_like_the_send_button(self):
        w, _ = self.begin()
        t = question("free")
        w.chat.handle("inquiry", t)
        field = w.chat.choices.editor
        compose(field, "네")
        self.assertTrue(w.chat.choices.send.isEnabled())
        with patch.object(QT.inputMethod(), "reset", lambda: compose(field, "", "네")):
            QTest.keyClick(field, K.Key_Return, M.ControlModifier)
        self.assertEqual(t.answer, ["네"])

    def test_listed_answer_wins_over_unsent_words(self):
        w, e = self.begin()
        t = question("other")
        w.chat.handle("inquiry", t)
        QTest.keyClicks(w.chat.choices.editor, "Clean")
        w.chat.choices.rows[1][0].click()
        self.assertEqual(t.answer, ["Blue"])
        self.assertEqual(e.toPlainText(), "")

    def test_next_list_only_commits_an_unsent_syllable_and_moves_focus(self):
        w, e = self.begin("ctrl")
        QTest.keyClicks(e, "Draft")
        p = w.chat
        p.handle("inquiry", question("other", 1, 3))
        f = p.choices.editor
        QTest.keyClick(e, K.Key_Tab)
        self.assertIs(w.focusWidget(), f)
        p.choices.rows[1][0].click()
        QTest.keyClicks(f, "Keep ")
        compose(f, "인", "로그")
        with patch.object(QT.inputMethod(), "reset", lambda: compose(f, "", "인")):
            p.handle("inquiry", question("fixed", 2, 3))
        self.assertEqual(e.toPlainText(), "Draft\n\nKeep 로그인")
        self.assertIs(w.focusWidget(), e)
        self.mouse(p.choices.rows[0][0])
        QTest.keyClick(e, K.Key_Tab)
        compose(f, "네")
        t = question("free", 3, 3)
        p.handle("inquiry", t)
        self.assertIs(w.focusWidget(), f)
        self.assertTrue(p.choices.send.isEnabled())
        with patch.object(QT.inputMethod(), "reset", lambda: compose(f, "", "네")):
            p.choices.send.click()
        self.assertEqual(t.answer, ["네"])
        self.assertIs(w.focusWidget(), e)
        self.assertEqual(e.textCursor().position(), len(e.toPlainText()))

    def test_focus_and_redraw_while_approval_waits(self):
        w, e = self.begin()
        p = w.chat
        w.search.setFocus()
        card = RetryPrompt(p, STAGE)
        p.present(card, lambda result: None)
        t = question("several")
        p.handle("inquiry", t)
        self.assertIs(w.focusWidget(), w.search)
        panel = p.choices
        f = panel.editor
        f.setFocus()
        QTest.keyClick(f, K.Key_Down)
        QTest.keyClick(f, K.Key_Space)
        self.assertEqual(panel.selected, {1})
        self.assertTrue(f.empty)
        QTest.keyClicks(f, "other")
        QTest.keyClick(f, K.Key_Return)
        self.assertIsNone(t.answer)
        QTest.keyClick(f, K.Key_Return, M.ControlModifier)
        self.assertIsNone(t.answer)
        card.reject()
        select(f, 1, 4)
        w.save(lambda d: edit_preferences(d, font_size=21, language="ko", theme="dark"))
        self.assertIs(w.focusWidget(), f)
        self.assertEqual(f.textCursor().selectedText(), "the")
        self.assertEqual(f.font().pixelSize(), 21)
        self.assertEqual(panel.selected, {1})
        panel.send.click()
        self.assertEqual(t.answer, ["Blue", "other"])

    def test_focus_on_open_and_escape_from_either_editor(self):
        w, e = self.begin()
        p = w.chat
        for occupied in ("activePopupWidget", "activeModalWidget"):
            with patch.object(QApplication, occupied, return_value=w):
                p.handle("inquiry", question("other"))
                self.assertIs(w.focusWidget(), e)
                p.end_inquiry()
        for draft in ("", "Draft"):
            other = w.create_chat(w.session.cwd)
            e.insertPlainText(draft)
            w.switch_chat(other)
            other.composer.editor.setFocus()
            t = question("free")
            p.handle("inquiry", t)
            self.assertIs(w.focusWidget(), other.composer.editor)
            w.switch_chat(p)
            field = p.choices.editor
            self.assertIs(w.focusWidget(), e if draft else field)
            QTest.keyClicks(field, "More")
            QTest.keyClick(w.focusWidget(), K.Key_Escape)
            self.assertIsNone(t.answer)
            self.assertEqual(p.state, "stopping")
            self.assertEqual(e.take(), (draft + "\n\n" if draft else "") + "More")
            p.session.cancel.clear()
            p.set_state("running")

    def test_question_table(self):
        w, e = self.begin()
        p = w.chat
        other = w.create_chat(w.session.cwd)
        w.pages.addWidget(other)
        for key in ("enter", "ctrl"):
            w.save(lambda d: edit_preferences(d, send_key=key))
            for case in product(KINDS, (1, 3), ("none", "text", "ime", "command"),
                                ("key", "click"), ENDS):
                try:
                    self.row(p, other, e, key, *case)
                except AssertionError as exc:
                    self.fail(f"{key=} {case}: {exc}")
                finally:
                    p.end_inquiry()
                    p.show_chat(False)
                    p.session.cancel.clear()
                    p.state = "running"
                    if e.composing:
                        compose(e, "", "인")
                    e.take()
                    p.refresh_controls()
                    QT.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def row(self, p, other, e, key, kind, count, draft, how, end):
        w = p.host
        p.show_chat(True)
        e.setFocus()
        words = {"none": "", "text": "Draft", "ime": "", "command": "/per"}[draft]
        e.insertPlainText(words)
        if draft == "ime":
            compose(e, "인")
        if kind == "secret":
            batch = [{"id": str(i), "question": "Key?", "isSecret": i == count - 1} for i in range(count)]
            self.assertFalse(inquiries.parse(batch))
            return
        for n in range(1, count + 1):
            t = question("fixed" if end == "next" and n > 1 else kind, n, count)
            fixed = not t.request.custom
            p.handle("inquiry", t)
            panel = p.choices
            body = panel.body
            target = panel.target()
            self.assertFalse(e.isReadOnly())
            self.assertEqual(p.composer.send.property("symbol"), "stop")
            self.assertEqual(panel.editor.isHidden(), fixed)
            if count > 1:
                self.assertIn(f"{n}/{count}", panel.hint.text())
            if n == 1:
                self.assertIs(w.focusWidget(), target if draft == "none" else e)
            if end == "background":
                w.chat = other
                w.pages.setCurrentWidget(other)
                other.composer.editor.setFocus()
                p.refresh_controls()
                self.assertIs(w.focusWidget(), other.composer.editor)
                w.chat = p
                w.pages.setCurrentWidget(p)
            target.setFocus()
            if end == "approval":
                card = RetryPrompt(p, STAGE)
                p.present(card, lambda result: None)
                if not fixed or e.empty:
                    QTest.keyClick(target, K.Key_Return)
                self.assertIsNone(t.answer)
                self.assertFalse(panel.send.isEnabled())
                card.reject()
            if end in ("stop", "finished", "withdrawn"):
                if not fixed:
                    QTest.keyClicks(target, "Reply")
                if end == "stop":
                    p.stop()
                elif end == "finished":
                    p.finished(app.CANCELLED, None)
                else:
                    p.end_inquiry()
                if not fixed:
                    self.assertTrue(e.toPlainText().endswith("Reply"))
                self.assertFalse(t.answer)
                return
            values = []
            click = how == "click" or fixed and not e.empty
            if fixed or kind == "several":
                values.append("Blue")
                if click:
                    self.mouse(panel.rows[1][0])
                else:
                    QTest.keyClick(target, K.Key_Down)
                    if t.request.multiple:
                        QTest.keyClick(target, K.Key_Space)
            if not fixed:
                QTest.keyClicks(target, "Reply")
                values.append("Reply")
            if not (fixed and click and not t.request.multiple):
                if click:
                    self.mouse(panel.send)
                else:
                    QTest.keyClick(target, K.Key_Return, M.ControlModifier if not fixed and key == "ctrl" else M.NoModifier)
            self.assertEqual(t.answer, values)
            self.assertEqual(body.raw, t.request.display())
            self.assertEqual(e.toPlainText(), words)
            if n < count:
                self.assertIs(p.choices, panel)
                QTest.keyClick(panel.editor, K.Key_Return)
                self.assertIsNone(p.inquiry)
        self.assertIsNone(p.choices)
        self.assertIs(w.focusWidget(), e)
