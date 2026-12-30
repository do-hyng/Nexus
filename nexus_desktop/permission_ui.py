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
from .visuals import Dialog, Page, label, button, frame, row, box, scroll, pic, service_label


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
        actions.addStretch()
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
        actions.addStretch()
        actions.addWidget(self.no)
        actions.addWidget(self.yes)
        self.body.addLayout(actions)


class FullWarning(Dialog):
    def __init__(self, owner, *, persistent=False):
        super().__init__(owner)
        self.confirmed = False
        self.setWindowTitle(ui("전체 허용 경고"))
        self.setMinimumSize(464, 314)
        self.resize(555, min(426, owner.screen().availableGeometry().height() - 65))
        body = box(self, (26, 22, 26, 20), 14)
        title = row(spacing=10)
        title.addWidget(pic("shield", 22, "bad"))
        heading = ui("전체 허용을 기본값으로 설정할까요?" if persistent else "이 대화에서 전체 허용을 켤까요?")
        title.addWidget(label(heading, "title", True), 1)
        body.addLayout(title)
        content = Page()
        details = box(content, (0, 1, 6, 2), 13)
        details.addWidget(
            label(
                ui("메인 AI와 도우미는 추가 확인 없이 다음 작업을 할 수 있습니다."),
                "strong",
                True,
            )
        )
        panel = frame()
        risks = box(panel, 16, 9)
        for warning in (
            ui("작업 폴더 밖의 개인 파일 읽기, 덮어쓰기와 삭제"),
            ui("프로그램 또는 셸 명령 실행, 네트워크 전송"),
            ui("신뢰할 수 없는 파일의 지시에 따른 예기치 않은 변경"),
        ):
            risks.addWidget(label("•  " + warning, "bad", True))
        details.addWidget(panel)
        details.addWidget(label(ui("작업 폴더") + "   " + owner.session.cwd, "desc", True))
        details.addWidget(
            label(
                ui("이 프로젝트의 새 대화와 권한을 따로 고르지 않은 대화에 적용됩니다. 설정에서 변경할 때까지 유지됩니다."
                   if persistent else "이 대화에만 적용됩니다. 권한을 바꿀 때까지 이 대화에 저장되며, 앱을 다시 열어도 유지됩니다."),
                "desc",
                True,
            )
        )
        details.addWidget(label(ui("Windows와 서비스의 제한은 유지됩니다."), "desc", True))
        details.addStretch()
        body.addWidget(scroll(content), 1)
        buttons = row(spacing=9)
        buttons.addWidget(label(ui("Enter로 허용 · Esc로 취소"), "muted", True), 1)
        self.cancel = button(ui("취소"), "outline")
        self.cancel.clicked.connect(self.reject)
        buttons.addWidget(self.cancel)
        self.allow = button(ui("기본값으로 설정" if persistent else "전체 허용 켜기"), "danger")
        self.allow.clicked.connect(self.confirm)
        buttons.addWidget(self.allow)
        body.addLayout(buttons)
        self.allow.setFocus()

    def confirm(self):
        self.confirmed = True
        self.accept()

    def keyPressEvent(self, event):
        # Holding Enter to select Full access must not also approve the warning.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            event.accept()
            if not event.isAutoRepeat() and not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier):
                (self.cancel if self.focusWidget() is self.cancel else self.allow).click()
            return
        super().keyPressEvent(event)
