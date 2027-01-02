"""In-chat decisions stay local. Never send consent or tool details as chat text."""

from __future__ import annotations

from math import ceil

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QRegion, QTextOption
from PySide6.QtWidgets import QFrame, QTextEdit, QSizePolicy, QWidget
from nexus_desktop.locales.interface import ui
from nexus_terminal.providers import LABELS
from .engine import strings
from .permission_text import explain
from .visuals import label, button, row, box, pic, service_label


class ApprovalText(QTextEdit):
    """Let paths wrap at the actual chat width. Long requests scroll inside the card."""
    reveal = Signal(QWidget)

    def __init__(self, name, text, limit):
        super().__init__()
        self.limit = limit
        self.setObjectName("request")
        self.setReadOnly(True)
        self.setAcceptRichText(False)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setTabChangesFocus(True)
        self.setAccessibleName(name)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        self.setPlainText(text)
        self.fit()

    def fit(self):
        height = min(self.limit, max(52, ceil(self.document().size().height()) + 21))
        if self.minimumHeight() != height:
            self.setFixedHeight(height)

    def inputMethodQuery(self, query):
        # On Tab the chat should reveal the box. Its hidden text cursor can be pages away.
        return QWidget.inputMethodQuery(self, query)

    def keyPressEvent(self, event):
        if event.key() not in (Qt.Key.Key_Space, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown,
                               Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
            return super().keyPressEvent(event)
        bar, view = self.verticalScrollBar(), self.viewport()
        line = self.fontMetrics().lineSpacing()
        if view.visibleRegion().boundingRect().height() <= line:
            self.reveal.emit(self)
        # Leave one line of overlap, using the height visible after scrolling the chat.
        page = bar.pageStep()
        bar.setPageStep(max(bar.singleStep(), view.visibleRegion().boundingRect().height() - line))
        try:
            super().keyPressEvent(event)
        finally:
            bar.setPageStep(page)


class InlinePrompt(QFrame):
    """A single-use, non-modal decision at the bottom of the current conversation."""

    decided = Signal(bool)
    details_changed = Signal()
    reveal = Signal(QWidget)

    def __init__(self, owner, title):
        super().__init__(owner)
        self.t = strings(owner.cfg)
        self.setObjectName("approvalCard")
        self.setAccessibleName(title)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.resolved = False
        self.body = box(self, (17, 14, 17, 14), 10)
        self.no = button(self.t("deny"), "outline", name=self.t("deny") + " (Esc)")
        self.no.clicked.connect(self.reject)
        self.yes = button(self.t("once"), "primary")
        for decision in (self.no, self.yes):
            decision.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            decision.installEventFilter(self)
        self.yes.clicked.connect(self.accept)

    def eventFilter(self, watched, event):
        if (event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease)
                and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Select)):
            if event.isAutoRepeat():
                return True
            if watched.visibleRegion() != QRegion(watched.rect()):
                watched.setDown(False)
                self.reveal.emit(watched)
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        event.accept()  # A press on the card is not a press on the conversation behind it.

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.reject()
            return
        super().keyPressEvent(event)

    def accept(self):
        if self.yes.isEnabled():
            self._resolve(True)

    def reject(self):
        self._resolve(False)

    def _resolve(self, answer):
        if not self.resolved:
            self.resolved = True
            self.setEnabled(False)
            self.decided.emit(answer)

    def toggle_details(self, expanded):
        self.more.setText(self.t("fold" if expanded else "details"))
        self.details.setVisible(expanded)
        self.more.setAccessibleName(self.more.text())
        self.details_changed.emit()


class ToolPrompt(InlinePrompt):
    def __init__(self, owner, req, *, can_repeat=False):
        t = strings(owner.cfg)
        super().__init__(owner, t("ask"))
        self.no.setObjectName("deny")
        self.remember = False
        self.summary = info = explain(req, t)
        self.setAccessibleName(t("ask") + " · " + info.scope)
        head = row(spacing=8)
        head.addWidget(service_label(req.provider))
        head.addWidget(label(info.scope, "tag"))
        head.addStretch()
        self.more = button(t("details"), "link", "info", size=14)
        self.more.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.more.setCheckable(True)
        head.addWidget(self.more)
        self.body.addLayout(head)
        self.body.addWidget(label(info.question, "head", True))
        if owner.session.pool.full_access:
            self.body.addWidget(label(ui("전체 허용이 켜져 있지만 {client}가 이 작업은 별도로 승인해 달라고 요청했어요. 이번 한 번만 허용할 수 있어요.",
                                         client=LABELS[req.provider]), "desc", True))
        self.body.addWidget(label(info.purpose, "normal", True))
        if info.description:
            self.body.addWidget(label(t("description", client=LABELS[req.provider]) + "   " +
                                      info.description, "desc", True))
        for title, value in info.targets:
            self.body.addWidget(label(title + "   " + value, "medium", True))
        if info.caution:
            self.body.addWidget(label(info.caution, "small", True))
        detail = t("location") + "   " + req.folder
        if req.reason:
            detail += "\n" + t("reason") + "   " + req.reason
        detail += "\n\n" + req.title + "\n" + req.detail
        if req.files:
            detail += "\n\n" + t("files") + "\n" + "\n".join(req.files)
        self.details = ApprovalText(t("detailName"), detail, 182)
        self.details.hide()
        self.details.reveal.connect(self.reveal)
        self.more.toggled.connect(self.toggle_details)
        self.body.addWidget(self.details)
        actions = row(spacing=8)
        actions.addWidget(self.no)
        self.repeat = button(t("repeat"), "outline")
        self.repeat.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.repeat.installEventFilter(self)
        self.reach = label(t("repeatCommandTip" if "command" in req.categories else "repeatTip"), "small", True)
        self.repeat.clicked.connect(self.allow_matching)
        actions.addWidget(self.repeat)
        if not can_repeat or req.for_turn:
            self.repeat.hide()
            self.reach.hide()
        if req.for_turn:
            self.yes.setText(t("turn"))
        actions.addWidget(self.yes)
        actions.addStretch()
        self.body.addLayout(actions)
        self.body.addWidget(self.reach)

    def allow_matching(self):
        if self.repeat.isVisible() and self.repeat.isEnabled():
            self.remember = True
            self.accept()


class RetryPrompt(InlinePrompt):
    def __init__(self, owner, stage):
        t = strings(owner.cfg)
        super().__init__(owner, t("retry"))
        head = row(spacing=8)
        head.addWidget(pic("refresh", 18))
        head.addWidget(label(t("retryQuestion"), "head", True))
        self.body.addLayout(head)
        self.body.addWidget(label(t("uncertain", client=LABELS[stage.provider], role=ui(stage.role)), "desc", True))
        actions = row(spacing=8)
        self.no.setText(t("cancel"))
        self.no.setAccessibleName(t("cancel"))
        self.yes.setText(t("confirmRetry"))
        actions.addWidget(self.no)
        actions.addWidget(self.yes)
        actions.addStretch()
        self.body.addLayout(actions)
