"""Answering and approving in a short window while a long message waits."""
from dataclasses import replace
from itertools import product
from unittest import SkipTest

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.permission_ui import RetryPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_question_flow import STAGE, question


OPTIONS = (
    "Summary — List the highlights above the table and link each project to the full report.",
    "Table — Show sortable columns for activity, completion date and contributors.",
    "Cards — Display each project in a two-column grid with a brief overview.",
    "Full report — Include the complete text of the reports, with the most recent changes first.",
)
TEXTS = ("", "One line", "\n".join(f"Line {n}" for n in range(40)))


def settle():
    # A resize can post another layout request when a scrollbar appears.
    for _ in range(4):
        QT.processEvents()


def paste(editor, text):
    if QT.platformName() != "offscreen":
        raise SkipTest("Keep the desktop clipboard untouched")
    QT.clipboard().setText(text)
    editor.paste()


class QuestionGeometry(DesktopFixture):
    def visible(self, widget, name):
        self.assertTrue(widget.isVisible() and not widget.rect().isEmpty(), name)
        self.assertEqual(widget.visibleRegion().boundingRect(), widget.rect(), name)

    def panel_visible(self, panel):
        self.visible(panel.editor, "answer")
        self.visible(panel.hint, "hint")
        self.visible(panel.send, "arrow")

    def begin(self):
        w = self.launch("claude", language="en")
        p = w.chat
        p.show_chat(True)
        p.set_state("running")
        self.addCleanup(p.set_state, "idle")
        return w, p

    def test_click_anywhere_around_the_editor_then_type_a_number(self):
        w, p = self.begin()
        w.resize(935, 630)
        self.activate_window()
        ticket = question("several")
        p.handle("inquiry", ticket)
        panel = p.choices
        settle()
        field = panel.editor
        middle = field.mapTo(panel, field.rect().center())
        points = [QPoint(x, middle.y()) for x in range(panel.width())]
        for y in range(panel.options.geometry().bottom() + 1, panel.height()):
            points.extend(QPoint(x, y) for x in (2, middle.x(), panel.width() - 2))
        for pt in points:
            panel.select(0)
            p.composer.editor.setFocus()
            QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=panel.mapTo(w, pt))
            self.assert_focus(field)
            self.assertEqual(panel.index, len(panel.rows), pt)
        panel.select(0)
        self.mouse(field, QPoint(23, field.height() // 2))
        QTest.keyClick(w.windowHandle(), Qt.Key.Key_2)
        QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
        self.assertEqual(ticket.answer, ["2"])

    def test_resizing_both_editors_keeps_the_caret_visible(self):
        w, p = self.begin()
        self.activate_window()
        draft = p.composer.editor
        for start, lines in product(((935, 630), (1200, 800)), (3, 8, 40)):
            w.resize(*start)
            w.panel(False)
            draft.setFocus()
            draft.clear()
            text = "\n".join(f"Keep line {n}" for n in range(lines))
            paste(draft, text)
            settle()
            p.handle("inquiry", question("other"))
            settle()
            with self.subTest(start=start, lines=lines):
                self.assert_focus(draft)
                self.check_caret(draft)
            reply = p.choices.editor
            paste(reply, text + " and this sentence" * 12)
            for size, side in product(((1200, 800), (935, 630)), (True, False)):
                w.resize(*size)
                w.panel(side)
                settle()
                with self.subTest(start=start, lines=lines, size=size, side=side):
                    self.check_caret(draft)
                    self.check_caret(reply)
            p.end_inquiry()

    def check_caret(self, editor):
        viewport, cursor = editor.viewport().rect(), editor.cursorRect()
        self.assertTrue(viewport.contains(cursor), (viewport, cursor))

    def test_option_name_and_description_wrap_even_without_spaces(self):
        w, p = self.begin()
        w.resize(935, 630)
        self.activate_window()
        word = "test_reopening_shows_each_reply_once_even_if_the_user_responded_the_same_way_twice"
        names = (word + "_before", word + "_after")
        details = (names[0], names[1] + " — src/" + word * 2 + ".py")
        ticket = question("several")
        ticket.request = replace(ticket.request, labels=names, details=details)
        p.handle("inquiry", ticket)
        panel = p.choices
        for side in (False, True, False):
            w.panel(side)
            settle()
            self.assertEqual(panel.options.horizontalScrollBar().maximum(), 0)
            for n, (button, _) in enumerate(panel.rows):
                view = button.layout().itemAt(1).widget()
                self.assertEqual(button.accessibleName(), details[n])
                self.assertTrue(button.rect().contains(view.geometry()))
                metrics = view.fontMetrics()
                lines = (metrics.horizontalAdvance(details[n]) + view.width() - 1) // view.width()
                self.assertGreaterEqual(view.height(), lines * metrics.lineSpacing() - 2)
        panel.select(1)
        settle()
        self.mouse(panel.rows[1][0])
        self.mouse(panel.send)
        self.assertEqual(ticket.answer, [names[1]])

    def test_reading_earlier_messages_while_typing_does_not_hide_the_answer(self):
        w, p = self.begin()
        w.resize(935, 630)
        p.app_line("Status", TEXTS[-1])
        p.handle("inquiry", question("other"))
        panel = p.choices
        settle()
        bar = p.thread_area.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())
        p.composer.editor.setFocus()
        p.composer.editor.insertPlainText("\n".join(f"Keep part {n}" for n in range(11)))
        QTest.keyClick(p.composer.editor, Qt.Key.Key_Return)
        settle()
        self.assertTrue(p.waiting)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(0)
        panel.editor.setFocus()
        QTest.keyClicks(panel.editor, "Keep the logo")
        settle()
        self.panel_visible(panel)

    def test_questions_and_cards_above_the_input(self):
        w, p = self.begin()
        for font in (13, 15, 21):
            w.save(lambda d: edit_preferences(d, font_size=font))
            for size, side, waiting in product((QSize(935, 630), QSize(1200, 800)), (False, True), (1, 12)):
                w.resize(size)
                w.panel(side)
                p.messages.waiting = "\n".join(f"Next {n}" for n in range(waiting))
                p.show_waiting()
                for count in (0, 2, 4):
                    if count:
                        t = question("several")
                        details = OPTIONS[:count]
                        t.request = replace(t.request, labels=tuple(s.split()[0] for s in details), details=details)
                        p.handle("inquiry", t)
                    for answer, draft in product(TEXTS if count else ("",), TEXTS):
                        with self.subTest(font=font, size=size, side=side, waiting=waiting, options=count,
                                          answer=len(answer.splitlines()), draft=len(draft.splitlines())):
                            self.check_layout(p, size, answer, draft)
                    p.end_inquiry()

    def test_highlight_stays_visible_when_the_message_grows(self):
        w, p = self.begin()
        w.resize(935, 630)
        w.panel(True)
        t = question("other")
        t.request = replace(t.request, labels=OPTIONS, details=OPTIONS)
        p.handle("inquiry", t)
        panel = p.choices
        settle()
        QTest.keyClick(panel.editor, Qt.Key.Key_4)
        p.composer.editor.setPlainText(TEXTS[-1])
        settle()
        self.visible(panel.rows[3][0], "last option")

    def check_layout(self, p, size, answer, draft):
        w, panel = p.host, p.choices
        p.composer.editor.setPlainText(draft)
        if panel:
            panel.editor.setPlainText(answer)
            settle()
            self.assertEqual(w.size(), size)
            self.assertGreaterEqual(p.thread_area.viewport().height(), 60 if size.height() == 630 else 95)
            gap = p.composer.mapTo(p, QPoint()).y() - panel.mapTo(p, QPoint()).y() - panel.height()
            self.assertIn(gap, range(20))
            self.visible(p.composer.editor, "message")
            self.panel_visible(panel)
            if not answer:
                QTest.keyClick(panel.editor, Qt.Key.Key_Home)
                for n, (option, _) in enumerate(panel.rows):
                    if n:
                        QTest.keyClick(panel.editor, Qt.Key.Key_Down)
                    settle()
                    self.assertEqual(panel.index, n)
                    self.visible(option, f"option {n + 1}")
                    label = option.layout().itemAt(1).widget()
                    self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))

        card = RetryPrompt(p, STAGE)
        p.present(card, lambda result: None)
        try:
            settle()
            self.assertEqual(w.size(), size)
            self.visible(p.composer.editor, "message")
            self.visible(card.yes, "confirm")
            self.visible(card.no, "cancel")
            self.assertLess(p.waiting.mapTo(w, QPoint(0, p.waiting.height())).y(), card.mapTo(w, QPoint()).y())
            if panel:
                self.panel_visible(panel)
            self.visible(card, "card")
            QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=card.no.mapTo(w, card.no.rect().center()))
            self.assertIsNone(p.prompt)
        finally:
            if p.prompt:
                card.reject()
