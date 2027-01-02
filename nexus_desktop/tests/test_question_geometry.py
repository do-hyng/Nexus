"""Answering and approving in a short window while a long message waits."""
from dataclasses import replace
from itertools import product
from types import SimpleNamespace

from PySide6.QtCore import QMimeData, QPoint, QRect, QSize, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop.engine import Ticket, edit_preferences
from nexus_desktop.permission_ui import RetryPrompt, ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_question_flow import STAGE, question
from nexus_terminal import approvals
from nexus_terminal.approvals import ToolRequest


OPTIONS = (
    "Summary — List the highlights above the table and link each project to the full report.",
    "Table — Show sortable columns for activity, completion date and contributors.",
    "Cards — Display each project in a two-column grid with a brief overview.",
    "Full report — Include the complete text of the reports, with the most recent changes first.",
)
TEXTS = ("", "One line", "\n".join(f"Line {n}" for n in range(40)))
COMMAND = ToolRequest("codex", "command", ".", '{"command":"npm test","file_path":"app.py"}',
                      "Check the changes", ("command",))


def settle():
    # A resize can post another layout request when a scrollbar appears. Each level of the layout takes a round.
    for _ in range(6):
        QT.processEvents()


def paste(editor, text):
    data = QMimeData()
    data.setText(text)
    editor.insertFromMimeData(data)


def delete_request():
    paths = [f"frontend/src/components/CustomerSubscriptionManagementAndOrderHistoryOverview{name}.tsx"
             for name in ("Dialog", "Panel", "Widget")]
    pending = {"edit": {"type": "fileChange", "changes": [{"kind": "delete", "path": p} for p in paths]}}
    params = {"threadId": "chat", "turnId": "turn", "itemId": "edit",
              "reason": "Remove obsolete components after moving the subscription history to the new page."}
    worker = SimpleNamespace(interactive=True, remote="chat", stage=replace(STAGE, write=True), cwd=".")
    requests = []
    approvals.codex_reply({"method": approvals.PATCH, "id": 1, "params": params}, worker, "turn", pending,
                          SimpleNamespace(ask=requests.append))
    return requests[0]


