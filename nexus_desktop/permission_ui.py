"""In-chat decisions stay local. Never send consent or tool details as chat text."""

from __future__ import annotations

from dataclasses import replace
from math import ceil
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QTextOption
from shiboken6 import isValid
from PySide6.QtWidgets import QFileDialog, QFrame, QTextEdit, QSizePolicy, QWidget
from nexus_desktop.locales.interface import ui
from nexus_terminal.config import ConfigError
from nexus_terminal.providers import LABELS
from .locales.notifications import notice
from . import exports
from .engine import preferences, strings
from .permission_text import explain
from .organize import Check, size_label
from .visuals import Combo, Dialog, Page, label, button, file_label, frame, row, box, scroll, pic, line, wipe, option_row


class ApprovalText(QTextEdit):
    """Let paths wrap at the actual chat width. Long requests scroll inside the card."""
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


class InlinePrompt(QFrame):
    """A single-use, non-modal decision at the bottom of the current conversation."""

    decided = Signal(bool)

    def __init__(self, owner, title):
        super().__init__(owner)
        self.t = strings(owner.cfg)
        self.setObjectName("approvalCard")
        self.setAccessibleName(title)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.resolved = False
        self.body = box(self, (17, 14, 17, 14), 10)
        self.no = button(self.t("deny"), "outline", tip=self.t("deny") + " (Esc)")
        self.no.clicked.connect(self.reject)
        self.yes = button(self.t("once"), "primary")
        self.yes.clicked.connect(self.accept)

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


class ToolPrompt(InlinePrompt):
    def __init__(self, owner, req, *, can_repeat=False):
        t = strings(owner.cfg)
        super().__init__(owner, t("ask"))
        self.no.setObjectName("deny")
        self.remember = False
        self.summary = info = explain(req, t)
        self.setAccessibleName(t("ask") + " · " + info.scope)
        head = row(spacing=8)
        head.addWidget(label(LABELS[req.provider], "strong"))
        head.addWidget(label(info.scope, "tag"))
        head.addStretch()
        self.more = button(t("details"), "link", "info", size=14)
        self.more.setCheckable(True)
        head.addWidget(self.more)
        self.body.addLayout(head)
        self.body.addWidget(label(info.question, "head", True))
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
        self.details = ApprovalText(t("detailName"), detail, 182)
        self.details.hide()
        self.more.toggled.connect(self.toggle_details)
        self.body.addWidget(self.details)
        actions = row(spacing=8)
        actions.addWidget(self.no)
        actions.addStretch()
        self.repeat = button(t("repeat"), "outline", tip=t("repeatCommandTip" if "command" in req.categories else "repeatTip"))
        self.repeat.clicked.connect(self.allow_matching)
        actions.addWidget(self.repeat)
        if not can_repeat or req.for_turn:
            self.repeat.hide()
        if req.for_turn:
            self.yes.setText(t("turn"))
        actions.addWidget(self.yes)
        self.body.addLayout(actions)

    def toggle_details(self, expanded):
        self.more.setText(self.t("fold" if expanded else "details"))
        self.details.setVisible(expanded)
        self.more.setAccessibleName(self.more.text())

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
        self.no.setToolTip(t("cancel") + " (Esc)")
        self.yes.setText(t("confirmRetry"))
        actions.addStretch()
        actions.addWidget(self.no)
        actions.addWidget(self.yes)
        self.body.addLayout(actions)


