"""A question takes the place of the input: with the keys and words of the client that asks, and never with the user's draft."""
from itertools import product
import time
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from nexus_desktop import widgets
from nexus_desktop.engine import InputTicket, edit_preferences
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_editor import compose, select
from nexus_terminal import app, inquiries, planner

K, M = Qt.Key, Qt.KeyboardModifier
STAGE = planner.Stage(planner.CHAT, "chat", "codex", None, None)
CLIENTS = ("claude", "codex", "agy")
KINDS = ("fixed", "fixed_many", "several", "free", "other")
ENDS = ("answer", "stop", "finished", "withdrawn", "approval", "background")


def question(kind, n=1, count=1, provider="codex"):
    labels = () if kind == "free" else ("Red", "Blue", "Green")
    q = inquiries.Inquiry(str(n), "Colour?", labels, labels, kind in ("several", "fixed_many"),
                          not kind.startswith("fixed"))
    return InputTicket(planner.Stage(planner.CHAT, "chat", provider, None, None), q, n, count)


class QuestionFixture(DesktopFixture):
    def begin(self, key="enter", language="en"):
        w = self.launch("codex", language=language)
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

    def ask(self, *what, **more):
        """A question that comes while nobody types."""
        p = self.win.chat
        p.composer.editor.typed_at = 0.
        p.handle("inquiry", ticket := question(*what, **more))
        return ticket, p.choices

    def key(self, key, modifiers=M.NoModifier, times=1):
        """To whatever has the keyboard, as in reality."""
        for _ in range(times):
            QTest.keyClick(self.win.focusWidget(), key, modifiers)

    def type(self, text):
        QTest.keyClicks(self.win.focusWidget(), text)

    def again(self):
        """Show the next question of a test in the same window."""
        p = self.win.chat
        p.end_inquiry()
        p.composer.editor.take()
        p.session.cancel.clear()
        p.state = "running"
        p.refresh_controls()


