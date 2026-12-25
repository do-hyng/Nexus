"""Settings are saved at the point of change, against the latest shared config."""
from __future__ import annotations

from math import ceil
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QFontMetricsF
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFileDialog, QInputDialog, QMessageBox,
                               QStackedWidget, QWidget)

from nexus_desktop.locales.interface import choices, ui
from nexus_terminal import planner, providers
from nexus_terminal.app import ROLE_TITLES
from nexus_terminal.config import ConfigError, PROVIDERS
from nexus_terminal.providers import LABELS
from . import __version__
from .engine import (client_name, preferences, edit_preferences, model_options, model_title,
                     selected_key, normalize_model)
from .model_access import ModelAccess
from .visuals import Dialog, Page, PathText, Spin, label, pic, button, box, frame, row, scroll, Switch, Combo, set_role, wipe
from .locales.notifications import notice
from . import exports
from .permission_ui import FullWarning

PAGES = [
    ("plug", "서비스 연결", "사용할 서비스를 켜고 공식 CLI의 구독 계정으로 연결하세요."),
    ("layers", "모델과 추론 강도", "자동은 요청 난이도와 전략에 맞춰 선택합니다. 모델과 강도를 개별 고정할 수도 있어요."),
    ("branch", "역할 배정", "역할별로 담당 AI를 고르세요. 자동으로 둔 역할만 사용할 수 있는 서비스 중에서 선택합니다."),
    ("sliders", "실행과 검토", "기본 전략, 작업 현황 표시, 단계별 대기 시간을 설정하세요."),
    ("database", "작업 폴더와 복구", "폴더마다 대화 목록을 분리합니다. 저장한 작업은 터미널에서도 열 수 있어요."),
    ("monitor", "화면과 입력", "화면 언어, 테마, 글자 크기와 전송 키를 바꾸세요."),
    ("update", "업데이트와 정보", "Nexus에서 사용할 공식 CLI의 업데이트와 모델 검색을 관리하세요."),
    ("shield", "권한", "작업 중 추가 승인 요청과 프로젝트 밖에 새 파일을 저장하는 방식을 관리하세요."),
]
STRATEGIES = [(k, v) for k, v in planner.STRATEGY_LABELS.items()]
STRATEGY_GUIDE = {
    "auto": "요청의 난이도에 맞춰 모델과 검토 단계를 결정합니다.",
    "economy": "가벼운 모델과 낮은 강도를 우선합니다. 일반 코드 작업의 검토는 생략할 수 있습니다.",
    "fast": "빠른 처리를 우선하고 필요한 경우에만 검토합니다.",
    "balanced": "일반적인 구현과 검토에 적합한 모델을 우선합니다.",
    "quality": "높은 강도와 추가 검토를 우선합니다. 시간과 입력량이 늘어날 수 있습니다.",
}


def detail_row(title, text, control):
    panel = frame("row")
    outer = row(panel, (0, 14, 2, 15), 20)
    words = box(spacing=3)
    words.addWidget(title if isinstance(title, PathText) else label(title, "normal", True))
    if text:
        words.addWidget(text if isinstance(text, PathText) else label(text, "desc", True))
    outer.addLayout(words, 1)
    outer.addWidget(control)
    control.setAccessibleName(title.toPlainText() if isinstance(title, PathText) else title)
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
    combo.setFixedWidth(width)
    return combo


