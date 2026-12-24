"""Provider-specific model choices, edited locally until the user saves."""
from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Qt

from nexus_desktop.locales.interface import ui
from nexus_terminal import providers
from .engine import client_name, model_options, model_title
from .organize import Check
from .visuals import Dialog, Page, Switch, box, button, frame, label, line, row, scroll


class ModelAccess(Dialog):
    def __init__(self, owner, name, models, allowed):
        super().__init__(owner)
        self.setWindowTitle(ui("{client} 사용 모델", client=client_name(name)))
        self.setMinimumSize(466, 390)
        self.resize(548, min(680, owner.screen().availableGeometry().height() - 72))
        body = box(self, (24, 22, 24, 19), 11)
        body.addWidget(label(self.windowTitle(), "title"))
        body.addWidget(label(ui("체크한 모델만 자동 배정과 직접 선택에 사용합니다. 추론 강도는 모델 설정에서 고를 수 있습니다."), "desc", True))
        if name == "agy":
            body.addWidget(label(ui("여기서 선택한 Claude도 Antigravity 계정으로 실행합니다. 오케스트레이터의 내부 모델은 Google이 관리합니다."), "desc", True))
        rule = row(spacing=10)
        rule.addWidget(label(ui("새 모델까지 모두 허용"), "medium"))
        rule.addStretch()
        self.unrestricted = Switch(ui("새 모델까지 모두 허용"), allowed is None)
        rule.addWidget(self.unrestricted)
        body.addLayout(rule)
        body.addWidget(line())
        bar = row(spacing=6)
        self.count = label("", "muted")
        bar.addWidget(self.count)
        bar.addStretch()
        self.all = button(ui("현재 모두 선택"), "link")
        self.clear = button(ui("선택 해제"), "link")
        self.all.clicked.connect(lambda: self.select(True))
        self.clear.clicked.connect(lambda: self.select(False))
        bar.addWidget(self.all)
        bar.addWidget(self.clear)
        body.addLayout(bar)
        page = Page()
        items = box(page, (0, 0, 8, 2), 0)
        self.checks = {}
        for key in model_options(name, models):
            if not providers.can_pin(name, key):
                continue  # An unresolved Claude alias cannot pin a version.
            title = model_title(name, models, key)
            panel = frame("row")
            inside = row(panel, (1, 9, 6, 10), 11)
            check = Check()
            check.setAccessibleName(title)
            check.setChecked(allowed is None or key in allowed)
            check.setCursor(Qt.CursorShape.PointingHandCursor)
            check.toggled.connect(self.changed)
            self.checks[key] = check
            inside.addWidget(check)
            text = box(spacing=2)
            text.addWidget(label(title, "medium", True))
            text.addWidget(label(key, "small", True))
            inside.addLayout(text, 1)
            panel.setCursor(Qt.CursorShape.PointingHandCursor)
            panel.mouseReleaseEvent = lambda e, c=check: c.click() if e.button() == Qt.MouseButton.LeftButton else None
            items.addWidget(panel)
        items.addStretch()
        body.addWidget(scroll(page), 1)
        self.hint = label("", "desc", True)
        body.addWidget(self.hint)
        footer = row(spacing=9)
        footer.addStretch()
        cancel = button(ui("취소"), "outline")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.apply = button(ui("저장"), "primary")
        self.apply.clicked.connect(self.accept)
        footer.addWidget(self.apply)
        body.addLayout(footer)
        self.unrestricted.toggled.connect(self.toggle_rule)
        self.refresh()

    def selection(self):
        if self.unrestricted.isChecked():
            return None
        return [key for key, check in self.checks.items() if check.isChecked()]

    def changed(self):
        with QSignalBlocker(self.unrestricted):
            self.unrestricted.setChecked(False)
        self.refresh()

    def toggle_rule(self, on):
        if on:
            self.select(True, unrestricted=True)
        else:
            self.refresh()

    def select(self, checked, unrestricted=False):
        with QSignalBlocker(self.unrestricted):
            self.unrestricted.setChecked(unrestricted)
        for check in self.checks.values():
            with QSignalBlocker(check):
                check.setChecked(checked)
        self.refresh()

    def refresh(self):
        n = sum(c.isChecked() for c in self.checks.values())
        self.count.setText(ui("{num}/{total}개 선택", num=n, total=len(self.checks)))
        self.apply.setEnabled(n > 0)
        self.clear.setEnabled(n > 0)
        self.hint.setText(ui("모델을 하나 이상 선택하세요. 서비스는 연결 설정에서 끌 수 있습니다.") if not n else
                          ui("새로 출시되는 모델도 자동으로 사용할 수 있습니다.") if self.unrestricted.isChecked() else
                          ui("선택한 모델만 허용합니다. 새 모델은 직접 체크해야 사용할 수 있습니다."))
