"""Settings are saved at the point of change, against the latest shared config."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFileDialog, QFrame, QGridLayout, QLabel, QPlainTextEdit,
                               QRadioButton, QStackedWidget, QTabBar, QWidget)

from nexus_desktop.locales.interface import choices, joined, language, ui
from nexus_terminal import planner, providers, team
from nexus_terminal.config import ConfigError, PROVIDERS
from nexus_terminal.providers import LABELS
from .engine import (INSTRUCTIONS_LIMIT, client_name, effort_label, effort_routes, preferences, edit_preferences, model_options, model_title,
                     selected_key)
from .model_access import ModelAccess
from .theme import tone
from .visuals import Page, PathText, Question, Spin, label, button, box, frame, line, row, scroll, Switch, Combo, service_label, set_role, symbol_icon
from .locales.notifications import notice
from . import modes
from .commands import FULL_ACCESS, permission_description
from .widgets import TextView

PAGES = [
    ("plug", "서비스 연결", "사용할 서비스를 켜고 공식 CLI의 구독 계정으로 연결하세요."),
    ("branch", "Nexus", "모드별로 AI와 모델을 정하세요. 대화 모드는 입력창 아래에서 바꿀 수 있습니다."),
    ("shield", "권한", "AI가 묻지 않고 할 수 있는 일의 범위를 정하세요."),
    ("monitor", "화면과 입력", "화면 언어, 테마, 글자 크기와 전송 키를 바꾸세요."),
    ("database", "작업 폴더와 대화", "앱을 켤 때 열 폴더와 대화 보관 방식을 정하세요."),
    ("update", "업데이트와 정보", "Nexus에서 사용할 공식 CLI를 설치하고 최신 상태로 유지하세요."),
    ("book", "사용 가이드", "Nexus를 쓰는 방법을 찾아보세요."),
]
SERVICES, AGENTS, ACCESS = range(3)
GUIDE = len(PAGES) - 1
EDITOR = len(PAGES)  # behind the pages, reached from the row in the page on the AIs
# What each client actually does in a mode. The values it receives are in nexus_terminal/lead.py and agy_acp.py.
ACCESS_DETAIL = {
    "auto": {
        "codex": "작업 폴더 안의 수정과 명령은 바로 진행하고, 폴더 밖도 묻지 않고 읽습니다. 폴더 밖을 바꾸거나 네트워크가 필요하면 Codex 자동 검토가 먼저 판단합니다.",
        "claude": "Claude Code의 자동 모드입니다. 명령과 네트워크 요청의 위험을 먼저 판단하고 대부분 묻지 않고 진행합니다.",
        "agy": "작업 폴더 안의 파일은 바로 고치고, 명령은 샌드박스와 자동 판단을 거쳐 실행합니다."},
    "manual": {
        "codex": "작업 폴더 안의 수정과 명령은 바로 진행하고, 폴더 밖도 묻지 않고 읽습니다. 폴더 밖을 바꾸거나 네트워크가 필요하면 직접 묻습니다.",
        "claude": "Claude Code의 기본 방식입니다. 파일 수정과 대부분의 명령을 실행하기 전에 묻습니다.",
        "agy": "작업 폴더 안의 파일은 바로 고치고, 명령은 실행할 때마다 묻습니다."},
    "read": {
        "codex": "읽기 전용 샌드박스에서 일합니다. 추가 권한은 묻지 않고 거부합니다.",
        "claude": "계획 모드로 일합니다. 자료를 읽고 계획을 세우며 파일은 고치지 않습니다.",
        "agy": "파일 읽기와 웹 검색만 합니다. 수정과 명령은 거부합니다."},
    "full": {
        "codex": "샌드박스 없이 모든 명령을 묻지 않고 실행합니다.",
        "claude": "권한 확인을 건너뜁니다. Claude가 따로 확인하는 일부 동작만 묻습니다.",
        "agy": "대부분 묻지 않고 승인하지만, Antigravity가 따로 확인하는 일부 동작은 물을 수 있습니다. 작업 폴더의 .git과 .env 같은 파일을 직접 읽거나 고치는 일은 계속 막습니다."},
}
POLICIES = [("auto", "필요할 때만"), ("always", "항상 맡기기"), ("off", "메인 AI가 직접")]
INSTRUCTIONS = "모든 대화에 적용할 추가 지침과 맥락을 AI에게 제공하세요."
ROLE_GUIDE = {"main": "요청을 맡아 처리", "code": "구현과 수정", "docs": "문서와 글 정리",
              "research": "파일과 웹 자료 찾기", "review": "끝낸 작업 다시 확인"}


def detail_row(title, text, control):
    panel = frame("row")
    outer = row(panel, (0, 14, 2, 15), 20)
    words = box(spacing=3)
    words.addWidget(title if isinstance(title, QWidget) else label(title, "normal", True))
    if text:
        words.addWidget(text if isinstance(text, QWidget) else label(text, "desc", True))
    outer.addLayout(words, 1)
    outer.addWidget(control)
    name = title.toPlainText() if isinstance(title, PathText) else title.text() if isinstance(title, QLabel) else title
    control.setAccessibleName(name)
    return panel


def caption(text, role="desc"):
    """Supporting copy between setting rows."""
    w = label(text, role, True)
    w.setContentsMargins(0, 13, 0, 5)
    return w


def section(text):
    w = label(text, "strong")
    w.setContentsMargins(0, 22, 0, 5)
    return w


def select(items, value, width=148):
    combo = Combo(items, value)
    combo.setMinimumWidth(width)
    return combo


class ServiceCombo(Combo):
    def color(self):
        return self.currentData() and tone(self.currentData() + "_text")


SHARES = {"provider": 6, "model": 7, "effort": 5}  # of the width that the selects of one row have together


def column_titles(**titles):
    """The titles over the selects of an AgentPicker, at the same places as its selects."""
    bar = row(spacing=AgentPicker.GAP)
    for key, title in titles.items():
        bar.addWidget(column_title(title), SHARES[key])
    return bar


def column_title(text):
    w = label(text, "small")
    w.setContentsMargins(Combo.INSET, 0, 0, 0)
    return w


class AgentPicker(QWidget):
    """One row of the table: a client, then its model and strength. Anything left on automatic is chosen later."""
    GAP = 4
    changed = Signal(dict)

    def __init__(self, name, *, provider=None):
        super().__init__()
        bar = row(self, spacing=self.GAP)
        self.provider = provider
        self.boxes = {}
        for key, title in (("provider", ui("서비스")), ("model", ui("모델")), ("effort", ui("추론 강도"))):
            if provider and key == "provider":
                continue
            combo = (ServiceCombo if key == "provider" else Combo)([], None, cell=True)
            combo.setAccessibleName(f"{name} · {title}")
            combo.activated.connect(lambda _, k=key: self.pick(k))
            self.boxes[key] = combo
            bar.addWidget(combo, SHARES[key])
        kept = self.sizePolicy()
        kept.setRetainSizeWhenHidden(True)  # the rows below stay where they are
        self.setSizePolicy(kept)

    def value(self):
        value = {key: combo.currentData() for key, combo in self.boxes.items()}
        if self.provider:
            value["provider"] = self.provider
        return value

    def populate(self, cfg, catalogs, value, automatic=None):
        """``automatic``: the client that "Auto" stands for, if that is already known."""
        self.cfg, self.catalogs = cfg, catalogs
        who, model, effort = (value[k] for k in ("provider", "model", "effort"))
        if not self.provider:
            services = [(p, LABELS[p]) for p in PROVIDERS if cfg["providers"][p]["enabled"] or p == who]
            auto = joined([ui("자동"), LABELS[automatic]]) if automatic else ui("자동")
            self.boxes["provider"].set_items([(None, auto), *services], who)
        models = (providers.permitted_models(who, catalogs.get(who, []), cfg["providers"][who].get("allowed_models"))
                  if who else [])
        rows = [(None, ui("자동"))]
        for key in model_options(who, models):
            rows.append((key, model_title(who, models, key).partition(" · ")[2] or key))
        chosen = selected_key(who, models, model) if who and model else None
        missing_model = bool(model and chosen not in dict(rows))
        if missing_model:
            chosen = model
            rows.append((model, model + ui(" (목록에 없음)")))
        self.boxes["model"].set_items(rows, chosen)
        self.boxes["model"].setEnabled(bool(who))
        levels = [(k, effort_label(k)) for k in effort_routes(cfg, catalogs, (who, chosen))] if who else []
        missing_effort = bool(effort and effort not in dict(levels))
        if missing_effort:
            levels.append((effort, effort + ui(" (미지원)")))
        self.boxes["effort"].set_items([(None, ui("자동")), *levels], effort)
        self.boxes["effort"].setEnabled(bool(who and levels))
        if self.provider:
            for key, missing in (("model", missing_model), ("effort", missing_effort)):
                if missing:
                    combo = self.boxes[key]
                    combo.model().item(combo.currentIndex()).setEnabled(False)
        self.missing = missing_model or missing_effort

    def pick(self, key):
        value = self.value()
        if key == "provider":
            value.update(model=None, effort=None)
        elif key == "model" and value["effort"] not in effort_routes(
                self.cfg, self.catalogs, (value["provider"], value["model"])):
            value["effort"] = None
        self.changed.emit(value)


def change_access_mode(owner, mode, *, save_default=None, approved=None):
    """The list above the input only changes live state. Settings explicitly supplies its save callback.

    ``approved``: the folder for which the user has just confirmed full access in that list."""
    folder, scope = owner.session.cwd, owner.session.journal.scope
    session = owner.session
    journal = session.journal
    access = session.access
    persistent = save_default is not None
    can_change = owner.can_navigate if persistent else owner.chat.can_choose_access
    if not can_change() or mode not in modes.ACCESS_NAMES:
        return False
    previous = modes.default_for(owner) if persistent else modes.mode_for(owner)
    chosen = (session.next_access or access).mode(owner.cfg, folder)
    if previous == mode and (persistent or (access.override is not None and session.next_access is None)):
        if not persistent and mode == "read" and session.access_lost:
            # The user explicitly selected the fallback this chat was opened with.
            owner.chat.keep_choices(save_access=True)
        return True
    confirmed = False
    identity = None
    try:
        if mode == "full":
            identity = approved or modes.folder_info(folder)
            scope_text = ui("이 프로젝트의 새 대화와 권한을 따로 고르지 않은 대화에 적용됩니다. 설정에서 변경할 때까지 유지됩니다.")
            confirmed = bool(approved) or persistent and Question.ask(
                owner, ui("전체 허용 경고"), ui("전체 허용을 기본값으로 설정할까요?"), joined([*map(ui, FULL_ACCESS), scope_text], "\n\n"),
                lines=[folder], action=ui("기본값으로 설정"))
            if not confirmed:
                return False
        if (not can_change() or owner.session is not session or owner.session.journal is not journal
                or (folder, scope) != (owner.session.cwd, owner.session.journal.scope)):
            return False
        if persistent:
            return save_default(lambda data: modes.set_access(
                data, folder, scope, mode, confirmed=confirmed, expected=identity))
        if owner.state in ("running", "stopping"):
            choice = modes.SessionAccess(scope)
            choice.select(mode, folder, confirmed=confirmed, expected=identity)
            session.defer_access(choice, journal)
            if chosen != mode:
                owner.chat.note_choice("access", mode)
            owner.chat.keep_choices()
            owner.clear_permissions()
            owner.refresh_access()
            return True
        session.access.select(mode, folder, confirmed=confirmed, expected=identity)
        if chosen != mode:
            owner.chat.note_choice("access", mode)
        owner.chat.keep_choices()
    except ConfigError as exc:
        Question.tell(owner, ui("설정을 저장하지 못했습니다"), notice(str(exc)))
        return False
    if previous != mode:
        owner.access_changed()
    owner.refresh_access()
    return True


class GuideText(TextView):
    LIMIT = 100_000  # The page scrolls, not the text.


def client_details(status: providers.Status) -> str:
    options = {"checked": "실행 옵션 확인됨", "unknown": "실행 옵션 미확인",
               "limited": "일부 옵션 없음", "incompatible": "필수 옵션 없음"}
    if status.compatibility not in options:
        return ""
    version = f"CLI {status.version}" if status.version else ui("CLI 버전 미확인")
    parts = [version]
    if status.compatibility != "unknown" or status.version or status.unverified:
        parts.append(ui(options[status.compatibility]))
    if status.missing:
        parts.append(", ".join(status.missing))
    if status.unverified:
        parts.append(ui("일부 작업을 시작하지 못할 수 있습니다."))
    return " · ".join(parts)


class Settings(QFrame):
    """Takes the place of the chat inside the main window. The chat and its draft stay as they were."""
    COLUMN = 760  # Widest comfortable setting row.
    left = Signal()

    def __init__(self, owner, page=0, provider=None):
        super().__init__(owner)
        self.setObjectName("page")
        self.owner = owner
        self.shell = box(self)
        self.owner.providerChanged.connect(self.provider_changed)
        self.build_pages(page, provider)

    @Slot(str)
    def provider_changed(self, name):
        # Qt disconnects this receiver when the settings page is destroyed.
        self.refresh(name)
        self.refresh_roles()

    def build_pages(self, page, provider=None):
        # Recreate only the settings content. Keep the live chat and its draft intact.
        if self.shell.count():
            old = self.shell.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        content = QWidget()
        self.shell.addWidget(content)
        self.services, self.model_access, self.roles, self.update_rows = {}, {}, {}, {}
        self.tabs, self.titles = [], []
        outer = row(content)
        nav = frame("nav")
        nav.setFixedWidth(self.owner.nav.width())
        outer.addWidget(nav)
        left = box(nav, (10, 12, 10, 10), 2)
        self.back = button(ui("  앱으로 돌아가기"), "nav", "back", ui("앱으로 돌아가기  Esc"), 17)
        self.back.setFixedHeight(36)
        self.back.clicked.connect(self.leave)
        left.addWidget(self.back)
        heading = label(ui("설정"), "navLabel")
        heading.setContentsMargins(9, 14, 0, 6)
        left.addWidget(heading)
        self.group = QButtonGroup(content)
        self.group.setExclusive(True)
        for index, (sym, name, _) in enumerate(PAGES):
            item = button("  " + ui(name), "settingsItem", sym)
            item.setCheckable(True)
            item.setFixedHeight(36)
            self.group.addButton(item, index)
            self.tabs.append(item)
            left.addWidget(item)
        left.addStretch()
        self.notice = label(ui("변경한 설정은 자동으로 저장됩니다."), "muted", True)
        self.notice.setContentsMargins(9, 0, 9, 8)
        left.addWidget(self.notice)
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        for (_, name, about), make in zip(PAGES, (self.service_page, self.nexus_page, self.permission_page,
                                                  self.display_page, self.history_page, self.update_page, self.guide_page)):
            layout, add = self.sheet()
            title = label(ui(name), "title")
            self.titles.append(title)
            layout.addWidget(title)
            layout.addSpacing(6)
            layout.addWidget(label(ui(about), "desc", True))
            layout.addSpacing(12)
            make(layout)
            layout.addStretch()
            add()
        layout, add = self.sheet()
        self.instructions_page(layout)
        layout.addStretch()
        add()
        self.group.idClicked.connect(self.go)
        self.locked = False
        self.go(page)
        for name in PROVIDERS:
            self.refresh(name)
        self.sync()
        if provider:
            panel = self.services.get(provider)
            if panel and page == SERVICES:
                area = self.stack.currentWidget()
                QTimer.singleShot(0, panel[0], lambda: area.ensureWidgetVisible(panel[0]))
                panel[1].setFocus()

    def sheet(self):
        """An empty page: its layout, and what adds it to the stack once it is filled."""
        body = Page()
        column = QWidget()
        column.setMaximumWidth(self.COLUMN)
        side = row(body, (32, 0, 32, 0))
        side.addStretch(1)
        side.addWidget(column, 1000)
        side.addStretch(1)

        def add():
            area = scroll(body)
            bar = area.verticalScrollBar()
            # Keep the column in place on pages with and without a scroll bar.
            gap = bar.sizeHint().width()
            area.setViewportMargins(0, 0, gap, 0)
            bar.rangeChanged.connect(lambda low, high: area.setViewportMargins(0, 0, 0 if high > low else gap, 0))
            self.stack.addWidget(area)

        return box(column, (0, 26, 0, 24), 0), add

    # --- the user's own instructions ---------------------------------------
    def instructions_page(self, layout):
        top = row(spacing=8)
        back = button(ui("  뒤로"), "flat", "back")
        back.clicked.connect(self.close_editor)
        top.addWidget(back)
        top.addStretch()
        cancel = button(ui("취소"), "outline")
        cancel.clicked.connect(lambda: self.close_editor(ask=False))
        top.addWidget(cancel)
        self.apply = button(ui("저장"), "primary")
        self.apply.clicked.connect(self.save_instructions)
        top.addWidget(self.apply)
        layout.addLayout(top)
        layout.addSpacing(18)
        title = label(ui("사용자 지정 지침"), "title")
        self.titles.append(title)
        layout.addWidget(title)
        layout.addSpacing(6)
        layout.addWidget(label(ui(INSTRUCTIONS), "desc", True))
        layout.addSpacing(16)
        field = frame("card")
        self.instructions = QPlainTextEdit()
        self.instructions.setAccessibleName(ui("사용자 지정 지침"))
        self.instructions.setPlaceholderText(ui("예: 답변은 짧게 해줘"))
        self.instructions.setTabChangesFocus(True)
        self.instructions.setFixedHeight(260)
        self.instructions.textChanged.connect(self.check_instructions)
        box(field, 8).addWidget(self.instructions)
        layout.addWidget(field)
        self.count = label("", "small")
        layout.addSpacing(6)
        layout.addWidget(self.count, 0, Qt.AlignmentFlag.AlignRight)
        self.fill_instructions()

    def fill_instructions(self):
        self.known = preferences(self.owner.cfg)["instructions"]
        self.instructions.setPlainText(self.known)
        self.check_instructions()

    def written(self):
        # PlainText replaces non-breaking spaces. Keep the user's exact spacing.
        text = self.instructions.document().toRawText().replace("\u2028", "\n").replace("\u2029", "\n")
        return text if text.strip() else ""

    def check_instructions(self):
        text = self.written()
        self.count.setText(f"{len(text):,} / {INSTRUCTIONS_LIMIT:,}")
        set_role(self.count, "bad" if len(text) > INSTRUCTIONS_LIMIT else "small")
        self.apply.setEnabled(text != self.known and len(text) <= INSTRUCTIONS_LIMIT)

    def edit_instructions(self):
        self.fill_instructions()
        self.stack.setCurrentIndex(EDITOR)
        self.instructions.setFocus()

    def save_instructions(self):
        if self.setting("instructions", self.written()):
            self.close_editor(ask=False)

    def close_editor(self, _=False, *, ask=True):
        if self.discard(ask):
            self.go(AGENTS)
            self.edit.setFocus()

    def discard(self, ask=True):
        """Whether the page may change. Unsaved words are only dropped when the user says so."""
        if self.stack.currentIndex() == EDITOR and self.written() != self.known:
            if ask and not Question.ask(self, ui("사용자 지정 지침"), ui("저장하지 않고 나갈까요?"),
                                        ui("저장하지 않은 내용이 있습니다."), action=ui("저장하지 않고 나가기"), danger=True):
                return False
            self.fill_instructions()
        return True

    def leave(self):
        if self.discard():
            self.left.emit()

    @property
    def title(self):
        return self.titles[self.stack.currentIndex()]

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and not event.modifiers():
            event.accept()
            if not event.isAutoRepeat():
                self.close_editor() if self.stack.currentIndex() == EDITOR else self.leave()
            return
        super().keyPressEvent(event)

    def sync(self):
        """In-flight changes are limited to the team for the next request."""
        owner = self.owner
        locked = owner.has_work() and not owner.updating
        for index, tab in enumerate(self.tabs):
            tab.setEnabled(index in (GUIDE, AGENTS) or not locked)
        for control in (self.edit, self.limit, *self.access_panels):
            control.setEnabled(not locked)
        self.next_task.setVisible(locked)
        if owner.waiting():
            self.note(ui("답변이나 승인을 기다리는 대화가 있습니다."), True)
        elif locked:
            self.note(ui("다른 설정은 작업이 끝나면 변경할 수 있습니다."))
        elif self.locked:
            self.note(ui("변경한 설정은 자동으로 저장됩니다."))
        self.locked = locked

    def guide_page(self, layout):
        self.guide = None
        self.guide_layout = layout

    def show_guide(self):
        try:
            name = "README.md" if language() == "en" else "README.ko.md"
            text = Path(__file__).with_name(name).read_text(encoding="utf-8").split("\n", 1)[1]
        except OSError:
            text = ui("Ctrl + , 로 설정을 열고 서비스 연결에서 사용할 AI와 로그인 상태를 확인하세요.")
        self.guide = GuideText(text, preferences(self.owner.cfg)["font_size"])
        self.guide.setAccessibleName(ui("사용 가이드"))
        self.guide_layout.insertSpacing(self.guide_layout.count() - 1, 10)
        self.guide_layout.insertWidget(self.guide_layout.count() - 1, self.guide)

    def go(self, index):
        if not self.discard():
            self.tabs[AGENTS].setChecked(True)
            return
        self.tabs[index].setChecked(True)
        self.stack.setCurrentIndex(index)
        if index == GUIDE and self.guide is None:
            self.show_guide()
        if index == AGENTS:
            self.owner.refresh_catalogs()
            self.refresh_roles()

    def save(self, change):
        ok = self.owner.save(change)
        if ok and self.owner.waiting():
            self.sync()
        else:
            self.note(ui("저장했습니다.") if ok else ui("저장하지 못했습니다. 설정을 다시 확인하세요."), not ok)
        return ok

    def note(self, text, error=False):
        self.notice.setText(text)
        set_role(self.notice, "bad" if error else "muted")

    def setting(self, key, value):
        return self.save(lambda d: edit_preferences(d, **{key: value}))

    def service_page(self, layout):
        for name in PROVIDERS:
            card = frame("row")
            b = box(card, (0, 16, 2, 17), 7)
            title = row(spacing=11)
            title.addWidget(service_label(name))
            title.addStretch()
            switch = Switch(ui("{client} 사용", client=LABELS[name]))
            switch.clicked.connect(lambda checked, p=name: self.switch(p, checked))
            title.addWidget(switch)
            b.addLayout(title)
            controls = row(spacing=6)
            status = label("", "desc", True)
            controls.addWidget(status, 1)
            refresh = button(ui("확인"), "outline", "refresh", ui("연결 상태 및 모델 목록 새로고침"), 15)
            refresh.clicked.connect(lambda _=False, p=name: self.owner.refresh_provider(p, True))
            login = button(ui("로그인"), "outline", "open", ui("공식 CLI로 계정 연결 또는 변경"), 15)
            login.clicked.connect(lambda _=False, p=name: (self.owner.login if providers.installed(p) else
                                                           self.owner.update_provider)(p))
            controls.addWidget(refresh)
            controls.addWidget(login)
            b.addLayout(controls)
            details = label("", "muted", True)
            b.addWidget(details)
            layout.addWidget(card)
            self.services[name] = (card, switch, status, refresh, login, details)
        layout.addWidget(caption(ui("인증은 각 서비스의 공식 로그인 창에서 진행합니다. API 키는 입력받지 않으며, 꺼진 서비스에는 요청을 보내지 않습니다."), "desc"))

    def switch(self, name, enabled):
        self.owner.set_service(name, enabled)
        self.refresh(name)
        self.note(ui("서비스 설정을 저장했습니다.") if enabled == self.owner.enabled(name) else ui("변경하지 못했습니다."))

    def edit_access(self, name):
        models = self.owner.catalogs.get(name, [])
        pref = self.owner.cfg["providers"][name]
        dialog = ModelAccess(self, name, models, pref.get("allowed_models"))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        allowed = dialog.selection()
        dialog.deleteLater()
        if not accepted or allowed == [] or allowed == pref.get("allowed_models"):
            return
        support = model_options(name, providers.permitted_models(name, models, allowed))

        def outside(choice, options=support):
            """The choice names a model or strength the list leaves out."""
            if choice["provider"] != name or allowed is None:
                return False
            fixed, effort = selected_key(name, models, choice["model"]), choice["effort"]
            levels = options.get(fixed, ()) if fixed else [v for row in options.values() for v in row]
            return bool(fixed and fixed not in options or effort and effort not in levels)

        def meeting_conflict(data):
            if "meeting" not in data:
                return None
            member = team.meeting_choice(data)["members"][name]
            # A missing or stale catalogue entry is not a deliberate exclusion.
            if outside(member) and not outside(member, model_options(name, models)):
                return member

        cfg = self.owner.cfg
        if ((outside(team.main_choice(cfg)) or any(outside(team.helper_choice(cfg, role)) for role in team.HELPERS))
                and not Question.ask(self, ui("지정한 모델 변경"), ui("자동으로 바꿀까요?"),
                                     ui("메인 AI나 도우미에 지정한 모델 또는 강도를 새 목록에서 쓸 수 없습니다."),
                                     action=ui("자동으로 변경"))):
            return
        conflict = meeting_conflict(cfg)
        if conflict and not Question.ask(
                self, ui("지정한 모델 변경"), ui("자동으로 바꿀까요?"),
                ui("새 목록에서는 Assemble에 지정한 {client} 모델이나 추론 강도를 쓸 수 없습니다.", client=LABELS[name]),
                action=ui("자동으로 변경")):
            return

        def change(data):
            entry = data["providers"][name]
            if entry != pref or meeting_conflict(data) != conflict:
                raise ConfigError(ui("다른 창에서 모델 설정을 변경했습니다. 설정을 다시 열어 주세요."))
            if allowed is None:
                entry.pop("allowed_models", None)
            else:
                entry["allowed_models"] = allowed
            if outside(team.main_choice(data)):
                team.set_main(data, provider=name, model=None, effort=None)
            for role in team.HELPERS:
                if outside(team.helper_choice(data, role)):
                    team.set_helper(data, role, model=None, effort=None)
            if conflict:
                team.set_meeting(data, member={"provider": name, "model": None, "effort": None})

        if self.save(change):
            if self.owner.composer.provider.currentData() == name:
                self.owner.reset_model()
            self.owner.chat.run_job(lambda session=self.owner.session: session.close_clients(name), self.owner.show_error)
            self.refresh(name)
            self.refresh_roles()

    def refresh(self, name):
        if name not in self.services:
            return
        enabled = self.owner.enabled(name)
        busy = name in self.owner.fetching
        stat = self.owner.states.get(name)
        _, switch, status, refresh, login, details = self.services[name]
        switch.setChecked(enabled)
        status.setText(self.owner.status_text(name))
        set_role(status, "ok" if enabled and stat and stat.ready else "desc")
        details.setText(client_details(stat) if enabled and stat else "")
        details.setVisible(bool(details.text()))
        set_role(details, "bad" if stat and stat.compatibility in ("limited", "incompatible") else "muted")
        there, updating = providers.installed(name), self.owner.updating
        login.setText(ui(" 설치") if not there else ui(" 계정 변경") if enabled and stat and stat.ready else ui(" 로그인"))
        login.setProperty("symbol", "open" if there else "update")
        login.setIcon(symbol_icon(login))
        login.setEnabled((enabled or not there) and not busy and not updating and name not in self.owner.login_procs)
        refresh.setEnabled(enabled and not busy)
        catalog = self.owner.catalogs.get(name, [])
        allowed = self.owner.cfg["providers"][name].get("allowed_models")
        total = len(model_options(name, catalog))
        count = len(model_options(name, providers.permitted_models(name, catalog, allowed)))
        resolved = any(providers.can_pin(name, m.name) for m in catalog if not m.hidden)
        manage, note, reload_btn = self.model_access[name]
        manage.setEnabled(enabled and not busy and resolved)
        note.setText(ui("확인 중…") if busy else ui("서비스 꺼짐") if not enabled else
                     ui("목록 확인 필요") if not resolved or name in self.owner.outdated else
                     ui("{num}/{total}개 허용", num=count, total=total) if allowed is not None else
                     ui("모델 1개" if total == 1 else "모델 {total}개", total=total))
        reload_btn.setEnabled(enabled and not busy)
        words, update = self.update_rows[name]
        words.setText(ui("설치되어 있지 않습니다.") if not there else
                      ui("현재 버전 {version}", version=stat.version) if stat and stat.version else ui("설치되어 있습니다."))
        update.setText(ui(" 업데이트") if there else ui(" 설치"))
        update.setEnabled(not busy and not updating)

    def nexus_page(self, layout):
        self.nexus_tabs = QTabBar()
        self.nexus_tabs.setObjectName("nexusTabs")
        self.nexus_tabs.setAccessibleName(ui("모드별 설정"))
        self.nexus_tabs.setDrawBase(False)
        self.nexus_tabs.setCursor(Qt.CursorShape.PointingHandCursor)
        layout.addWidget(self.nexus_tabs, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addSpacing(18)
        self.next_task = label(ui("AI와 모델 변경은 다음 요청부터 적용됩니다."), "accent", True)
        self.next_task.setContentsMargins(0, 0, 0, 8)
        layout.addWidget(self.next_task)
        forms = []
        for name, build in ((team.MODES[None, None], self.role_page), (team.MODES[team.MEETING], self.meeting_page),
                            (ui("공통"), self.shared_page)):
            self.nexus_tabs.addTab(name)
            form = QWidget()
            build(box(form))
            layout.addWidget(form)
            forms.append(form)

        def show_tab(index):
            # Only the active form contributes to the scroll area's height.
            for at, form in enumerate(forms):
                form.setVisible(at == index)
        self.nexus_tabs.currentChanged.connect(show_tab)
        self.nexus_tabs.setCurrentIndex(list(team.MODES).index(team.MEETING)
                                        if self.owner.composer.provider.choice() == team.MEETING else 0)
        show_tab(self.nexus_tabs.currentIndex())

    def table(self, first):
        """Who does what, one line each. The first column names the line, the others hold its selects."""
        grid = QGridLayout()
        grid.setContentsMargins(0, 14, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(0)
        grid.setColumnMinimumWidth(0, 132)
        grid.setColumnStretch(1, 1)
        grid.addWidget(label(first, "small"), 0, 0)
        grid.setRowMinimumHeight(0, 26)
        return grid

    def add_line(self, grid, name, picker, policy=None):
        """One line of the table and, under it, a note that only shows when something is wrong with it."""
        at = grid.rowCount()
        grid.addWidget(line(), at, 0, 1, 3)
        grid.addWidget(name, at + 1, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(picker, at + 1, 1, Qt.AlignmentFlag.AlignVCenter)
        if policy is not None:
            grid.addWidget(policy, at + 1, 2, Qt.AlignmentFlag.AlignVCenter)
        grid.setRowMinimumHeight(at + 1, 54)
        note = label("", "bad", True)
        note.setContentsMargins(0, 0, 0, 12)
        note.hide()
        grid.addWidget(note, at + 2, 0, 1, 3)
        return note

    def role_name(self, title, role):
        words = QWidget()
        text = box(words, spacing=1)
        text.addWidget(label(title, "normal"))
        text.addWidget(label(ui(ROLE_GUIDE[role]), "small"))
        return words

    def role_page(self, layout):
        layout.addWidget(label(ui("메인 AI가 요청을 맡고, 필요하면 도우미에게 일을 나눕니다. 모델을 직접 고른 대화에는 적용되지 않습니다."),
                               "desc", True))
        grid = self.table(ui("역할"))
        grid.addLayout(column_titles(provider=ui("AI"), model=ui("모델"), effort=ui("추론")), 0, 1)
        grid.addWidget(column_title(ui("맡기기")), 0, 2)
        self.main_agent = AgentPicker(ui("메인 AI"))
        self.main_agent.changed.connect(self.change_main)
        self.main_note = self.add_line(grid, self.role_name(ui("메인 AI"), "main"), self.main_agent)
        for role, title in team.HELPERS.items():
            policy = Combo(choices(POLICIES), None, cell=True)
            policy.setAccessibleName(f"{ui(title)} · {ui('맡기기')}")
            policy.setFixedWidth(policy.widest())
            policy.activated.connect(lambda _, r=role: self.change_helper(r, policy=self.roles[r][0].currentData()))
            picker = AgentPicker(ui(title))
            picker.changed.connect(lambda value, r=role: self.change_helper(r, **value))
            self.roles[role] = policy, picker, self.add_line(grid, self.role_name(ui(title), role), picker, policy)
        layout.addLayout(grid)
        layout.addWidget(line())
        layout.addWidget(caption(ui("도우미에서 자동으로 둔 항목은 메인 AI가 일마다 고릅니다. 검토를 자동으로 두면 그 파일을 쓰지 않은 AI가 맡습니다. "
                                    "조사와 검토는 읽기 전용이고, 읽기 전용 대화에서는 이 둘만 맡깁니다. 도우미는 메인 AI보다 넓은 권한을 갖지 않습니다.")))
        layout.addWidget(section(ui("도우미가 일하는 방식")))
        self.side = Switch(ui("동시에 작업"), team.parallel(self.owner.cfg))
        self.side.clicked.connect(self.change_parallel)
        layout.addWidget(detail_row(ui("동시에 작업"), ui("서로 영향을 주지 않는 일은 메인 AI와 도우미가 함께 진행합니다. "
                                    "같은 파일을 바꾸는 도우미는 차례대로 일합니다."), self.side))
        self.reuse = Switch(ui("도우미 세션 이어쓰기"), self.owner.cfg.get("reuse_helpers") is True)
        self.reuse.clicked.connect(self.change_reuse)
        layout.addWidget(detail_row(ui("도우미 세션 이어쓰기"),
                                    ui("같은 대화에서 코드·문서 담당 도우미가 이전 작업을 이어갑니다. 대기 중에도 메모리를 사용합니다."),
                                    self.reuse))

    def meeting_page(self, layout):
        layout.addWidget(label(ui("세 AI가 각자 답하고 서로 검토한 뒤, 메인으로 고른 AI가 최종 답변을 정리합니다."), "desc", True))
        grid = self.table(ui("메인"))
        grid.addLayout(column_titles(model=ui("모델"), effort=ui("추론")), 0, 1)
        self.meeting_group = QButtonGroup(layout.parentWidget())
        self.members = {}
        for name in PROVIDERS:
            lead = QRadioButton(LABELS[name])
            lead.setObjectName("meetingLead")
            lead.setProperty("service", name)
            lead.setAccessibleName(f"{ui('메인')} · {LABELS[name]}")
            lead.setCursor(Qt.CursorShape.PointingHandCursor)
            self.meeting_group.addButton(lead)
            lead.clicked.connect(lambda _, p=name: self.change_meeting(lead=p))
            picker = AgentPicker(LABELS[name], provider=name)
            picker.changed.connect(self.change_meeting)
            self.members[name] = lead, picker, self.add_line(grid, lead, picker)
        layout.addLayout(grid)
        layout.addWidget(line())
        layout.addWidget(caption(ui("Assemble에서는 메시지와 관련 대화 내용이 세 서비스에 모두 전송됩니다.")))

    def shared_page(self, layout):
        layout.addWidget(label(ui("모드와 모델에 관계없이 모든 대화에 적용됩니다."), "desc", True))
        layout.addSpacing(6)
        self.edit = button(ui("편집"), "outline")
        self.edit.clicked.connect(self.edit_instructions)
        layout.addWidget(detail_row(ui("사용자 지정 지침"), ui(INSTRUCTIONS), self.edit))
        self.time_limit(layout)
        layout.addWidget(section(ui("사용할 모델")))
        layout.addWidget(label(ui("자동 선택과 직접 선택에 나올 모델을 서비스별로 고릅니다. Antigravity에 표시되는 Claude는 Google 계정으로 실행됩니다."), "desc", True))
        self.access_panels = []
        for name in PROVIDERS:
            panel = frame("row")
            self.access_panels.append(panel)
            bar = row(panel, (0, 12, 2, 13), 8)
            bar.addWidget(service_label(name, client_name(name)))
            note = label("", "tag")
            bar.addWidget(note, 0, Qt.AlignmentFlag.AlignVCenter)
            bar.addStretch()
            manage = button(ui("모델 고르기"), "outline")
            manage.setAccessibleName(ui("{client} 사용 모델", client=client_name(name)))
            manage.clicked.connect(lambda _=False, p=name: self.edit_access(p))
            bar.addWidget(manage)
            reload_btn = button("", "icon", "refresh", ui("모델 목록 새로고침"))
            reload_btn.clicked.connect(lambda _=False, p=name: self.owner.refresh_provider(p, True))
            bar.addWidget(reload_btn)
            layout.addWidget(panel)
            self.model_access[name] = manage, note, reload_btn

    def change_meeting(self, member=None, *, lead=None):
        self.save(lambda data: team.set_meeting(data, lead=lead, member=member))
        self.refresh_roles()

    def refresh_meeting(self):
        owner = self.owner
        meeting = team.meeting_choice(owner.cfg)
        for name, (lead, picker, note) in self.members.items():
            lead.setChecked(name == meeting["lead"])
            picker.populate(owner.cfg, owner.catalogs, meeting["members"][name])
            enabled = owner.enabled(name)
            lead.setEnabled(enabled)
            picker.setEnabled(enabled)
            text = ""
            if not enabled:
                text = ui("서비스 꺼짐")
            elif name in owner.fetching:
                text = ui("확인 중…")
            elif name in owner.outdated or not owner.listed(name):
                text = ui("목록 확인 필요")
            elif picker.missing or picker.boxes["model"].count() == 1:
                text = ui("선택한 모델이나 강도를 쓸 수 없습니다. 허용 목록과 Assemble 설정을 확인하세요.")
            note.setText(text)
            note.setVisible(bool(text))
            set_role(note, "muted" if name in owner.fetching else "bad")

    def refresh_roles(self):
        if not self.roles:
            return
        cfg, catalogs = self.owner.cfg, self.owner.catalogs
        enabled = [p for p in PROVIDERS if self.owner.enabled(p)]
        try:
            who, problem = team.main_provider(cfg, enabled), ""
        except planner.PlanError as exc:
            who, problem = None, notice(str(exc))
        self.main_agent.populate(cfg, catalogs, team.main_choice(cfg), who)
        self.main_note.setText(problem)
        self.main_note.setVisible(bool(problem))
        for name, (policy, picker, note) in self.roles.items():
            entry = team.helper_choice(cfg, name)
            policy.pick(entry["policy"])
            picker.populate(cfg, catalogs, entry)
            picker.setVisible(entry["policy"] != "off")
            missing = entry["policy"] != "off" and entry["provider"] and entry["provider"] not in enabled
            note.setText(ui("지정한 서비스가 꺼져 있어 메인 AI가 먼저 물어보고 처리합니다.") if entry["policy"] == "always" else
                         ui("지정한 서비스가 꺼져 있어 메인 AI가 직접 처리합니다."))
            note.setVisible(bool(missing))
        self.refresh_meeting()

    def change_main(self, value):
        self.save(lambda data: team.set_main(data, **value))
        self.refresh_roles()

    def change_parallel(self, checked):
        if not self.save(lambda data: data.update(parallel=checked)):
            self.side.setChecked(team.parallel(self.owner.cfg))

    def change_reuse(self, checked):
        if not self.save(lambda data: data.update(reuse_helpers=checked)):
            self.reuse.setChecked(self.owner.cfg.get("reuse_helpers") is True)

    def change_helper(self, role, **value):
        self.save(lambda data: team.set_helper(data, role, **value))
        self.refresh_roles()

    def toggle(self, layout, key, title, detail):
        control = Switch(title, preferences(self.owner.cfg)[key])
        def changed(checked):
            if not self.setting(key, checked):
                control.setChecked(preferences(self.owner.cfg)[key])
        control.clicked.connect(changed)
        layout.addWidget(detail_row(title, detail, control))
        return control

    def time_limit(self, layout):
        self.limit = limit = Spin()
        limit.setRange(1, 1440)
        limit.setSuffix(ui(" 분"))
        limit.setValue(preferences(self.owner.cfg)["timeout"])
        limit.setFixedSize(122, 36)
        limit.setKeyboardTracking(False)
        def save_limit(value):
            if not self.setting("timeout", value):
                limit.blockSignals(True)
                limit.setValue(preferences(self.owner.cfg)["timeout"])
                limit.blockSignals(False)
        limit.valueChanged.connect(save_limit)
        layout.addWidget(detail_row(ui("제한 시간"), ui("한 요청이 이 시간을 넘기면 멈춥니다. 도우미가 일하거나 답변을 기다리는 시간은 빼고 셉니다."), limit))

    def history_page(self, layout):
        card = frame("row")
        v = box(card, (0, 8, 2, 14), 5)
        controls = row(spacing=12)
        controls.addWidget(label(ui("시작 폴더"), "normal"))
        controls.addStretch()
        choose = button(ui("폴더 선택"), "outline", "folder")
        controls.addWidget(choose)
        v.addLayout(controls)
        self.default_path = PathText(preferences(self.owner.cfg)["folder"] or self.owner.session.cwd)
        v.addWidget(self.default_path)
        layout.addWidget(card)

        def choose_path():
            path = QFileDialog.getExistingDirectory(self, ui("앱 시작 폴더 선택"), self.owner.session.cwd)
            if path and self.save(lambda d: edit_preferences(d, folder=str(Path(path).resolve()), folder_chosen=True)):
                self.default_path.setPlainText(str(Path(path).resolve()))
                self.note(ui("다음 실행부터 시작 폴더로 사용합니다."))

        choose.clicked.connect(choose_path)
        self.toggle(layout, "remember_folder", ui("마지막 작업 폴더 기억"), ui("폴더를 변경할 때 시작 폴더도 함께 바꿉니다."))
        self.toggle(layout, "restore", ui("시작 시 최근 대화 열기"), ui("저장한 대화를 불러옵니다. 중단된 작업은 다시 승인해야 합니다."))
        self.toggle(layout, "history", ui("앱에서 전체 대화 보관"),
                    ui("이후 완료한 요청과 답변을 암호화해 저장합니다. 꺼도 복구용 최근 4회 요약, 생성 파일 정보와 공식 CLI 기록은 유지됩니다."))
        layout.addWidget(caption(ui("대화는 Windows 사용자와 작업 폴더별로 저장합니다. AI 서비스 계정을 바꾸면 이전 대화 내용도 새 계정에 전달될 수 있습니다."), "desc"))

    def display_page(self, layout):
        opts = preferences(self.owner.cfg)
        from .locales import CATALOGS
        languages = [(key, pack.NAME) for key, pack in CATALOGS.items()]
        self.language = select([*languages, ("auto", ui("시스템 언어"))], opts["language"], 186)
        self.language.activated.connect(self.change_language)
        layout.addWidget(detail_row(ui("앱 언어"),
                                    ui("앱과 권한 요청, 사용 가이드에 함께 적용됩니다."),
                                    self.language))
        theme = select([("light", ui("라이트")), ("dark", ui("다크")), ("system", ui("시스템 설정"))], opts["theme"], 186)
        layout.addWidget(detail_row(ui("화면 테마"), ui("변경한 테마는 바로 적용됩니다."), theme))
        font = select([(n, f"{n} px") for n in (13, 14, 15, 16, 17, 18, 19, 20, 21)], opts["font_size"], 186)
        layout.addWidget(detail_row(ui("대화 글자 크기"), ui("요청과 답변의 글자 크기를 함께 조정합니다."), font))
        send = select([("enter", "Enter"), ("ctrl", "Ctrl + Enter")], opts["send_key"], 186)
        def save_choice(key, combo):
            if not self.setting(key, combo.currentData()):
                combo.pick(preferences(self.owner.cfg)[key])
        for key, ctrl in (("theme", theme), ("font_size", font), ("send_key", send)):
            ctrl.activated.connect(lambda _, k=key, c=ctrl: save_choice(k, c))
        layout.addWidget(detail_row(ui("요청 전송"), ui("Shift + Enter로 줄을 바꿀 수 있습니다."), send))
        layout.addWidget(section(ui("단축키")))
        for name, key in ((ui("새 대화"), "Ctrl + N"), (ui("대화 검색"), "Ctrl + K"), (ui("작업 폴더 변경"), "Ctrl + O"),
                          (ui("설정 열기"), "Ctrl + ,")):
            r = row(margin=(0, 5, 2, 5))
            r.addWidget(label(name, "medium"))
            r.addStretch()
            r.addWidget(label(key, "key"))
            layout.addLayout(r)

    def change_language(self):
        chosen = self.language.currentData()
        before = preferences(self.owner.cfg)["language"]
        if chosen != before:
            if self.setting("language", chosen):
                self.build_pages(self.stack.currentIndex())
                self.language.setFocus()
            else:
                self.language.pick(before)

    def permission_page(self, layout):
        self.tool_mode = select(choices(modes.ACCESS_NAMES.items()), modes.default_for(self.owner), 172)
        self.tool_mode.activated.connect(self.change_access)
        layout.addWidget(detail_row(ui("프로젝트 기본 권한"), PathText(self.owner.session.cwd), self.tool_mode))
        layout.addWidget(caption(ui("새 대화와 권한을 따로 고르지 않은 대화에 적용됩니다. 입력창 아래 권한이나 /permissions에서 고른 값은 그 대화에 저장되며 우선합니다.")))
        if self.owner.session.access.override is not None:
            layout.addWidget(caption(ui("현재 세션 · {mode}", mode=ui(modes.ACCESS_NAMES[modes.mode_for(self.owner)])), "strong"))
        self.access_info = section("")
        self.access_info.setWordWrap(True)
        layout.addWidget(self.access_info)
        self.access_rows = {}
        for name in PROVIDERS:
            panel = frame("row")
            body = box(panel, (0, 12, 2, 13), 5)
            body.addWidget(service_label(name))
            detail = label("", "desc", True)
            body.addWidget(detail)
            layout.addWidget(panel)
            self.access_rows[name] = detail
        layout.addWidget(caption(ui("조사와 검토 도우미는 항상 읽기 전용입니다. 다른 도우미는 메인 AI와 같은 범위 안에서만 일합니다."), "small"))
        self.show_access()

    def change_access(self):
        if not change_access_mode(self.owner, self.tool_mode.currentData(), save_default=self.save):
            self.tool_mode.pick(modes.default_for(self.owner))
        self.show_access()

    def show_access(self):
        mode = self.tool_mode.currentData()
        self.access_info.setText(permission_description(mode))
        set_role(self.access_info, "bad" if mode == "full" else "strong")
        for name, detail in self.access_rows.items():
            detail.setText(ui(ACCESS_DETAIL[mode][name]))

    def update_page(self, layout):
        check = Switch(ui("공식 CLI 자동 업데이트"), self.owner.cfg["updates"] == "auto")
        def save_update(enabled):
            if not self.save(lambda d: d.update(updates="auto" if enabled else "off")):
                check.setChecked(self.owner.cfg["updates"] == "auto")
        check.clicked.connect(save_update)
        layout.addWidget(detail_row(ui("공식 CLI 자동 업데이트"), ui("앱을 시작할 때 하루 한 번, 켜 둔 서비스의 공식 업데이트를 실행합니다."), check))
        layout.addWidget(section(ui("서비스별 설치와 업데이트")))
        for name in PROVIDERS:
            note, btn = label("", "desc", True), button(ui("업데이트"), "outline", "update")
            btn.clicked.connect(lambda _=False, p=name: self.owner.update_provider(p))
            self.update_rows[name] = note, btn
            layout.addWidget(detail_row(service_label(name, role="normal", wrap=True), note, btn))
        layout.addWidget(caption(ui("앱을 시작할 때 모델과 강도를 가져오며, 사용 중에는 약 10분마다 갱신합니다. 작업 중인 경우 작업이 끝난 뒤 갱신합니다. ‘Nexus → 공통’에서도 새로고침할 수 있습니다."), "desc"))
