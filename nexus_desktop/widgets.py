"""Native workspace widgets for the start screen, conversation and request options."""
from __future__ import annotations

import math

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import (QColor, QDesktopServices, QFont, QTextBlockFormat, QTextCharFormat, QTextCursor,
                           QTextDocument, QTextFormat, QTextFrameFormat, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect, QGridLayout, QMenu, QPlainTextEdit,
                               QSizePolicy, QTextBrowser, QMessageBox, QProgressBar)
from nexus_desktop.locales.interface import bind, choices as localized_choices, joined, ui
from nexus_terminal import providers, planner
from nexus_terminal.app import ROLE_TITLES
from .engine import effort_routes, model_options, model_title, selected_key, preferences, strings
from . import exports
from .commands import CommandMenu, permission_description
from .permission_ui import Location
from .details import Details
from nexus_terminal.providers import LABELS
from nexus_terminal.config import PROVIDERS
from .visuals import (C, Combo, Dialog, Elided, Page, SubMenu, box, button, frame, icon, label, line, popup, restyle,
                      option_row, row, scroll, set_role, wipe)
from .settings import STRATEGIES


class Editor(QPlainTextEdit):
    submitted = Signal()
    focused = Signal(bool)
    layout_changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("input")
        self.setTabChangesFocus(True)
        self.setAcceptDrops(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        bind(self, "accessibleName", ui("작업 요청 입력"))
        self.key = "enter"
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(3)
        self.setViewportMargins(3, 0, 3, 0)
        self.composing = False
        self.adapt()

    def adapt(self):
        # Use Qt's shaped lines. Hangul, Latin and emoji can have different heights.
        # The last block already includes the bottom document margin.
        doc = self.document()
        height = doc.documentMargin() + 1
        block = doc.firstBlock()
        while block.isValid() and height < 180:
            height += self.blockBoundingRect(block).height()
            block = block.next()
        policy = Qt.ScrollBarPolicy.ScrollBarAsNeeded if height >= 180 else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        if self.verticalScrollBarPolicy() != policy:
            self.setVerticalScrollBarPolicy(policy)
        wanted = min(180, math.ceil(height))
        if wanted != self.height() or self.minimumHeight() != wanted:
            self.setFixedHeight(wanted)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.layout_changed.emit()

    def inputMethodEvent(self, event):
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        self.layout_changed.emit()

    def keyPressEvent(self, e):
        if not self.composing and e.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if not e.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier):
                if self.key == "enter" or ctrl:
                    if not e.isAutoRepeat():
                        self.submitted.emit()
                    e.accept()
                    return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.focused.emit(True)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.focused.emit(False)


