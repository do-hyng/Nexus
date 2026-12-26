"""The first screen, while Nexus has no folder to work in."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QFileDialog, QWidget

from .engine import preferences
from .locales.interface import ui
from .visuals import Elided, box, button, fit_window, frame, label, pic, row, tint_titlebar, tone


RECENT = 4  # as many as the smallest window has room for


class Welcome(QWidget):
    """As large as the main window and in its place, so that choosing a folder feels like one app."""

    def __init__(self, data, missing=""):
        super().__init__()
        self.chosen = None
        self.loop = QEventLoop()
        self.setObjectName("page")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setWindowTitle("Nexus")
        fit_window(self)
        outer = row(self)
        outer.addWidget(self.sidebar())
        whole = row(margin=24)
        outer.addLayout(whole, 1)
        middle = QWidget()
        middle.setMaximumWidth(560)
        whole.addStretch(1)
        whole.addWidget(middle, 6)
        whole.addStretch(1)
        page = box(middle, 0, 12)
        page.addStretch()
        heading = row(spacing=13)
        heading.addStretch()
        heading.addWidget(pic("logo", 32))
        heading.addWidget(label(ui("작업할 폴더를 골라 주세요"), "hero"))
        heading.addStretch()
        page.addLayout(heading)
        words = box(spacing=4)
        for text in (ui("AI는 이 폴더에서 파일을 읽고, 만들고, 고칩니다."), ui("처음이라면 빈 폴더를 새로 만들어 고르는 것이 좋습니다."),
                     ui("나중에 창 위쪽의 폴더 이름을 눌러 언제든 바꿀 수 있습니다.")):
            line = label(text, "desc", True)
            line.setAlignment(Qt.AlignmentFlag.AlignCenter)
            words.addWidget(line)
        page.addLayout(words)
        self.alert = frame("alert")
        self.reason = label("", "alertText", True)
        row(self.alert, (15, 10, 15, 10)).addWidget(self.reason)
        page.addWidget(self.alert)
        self.warn(missing)
        page.addSpacing(6)
        self.pick = button(ui("폴더 선택"), "primary", "folder", color="on_primary")
        self.pick.clicked.connect(self.browse)
        page.addWidget(self.pick, 0, Qt.AlignmentFlag.AlignHCenter)
        self.recent = []
        for path in [p for p in preferences(data)["recent"] if p != missing][:RECENT]:
            self.offer(page, path)
        page.addStretch()
        self.pick.setFocus()

    def sidebar(self):
        """The frame of the main window. Its list is empty until there is a folder."""
        nav = frame("nav")
        nav.setFixedWidth(256)
        left = box(nav, (10, 12, 10, 10), 2)
        brand = row(margin=(8, 0, 0, 12), spacing=9)
        brand.addWidget(pic("logo", 26))
        brand.addWidget(label("Nexus", "brand"))
        brand.addStretch()
        left.addLayout(brand)
        hint = row(margin=(9, 0, 9, 0))
        hint.addWidget(label(ui("폴더를 고르면 그 폴더에서 나눈 대화가 여기에 표시됩니다."), "navMuted", True))
        left.addLayout(hint)
        left.addStretch()
        return nav

    def offer(self, page, path):
        if not self.recent:
            page.addSpacing(10)
            page.addWidget(label(ui("최근 폴더"), "muted"))
        entry = button("", "folderRow", name=path)
        entry.setMinimumHeight(52)
        words = box(entry, (14, 7, 14, 7), 1)
        words.addWidget(label(Path(path).name or path, "medium"))
        words.addWidget(Elided(path, "small", entry))
        entry.clicked.connect(lambda: self.use(path))
        self.recent.append(entry)
        page.addWidget(entry)

    def warn(self, path):
        self.alert.setVisible(bool(path))
        self.reason.setText(ui("이 폴더를 찾을 수 없습니다. 다른 폴더를 골라 주세요.\n{path}", path=path) if path else "")

    def browse(self):
        folder = QFileDialog.getExistingDirectory(self, ui("작업 폴더 선택"))
        if folder:
            self.use(folder)

    def use(self, path):
        if Path(path).is_dir():
            self.chosen = path
            self.setEnabled(False)  # it stays in view until the main window is there
            self.loop.quit()
        else:
            self.warn(path)

    def choose(self):
        """Wait for a folder. None when the window was closed instead."""
        self.show()
        self.loop.exec()
        return self.chosen

    def showEvent(self, event):
        tint_titlebar(self, tone("nav"))
        super().showEvent(event)

    def closeEvent(self, event):
        self.loop.quit()
        super().closeEvent(event)
