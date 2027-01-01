"""Local composer commands. None of them reaches a model as text."""
from __future__ import annotations

from dataclasses import dataclass
import re
import string
from unicodedata import category

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QSizePolicy

from nexus_terminal.planner import COMPACT

from . import modes
from .locales.interface import ui
from .visuals import Dialog, Elided, Page, box, button, label, pic, plain_key, row, scroll


@dataclass(frozen=True)
class Command:
    name: str
    description: str
    aliases: tuple[str, ...] = ()


COMMANDS = (
    Command("/permissions", "현재 세션 권한 변경", ("/permissioins",)),
    Command(COMPACT, "지금까지의 대화를 요약해 압축"),
    Command("/tokens", "실시간 토큰 표시 켜기 또는 끄기"),
    Command("/model", "Nexus 또는 모델 선택"),
)
_LEADING = re.compile(r"^[\s\ufeff]+")  # A pasted BOM counts as whitespace at the start.


def _command_text(text):
    """Recognize '/ model' in both the picker and the guard against sending command arguments."""
    text = _LEADING.sub("", text)
    if text.startswith("/ "):
        return re.sub(r"^/ +model(?=\s|$)", "/model", text, flags=re.IGNORECASE)
    return text


def command_word(text):
    """Include a bare slash while typing. A path or punctuation inside the word rules it out."""
    match = re.match(r"/\S*", _command_text(text))
    if not match:
        return ""
    word = match[0]
    if any(c not in "-_:" and (c in string.punctuation or category(c).startswith("P")) for c in word[1:]):
        return ""
    # Allow prose about a Nexus command, as in /compact은 뭐야?
    for cmd in COMMANDS:
        end = len(cmd.name)
        if len(word) > end and word[:end].lower() == cmd.name:
            if word[end].isalpha() and not word[end].isascii():
                return ""
    return word


def unsupported(text):
    """No command belongs at the start of a message to a client."""
    return len(command_word(text)) > 1


def command_notice():
    return ui("Nexus 명령어는 {commands}뿐이에요. /permissions, /tokens, /model은 단독으로 입력하세요. 글로 보내려면 앞에 다른 말을 넣어 주세요.",
              commands=", ".join(cmd.name for cmd in COMMANDS))


def compact_args(text):
    """Only a complete leading token takes arguments. A path or a mention is still prose."""
    parts = _LEADING.sub("", text).split(None, 1)
    return parts[1].rstrip() if len(parts) == 2 and parts[0].casefold() == COMPACT else ""


def matches(text, *, exact=False):
    """Keep autocomplete out of the arguments. Recognize them on submission only."""
    if not exact and ("\n" in text or "\r" in text):
        return []
    text = _command_text(text)
    if not text.startswith("/") or text[1:2].isspace():
        return []
    text = COMPACT if exact and compact_args(text) else text.rstrip()
    if not text.isascii():
        return []
    token = text.lower()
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
                or self.editor.composing or not plain_key(event)):
            return False
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.hide()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.select((self.index + (1 if key == Qt.Key.Key_Down else -1)) % len(self.choices))
        elif key == Qt.Key.Key_Tab:
            self.editor.complete_command(self.current())
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            # A command runs with Enter, whichever key sends a message.
            if not event.isAutoRepeat():
                self.editor.submitted.emit()
        else:
            return False
        return True


