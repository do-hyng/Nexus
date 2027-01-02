"""A question of an AI the way its own client asks it: a numbered list in the place of the input, with a row for other words."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QScrollArea, QSizePolicy

from nexus_terminal.providers import LABELS
from nexus_terminal.textutil import trim_message

from . import phrases
from .commands import INSET
from .locales.interface import bind, ui
from .visuals import Page, PathText, box, button, file_label, frame, label, plain_key, restyle, row, wipe
from .widgets import Editor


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


class Columns:
    """What every row begins with: the sign of the current one, its number, and a box where several can be picked."""

    def __init__(self, holder):
        self.line = row(holder, INSET)
        self.sign, self.number, self.tick = label("", "choiceSign"), label("", "choiceSign"), label("", "choiceTick")
        for part, width in ((self.sign, 16), (self.number, 21), (self.tick, 32)):
            part.setFixedWidth(width)  # moving on must not wrap the words anew
            self.line.addWidget(part, 0, Qt.AlignmentFlag.AlignTop)

    def begin(self, provider, number, *, box=False, wide=False):
        self.sign.setProperty("service", provider)  # in the color of who asks
        restyle(self.sign)
        self.number.setText(number)
        self.number.setFixedWidth(30 if wide else 21)
        self.tick.setVisible(box)


class ChoicePanel(QFrame):
    submitted = Signal(list)  # the picked options and other words. An empty list leaves the question out
    wanted = Signal()  # the user turned to this list while the input still had its place

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.ticket = self.provider = None
        self.active = False  # whether an answer counts now
        self.waits = False  # the user still writes in the input, whose place this list will take
        self.index = 0
        self.rows, self.selected = [], set()
        layout = box(self, 5, 2)
        self.options = Options()
        self.options.resized.connect(self.reveal)
        self.options.verticalScrollBar().rangeChanged.connect(self.reveal)  # Options rewrap after a resize.
        layout.addWidget(self.options)
        self.own = frame("choice")
        self.own_columns = Columns(self.own)
        self.editor = Editor()
        self.editor.document().setDocumentMargin(0)
        self.editor.setViewportMargins(0, 0, 0, 0)
        self.editor.layout_changed.connect(self.editor.adapt)
        self.editor.content_changed.connect(self.typed)
        self.own_columns.line.addWidget(self.editor, 1)
        layout.addWidget(self.own)
        self.send = button("", "command")
        self.send.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.send.setCheckable(True)
        self.send.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.send.clicked.connect(self.finish)
        self.send_columns = Columns(self.send)
        self.caption = label("")
        self.send_columns.line.addWidget(self.caption, 1)
        layout.addWidget(self.send)
        self.hint = label("", "small", True)
        self.hint.setContentsMargins(INSET[0], 3, INSET[2], 4)
        layout.addWidget(self.hint)
        for watched in (self.editor, self.editor.viewport(), self.own):
            watched.installEventFilter(self)

    # What is asked ------------------------------------------------------------
    def ask(self, ticket):
        request, self.ticket, self.provider = ticket.request, ticket, ticket.question["provider"]
        self.selected.clear()
        wipe(self.options.items)
        self.rows = [self.option(n, name, full[len(name):].removeprefix(" — "))
                     for n, (name, full) in enumerate(zip(request.labels, request.details))]
        self.options.setVisible(bool(self.rows))
        self.options.verticalScrollBar().setValue(0)
        wide, number = len(self.rows) > 8, f"{len(self.rows) + 1}." if self.rows else ""
        self.own_columns.begin(self.provider, number, box=request.multiple and self.provider != "agy", wide=wide)
        self.own_columns.number.setVisible(bool(self.rows))
        name = ui("{client}에게 답변하기", client=LABELS[self.provider])
        self.editor.setPlaceholderText(phrases.OTHER[self.provider] if self.rows else name)
        bind(self.editor, "accessibleName", name)
        self.own.setVisible(request.custom)
        words = phrases.submits(self.provider, ticket.current < ticket.count) if request.multiple else ""
        self.send_columns.begin(self.provider, "", wide=wide)
        self.caption.setText(words)
        self.send.setAccessibleName(words)
        self.send.setVisible(bool(words))
        # Words typed since the last answer belong to this question, if it takes any.
        self.index = len(self.rows) if request.custom and not self.editor.empty else 0
        self.refresh()

    def option(self, n, name, detail):
        item = button("", "command")
        item.setCheckable(True)
        item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        columns = Columns(item)
        columns.begin(self.provider, f"{n + 1}.", box=self.ticket.request.multiple, wide=len(self.ticket.request.labels) > 8)
        text = box(spacing=1)
        for words, role in ((name, "normal"), (detail, "muted")):
            if words:
                part = file_label(words, role)
                if isinstance(part, PathText):
                    # The button's layout must reserve the height of every wrapped line.
                    policy = part.sizePolicy()
                    policy.setHeightForWidth(True)
                    part.setSizePolicy(policy)
                    part.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                text.addWidget(part)
        columns.line.addLayout(text, 1)
        item.setAccessibleName(" · ".join(filter(None, (name, detail))))
        item.clicked.connect(lambda checked=False: self.clicked(n))
        self.options.items.addWidget(item)
        return item, columns

    def between(self):
        """An answer is on its way. The next question replaces the list, and what is typed meanwhile is for that one."""
        self.ticket = None
        self.refresh()

    # Who has the keyboard -----------------------------------------------------
    def target(self):
        return self if self.own.isHidden() else self.editor

    def focus_field(self):
        self.wanted.emit()
        self.target().setFocus()

    def where(self):
        """The row that the keys act on: an "option", the "text" of the user or the one that "submit"s."""
        if self.index < len(self.rows):
            return "option"
        return "text" if self.index == len(self.rows) and not self.own.isHidden() else "submit"

    def count(self):
        return len(self.rows) + (not self.own.isHidden()) + (not self.send.isHidden())

    def select(self, n):
        self.index = n % max(1, self.count())
        self.refresh()
        self.reveal()

    def move(self, step):
        if step > 0 and self.where() == "submit":
            return  # the end of the list in Claude Code. Pressing on must not leave it
        self.select(self.index + step)

    def reveal(self):
        if self.index < len(self.rows):
            self.options.ensureWidgetVisible(self.rows[self.index][0], 0, 0)

    def typed(self):
        """Typing leads to the row for other words, wherever the keys were before."""
        if self.ticket and not self.own.isHidden() and not self.editor.empty:
            self.index = len(self.rows)
        self.refresh()

    def refresh(self):
        ticket, where = self.ticket, self.where()
        ready = self.active and ticket is not None
        several = bool(ticket and ticket.request.multiple)
        pointer, boxes = phrases.POINTER.get(self.provider, ""), phrases.BOXES.get(self.provider, ("", ""))
        for n, (item, columns) in enumerate(self.rows):
            item.setEnabled(ready or several)
            item.setChecked(n == self.index)
            columns.sign.setText(pointer if n == self.index else "")
            columns.tick.setText(boxes[n in self.selected])
        self.own_columns.sign.setText(pointer if where == "text" else "")
        self.own_columns.tick.setText(boxes[self.editor.has_text])
        self.send_columns.sign.setText(pointer if where == "submit" else "")
        if self.own.property("current") != (where == "text"):
            self.own.setProperty("current", where == "text")
            restyle(self.own)
        self.editor.setCursorWidth(where == "text")
        self.send.setChecked(where == "submit")
        self.send.setEnabled(ready and bool(self.selected or self.editor.has_text))
        if not ready or self.waits:
            self.hint.setText(phrases.SOON)
            return
        enter = "enter" if self.editor.empty or self.editor.key == "enter" else "ctrl+enter"
        keys = phrases.question_keys(self.provider, where, many=several, count=ticket.count, more=ticket.current < ticket.count,
                                     options=bool(self.rows), enter=enter)
        self.hint.setText((f"{ticket.current}/{ticket.count}   " if ticket.count > 1 else "") + keys)

    # Answers ------------------------------------------------------------------
    def clicked(self, n):
        if self.ticket is None:
            return
        self.select(n)
        if self.ticket.request.multiple:
            self.toggle(n)
            self.focus_field()
        else:
            self.submit()

    def finish(self):
        self.select(self.count() - 1)
        self.focus_field()
        self.submit()

    def toggle(self, n):
        self.selected.symmetric_difference_update({n})
        self.refresh()

    def pick(self, n):
        """A number acts at once."""
        if n == len(self.rows):
            self.select(n)
        elif self.ticket.request.multiple:
            if self.provider == "agy":  # the sign goes along, unlike in Claude Code
                self.select(n)
            self.toggle(n)
        elif self.active:
            self.select(n)
            self.submit()

    def enter(self):
        """In a list that ends with a row of its own for it, Enter ticks an option and only that row submits."""
        where = self.where()
        if self.send.isHidden() or where == "submit":
            self.submit()
        elif where == "option":
            self.toggle(self.index)
        else:
            self.select(self.index + 1)

    def submit(self):
        if not self.active or self.ticket is None:
            return
        request, where = self.ticket.request, self.where()
        text = trim_message(self.editor.committed())
        values = []
        if request.multiple:
            values = [request.labels[n] for n in sorted(self.selected)]
            if text and request.custom:
                values.append(text)
        if not values:
            if where == "option":
                values = [request.labels[self.index]]
            elif where == "text" and not request.multiple:
                values = [text or (phrases.NEITHER.get(self.provider, "") if self.rows else "")]
        if any(values):
            self.submitted.emit(values)

    def leave(self):
        """Esc. True if the client does something else with it than to end its turn."""
        if not self.active or self.ticket is None or self.provider != "agy":
            return False
        if self.where() == "text" and self.rows:
            self.select(0)
        else:
            self.submitted.emit([])
        return True

    # Keys ---------------------------------------------------------------------
    def keyPressEvent(self, event):
        if not self.handle(event):
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        event.accept()

    def mouseReleaseEvent(self, event):
        self.focus_field()
        event.accept()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            self.select(len(self.rows))
        elif event.type() == QEvent.Type.MouseButtonRelease:
            self.focus_field()  # only now, because this can move the list
        return event.type() == QEvent.Type.KeyPress and watched is self.editor and self.handle(event)

    def handle(self, event):
        k, key, where = Qt.Key, event.key(), self.where()
        if key in (k.Key_Return, k.Key_Enter):
            modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if modifiers & ~Qt.KeyboardModifier.ControlModifier:
                return False
            if not modifiers and (self.editor.composing or self.editor.key == "ctrl" and not self.editor.empty and where == "text"):
                return False
            if self.ticket and not event.isAutoRepeat():
                self.submit() if modifiers else self.enter()
            return True
        if self.ticket is None or not plain_key(event):
            return False
        words = where == "text" and not self.editor.empty
        number = key - k.Key_1
        if key in (k.Key_Up, k.Key_Down):
            if words and not self.editor.at_edge(key == k.Key_Down):
                return False
            self.move(1 if key == k.Key_Down else -1)
        elif words:
            return False
        elif key in (k.Key_Left, k.Key_Right):
            self.move(1 if key == k.Key_Right else -1)
        elif key in (k.Key_Home, k.Key_End):
            self.select(0 if key == k.Key_Home else -1)
        elif key == k.Key_Tab and where == "option" and not self.own.isHidden():
            self.select(len(self.rows))
        elif where != "text" and 0 <= number < min(9, len(self.rows) + (not self.own.isHidden())):
            if not event.isAutoRepeat():
                self.pick(number)
        elif where == "option" and key == k.Key_Space:
            if self.ticket.request.multiple and not event.isAutoRepeat():
                self.toggle(self.index)
        else:
            return False
        return True