def change_access_mode(owner, mode, *, save_default=None):
    """The composer and slash picker only change live state. Settings explicitly supplies its save callback."""
    folder, scope = owner.session.cwd, owner.session.journal.scope
    access = owner.session.access
    persistent = save_default is not None
    if not owner.can_navigate() or mode not in exports.ACCESS_NAMES:
        return False
    previous = exports.default_for(owner) if persistent else exports.mode_for(owner)
    if previous == mode and (persistent or access.override is not None):
        return True
    confirmed = False
    identity = None
    try:
        if mode == "full":
            identity = exports.folder_info(folder)
            dlg = FullWarning(owner, persistent=persistent)
            confirmed = dlg.exec() == QDialog.DialogCode.Accepted and dlg.confirmed
            dlg.deleteLater()
            if not confirmed:
                return False
        if (not owner.can_navigate() or owner.session.access is not access
                or (folder, scope) != (owner.session.cwd, owner.session.journal.scope)):
            return False
        if persistent:
            return save_default(lambda data: exports.set_access(
                data, folder, scope, mode, confirmed=confirmed, expected=identity))
        access.select(mode, folder, confirmed=confirmed, expected=identity)
    except ConfigError as exc:
        QMessageBox.warning(owner, ui("설정을 저장하지 못했습니다"), notice(str(exc)))
        return False
    if previous != mode:
        owner.access_changed()
    owner.refresh_access()
    return True


