"""Keyboard-first answers in the conversation. The editor keeps IME and draft ownership."""
from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QSizePolicy

from nexus_terminal.textutil import trim_message

from .locales.interface import bind, ui
from .visuals import box, button, label, plain_key, row


class ChoicePanel(QFrame):
    submitted = Signal()
    dismissed = Signal()
    selection_changed = Signal()

    def __init__(self, editor, options, multiple, area, *, custom=True):
        super().__init__()
        self.editor, self.options, self.multiple, self.area = editor, options, multiple, area
        self.index = 0
        self.custom = custom
        self.selected = set()
        self.rows = []
        self.active = False
        layout = box(self, 0, 6)
        if options.intro:
            layout.addWidget(label(options.intro.replace("**", ""), "strong", True))
        choices = QFrame()
        choices.setObjectName("card")
        layout.addWidget(choices)
        items = box(choices, 5, 2)
        captions = (*options.items, ui("직접 입력")) if custom else options.items
        for n, text in enumerate(captions):
            item = button("", "command")
            item.setCheckable(True)
            item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            line = row(item, (12, 9, 12, 9), 10)
            symbol = "…" if n == len(options.items) else str(n + 1)
            line.addWidget(label(symbol, "muted"))
            line.addWidget(label(text, "normal", True), 1)
            indicator = label("", "strong")
            line.addWidget(indicator)
            bind(item, "accessibleName", text)
            item.clicked.connect(lambda checked=False, i=n: self.clicked(i))
            items.addWidget(item)
            self.rows.append((item, indicator))
        if options.tail:
            layout.addWidget(label(options.tail.replace("**", ""), "desc", True))
        self.select(0, scroll=False)
        editor.installEventFilter(self)
        editor.textChanged.connect(self.refresh)

    def set_active(self, enabled):
        self.active = enabled
        self.setVisible(enabled)
        self.refresh()

    def detach(self):
        self.set_active(False)
        self.editor.removeEventFilter(self)
        self.editor.textChanged.disconnect(self.refresh)

    def refresh(self):
        custom = self.custom and bool(self.editor.toPlainText())
        focus = len(self.options.items) if custom else self.index
        for n, (item, mark) in enumerate(self.rows):
            item.setChecked(n == focus)
            mark.setText("✓" if n in self.selected else "↵" if n == focus else "")

    def select(self, n, *, scroll=True):
        self.index = n % len(self.rows)
        self.refresh()
        if scroll:
            self.area.ensureWidgetVisible(self.rows[self.index][0], 0, 14)

    def clicked(self, n):
        if not self.active:
            return
        self.editor.setFocus()
        self.select(n)
        if n == len(self.options.items):
            return
        if self.multiple:
            self.selected.symmetric_difference_update({n})
            self.refresh()
            self.selection_changed.emit()
        elif not (self.custom and self.editor.toPlainText()):
            self.submitted.emit()
        else:
            # Never replace or submit a draft as a side effect of a mouse click.
            self.refresh()

    def answer(self, typed):
        if typed and (not self.multiple or not self.selected):
            return typed
        use = sorted(self.selected) if self.multiple else []
        if not use and self.index < len(self.options.items):
            use = [self.index]
        answers = [f"{i + 1}. {self.options.items[i]}" for i in use]
        return trim_message("\n".join([*answers, typed]))

    def native_answer(self, typed, request):
        values = [typed] if typed and request.custom else []
        if request.multiple and self.selected:
            return [request.labels[n] for n in sorted(self.selected)] + values
        if not values and self.index < len(request.labels):
            values.append(request.labels[self.index])
        return values

    def eventFilter(self, watched, event):
        # The editor can receive a key before Qt paints a newly inserted row.
        if (event.type() != QEvent.Type.KeyPress or not self.active
                or self.editor.composing or not plain_key(event) or self.custom and self.editor.isReadOnly()
                or self.custom and self.editor.toPlainText()):
            return False
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Down, Qt.Key.Key_Right):
            self.select(self.index + (1 if key in (Qt.Key.Key_Down, Qt.Key.Key_Right) else -1))
        elif key in (Qt.Key.Key_Home, Qt.Key.Key_End):
            self.select(0 if key == Qt.Key.Key_Home else -1)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not event.isAutoRepeat():
                self.submitted.emit()
        elif key == Qt.Key.Key_Escape:
            if not event.isAutoRepeat():
                self.dismissed.emit()
        elif self.index == len(self.options.items):
            return False
        elif Qt.Key.Key_1 <= key < Qt.Key.Key_1 + len(self.options.items):
            self.select(key - Qt.Key.Key_1)
        elif self.multiple and key == Qt.Key.Key_Space:
            if not event.isAutoRepeat():
                self.clicked(self.index)
        elif key == Qt.Key.Key_Tab:
            self.select(-1)
        else:
            return False
        return True