class ModelList(QFrame):
    """Two levels in the command area. The editor keeps the keyboard throughout."""

    ROOT = object()  # None is the Nexus group, just as it is in the bottom selector.

    def __init__(self, editor, provider):
        super().__init__()
        self.setObjectName("card")
        self.editor, self.provider = editor, provider
        self.service, self.selected = self.ROOT, None
        self.rows = {}
        layout = box(self, 5, 2)
        self.back = button("", "command")
        self.back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back.clicked.connect(self.go_back)
        heading = row(self.back, (12, 9, 12, 9), 12)
        self.caption = label("", "strong")
        heading.addWidget(self.caption)
        heading.addStretch()
        heading.addWidget(label("←", "muted"))
        layout.addWidget(self.back)
        self.area = scroll(QFrame())
        self.area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        # The first selection can precede the layout of a newly opened list.
        self.area.verticalScrollBar().rangeChanged.connect(self.reveal)
        layout.addWidget(self.area)
        self.hide()
        editor.installEventFilter(self)
        editor.content_changed.connect(self.hide)
        provider.installEventFilter(self)
        provider.opening.connect(self.hide)
        provider.refreshed.connect(self.refresh)

    def open(self):
        if self.provider.isEnabled():
            self.provider.opening.emit()
            self.editor.setFocus()
            self.show_page(self.ROOT, self.provider.currentData())

    def go_back(self):
        self.show_page(self.ROOT, self.service)

    def show_page(self, service, selected):
        self.service = service
        self.rows = {}
        self.area.takeWidget().deleteLater()
        page = QFrame()
        self.items = box(page, spacing=2)
        self.area.setWidget(page)
        self.back.setVisible(service is not self.ROOT)
        self.show()
        self.refresh()
        if selected not in self.rows or not self.rows[selected].isEnabled():
            selected = next((k for k, item in self.rows.items() if item.isEnabled()), None)
        self.select(selected)

    def add_choice(self, key, title):
        item = self.rows[key] = button("", "command")
        item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        item.setCheckable(True)
        line = row(item, (12, 9, 12, 9), 12)
        if self.service is not self.ROOT:
            item.title = Elided(title, "strong", item)
            line.addWidget(item.title, 1)
        else:
            line.addWidget(label(title, "strong"))
            item.detail = label("", "muted")
            line.addWidget(item.detail)
            line.addStretch()
        item.mark = label("", "muted")
        line.addWidget(item.mark)
        line.addWidget(label("›" if self.service is self.ROOT else "↵", "muted"))
        item.clicked.connect(lambda checked=False: self.choose(key))
        self.items.addWidget(item)
        return item

    def refresh(self):
        if self.isHidden():
            return
        p = self.provider
        root = self.service is self.ROOT
        choices = p.GROUPS if root else p.available(self.service)
        current = p.currentData() if root else p.choice()
        if not root:
            title = p.GROUPS[self.service] + "   ·" + ui("  뒤로")
            self.caption.setText(title)
            self.back.setAccessibleName(title)
        # Never put a different model under a pending click during a catalog refresh.
        for key, item in self.rows.items():
            if key not in choices:
                item.setEnabled(False)
        for key, title in choices.items():
            item = self.rows.get(key) or self.add_choice(key, title)
            detail = ""
            if root:
                available = p.available(key)
                if key is None:
                    detail = " / ".join(available.values())
                else:
                    count = len(available)
                    detail = ui("모델 1개") if count == 1 else ui("모델 {total}개", total=count)
                item.detail.setText(detail)
                item.setEnabled(bool(available))
            else:
                item.title.set_full(title)
                item.setEnabled(True)
            item.mark.setText("✓" if current == key else "")
            item.setAccessibleName(" · ".join(filter(None, (title, detail, item.mark.text()))))
        if self.rows:
            height = next(iter(self.rows.values())).minimumSizeHint().height()
            visible = min(len(self.rows), 4 if root else 3)
            self.area.setFixedHeight(height * visible + self.items.spacing() * (visible - 1))

    def select(self, key):
        self.selected = key
        for name, item in self.rows.items():
            item.setChecked(name == key)
        if key in self.rows:
            QTimer.singleShot(0, self, self.reveal)

    def reveal(self):
        if not self.isHidden() and self.selected in self.rows:
            self.area.ensureWidgetVisible(self.rows[self.selected], 0, 0)

    def choose(self, key):
        if self.isHidden() or key not in self.rows or not self.rows[key].isEnabled():
            return
        if self.service is self.ROOT:
            self.show_page(key, self.provider.choice())
        else:
            self.hide()
            self.provider.select_choice(key)

    def eventFilter(self, watched, event):
        if self.isHidden():
            return False
        if watched is self.provider:
            if event.type() == QEvent.Type.EnabledChange and not self.provider.isEnabled():
                self.hide()
            return False
        if event.type() in (QEvent.Type.FocusOut, QEvent.Type.Hide):
            self.hide()
        if event.type() != QEvent.Type.KeyPress or self.editor.composing:
            return False
        key = event.key()
        enter = key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if modifiers and not (enter and modifiers == Qt.KeyboardModifier.ControlModifier):
            return False
        if key == Qt.Key.Key_Escape:
            self.hide()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Backspace) and self.service is not self.ROOT:
            self.go_back()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
            keys = [k for k, item in self.rows.items() if item.isEnabled()]
            if keys:
                if key in (Qt.Key.Key_Home, Qt.Key.Key_End) or self.selected not in keys:
                    self.select(keys[-1 if key in (Qt.Key.Key_End, Qt.Key.Key_Up) else 0])
                else:
                    delta = 1 if key == Qt.Key.Key_Down else -1
                    self.select(keys[(keys.index(self.selected) + delta) % len(keys)])
        elif enter or (key == Qt.Key.Key_Right and self.service is self.ROOT):
            if not event.isAutoRepeat():
                self.choose(self.selected)
        else:
            return False
        return True


