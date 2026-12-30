"""Read-only stage details for current and saved replies."""
from __future__ import annotations

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from nexus_desktop.locales.interface import ui
from nexus_terminal.providers import LABELS, cache_stats
from nexus_terminal.textutil import public_text
from .visuals import Dialog, Page, box, button, frame, label, row, scroll, service_label


class Details(Dialog):
    def __init__(self, parent, answer, cwd):
        super().__init__(parent)
        self.setWindowTitle(ui("단계 상세"))
        bounds = self.screen().availableGeometry()
        self.setMinimumSize(435, 380)
        self.resize(min(600, bounds.width()-60), min(660, bounds.height()-70))
        name = answer["provider"]
        layout = box(self, (26, 22, 26, 20), 13)
        head = row(spacing=9)
        head.addWidget(service_label(name, role="head"))
        head.addWidget(label(ui(answer["role"]), "medium"))
        head.addStretch()
        if answer.get("elapsed") is not None:
            head.addWidget(label(ui("{seconds:.1f}초", seconds=answer["elapsed"]), "tag"))
        layout.addLayout(head)
        body = Page()
        content = box(body, (0, 2, 9, 4), 14)
        card = frame("row")
        summary = box(card, (0, 0, 2, 15), 8)
        summary.addWidget(label(ui("실행 정보"), "strong"))
        self.values = {}

        def field(key, value, container):
            r = row(spacing=16)
            r.addWidget(label(key, "desc"))
            r.addStretch()
            item = label(str(value), "normal", True)
            item.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            item.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            r.addWidget(item, 1)
            container.addLayout(r)
            self.values[key] = str(value)

        field(ui("모델"), answer.get("model") or ui("정보 없음"), summary)
        field(ui("추론 강도"), answer.get("effort") or ui("정보 없음"), summary)
        content.addWidget(card)
        token_card = frame("message")
        tokens = box(token_card, (0, 0, 2, 8), 8)
        tokens.addWidget(label(ui("이 단계의 토큰 사용량"), "strong"))
        usage = answer.get("usage") or {}
        stats = cache_stats(name, usage)
        if stats:
            for key, title in (("total", ui("전체 입력")), ("fresh", ui("신규 입력")), ("cached", ui("캐시 읽기"))):
                field(title, f"{stats[key]:,}", tokens)
            field(ui("캐시 읽기 비율"), f"{stats['percent']:.1f}%", tokens)
        else:
            tokens.addWidget(label(ui("전체 입력과 캐시 비율을 계산할 정보가 부족합니다."), "muted", True))
        if "write" in usage and name == "claude":
            field(ui("신규 입력 중 캐시 쓰기"), f"{usage['write']:,}", tokens)
        field(ui("출력"), f"{usage['output']:,}" if "output" in usage else ui("정보 없음"), tokens)
        if usage.get("own") or usage.get("unmeasured"):  # an unknown share must not look like none
            known = f"{usage['own']:,}" if usage.get("own") else ""
            field(ui("그중 자체 하위 에이전트"), ui("{known} + 미집계", known=known) if known and usage.get("unmeasured") else known or ui("미집계"), tokens)
        tokens.addWidget(label(ui("각 CLI가 보고한 값입니다. 구독 한도 차감률과는 다를 수 있습니다."), "muted", True))
        content.addWidget(token_card)
        for title, key in ((ui("CLI가 보고한 파일 변경"), "files"), (ui("제한된 도구"), "denials")):
            items = answer.get(key, [])
            if items:
                content.addWidget(label(title, "strong"))
                text = QPlainTextEdit()
                text.setReadOnly(True)
                text.setObjectName("logs")
                text.setFixedHeight(min(150, 37+len(items)*18))
                text.setPlainText("\n".join(public_text(str(f)) for f in items))
                content.addWidget(text)
        content.addStretch()
        layout.addWidget(scroll(body), 1)
        actions = row(spacing=9)
        folder = button(ui("작업 폴더"), "outline", "folder")
        folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(cwd)))
        actions.addWidget(folder)
        actions.addStretch()
        share = button(ui("정보 복사"), "outline", "copy")

        def copy():
            info = [LABELS[name] + " · " + ui(answer["role"])]
            if answer.get("elapsed") is not None:
                info.append(ui("소요 시간  {seconds:.1f}초", seconds=answer["elapsed"]))
            info.extend(f"{key}  {v}" for key, v in self.values.items())
            QApplication.clipboard().setText("\n".join(info))
            share.setText(ui(" 복사됨"))

        share.clicked.connect(copy)
        actions.addWidget(share)
        close = button(ui("닫기"), "primary")
        close.clicked.connect(self.accept)
        actions.addWidget(close)
        layout.addLayout(actions)