class ChatModel(Combo):
    """Select a service default or a specific allowed model without changing global settings."""

    opening = Signal()
    refreshed = Signal()
    MODEL = Qt.ItemDataRole.UserRole + 1
    UNAVAILABLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self):
        super().__init__([], None, True)
        self.menu = None
        self.t = strings({})
        self.currentIndexChanged.connect(self.describe)

    def choice(self):
        return (self.currentData(), self.currentData(self.MODEL))

    def describe(self):
        self.setToolTip(self.currentText())
        self.fit_label(242)

    def initStyleOption(self, option):
        super().initStyleOption(option)
        if (self.currentData(self.MODEL) and not self.currentData(self.UNAVAILABLE)
                and self.fontMetrics().horizontalAdvance(self.currentText()) > self.width() - self.RESERVED):
            # Keep the service at the start and the version at the end. The
            # popup and tooltip always show the full qualified model name.
            option.currentText = self.fontMetrics().elidedText(
                self.currentText(), Qt.TextElideMode.ElideMiddle, max(0, self.width() - 40))

    def populate(self, cfg, catalogs, selected=None):
        self.t = t = strings(cfg)
        self.setAccessibleName(t("model"))
        wanted = selected if selected is not None else self.choice()
        items = [(None, None, t("autoModel"))]
        for provider in PROVIDERS:
            settings = cfg["providers"][provider]
            if not settings["enabled"]:
                continue
            items.append((provider, None, LABELS[provider]))
            models = providers.permitted_models(provider, catalogs.get(provider, []), settings.get("allowed_models"))
            for key in model_options(provider, models):
                items.append((provider, key, model_title(provider, models, key)))
        index = next((n for n, row in enumerate(items) if row[:2] == wanted), None)
        unavailable = index is None and wanted[0] in PROVIDERS
        if unavailable:
            index = len(items)
            title = t("unavailable") + " · " + LABELS[wanted[0]]
            items.append((*wanted, title + (" · " + wanted[1] if wanted[1] else "")))
        self.blockSignals(True)
        self.clear()
        for n, (provider, model, title) in enumerate(items):
            self.addItem(title, provider)
            self.setItemData(n, model, self.MODEL)
            self.setItemData(n, title, Qt.ItemDataRole.ToolTipRole)
        self.setCurrentIndex(index or 0)
        if unavailable:
            self.setItemData(index, True, self.UNAVAILABLE)
        self.blockSignals(False)
        self.describe()
        self.refreshed.emit()
        if self.menu is not None:
            self.update_menu()

    def select_choice(self, choice):
        # A refresh can change row indices or revoke a model while its menu is open.
        if not self.isEnabled():
            return
        for i in range(self.count()):
            if (self.itemData(i), self.itemData(i, self.MODEL)) == choice and not self.itemData(i, self.UNAVAILABLE):
                self.setCurrentIndex(i)
                self.activated.emit(i)
                return

    def option(self, menu, text, choice):
        action = menu.addAction(text.replace("&", "&&"))
        action.setData(choice)
        action.setCheckable(True)
        action.setChecked(self.choice() == choice)
        action.triggered.connect(lambda _checked=False: self.select_choice(choice))

    def update_menu(self):
        """Populate submenus from the same filtered catalog used for execution."""
        auto, *groups = self.menu.actions()
        auto.setChecked(self.choice() == (None, None))
        for service, parent in zip(PROVIDERS, groups):
            sub = parent.menu()
            choices = {}
            for i in range(self.count()):
                if self.itemData(i) != service or self.itemData(i, self.UNAVAILABLE):
                    continue
                model = self.itemData(i, self.MODEL)
                title = self.itemText(i).partition(" · ")[2]
                choices[service, model] = (title or model) if model else self.t("serviceDefault")
            parent.setEnabled(bool(choices))
            parent.setChecked(self.choice() in choices)
            # An in-flight lookup may finish during a hover. Keep old rows in
            # place under the pointer and append newly discovered models.
            for action in sub.actions():
                if action.isSeparator():
                    continue
                key = tuple(action.data())
                text = choices.pop(key, None)
                action.setEnabled(text is not None)
                action.setChecked(key == self.choice())
                if text:
                    action.setText(text.replace("&", "&&"))
            for key, text in choices.items():
                self.option(sub, text, key)
                if key[1] is None:
                    sub.addSeparator()

    def showPopup(self):
        if self.menu is not None or not self.isEnabled():
            return
        self.opening.emit()
        self.menu = menu = popup(QMenu(self))
        menu.setObjectName("modelPicker")
        menu.setMinimumWidth(179)
        self.option(menu, self.t("automatic"), (None, None))
        for service in PROVIDERS:
            sub = popup(SubMenu(LABELS[service], menu))
            sub.setObjectName("modelPicker")
            sub.setMinimumWidth(205)
            menu.addMenu(sub).setCheckable(True)
        self.update_menu()
        menu.aboutToHide.connect(self.menu_closed)
        origin = self.mapToGlobal(QPoint())
        size = menu.sizeHint()
        y = origin.y() + self.height() + 4
        if y + size.height() > self.screen().availableGeometry().bottom():
            y = origin.y() - size.height() - 4
        menu.popup(QPoint(origin.x() + self.width() - size.width(), y))

    def menu_closed(self):
        menu, self.menu = self.menu, None
        super().hidePopup()
        if menu is not None:
            menu.deleteLater()

    def hidePopup(self):
        if self.menu is not None:
            self.menu.close()
        else:
            super().hidePopup()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Space,
                           Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4):
            self.showPopup()
            if self.menu is not None:
                actions = self.menu.actions()
                self.menu.setActiveAction(next((a for a in actions if a.isChecked() and a.isEnabled()), actions[0]))
            event.accept()
            return
        super().keyPressEvent(event)


def effort_label(key):
    return "XHigh" if key == "xhigh" else key.capitalize()


