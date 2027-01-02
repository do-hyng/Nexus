"""Local composer commands. None of them reaches a model as text."""
from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
import re
import string
from unicodedata import category

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QSizePolicy

from nexus_terminal.config import ConfigError
from nexus_terminal.planner import COMPACT

from . import modes
from .locales.interface import ui
from .visuals import Elided, box, button, label, plain_key, row, scroll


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
INSET = (12, 7, 12, 7)  # a button ignores its layout when it reports a height, so the text has to fit between these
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
            line = row(item, INSET, 12)
            line.addWidget(label(cmd.name, "strong"))
            line.addWidget(label(ui(cmd.description), "muted"))
            line.addStretch()
            if cmd.name in ("/permissions", "/model"):  # a list follows
                line.addWidget(label("›", "muted"))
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


class ChoiceList(QFrame):
    """A selector below the message box, opened as a list in the command area. The editor keeps the keyboard throughout."""

    ROOT = object()  # None is the Nexus group, just as it is in the bottom selector.
    opened, closed = Signal(), Signal()

    def __init__(self, editor, control):
        super().__init__()
        self.setObjectName("card")
        self.editor, self.control = editor, control
        self.page, self.selected = self.ROOT, None
        self.rows = {}
        layout = box(self, 5, 2)
        self.back = button("", "command")
        self.back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back.clicked.connect(self.go_back)
        heading = row(self.back, INSET, 12)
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
        control.installEventFilter(self)
        control.opening.connect(self.hide)

    # What a list shows and does -------------------------------------------
    def entries(self):
        """(key, title, a few words beside it or None, whether it can be chosen) for each row of this page."""
        raise NotImplementedError

    def heading(self):
        """The title of a page below the first one."""
        raise NotImplementedError

    def current(self):
        """The row that is in use now."""
        return self.control.currentData()

    def opens(self, key):
        """Whether this row leads to another page."""
        return False

    def chosen(self, key):
        raise NotImplementedError

    def dismiss(self):
        """Esc."""
        self.hide()

    # ------------------------------------------------------------------------
    def open(self):
        if self.control.isEnabled():
            self.control.opening.emit()
            self.opened.emit()
            self.editor.setFocus()
            self.show_page(self.ROOT, self.control.currentData())

    def hideEvent(self, event):
        super().hideEvent(event)
        self.closed.emit()

    def go_back(self):
        self.show_page(self.ROOT, self.page)

    def show_page(self, page, selected):
        self.page = page
        self.rows = {}
        self.area.takeWidget().deleteLater()
        content = QFrame()
        self.items = box(content, spacing=2)
        self.area.setWidget(content)
        self.back.setVisible(page is not self.ROOT)
        self.show()
        self.refresh()
        if selected not in self.rows or not self.rows[selected].isEnabled():
            selected = next((k for k, item in self.rows.items() if item.isEnabled()), None)
        self.select(selected)

    def add_choice(self, key, title, detail):
        item = self.rows[key] = button("", "command")
        item.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        item.setCheckable(True)
        line = row(item, INSET, 12)
        # Whatever comes last takes the free space and slides by under the pointer if it is longer.
        if detail is None:
            item.title, item.detail = Elided(title, "strong", item), None
            line.addWidget(item.title, 1)
        else:
            item.title, item.detail = label(title, "strong"), Elided(detail, "muted", item)
            line.addWidget(item.title)
            line.addWidget(item.detail, 1)
        if self.opens(key):
            line.addWidget(label("›", "muted"))
        item.clicked.connect(lambda checked=False: self.choose(key))
        self.items.addWidget(item)
        return item

    def refresh(self):
        if self.isHidden():
            return
        if self.page is not self.ROOT:
            title = self.heading() + "   ·" + ui("  뒤로")
            self.caption.setText(title)
            self.back.setAccessibleName(title)
        entries, current = list(self.entries()), self.current()
        # Never put a different choice under a pending click while the list is refreshed.
        for key in self.rows.keys() - {entry[0] for entry in entries}:
            self.rows[key].setEnabled(False)
        for key, title, detail, usable in entries:
            item = self.rows.get(key) or self.add_choice(key, title, detail)
            if detail is None:
                item.title.set_full(title)
            else:
                item.title.setText(title)
                item.detail.set_full(detail)
            item.setEnabled(usable)
            item.setAccessibleName(" · ".join(filter(None, (title, detail))))
            item.setAccessibleDescription(ui("현재 선택됨") if current == key else "")
        if self.rows:
            height = next(iter(self.rows.values())).minimumSizeHint().height()
            visible = min(len(self.rows), 4 if self.page is self.ROOT else 3)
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
        if not self.isHidden() and key in self.rows and self.rows[key].isEnabled():
            self.chosen(key)

    def eventFilter(self, watched, event):
        if self.isHidden():
            return False
        if watched is self.control:
            if event.type() == QEvent.Type.EnabledChange and not self.control.isEnabled():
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
            self.dismiss()
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Backspace) and self.page is not self.ROOT:
            self.go_back()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Home, Qt.Key.Key_End):
            keys = [k for k, item in self.rows.items() if item.isEnabled()]
            if keys:
                if key in (Qt.Key.Key_Home, Qt.Key.Key_End) or self.selected not in keys:
                    self.select(keys[-1 if key in (Qt.Key.Key_End, Qt.Key.Key_Up) else 0])
                else:
                    delta = 1 if key == Qt.Key.Key_Down else -1
                    self.select(keys[(keys.index(self.selected) + delta) % len(keys)])
        elif enter or (key == Qt.Key.Key_Right and self.opens(self.selected)):
            if not event.isAutoRepeat():
                self.choose(self.selected)
        else:
            return False
        return True


