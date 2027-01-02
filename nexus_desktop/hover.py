"""Panels that open under a header button while the pointer rests on it."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QPushButton, QWidget

from nexus_desktop.locales.interface import bind
from .visuals import box, frame, set_role


class HoverPanel(QWidget):
    """A part of the window, not a popup, so it never takes the focus from the message box."""
    OPEN, CLOSE = 160, 240  # ms: passing over the button is not enough, and the way into the panel is forgiving

    def __init__(self, owner, name):
        super().__init__(owner)
        self.owner, self.anchor = owner, None
        bind(self, "accessibleName", name)
        surface = frame("usagePopup")
        box(self, 9).addWidget(surface)
        shadow = QGraphicsDropShadowEffect(surface)
        shadow.setBlurRadius(16)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 34))
        surface.setGraphicsEffect(shadow)
        self.body = box(surface, (12, 10, 12, 12), 9)
        self.opening, self.closing = QTimer(self), QTimer(self)
        for timer, delay, call in ((self.opening, self.OPEN, self.reveal), (self.closing, self.CLOSE, self.leave)):
            timer.setSingleShot(True)
            timer.setInterval(delay)
            timer.timeout.connect(call)
        self.hide()

    def attach(self, anchor, click=None):
        self.anchor = anchor
        if click:
            anchor.clicked.connect(click)
        else:
            anchor.setCursor(Qt.CursorShape.ArrowCursor)  # there is nothing to click
        anchor.installEventFilter(self)
        self.owner.installEventFilter(self)
        # A click must not take the focus: it would leave the message box and keep the panel open.
        order = [anchor, *self.findChildren(QPushButton)]
        for part in order:
            part.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        for before, after in zip(order, order[1:]):
            self.setTabOrder(before, after)

    def prepare(self):
        """Bring the content up to date just before it shows."""

    def reveal(self):
        self.opening.stop()
        self.closing.stop()
        if self.isVisible() or not self.anchor.isVisible():
            return
        for other in self.owner.findChildren(HoverPanel):
            if other is not self:
                other.close()
        self.prepare()
        self.show()
        self.raise_()
        self.position()

    def leave(self):
        """Stay while the pointer, the keyboard or a menu of this panel is still here."""
        if (self.underMouse() or self.anchor.underMouse() or self.owns(QApplication.focusWidget())
                or self.owns(QApplication.activePopupWidget())):
            self.closing.start()
        else:
            self.close()

    def owns(self, part):
        """A menu is a window of its own, so ``isAncestorOf`` would not find it."""
        while part is not None and part is not self:
            part = part.parentWidget()
        return part is self

    def best_width(self):
        return self.layout().sizeHint().width()

    def position(self):
        width = min(self.best_width(), self.owner.width() - 16)
        self.setFixedSize(width, self.layout().sizeHint().height())
        below = self.anchor.mapTo(self.owner, QPoint(0, self.anchor.height()))
        self.move(max(8, self.owner.width() - 6 - width), below.y() - 3)

    def eventFilter(self, watched, event):
        kind = event.type()
        if watched is self.owner:
            if kind == QEvent.Type.Resize and self.isVisible():
                self.position()
            return False
        if kind == QEvent.Type.Enter:
            self.closing.stop()
            self.opening.start()
        elif kind == QEvent.Type.Leave:
            self.opening.stop()
            self.closing.start()
        elif kind == QEvent.Type.FocusIn:
            if event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason):
                self.reveal()
        elif kind == QEvent.Type.FocusOut:
            self.closing.start()
        elif kind == QEvent.Type.Hide:
            self.close()
        elif kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and self.isVisible():
            self.close()
            return True
        return False

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.anchor.setFocus()
            self.close()
        else:
            super().keyPressEvent(event)

    def enterEvent(self, event):
        self.closing.stop()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.closing.start()
        super().leaveEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        set_role(self.anchor, "active")

    def hideEvent(self, event):
        self.opening.stop()
        self.closing.stop()
        if self.anchor:
            set_role(self.anchor, "flat")
        super().hideEvent(event)