class ChatEffort(Combo):
    """Reasoning effort for this conversation. Automatic follows Nexus settings."""

    opening = Signal()

    def __init__(self):
        super().__init__([(None, strings({})("autoEffortLabel"))], None, True)
        # Keep short effort names legible. Long model names already elide in the middle.
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.t = strings({})
        self.routes = {}
        self.currentIndexChanged.connect(self.describe)
        self.describe()

    def populate(self, cfg, catalogs, choice, *, switched=False, restore=None):
        self.t = strings(cfg)
        self.setAccessibleName(self.t("effort"))
        self.routes = effort_routes(cfg, catalogs, choice)
        selected = restore or self.currentData()
        rows = [(None, self.t("autoEffortLabel")), *((key, effort_label(key)) for key in self.routes)]
        if selected and selected not in self.routes:
            # Changing to another model clears incompatible settings. A background
            # refresh or restore must never silently change an explicit selection.
            if switched:
                selected = None
            else:
                rows.append((selected, effort_label(selected) + " · " + self.t("unavailable")))
        if rows != [(self.itemData(i), self.itemText(i)) for i in range(self.count())]:
            self.hidePopup()
            self.set_items(rows, selected)
            if selected and selected not in self.routes:
                self.model().item(self.currentIndex()).setEnabled(False)
        else:
            self.pick(selected)
        self.describe()

    def describe(self):
        selected = self.currentData()
        tip = self.t("autoEffort") if self.routes else self.t("noEffort")
        if selected:
            names = ", ".join(LABELS[k] for k in self.routes.get(selected, ()))
            tip = self.t("effort") + " · " + self.currentText() + "\n" + names if names else self.t("selectEffort")
        self.setToolTip(tip)
        self.fit_label(152)

    def showPopup(self):
        self.opening.emit()
        super().showPopup()


class ChatPermissions(Combo):
    """The compact selector and slash menu operate on the same live session."""

    def __init__(self):
        super().__init__([], None, True)

    def display_text(self):
        mode = self.currentData()
        if mode is None:
            return ""
        short = {"ask": "자동", "manual": "수동"}.get(mode, exports.ACCESS_NAMES[mode])
        return ui("권한 · {mode}", mode=ui(short))

    def initStyleOption(self, option):
        super().initStyleOption(option)
        option.currentText = self.display_text()

    def populate(self, mode, default, switches):
        rows = [(key, ui("{mode} · 기본값", mode=ui(name)) if key == default else ui(name))
                for key, name in exports.ACCESS_NAMES.items()]
        self.set_items(rows, mode)
        self.setAccessibleName(ui("세션 권한"))
        for index, key in enumerate(exports.ACCESS_NAMES):
            self.setItemData(index, permission_description(key, switches), Qt.ItemDataRole.ToolTipRole)
        self.setToolTip(ui("현재 세션 · {mode}", mode=ui(exports.ACCESS_NAMES[mode])) + "\n"
                        + permission_description(mode, switches))
        if self.property("fullAccess") != (mode == "full"):
            self.setProperty("fullAccess", mode == "full")
            restyle(self)
        self.ensurePolished()
        self.setFixedWidth(self.sizeHint().width())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Space,
                           Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4):
            if not event.isAutoRepeat():
                self.showPopup()
            event.accept()
            return
        super().keyPressEvent(event)


