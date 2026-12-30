"""Only an unanswered question belongs below the waiting message."""
from itertools import product

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from nexus_desktop import room
from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_waiting
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_question_geometry import settle
from nexus_desktop.widgets import TextView


class QuestionPosition(DesktopFixture):
    def test_copy_includes_options_while_open_after_answer_or_stop_and_on_reopening(self):
        if QT.platformName() != "offscreen":
            self.skipTest("Keep the desktop clipboard untouched")

        def check(request, stage):
            settle()
            body = next(v for v in w.chat.thread_view.findChildren(TextView)
                        if v.isVisible() and request.text in v.raw)
            button = next(b for b in body.parentWidget().findChildren(QPushButton)
                          if b.property("symbol") in ("copy", "check"))
            w.chat.thread_area.ensureWidgetVisible(button)
            settle()
            QT.clipboard().clear()
            self.mouse(button)
            with self.subTest(provider=name, stage=stage, question=request.text):
                self.assertEqual(body.raw, request.text if stage == "open" else request.display())
                self.assertEqual(QT.clipboard().text(), request.display())

        for name in ("codex", "claude"):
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
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Escape)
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

    def check_order(self, text):
        words = ["Design a site", "Which style?", "Indigo", "Which pages?", "Gallery",
                 "Extra request 1.", "Finished pages"]
        self.assertEqual([text.count(word) for word in words], [1] * len(words), text)
        self.assertEqual(sorted(words, key=text.index), words)

    def test_both_questions_stay_readable_above_their_choices(self):
        self.state(claude={"mode": "native_question", "text": "Finished pages", "delay": .6})
        w = self.launch("claude", language="en")
        self.activate_window()
        for size, lines in product(((935, 630), (1200, 800)), (1, 6, 40)):
            w.resize(*size)
            w.new()
            self.idle()
            p = w.chat
            p.composer.editor.setPlainText("Design a site")
            self.mouse(p.composer.send)
            self.wait(lambda: p.inquiry)
            self.mouse(p.composer.editor)
            p.composer.editor.setPlainText("\n".join(f"Extra request {n + 1}." for n in range(lines)))
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
            for n, answer in enumerate(("Indigo", "Gallery"), 1):
                self.wait(lambda: p.inquiry and p.inquiry.current == n)
                settle()
                with self.subTest(size=size, lines=lines, question=n):
                    body = p.choices.body
                    cursor = QTextCursor(body.document())
                    cursor.movePosition(QTextCursor.MoveOperation.End)
                    line = body.cursorRect(cursor)
                    self.assertTrue(body.viewport().visibleRegion().boundingRect().contains(line))
                    self.assertLess(p.waiting.mapTo(p, QPoint(0, p.waiting.height())).y(),
                                    body.mapTo(p, QPoint()).y())
                self.mouse(p.choices.editor)
                QTest.keyClicks(p.choices.editor, answer)
                self.mouse(p.choices.send)
            self.idle()
            settle()
            self.check_order(test_waiting.Waiting.shown(self))
            turn, = Archive.read(w.session)[0]
            self.check_order("\n".join(text for _, text in room.messages(turn)))
            sid = w.active_id
            w.new()
            self.idle()
            w.restore(sid)
            self.idle()
            settle()
            self.check_order(test_waiting.Waiting.shown(self))