DESCRIPTIONS = {
    "auto": "묻지 않고 진행하고, 위험할 수 있는 일은 각 AI가 먼저 판단해요. 꼭 필요할 때만 물어요.",
    "manual": "추가 권한이 필요한 일은 대화에서 직접 승인하거나 거부해요.",
    "read": "파일을 읽고 질문에 답하거나 계획을 세워요. 파일을 변경하지 않아요.",
    "full": "확인 없이 프로젝트 밖의 파일을 변경하거나 명령을 실행할 수 있어요.",
}


def permission_description(mode):
    return ui(DESCRIPTIONS[mode])


class PermissionPicker(Dialog):
    """Shared session modes. This dialog only selects, it never grants access."""
    def __init__(self, owner):
        super().__init__(owner)
        self.mode = None
        default = modes.default_for(owner)
        selection = owner.session.next_access or owner.session.access
        self.current = selection.mode(owner.cfg, owner.session.cwd)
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
        outer.addWidget(scope)
        explanation = (ui("지금 선택한 권한은 이번 작업이 끝나면 이 대화에 적용돼요.")
                       if owner.state in ("running", "stopping") else
                       ui("이 대화의 메인 AI와 도우미에 함께 적용됩니다. 새 대화는 프로젝트 기본 권한으로 시작합니다."))
        outer.addWidget(label(explanation, "desc", True))
        page = Page()
        options = box(page, (1, 1, 4, 1), 3)
        for pos, (mode, name) in enumerate(modes.ACCESS_NAMES.items(), 1):
            description = permission_description(mode)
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
        self.settings.setEnabled(owner.can_navigate() and not owner.has_work())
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
        if event.type() == QEvent.Type.KeyPress and plain_key(event):
            keys = list(self.options.values())
            if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
                delta = 1 if event.key() == Qt.Key.Key_Down else -1
                target = keys[(keys.index(watched) + delta) % len(keys)]
                target.setFocus(Qt.FocusReason.TabFocusReason if delta > 0 else Qt.FocusReason.BacktabFocusReason)
                self.area.ensureWidgetVisible(target)
                return True
            if event.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
                if not event.isAutoRepeat():
                    watched.click()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event):
        if plain_key(event) and Qt.Key.Key_1 <= event.key() < Qt.Key.Key_1 + len(self.options):
            if not event.isAutoRepeat():
                self.choose(list(self.options)[event.key() - Qt.Key.Key_1])
            event.accept()
            return
        super().keyPressEvent(event)