class Place(QuestionFixture):
    def test_the_list_has_the_place_of_the_input_until_it_is_answered(self):
        w, e = self.begin()
        for provider, kind, how in product(CLIENTS, KINDS, ("key", "click", "stop", "finished", "withdrawn")):
            with self.subTest(provider=provider, kind=kind, how=how):
                e.insertPlainText("Also add a map.")
                select(e, 5, 5)
                t, panel = self.ask(kind, provider=provider)
                p = w.chat
                self.assertTrue(p.composer.surface.isHidden())
                self.assertTrue(p.composer.provider.isVisible())  # the model of the next message can still be chosen
                self.assertTrue(panel.isVisible())
                self.assertIs(w.focusWidget(), panel.target())
                self.assertEqual(panel.editor.isVisible(), not kind.startswith("fixed"))
                if kind == "free":
                    self.type("Blue")
                if how == "stop":
                    p.stop()
                elif how == "finished":
                    p.finished(app.CANCELLED, None)
                elif how == "withdrawn":
                    p.end_inquiry()
                elif kind == "free":
                    self.key(K.Key_Return)
                elif how == "click":
                    self.mouse(panel.rows[1][0])
                    if t.request.multiple and provider == "claude":
                        self.mouse(panel.send)
                    elif t.request.multiple:
                        self.key(K.Key_Return)
                else:
                    self.key(K.Key_Down)
                    if t.request.multiple:
                        self.key(K.Key_Space)
                        self.key(K.Key_Return, M.ControlModifier)
                    else:
                        self.key(K.Key_Return)
                self.assertEqual(t.answer, ["Blue"] if how in ("key", "click") else None)
                self.assertIsNone(p.choices)
                self.assertFalse(p.composer.surface.isHidden())
                self.assertIs(w.focusWidget(), e)
                kept = kind == "free" and how not in ("key", "click")  # words that were not sent come back with the draft
                self.assertEqual(e.toPlainText(), "Also add a map." + "\n\nBlue" * kept)
                self.assertEqual(e.textCursor().position(), len(e.toPlainText()) if kept else 5)
            self.again()

    def test_the_input_stays_while_the_user_types_there(self):
        """Keys on their way when a question appears are no answer to it, and neither are the ones right after."""
        for language, provider in product(("en", "ko"), CLIENTS):
            w, e = self.begin(language=language)
            with self.subTest(language=language, provider=provider), patch.object(widgets, "PAUSE", .3):
                p = w.chat
                QTest.keyClicks(e, "Use 1")
                p.handle("inquiry", t := question("other", provider=provider))
                self.assertFalse(p.composer.surface.isHidden())
                self.assertIs(w.focusWidget(), e)
                self.assertEqual(p.choices.hint.text(), "You can answer in a moment")
                for _ in range(4):
                    self.key(K.Key_Left)
                self.type("2 or ")
                self.assertEqual(e.toPlainText(), "U2 or se 1")
                self.key(K.Key_Return)
                self.assertEqual(p.messages.held, ("U2 or se 1",))  # a message, which waits behind the question
                self.assertIsNone(t.answer)
                self.type("map")
                compose(e, "지")
                QTest.qWait(60)
                self.assertFalse(p.composer.surface.isHidden())
                self.wait(lambda: p.composer.surface.isHidden(), 3)
                self.assertIs(w.focusWidget(), p.choices.target())
                self.assertEqual(e.toPlainText(), "map")
                self.type("2")
                self.assertEqual(t.answer, ["Blue"])
                self.assertIs(w.focusWidget(), e)
                compose(e, "", "도")
                self.assertEqual(e.toPlainText(), "map도")
            p.messages.held = ()
            self.end(p)
            w.close()

    def test_an_open_menu_and_every_list_above_the_input_come_first(self):
        w, e = self.begin()
        p = w.chat
        QTest.keyClicks(e, "/per")
        with patch.object(widgets, "PAUSE", 0):
            p.handle("inquiry", t := question("fixed"))
            self.assertFalse(p.composer.surface.isHidden())
            QTest.keyClick(e, K.Key_Tab)
            self.assertEqual(e.toPlainText(), "/permissions")
            QTest.keyClick(e, K.Key_Return)
            self.assertFalse(p.composer.permission_list.isHidden())
            p.swap_input()
            self.assertFalse(p.composer.surface.isHidden())
            self.key(K.Key_Escape)
            self.assertTrue(p.composer.permission_list.isHidden())
            self.assertTrue(p.composer.surface.isHidden())
            # From the selectors below the list as well.
            for open_list, shown in ((w.open_permissions, p.composer.permission_list),
                                     (p.composer.model_list.open, p.composer.model_list)):
                open_list()
                self.assertFalse(shown.isHidden())
                self.assertFalse(p.composer.surface.isHidden())
                self.assertIs(w.focusWidget(), e)
                self.key(K.Key_Escape)
                self.assertTrue(shown.isHidden())
                self.assertTrue(p.composer.surface.isHidden())
                self.assertIs(w.focusWidget(), p.choices)
        self.assertIsNone(t.answer)
        self.assertEqual(p.state, "running")
        self.key(K.Key_3)
        self.assertEqual(t.answer, ["Green"])

    def test_a_click_counts_even_while_the_user_types(self):
        """The list moves when it takes the place of the input. That must not happen between pressing and releasing."""
        w, e = self.begin()
        p = w.chat
        for kind, provider in product(("fixed", "other", "several"), CLIENTS):
            with self.subTest(kind=kind, provider=provider):
                QTest.keyClicks(e, "Draft")
                p.handle("inquiry", t := question(kind, provider=provider))
                panel = p.choices
                self.assertFalse(p.composer.surface.isHidden())
                QT.processEvents()
                point = panel.rows[1][0].mapTo(w, panel.rows[1][0].rect().center())
                QTest.mousePress(w.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
                QT.processEvents()
                QTest.mouseRelease(w.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
                QT.processEvents()
                if kind == "several":
                    self.assertEqual(panel.selected, {1})
                    self.assertTrue(p.composer.surface.isHidden())
                    self.assertIs(w.focusWidget(), panel.editor)
                    self.mouse(panel.editor)
                    self.type("Teal")
                    self.key(K.Key_Return, M.ControlModifier)
                self.assertEqual(t.answer, ["Blue", "Teal"] if kind == "several" else ["Blue"])
                self.assertEqual(e.toPlainText(), "Draft")
                self.assertIs(w.focusWidget(), e)
            self.again()

    def test_nothing_takes_the_keyboard_from_another_place(self):
        w, e = self.begin()
        p = w.chat
        w.search.setFocus()
        t, panel = self.ask("other")
        self.assertTrue(p.composer.surface.isHidden())
        self.assertIs(w.focusWidget(), w.search)
        self.mouse(panel.hint)
        self.assertIs(w.focusWidget(), panel.editor)
        self.again()
        for occupied in ("activePopupWidget", "activeModalWidget"):
            e.setFocus()
            with patch.object(QApplication, occupied, return_value=w):
                t, panel = self.ask("other")
            self.assertTrue(p.composer.surface.isHidden())
            self.assertIs(w.focusWidget(), panel.editor)
            self.again()
        other = w.create_chat(w.session.cwd)
        e.insertPlainText("Draft")
        w.switch_chat(other)
        other.composer.editor.setFocus()
        t, panel = self.ask("free")
        p.handle("inquiry", t := question("free"))
        self.assertIs(w.focusWidget(), other.composer.editor)
        w.switch_chat(p)
        self.assertIs(w.focusWidget(), p.choices.editor)
        self.type("More")
        self.key(K.Key_Escape)
        self.assertIsNone(t.answer)
        self.assertEqual((p.state, e.toPlainText()), ("stopping", "Draft\n\nMore"))


class Keys(QuestionFixture):
    """As recorded in Claude Code 2.1.358, Codex 0.180.0 and Antigravity 1.6.7."""

    def test_one_answer(self):
        w, _ = self.begin()
        for provider, kind in product(CLIENTS, ("fixed", "other")):
            own = {"claude": None, "codex": "None of the above", "agy": None}[provider] if kind == "other" else "Red"
            for keys, answer in (((K.Key_Return,), "Red"), ((K.Key_Enter,), "Red"), ((K.Key_2,), "Blue"),
                                 ((K.Key_Down, K.Key_Return), "Blue"), ((K.Key_Right, K.Key_Return), "Blue"),
                                 ((K.Key_Down, K.Key_Up, K.Key_Return), "Red"), ((K.Key_Down, K.Key_Home, K.Key_Return), "Red"),
                                 ((K.Key_Down, K.Key_Down, K.Key_Return), "Green"), ((K.Key_Space, K.Key_Return), "Red"),
                                 ((K.Key_Down,) * 3 + (K.Key_Return,), own), ((K.Key_Up,) * 2 + (K.Key_Return,), "Green" if kind == "other" else "Blue")):
                with self.subTest(provider=provider, kind=kind, keys=keys):
                    t, panel = self.ask(kind, provider=provider)
                    for key in keys:
                        self.key(key, M.KeypadModifier if key in (K.Key_Enter, K.Key_2) else M.NoModifier)
                    self.assertEqual(t.answer, [answer] if answer else None)
                self.again()

    def test_several_answers(self):
        """Claude Code ticks with Enter too and sends from a row of its own. In Antigravity Enter sends."""
        w, _ = self.begin()
        for provider, more in product(("claude", "agy"), (False, True)):
            with self.subTest(provider=provider, more=more):
                t, panel = self.ask("several", 1, 1 + more, provider=provider)
                self.assertEqual(panel.send.isHidden(), provider == "agy")
                if provider == "claude":
                    self.assertEqual(panel.caption.text(), "Next" if more else "Submit")
                    self.key(K.Key_Return)
                    self.assertEqual((panel.selected, panel.index), ({0}, 0))
                    self.key(K.Key_3)
                    self.assertEqual((panel.selected, panel.index), ({0, 2}, 0))
                    self.key(K.Key_Space)
                    self.assertEqual(panel.selected, {2})
                    self.type("x")
                    self.assertEqual(panel.where(), "text")
                    self.key(K.Key_Return)
                    self.assertEqual(panel.where(), "submit")
                    self.key(K.Key_Down, times=2)
                    self.assertEqual(panel.where(), "submit")
                    self.type("kiwi 2")
                    self.assertEqual((panel.where(), panel.editor.toPlainText()), ("text", "xkiwi 2"))
                    self.assertIsNone(t.answer)
                    self.key(K.Key_Return, times=2)
                    self.assertEqual(t.answer, ["Green", "xkiwi 2"])
                else:
                    self.key(K.Key_Space)
                    self.key(K.Key_3)
                    self.assertEqual((panel.selected, panel.index), ({0, 2}, 2))
                    self.key(K.Key_Down)
                    self.type("kiwi 2")
                    self.key(K.Key_Return)
                    self.assertEqual(t.answer, ["Red", "Green", "kiwi 2"])
            self.again()

    def test_nothing_is_sent_without_an_answer(self):
        for key, provider in product(("enter", "ctrl"), CLIENTS):
            w, _ = self.begin(key)
            for kind in ("several", "free", "other"):
                with self.subTest(key=key, provider=provider, kind=kind):
                    t, panel = self.ask(kind, provider=provider)
                    if kind != "free":
                        self.key(K.Key_End)
                    if kind == "several" and provider == "claude":
                        self.assertEqual(panel.where(), "submit")
                        self.assertFalse(panel.send.isEnabled())
                    if kind != "other" or provider != "codex":  # in Codex the last option is an answer
                        self.key(K.Key_Return)
                        self.key(K.Key_Return, M.ControlModifier)
                        self.key(K.Key_Space)
                        self.key(K.Key_Return, M.ControlModifier)
                    self.assertIsNone(t.answer)
                self.again()
            self.end(w.chat)
            w.close()

    def test_escape(self):
        """It ends the turn in Claude Code and Codex. Antigravity leaves out one question and goes on."""
        w, e = self.begin()
        p = w.chat
        for provider, kind, writing in product(CLIENTS, KINDS, (False, True)):
            if writing and kind.startswith("fixed"):
                continue
            with self.subTest(provider=provider, kind=kind, writing=writing):
                e.insertPlainText("Draft")
                t, panel = self.ask(kind, 1, 2, provider=provider)
                if writing:
                    self.type("Teal")
                self.key(K.Key_Escape)
                if provider == "agy" and writing and kind != "free":  # back to the options first
                    self.assertEqual((panel.where(), panel.index, t.answer), ("option", 0, None))
                    self.assertEqual(panel.editor.toPlainText(), "Teal")
                    self.key(K.Key_Escape)
                self.assertEqual((t.answer, t.event.is_set()), ([], True) if provider == "agy" else (None, True))
                self.assertEqual(p.state, "running" if provider == "agy" else "stopping")
                if provider == "agy":
                    self.assertTrue(p.composer.surface.isHidden())
                    after, panel = self.ask(kind, 2, 2, provider=provider)
                    self.assertTrue(panel.editor.empty)
                    self.type("Lime") if kind == "free" else self.key(K.Key_Home)
                    self.key(K.Key_Return, M.ControlModifier)
                    self.assertEqual(after.answer, ["Lime" if kind == "free" else "Red"])
                self.assertEqual(e.toPlainText(), "Draft" + "\n\nTeal" * (writing and provider != "agy"))
            self.again()

    def test_own_words(self):
        """A letter starts them from anywhere. In them every key is text, digits and arrows too."""
        for key, provider in product(("enter", "ctrl"), CLIENTS):
            w, _ = self.begin(key)
            for start in ((), (K.Key_Down,), (K.Key_End,), (K.Key_Tab,)):
                with self.subTest(key=key, provider=provider, start=start):
                    t, panel = self.ask("other", provider=provider)
                    for k in start:
                        self.key(k)
                    self.type("a 2")
                    self.assertEqual((panel.where(), panel.editor.toPlainText()), ("text", "a 2"))
                    self.key(K.Key_Home)
                    self.key(K.Key_Right)
                    self.type("1")
                    self.key(K.Key_Return, M.ShiftModifier)
                    self.key(K.Key_Up)
                    self.assertEqual(panel.where(), "text")  # the first of two lines
                    self.key(K.Key_Up)
                    self.assertEqual(panel.index, 2)
                    self.key(K.Key_Down)
                    self.assertEqual(panel.where(), "text")
                    if key == "ctrl":
                        self.key(K.Key_Return)
                        self.assertIsNone(t.answer)
                        self.assertEqual(panel.editor.toPlainText().count("\n"), 2)
                        self.assertIn("ctrl+enter", panel.hint.text())
                        self.key(K.Key_Backspace)
                    self.key(K.Key_Return, M.ControlModifier if key == "ctrl" else M.NoModifier)
                    self.assertEqual(t.answer, ["a1\n 2"])
                self.again()
            self.end(w.chat)
            w.close()

    def test_an_unfinished_syllable_is_sent_too(self):
        w, _ = self.begin()
        for kind, provider in product(("free", "other", "several"), CLIENTS):
            with self.subTest(kind=kind, provider=provider):
                t, panel = self.ask(kind, provider=provider)
                field = panel.editor
                self.type("A")
                compose(field, "네")
                self.assertEqual(panel.where(), "text")
                with patch.object(QT.inputMethod(), "reset", lambda: compose(field, "", "네")):
                    self.key(K.Key_Return, M.ControlModifier)
                self.assertEqual(t.answer, ["A네"])
            self.again()

    def test_holding_a_key_answers_once(self):
        w, _ = self.begin()
        from PySide6.QtGui import QKeyEvent
        for kind, key in product(("fixed", "several"), (K.Key_Return, K.Key_1, K.Key_Space)):
            with self.subTest(kind=kind, key=key):
                t, panel = self.ask(kind, 1, 2, provider="claude")
                for _ in range(3):
                    QT.sendEvent(w.focusWidget(), QKeyEvent(QEvent.Type.KeyPress, key, M.NoModifier, "", True))
                self.assertIsNone(t.answer)
                self.assertFalse(panel.selected)
            self.again()


class Words(QuestionFixture):
    def test_every_hint_is_the_one_of_the_client(self):
        """Recorded from the three clients. Left out are keys that Nexus has no use for, such as going back."""
        w, _ = self.begin()
        nav = "↑/↓ to navigate · "
        for provider, kind, n, count, keys, words in (
                ("claude", "other", 1, 1, (), nav + "enter to select · esc to cancel"),
                ("claude", "other", 1, 1, (K.Key_End,), nav + "enter to submit · esc to cancel"),
                ("claude", "several", 1, 1, (), nav + "space to toggle · esc to cancel"),
                ("claude", "several", 1, 1, (K.Key_End,), nav + "enter to confirm · esc to cancel"),
                ("claude", "several", 2, 3, (K.Key_Tab,), "2/3   " + nav + "enter to confirm · esc to cancel"),
                ("codex", "other", 1, 1, (), "enter to submit answer | esc to interrupt"),
                ("codex", "free", 1, 2, (), "1/2   enter to submit answer | esc to interrupt"),
                ("codex", "fixed", 2, 2, (), "2/2   enter to submit all | esc to interrupt"),
                ("agy", "other", 1, 1, (), "↑/↓ navigate · enter select · esc skip"),
                ("agy", "several", 1, 1, (), "↑/↓ navigate · space toggle · enter submit · esc skip"),
                ("agy", "other", 2, 2, (), "2/2   ↑/↓ navigate · enter submit all · esc skip"),
                ("agy", "other", 2, 2, (K.Key_End,), "2/2   enter submit all · esc back"),
                ("agy", "other", 1, 1, (K.Key_End,), "enter submit · esc back"),
                ("agy", "free", 1, 1, (), "enter submit · esc skip")):
            with self.subTest(provider=provider, kind=kind, n=n, count=count, keys=keys):
                t, panel = self.ask(kind, n, count, provider=provider)
                for key in keys:
                    self.key(key)
                self.assertEqual(panel.hint.text(), words)
            self.again()

    def test_signs_and_boxes(self):
        w, _ = self.begin()
        for provider, sign, boxes, other in (("claude", "❯", ("[ ]", "[✔]"), "Type something else"),
                                             ("codex", "›", None, "None of the above"), ("agy", ">", ("[ ]", "[x]"), "Write-in...")):
            with self.subTest(provider=provider):
                t, panel = self.ask("several" if boxes else "other", provider=provider)
                self.assertEqual([c.sign.text() for _, c in panel.rows], [sign, "", ""])
                self.assertEqual([c.number.text() for _, c in panel.rows], ["1.", "2.", "3."])
                self.assertEqual((panel.own_columns.number.text(), panel.editor.placeholderText()), ("4.", other))
                if boxes:
                    self.key(K.Key_2)
                    self.assertEqual([c.tick.text() for _, c in panel.rows], [boxes[0], boxes[1], boxes[0]])
                    self.assertEqual(panel.own_columns.tick.isVisible(), provider == "claude")
                    self.type("x")
                    self.assertEqual(panel.own_columns.tick.text(), boxes[1])
                else:
                    self.assertFalse(panel.rows[0][1].tick.isVisible())
            self.again()


class Course(QuestionFixture):
    def test_several_questions_one_after_another(self):
        """Each answer appears below its question, which no longer lists the options. A skipped one says so."""
        w, e = self.begin()
        p = w.chat
        for provider in CLIENTS:
            with self.subTest(provider=provider):
                first, panel = self.ask("other", 1, 3, provider=provider)
                self.key(K.Key_2)
                self.type("Te")  # typed before the next question has appeared
                second, again = self.ask("other", 2, 3, provider=provider)
                self.assertIs(again, panel)
                self.assertEqual((panel.where(), panel.editor.toPlainText()), ("text", "Te"))
                self.type("al")
                self.key(K.Key_Return)
                third, _ = self.ask("fixed", 3, 3, provider=provider)
                self.assertIs(w.focusWidget(), panel)
                self.key(K.Key_Return)
                self.assertEqual([t.answer for t in (first, second, third)], [["Blue"], ["Teal"], ["Red"]])
                self.assertTrue(e.empty)
                self.assertIs(w.focusWidget(), e)
            self.again()

    def test_words_for_the_next_question_survive_one_without_a_place_for_them(self):
        w, e = self.begin()
        QTest.keyClicks(e, "Draft")
        first, panel = self.ask("other", 1, 3)
        self.key(K.Key_2)
        self.type("Keep ")
        second, _ = self.ask("fixed", 2, 3)
        self.assertIs(w.focusWidget(), panel)
        self.key(K.Key_1)
        self.assertEqual(second.answer, ["Red"])
        third, _ = self.ask("free", 3, 3)
        self.assertEqual(panel.editor.toPlainText(), "Keep ")
        self.type("it")
        self.key(K.Key_Escape)
        self.assertEqual(e.toPlainText(), "Draft\n\nKeep it")

    def test_an_approval_comes_before_an_answer(self):
        w, e = self.begin()
        p = w.chat
        for provider, kind in product(CLIENTS, ("fixed", "other", "several")):
            with self.subTest(provider=provider, kind=kind):
                card = RetryPrompt(p, STAGE)
                p.present(card, lambda result: None)
                t, panel = self.ask(kind, provider=provider)
                panel.target().setFocus()
                self.key(K.Key_Down)
                if kind == "several":
                    self.key(K.Key_Space)
                if kind != "fixed":
                    self.type("other")
                self.key(K.Key_Return)
                self.key(K.Key_Return, M.ControlModifier)
                panel.rows[0][0].click() if kind != "several" else None
                self.assertIsNone(t.answer)
                self.assertEqual(panel.hint.text(), "You can answer in a moment")
                card.reject()
                self.assertNotEqual(panel.hint.text(), "You can answer in a moment")
                self.assertTrue(p.composer.surface.isHidden())
                if kind != "fixed":
                    select(panel.editor, 1, 4)
                    w.save(lambda d: edit_preferences(d, font_size=21, language="ko", theme="dark"))
                    self.assertEqual(panel.editor.textCursor().selectedText(), "the")
                    self.assertEqual(panel.editor.font().pixelSize(), 21)
                panel.target().setFocus()
                self.key(K.Key_Return, M.ControlModifier)
                self.assertEqual(t.answer, {"fixed": ["Blue"], "other": ["other"], "several": ["Blue", "other"]}[kind])
            self.again()

    def test_ticks_and_words_survive_a_new_language_theme_and_size(self):
        w, e = self.begin()
        for provider in ("claude", "agy"):
            with self.subTest(provider=provider):
                t, panel = self.ask("several", provider=provider)
                self.key(K.Key_2)
                self.type("Teal")
                for change in (dict(language="ko"), dict(theme="dark"), dict(font_size=18), dict(language="en", theme="light")):
                    w.save(lambda d: edit_preferences(d, **change))
                    self.assertIs(w.chat.choices, panel)
                    self.assertIs(w.focusWidget(), panel.editor)
                    self.assertEqual((panel.selected, panel.editor.toPlainText(), panel.where()), ({1}, "Teal", "text"))
                self.key(K.Key_Return, M.ControlModifier)
                self.assertEqual(t.answer, ["Blue", "Teal"])
            self.again()

    def test_secret_questions_are_never_shown(self):
        for count in (1, 3):
            batch = [{"id": str(i), "question": "Key?", "isSecret": i == count - 1} for i in range(count)]
            self.assertFalse(inquiries.parse(batch))

    def test_question_table(self):
        w, e = self.begin()
        p = w.chat
        other = w.create_chat(w.session.cwd)
        w.pages.addWidget(other)
        for key in ("enter", "ctrl"):
            w.save(lambda d: edit_preferences(d, send_key=key))
            for case in product(CLIENTS, KINDS, (1, 3), ("none", "text", "ime", "command"), ("key", "click"), ENDS):
                if case[-1] != "answer" and case[2] == 1 or case[-1] in ("stop", "finished", "withdrawn") and case[-2] == "click":
                    continue  # the same as another row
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

    def row(self, p, other, e, key, provider, kind, count, draft, how, end):
        w = p.host
        p.show_chat(True)
        e.setFocus()
        words = {"none": "", "text": "Draft", "ime": "", "command": "/per"}[draft]
        e.insertPlainText(words)
        if draft == "ime":
            compose(e, "인")
        for n in range(1, count + 1):
            e.typed_at = time.monotonic() if n == 1 and words else 0.
            t = question(kind, n, count, provider)
            fixed, many = not t.request.custom, t.request.multiple
            p.handle("inquiry", t)
            panel = p.choices
            if n == 1:
                self.assertEqual(p.composer.surface.isHidden(), not words)
                self.assertIs(w.focusWidget(), e if words else panel.target())
                p.composer.commands.hide()
                e.typed_at = 0.
                p.swap_input()
            self.assertTrue(p.composer.surface.isHidden())
            self.assertIs(w.focusWidget(), panel.target())
            self.assertEqual(panel.editor.isHidden() or panel.own.isHidden(), fixed)
            if count > 1:
                self.assertIn(f"{n}/{count}", panel.hint.text())
            if end == "background":
                w.chat = other
                w.pages.setCurrentWidget(other)
                other.composer.editor.setFocus()
                p.refresh_controls()
                self.assertIs(w.focusWidget(), other.composer.editor)
                w.chat = p
                w.pages.setCurrentWidget(p)
                p.focus_editor()
            target = panel.target()
            target.setFocus()
            if end == "approval":
                card = RetryPrompt(p, STAGE)
                p.present(card, lambda result: None)
                QTest.keyClick(target, K.Key_Return, M.ControlModifier)
                self.assertIsNone(t.answer)
                card.reject()
                target.setFocus()
            if end in ("stop", "finished", "withdrawn"):
                if not fixed:
                    QTest.keyClicks(target, "Reply")
                if end == "stop":
                    p.stop()
                elif end == "finished":
                    p.finished(app.CANCELLED, None)
                else:
                    p.end_inquiry()
                self.assertEqual(e.toPlainText(), words if fixed else words + "\n\n" * (draft != "none") + "Reply")
                self.assertFalse(t.answer)
                self.assertFalse(p.composer.surface.isHidden())
                return
            values, typed = [], many or kind == "free"
            if kind != "free":
                values.append("Blue")
                if how == "click":
                    self.mouse(panel.rows[1][0])
                else:
                    QTest.keyClick(target, K.Key_2)
            if typed and not fixed:
                QTest.keyClicks(target, "Reply")
                values.append("Reply")
            if many and provider == "claude" and how == "click":
                self.mouse(panel.send)
            elif many or kind == "free":
                QTest.keyClick(target, K.Key_Return, M.ControlModifier)
            self.assertEqual(t.answer, values)
            self.assertEqual(e.toPlainText(), words)
            if n < count:
                self.assertIs(p.choices, panel)
                QTest.keyClick(panel.target(), K.Key_Return)
                self.assertIsNone(p.inquiry)
        self.assertIsNone(p.choices)
        self.assertFalse(p.composer.surface.isHidden())
        self.assertIs(w.focusWidget(), e)