class Location(QWidget):
    def __init__(self, owner, preferred="", optional=True, *, automatic=False):
        super().__init__()
        self.owner = owner
        self.setObjectName("outputLocation")
        prefs = preferences(owner.cfg)
        self.mode = prefs["export_mode"]
        self.scope = owner.session.journal.scope
        known = exports.places()
        self.labels = {path: ui(name) for name, path in known.items()}
        for path in exports.grants(owner.cfg, self.scope):
            self.labels.setdefault(path, Path(path).name)
        source = Path(owner.session.cwd)
        self.labels = {
            p: title
            for p, title in self.labels.items()
            if Path(p) != source and (self.mode != "trusted" or exports.trusted(owner.cfg, self.scope, p))
        }
        default = known.get(preferred, "")
        outer = box(self, 0, 5)
        self.optional = optional
        options = [("", ui("작업 폴더만"))] if optional else []
        if automatic:
            options.insert(0, (None, ui("요청에 따라 자동")))
        options.extend(self.labels.items())
        self.combo = Combo(options, default if default in self.labels else None)
        self.combo.setAccessibleName(ui("결과 파일 저장 위치"))
        if optional and not automatic and default not in self.labels:
            self.combo.pick("")
        if not optional and self.combo.count() and self.combo.currentIndex() < 0:
            self.combo.setCurrentIndex(0)
        self.combo.currentIndexChanged.connect(self.refresh)
        if automatic:
            top = option_row(ui("결과 파일 저장"), self.combo)
        else:
            top = row(spacing=10)
            top.addWidget(label(ui("결과 파일 저장"), "strong"))
            top.addWidget(self.combo, 1)
        choose = button(ui("찾아보기…") if automatic else ui("폴더 선택"), "outline", "folder")
        choose.clicked.connect(self.browse)
        choose.setVisible(self.mode == "ask")
        top.addWidget(choose)
        outer.addLayout(top)
        self.note = label("", "small", True)
        outer.addWidget(self.note)
        self.refresh()

    def value(self):
        return self.combo.currentData() or ""

    def restore(self, path):
        if path and self.mode == "ask" and self.combo.findData(path) < 0:
            self.combo.addItem(Path(path).name, path)
        self.combo.pick(path)

    def browse(self):
        path = QFileDialog.getExistingDirectory(
            self, ui("결과를 복사할 폴더"), self.value() or self.owner.session.cwd
        )
        if not path:
            return
        try:
            folder, _ = exports.folder_info(str(Path(path)))
            if folder == Path(self.owner.session.cwd):
                raise ConfigError(ui("작업 폴더에는 이미 원본이 저장됩니다."))
        except ConfigError as exc:
            self.note.setText(notice(str(exc)))
            return
        if self.combo.findData(str(folder)) < 0:
            self.combo.addItem(folder.name, str(folder))
        self.combo.pick(str(folder))
        self.refresh()

    def refresh(self):
        dest = self.value()
        if self.combo.currentData() is None and self.combo.currentIndex() >= 0:
            self.note.setText(ui("요청한 위치에 사본을 저장합니다. 필요한 권한은 대화에서 확인합니다."))
        elif dest:
            detail = (
                ui("승인된 폴더") if exports.trusted(self.owner.cfg, self.scope, dest) else ui("완료 후 저장 권한 확인")
            )
            self.note.setText(detail + "   ·   " + dest)
        else:
            self.note.setText(
                ui("설정에서 저장 폴더를 먼저 허용하세요.")
                if self.mode == "trusted" and not self.labels
                else ui("다른 위치를 고르면 원본을 유지하고 사본을 저장합니다.")
            )


