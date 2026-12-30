"""One physical double click can land on two different requests at the same position."""
from itertools import product

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtTest import QTest

from nexus_desktop.permission_ui import RetryPrompt, ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_editor import select
from nexus_desktop.tests.test_question_flow import STAGE, question
from nexus_desktop.tests.test_question_geometry import settle
from nexus_terminal.approvals import ToolRequest


class Press(QObject):
    def eventFilter(self, obj, event):
        if event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.kind = event.type()
        return False


class DoubleClick(DesktopFixture):
    def begin(self):
        w = self.launch("claude", language="en")
        w.resize(1100, 760)
        self.activate_window()
        w.chat.show_chat(True)
        w.chat.set_state("running")
        self.addCleanup(w.chat.set_state, "idle")
        return w.chat

    def first(self, button):
        settle()
        pos = button.mapTo(self.win, button.rect().center())
        self.mouse(button)
        return pos

    def second(self, target, pos, gap):
        QTest.qWait(gap)
        hit = self.win.childAt(pos)
        self.assertTrue(hit is target or target.isAncestorOf(hit))
        watch = Press()
        handle = self.win.windowHandle()
        handle.installEventFilter(watch)  # Observe Qt's classification before dispatch to any widget.
        double = gap < 500
        # QTest advances its internal clock past the double-click interval on release.
        # Have Qt classify the second press, including when its target has changed.
        interval = QT.doubleClickInterval()
        try:
            QT.setDoubleClickInterval(5000 if double else 500)
            QTest.mouseClick(handle, Qt.MouseButton.LeftButton, pos=pos)
        finally:
            QT.setDoubleClickInterval(interval)
            handle.removeEventFilter(watch)
        self.assertEqual(watch.kind, QEvent.Type.MouseButtonDblClick if double else QEvent.Type.MouseButtonPress)

    def decide(self, p, action, focus):
        p.handle("inquiry", question("other", 1, 2))
        panel = p.choices
        if action == "arrow":
            panel.editor.setPlainText("Blue")
            button = panel.send
        elif action == "option":
            button = panel.rows[0][0]
        else:
            if action in ("retry", "cancel"):
                card = RetryPrompt(p, STAGE)
                button = card.yes if action == "retry" else card.no
            else:
                req = ToolRequest("claude", "command", ".", "git status", "", ("command",))
                card = ToolPrompt(p, req, can_repeat=True)
                button = getattr(card, action)
            p.present(card, lambda allowed: None)
        field = {"input": p.composer.editor, "reply": panel.editor, "search": self.win.search}[focus]
        field.setFocus()
        self.assert_focus(field)
        pos = self.first(button)
        self.assertIsNone(p.prompt)
        if action in ("arrow", "option"):
            self.assertIsNone(p.inquiry)
            p.handle("inquiry", question("other", 2, 2))
        return pos

    @staticmethod
    def word_position(view, word):
        cursor = view.textCursor()
        cursor.setPosition(view.toPlainText().index(word) + 2)
        return view.viewport().mapTo(view.window(), view.cursorRect(cursor).center())

    def test_same_viewport_double_click_selects_a_word(self):
        p = self.begin()
        band = p.append_message({"text": "The build passed", "provider": "claude"})
        answer = band.itemAt(1).widget().body
        p.handle("inquiry", question("other"))
        self.addCleanup(p.end_inquiry)
        draft, reply = p.composer.editor, p.choices.editor
        draft.setPlainText("Change the logo")
        reply.setPlainText("Use blue instead")
        settle()
        for view, word in ((answer, "build"), (draft, "logo"), (reply, "blue")):
            with self.subTest(word=word):
                pos = self.word_position(view, word)
                self.assertIs(self.win.childAt(pos), view.viewport())
                QTest.mouseDClick(self.win.windowHandle(), Qt.MouseButton.LeftButton, pos=pos)
                self.assert_focus(view)
                self.assertEqual(view.textCursor().selectedText(), word)

    def test_second_press_on_a_different_widget_does_nothing(self):
        p = self.begin()
        w, draft = self.win, p.composer.editor
        w.resize(1200, 960)
        handle = w.windowHandle()
        origin = handle.position()
        actions = ("yes", "repeat", "no", "option", "arrow", "retry", "cancel")
        for action, under, focus in product(actions, ("blank", "answer", "input", "question"),
                                            ("input", "reply", "search")):
            with self.subTest(action=action, under=under, focus=focus):
                try:
                    draft.setPlainText("Keep this message")
                    select(draft, 0, 4)
                    w.search.setText("Find")
                    pos = self.decide(p, action, focus)
                    panel = p.choices
                    band = p.append_message({"text": "Answer with several words", "provider": "claude"})
                    answer = band.itemAt(1).widget().body
                    settle()
                    if under == "blank":
                        target = p.thread_view
                        local = target.mapTo(w, QPoint(3, 5))
                    elif under == "question":
                        target = panel
                        local = panel.mapTo(w, QPoint(3, panel.editor.geometry().center().y()))
                    else:
                        view, word = (draft, "this") if under == "input" else (answer, "with")
                        target, local = view.viewport(), self.word_position(view, word)
                    # Put each possible replacement under the same screen point without
                    # relying on the font or the exact position of the previous button.
                    handle.setPosition(origin + pos - local)
                    self.assertIs(w.childAt(local), target)
                    focused = w.focusWidget()

                    def state():
                        return (w.search.text(), w.search.cursorPosition(), w.search.selectedText(),
                                panel.index, panel.selected.copy(), p.inquiry,
                                [(e.toPlainText(), e.textCursor().anchor(), e.textCursor().position())
                                 for e in (draft, panel.editor, answer)])

                    before = state()
                    self.second(target, local, 0)
                    self.assertEqual(state(), before)
                    self.assert_focus(focused)
                finally:
                    handle.setPosition(origin)
                    if p.prompt:
                        p.prompt.reject()
                    p.end_inquiry()
                    p.show_chat(False)
                    p.show_chat(True)

    def test_two_approvals(self):
        p = self.begin()
        for gap, name in product((60, 180, 400, 700), ("yes", "repeat", "no")):
            with self.subTest(gap=gap, name=name):
                decisions = []
                try:
                    for command in ("git status", "git diff"):
                        req = ToolRequest("claude", "command", ".", command, "", ("command",))
                        card = ToolPrompt(p, req, can_repeat=True)
                        p.present(card, decisions.append)
                        if not decisions:
                            pos = self.first(getattr(card, name))
                            self.assertEqual(decisions, [name != "no"])
                        else:
                            self.second(getattr(card, name), pos, gap)
                    self.assertEqual(decisions, [name != "no"] * (2 if gap == 700 else 1))
                finally:
                    if p.prompt:
                        p.prompt.reject()

    def test_answers_and_checkboxes(self):
        p = self.begin()
        for gap, action in product((60, 180, 400, 700), ("send", "option", "several")):
            with self.subTest(gap=gap, action=action):
                first = question("several" if action == "several" else "other", 1, 2)
                p.handle("inquiry", first)
                panel = p.choices
                try:
                    if action == "send":
                        QTest.keyClicks(panel.editor, "blue")
                    pos = self.first(panel.send if action == "send" else panel.rows[0][0])
                    if action == "several":
                        self.assertEqual(panel.selected, {0})
                        self.second(panel.rows[0][0], pos, gap)
                        self.assertEqual(panel.selected, set() if gap == 700 else {0})
                    else:
                        self.assertEqual(first.answer, ["blue" if action == "send" else "Red"])
                        following = question("other", 2, 2)
                        p.handle("inquiry", following)
                        self.second(panel.send if action == "send" else panel.rows[0][0], pos, gap)
                        self.assertEqual(following.answer, ["Red"] if gap == 700 else None)
                finally:
                    p.end_inquiry()