class QuestionGeometry(DesktopFixture):
    def visible(self, widget, name):
        self.assertTrue(widget.isVisible() and not widget.rect().isEmpty(), name)
        self.assertEqual(widget.visibleRegion().boundingRect(), widget.rect(), name)

    def panel_visible(self, panel):
        self.visible(panel.editor, "answer")
        self.visible(panel.hint, "hint")
        if panel.ticket.request.multiple:  # as Claude Code asks, which makes it the tallest
            self.visible(panel.send, "row below")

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
        ticket = question("several", provider="claude")
        p.handle("inquiry", ticket)
        panel = p.choices
        settle()
        field, own = panel.editor, panel.own.geometry()
        points = [QPoint(x, own.center().y()) for x in range(panel.width())]
        for y in (*range(own.top(), own.bottom() + 1), *range(panel.hint.geometry().top(), panel.height())):
            points.extend(QPoint(x, y) for x in (2, own.center().x(), panel.width() - 2))
        for pt in points:
            panel.select(0)
            w.search.setFocus()
            QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=panel.mapTo(w, pt))
            self.assert_focus(field)  # the list has the keys, wherever the click was
            self.assertEqual(panel.index, len(panel.rows) if own.contains(pt) else 0, pt)
        self.assertFalse(panel.selected)
        panel.select(0)
        self.mouse(field, QPoint(23, field.height() // 2))
        QTest.keyClick(w.windowHandle(), Qt.Key.Key_2)
        QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(ticket.answer, ["2"])

    def test_resizing_both_editors_keeps_the_caret_visible(self):
        w, p = self.begin()
        self.activate_window()
        draft = p.composer.editor
        for start, lines in product(((935, 630), (1200, 800)), (3, 8, 40)):
            w.resize(*start)
            w.want_nav = True
            w.arrange()
            draft.setFocus()
            draft.clear()
            text = "\n".join(f"Keep line {n}" for n in range(lines))
            paste(draft, text)
            settle()
            for asking in (False, True, False):
                if asking:
                    draft.typed_at = 0.  # a while ago
                    p.handle("inquiry", question("other"))
                    paste(p.choices.editor, text + " and this sentence" * 12)
                field = p.field
                self.assert_focus(field)
                for size, side in product(((1200, 800), (935, 630)), (True, False)):
                    w.resize(*size)
                    w.want_nav = side
                    w.arrange()
                    settle()
                    with self.subTest(start=start, lines=lines, asking=asking, size=size, side=side):
                        self.check_caret(field)
                if asking:
                    p.choices.editor.clear()
                    p.end_inquiry()
                    settle()
            self.assertEqual(draft.toPlainText(), text)

    def check_caret(self, editor):
        viewport, cursor = editor.viewport().rect(), editor.cursorRect()
        self.assertTrue(viewport.contains(cursor), (viewport, cursor))

    def test_option_name_and_description_wrap_even_without_spaces(self):
        w, p = self.begin()
        w.resize(935, 630)
        self.activate_window()
        word = "test_reopening_shows_each_reply_once_even_if_the_user_responded_the_same_way_twice"
        names = (word + "_before", word + "_after")
        parts = ((names[0], ""), (names[1], "src/" + word * 2 + ".py"))
        details = tuple(" — ".join(filter(None, row)) for row in parts)
        ticket = question("several", provider="claude")
        ticket.request = replace(ticket.request, labels=names, details=details)
        p.handle("inquiry", ticket)
        panel = p.choices
        for side in (False, True, False):
            w.want_nav = side
            w.arrange()
            settle()
            self.assertEqual(panel.options.horizontalScrollBar().maximum(), 0)
            for (button, columns), row in zip(panel.rows, parts):
                self.assertEqual(button.accessibleName(), " · ".join(filter(None, row)))
                views = self.texts(columns)
                self.assertEqual(len(views), 1 + bool(row[1]))
                for view, words in zip(views, row):
                    self.assertTrue(button.rect().contains(QRect(view.mapTo(button, QPoint()), view.size())))
                    metrics = view.fontMetrics()
                    lines = (metrics.horizontalAdvance(words) + view.width() - 1) // view.width()
                    self.assertGreaterEqual(view.height(), lines * metrics.lineSpacing() - 2)
        panel.select(1)
        settle()
        self.mouse(panel.rows[1][0])
        self.mouse(panel.send)
        self.assertEqual(ticket.answer, [names[1]])

    @staticmethod
    def texts(columns):
        """The name of an option and its description."""
        words = columns.line.itemAt(columns.line.count() - 1).layout()
        return [words.itemAt(i).widget() for i in range(words.count())]

    def test_reading_earlier_messages_while_typing_does_not_hide_the_answer(self):
        w, p = self.begin()
        w.resize(935, 630)
        p.app_line("Status", TEXTS[-1])
        p.composer.editor.insertPlainText("\n".join(f"Keep part {n}" for n in range(11)))
        QTest.keyClick(p.composer.editor, Qt.Key.Key_Return)
        p.handle("inquiry", question("other"))
        panel = p.choices
        settle()
        self.assertTrue(p.queue.isVisible())
        bar = p.thread_area.verticalScrollBar()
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
                w.want_nav = side
                w.arrange()
                p.messages.held = tuple(f"Next {n}" for n in range(waiting))
                p.show_waiting()
                for count in (0, 2, 4):
                    if count:
                        p.composer.editor.clear()
                        t = question("several", provider="claude")
                        details = OPTIONS[:count]
                        t.request = replace(t.request, labels=tuple(s.split(" — ")[0] for s in details), details=details)
                        p.handle("inquiry", t)
                    for text in TEXTS:  # in the input, or in the answer
                        with self.subTest(font=font, size=size, side=side, waiting=waiting, options=count,
                                          lines=len(text.splitlines())):
                            self.check_layout(p, size, text)
                    if count:
                        p.choices.editor.clear()
                    p.end_inquiry()

    def test_approval_and_retry_show_the_question_before_the_buttons(self):
        w, p = self.begin()
        other = w.create_chat(w.session.cwd)
        w.pages.addWidget(other)
        other.set_state("running")
        self.addCleanup(other.set_state, "idle")
        p.app_line("Progress", TEXTS[-1])
        for language, size in product(("en", "ko"), ((935, 630), (1200, 800))):
            w.save(lambda d: edit_preferences(d, language=language))
            w.resize(*size)
            for asking, retry, wheel in product((False, True), repeat=3):
                with self.subTest(language=language, size=size, asking=asking, retry=retry, wheel=wheel):
                    try:
                        self.check_request(p, other, asking, retry, wheel)
                    finally:
                        if p.prompt:
                            p.prompt.reject()
                        p.end_inquiry()

    def check_request(self, p, other, asking, retry, wheel):
        w = p.host
        bar = p.thread_area.verticalScrollBar()
        p.composer.editor.clear()
        if asking:
            p.composer.editor.typed_at = 0.  # a while ago
            p.handle("inquiry", question("several", provider="claude"))
        draft = p.field  # where the user types
        draft.clear()
        paste(draft, "\n".join(f"Line {n}" for n in range(12)))
        settle()
        height = draft.height()
        if retry:
            p.present(RetryPrompt(p, STAGE), lambda allowed: None)
        else:
            p.handle("permission", Ticket(delete_request(), ("edit",)))
        card = p.prompt
        head = next(label for label in card.findChildren(QLabel) if label.objectName() == "head")
        settle()
        self.visible(head, "opening")
        self.assertLess(draft.height(), height)
        if not retry:
            for expanded in (True, False):
                self.mouse(card.more)
                settle()
                self.assertEqual(card.details.isVisible(), expanded)
                self.visible(head, "details open" if expanded else "details closed")
        paste(draft, "\nmore\nmore")
        settle()
        self.visible(head, "typing")
        p.append_message({"text": "Another message"}, True)
        settle()
        self.visible(head, "new message")
        w.switch_chat(other)
        w.switch_chat(p)
        settle()
        self.visible(head, "return to chat")
        if wheel:
            self.scroll_to_buttons(p)
        else:
            if not p.jump.isVisible():
                bar.setValue(0)
                settle()
            self.mouse(p.jump)
            settle()
        self.assertEqual(bar.value(), bar.maximum())
        self.visible(card.yes, "scrolled")
        self.visible(card.no, "scrolled")
        QTest.keyClick(draft, Qt.Key.Key_X)
        settle()
        self.assertTrue(draft.toPlainText().endswith("x"))
        self.visible(card.yes, "typed")
        self.visible(card.no, "typed")
        self.mouse(card.no)
        settle()
        self.assertIsNone(p.prompt)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertEqual(draft.height(), height)

    def scroll_to_buttons(self, p):
        view = p.thread_area.viewport()
        point = view.rect().center()
        bar = p.thread_area.verticalScrollBar()
        for _ in range(30):
            if bar.value() == bar.maximum():
                break
            QT.sendEvent(view, QWheelEvent(point, view.mapToGlobal(point), QPoint(), QPoint(0, -120),
                         Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
            settle()

    def test_reading_earlier_messages_is_respected_with_or_without_approval(self):
        w, p = self.begin()
        w.resize(935, 630)
        p.app_line("Progress", TEXTS[-1])
        bar = p.thread_area.verticalScrollBar()
        for approval in (False, True):
            if approval:
                p.handle("permission", Ticket(delete_request()))
            settle()
            if not approval:
                self.assertEqual(bar.value(), bar.maximum())
            bar.setValue(50)
            settle()
            p.append_message({"text": "New progress"})
            settle()
            self.assertEqual(bar.value(), 50)
            self.mouse(p.jump)
            settle()
            self.assertEqual(bar.value(), bar.maximum())
            if approval:
                self.mouse(p.prompt.no)

    def test_wrapped_cards_end_at_the_bottom_margin_after_each_resize(self):
        w, p = self.begin()
        p.app_line("Progress", TEXTS[-1])  # Even the taller window has to scroll.
        area, column = p.thread_area, p.thread_view
        bar = area.verticalScrollBar()
        margin = p.thread_body.contentsMargins().bottom()
        request = ToolRequest("codex", "command", ".", '{"command":"npm test","file_path":"app.py"}', "", ("command",))
        for asking, kind in product((False, True), (RetryPrompt, ToolPrompt)):
            if asking:
                p.handle("inquiry", question("several"))
            card = kind(p, STAGE if kind is RetryPrompt else request)
            # The question, purpose, targets and caution wrap more at the label's preferred width.
            for label in card.findChildren(QLabel):
                if label.wordWrap():
                    label.setText(label.text() + " Check the files in the project before continuing." * 3)
            p.present(card, lambda allowed: None)
            try:
                for size in ((935, 630), (1200, 800), (935, 630)):
                    with self.subTest(asking=asking, card=kind.__name__, size=size):
                        w.resize(*size)
                        settle()
                        self.assertGreater(bar.maximum(), 0)
                        self.scroll_to_buttons(p)
                        self.assertEqual(bar.value(), bar.maximum())
                        bottom = card.mapTo(area.viewport(), QPoint(0, card.height())).y()
                        self.assertEqual(area.viewport().height() - bottom, margin)
                        self.assertEqual(column.height(), column.heightForWidth(column.width()))
                        self.visible(card.yes, "confirm")
                        self.visible(card.no, "cancel")
            finally:
                card.reject()
                p.end_inquiry()
                settle()

    def test_highlight_stays_visible_when_the_message_grows(self):
        w, p = self.begin()
        w.resize(935, 630)
        t = question("other")
        t.request = replace(t.request, labels=OPTIONS, details=OPTIONS)
        p.handle("inquiry", t)
        panel = p.choices
        settle()
        panel.select(3)
        for lines in range(1, 4):  # of messages that wait below the list
            p.enqueue("\n".join(TEXTS[-1].splitlines()[:lines * 4]))
            settle()
            self.visible(panel.rows[3][0], "last option")

    def test_resizing_during_approval_returns_the_space_to_the_options(self):
        w, p = self.begin()
        ticket = question("several", provider="claude")
        ticket.request = replace(ticket.request, labels=OPTIONS, details=OPTIONS)
        p.handle("inquiry", ticket)
        panel = p.choices
        panel.select(3)
        for size in (QSize(935, 630), QSize(1200, 800)):
            w.resize(size)
            settle()
            before = panel.options.height()
            card = ToolPrompt(p, COMMAND)
            p.present(card, lambda result: None)
            for target in (QSize(1200, 800), QSize(935, 630), size):
                w.resize(target)
                settle()
                self.assertEqual(w.size(), target)
                self.visible(card, "card")
                self.visible(panel.rows[3][0], "last option")
            card.reject()
            settle()
            self.assertEqual(panel.options.height(), before)
            self.visible(panel.rows[3][0], "last option")

    def check_layout(self, p, size, text):
        w, panel = p.host, p.choices
        p.field.setPlainText(text)
        settle()
        self.assertEqual(w.size(), size)
        self.assertGreaterEqual(p.thread_area.viewport().height(), 60 if size.height() == 630 else 95)
        parts = [p.thread_area, panel, p.queue] if panel else [p.thread_area, p.queue, p.composer]
        for above, below in zip(parts, parts[1:]):
            gap = below.mapTo(p, QPoint()).y() - above.mapTo(p, QPoint()).y() - above.height()
            self.assertIn(gap, range(20), (above, below))
        if panel:
            self.panel_visible(panel)
            if not text:
                QTest.keyClick(panel.editor, Qt.Key.Key_Home)
                for n, (option, columns) in enumerate(panel.rows):
                    if n:
                        QTest.keyClick(panel.editor, Qt.Key.Key_Down)
                    settle()
                    self.assertEqual(panel.index, n)
                    self.visible(option, f"option {n + 1}")
                    for label in self.texts(columns):
                        self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()))
        else:
            self.visible(p.composer.editor, "message")

        for kind, request in ((RetryPrompt, STAGE), (ToolPrompt, COMMAND)):
            with self.subTest(card=kind.__name__):
                self.check_card(p, size, kind(p, request), "\n" in text)

    def check_card(self, p, size, card, long_text):
        w, panel = p.host, p.choices
        p.present(card, lambda result: None)
        try:
            settle()
            self.assertEqual(w.size(), size)
            self.visible(p.queue, "waiting messages")
            if not panel:
                self.visible(p.composer.editor, "message")
            else:
                self.panel_visible(panel)
                if panel.index < len(panel.rows):
                    self.visible(panel.rows[panel.index][0], "highlighted option")
            if long_text and isinstance(card, ToolPrompt):
                question = next(label for label in card.findChildren(QLabel) if label.text() == card.summary.question)
                self.visible(question, "approval question")
                self.scroll_to_buttons(p)
            else:
                self.visible(card, "card")
            self.visible(card.yes, "confirm")
            self.visible(card.no, "cancel")
            QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=card.no.mapTo(w, card.no.rect().center()))
            self.assertIsNone(p.prompt)
        finally:
            if p.prompt:
                card.reject()
