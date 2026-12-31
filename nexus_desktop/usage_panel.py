"""Account usage panel. Account limits and Nexus token totals have separate units."""
from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QFrame, QMenu, QProgressBar, QWidget

from nexus_desktop.locales.interface import ui
from nexus_terminal import providers, team
from nexus_terminal.config import ConfigStore, PROVIDERS
from nexus_terminal.providers import LABELS
from . import usage
from .details import RequestUsage
from .hover import HoverPanel
from .visuals import Elided, box, button, label, popup, row, service_label, set_role

REFRESH_SECONDS = 300
RETRY_SECONDS = 60


def percentage(value):
    if 0 < value < 1:
        return "<1%"
    if 99 < value < 100:
        return ">99%"
    return f"{value:.0f}%"


def period_title(value):
    match = re.fullmatch(r"(\d+)(일|시간|분)", value)
    if match:
        return match[1] + ui(match[2])
    return ui(value) if value in ("주간", "일간", "월간", "한도") else value


def usage_group(value):
    if value in ("기타", "전체"):
        return ui(value)
    match = re.fullmatch(r"그룹 (\d+)", value)
    return ui("그룹 {num}", num=match[1]) if match else value


class Meter(QWidget):
    def __init__(self):
        super().__init__()
        layout = box(self, spacing=4)
        layout.addStretch()
        line = row(spacing=5)
        self.period = label("", "small")
        self.value = label("", "usageValue")
        self.reset = Elided("", "small")
        self.reset.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        line.addWidget(self.period)
        line.addWidget(self.value)
        line.addWidget(self.reset, 1)
        layout.addLayout(line)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        layout.addWidget(self.bar)
        layout.addStretch()

    def display(self, limit, single):
        set_role(self.value, "head" if single else "usageValue")
        self.period.setText(period_title(limit.period))
        self.value.setText(percentage(limit.remaining))
        when = datetime.fromtimestamp(limit.reset) if limit.reset else None
        stamp = when.strftime("%m/%d %H:%M") if when else ui("시각 미제공")
        if when and when.date() == datetime.now().date():
            stamp = when.strftime(ui("오늘 %H:%M"))
        self.reset.set_full(stamp)
        self.bar.setValue(round(limit.remaining * 10))
        set_role(self.bar, "limitLow" if limit.remaining <= 10 else "limit")
        description = ui("{period} 한도 {amount} 남음 · 초기화 {stamp}", period=self.period.text(),
                         amount=self.value.text(), stamp=stamp)
        if when:
            minutes = max(1, round((limit.reset - time.time()) / 60))
            days, rest = divmod(minutes, 1440)
            hours, mins = divmod(rest, 60)
            parts = [f"{v}{ui(unit)}" for v, unit in ((days, "일"), (hours, "시간"), (mins, "분")) if v]
            description += " " + ui("({duration} 후)", duration=" ".join(parts[:2]))
        self.bar.setAccessibleName(description)


