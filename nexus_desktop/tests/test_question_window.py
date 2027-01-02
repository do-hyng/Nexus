"""The one window for questions and messages: what its keys do, and that every word can be read."""
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeyEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QLabel

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests import test_desktop as td
from nexus_desktop.visuals import PathText, Question, apply_style
from nexus_terminal import providers

NO = Qt.KeyboardModifier.NoModifier


class QuestionWindow(td.DesktopFixture):
    def tearDown(self):
        apply_style(td.QT, "light")

    def open(self, *words, **more):
        dialog = Question(self.win, *words, **more)
        self.addCleanup(dialog.deleteLater)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        dialog.show()
        td.QT.processEvents()
        return dialog

    def readable(self, dialog):
        """Nothing is cut off, and what is long scrolls inside its panel."""
        self.assertEqual(dialog.width(), Question.WIDTH)
        self.assertLess(dialog.height(), 480)
        for text in dialog.findChildren(QLabel):
            self.assertGreaterEqual(text.height(), text.heightForWidth(text.width()) if text.wordWrap() else text.sizeHint().height(),
                                    text.text())
            self.assertTrue(dialog.rect().contains(text.mapTo(dialog, text.rect().bottomRight())), text.text())
        for control in filter(None, (dialog.cancel, dialog.apply)):
            self.assertTrue(dialog.rect().contains(control.geometry()))
            self.assertGreaterEqual(control.width(), control.sizeHint().width())

    def test_enter_acts_escape_refuses_and_a_held_key_decides_nothing(self):
        self.launch("codex")
        yes, no = QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected
        for danger, key, result in ((False, Qt.Key.Key_Return, yes), (False, Qt.Key.Key_Escape, no), (True, Qt.Key.Key_Return, no),
                                    (True, Qt.Key.Key_Escape, no), (False, Qt.Key.Key_Enter, yes), (False, Qt.Key.Key_Space, yes)):
            with self.subTest(danger=danger, key=key):
                dialog = self.open("Title", "Question?", "Details", action="Do it", danger=danger)
                start = dialog.cancel if danger else dialog.apply
                self.assertTrue(start.isDefault())
                self.assertIs(dialog.focusWidget(), start)
                for target in (dialog, start):  # the key that opened the window may still be down
                    held = QKeyEvent(QEvent.Type.KeyPress, key, NO, "", True, 1)
                    td.QT.sendEvent(target, held)
                self.assertTrue(dialog.isVisible())
                QTest.keyClick(start, key)
                self.assertFalse(dialog.isVisible())
                self.assertEqual(dialog.result(), result.value)
        dialog = self.open("Title", "Question?", action="Delete", danger=True)
        dialog.apply.click()  # what loses something takes its own step
        self.assertEqual(dialog.result(), yes.value)

    def test_ask_and_tell_give_back_the_answer(self):
        w = self.launch("codex")
        def answer(key):
            def press():
                dialog = td.QT.activeModalWidget()
                seen.append([x.text() for x in dialog.findChildren(QLabel)] + [bool(dialog.apply)])
                QTest.keyClick(dialog, key)
            return press
        show = Question.showEvent
        def hidden(dialog, event):
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
            show(dialog, event)
        for key, want in ((Qt.Key.Key_Return, True), (Qt.Key.Key_Escape, False)):
            seen = []
            with patch.object(Question, "ask", td.ASK), patch.object(Question, "__init__", self.unseen(Question.__init__)):
                QTimer.singleShot(0, answer(key))
                self.assertIs(Question.ask(w, "Title", "Question?", "Details", action="Do it"), want)
            self.assertEqual(seen, [["Question?", "Details", True]])
        seen = []
        with patch.object(Question, "ask", td.ASK), patch.object(Question, "__init__", self.unseen(Question.__init__)):
            QTimer.singleShot(0, answer(Qt.Key.Key_Return))
            td.ASK.__get__(None, Question)(w, "Title", "Only a message", "It is done.")
        self.assertEqual(seen, [["Only a message", "It is done.", False]])

    @staticmethod
    def unseen(start):
        def build(dialog, *words, **more):
            start(dialog, *words, **more)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        return build

    def test_long_words_a_long_address_and_many_files_stay_readable(self):
        w = self.launch("codex")
        address = "https://example.com/" + "a" * 700 + "?q=" + "b" * 200
        files = [f"src/modules/part-{n}/a rather long file name without an end {n}.py" for n in range(60)]
        for theme in ("light", "dark"):
            w.save(lambda d: edit_preferences(d, theme=theme))
            for words, more in ((("Link", "Open it?"), {"lines": [address], "action": "Open"}),
                                (("Files", "Delete the chat and move 60 files to the Recycle Bin?", "It can't be undone here. " * 9),
                                 {"lines": files, "action": "Delete and move", "danger": True}),
                                (("Files", "One?"), {"lines": files[:1], "action": "Yes"}),
                                (("Words", "질문이 아주 길어서 여러 줄로 나뉘는 경우입니다. " * 5, "설명도 길어요. " * 30), {"action": "확인"}),
                                (("Words", "Short", ""), {})):
                with self.subTest(theme=theme, title=words[0], lines=len(more.get("lines", ()))):
                    dialog = self.open(*words, **more)
                    self.readable(dialog)
                    if not more.get("lines"):
                        self.assertIsNone(dialog.lines)
                        continue
                    shown = dialog.lines.widget().findChildren(PathText)
                    self.assertEqual([x.toPlainText() for x in shown], more["lines"])
                    bar = dialog.lines.verticalScrollBar()
                    self.assertEqual(bar.maximum() > 0, len(more["lines"]) > 9 or len(more["lines"][0]) > 600)
                    self.assertLessEqual(dialog.lines.height(), Question.LINES)
                    self.assertEqual(dialog.lines.horizontalScrollBar().maximum(), 0)
                    view = dialog.lines.viewport()
                    for text in shown:  # the scroll bar covers no letter
                        self.assertLessEqual(text.mapTo(view, text.rect().bottomRight()).x(), view.width())
                        self.assertGreaterEqual(text.height(), text.document().size().height())
                    bar.setValue(bar.maximum())
                    td.QT.processEvents()
                    bottom = shown[-1].mapTo(view, shown[-1].rect().bottomLeft()).y()
                    self.assertTrue(view.height() - 12 <= bottom <= view.height() or not bar.maximum(), (bottom, view.height()))

    def test_the_question_before_an_installation_or_update_fits_in_both_languages(self):
        w = self.launch("codex")
        for lang in ("ko", "en"):
            w.save(lambda d: edit_preferences(d, language=lang))
            for name in providers.LABELS:
                for there in (True, False):
                    self.dialog.reset_mock()
                    self.dialog.return_value = False
                    with patch.object(providers, "installed", return_value=there):
                        w.update_provider(name)
                    with self.subTest(lang=lang, name=name, there=there):
                        dialog = self.open(*self.dialog.call_args.args[1:], **self.dialog.call_args.kwargs)
                        self.readable(dialog)
                        self.assertEqual(bool(dialog.lines), not there)
