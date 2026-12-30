"""One answer editor for a whole set of questions, independent of the message composer."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QWidget

from nexus_terminal.providers import LABELS
from nexus_terminal.textutil import trim_message

from .locales.interface import bind, ui
from .visuals import Page, PathText, box, button, label, plain_key, row, wipe
from .widgets import Editor

NUMBER_WIDTH = 28


class Options(QScrollArea):
    """Ask for the height of the wrapped rows. Only this part can shrink."""
    resized = Signal()

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.setWidget(Page())
        self.items = box(self.widget(), spacing=2)

    def sizeHint(self):
        return QSize(0, self.items.heightForWidth(self.viewport().width()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()
        self.resized.emit()


class ChoicePanel(QFrame):
    submitted = Signal(list)

    def __init__(self, draft, messages):
        super().__init__()
        self.draft = draft
        self.messages = messages
        self.index = 0
        self.rows, self.selected = [], set()
        self.ticket = None
        self.active = False
        self.setObjectName("card")
        self.setMaximumWidth(760)
        layout = box(self, 10, 6)
        self.options = Options()
        self.options.resized.connect(self.reveal)
        self.options.verticalScrollBar().rangeChanged.connect(self.reveal)  # Options rewrap after a resize.
        layout.addWidget(self.options)
        self.editor = Editor()
        self.editor.document().setDocumentMargin(0)
        self.editor.layout_changed.connect(self.editor.adapt)
        self.editor.content_changed.connect(self.refresh)
        layout.addWidget(self.editor)
        line = row(spacing=8)
        layout.addLayout(line)
        self.hint = label("", "small", True)
        line.addWidget(self.hint, 1)
        self.send = button("", "send", "arrow", ui("답변 보내기"))
        self.send.setFixedSize(36, 36)
        self.send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.send.pressed.connect(self.focus_field)
        self.send.clicked.connect(self.submit)
        line.addWidget(self.send)
        self.editor.installEventFilter(self)
        self.editor.viewport().installEventFilter(self)
        draft.installEventFilter(self)
        draft.content_changed.connect(self.refresh)

    def target(self):
        return self.draft if self.editor.isHidden() else self.editor

    def focus_field(self):
        self.target().setFocus()

    def write_answer(self):
        self.focus_field()
        if self.ticket and self.ticket.request.custom:
            self.select(len(self.rows))

    def mousePressEvent(self, event):
        self.write_answer()
        event.accept()

    def ask(self, ticket, body):
        self.ticket = ticket
        self.body = body
        request = ticket.request
        self.selected.clear()
        self.index = 0
        for n, text in enumerate(request.details):
            item = button("", "command")
            item.setCheckable(True)
            item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            line = row(item, (0, 7, 10, 7))
            number = label(str(n + 1), "muted")
            number.setFixedWidth(NUMBER_WIDTH)
            number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            line.addWidget(number)
            words = PathText(text, "normal")
            # The button's layout must reserve the height of every wrapped line.
            policy = words.sizePolicy()
            policy.setHeightForWidth(True)
            words.setSizePolicy(policy)
            words.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            words.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            line.addWidget(words, 1)
            line.addSpacing(10)
            mark = label("", "strong")
            mark.setFixedWidth(20)  # Moving the highlight must not rewrap the option.
            line.addWidget(mark)
            item.setAccessibleName(text)
            item.pressed.connect(self.focus_field)
            item.clicked.connect(lambda checked=False, i=n: self.clicked(i))
            self.options.items.addWidget(item)
            self.rows.append((item, mark))
        self.options.setVisible(bool(self.rows))
        self.options.verticalScrollBar().setValue(0)
        self.editor.setViewportMargins(NUMBER_WIDTH if self.rows else 0, 0, 0, 0)
        if not request.custom:
            focused = self.window().focusWidget() is self.editor
            self.draft.append_reply(self.editor.take(), focused)
            if focused:
                self.draft.setFocus()
        self.editor.setVisible(request.custom)
        QWidget.setTabOrder(self.draft, self.editor)

    def between(self):
        self.editor.show()
        self.ticket = None
        wipe(self.options.items)
        self.options.hide()
        self.rows.clear()
        self.selected.clear()
        self.refresh()

    def action(self):
        """Who receives keys, what the hint offers, and whether Send has an answer."""
        choosing = self.index < len(self.rows)
        key = "enter" if self.rows and self.editor.empty else self.editor.key
        can_send = self.active and self.ticket is not None and (choosing or self.editor.has_text or bool(self.selected))
        return choosing, key, can_send

    def refresh(self):
        if not self.editor.empty:
            self.index = len(self.rows)
        choosing, key, can_send = self.action()
        self.send.setEnabled(can_send)
        for n, (item, mark) in enumerate(self.rows):
            item.setEnabled(self.active or self.ticket.request.multiple)
            focus = choosing and n == self.index
            item.setChecked(focus or n in self.selected)
            mark.setText("✓" if n in self.selected else "↵" if focus else "")
        if not self.ticket:
            self.hint.setText(ui("지금 입력하고 잠시 후에 보내세요."))
            return
        t = self.ticket
        name = ui("{client}에게 답변하기", client=LABELS[t.question["provider"]])
        self.editor.setPlaceholderText(ui("직접 입력") if self.rows else name)
        bind(self.editor, "accessibleName", name)
        if not self.active:
            text = ui("지금 입력하고 잠시 후에 보내세요.")
        elif not t.request.custom and not self.draft.empty:
            text = ui("보기를 클릭하세요. 입력창의 글은 메시지로 보내요.")
        elif choosing:
            keys = "↓" if not t.request.custom and self.messages.can_recall else "↑↓"
            text = (ui("{keys} 이동 · Space 선택 · Enter 전송 · Esc 취소", keys=keys) if t.request.multiple else
                    ui("{keys} 또는 숫자로 선택 · Enter 전송 · Esc 취소", keys=keys))
        elif self.rows and self.editor.empty:
            text = ui("↑ 보기로 이동 · Enter 선택한 답 전송") if self.selected else ui("↑ 보기로 이동 · 직접 입력")
        else:
            text = ui("{key}로 답변 보내기 · Esc 취소", key="Enter" if key == "enter" else "Ctrl + Enter")
        self.hint.setText((f"{t.current}/{t.count}   " if t.count > 1 else "") + text)

    def select(self, n):
        self.index = n % (len(self.rows) + self.ticket.request.custom)
        self.refresh()
        self.reveal()

    def reveal(self):
        if self.index < len(self.rows):
            self.options.ensureWidgetVisible(self.rows[self.index][0], 0, 0)

    def clicked(self, n):
        if not self.ticket.request.multiple:
            self.submitted.emit([self.ticket.request.labels[n]])
            return
        self.selected.symmetric_difference_update({n})
        self.select(n)

    def submit(self):
        choosing, _, can_send = self.action()
        if not can_send:
            return
        text = trim_message(self.editor.committed())
        labels = self.ticket.request.labels
        values = [labels[n] for n in sorted(self.selected)]
        if text:
            values.append(text)
        elif not values and choosing:
            values.append(labels[self.index])
        if values:
            self.submitted.emit(values)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress and watched is not self.draft:
            self.write_answer()
        if event.type() != QEvent.Type.KeyPress or watched is not self.target():
            return False
        k, key = Qt.Key, event.key()
        if watched is self.draft:
            if not self.draft.empty or key == k.Key_Up and self.messages.can_recall:
                return False
            if (key in (k.Key_Return, k.Key_Enter) and event.modifiers() & Qt.KeyboardModifier.ControlModifier
                    and self.messages.route("", True) == "handover"):
                return False
        choosing, shortcut, can_send = self.action()
        if key in (k.Key_Return, k.Key_Enter):
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if modifiers & ~Qt.KeyboardModifier.ControlModifier:
                return False
            if not modifiers and (self.editor.composing or shortcut == "ctrl" and self.ticket):
                return False
            if can_send and not event.isAutoRepeat():
                self.submit()
        elif not self.rows or not watched.empty or not plain_key(event):
            return False
        elif key in (k.Key_Up, k.Key_Left, k.Key_Down, k.Key_Right):
            self.select(self.index + (1 if key in (k.Key_Down, k.Key_Right) else -1))
        elif choosing and key == k.Key_Tab and self.ticket.request.custom:
            self.select(-1)
        elif key in (k.Key_Home, k.Key_End):
            self.select(0 if key == k.Key_Home else -1)
        elif choosing and k.Key_1 <= key < k.Key_1 + len(self.rows):
            self.select(key - k.Key_1)
        elif choosing and self.ticket.request.multiple and key == k.Key_Space:
            if not event.isAutoRepeat():
                self.clicked(self.index)
        else:
            return False
        return True