class UsageCard(QFrame):
    def __init__(self, name):
        super().__init__()
        self.name = name
        self.setObjectName("usageCard")
        self.setFixedHeight(116)
        self.setMinimumWidth(164)
        layout = box(self, (14, 10, 14, 10), 5)
        head = row(spacing=6)
        self.title = service_label(name)
        self.title.setFixedHeight(24)
        head.addWidget(self.title)
        head.addStretch()
        self.choose = button("", "usageGroup", "down", ui("한도 그룹 선택"), 13)
        self.choose.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self.choose.setMinimumWidth(24)
        self.choose.setMaximumWidth(150)
        self.choose.setFixedHeight(24)
        self.choose.clicked.connect(self.menu)
        head.addWidget(self.choose)
        self.group_label = Elided("", "small")
        self.group_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight)
        head.addWidget(self.group_label, 1)
        layout.addLayout(head)
        self.meters = [Meter(), Meter()]
        for meter in self.meters:
            meter.bar.setProperty("service", name)
            layout.addWidget(meter, 1)
        self.count = label("", "head")
        self.scope = label("", "small")
        layout.addWidget(self.count, 1, Qt.AlignmentFlag.AlignBottom)
        layout.addWidget(self.scope, 1, Qt.AlignmentFlag.AlignTop)
        self.groups, self.selected, self.preferred = {}, None, ""
        self.stale = False
        self.hide()

    def menu(self):
        menu = popup(QMenu(self))
        choices = {}
        for key in self.groups:
            option = menu.addAction(usage_group(key))
            option.setCheckable(True)
            option.setChecked(key == self.selected)
            choices[option] = key
        picked = menu.exec(self.choose.mapToGlobal(self.choose.rect().bottomLeft()))
        if picked in choices and choices[picked] in self.groups:
            self.selected = choices[picked]
            self.draw_group()
        menu.deleteLater()

    def draw_group(self):
        rows = self.groups.get(self.selected, [])
        self.choose.setVisible(len(self.groups) > 1)
        self.group_label.setVisible(len(self.groups) == 1 and self.selected.casefold() not in
                                    ("전체", LABELS[self.name].casefold()))
        self.group_label.set_full(usage_group(self.selected or ""))
        if self.selected:
            self.choose.setAccessibleName(LABELS[self.name] + " " + usage_group(self.selected) +
                                          (ui(" · 한도 그룹 선택") if len(self.groups) > 1 else ""))
            self.fit_group()
        for i, meter in enumerate(self.meters):
            meter.setVisible(i < len(rows))
            if i < len(rows):
                meter.display(rows[i], len(rows) == 1)
                if self.stale:
                    meter.bar.setAccessibleDescription(ui("마지막으로 확인된 사용량입니다. 잠시 후 다시 조회합니다."))
                    meter.value.setText(meter.value.text() + " *")
        self.count.setVisible(not rows)
        self.scope.setVisible(not rows)

    def fit_group(self):
        if self.selected:
            available = max(0, self.width() - 57 - self.title.sizeHint().width())
            self.choose.setText(self.choose.fontMetrics().elidedText(usage_group(self.selected), Qt.TextElideMode.ElideRight,
                                                                    min(128, available)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_group()

    def refresh(self, limits, total, loading, preferred, stale):
        groups = {}
        for item in limits:
            name = item.group or ("전체" if self.name == "claude" else LABELS[self.name])
            groups.setdefault(name, []).append(item)
        self.groups = {}
        for name, rows in groups.items():
            for i in range(0, len(rows), 2):
                self.groups[name if not i else f"{name} ({1+i//2})"] = rows[i:i+2]
        if self.selected not in self.groups or self.preferred != preferred:
            match = next((g for g in self.groups if preferred and preferred in g.casefold()), None)
            self.selected = match or next(iter(self.groups), None)
        self.preferred = preferred
        self.stale = stale
        self.draw_group()
        if not self.groups:
            self.count.setText(ui("조회 중…") if loading else ui("1 토큰" if total == 1 else "{total:,} 토큰", total=total) if total is not None else ui("기록 없음"))
            self.scope.setText(ui("계정 한도") if loading else ui("Nexus 사용량 · 이번 실행"))
            self.setAccessibleDescription(ui("계정 한도를 확인하고 있습니다.") if loading else
                                         ui("계정 한도 정보가 없어 이번 앱 실행 중 Nexus에 보고된 토큰만 표시합니다."))
        else:
            self.setAccessibleDescription(ui("서비스가 보고한 한도 잔량과 이 PC의 현지 초기화 시각입니다."))


class UsagePanel(HoverPanel):
    """One read-only panel and one refresh schedule for the whole window."""
    def __init__(self, owner):
        super().__init__(owner, ui("연결된 AI 사용량"))
        body = self.body
        top = row(margin=(4, 0, 4, 0), spacing=5)
        self.heading = label(ui("남은 한도"), "strong")
        top.addWidget(self.heading)
        self.reload = button("", "icon", "refresh", ui("남은 한도 새로고침"), 15, "muted")
        self.reload.setFixedSize(26, 26)
        self.reload.clicked.connect(lambda: self.sync(force=True))
        top.addWidget(self.reload)
        top.addStretch()
        self.legend = label(ui("초기화 시각"), "small")
        top.addWidget(self.legend)
        self.manage = button(ui("연결 설정"), "link", "plug", ui("서비스 로그인 및 연결"), 15)
        self.manage.clicked.connect(self.settings)
        top.addWidget(self.manage)
        body.addLayout(top)
        cards = row(spacing=9)
        self.cards = {}
        for name in PROVIDERS:
            self.cards[name] = UsageCard(name)
            cards.addWidget(self.cards[name], 1)
        body.addLayout(cards)
        self.by_role = button(ui("최근 요청의 역할별 토큰 사용량"), "link")
        self.by_role.clicked.connect(self.show_request)
        self.by_role.hide()
        body.addWidget(self.by_role, 0, Qt.AlignmentFlag.AlignRight)
        self.pending, self.due, self.limits = {}, {}, {}
        self.tokens, self.identities, self.checked = {}, {}, {}
        self.codex_account = None
        self.claude_events = {}
        self.stale = set()
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.sync)
        self.clock.start(30_000)

    def settings(self):
        self.close()
        self.owner.open_settings(0)

    def prepare(self):
        activity = self.owner.activity
        self.by_role.setVisible(bool(activity.answers or activity.live or activity.notes))
        self.sync()

    def show_request(self):
        self.close()
        RequestUsage(self.owner, self.owner.activity).show()

    def best_width(self):
        # A single service still needs room for the localized stale-balance
        # legend and the connection control. Recalculate when either changes.
        count = sum(not card.isHidden() for card in self.cards.values())
        return max((402, 462, 610, 782)[count], super().best_width())

    def forget(self, name):
        if name == "codex":
            self.codex_account = None
        elif name == "claude":
            self.claude_events.clear()
        self.stale.discard(name)
        for cache in (self.pending, self.due, self.limits, self.tokens, self.identities, self.checked):
            cache.pop(name, None)
        self.cards[name].selected = None
        self.cards[name].hide()

    def account(self, name):
        return self.codex_account if name == "codex" else self.identities.get(name)

    def observe(self, name, identity):
        """A chat or helper can discover a new login between balance checks."""
        owner = self.owner
        current = owner.states.get(name)
        if not current or not current.ready or not owner.enabled(name):
            return
        previous = self.account(name)
        if previous == identity:
            return
        if not previous and name == "codex":
            self.codex_account = identity
            return
        self.forget(name)
        if name == "codex":
            self.codex_account = identity
        else:
            owner.states[name] = replace(current, identity=identity)
        owner.forget_catalog(name)
        owner.refresh_provider(name, force=True)

    def record(self, answer, events, identity=None):
        name = answer["provider"]
        if identity and self.account(name) not in (None, identity):
            return  # work under the previous account finished late
        total = usage.reported_tokens(name, answer["usage"])
        if total is not None:
            self.tokens[name] = self.tokens.get(name, 0) + total
        if name == "claude":
            rows = {(v.period, v.group): v for v in self.limits.get(name, [])}
            for value in usage.claude_limits(events):
                rows[value.period, value.group] = value
                self.claude_events[value.period, value.group] = value
            self.limits[name] = list(rows.values())
        if name not in self.pending:
            # A stage may change the balance. Coalesce bursts of short stages.
            self.due[name] = min(self.due.get(name, 0), self.checked.get(name, 0) + 30)

    def request(self, name, force):
        ticket = self.pending[name] = object()
        before = self.claude_events.copy() if name == "claude" else {}
        folder, config = self.owner.session.cwd, self.owner.store.path
        current = self.owner.states[name]
        recent = not force and time.monotonic() - self.owner.catalog_times.get(name, float("-inf")) < 15

        def read():
            if not ConfigStore(config).load()["providers"][name]["enabled"]:
                return None, [], None
            state = current if recent else providers.probe(name, folder)
            rows, account = usage.fetch(name, folder, config) if state.ready else ([], None)
            return state, rows, account

        def finish(data, error):
            if self.pending.get(name) is not ticket:
                return
            self.pending.pop(name)
            if self.owner.closing:
                self.due[name] = 0  # retry if the user decides to keep the window open
                return
            state, result, account = data if data else (current, None, None)
            if not state or not self.owner.enabled(name) or name in self.owner.login_procs:
                self.forget(name)
                return
            if self.owner.states.get(name) is not current:
                # A catalog refresh won the race. Keep the last displayed balance
                # for this account until a fresh reading replaces it.
                self.due[name] = 0
                self.sync()
                return
            # Codex's login command has no user identifier. Its app-server can
            # distinguish an external switch of account or workspace.
            switched = state.identity != current.identity or (
                name == "codex" and account and self.codex_account and self.codex_account != account)
            if not state.unanswered and (not state.ready or switched):
                self.forget(name)
                self.identities[name] = state.identity
            refresh = switched or state.fingerprint != current.fingerprint or state.version != current.version
            if not state.ready or refresh:
                # Another account or client can have other models. A check that failed says nothing about them.
                if not state.unanswered:
                    self.owner.forget_catalog(name)
                else:
                    self.owner.catalog_times.pop(name, None)
                self.owner.states[name] = state
                if not state.ready:
                    self.owner.refresh_services()
                    self.owner.providerChanged.emit(name)
                    return
            if name == "codex" and account:
                self.codex_account = account
            failed = error is not None or result is None
            self.checked[name] = time.monotonic()
            self.due[name] = self.checked[name] + (RETRY_SECONDS if failed else REFRESH_SECONDS)
            if failed and name not in self.stale:
                result = self.limits.get(name, [])
                self.stale.add(name)
            else:
                self.stale.discard(name)
            if name == "claude":
                # An in-flight /usage snapshot must not overwrite a newer work event.
                # On older clients only the events themselves can supply a balance.
                if (not failed and result) or (failed and not result):
                    self.claude_events = {k: v for k, v in self.claude_events.items() if before.get(k) is not v}
                rows = {(v.period, v.group): v for v in result or []}
                rows.update(self.claude_events)
                result = list(rows.values())
            # A provider may still report the old window during a reset. Do not
            # interpret an already expired reply as a reason to poll it again.
            now = time.time()
            self.limits[name] = [item for item in result or [] if item.active(now)]
            if refresh:
                self.owner.refresh_provider(name)
            else:
                self.sync()

        self.owner.bus.submit(read, finish, info=True)

    def sync(self, force=False):
        now = time.time()
        owner = self.owner
        if owner.closing:
            return
        ready = []
        for name, card in self.cards.items():
            state = owner.states.get(name)
            if not owner.enabled(name) or not state or name in owner.login_procs:
                self.forget(name)
                continue
            if state.unanswered:
                card.hide()  # Keep this account's figures until the login can be checked.
                continue
            if not state.ready:
                self.forget(name)
                continue
            if self.identities.get(name) != state.identity:
                self.forget(name)
            self.identities[name] = state.identity
            ready.append(name)
            rows = self.limits.get(name, [])
            valid = [item for item in rows if item.active(now)]
            expired = len(valid) != len(rows)
            self.limits[name] = valid
            if name == "claude":
                self.claude_events = {k: v for k, v in self.claude_events.items() if v in valid}
            due = time.monotonic() >= self.due.get(name, 0)
            if (name not in self.pending and name not in owner.fetching and not owner.updating
                    and (force or due or expired)):
                self.request(name, force)
            cfg = owner.cfg["providers"][name]
            chosen = next((c["model"] for c in (team.main_choice(owner.cfg), *(team.helper_choice(owner.cfg, r) for r in team.HELPERS))
                           if c["provider"] == name and c["model"]), None)
            model = chosen or cfg["model"] or (cfg.get("allowed_models") or [""])[0]
            preferred = model.split("-")[0].lower() if name == "agy" else ""
            card.refresh(valid, self.tokens.get(name), name in self.pending, preferred, name in self.stale)
            card.show()
        stale = any(self.limits.get(p) for p in self.stale)
        self.heading.setText(ui("남은 한도") if ready else ui("연결 확인 중…") if owner.fetching else ui("연결된 AI가 없습니다"))
        self.legend.setVisible(any(self.limits.get(p) for p in ready))
        self.legend.setText((ui("* 이전 조회값   ·   ") if stale else "") + ui("초기화 시각 · PC 기준"))
        self.reload.setVisible(bool(ready))
        self.reload.setEnabled(not self.pending and not owner.fetching and not owner.updating)
        self.reload.setAccessibleName(ui("잔량 조회 중…") if self.pending else ui("연결된 AI 잔량 새로고침"))
        self.manage.setVisible(len(ready) < len(PROVIDERS))
        self.manage.setEnabled(owner.can_navigate() and not owner.has_work())
        if self.isVisible():
            self.position()
