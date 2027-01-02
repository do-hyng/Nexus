"""Incoming questions must not damage the draft or change what the user edits next."""
from itertools import product
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QInputMethodEvent, QKeyEvent, QTextCursor
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests import test_typing
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.widgets import Editor


def select(editor, start, end):
    cursor = editor.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)


def compose(editor, preedit, words=""):
    event = QInputMethodEvent(preedit, [])
    event.setCommitString(words)
    QT.sendEvent(editor, event)


class Editing(TestCase):
    def test_take_and_give_back(self):
        for action, content, composing in product(("take", "return"), ("empty", "text", "selected", "undo"),
                                                  (False, True)):
            with self.subTest(action=action, content=content, composing=composing):
                editor = Editor()
                if content != "empty":
                    QTest.keyClicks(editor, "Use red")
                    if content == "selected":
                        select(editor, 7, 4)
                    if content == "undo":
                        editor.undo()
                if composing:
                    compose(editor, "인")
                cursor = editor.textCursor()
                selection = cursor.selectedText()
                before = editor.toPlainText()
                expected = before[:cursor.position()] + ("인" if composing else "") + before[cursor.position():]
                if action == "return":
                    editor.give_back("Earlier")
                    self.assertEqual(editor.composing, composing)
                    if composing:
                        compose(editor, "", "인")
                    self.assertEqual(editor.toPlainText(), "Earlier" + ("\n\n" + expected if expected else ""))
                    self.assertEqual(editor.textCursor().selectedText(), selection)
                    if not expected:
                        QTest.keyClicks(editor, " more")
                        editor.undo()
                        self.assertEqual(editor.toPlainText(), "Earlier")
                    continue

                def reset():
                    compose(editor, "", editor.textCursor().block().layout().preeditAreaText())

                with patch.object(QT.inputMethod(), "reset", reset):
                    self.assertEqual(editor.take(), expected)
                self.assertEqual(editor.toPlainText(), "")
                self.assertFalse(editor.composing)
                self.assertFalse(editor.document().isUndoAvailable())

    def test_returned_answer_preserves_selection_or_continues_at_end(self):
        for follow in (True, False):
            editor = Editor()
            QTest.keyClicks(editor, "Use red")
            select(editor, 4, 7)
            editor.append_reply("New", follow)
            QTest.keyClicks(editor, "blue")
            self.assertEqual(editor.toPlainText(), "Use red\n\nNewblue" if follow else "Use blue\n\nNew")


class LineHeight(DesktopFixture):
    def measure(self):
        """Where the conversation ends and where the input and its first line stand."""
        p = self.win.chat
        for _ in range(6):
            QT.processEvents()
        field = p.composer.editor
        line = field.document().firstBlock().layout().lineAt(0)
        top = field.blockBoundingGeometry(field.document().firstBlock()).translated(field.contentOffset()).top()
        baseline = field.viewport().mapTo(p, QPoint()).y() + top + line.y() + line.ascent()
        return p.thread_area.height(), field.mapTo(p, QPoint()).y(), field.height(), round(baseline)

    def test_nothing_moves_when_the_user_changes_the_script(self):
        """The font for Hangul can stand taller than the one for Latin. The first syllable pushed the conversation up."""
        for size in (13, 15, 21):
            w = self.launch("codex", language="en")
            w.save(lambda d, size=size: edit_preferences(d, font_size=size))
            w.chat.show_chat(True)
            field = w.composer.editor
            for before in ("", "one\n", "one\n\ub458\n"):
                field.setPlainText(before)
                expected = self.measure()
                for text in ("a", "!@#", "\uac00", "a\uac00", "\uac00a!"):
                    with self.subTest(size=size, before=before, text=text):
                        field.setPlainText(before + text)
                        self.assertEqual(self.measure(), expected)
                with self.subTest(size=size, before=before, composing=True):
                    field.setPlainText(before)
                    field.moveCursor(QTextCursor.MoveOperation.End)
                    compose(field, "\u3131")  # the first key of a syllable that is not finished yet
                    self.assertEqual(self.measure(), expected)
                    compose(field, "", "\uac00")
                    self.assertEqual(self.measure(), expected)
            field.clear()
            w.close()


class FocusAndDraft(DesktopFixture):
    def test_holding_escape_until_completion_never_loses_or_sends_the_draft(self):
        for name in ("codex", "claude", "agy"):
            with self.subTest(name=name):
                w = self.launch(name)
                gate = test_typing.Typing.pause(self, w.session, "execute_gui")
                self.send("First task", provider=name)
                self.wait(lambda: w.state == "running")
                editor = w.composer.editor
                QTest.keyClicks(editor, "Unsent draft")
                before = len(self.turns(name))

                def hold():
                    QT.sendEvent(editor, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier, "", True))

                self.escape()
                self.assertEqual(w.state, "stopping")
                hold()
                gate.set()
                self.idle()
                hold()
                self.escape()  # and once more, when nothing runs any longer
                self.assertEqual((w.state, editor.toPlainText()), ("idle", "Unsent draft"))
                self.assertEqual(len(self.turns(name)), before)
                self.enter()
                self.idle()
                self.assertEqual(len(self.turns(name)), before + 1)
                self.assertFalse(editor.toPlainText())
                w.close()

    def test_selection_and_undo_survive_two_questions(self):
        self.state(claude={"mode": "native_question"})
        w = self.launch("claude")
        gate = test_typing.Typing.pause(self, w.session, "execute_gui")
        self.send("Design the page", provider="claude")
        self.wait(lambda: w.state == "running")
        editor = w.composer.editor
        QTest.keyClicks(editor, "Use red buttons!")
        QTest.keyClick(editor, Qt.Key.Key_Backspace)
        select(editor, 4, 7)
        gate.set()
        self.wait(lambda: w.chat.inquiry)
        field = w.chat.choices.target()
        QTest.keyClick(field, Qt.Key.Key_Down)
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        field = w.chat.choices.editor
        QTest.keyClicks(field, "Gallery")
        QTest.keyClick(field, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.idle()
        QTest.keyClicks(editor, "blue")
        self.assertEqual(editor.toPlainText(), "Use blue buttons")
        editor.undo()
        editor.undo()
        self.assertEqual(editor.toPlainText(), "Use red buttons!")

    def test_the_keyboard_stays_in_the_input_in_the_folder_queue(self):
        self.state(codex={"mode": "ask"})
        w = self.launch("codex")
        self.private_folder()
        self.send("Work on the project", provider="codex")
        self.wait(lambda: w.prompt)
        first = w.chat
        try:
            w.new()
            self.wait(lambda: w.state == "idle")
            editor = w.composer.editor
            QTest.keyClicks(editor, "Draw a form")
            self.enter()
            self.wait(lambda: w.state == "queued")
            self.assertIs(w.focusWidget(), editor)
            QTest.keyClicks(w.focusWidget(), "Keep ")
            self.assertEqual((editor.toPlainText(), w.state), ("Keep ", "queued"))
            self.escape()
            self.assertIs(w.focusWidget(), editor)
            self.assertEqual(editor.toPlainText(), "Draw a form\n\nKeep ")
        finally:
            if w.state == "queued":
                w.stop()
            if first.prompt:
                first.prompt.no.click()
            self.wait(lambda: not w.has_work())