class ModelList(ChoiceList):
    """Nexus and the three services, then what each of them offers."""

    def __init__(self, editor, provider):
        super().__init__(editor, provider)
        provider.refreshed.connect(self.refresh)

    def heading(self):
        return self.control.GROUPS[self.page]

    def current(self):
        return self.control.currentData() if self.page is self.ROOT else self.control.choice()

    def entries(self):
        if self.page is not self.ROOT:
            for key, title in self.control.available(self.page).items():
                yield key, title, None, True
            return
        for key, title in self.control.GROUPS.items():
            models = self.control.available(key)
            detail = (" / ".join(models.values()) if key is None else
                      ui("모델 1개") if len(models) == 1 else ui("모델 {total}개", total=len(models)))
            yield key, title, detail, bool(models)

    def opens(self, key):
        return self.page is self.ROOT

    def chosen(self, key):
        if self.opens(key):
            self.show_page(key, self.control.choice())
        else:
            self.hide()
            self.control.select_choice(key)


DESCRIPTIONS = {
    "auto": "묻지 않고 진행하고, 위험할 수 있는 일은 각 AI가 먼저 판단해요. 꼭 필요할 때만 물어요.",
    "manual": "추가 권한이 필요한 일은 대화에서 직접 승인하거나 거부해요.",
    "read": "파일을 읽고 질문에 답하거나 계획을 세워요. 파일을 변경하지 않아요.",
    "full": "확인 없이 프로젝트 밖의 파일을 변경하거나 명령을 실행할 수 있어요.",
}
BRIEF = {  # beside the name in the list
    "auto": "묻지 않고 진행, 꼭 필요할 때만 확인",
    "manual": "추가 권한이 필요할 때마다 직접 승인",
    "read": "읽고 답하기만, 파일은 변경하지 않음",
    "full": "확인 없이 프로젝트 밖의 파일과 명령까지 허용",
}


FULL_ACCESS = ("전체 허용을 켜면 메인 AI와 도우미가 승인 없이 컴퓨터의 모든 파일을 바꾸고, 네트워크를 쓰는 명령도 실행할 수 있습니다.",
               "주의해서 사용하세요. 데이터가 사라지거나 유출되고 예상하지 못한 일이 생길 위험이 크게 높아집니다.")


def permission_description(mode):
    return ui(DESCRIPTIONS[mode])


class PermissionList(ChoiceList):
    """The modes for this chat. It only asks, the window applies the choice. Full access needs a yes of its own."""
    picked = Signal(str, object)  # the mode, and for full access the folder the user approved it for
    YES, NO = "yes", "no"

    def __init__(self, editor, access):
        super().__init__(editor, access)
        self.warning = QFrame()
        lines = box(self.warning, (12, 2, 12, 8), 6)
        for text, role in zip(FULL_ACCESS, ("noticeText", "bad")):
            lines.addWidget(label(ui(text), role, True))
        self.warning.hide()
        self.layout().insertWidget(1, self.warning)

    def open(self, folder, *, full=False):
        """``full``: it was picked in the selector below, so only its own yes is left to ask for."""
        self.folder, self.approved, self.asks_only = folder, None, full
        super().open()
        if full:
            self.choose("full")

    def go_back(self):
        self.hide() if self.asks_only else super().go_back()

    def show_page(self, page, selected):
        self.warning.setVisible(page is not self.ROOT)
        super().show_page(page, selected)

    def heading(self):
        return ui("전체 허용을 켤까요?")

    def entries(self):
        if self.page is self.ROOT:
            for i in range(self.control.count()):
                mode = self.control.itemData(i)
                yield mode, self.control.itemText(i), ui(BRIEF[mode]), True
        else:
            yield self.YES, ui("예, 계속"), ui("이 대화에 전체 허용 적용"), True
            yield self.NO, ui("취소"), ui("전체 허용을 켜지 않고 돌아가기"), True

    def opens(self, key):
        return self.page is self.ROOT and key == "full"

    def dismiss(self):
        if self.page is self.ROOT:
            self.hide()
        else:
            self.go_back()

    def chosen(self, key):
        if self.opens(key):
            with suppress(ConfigError):  # without an approvable folder the change itself says why
                self.approved = modes.folder_info(self.folder)
                self.show_page(key, self.YES)
                return
        elif key == self.NO:
            self.go_back()
            return
        self.hide()
        if key == self.YES:
            self.picked.emit("full", self.approved)
        else:
            self.picked.emit(key, None)