class DestinationDialog(Dialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle(ui("결과 파일 저장"))
        self.setMinimumWidth(479)
        body = box(self, (26, 22, 26, 20), 15)
        body.addWidget(label(ui("저장할 폴더 선택"), "head"))
        self.location = Location(owner, "바탕화면", False)
        body.addWidget(self.location)
        bar = row(spacing=9)
        bar.addStretch()
        no = button(ui("취소"), "outline")
        no.clicked.connect(self.reject)
        bar.addWidget(no)
        yes = button(ui("파일 확인"), "primary")
        yes.clicked.connect(self.accept)
        yes.setEnabled(bool(self.location.value()))
        self.location.combo.currentIndexChanged.connect(lambda: yes.setEnabled(bool(self.location.value())))
        bar.addWidget(yes)
        body.addLayout(bar)


class ExportPrompt(InlinePrompt):
    def __init__(self, owner, prepared):
        t = strings(owner.cfg)
        super().__init__(owner, t("copyQuestion"))
        self.owner = owner
        self.prepared = prepared
        self.remember = False
        self.loading = False
        body = self.body
        head = row(spacing=9)
        head.addWidget(pic("folder", 18))
        head.addWidget(label(t("copyQuestion"), "head", True))
        head.addStretch()
        head.addWidget(label("Nexus", "tag"))
        body.addLayout(head)
        # Sidebar exports can refer to a conversation other than the active one.
        self.source = Path(owner.session.cwd)
        self.origin = self.source / prepared.plan.output_root
        self.locations = ApprovalText(t("saveFolders"),
                                      f"{t('destination')}   {prepared.destination}\n{t('source')}   {self.origin}", 118)
        body.addWidget(self.locations)
        tools = row(spacing=9)
        self.count = label("", "strong")
        tools.addWidget(self.count)
        tools.addStretch()
        self.add = button(t("pickOutput" if prepared.plan.output_root else "pickWork"), "link")
        self.add.clicked.connect(self.browse)
        tools.addWidget(self.add)
        body.addLayout(tools)
        content = Page()
        self.rows = box(content, (0, 0, 9, 0), 0)
        self.files_area = scroll(content)
        self.files_area.setFixedHeight(72 if len(prepared.files) < 2 else 116)
        body.addWidget(self.files_area)
        self.warn = label("", "warning", True)
        self.warn.hide()
        body.addWidget(self.warn)
        body.addWidget(line())
        self.is_trusted = exports.trusted(owner.cfg, prepared.plan.scope, prepared.destination)
        self.info = label(
            t("copyInfo")
            + ("" if self.is_trusted else " " + t("trustInfo")),
            "small", True)
        body.addWidget(self.info)
        bar = row(spacing=8)
        if self.is_trusted:
            self.no.setText(t("cancel"))
            self.no.setAccessibleName(t("cancel"))
            self.no.setToolTip(t("cancel") + " (Esc)")
            self.yes.setText(t("saveSelected"))
        else:
            self.no.setObjectName("deny")
        bar.addWidget(self.no)
        bar.addStretch()
        self.always = button(t("alwaysFolder"), "outline")
        self.always.setVisible(not self.is_trusted)
        self.always.clicked.connect(self.persist)
        bar.addWidget(self.always)
        bar.addWidget(self.yes)
        body.addLayout(bar)
        self.render(
            {
                f.name
                for f in prepared.files
                if not f.manual and Path(f.name).suffix.lower() in exports.SAFE_AUTO
            }
        )

    def selected(self):
        return tuple(k for k, c in self.checks.items() if c.isChecked())

    def render(self, selected):
        wipe(self.rows)
        self.checks = {}
        for f in self.prepared.files:
            panel = frame("row")
            panel.setCursor(Qt.CursorShape.PointingHandCursor)
            r = row(panel, (1, 9, 4, 10), 11)
            cb = Check()
            cb.setAccessibleName(f.name)
            cb.setChecked(f.name in selected)
            self.checks[f.name] = cb
            cb.toggled.connect(self.refresh)
            r.addWidget(cb)
            text = box(spacing=3)
            text.addWidget(file_label(f.name.removeprefix(self.prepared.plan.output_root)))
            text.addWidget(label(ui(f.reason), "small", True))
            r.addLayout(text, 1)
            r.addWidget(label(size_label(f.mark[2]), "small"))
            panel.mouseReleaseEvent = lambda e, c=cb: (
                c.click() if e.button() == Qt.MouseButton.LeftButton else None
            )
            self.rows.addWidget(panel)
        if not self.checks:
            self.rows.addWidget(
                label(
                    self.t("noFiles"),
                    "muted",
                    True,
                )
            )
        self.rows.addStretch()
        self.refresh()

    def refresh(self):
        selected = self.selected()
        self.count.setText(self.t("selected", count=len(selected)))
        self.yes.setEnabled(bool(selected) and not self.loading)
        self.always.setEnabled(self.yes.isEnabled())
        self.add.setEnabled(not self.loading)

    def persist(self):
        self.remember = True
        self.accept()

    def browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, self.t("chooseSource"), str(self.origin))
        if not paths:
            return
        self.loading = True
        self.refresh()
        self.warn.setText(self.t("checking"))
        self.warn.show()

        def ready(items, error):
            if not isValid(self) or not self.isVisible():
                return
            self.loading = False
            if error:
                self.warn.setText(self.t("invalidFile") + " " + error)
                self.refresh()
                return
            self.warn.hide()
            existing = {f.name: f for f in self.prepared.files}
            existing.update({f.name: f for f in items})
            self.prepared = replace(self.prepared, files=tuple(existing.values()))
            self.render(set(self.selected()) | {f.name for f in items})

        source, prefix = self.source, self.prepared.plan.output_root
        self.owner.bus.submit(lambda: exports.chosen_by_user(source, paths, output_root=prefix), ready, info=True)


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
        heading = ui("전체 허용을 기본값으로 설정할까요?" if persistent else "이 세션에서 전체 허용을 켤까요?")
        title.addWidget(label(heading, "title", True), 1)
        body.addLayout(title)
        content = Page()
        details = box(content, (0, 1, 6, 2), 13)
        details.addWidget(
            label(
                ui("파일을 변경하는 AI는 추가 확인 없이 다음 작업을 할 수 있습니다."),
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
                ui("이 프로젝트에서 새로 시작하거나 다시 여는 대화에도 적용됩니다. 설정에서 변경할 때까지 유지됩니다."
                   if persistent else "현재 세션에서만 적용됩니다. 대화를 전환하거나 앱을 닫으면 프로젝트 기본값으로 돌아갑니다."),
                "desc",
                True,
            )
        )
        details.addWidget(label(ui("검토는 읽기 전용이며 Windows와 서비스의 제한은 유지됩니다."), "desc", True))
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