class Composer(QFrame):
    submitted = Signal()
    stopped = Signal()
    choose = Signal()
    service_change = Signal()

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = box(self, spacing=4)
        self.surface = frame("composer")
        layout.addWidget(self.surface)
        self.grid = QGridLayout(self.surface)
        self.grid.setContentsMargins(6, 6, 6, 6)
        self.grid.setSpacing(4)
        self.grid.setColumnStretch(1, 1)
        self.expanded = False
        self.add = button("", "attach", "plus", ui("프로젝트 파일 경로 첨부"), 20, "text")
        self.add.setFixedSize(36, 36)
        self.add.clicked.connect(self.choose)
        self.grid.addWidget(self.add, 1, 0)
        self.editor = Editor()
        self.commands = CommandMenu(self.editor)
        layout.insertWidget(0, self.commands)
        self.surface.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.surface.setFocusProxy(self.editor)
        self.editor.submitted.connect(self.submitted)
        self.editor.focused.connect(self.highlight)
        self.editor.setPlaceholderText(ui("원하는 작업을 입력하세요"))
        self.grid.addWidget(self.editor, 1, 1)
        self.stop = button(ui("중단"), "outline", "stop", ui("현재 단계 중단"), 13, "bad")
        self.stop.setFixedHeight(36)
        self.stop.clicked.connect(self.stopped)
        self.stop.hide()
        self.grid.addWidget(self.stop, 1, 2)
        self.send = button("", "send", "arrow", ui("요청 보내기"), 19)
        self.send.setFixedSize(36, 36)
        self.send.clicked.connect(self.submitted)
        self.grid.addWidget(self.send, 1, 3)
        shadow = QGraphicsDropShadowEffect(self.surface)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 18))
        self.surface.setGraphicsEffect(shadow)

        self.controls = frame("composerControls")
        layout.addWidget(self.controls)
        tools = row(self.controls, (5, 0, 5, 0), 4)
        self.options = button(ui("요청 옵션"), "flat", "sliders", ui("유형, 난이도, 실행 전략, 모델과 작업·저장 위치 지정"), 15)
        tools.addWidget(self.options)
        tools.addStretch()
        self.provider = ChatModel()
        self.provider.activated.connect(self.service_change)
        tools.addWidget(self.provider)
        self.effort = ChatEffort()
        tools.addWidget(self.effort)
        self.access = ChatPermissions()
        tools.addWidget(self.access)

        # Reflow after Qt lays out wrapping and IME preedit text, without changing focus.
        self.reflow = QTimer(self)
        self.reflow.setSingleShot(True)
        self.reflow.timeout.connect(self.fit_editor)
        self.editor.textChanged.connect(self.schedule_reflow)
        self.editor.layout_changed.connect(self.schedule_reflow)
        self.editor.document().documentLayout().documentSizeChanged.connect(self.schedule_reflow)

    def schedule_reflow(self):
        self.reflow.start()

    def fit_editor(self):
        self.editor.adapt()
        doc = self.editor.document()
        paragraph = doc.firstBlock().layout()
        expanded = doc.blockCount() > 1 or paragraph.lineCount() > 1
        if not expanded and self.expanded and paragraph.lineCount():
            # A wrapped line may fit once the buttons move down. Only collapse when
            # the same text would also fit between them, or it would keep oscillating.
            space = self.editor.viewport().width() - 2 * doc.documentMargin() - 2
            for control in (self.add, self.stop, self.send):
                if not control.isHidden():
                    space -= control.width() + self.grid.horizontalSpacing()
            expanded = paragraph.lineAt(0).horizontalAdvance() > space
        if expanded == self.expanded:
            return
        self.expanded = expanded
        self.grid.removeWidget(self.editor)
        if expanded:
            self.grid.addWidget(self.editor, 0, 0, 1, 4)
        else:
            self.grid.addWidget(self.editor, 1, 1)
        self.surface.setProperty("expanded", expanded)
        restyle(self.surface)

    def highlight(self, focused):
        self.surface.setProperty("active", focused)
        restyle(self.surface)

    def enable_run(self, state, accept):
        busy = state != "idle"
        for ctrl in (self.provider, self.effort, self.access, self.options):
            ctrl.setEnabled(not busy)
        self.stop.setVisible(state in ("running", "stopping", "planning"))
        self.stop.setEnabled(state not in ("stopping",))
        self.schedule_reflow()
        self.send.setEnabled(not busy or state == "running" and accept)
        self.send.setToolTip(ui("추가 요청 보내기") if busy else ui("요청 보내기 · 현재 권한으로 바로 실행"))
        self.editor.setPlaceholderText(ui("작업 중 반영할 내용을 입력하세요") if state == "running" else ui("원하는 작업을 입력하세요"))


