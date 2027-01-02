"""Where a question stands: right above its choices while it is open, and above its answer from then on."""
from itertools import product
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from nexus_desktop import room
from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_waiting
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_question_geometry import settle
from nexus_desktop.widgets import TextView


class QuestionPosition(DesktopFixture):
    def test_copy_includes_options_while_open_after_answer_or_stop_and_on_reopening(self):
        def check(request, stage):
            settle()
            body = next(v for v in w.chat.thread_view.findChildren(TextView)
                        if v.isVisible() and request.text in v.raw)
            button = next(b for b in body.parentWidget().findChildren(QPushButton)
                          if b.property("symbol") in ("copy", "check"))
            w.chat.thread_area.ensureWidgetVisible(button)
            settle()
            with patch("nexus_desktop.widgets.QApplication.clipboard") as board:
                self.mouse(button)
            with self.subTest(provider=name, stage=stage, question=request.text):
                # Without an answer the options still matter. Before it, the list below shows them.
                open_end = stage == "stopped" or stage == "reopened" and request is second
                self.assertEqual(body.raw, request.display() if open_end else request.text)
                board.return_value.setText.assert_called_once_with(request.display())

        second = None
        for name in ("codex", "claude", "agy"):
            self.state(**{name: {"mode": "native_question"}})
            w = self.launch(name, language="en")
            self.activate_window()
            self.send("Build a home page", provider=name)
            p = w.chat
            self.wait(lambda: p.inquiry)
            sid, first = w.active_id, p.inquiry.request
            check(first, "open")
            self.mouse(p.choices.rows[1][0])
            self.wait(lambda: p.inquiry and p.inquiry.current == 2)
            second = p.inquiry.request
            check(first, "answered")
            check(second, "open")
            w.stop()
            self.idle()
            check(second, "stopped")
            w.new()
            self.idle()
            w.restore(sid)
            self.idle()
            check(first, "reopened")
            check(second, "reopened")
            w.close()
            self.wait(lambda: w.bus.closed)

    def check_order(self, text, typed=False):
        """The window shows a message where the client got it. Another AI reads the words in the order they were typed."""
        words = ["Design a site", "Which style?", "Indigo", "Which pages?", "Gallery", "Finished pages"]
        words.insert(1 if typed else 5, "Extra request 1.")
        self.assertEqual([text.count(word) for word in words], [1] * len(words), text)
        self.assertEqual(sorted(words, key=text.index), words)

    def test_both_questions_stay_readable_above_their_choices(self):
        self.state(claude={"mode": "native_question", "text": "Finished pages", "await_addition_at": [1], "wait_for_release": True})
        w = self.launch("claude", language="en")
        self.activate_window()
        for size, lines in product(((935, 630), (1200, 800)), (1, 6, 40)):
            w.resize(*size)
            w.new()
            self.idle()
            p = w.chat
            before, release = len(self.turns()), self.bin / "release"
            p.composer.editor.setPlainText("Design a site")
            self.mouse(p.composer.editor)
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
            self.wait(lambda: len(self.turns()) > before and p.accept)
            p.composer.editor.setPlainText("\n".join(f"Extra request {n + 1}." for n in range(lines)))
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
            release.touch()
            for n, answer in enumerate(("Indigo", "Gallery"), 1):
                self.wait(lambda: p.inquiry and p.inquiry.current == n)
                settle()
                with self.subTest(size=size, lines=lines, question=n):
                    body, top = p.asked_in.body, lambda w: w.mapTo(p, QPoint()).y()
                    cursor = QTextCursor(body.document())
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                    line = body.cursorRect(cursor)
                    self.assertTrue(body.viewport().visibleRegion().boundingRect().contains(line))
                    self.assertLessEqual(top(p.thread_area) + p.thread_area.height(), top(p.choices))
                    self.assertTrue(p.queue.isVisible())
                    self.assertLessEqual(top(p.choices) + p.choices.height(), top(p.queue))
                self.mouse(p.choices.editor)
                QTest.keyClicks(p.choices.editor, answer)
                QTest.keyClick(p.choices.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
            self.idle()
            release.unlink()
            settle()
            self.check_order(test_waiting.Waiting.shown(self))
            turn, = Archive.read(w.session)[0]
            self.check_order("\n".join(text for _, text in room.messages(turn)), typed=True)
            sid = w.active_id
            w.new()
            self.idle()
            w.restore(sid)
            self.idle()
            settle()
            self.check_order(test_waiting.Waiting.shown(self))
