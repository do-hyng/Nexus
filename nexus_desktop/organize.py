"""Thread and group management dialogs. None of them run providers."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QRectF, QSize, QSignalBlocker
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QLineEdit, QMessageBox, QRadioButton,
)
from nexus_desktop.locales.interface import count_ui, ui
from nexus_desktop.locales.notifications import notice
from nexus_terminal.config import ConfigError
from .library import title_of
from .outputs import MISSING, OBSERVED
from .visuals import C, Dialog, KeyboardFocus, Page, PathText, box, button, draw_art, file_label, frame, label, line, pic, row, scroll


class Check(KeyboardFocus, QCheckBox):
    def __init__(self):
        super().__init__()
        self.setFixedSize(22, 22)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        pen = QPainter(self)
        pen.setRenderHint(QPainter.RenderHint.Antialiasing)
        checked = self.isEnabled() and self.isChecked()
        color = C.primary if checked else C.focus if self.has_keyboard_focus() else C.muted if self.isEnabled() else C.edge
        pen.setPen(QPen(QColor(color), 1.6))
        pen.setBrush(QColor(C.primary if checked else C.page if self.isEnabled() else C.alt))
        pen.drawRoundedRect(QRectF(2, 2, 18, 18), 5, 5)
        if checked:
            draw_art(pen, self.rect(), "check", 16, C.on_primary)


class Choice(KeyboardFocus, QRadioButton):
    def sizeHint(self):
        return QSize(33+self.fontMetrics().horizontalAdvance(self.text()), 27)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        pen = QPainter(self)
        pen.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = C.accent if self.isChecked() or self.has_keyboard_focus() else C.muted if self.isEnabled() else C.edge
        pen.setPen(QPen(QColor(color), 1.6))
        top = self.height()/2 - 9
        pen.drawEllipse(QRectF(2, top, 18, 18))
        if self.isChecked():
            pen.setBrush(QColor(C.primary))
            pen.setPen(Qt.PenStyle.NoPen)
            pen.drawEllipse(QRectF(6, top+4, 10, 10))
        pen.setPen(QColor(C.text if self.isEnabled() else C.muted))
        pen.drawText(self.rect().adjusted(31, 0, 0, 0), Qt.AlignmentFlag.AlignVCenter, self.text())


def _footer(dialog, text, danger=False):
    controls = row(spacing=10)
    controls.addStretch()
    cancel = button(ui("취소"), "outline")
    cancel.clicked.connect(dialog.reject)
    controls.addWidget(cancel)
    dialog.apply = button(text, "danger" if danger else "primary")
    dialog.apply.clicked.connect(dialog.accept)
    controls.addWidget(dialog.apply)
    if danger:
        cancel.setDefault(True)
        cancel.setFocus()
    else:
        dialog.apply.setDefault(True)
    return controls


def _title(text, placeholder, maximum):
    field = QLineEdit(text)
    field.setAccessibleName(placeholder)
    field.setPlaceholderText(placeholder)
    field.setMaxLength(maximum)
    field.setClearButtonEnabled(True)
    field.selectAll()
    return field


class RenameDialog(Dialog):
    def __init__(self, owner, current):
        super().__init__(owner)
        self.setWindowTitle(ui("대화 이름 변경"))
        self.setFixedWidth(440)
        layout = box(self, (26, 22, 26, 20), 13)
        layout.addWidget(label(ui("대화 이름 변경"), "head"))
        self.name = _title(current, ui("대화 이름"), 70)
        layout.addWidget(self.name)
        layout.addWidget(label(ui("이름을 비우면 원래 제목으로 돌아갑니다."), "desc"))
        layout.addLayout(_footer(self, ui("저장")))
        self.name.setFocus()


class GroupDialog(Dialog):
    def __init__(self, owner, gid=None, selected=None):
        super().__init__(owner)
        self.setWindowTitle(ui("그룹 편집") if gid else ui("새 그룹"))
        self.gid = gid
        self.controls = {}
        self.groups = owner.organization.groups
        self.resize(532, min(660, owner.screen().availableGeometry().height()-72))
        self.setMinimumSize(440, 400)
        layout = box(self, (26, 22, 26, 20), 12)
        top = row(spacing=10)
        top.addWidget(label(ui("그룹 편집") if gid else ui("새 그룹 만들기"), "title"))
        top.addStretch()
        self.counter = label("", "tag")
        top.addWidget(self.counter)
        layout.addLayout(top)
        self.name = _title(self.groups.get(gid, {}).get("title", ""), ui("그룹 이름"), 32)
        layout.addWidget(self.name)
        layout.addWidget(label(ui("묶을 대화를 선택하세요. 다른 그룹의 대화를 선택하면 이 그룹으로 이동합니다."), "desc", True))
        self.query = _title("", ui("대화 또는 그룹 검색"), 120)
        self.query.textChanged.connect(self.search)
        layout.addWidget(self.query)
        content = Page()
        items = box(content, (0, 0, 9, 2), 0)
        for record in owner.entries:
            sid = record["id"]
            group = self.groups.get(record["group"], {}).get("title", "")
            panel = frame("row")
            inner = row(panel, (1, 9, 4, 10), 11)
            check = Check()
            check.setAccessibleName(record["title"])
            check.setChecked(record["group"] == gid if gid else sid == selected)
            check.toggled.connect(self.update_count)
            check.setCursor(Qt.CursorShape.PointingHandCursor)
            inner.addWidget(check)
            texts = box(spacing=3)
            texts.addWidget(label(record["title"], "normal", True))
            subtitle = (ui("고정됨   ·   ") if record["pinned"] else "") + (group or ui("그룹 없음"))
            texts.addWidget(label(subtitle, "small", True))
            inner.addLayout(texts, 1)
            items.addWidget(panel)
            panel.setCursor(Qt.CursorShape.PointingHandCursor)
            panel.mouseReleaseEvent = lambda e, c=check: c.click() if e.button() == Qt.MouseButton.LeftButton else None
            self.controls[sid] = (check, panel, (record["title"] + "\n" + group).casefold())
        self.none = label(ui("아직 저장된 대화가 없습니다. 빈 그룹을 먼저 만들 수 있어요."), "muted", True)
        self.none.setVisible(not owner.entries)
        items.addWidget(self.none)
        items.addStretch()
        layout.addWidget(scroll(content), 1)
        self.error = label("", "bad", True)
        self.error.hide()
        layout.addWidget(self.error)
        layout.addLayout(_footer(self, ui("저장") if gid else ui("그룹 만들기")))
        self.name.textChanged.connect(self.validate)
        self.update_count()
        self.validate()
        self.name.setFocus()

    def members(self):
        return [sid for sid, (check, _, _) in self.controls.items() if check.isChecked()]

    def update_count(self):
        self.counter.setText(ui("{num}개 선택", num=len(self.members())))

    def search(self, text):
        found = False
        for _, panel, searchable in self.controls.values():
            show = text.strip().casefold() in searchable
            panel.setVisible(show)
            found |= show
        self.none.setText(ui("검색 결과가 없습니다.") if text.strip() else ui("저장된 대화가 없습니다."))
        self.none.setVisible(not found)

    def validate(self):
        issue = ""
        try:
            text = title_of(self.name.text(), 32)
            if any(other != self.gid and entry["title"].casefold() == text.casefold()
                   for other, entry in self.groups.items()):
                issue = ui("이미 사용 중인 그룹 이름입니다.")
        except ConfigError as exc:
            issue = notice(str(exc)) if self.name.text() else ""
        self.error.setVisible(bool(issue))
        self.error.setText(issue)
        self.apply.setEnabled(bool(self.name.text().strip()) and not issue)


def size_label(n):
    if n < 1024:
        return f"{n:,} B"
    if n < 1024**2:
        return f"{n/1024:.1f} KB"
    if n < 1024**3:
        return f"{n/1024**2:.1f} MB"
    return f"{n/1024**3:.1f} GB"


class DeleteDialog(Dialog):
    def __init__(self, owner, title, preview):
        super().__init__(owner)
        self.preview = preview
        self.setWindowTitle(ui("대화 삭제"))
        self.setMinimumSize(518, 442 if preview.files else 372)
        self.resize(600, min(470+min(len(preview.files),4)*52 if preview.files else 384, owner.screen().availableGeometry().height()-60))
        outer = box(self, (26, 22, 26, 20), 12)
        heading = row(spacing=12)
        heading.addWidget(label(ui("대화를 삭제할까요?"), "title"))
        heading.addStretch()
        outer.addLayout(heading)
        # Scroll the description and files together. Keep the safety note and
        # the final decision visible, even with a long title in a short window.
        content = Page()
        body = box(content, (0, 0, 6, 0), 12)
        outer.addWidget(scroll(content), 1)
        body.addWidget(file_label(title, "strong"))
        body.addWidget(label(ui("Nexus에서 삭제한 대화는 복구할 수 없습니다."), "desc", True))
        if preview.state in ("uncertain", "running", "ready", "paused", "waiting") or preview.pending:
            body.addWidget(label(ui("중단된 단계와 대기 중인 추가 요청도 함께 지워집니다."), "warning", True))
        body.addWidget(line())
        self.only = Choice(ui("대화만 삭제하고 파일은 유지"))
        self.only.setChecked(True)
        body.addWidget(self.only)
        self.both = Choice(ui("대화와 함께 선택한 코드·앱·파일을 휴지통으로 이동"))
        self.both.setEnabled(any(item.enabled for item in preview.files))
        body.addWidget(self.both)
        sub = row(spacing=6)
        self.summary = label("", "muted", True)
        sub.addWidget(self.summary, 1)
        self.pick_all = button(ui("모두 선택"), "outline")
        self.pick_all.setAccessibleDescription(ui("선택 가능한 파일을 모두 선택합니다. 직접 확인이 필요한 파일과 외부 사본도 포함됩니다."))
        self.pick_all.clicked.connect(lambda: self.set_selection("all"))
        sub.addWidget(self.pick_all)
        self.confirmed = button(ui("확인된 파일만"), "link")
        self.confirmed.clicked.connect(lambda: self.set_selection("confirmed"))
        sub.addWidget(self.confirmed)
        self.clear = button(ui("선택 해제"), "link")
        self.clear.clicked.connect(lambda: self.set_selection("none"))
        sub.addWidget(self.clear)
        body.addLayout(sub)
        self.checks = {}
        if preview.files:
            body.addWidget(PathText(str(Path(owner.session.cwd) / preview.output_root), "small"))
            files = box()
            body.addLayout(files)
            for item in preview.files:
                panel = frame("row")
                inside = row(panel, (1, 9, 4, 10), 11)
                if item.enabled:
                    cb = Check()
                    cb.setAccessibleName(item.name)
                    # Include observed outputs from the dedicated folder in the review.
                    # These still require the separate explicit confirmation in accept().
                    cb.setChecked(not item.manual or item.reason == OBSERVED)
                    cb.toggled.connect(self.refresh)
                    cb.setCursor(Qt.CursorShape.PointingHandCursor)
                    self.checks[item] = cb
                    inside.addWidget(cb)
                else:
                    inside.addWidget(pic("trash" if item.reason == MISSING else "shield", 18))
                desc = box(spacing=3)
                gone = item.reason == MISSING
                name = item.name.removeprefix(preview.output_root) or ui("파일 목록 확인 불가")
                filename = file_label(name, "muted" if gone else "strong" if item.enabled else "medium")
                if gone:
                    filename.setProperty("removed", True)
                    filename.setAccessibleName(item.name + ui(" 삭제됨"))
                filename.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                desc.addWidget(filename)
                desc.addWidget(label(ui("이미 삭제했거나 다른 곳으로 옮긴 파일입니다.") if gone else ui(item.reason),
                                     "bad" if item.manual and not gone else "small", True))
                inside.addLayout(desc, 1)
                if item.enabled:
                    inside.addWidget(label(size_label(item.mark[2]), "small"))
                else:
                    inside.addWidget(label(ui("삭제됨") if gone else ui("보호"), "small" if gone else "tag"))
                files.addWidget(panel)
        body.addStretch()
        if not self.checks and any(f.reason == MISSING for f in preview.files):
            note = ui("취소선은 이미 삭제했거나 옮긴 파일입니다. 대화만 삭제할 수 있습니다.")
        elif preview.legacy or not preview.files:
            note = ui("생성 기록이 없는 이전 대화의 파일은 자동으로 선택하지 않습니다.") if preview.legacy else ui("함께 지울 수 있는 파일을 확인하지 못했습니다. 파일은 유지됩니다.")
        else:
            note = ui("선택한 파일을 옮긴 뒤 이 대화에서 만든 빈 폴더도 정리합니다. 선택하지 않은 파일과 설치된 프로그램은 유지됩니다.")
        outer.addWidget(label(note, "desc", True))
        outer.addLayout(_footer(self, ui("대화만 삭제"), True))
        self.both.toggled.connect(self.set_file_mode)
        self.set_file_mode(False)

    def selected(self):
        if not self.both.isChecked():
            return ()
        return tuple(item.name for item, check in self.checks.items() if check.isChecked())

    def set_selection(self, mode):
        if not self.both.isChecked():
            return
        for item, check in self.checks.items():
            with QSignalBlocker(check):
                check.setChecked(mode == "all" or (mode == "confirmed" and not item.manual))
        self.refresh()

    def set_file_mode(self, with_files):
        for check in self.checks.values():
            check.setEnabled(with_files)
        self.pick_all.setVisible(with_files)
        self.confirmed.setVisible(with_files and any(item.manual for item in self.checks)
                                  and any(not item.manual for item in self.checks))
        self.clear.setVisible(with_files)
        self.refresh()

    def refresh(self):
        with_files = self.both.isChecked()
        selected = set(self.selected())
        self.pick_all.setEnabled(with_files and len(selected) < len(self.checks))
        self.clear.setEnabled(bool(selected))
        total = sum(item.mark[2] for item in self.checks if item.name in selected)
        missing = sum(f.reason == MISSING for f in self.preview.files)
        safe = len(self.preview.files)-len(self.checks)-missing
        counts = (ui("{num}/{total}개 선택", num=len(selected), total=len(self.checks)) + " · " + size_label(total)
                  if with_files else ui("선택 가능 {num}개", num=len(self.checks)))
        skipped = " · ".join(text for text in (ui("보호 {num}개", num=safe) if safe else "",
                                               ui("삭제됨 {num}개", num=missing) if missing else "") if text)
        self.summary.setText(counts + (("\n" if with_files else " · ") + skipped if skipped else ""))
        self.apply.setText(count_ui(len(selected), "대화와 파일 1개 삭제", "대화와 파일 {num}개 삭제")
                           if with_files else ui("대화만 삭제"))
        self.apply.setEnabled(not with_files or bool(selected))

    def accept(self):
        if not self.apply.isEnabled():
            return
        selected = set(self.selected())
        extra = [e for e in self.checks if e.manual and e.name in selected]
        if extra:
            extra.sort(key=lambda e: not e.external)
            outside = sum(e.external for e in extra)
            question = QMessageBox(self)
            question.setWindowTitle(ui("선택한 파일 확인"))
            question.setTextFormat(Qt.TextFormat.PlainText)
            question.setText(count_ui(len(selected), "대화를 삭제하고 선택한 파일 1개를 휴지통으로 이동할까요?",
                                      "대화를 삭제하고 선택한 파일 {num}개를 휴지통으로 이동할까요?"))
            detail = count_ui(len(extra), "직접 확인이 필요한 파일 1개가 포함됩니다.", "직접 확인이 필요한 파일 {num}개가 포함됩니다.")
            if outside:
                detail += count_ui(outside, " 이 중 1개는 작업 폴더 밖에 저장한 사본입니다.", " 이 중 {num}개는 작업 폴더 밖에 저장한 사본입니다.")
            names = [item.name for item in extra]
            question.setInformativeText(detail + "\n\n" + "\n".join(names[:4]) +
                                        (ui("\n외 {num}개", num=len(names) - 4) if len(names) > 4 else ""))
            if len(names) > 4:
                question.setDetailedText("\n".join(names))
            question.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            question.setDefaultButton(QMessageBox.StandardButton.No)
            if question.exec() != QMessageBox.StandardButton.Yes:
                return
        super().accept()
