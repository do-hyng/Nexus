"""Who does what in the open chat, at a glance. Settings is where it changes."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGridLayout

from nexus_desktop.locales.interface import ui
from nexus_terminal import planner, team
from nexus_terminal.config import PROVIDERS
from .engine import effort_label, model_title
from .hover import HoverPanel
from .locales.notifications import notice
from .settings import POLICIES
from .visuals import frame, label, line, row, service_label, wipe

MIDDLE = Qt.AlignmentFlag.AlignVCenter


class RolePanel(HoverPanel):
    def __init__(self, owner):
        super().__init__(owner, ui("AI 세팅"))

    def prepare(self):
        wipe(self.body)
        owner, cfg = self.owner, self.owner.cfg
        picked = owner.composer.provider.choice()
        meeting = picked == team.MEETING
        enabled = [p for p in PROVIDERS if owner.enabled(p)]
        top = row(margin=(4, 4, 4, 0), spacing=28)
        upcoming = owner.chat.busy and owner.chat.other_model()
        top.addWidget(label(ui("다음 작업의 AI 세팅") if upcoming else ui("AI 세팅"), "strong"))
        top.addStretch()
        top.addWidget(label(ui("누르면 변경할 수 있습니다"), "small"))
        self.body.addLayout(top)
        card = frame("usageCard")
        self.grid = QGridLayout(card)
        self.grid.setContentsMargins(14, 13, 14, 13)
        self.grid.setHorizontalSpacing(24)
        self.grid.setVerticalSpacing(11)
        self.grid.setColumnStretch(4, 1)
        self.body.addWidget(card)
        if not meeting:
            try:
                who, model, effort = team.selection(cfg, enabled, *picked)
            except planner.PlanError as exc:
                self.grid.addWidget(label(notice(str(exc)), "bad"), 0, 0)
                return
        for column, title in ((2, ui("모델")), (3, ui("추론"))):
            self.grid.addWidget(label(title, "small"), 0, column, MIDDLE)
        if meeting:
            choices = team.meeting_choice(cfg)
            lead = choices["lead"]
            for at, name in enumerate(sorted(PROVIDERS, key=lambda p: p != lead), 1):
                member = choices["members"][name]
                title = ui("메인") if name == lead else ui("참여 AI")
                self.fill(at, title, name, member["model"], member["effort"],
                          ui("서비스 꺼짐") if name not in enabled else None)
            return
        self.fill(1, ui("메인 AI"), who, model, owner.composer.effort.currentData() or effort)
        self.grid.addWidget(line(), 2, 0, 1, 5)
        mode = owner.session.access.mode(cfg, owner.session.cwd)
        helpers, policies = team.available(cfg, enabled, who), dict(POLICIES)
        for at, (role, title) in enumerate(team.HELPERS.items(), 3):
            services, policy = helpers.get(role, ((), None))
            choice = team.helper_choice(cfg, role)
            tag = policy and ui(policies[policy])
            if mode == "read" and policy and role not in team.READ_ONLY:
                self.grid.addWidget(label(ui(title), "medium"), at, 0, MIDDLE)
                self.grid.addWidget(label(ui("읽기 전용에서는 맡기지 않음"), "muted"), at, 1, 1, 4, MIDDLE)
                continue
            if len(services) > 1:
                self.open_role(at, ui(title), tag)
            else:
                self.fill(at, ui(title), services[0] if services else None, choice["model"], choice["effort"], tag)
        if helpers:
            side = label(ui("동시에 작업 · 켜짐") if team.parallel(cfg) else ui("동시에 작업 · 꺼짐"), "small")
            side.setContentsMargins(4, 0, 4, 0)
            self.body.addWidget(side)

    def open_role(self, at, title, policy):
        """Nobody holds this role yet. The main AI decides for each part."""
        self.grid.addWidget(label(title, "medium"), at, 0, MIDDLE)
        self.grid.addWidget(label(ui("자동 · 메인 AI가 선택"), "normal"), at, 1, 1, 3, MIDDLE)
        self.grid.addWidget(label(policy, "tag"), at, 4, Qt.AlignmentFlag.AlignRight | MIDDLE)

    def fill(self, at, title, provider, model, effort, policy=None):
        """One role per line. Without a helper the main AI keeps the work."""
        self.grid.addWidget(label(title, "medium"), at, 0, MIDDLE)
        if not provider:
            self.grid.addWidget(label(ui("메인 AI가 직접 처리"), "muted"), at, 1, 1, 4, MIDDLE)
            return
        self.grid.addWidget(service_label(provider), at, 1, MIDDLE)
        name = model_title(provider, self.owner.catalogs.get(provider, []), model).partition(" · ")[2] if model else ""
        for column, value in ((2, name), (3, effort and effort_label(effort))):
            self.grid.addWidget(label(value or ui("자동"), "normal" if value else "muted"), at, column, MIDDLE)
        if policy:
            self.grid.addWidget(label(policy, "tag"), at, 4, Qt.AlignmentFlag.AlignRight | MIDDLE)