class Settings(Dialog):
    def __init__(self, owner, page=0, provider=None):
        super().__init__(owner)
        self.owner = owner
        self.setMinimumSize(808, 525)
        bounds = owner.screen().availableGeometry()
        self.resize(min(bounds.width()-48, 968), min(bounds.height()-64, 710))
        self.shell = box(self)
        self.owner.providerChanged.connect(self.refresh)
        self.build_pages(page, provider)

    def build_pages(self, page, provider=None):
        # Recreate only the settings content. Keep the live chat and its draft intact.
        if self.shell.count():
            old = self.shell.takeAt(0).widget()
            old.hide()
            old.deleteLater()
        self.setWindowTitle(ui("Nexus 설정"))
        content = QWidget()
        self.shell.addWidget(content)
        self.services, self.models, self.roles, self.update_rows = {}, {}, {}, {}
        self.tabs = []
        outer = row(content)
        nav = frame("settingsnav")
        nav.setMinimumWidth(204)
        outer.addWidget(nav)
        left = box(nav, (10, 24, 10, 14), 2)
        heading = label(ui("설정"), "head")
        heading.setContentsMargins(11, 0, 0, 12)
        left.addWidget(heading)
        self.group = QButtonGroup(content)
        self.group.setExclusive(True)
        for index, (sym, name, _) in enumerate(PAGES):
            item = button("  " + ui(name), "settingsItem", sym)
            item.setCheckable(True)
            item.setFixedHeight(36)
            # Reserve the selected label's weight before the first tab change.
            # The sidebar stays still when the longest translated tab is selected.
            item.ensurePolished()
            bold = item.font()
            bold.setWeight(QFont.Weight.DemiBold)
            extra = QFontMetricsF(bold, item).horizontalAdvance(item.text()) - item.fontMetrics().horizontalAdvance(item.text())
            item.setMinimumWidth(item.sizeHint().width() + max(0, ceil(extra)))
            self.group.addButton(item, index)
            self.tabs.append(item)
            left.addWidget(item)
        left.addStretch()
        left.addWidget(label(f"  Nexus   v{__version__}", "small"))
        main = box(margin=(32, 24, 24, 16), spacing=6)
        outer.addLayout(main, 1)
        self.title = label("", "title")
        self.subtitle = label("", "desc", True)
        main.addWidget(self.title)
        main.addWidget(self.subtitle)
        self.stack = QStackedWidget()
        main.addWidget(self.stack, 1)
        for make in (self.service_page, self.model_page, self.role_page, self.execution_page,
                     self.history_page, self.display_page, self.update_page, self.permission_page):
            body = Page()
            layout = box(body, (0, 6, 10, 8), 0)
            make(layout)
            layout.addStretch()
            self.stack.addWidget(scroll(body))
        main.addWidget(self.footer())
        self.group.idClicked.connect(self.go)
        self.go(page)
        for name in PROVIDERS:
            self.refresh(name)
        if provider:
            panel = (self.services if page == 0 else self.models).get(provider)
            if panel:
                QTimer.singleShot(0, lambda: self.stack.currentWidget().ensureWidgetVisible(panel[0]))
                panel[1].setFocus()

    def footer(self):
        w = QWidget()
        layout = row(w, spacing=12)
        self.notice = label(ui("변경한 설정은 자동으로 저장됩니다."), "muted", True)
        layout.addWidget(self.notice, 1)
        done = button(ui("완료"), "primary")
        done.setFixedSize(76, 36)
        done.clicked.connect(self.accept)
        layout.addWidget(done)
        return w

    def go(self, index):
        self.tabs[index].setChecked(True)
        self.stack.setCurrentIndex(index)
        self.title.setText(ui(PAGES[index][1]))
        self.subtitle.setText(ui(PAGES[index][2]))
        if index == 1:
            self.owner.refresh_catalogs()
        if index == 2:
            self.refresh_roles()

    def save(self, change):
        ok = self.owner.save(change)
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
            title.addWidget(label(LABELS[name], "strong"))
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
            login.clicked.connect(lambda _=False, p=name: self.owner.login(p))
            controls.addWidget(refresh)
            controls.addWidget(login)
            b.addLayout(controls)
            layout.addWidget(card)
            self.services[name] = (card, switch, status, refresh, login)
        layout.addWidget(caption(ui("인증은 각 서비스의 공식 로그인 창에서 진행합니다. API 키는 입력받지 않으며, 꺼진 서비스에는 요청을 보내지 않습니다."), "desc"))

    def switch(self, name, enabled):
        self.owner.set_service(name, enabled)
        self.refresh(name)
        self.note(ui("서비스 설정을 저장했습니다.") if enabled == self.owner.enabled(name) else ui("변경하지 못했습니다."))

    def model_page(self, layout):
        self.model_access = {}
        for name in PROVIDERS:
            layout.addSpacing(10)
            card = frame("modelCard")
            b = box(card, (16, 10, 14, 14), 6)
            top = row(spacing=7)
            top.addWidget(label(client_name(name), "strong"))
            status = label("", "tag")
            top.addWidget(status, 0, Qt.AlignmentFlag.AlignVCenter)
            top.addStretch()
            manage = button(ui("사용 모델 선택"), "outline")
            manage.setAccessibleName(ui("{client} 사용 모델", client=client_name(name)))
            manage.clicked.connect(lambda _=False, p=name: self.edit_access(p))
            self.model_access[name] = manage
            top.addWidget(manage)
            reload_btn = button("", "icon", "refresh", ui("모델 목록 새로고침"))
            reload_btn.clicked.connect(lambda _=False, p=name: self.owner.refresh_provider(p, True))
            top.addWidget(reload_btn)
            b.addLayout(top)
            opts = row(spacing=12)
            model, effort = Combo(), Combo()
            model.setMinimumWidth(195)
            effort.setFixedWidth(152)
            for control, title in ((model, ui("기본 모델")), (effort, ui("추론 강도"))):
                col = box(spacing=4)
                caption_label = label(title, "small")
                caption_label.setBuddy(control)
                col.addWidget(caption_label)
                col.addWidget(control)
                control.setAccessibleName(f"{client_name(name)} · {title}")
                opts.addLayout(col, 1 if control is model else 0)
            b.addLayout(opts)
            layout.addWidget(card)
            self.models[name] = (card, model, effort, status, reload_btn)
            model.activated.connect(lambda _, p=name: self.save_model(p, True))
            effort.activated.connect(lambda _, p=name: self.save_model(p, False))
        layout.addWidget(caption(ui("‘사용 모델 선택’에서 서비스별로 허용할 모델을 정하세요. 자동 선택과 이번 요청 옵션에도 적용됩니다. Antigravity에 표시되는 Claude는 Google 계정으로 실행됩니다."), "desc"))

    def edit_access(self, name):
        models = self.owner.catalogs.get(name, [])
        pref = self.owner.cfg["providers"][name]
        dialog = ModelAccess(self, name, models, pref.get("allowed_models"))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        allowed = dialog.selection()
        dialog.deleteLater()
        if not accepted or allowed == [] or allowed == pref.get("allowed_models"):
            return
        fixed = selected_key(name, models, pref["model"])
        supported = model_options(name, providers.permitted_models(name, models, allowed))
        reset = allowed is not None and ((fixed and fixed not in allowed) or
                (pref["effort"] and not any(pref["effort"] in v for v in supported.values())))
        if reset and QMessageBox.question(self, ui("고정 모델 변경"),
                ui("현재 모델이나 강도를 새 목록에서 쓸 수 없습니다. 선택한 모델 안에서 자동으로 고르도록 모델과 강도를 초기화할까요?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return

        def change(data):
            entry = data["providers"][name]
            if entry != pref:
                raise ConfigError(ui("다른 창에서 모델 설정을 변경했습니다. 설정을 다시 열어 주세요."))
            if allowed is None:
                entry.pop("allowed_models", None)
            else:
                entry["allowed_models"] = allowed
                if reset:
                    entry.update(model=None, effort=None)
                elif fixed and name == "claude":
                    entry["model"] = fixed

        if self.save(change):
            if self.owner.composer.provider.currentData() == name:
                self.owner.reset_model()
                self.owner.composer.options.setToolTip(ui("요청 옵션"))
            self.owner.bus.submit(lambda: self.owner.session.pool.close(name), self.owner.show_error)
            self.refresh(name)

    def refresh(self, name):
        if name not in self.services:
            return
        enabled = self.owner.enabled(name)
        busy = name in self.owner.fetching
        stat = self.owner.states.get(name)
        _, switch, status, refresh, login = self.services[name]
        switch.setChecked(enabled)
        status.setText(self.owner.status_text(name))
        set_role(status, "ok" if enabled and stat and stat.ready else "desc")
        login.setText(ui(" 계정 변경") if enabled and stat and stat.ready else ui(" 로그인"))
        login.setEnabled(enabled and not busy and name not in self.owner.login_procs)
        refresh.setEnabled(enabled and not busy)
        _, combo, strength, note, reload_btn = self.models[name]
        catalog = self.owner.catalogs.get(name, [])
        prefs = self.owner.cfg["providers"][name]
        allowed = prefs.get("allowed_models")
        models = providers.permitted_models(name, catalog, allowed)
        keys = model_options(name, models)
        chosen, effort = selected_key(name, catalog, prefs["model"]), prefs["effort"]
        if name == "agy":
            specific = next((m for m in models if m.name == prefs["model"] and m.family != m.name), None)
            if specific:
                chosen, effort = specific.family, effort or next(iter(specific.efforts), None)
        items = [(None, ui("모델 자동 선택"))] + [(k, model_title(name, models, k)) for k in keys]
        if chosen and chosen not in keys:
            items.append((chosen, chosen + ui(" (목록에 없음)")))
        if name == "claude" and allowed is None:
            items.append(("_custom", ui("모델 ID 직접 입력…")))
        combo.set_items(items, chosen)
        combo.setToolTip(chosen or ui("허용한 모델 중에서 작업에 맞춰 선택"))
        for i in range(1, combo.count()):
            if combo.itemData(i) != "_custom":
                combo.setItemData(i, combo.itemData(i), Qt.ItemDataRole.ToolTipRole)
        efforts = keys.get(chosen, ())
        if not chosen:
            efforts = providers.ordered_efforts(v for row in keys.values() for v in row)
        elif chosen not in keys and name == "claude" and allowed is None:
            efforts = providers.CLAUDE_EFFORTS
        levels = [(None, ui("강도 자동"))] + [(s, s) for s in efforts]
        if effort and effort not in efforts:
            levels.append((effort, effort + ui(" (미지원)")))
        strength.set_items(levels, effort)
        combo.setEnabled(enabled and not busy)
        strength.setEnabled(enabled and not busy and len(levels) > 1)
        total = len(model_options(name, catalog))
        resolved = any(providers.can_pin(name, m.name) for m in catalog if not m.hidden)
        self.model_access[name].setEnabled(enabled and not busy and resolved)
        note.setText(ui("확인 중…") if busy else ui("서비스 꺼짐") if not enabled else
                     ui("목록 확인 필요") if not resolved else ui("{num}/{total}개 허용", num=len(keys), total=total) if allowed is not None else
                     ui("모델 1개" if total == 1 else "모델 {total}개", total=total))
        reload_btn.setEnabled(enabled and not busy)
        self.update_rows[name].setEnabled(enabled and not busy and not self.owner.updating)

    def save_model(self, name, changed_model):
        _, combo, strength, *_ = self.models[name]
        wanted, effort = combo.currentData(), strength.currentData()
        if wanted == "_custom":
            value, ok = QInputDialog.getText(self, ui("Claude 모델 지정"), ui("공식 모델 ID를 입력하세요."))
            if not ok or not value.strip():
                self.refresh(name)
                return
            wanted = value.strip()
        try:
            allowed = self.owner.cfg["providers"][name].get("allowed_models")
            models = providers.permitted_models(name, self.owner.catalogs.get(name, []), allowed)
            support = model_options(name, models)
            if changed_model and wanted in support and effort and effort not in support[wanted]:
                if QMessageBox.question(self, ui("추론 강도 변경"), ui("선택한 모델이 현재 강도를 지원하지 않습니다. 강도를 자동으로 바꿀까요?")) != QMessageBox.StandardButton.Yes:
                    self.refresh(name)
                    return
                effort = None
            model, effort = normalize_model(name, wanted, effort, models, allowed)
            self.save(lambda d: d["providers"][name].update(model=model, effort=effort))
        except (ConfigError, ValueError) as exc:
            self.note(notice(str(exc)), True)
        self.refresh(name)

    def role_page(self, layout):
        top = row(spacing=10)
        top.addWidget(label(ui("작업별 담당 서비스"), "strong"))
        top.addStretch()
        reset = button(ui("모두 자동"), "link", "refresh", size=15)
        reset.clicked.connect(self.clear_roles)
        top.addWidget(reset)
        layout.addLayout(top)
        for key in ("code", "review", "docs", "research", "question"):
            combo = select([], None, 165)
            card = frame("row")
            lay = row(card, (0, 12, 2, 13), 12)
            descriptions = box(spacing=3)
            descriptions.addWidget(label(ui(ROLE_TITLES[key]), "normal"))
            note = label("", "muted", True)
            descriptions.addWidget(note)
            lay.addLayout(descriptions, 1)
            lay.addWidget(combo)
            combo.setAccessibleName(ui(ROLE_TITLES[key]))
            combo.activated.connect(lambda _, k=key: self.change_role(k))
            layout.addWidget(card)
            self.roles[key] = (combo, note)
        layout.addWidget(caption(ui("다른 서비스가 검토를 맡을 수 있도록 자동 배정을 우선합니다. 수동 배정한 서비스가 꺼져 있으면 실행을 중단합니다."), "desc"))

    def refresh_roles(self):
        for role, (combo, note) in self.roles.items():
            pref = self.owner.cfg["roles"][role]
            items = [(None, ui("자동 배정"))] + [(p, LABELS[p]) for p in PROVIDERS if self.owner.enabled(p) or pref == p]
            combo.set_items(items, pref)
            order = [LABELS[p] for p in planner.PREFERENCE[role] if self.owner.enabled(p)]
            if pref and not self.owner.enabled(pref):
                note.setText(ui("지정한 서비스가 꺼져 있습니다."))
                set_role(note, "bad")
            else:
                note.setText(ui("직접 지정") if pref else " → ".join(order) or ui("서비스를 먼저 켜 주세요."))
                set_role(note, "muted")

    def change_role(self, role):
        value = self.roles[role][0].currentData()
        self.save(lambda data: data["roles"].update({role: value}))
        self.refresh_roles()

    def clear_roles(self):
        self.save(lambda d: d["roles"].update(dict.fromkeys(ROLE_TITLES)))
        self.refresh_roles()


    def toggle(self, layout, key, title, detail):
        control = Switch(title, preferences(self.owner.cfg)[key])
        def changed(checked):
            if not self.setting(key, checked):
                control.setChecked(preferences(self.owner.cfg)[key])
        control.clicked.connect(changed)
        layout.addWidget(detail_row(title, detail, control))
        return control

    def execution_page(self, layout):
        strategy = self.owner.cfg["strategy"]
        combo = select(choices(STRATEGIES), strategy)
        layout.addWidget(detail_row(ui("기본 전략"), ui("이번 요청만 바꾸려면 요청 옵션에서 실행 전략을 선택하세요."), combo))
        guide = label(ui(STRATEGY_GUIDE[strategy]), "hint", True)
        layout.addSpacing(10)
        layout.addWidget(guide)
        layout.addSpacing(4)

        def changed():
            if self.save(lambda d: d.update(strategy=combo.currentData())):
                guide.setText(ui(STRATEGY_GUIDE[combo.currentData()]))
            else:
                combo.pick(self.owner.cfg["strategy"])

        combo.activated.connect(changed)
        self.toggle(layout, "show_activity", ui("실행할 때 작업 현황 열기"),
                    ui("충분한 화면 너비가 있을 때 단계별 상태와 캐시 읽기 비율을 표시합니다."))
        limit = Spin()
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
        layout.addWidget(detail_row(ui("단계별 제한 시간"), ui("한 단계를 시작한 시점부터 계산합니다. 추가 요청도 포함됩니다."), limit))
        layout.addWidget(caption(ui("검토에 앞서 구현을 완료합니다. 검토 중 새 조건이 들어오면 작성자가 먼저 반영한 뒤 검토를 다시 진행합니다."), "desc"))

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
            if path and self.setting("folder", str(Path(path).resolve())):
                self.default_path.setPlainText(str(Path(path).resolve()))
                self.note(ui("다음 실행부터 시작 폴더로 사용합니다."))

        choose.clicked.connect(choose_path)
        self.toggle(layout, "remember_folder", ui("마지막 작업 폴더 기억"), ui("폴더를 변경할 때 시작 폴더도 함께 바꿉니다."))
        self.toggle(layout, "restore", ui("시작 시 최근 대화 열기"), ui("저장한 대화를 불러옵니다. 중단된 작업은 다시 승인해야 합니다."))
        self.toggle(layout, "history", ui("앱에서 전체 대화 보관"),
                    ui("이후 완료한 요청과 답변을 암호화해 저장합니다. 꺼도 복구용 최근 4회 요약, 생성 파일 정보와 공식 CLI 기록은 유지됩니다."))
        layout.addWidget(caption(ui("세션은 Windows 사용자 계정과 작업 폴더별로 관리합니다. 다른 계정이나 폴더로 대화를 자동 이전하지 않습니다."), "desc"))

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
                          (ui("설정 열기"), "Ctrl + ,"), (ui("작업 현황"), "Ctrl + J")):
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
        prefs = preferences(self.owner.cfg)
        self.allow_scope=self.owner.session.journal.scope
        self.tool_mode=select(choices(exports.ACCESS_NAMES.items()),exports.default_for(self.owner),172)
        self.file_mode=select([("ask",ui("필요할 때 묻기")),("trusted",ui("허용한 폴더만")),("block",ui("작업 폴더만"))],prefs["export_mode"],161)
        def apply(key,combo):
            if not self.setting(key,combo.currentData()):
                combo.pick(preferences(self.owner.cfg)[key])
            self.draw_grants()
        self.tool_mode.activated.connect(self.change_access)
        self.file_mode.activated.connect(lambda:apply("export_mode",self.file_mode))
        layout.addWidget(detail_row(ui("프로젝트 기본 권한"), PathText(self.owner.session.cwd), self.tool_mode))
        layout.addWidget(caption(ui("새 대화와 다시 여는 대화에 적용됩니다. 입력창 아래 권한이나 /permissions에서 선택한 값은 현재 세션에서 우선합니다."), "desc"))
        if self.owner.session.access.override is not None:
            layout.addWidget(caption(ui("현재 세션 · {mode}", mode=ui(exports.ACCESS_NAMES[exports.mode_for(self.owner)])), "strong"))
        self.access_info=caption("")
        layout.addWidget(self.access_info)
        self.ask_panel=frame()
        rules=box(self.ask_panel,(16,13,16,15),9)
        rules.addWidget(label(ui("작업 중 추가 권한"),"strong"))
        rules.addWidget(label(ui("항목을 하나라도 끄면 서비스 자동 검토를 사용하지 않습니다. 꺼진 항목의 추가 권한은 거부하고 나머지는 대화에서 묻습니다."),"small",True))
        self.permission_switches={}
        for keys in (("read","write"),("command","network")):
            controls=row(spacing=18)
            for key in keys:
                group=row(spacing=8)
                option="ask_"+key
                control=Switch(ui(exports.PROMPTS[key]),prefs[option])
                self.permission_switches[key]=control
                def changed(checked,k=option,c=control):
                    if not self.setting(k,checked):
                        c.setChecked(preferences(self.owner.cfg)[k])
                control.clicked.connect(changed)
                group.addWidget(label(ui(exports.PROMPTS[key]), "desc", True), 1)
                group.addWidget(control)
                controls.addLayout(group,1)
            rules.addLayout(controls)
        layout.addWidget(self.ask_panel)
        layout.addSpacing(6)
        self.show_access()
        layout.addWidget(detail_row(ui("외부 폴더에 저장"),ui("작업 폴더 밖에 사본을 저장할 때 적용합니다. 차단하면 외부 저장 선택도 숨깁니다."),self.file_mode))
        layout.addWidget(section(ui("허용한 저장 폴더")))
        layout.addWidget(label(ui("현재 프로젝트"), "small"))
        layout.addWidget(PathText(self.owner.session.cwd, "small"))
        layout.addWidget(caption(ui("항상 허용은 이 프로젝트에서 요청한 새 파일 저장에만 적용합니다. 기존 파일을 덮어쓰거나 삭제하지 않습니다. 실행 파일과 여러 파일은 매번 선택합니다."),"desc"))
        bar=row(spacing=8)
        self.desktop_allow=button(ui("바탕화면 허용"),"outline","monitor")
        self.desktop_allow.clicked.connect(lambda:self.add_grant(exports.places().get("바탕화면")))
        bar.addWidget(self.desktop_allow)
        self.browse_grant=button(ui("폴더 추가"),"outline","folderAdd")
        self.browse_grant.clicked.connect(lambda:self.add_grant(QFileDialog.getExistingDirectory(self,ui("저장 허용 폴더 선택"),self.owner.session.cwd)))
        bar.addWidget(self.browse_grant)
        bar.addStretch()
        layout.addLayout(bar)
        self.permission_rows=box()
        layout.addLayout(self.permission_rows)
        layout.addWidget(caption(ui("읽기 전용 검토는 파일 변경 권한을 받지 않습니다. 외부 폴더에 사본을 저장할 때는 위의 저장 설정을 따릅니다."),"small"))
        self.draw_grants()

    def change_access(self):
        if not change_access_mode(self.owner, self.tool_mode.currentData(), save_default=self.save):
            self.tool_mode.pick(exports.default_for(self.owner))
        self.show_access()
        self.draw_grants()

    def show_access(self):
        mode=self.tool_mode.currentData()
        self.ask_panel.setVisible(mode in exports.PROMPT_MODES)
        self.access_info.setText({
            "manual":ui("프로젝트 기본 권한을 넘어서는 요청은 자동 검토 없이 대화에서 직접 승인하거나 거부합니다."),
            "ask":ui("파일 작업 시 각 서비스가 지원하는 자동 권한 검토를 사용합니다. 직접 확인해야 하는 요청은 대화에 표시합니다."),
            "block":ui("기본 권한 안에서 바로 작업합니다. 추가 권한 요청은 자동으로 거부합니다."),
            "read":ui("질문과 자료 검토만 가능합니다. 파일 변경과 외부 저장을 실행하지 않습니다."),
            "full":ui("전체 허용을 기본값으로 사용하면 AI가 작업 폴더 밖 파일을 읽고 지우거나 명령을 실행할 수 있습니다. 아래 저장 옵션은 앱의 사본 저장 기능만 제어합니다."),
        }[mode])
        set_role(self.access_info,"bad" if mode=="full" else "desc")
        self.file_mode.setEnabled(exports.mode_for(self.owner)!="read")

    def add_grant(self,path):
        if not path:
            return
        try:
            folder, stamp=exports.folder_info(str(Path(path)))
        except ConfigError as exc:
            self.note(notice(str(exc)),True)
            return
        if folder==Path(self.owner.session.cwd):
            self.note(ui("작업 폴더는 외부 저장 권한이 필요하지 않습니다."))
            return
        if self.save(lambda data:exports.set_grant(data,self.allow_scope,str(folder),expected=stamp)):
            self.draw_grants()

    def revoke(self,path):
        if self.save(lambda data:exports.set_grant(data,self.allow_scope,path,False)):
            self.draw_grants()
            self.note(ui("저장 권한을 해제했습니다. 이미 저장된 파일은 유지됩니다."))

    def draw_grants(self):
        wipe(self.permission_rows)
        allowed=exports.grants(self.owner.cfg,self.allow_scope)
        desk=exports.places().get("바탕화면")
        active=self.file_mode.currentData()!="block" and exports.mode_for(self.owner)!="read"
        present=desk and exports.trusted(self.owner.cfg,self.allow_scope,desk)
        self.desktop_allow.setText(ui(" 바탕화면 허용됨") if present else ui(" 바탕화면 허용"))
        self.desktop_allow.setEnabled(bool(desk and not present and active))
        self.browse_grant.setEnabled(active)
        if not allowed:
            self.permission_rows.addWidget(caption(ui("항상 허용한 폴더가 없습니다.")))
        for path in allowed:
            remove=button(ui("해제"),"outline")
            remove.clicked.connect(lambda checked=False,p=path:self.revoke(p))
            detail=(ui("새 파일 저장 허용") if active else ui("외부 저장 꺼짐")) if exports.trusted(self.owner.cfg,self.allow_scope,path) else ui("경로가 변경되어 다시 등록해야 합니다.")
            self.permission_rows.addWidget(detail_row(PathText(path, "normal"), detail, remove))

    def update_page(self, layout):
        check = Switch(ui("공식 CLI 자동 업데이트"), self.owner.cfg["updates"] == "auto")
        def save_update(enabled):
            if not self.save(lambda d: d.update(updates="auto" if enabled else "off")):
                check.setChecked(self.owner.cfg["updates"] == "auto")
        check.clicked.connect(save_update)
        layout.addWidget(detail_row(ui("공식 CLI 자동 업데이트"), ui("앱을 시작할 때 하루 한 번, 켜 둔 서비스의 공식 업데이트를 실행합니다."), check))
        layout.addWidget(section(ui("서비스별 수동 업데이트")))
        for name in PROVIDERS:
            btn = button(ui("업데이트"), "outline", "update")
            btn.clicked.connect(lambda _=False, p=name: self.owner.update_provider(p))
            self.update_rows[name] = btn
            layout.addWidget(detail_row(LABELS[name], ui("공식 CLI의 업데이트 기능을 사용합니다."), btn))
        layout.addWidget(caption(ui("앱을 시작할 때 모델과 강도를 가져오며, 사용 중에는 약 10분마다 갱신합니다. 작업 중인 경우 작업이 끝난 뒤 갱신합니다. ‘모델과 추론 강도’에서도 새로고침할 수 있습니다."), "desc"))
        info = row(margin=(0, 14, 0, 0), spacing=11)
        info.addWidget(pic("logo", 26))
        info.addWidget(label("Nexus v" + __version__, "strong"))
        info.addStretch()
        btn = button(ui("사용 안내"), "link", "book")
        btn.clicked.connect(self.owner.open_guide)
        info.addWidget(btn)
        layout.addLayout(info)