class RequestOptions(Dialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.setWindowTitle(ui("이번 요청 옵션"))
        self.setMinimumWidth(498)
        outer = box(self, (24, 21, 24, 19), 12)
        outer.addWidget(label(ui("이번 요청 옵션"), "title"))
        outer.addWidget(label(strings(owner.cfg)("optionInfo"), "desc", True))
        fields = Page()
        lay = box(fields, (0, 2, 8, 2), 11)
        self.prefs = {}
        self.roles = {}
        opts = owner.overrides
        for key, name, choices in (
            ("kind", ui("작업 유형"), list(planner.KINDS.items())),
            ("difficulty", ui("난이도"), list(planner.LEVELS.items())),
            ("strategy", ui("실행 전략"), STRATEGIES),
        ):
            self.add_option(lay, key, name, localized_choices(choices), opts.get(key))
        provider = owner.composer.provider.currentData()
        if provider:
            self.add_option(lay, "model", ui("모델"), [], None)
            self.add_option(lay, "effort", ui("추론 강도"), [], opts.get("effort"))
            self.provider = provider
            self.saved_options = opts.copy()
            self.refresh_models(provider)
            owner.providerChanged.connect(self.refresh_models)
            self.prefs["model"].activated.connect(lambda: self.levels(self.prefs["effort"].currentData()))
        else:
            lay.addWidget(line())
            lay.addWidget(label(ui("이번 요청의 역할 배정"), "strong"))
            for role, title in ROLE_TITLES.items():
                default = LABELS.get(owner.cfg["roles"][role], ui("자동"))
                choices = [("_default", ui("기본 설정 · ") + default), (None, ui("자동 배정"))]
                choices.extend((p, LABELS[p]) for p in PROVIDERS if owner.enabled(p))
                saved = opts.get("assign", {}).get(role, "_default")
                combo = Combo(choices, saved)
                combo.setAccessibleName(ui(title))
                lay.addLayout(option_row(ui(title), combo))
                self.roles[role] = combo
            lay.addWidget(label(ui("추론 강도를 직접 고르면 해당 강도를 지원하는 서비스로만 자동 배정됩니다."), "hint", True))
        self.layout_choice = None
        self.destination = None
        if exports.mode_for(owner) != "read":
            lay.addWidget(line())
            if owner.session.journal.can_choose:
                self.layout_choice = Combo([
                    (None, ui("자동 선택")), ("new", ui("대화별 결과물 폴더 자동 생성")),
                    ("direct", ui("현재 폴더에서 직접 작업")),
                ], opts.get("layout"))
                self.layout_choice.setAccessibleName(ui("이번 요청의 작업 위치"))
                lay.addLayout(option_row(ui("작업 위치"), self.layout_choice))
                lay.addWidget(label(ui("자동 선택은 새 작업에 대화별 폴더를 만들고, 기존 프로젝트나 첨부 파일은 현재 폴더에서 엽니다."),
                                    "small", True))
            else:
                lay.addWidget(label(ui("작업 위치   ") + owner.session.workdir, "small", True))
            if preferences(owner.cfg)["export_mode"] != "block":
                self.destination = Location(owner, automatic=True)
                if "destination" in opts:
                    self.destination.restore(opts["destination"])
                lay.addWidget(self.destination)
        # Keep actions reachable when five role selectors exceed a compact window.
        lay.addStretch()
        outer.addWidget(scroll(fields), 1)
        controls = row(margin=(0, 0, 8, 0), spacing=10)
        clear = button(ui("초기화"), "link", "refresh")
        def reset():
            for combo in [*self.prefs.values(), *self.roles.values()]:
                combo.setCurrentIndex(0)
            if self.layout_choice:
                self.layout_choice.pick(None)
            if self.destination:
                self.destination.combo.pick(None)
            if provider:
                self.saved_options.clear()
                self.levels(None)
        clear.clicked.connect(reset)
        controls.addWidget(clear)
        cancel = button(ui("취소"), "outline")
        cancel.clicked.connect(self.reject)
        submit = button(ui("적용"), "primary")
        submit.clicked.connect(self.accept)
        controls.addStretch()
        controls.addWidget(cancel)
        controls.addWidget(submit)
        outer.addLayout(controls)
        self.ensurePolished()
        width = 546
        available = min(owner.height() - 32, owner.screen().availableGeometry().height() - 70)
        chrome = outer.sizeHint().height() - outer.itemAt(2).sizeHint().height()
        height = lay.totalHeightForWidth(width - 56) + chrome + 3
        self.resize(width, min(max(380, available), max(380, height)))

    def refresh_models(self, provider):
        if provider != self.provider:
            return
        owner = self.parentWidget()
        pref = owner.cfg["providers"][provider]
        models = providers.permitted_models(provider, owner.catalogs.get(provider, []), pref.get("allowed_models"))
        self.options = model_options(provider, models)
        pinned = owner.composer.provider.choice()[1]
        self.default_model = selected_key(provider, models, pinned or pref["model"])
        combo = self.prefs["model"]
        wanted = combo.currentData() or self.saved_options.get("model")
        effort = self.prefs["effort"].currentData() or self.saved_options.get("effort")
        choices = [(key, model_title(provider, models, key)) for key in self.options]
        busy = provider in owner.fetching
        base = model_title(provider, models, pinned) if pinned else ui("기본 설정 사용")
        combo.set_items([(None, ui("확인 중…") if busy else base), *choices], selected_key(provider, models, wanted))
        combo.setEnabled(not busy and bool(choices))
        if not busy:
            self.saved_options.clear()
        self.levels(effort)

    def levels(self, current):
        choice = self.prefs["model"].currentData()
        name = choice or self.default_model
        valid = self.options.get(name, ()) if name else providers.ordered_efforts(
            v for row in self.options.values() for v in row)
        fallback = ui("강도 자동") if choice else ui("대화 설정 사용")
        self.prefs["effort"].set_items([(None, fallback), *[(k, effort_label(k)) for k in valid]], current)
        self.prefs["effort"].setEnabled(self.prefs["model"].isEnabled() and bool(valid))

    def add_option(self, layout, key, name, items, selected):
        combo = Combo([(None, ui("기본 설정 사용")), *items], selected)
        combo.setAccessibleName(name)
        layout.addLayout(option_row(name, combo))
        self.prefs[key] = combo

    def values(self):
        values = {k: v.currentData() for k, v in self.prefs.items() if v.currentData()}
        roles = {k: v.currentData() for k, v in self.roles.items() if v.currentData() != "_default"}
        if roles:
            values["assign"] = roles
        if self.layout_choice and self.layout_choice.currentData():
            values["layout"] = self.layout_choice.currentData()
        if self.destination and self.destination.combo.currentData() is not None:
            values["destination"] = self.destination.value()
        return values


CODE_FONTS = ["Cascadia Mono", "Consolas", "Noto Sans KR", "Malgun Gothic"]


def typeset(document, spacing):
    """Open the Hangul line spacing and set code and tables apart. Copy still uses the original text."""
    cursor = QTextCursor(document)
    cursor.beginEditBlock()
    document.setIndentWidth(24)
    listings, tables = [], {}
    block = document.begin()
    while block.isValid():
        style = block.blockFormat()
        code = (style.hasProperty(QTextFormat.Property.BlockCodeFence)
                or style.hasProperty(QTextFormat.Property.BlockCodeLanguage))
        cursor.setPosition(block.position())
        table = cursor.currentTable()
        if table and not block.text() and block.next().isValid() and block.next().position() <= table.cellAt(
                cursor).lastPosition():
            # Qt adds an empty line to the first heading of a table that follows a code block.
            cursor.deleteChar()
            block = document.findBlock(cursor.position())
        change = QTextBlockFormat()
        if code or table:
            change.setLineHeight(100, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            change.setTopMargin(0)
            change.setBottomMargin(0)
        else:
            change.setLineHeight(spacing, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            if block.textList():
                change.setBottomMargin(3)
        cursor.mergeBlockFormat(change)
        spans = [(block.position(), block.length() - 1)] if code else []
        if table and table.cellAt(block.position()).row() == 0:
            heading = QTextCharFormat()
            heading.setFontWeight(QFont.Weight.DemiBold)
            cursor.setPosition(block.position() + block.length() - 1, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(heading)
        if code:
            if listings and listings[-1][1] == block.position() - 1:
                listings[-1][1] = block.position() + block.length() - 1
            else:
                listings.append([block.position(), block.position() + block.length() - 1])
        else:
            pieces = block.begin()
            while not pieces.atEnd():
                part = pieces.fragment()
                if part.isValid() and part.charFormat().fontFixedPitch():
                    spans.append((part.position(), part.length()))
                pieces += 1
        for start, size in spans:
            ink = QTextCharFormat()
            ink.setFontFamilies(CODE_FONTS)
            if not code:
                ink.setBackground(QColor(C.alt))
            cursor.setPosition(start)
            cursor.setPosition(start + size, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(ink)
        if table:
            tables[table.firstPosition()] = table
        block = block.next()
    for table in tables.values():
        grid = table.format()
        grid.setBorder(1)
        grid.setBorderCollapse(True)
        grid.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        grid.setBorderBrush(QColor(C.edge))
        grid.setCellPadding(7)
        grid.setCellSpacing(0)
        grid.setTopMargin(8)
        grid.setBottomMargin(12)
        table.setFormat(grid)
    for start, end in reversed(listings):  # Later frames must not move earlier positions.
        panel = QTextFrameFormat()
        panel.setBackground(QColor(C.alt))
        panel.setPadding(12)
        panel.setTopMargin(8)
        panel.setBottomMargin(12)
        panel.setBorder(0)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertFrame(panel)
    cursor.endEditBlock()


class TextView(QTextBrowser):
    """Permit formatted local text, never remote images or automatic URL navigation."""
    resized = Signal()

    def __init__(self, text, size, user=False):
        super().__init__()
        self.user = user
        self.raw = text
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(1)
        bind(self, "accessibleName", ui("보낸 요청") if user else ui("답변 본문"))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.anchorClicked.connect(self.follow)
        self.update_text(size)
        self.document().documentLayout().documentSizeChanged.connect(self.height_for_text)

    def update_text(self, pixels):
        self.setStyleSheet(f"QTextBrowser {{color:{C.text};background:transparent;font-size:{pixels}px;border:0;}}")
        font = self.font()
        font.setPixelSize(pixels)
        self.document().setDefaultFont(font)
        if self.user:
            self.setPlainText(self.raw)
        else:
            flags = (QTextDocument.MarkdownFeature.MarkdownDialectGitHub |
                     QTextDocument.MarkdownFeature.MarkdownNoHTML)
            self.document().setMarkdown(self.raw, flags)
        typeset(self.document(), 135 if self.user else 150)
        self.height_for_text()
        self.resized.emit()

    def natural_width(self):
        """Width the text would take without wrapping."""
        probe = QTextDocument()
        probe.setDefaultFont(self.document().defaultFont())
        probe.setDocumentMargin(self.document().documentMargin())
        probe.setPlainText(self.raw)
        return math.ceil(probe.idealWidth()) + 2

    def loadResource(self, kind, url):
        return None

    def height_for_text(self):
        height = math.ceil(self.document().size().height()) + 2
        self.setFixedHeight(max(24, min(height, 1800)))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if height > 1800
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.document().setTextWidth(max(10, self.viewport().width()))
        self.height_for_text()

    def follow(self, url):
        if url.scheme() in ("http", "https") and url.host() and not url.userInfo():
            if QMessageBox.question(self, ui("외부 링크"), ui("브라우저에서 다음 주소를 열까요?\n") + url.toDisplayString(),
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(url)
        else:
            QApplication.clipboard().setText(url.toDisplayString())
            self.setToolTip(ui("경로를 복사했습니다."))


def copy_button(answer):
    duplicate = button("", "icon", "copy", ui("본문 복사"), 15, "muted")
    duplicate.setFixedSize(25, 28)

    def copy_message():
        QApplication.clipboard().setText(answer["text"])
        duplicate.setIcon(icon("check", 15, "good"))
        duplicate.setToolTip(ui("복사했습니다"))

    duplicate.clicked.connect(copy_message)
    return duplicate


class Request(QFrame):
    """The user's words sit on the right in a bubble that is only as wide as needed."""
    def __init__(self, answer, size):
        super().__init__()
        self.setObjectName("message")
        lay = row(self, spacing=4)
        lay.addStretch()
        lay.addWidget(copy_button(answer), 0, Qt.AlignmentFlag.AlignBottom)
        self.bubble = frame("bubble")
        inside = box(self.bubble, (16, 10, 16, 3))  # The last line already carries its leading below.
        self.view = TextView(answer.get("text", ""), size, True)
        self.view.resized.connect(self.fit)
        inside.addWidget(self.view)
        self.delivery = label("", "small")
        self.delivery.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.delivery.hide()
        inside.addWidget(self.delivery)
        lay.addWidget(self.bubble)

    def set_delivery(self, note=""):
        bind(self.delivery, "text", note)
        self.delivery.setVisible(bool(note))
        self.fit()

    def fit(self):
        limit = max(120, int(self.width() * .8) - 32)
        status = 0 if self.delivery.isHidden() else self.delivery.sizeHint().width()
        self.bubble.setFixedWidth(min(limit, max(24, status, self.view.natural_width())) + 32)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


def update_message(provider, text, size):
    """A public update is selectable, plain text, without a second answer footer."""
    panel = frame("message")
    layout = box(panel, 0, 4)
    heading = row(spacing=8)
    heading.addWidget(label(LABELS[provider], "strong"))
    heading.addWidget(label(ui("진행 상황"), "desc"))
    heading.addStretch()
    layout.addLayout(heading)
    view = TextView(text, size, user=True)
    bind(view, "accessibleName", ui("진행 상황"))
    layout.addWidget(view)
    return panel


def message(answer, size, user=False, folder=None):
    if user:
        return Request(answer, size)
    panel = frame("message")
    lay = box(panel, 0, 7)
    head = row(spacing=8)
    p = answer.get("provider")
    head.addWidget(label(LABELS.get(p, "Nexus"), "strong"))
    head.addWidget(label(ui(answer.get("role", "답변")), "desc"))
    head.addStretch()
    lay.addLayout(head)
    lay.addWidget(TextView(answer.get("text", ""), size))
    if answer.get("denials"):
        lay.addWidget(label(ui("실행 권한이 제한됐습니다. ") + " / ".join(answer["denials"][:3]), "warning", True))
    foot = row(spacing=2)
    foot.addWidget(copy_button(answer))
    if folder and p in PROVIDERS:
        show = button(ui("상세"), "flat", "info", ui("단계별 시간과 사용량, 파일 변경 보기"), 15, "muted")
        show.setFixedHeight(28)
        def open_stage():
            dialog = Details(panel, answer, folder)
            dialog.exec()
            dialog.deleteLater()
        show.clicked.connect(open_stage)
        foot.addWidget(show)
    details = [str(v) for v in (answer.get("model"), answer.get("effort")) if v]
    elapsed = answer.get("elapsed")
    if elapsed is not None:
        details.append(ui("{seconds:.1f}초", seconds=elapsed))
    stats = providers.cache_stats(p, answer.get("usage", {}))
    if stats:
        details.append(ui("캐시 {percent:.1f}%", percent=stats["percent"]))
    foot.addSpacing(6)
    foot.addWidget(Elided(joined(details, "   "), "small"), 1)
    lay.addLayout(foot)
    return panel


class Activity(QFrame):
    closeRequested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("right")
        self.setFixedWidth(300)
        layout = box(self, (18, 8, 14, 16), 11)
        head = row()
        head.addWidget(label(ui("작업 현황"), "head"))
        head.addStretch()
        hide = button("", "icon", "close", ui("작업 현황 닫기"))
        hide.clicked.connect(self.closeRequested)
        head.addWidget(hide)
        layout.addLayout(head)
        self.phase = label(ui("대기 중"), "medium", True)
        layout.addWidget(self.phase)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        layout.addWidget(self.bar)
        stages = Page()
        self.steps = box(stages, (0, 1, 7, 1), 10)
        self.steps.addStretch()
        layout.addWidget(scroll(stages), 2)
        layout.addWidget(line())
        layout.addWidget(label(ui("토큰 사용량"), "strong"))
        self.counts = []
        for title in (ui("신규 입력"), ui("캐시 읽기"), ui("출력"), ui("캐시 비율")):
            h = row()
            h.addWidget(label(title, "desc"))
            h.addStretch()
            value = label("—", "normal")
            self.counts.append(value)
            h.addWidget(value)
            layout.addLayout(h)
        self.caption = label(ui("CLI가 보고한 완료 단계 기준"), "small", True)
        layout.addWidget(self.caption)
        layout.addWidget(line())
        layout.addWidget(label(ui("실행 기록"), "strong"))
        self.logs = QPlainTextEdit()
        self.logs.setObjectName("logs")
        self.logs.setReadOnly(True)
        self.logs.setMaximumBlockCount(220)
        self.logs.setMinimumHeight(93)
        bind(self.logs, "placeholderText", ui("작업이 시작되면 진행 내역을 표시합니다."))
        layout.addWidget(self.logs, 2)
        self.reset()

    def reset(self):
        self.current = None
        self.answers = []
        self.logs.clear()
        bind(self.phase, "text", ui("대기 중"))
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        bind(self.caption, "text", ui("CLI가 보고한 완료 단계 기준"))
        wipe(self.steps)
        self.steps.addStretch()
        for value in self.counts:
            value.setText("—")

    def step(self, stage, status="진행 중"):
        r = row(spacing=9)
        title = ui("{client} · {role}", client=LABELS[stage.provider], role=ui(stage.role))
        r.addWidget(label(title, "desc", True), 1)
        self.current = label(ui(status), "accent" if status == "진행 중" else "small")
        r.addWidget(self.current)
        self.steps.insertLayout(self.steps.count()-1, r)
        self.logs.appendPlainText(f"• {title}")

    def finish_step(self, text, style="ok"):
        if self.current:
            bind(self.current, "text", text)
            set_role(self.current, "navWarn" if style == "warning" else style)
            self.current = None

    def count(self, answer):
        self.answers.append(answer)
        normalized = [providers.cache_stats(a.get("provider"), a.get("usage", {})) for a in self.answers]
        stats = [s for s in normalized if s]
        total = sum(s["total"] for s in stats)
        cached = sum(s["cached"] for s in stats)
        output = [a["usage"]["output"] for a in self.answers if "output" in a.get("usage", {})]
        values = [f"{total-cached:,}" if total else "—", f"{cached:,}" if total else "—",
                  f"{sum(output):,}" if output else "—", f"{100 * cached / total:.1f}%" if total else "—"]
        for w, text in zip(self.counts, values):
            w.setText(text)
        if len(stats) < len(self.answers):
            bind(self.caption, "text", ui("사용량이 보고된 단계만 집계합니다."))
