"""Local composer commands. A command never becomes a provider turn."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QSizePolicy

from . import exports
from .engine import session_access
from .locales.interface import ui
from .visuals import Dialog, Elided, Page, box, button, label, pic, row, scroll


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    aliases: tuple[str, ...] = ()


COMMANDS = (
    Command("/permissions", "현재 세션 권한 변경", ("/permissioins",)),
)


def matches(text, *, exact=False):
    """Only recognize a single slash token, never a file path or a line inside a prompt."""
    if "\n" in text or "\r" in text or not text.lstrip().startswith("/"):
        return []
    token = "/" + text.lstrip()[1:].strip().casefold()
    return [cmd for cmd in COMMANDS if any(
        word == token if exact else word.startswith(token) for word in (cmd.name, *cmd.aliases)
    )]


class CommandMenu(QFrame):
    """Keep focus in the editor while completing or choosing a local command."""
    requested = Signal(str)

    def __init__(self, editor):
        super().__init__()
        self.setObjectName("card")
        self.editor = editor
        self.choices = []
        self.index = 0
        self.rows = {}
        layout = box(self, 5, 2)
        for cmd in COMMANDS:
            item = button("", "command")
            item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            item.setCheckable(True)
            line = row(item, (12, 9, 12, 9), 12)
            line.addWidget(label(cmd.name, "strong"))
            line.addWidget(label(ui(cmd.description), "muted"))
            line.addStretch()
            line.addWidget(label("↵", "muted"))
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            item.clicked.connect(lambda checked=False, name=cmd.name: self.requested.emit(name))
            self.rows[cmd.name] = item
            layout.addWidget(item)
        self.hide()
        editor.textChanged.connect(self.refresh)
        editor.installEventFilter(self)

    def refresh(self):
        self.choices = matches(self.editor.toPlainText())
        for cmd in COMMANDS:
            item = self.rows[cmd.name]
            item.setVisible(cmd in self.choices)
            item.setAccessibleName(f"{cmd.name} · {ui(cmd.description)}")
        self.select(0)
        self.setVisible(bool(self.choices))

    def select(self, index):
        self.index = index
        for i, cmd in enumerate(self.choices):
            self.rows[cmd.name].setChecked(i == index)

    def current(self):
        if not self.isHidden() and self.choices:
            return self.choices[self.index].name
        # Dismissing autocomplete doesn't turn a complete command into a model request.
        exact = matches(self.editor.toPlainText(), exact=True)
        return exact[0].name if exact else None

    def eventFilter(self, watched, event):
        if (event.type() != QEvent.Type.KeyPress or self.isHidden() or not self.choices
                or self.editor.composing or event.modifiers() or self.editor.isReadOnly()):
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.hide()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.select((self.index + (1 if key == Qt.Key.Key_Down else -1)) % len(self.choices))
        elif key == Qt.Key.Key_Tab:
            self.editor.selectAll()
            self.editor.insertPlainText(self.current())
        else:
            return False
        return True


DESCRIPTIONS = {
    "manual": "추가 권한이 필요하면 대화에서 직접 승인하거나 거부해요.",
    "ask": "서비스가 먼저 검토하고 직접 확인이 필요할 때만 물어요.",
    "full": "확인 없이 프로젝트 밖의 파일을 변경하거나 명령을 실행할 수 있어요.",
    "read": "파일을 읽고 질문에 답해요. 파일을 변경하거나 사본을 저장하지 않아요.",
    "block": "프로젝트 안에서 작업하고 추가 권한 요청은 자동으로 거부해요.",
}


def permission_description(mode, switches):
    if mode == "ask" and not all(switches):
        return ui("꺼진 권한이 있어 자동 검토가 중지됐어요. 나머지 요청은 직접 승인해요.")
    return ui(DESCRIPTIONS[mode])


class PermissionPicker(Dialog):
    """Five shared session modes. This dialog only selects, it never grants access."""
    def __init__(self, owner):
        super().__init__(owner)
        self.mode = None
        default = exports.default_for(owner)
        self.current, switches = session_access(owner.cfg, owner.session.cwd, owner.session.access)
        self.options = {}
        self.setWindowTitle(ui("세션 권한"))
        screen = owner.screen().availableGeometry()
        self.resize(min(574, screen.width() - 42), min(534, screen.height() - 68))
        outer = box(self, (22, 18, 22, 16), 12)
        title = row(spacing=10)
        title.addWidget(pic("shield", 21, "text"))
        title.addWidget(label(ui("세션 권한"), "title"))
        title.addStretch()
        title.addWidget(label("/permissions", "muted"))
        outer.addLayout(title)
        scope = Elided(owner.session.cwd, "medium")
        scope.setToolTip(owner.session.cwd)
        outer.addWidget(scope)
        outer.addWidget(label(ui("Codex, Claude, Antigravity에 함께 적용됩니다. 대화를 전환하면 프로젝트 기본값으로 돌아갑니다."), "desc", True))
        page = Page()
        options = box(page, (1, 1, 4, 1), 3)
        for pos, (mode, name) in enumerate(exports.ACCESS_NAMES.items(), 1):
            description = permission_description(mode, switches)
            item = button("", "permissionOption")
            item.setCheckable(True)
            item.setChecked(mode == self.current)
            title = ui("{mode} · 기본값", mode=ui(name)) if mode == default else ui(name)
            item.setAccessibleName(f"{pos}. {title}")
            item.setAccessibleDescription(description)
            item.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            line = row(item, (14, 9, 14, 9), 14)
            line.addWidget(label(str(pos), "muted"))
            words = box(spacing=3)
            words.addWidget(label(title, "bad" if mode == "full" else "strong"))
            words.addWidget(label(description, "desc", True))
            line.addLayout(words, 1)
            if mode == self.current:
                line.addWidget(pic("check", 18, "text"))
            else:
                line.addSpacing(18)
            item.clicked.connect(lambda checked=False, value=mode: self.choose(value))
            item.installEventFilter(self)
            self.options[mode] = item
            options.addWidget(item)
        options.addStretch()
        self.area = scroll(page)
        outer.addWidget(self.area, 1)
        footer = row(spacing=8)
        self.settings = button(ui("권한 설정 열기"), "flat", "sliders", size=15)
        self.settings.clicked.connect(lambda: self.choose("settings"))
        footer.addWidget(self.settings)
        footer.addStretch()
        cancel = button(ui("취소"), "outline")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        outer.addLayout(footer)
        self.options[self.current].setFocus()

    def choose(self, mode):
        self.mode = mode
        self.accept()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress and not event.modifiers():
            keys = list(self.options.values())
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                delta = 1 if event.key() == Qt.Key.Key_Down else -1
                target = keys[(keys.index(watched) + delta) % len(keys)]
                target.setFocus()
                self.area.ensureWidgetVisible(target)
                return True
            if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
                if not event.isAutoRepeat():
                    watched.click()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if not event.modifiers() and Qt.Key.Key_1 <= event.key() < Qt.Key.Key_1 + len(self.options):
            if not event.isAutoRepeat():
                self.choose(list(self.options)[event.key() - Qt.Key.Key_1])
            event.accept()
            return
        super().keyPressEvent(event)
