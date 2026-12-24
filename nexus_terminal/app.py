"""Command line and interactive Korean terminal."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, planner, providers, scratch, workspace
from .config import EFFORT_NAME, EFFORTS, MODEL_NAME, PROVIDERS, ROLES, STRATEGIES, ConfigError, ConfigStore, file_lock
from .planner import KINDS, LEVELS, STRATEGY_LABELS, Plan, PlanError
from .process import WINDOWS
from .providers import LABELS, CliMissing, Status, resolve_name
from .console import LiveInput, interactive_input
from .sessions import Journal, NAMES, workspace_lock
from .textutil import one_line, redact
from .workers import Pool, Redirect, key_for

OK, FAILED, USAGE, NO_SERVICE, UNRESOLVED, DECLINED, CANCELLED = 0, 1, 2, 3, 4, 5, 130
CATALOG_TTL = 600
UPDATE_EVERY = 24 * 3600

HELP = """그냥 하고 싶은 일을 입력하면 됩니다. 실행 전에 계획을 보여 주고 물어봅니다.

  /서비스            서비스 켜기/끄기와 로그인          (/services)
  /상태              연결 상태 확인                      (/status)
  /로그인 claude     공식 로그인 화면 열기               (/login)
  /전략 품질         자동·절약·빠름·균형·품질            (/strategy)
  /역할              코드·검토·문서·조사·질문 담당 고르기 (/role)
  /역할 코드=claude 검토=codex 문서=자동   한 번에 지정, '/역할 자동'으로 모두 해제
  /모델 claude opus high   모델·강도 고정, '/모델 claude 자동'으로 해제  (/model)
  /모델목록 codex    사용할 수 있는 모델                 (/models)
  /폴더 D:\\작업      작업 폴더 바꾸기                    (/project)
  /계획 요청 내용    실행하지 않고 계획만 보기           (/plan)
  /업데이트          공식 CLI를 지금 업데이트            (/update)
  /업데이트 자동     하루 한 번 자동 업데이트, '/업데이트 끄기'로 해제
  /다시              취소·실패한 작업을 이어서 실행      (/retry)
  /세션              이 폴더의 작업 목록                 (/sessions)
  /복구 [번호]       저장한 대화 열기 (생략 시 최근)     (/resume)
  /추가 내용         실행 중 현재 작업에 추가 요청       (/add)
  /열기 claude       공식 CLI를 직접 열기(권한 승인 등)  (/open)
  /새대화            이전 대화는 저장하고 새로 시작      (/new)
  /종료              끝내기                              (/exit)

여러 줄은 \"\"\" 로 시작해서 \"\"\" 로 끝내세요. 작업 중 취소는 Ctrl+C입니다."""

COMMANDS = {
    "세션": "sessions", "복구": "resume", "추가": "add",
    "서비스": "services", "메뉴": "services", "menu": "services", "상태": "status", "로그인": "login",
    "전략": "strategy", "모델": "model", "모델목록": "models", "폴더": "project", "계획": "plan",
    "다시": "retry", "열기": "open", "새대화": "new", "종료": "exit", "quit": "exit", "q": "exit",
    "업데이트": "update", "역할": "role", "roles": "role", "도움말": "help", "?": "help", "켜기": "enable", "끄기": "disable",
}
STRATEGY_NAMES = {**{s: s for s in STRATEGIES}, **{v: k for k, v in STRATEGY_LABELS.items()}}
KIND_NAMES = {**{k: k for k in KINDS}, **{v: k for k, v in KINDS.items()}}
LEVEL_NAMES = {**{k: k for k in LEVELS}, **{v: k for k, v in LEVELS.items()}}
AUTO = ("auto", "자동", "default", "기본")
OFF = ("off", "끄기", "꺼짐", "수동")
ROLE_NAMES = {**KIND_NAMES, "개발": "code", "구현": "code", "리뷰": "review", "리서치": "research", "답변": "question"}
ROLE_TITLES = {"code": "코드 작성·수정", "review": "검토", "docs": "문서", "research": "자료 조사", "question": "질문 답변"}


def parse_roles(text: str) -> dict[str, str | None]:
    """'코드=claude 검토=codex', 'code claude' or '자동' -> {role: service, None for automatic}."""
    words = re.sub(r"\s*=\s*", "=", text.replace(",", " ").strip()).split()
    if len(words) == 1 and words[0].lower() in AUTO:
        return dict.fromkeys(ROLES)
    if len(words) == 2 and "=" not in text:
        words = ["=".join(words)]
    out: dict[str, str | None] = {}
    for word in words:
        role, _, who = word.partition("=")
        names = ROLES if role.lower() in ("all", "전체", "모두") else (ROLE_NAMES.get(role.lower()),)
        service = resolve_name(who)
        if None in names or not (service or who.lower() in AUTO):
            raise ValueError(f"'{word}'을(를) 이해하지 못했습니다. 예: 코드=claude 검토=codex 문서=자동")
        out.update(dict.fromkeys(names, service))
    return out


def say(text: str = "") -> None:
    print(text, flush=True)


def warn(text: str) -> None:
    print(f"[주의] {text}", file=sys.stderr, flush=True)


def ask(prompt: str) -> str | None:
    """One answer, or None when input has ended."""
    try:
        return input(prompt).strip()
    except EOFError:
        say()
        return None


def yes(prompt: str) -> bool:
    while True:
        answer = ask(prompt)
        if answer is None:
            return False
        low = answer.lower()
        if low in ("y", "yes", "예", "네", "ㅇ", "ㅛ"):
            return True
        if low in ("", "n", "no", "아니오", "아니요", "ㄴ", "ㅜ"):
            return False
        say("y 또는 n으로 답해 주세요.")


class Session:
    def __init__(self, store: ConfigStore, project: str, timeout_minutes: float = 60):
        self.store = store
        self.cwd = project
        self.timeout = timeout_minutes * 60
        self.history: list[tuple[str, str]] = []
        self.pending: tuple[Plan, int, list[dict]] | None = None
        self.last_request = ""
        self.last_options: dict = {}
        self._warned: set[str] = set()
        self._catalogs: dict[str, tuple[float, list]] = {}
        self.pool = Pool()
        self.live_input = LiveInput()
        self._journal = None
        self.cancelled = None

    def notify(self, event: str, **data):
        """Optional structured events for a desktop client. The CLI needs no listener."""

    def progress(self, text):
        self.notify("progress", text=text)
        say(f"  · {text}")

    @property
    def journal(self) -> Journal:
        if self._journal is None:
            self._journal = Journal(self.store.path, self.cwd)
        return self._journal

    @property
    def workdir(self):
        return str(workspace.location(Path(self.cwd), self.journal.output))

    def new_output(self):
        try:
            return workspace.propose(), workspace.directory(Path(self.cwd))
        except (OSError, RuntimeError):
            raise ConfigError("선택한 폴더의 위치를 확인할 수 없습니다.") from None

    def close(self):
        self.pool.close()

    def reset(self, cwd=None):
        self.close()
        self.cwd = cwd or self.cwd
        self._journal = None
        self.history, self.pending = [], None
        self.last_request, self.last_options = "", {}
        self._catalogs.clear()

    def list_sessions(self, as_json=False):
        items = self.journal.sessions()
        if as_json:
            say(json.dumps(items, ensure_ascii=False))
            return
        if not items:
            say("이 작업 폴더에는 저장된 대화가 없습니다.")
        for item in items:
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(item["updated"]))
            say(f"  {item['id']}  {stamp}  {NAMES[item['state']]}  {item['role'] or ''}")

    def restore(self, sid="last"):
        candidate = Journal(self.store.path, self.cwd)
        history, pending, options = candidate.load(sid)
        self.reset()
        self._journal, self.history, self.pending, self.last_options = candidate, history, pending, options
        say(f"[복구] {candidate.sid} · {NAMES[candidate.state]} · 완료한 요청 {candidate.rounds}회")
        if pending:
            plan, i, results = pending
            self.last_request = plan.request
            say(f"  남은 단계 {i + 1}/{len(plan.stages)} · {plan.stages[i].role} · 완료 결과 {len(results)}개 보존")
            say("  요청 " + one_line(redact(plan.request), 180))
            if candidate.state == "uncertain":
                warn("전달 또는 완료 여부가 불분명합니다. 파일과 작업 상태를 먼저 확인하세요.")
            say("  아직 실행하지 않았습니다. /다시 로 이어가거나 /새대화 로 분리하세요.")
        elif history:
            self.last_request = history[-1][0]
            say("  마지막 답변 " + one_line(redact(history[-1][1]), 240))

    def add(self, text, sid=None):
        target, n, role = self.journal.enqueue(text, sid)
        say(f"[{target}] {role} 추가 요청 #{n} 저장. 실제 전달은 진행 중인 창에서 확인하세요.")

    # --- settings ---------------------------------------------------------
    def config(self) -> dict:
        data = self.store.load()
        self._warnings()
        return data

    def save(self, change) -> dict:
        data = self.store.update(change)
        self._warnings()
        return data

    def _warnings(self) -> None:
        for text in self.store.warnings:
            if text not in self._warned:
                self._warned.add(text)
                warn(text)

    def enabled(self, data: dict | None = None) -> list[str]:
        data = data or self.config()
        return [p for p in PROVIDERS if data["providers"][p]["enabled"] is True]

    def switch(self, names: list[str], on: bool) -> None:
        self.save(lambda d: [d["providers"][n].update(enabled=on) for n in names])
        for n in names:
            if not on:
                self.pool.close(n)
            say(f"{LABELS[n]}: {'켜짐' if on else '꺼짐 (조회하거나 요청을 보내지 않습니다)'}")

    # --- connection -------------------------------------------------------
    def statuses(self, data: dict, selected=None) -> list[Status]:
        """Only enabled services are contacted."""
        on = [p for p in self.enabled(data) if selected is None or p in selected]
        if not on:
            return []
        with ThreadPoolExecutor(len(on)) as pool:
            return list(pool.map(lambda p: providers.probe(p, self.cwd), on))

    def print_status(self, as_json: bool = False) -> None:
        data = self.config()
        found = {s.provider: s for s in self.statuses(data)}
        rows = [found.get(p) or Status(p, "off", "꺼짐 (조회하지 않음)") for p in PROVIDERS]
        if as_json:
            say(json.dumps({
                "strategy": data["strategy"], "updates": data["updates"],
                "roles": {r: data["roles"][r] or "auto" for r in ROLES},
                "project": self.cwd, "config": str(self.store.path),
                "providers": {s.provider: {"enabled": s.provider in found, "state": s.state, "detail": s.detail,
                                           "model": data["providers"][s.provider]["model"] or "auto",
                                           "effort": data["providers"][s.provider]["effort"] or "auto"}
                              for s in rows}}, ensure_ascii=False, indent=2))
            return
        for n, s in enumerate(rows, 1):
            pref = data["providers"][s.provider]
            fixed = "" if not (pref["model"] or pref["effort"]) else \
                f" / 고정: {pref['model'] or '자동 모델'} {pref['effort'] or '자동 강도'}"
            say(f"  {n}. {LABELS[s.provider]:<12} [{'켜짐' if s.provider in found else '꺼짐'}] "
                f"{s.detail if s.provider in found else '조회하지 않음'}{fixed}")
        chosen = [f"{KINDS[r]}={LABELS[data['roles'][r]]}" for r in ROLES if data["roles"][r]]
        if len(chosen) < len(ROLES):
            chosen.append("나머지 자동" if chosen else "자동")
        say(f"  전략: {STRATEGY_LABELS[data['strategy']]} / 역할: {', '.join(chosen)}"
            f" / CLI 업데이트: {'자동' if data['updates'] == 'auto' else '수동'} / 작업 폴더: {self.cwd}")

    def login(self, name: str) -> int:
        self.pool.close(name)
        self._catalogs.pop(name, None)
        if name not in self.enabled():
            warn(f"{LABELS[name]}이(가) 꺼져 있습니다. 먼저 켜 주세요: enable {name}")
            return USAGE
        say(f"{LABELS[name]} 공식 로그인 화면을 엽니다. 취소는 Ctrl+C입니다.")
        try:
            providers.login(name, self.cwd)
        except (CliMissing, OSError) as exc:
            warn(str(exc))
            return FAILED
        self._catalogs.pop(name, None)
        status = providers.probe(name, self.cwd)
        say(f"{LABELS[name]}: {status.detail}")
        return OK if status.ready else FAILED

    def open(self, name: str) -> int:
        self.pool.close(name)
        if name not in self.enabled():
            warn(f"{LABELS[name]}이(가) 꺼져 있습니다. 먼저 켜 주세요.")
            return USAGE
        say(f"{LABELS[name]} 공식 CLI를 엽니다. 끝내면 Nexus로 돌아옵니다.")
        try:
            return OK if providers.open_ui(name, self.cwd) == 0 else FAILED
        except (CliMissing, OSError) as exc:
            warn(str(exc))
            return FAILED

    def catalog(self, name: str) -> list:
        hit = self._catalogs.get(name)
        if hit and time.monotonic() - hit[0] < CATALOG_TTL:
            return hit[1]
        models = providers.catalog(name, self.cwd)
        if models:  # a failed lookup is not remembered
            self._catalogs[name] = (time.monotonic(), models)
        return models

    def print_models(self, names: list[str]) -> int:
        on = self.enabled()
        for name in names or on:
            if name not in on:
                warn(f"{LABELS[name]}이(가) 꺼져 있어 조회하지 않습니다.")
                return USAGE
            permitted = self.config()["providers"][name].get("allowed_models")
            models = [m for m in providers.permitted_models(name, self.catalog(name), permitted) if not m.hidden]
            say(f"{LABELS[name]}")
            for m in models:
                say(f"  {m.name:<30} {'/'.join(m.efforts) or '-':<30} {m.note}")
            if not models:
                say("  목록을 확인하지 못했습니다.")
        if not (names or on):
            say("켜진 서비스가 없습니다.")
        return OK

    def set_model(self, name: str, model: str | None, effort: str | None) -> int:
        if model and not MODEL_NAME.fullmatch(model):
            warn("모델 이름이 올바르지 않습니다.")
            return USAGE
        if effort and not EFFORT_NAME.fullmatch(effort):
            warn("추론 강도 이름을 확인하세요.")
            return USAGE
        if (model or effort) and name in self.enabled():
            try:
                permitted = self.config()["providers"][name].get("allowed_models")
                providers.pick_model(name, self.catalog(name), "balanced", "medium", model, effort, allowed=permitted)
            except ValueError as exc:
                warn(str(exc))
                return USAGE
        self.save(lambda d: d["providers"][name].update(model=model, effort=effort))
        say(f"{LABELS[name]}: 모델 {model or '자동'}, 강도 {effort or '자동'}")
        return OK

    def set_strategy(self, text: str) -> int:
        name = STRATEGY_NAMES.get(text.strip().lower())
        if not name:
            warn("전략은 자동, 절약, 빠름, 균형, 품질 중 하나입니다.")
            return USAGE
        self.save(lambda d: d.update(strategy=name))
        say(f"전략: {STRATEGY_LABELS[name]}")
        return OK

    def set_roles(self, choices: dict[str, str | None]) -> int:
        data = self.save(lambda d: d["roles"].update(choices))
        self.print_roles(data)
        on = self.enabled(data)
        for name in dict.fromkeys(p for p in choices.values() if p and p not in on):
            warn(f"{LABELS[name]}이(가) 꺼져 있습니다. 맡긴 역할을 실행하려면 켜 주세요: enable {name}")
        return OK

    def print_roles(self, data: dict | None = None) -> None:
        data = data or self.config()
        on = self.enabled(data)
        say("역할 담당")
        for n, role in enumerate(ROLES, 1):
            who = data["roles"][role]
            order = " → ".join(LABELS[p] for p in planner.PREFERENCE[role] if p in on)
            say(f"  {n}. {ROLE_TITLES[role]}: " + (f"{LABELS[who]} (직접 지정)" if who else
                                                  f"자동{f' ({order} 순)' if order else ''}"))

    # --- updates ----------------------------------------------------------
    def update(self, words: list[str]) -> int:
        """'auto'/'off' saves the choice; service names (or nothing = all enabled) update now."""
        if len(words) == 1 and words[0].lower() in AUTO + OFF:
            mode = "auto" if words[0].lower() in AUTO else "off"
            self.save(lambda d: d.update(updates=mode))
            say("공식 CLI 업데이트: " + ("자동 (대화형으로 시작할 때 하루 한 번)" if mode == "auto" else "꺼짐"))
            return OK
        names, on = [resolve_name(w) for w in words], self.enabled()
        if None in names:
            warn("예: update / update claude / update auto / update off")
            return USAGE
        off = [n for n in names if n not in on]
        if off or not on:
            warn(f"{LABELS[off[0]]}이(가) 꺼져 있습니다." if off else "켜진 서비스가 없습니다.")
            return USAGE
        return FAILED if set(self._update([n for n in names if n] or on)) & {"failed", "busy"} else OK

    def _update(self, names: list[str]) -> list[str]:
        """One updater at a time across every Nexus window."""
        states = []
        try:
            with file_lock(self.store.path.with_name(self.store.path.name + ".update-lock"), timeout=0):
                for name in dict.fromkeys(names):
                    self.pool.close(name)
                    say(f"{LABELS[name]} 업데이트 확인 중…")
                    state, message = providers.update(name, self.cwd)
                    states.append(state)
                    self._catalogs.pop(name, None)  # new versions may bring new models
                    say(f"{LABELS[name]}: {message}")
        except TimeoutError:
            say("다른 창에서 업데이트하고 있어 건너뜁니다.")
            states.append("busy")
        except OSError as exc:
            warn(f"업데이트를 확인하지 못했습니다: {exc.strerror or exc}")
            states.append("failed")
        return states

    def auto_update(self) -> None:
        """At most once a day, for enabled services only. A failure never blocks the session."""
        data = self.config()
        on = self.enabled(data)
        if data["updates"] != "auto" or not on:
            return
        stamp = self.store.path.with_name(self.store.path.name + ".update-check")
        try:
            if 0 <= time.time() - stamp.stat().st_mtime < UPDATE_EVERY:
                return
        except OSError:
            pass
        say("\n공식 CLI 업데이트를 확인합니다 (하루 한 번, 끄려면 /업데이트 끄기).")
        if "busy" in self._update(on):
            return  # look again next time instead of waiting a day
        try:
            stamp.write_bytes(b"")
            os.utime(stamp)
        except OSError:
            pass

    # --- plan -------------------------------------------------------------
    def plan(self, request: str, *, effort_providers=None, **options) -> Plan:
        data = self.config()
        on = self.enabled(data)
        if not on:
            raise PlanError("켜진 서비스가 없습니다. 예: enable claude")
        want = options.get("provider")
        if want and want not in on:
            raise PlanError(f"{LABELS[want]}이(가) 꺼져 있습니다. 먼저 켜 주세요: enable {want}")
        # The desktop can narrow automatic dispatch using its live model menu.
        # Never override a pinned role or skip the normal per-stage model checks.
        if not want and options.get("effort") and effort_providers is not None:
            on = [p for p in on if p in effort_providers]
            if not on:
                raise PlanError("이 추론 강도를 지원하는 모델이 없습니다. 강도를 다시 선택하세요.")
        options["strategy"] = options.get("strategy") or data["strategy"]
        # Compute participants locally first. Never look up a credential or
        # a model catalog for unrelated providers on the common path.
        dry_options = {k: v for k, v in options.items() if k not in ("model", "effort")}
        draft = planner.make_plan(request, on, lambda _: [], {}, roles=data["roles"], **dry_options)
        selected = {stage.provider for stage in draft.stages}
        # A manual model can trigger an extra quality review, even for easy work.
        if not want and any(s.kind in ("code", "docs") and
                            (options.get("effort") or data["providers"][s.provider]["model"]
                             or data["providers"][s.provider]["effort"]) for s in draft.stages):
            selected = set(on)
        found = self.statuses(data, selected)
        if not want and any(not s.ready for s in found):
            found.extend(self.statuses(data, set(on) - selected))
        ready = [s.provider for s in found if s.ready]
        out = [f"{LABELS[s.provider]} 제외: {s.detail}" for s in found if not s.ready]
        if not ready or (want and want not in ready):
            raise PlanError("지금 사용할 수 있는 서비스가 없습니다.\n  " + "\n  ".join(out))
        if options.get("model") and not want and len(on) > 1:
            raise PlanError("모델을 지정할 때는 서비스도 함께 지정하세요 (--provider).")
        plan = planner.make_plan(request, [p for p in on if p in ready], self.catalog,
                                 data["providers"], roles=data["roles"], **options)
        plan.notes[:0] = out
        if plan.writes and not providers.in_git(self.cwd):
            plan.notes.append("이 폴더는 Git 저장소가 아니어서 변경을 되돌리기 어렵습니다.")
        if self.history:
            plan.notes.append("같은 역할·모델·권한이면 공식 대화를 이어갑니다. 새 담당에는 최근 대화 요약을 전달합니다.")
        return plan

    def print_plan(self, plan: Plan) -> None:
        say()
        kinds = "+".join(KINDS[k] for k in plan.kind.split("+"))
        say(f"[계획] 유형: {kinds} / 난이도: {LEVELS[plan.difficulty]} / 전략: {STRATEGY_LABELS[plan.strategy]}")
        for n, s in enumerate(plan.stages, 1):
            access = "파일 수정 가능" if s.write else "읽기 전용"
            when = "" if not s.only_if_issues else \
                " (수정했을 때만)" if s.kind == "review" else " (검토에서 문제가 나올 때만)"
            say(f"  {n}. {s.role}: {LABELS[s.provider]}{' (직접 지정)' if s.assigned else ''} / 모델 {s.model or 'CLI 기본'} / 강도 {s.effort or 'CLI 기본'}"
                f" / {access}{', 웹 검색' if s.web else ''}{when}")
        say(f"  작업 폴더: {self.workdir}")
        for note in plan.notes:
            say(f"  참고: {note}")

    # --- run --------------------------------------------------------------
    def _save_job(self, state, *, route=None, consume=0):
        self.journal.save(state, self.history, self.pending, self.last_options, route=route, consume=consume)
        self.notify("checkpoint", sid=self.journal.sid, state=state, route=route)

    def _pause_job(self, uncertain):
        # Seal the route before writing the failure. A simultaneous add is either
        # visible in the pending plan or explicitly refused by the inbox.
        entries = self.journal.incoming(close=True)
        if entries and self.pending:
            plan, i, _ = self.pending
            planner.add_requests(plan, i, [text for _, text in entries])
            warn(f"미전달 추가 요청 {len(entries)}건을 이어갈 작업에 보관했습니다.")
        self._save_job("uncertain" if uncertain else "paused", consume=entries[-1][0] if entries else 0)

    def execute(self, plan: Plan, start: int = 0, results: list[dict] | None = None,
                *, confirm_unknown=False, new_output=None) -> int:
        if self.journal.state == "uncertain" and not confirm_unknown:
            warn("이전 실행 결과를 먼저 확인하세요. /다시 또는 /새대화 를 사용할 수 있습니다.")
            return DECLINED
        results = list(results or [])
        lock = workspace_lock(self.cwd)
        try:
            with file_lock(lock, timeout=0.3) if plan.writes else nullcontext(), self.journal.own(), ExitStack() as guards:
                journal = self.journal
                if new_output is not None:
                    if not plan.writes or not journal.can_choose or self.pending:
                        raise ConfigError("기존 대화의 작업 폴더는 바꿀 수 없습니다.")
                    journal.output = workspace.create(Path(self.cwd), *new_output)
                    # A previous read-only chat may have a worker bound to the parent.
                    self.pool.close()
                    journal.links.clear()
                if plan.writes:
                    journal.can_choose = False
                if journal.output:
                    target = workspace.check(Path(self.cwd), journal.output)
                    try:
                        guards.enter_context(workspace.pin(target.parent, journal.output["chat"]))
                        guards.enter_context(workspace.pin(target, journal.output["output"]))
                    except OSError:
                        raise ConfigError("결과물 폴더를 확인할 수 없어 실행을 중단했습니다.") from None
                    if plan.writes:
                        guards.enter_context(file_lock(workspace_lock(target), timeout=0.3))
                    self.progress(f"결과물 폴더 · {target}")
                self.pending = (plan, start, results)
                self._save_job("ready")
                say(f"[세션 {self.journal.sid}] 실행 중에는 추가할 내용을 입력하세요. 취소는 Ctrl+C입니다.")
                try:
                    code = self._execute(plan, start, results)
                except KeyboardInterrupt:
                    self.pool.close(force=True)
                    self._pause_job(self.journal.state == "running")
                    raise
                except ConfigError:
                    self.pool.close(force=True)
                    # A failed store must be reopened from its last durable checkpoint.
                    self.reset()
                    raise
                if code in (OK, UNRESOLVED):
                    primary = next((s for s in plan.stages if s.write and not s.only_if_issues), None)
                    if primary:
                        journal.last_writer = primary.kind
                    elif any(s.kind in ("research", "docs") for s in plan.stages):
                        journal.last_writer = ""
                    self.journal.rounds += 1
                    self._save_job("done" if code == OK else "issues")
                return code
        except TimeoutError:
            warn("다른 Nexus 터미널이 이 폴더에서 파일을 수정하는 중입니다. 끝난 뒤 다시 실행하세요.")
            return FAILED

    def _prompt(self, plan, i, results):
        stage = plan.stages[i]
        link = self.journal.links.get(key_for(stage, self.pool.full_access, self.pool.uses_native_review(stage)))
        history = self.history
        if link:
            # The CLI already has the prior messages. Send only intervening handoffs.
            gap = self.journal.rounds - link["round"]
            history = history[-gap:] if gap > 0 else []
            if stage.addition:
                return planner.build_prompt(replace(plan, request=stage.addition), i, [], [])
        return planner.build_prompt(plan, i, results, history, resumed=bool(link))

    def _take(self, plan, i, close):
        stage = plan.stages[i]
        for text in self.live_input.read(warn):
            try:
                self.journal.enqueue(text, self.journal.sid)
            except ConfigError as exc:
                warn(f"전송하지 않았습니다. {exc}")
        entries = self.journal.incoming(close)
        if not entries:
            return []
        pref = self.config()["providers"][stage.provider]
        if not pref["enabled"]:
            raise ConfigError("서비스가 꺼져 추가 요청을 보류했습니다.")
        if not providers.model_allowed(stage.provider, stage.model, pref.get("allowed_models")):
            raise ConfigError("모델의 사용 허용이 해제되어 추가 요청을 보류했습니다.")
        batch = [text for _, text in entries]
        numbers = [seq for seq, _ in entries]
        redirect = planner.add_requests(plan, i, batch)
        self.last_request = plan.request
        if redirect:
            self._save_job("ready", consume=entries[-1][0])
            self.notify("redirect", index=i, messages=batch, numbers=numbers)
            raise Redirect
        self._save_job("running", route=None if close else stage.role, consume=entries[-1][0])
        self.notify("accepted", index=i, messages=batch, numbers=numbers)
        return batch

    def _execute(self, plan: Plan, start: int, results: list[dict]) -> int:
        i = start
        while i < len(plan.stages):
            total = len(plan.stages)
            stage, label = plan.stages[i], LABELS[plan.stages[i].provider]
            self.pending = (plan, i, results)
            head = f"[{i + 1}/{total}] {stage.role} - {label}"
            if planner.skip_stage(plan, i, results):
                self.notify("skip", index=i, stage=stage)
                say(f"\n{head}: 검토를 통과해 건너뜁니다.")
                i += 1
                continue
            say(f"\n{head} / {stage.model or 'CLI 기본'} / {stage.effort or 'CLI 기본'}")
            started = time.monotonic()
            self.notify("stage", index=i, stage=stage, total=total)
            try:
                if self.cancelled and self.cancelled():
                    raise KeyboardInterrupt
                pref = self.config()["providers"][stage.provider]
                if not pref["enabled"]:
                    self.pool.close(stage.provider)
                    return self._stopped(plan, i, "서비스가 꺼져 있어 요청을 보내지 않았습니다", False)
                if not providers.model_allowed(stage.provider, stage.model, pref.get("allowed_models")):
                    self.pool.close(stage.provider)
                    return self._stopped(plan, i, "현재 허용 목록에 없는 모델이라 요청을 보내지 않았습니다.", False)
                actual = str(workspace.check(Path(self.cwd), self.journal.output))
                status = providers.probe(stage.provider, actual)
                if not status.ready:
                    self.pool.close(stage.provider)
                    return self._stopped(plan, i, status.detail, False)
                res = self.pool.run(
                    stage, actual, self.journal, status, self._prompt(plan, i, results),
                    progress=self.progress, timeout=self.timeout, cancelled=self.cancelled,
                    take=lambda close: self._take(plan, i, close),
                    checkpoint=lambda: self._save_job("running", route=stage.role))
                if res.ok and not providers.model_allowed(stage.provider, res.model, pref.get("allowed_models")):
                    self.pool.close(stage.provider)
                    res = replace(res, ok=False, kind="switched", text="",
                                  detail="허용한 모델로 실행됐는지 확인할 수 없어 중단했습니다.")
            except Redirect:
                say("  · 검토를 중단했습니다. 기존 작성자가 추가 요청을 반영한 뒤 변경 내용을 다시 검토합니다.")
                continue
            except KeyboardInterrupt:
                res = providers.Result(False, "cancel", started=self.journal.state == "running")
            self.notify("result", index=i, stage=stage, result=res, elapsed=time.monotonic() - started)
            if not res.ok:
                if res.text:
                    say("\n" + planner.show_verdict(res.text))
                reason = providers.ADVICE[res.kind] + (f"\n  내용: {res.detail}" if res.detail else "")
                unknown = res.started and (stage.write or res.kind in ("timeout", "cancel", "unfinished", "session"))
                code = self._stopped(plan, i, reason, unknown)
                return CANCELLED if res.kind == "cancel" else code
            say(f"\n{planner.show_verdict(res.text)}")
            if stage.kind == "review" and i + 1 < total and plan.stages[i + 1].only_if_issues:
                if res.denials or planner.verdict_of(res.text) not in ("PASS", "CHANGES"):
                    return self._stopped(plan, i, "검토 결과를 확정할 수 없어 자동 수정과 후속 단계를 멈췄습니다", False)
            used = f" / 실제 모델 {res.model}" if res.model else ""
            say(f"\n  완료: {int(time.monotonic() - started)}초{used}")
            if res.usage:
                names = {"input": "입력", "output": "출력", "cached": "캐시 읽기", "write": "캐시 쓰기"}
                say("  CLI 보고 토큰: " + " · ".join(f"{names[k]} {n:,}" for k, n in res.usage.items()))
                cache = providers.cache_stats(stage.provider, res.usage)
                if cache:
                    say(f"  캐시 읽기 {cache['cached']:,}/{cache['total']:,} ({cache['percent']:.2f}%)"
                        f" · 신규 입력 {cache['fresh']:,} (캐시 쓰기 포함)")
            if res.files:
                say(f"  바뀐 파일: {', '.join(res.files[:20])}{' 외' if len(res.files) > 20 else ''}")
            if res.denials:
                warn(f"권한이 차단된 작업이 있습니다: {', '.join(res.denials[:5])}\n"
                     f"  필요하면 open {stage.provider} 로 공식 CLI를 열어 직접 승인하세요.")
            results.append({"role": stage.role, "provider": stage.provider, "text": res.text, "files": res.files,
                            "denials": res.denials})
            if stage.role == planner.FINAL_CHECK and (res.denials or planner.verdict_of(res.text) != "PASS"):
                # Do not ask another writer to document a failed repair as finished.
                self.pending = None
                self.history = planner.remember(self.history, plan.request, planner.show_verdict(res.text))
                warn("최종 확인을 통과하지 못했습니다. 후속 작업을 중단했습니다. 남은 문제를 확인해 주세요.")
                return UNRESOLVED
            i += 1
            if i < total:
                self.pending = (plan, i, results)
                self._save_job("ready")
        self.pending = None
        if results:
            if any(r.get("denials") for r in results):
                warn("일부 도구 실행이 차단됐습니다. 검토 통과와 테스트 실행 여부는 별개입니다. "
                     "각 단계의 미확인 항목을 확인하세요.")
            left = planner.unresolved(results)
            self.history = planner.remember(self.history, plan.request,
                                            planner.show_verdict(left or results[-1]["text"]))
            if left:
                warn("작업은 끝났지만 최종 확인을 통과하지 못했습니다. 위 '최종 확인' 내용을 살펴본 뒤 "
                     "'남은 문제 고쳐줘'처럼 이어서 요청하세요.")
                return UNRESOLVED
        return OK

    def _stopped(self, plan: Plan, index: int, reason: str, uncertain: bool) -> int:
        stage = plan.stages[index]
        self._pause_job(uncertain)
        self.notify("stopped", index=index, reason=reason, uncertain=uncertain)
        print(f"\n[중단] {index + 1}/{len(plan.stages)} {stage.role} ({LABELS[stage.provider]}): {reason}",
              file=sys.stderr, flush=True)
        if uncertain and stage.write:
            warn("파일이 일부 바뀌었을 수 있습니다. 다시 실행하기 전에 확인하세요.")
        elif uncertain:
            warn("요청의 완료 여부가 불분명합니다. 다시 실행하기 전에 확인하세요.")
        print("  다른 서비스로 자동 전환하거나 재시도하지 않았습니다.", file=sys.stderr, flush=True)
        return FAILED


# --- interactive ----------------------------------------------------------

def read_request(prompt: str) -> str | None:
    """Read one request. A multi-line paste or a triple-quoted block stays one request."""
    line = input(prompt)
    if line.strip().startswith('"""'):
        body = line.strip()[3:]
        lines = [body] if body else []
        while not (lines and lines[-1].rstrip().endswith('"""')):
            try:
                lines.append(input("... "))
            except EOFError:
                return "\n".join(lines)
        lines[-1] = lines[-1].rstrip()[:-3]
        return "\n".join(lines).strip()
    lines = [line]
    if WINDOWS and sys.stdin.isatty():
        import msvcrt
        time.sleep(0.03)
        while msvcrt.kbhit():
            lines.append(input())
            time.sleep(0.03)
    return "\n".join(lines).strip()


class Terminal:
    def __init__(self, session: Session):
        self.s = session

    def services_menu(self) -> None:
        while True:
            say("\n사용할 서비스")
            self.s.print_status()
            answer = ask("번호=켜기/끄기, L번호=로그인, Enter=닫기 > ")
            if not answer:
                return
            for word in answer.replace(",", " ").split():
                login = word[0] in "lLㅣ" and word[1:].isdigit()
                number = word[1:] if login else word
                name = PROVIDERS[int(number) - 1] if number in ("1", "2", "3") else resolve_name(number)
                if not name:
                    say(f"알 수 없는 선택입니다: {word}")
                elif login:
                    self.s.login(name)
                else:
                    self.toggle(name)

    def toggle(self, name: str) -> None:
        on = name not in self.s.enabled()
        self.s.switch([name], on)
        if on and providers.probe(name, self.s.cwd).state == "login" and \
                yes(f"{LABELS[name]} 로그인이 필요합니다. 지금 로그인할까요? [y/N] "):
            self.s.login(name)

    def roles_menu(self) -> None:
        while True:
            say()
            self.s.print_roles()
            answer = ask("예: 코드=claude 검토=codex / 자동=모두 자동 / Enter=닫기 > ")
            if not answer:
                return
            try:
                self.s.save(lambda d, c=parse_roles(answer): d["roles"].update(c))
            except ValueError as exc:
                say(str(exc))

    def request(self, text: str, **options) -> None:
        if self.s.pending and self.s.journal.state in ("paused", "uncertain", "ready") and self.s.journal.rev:
            warn("아직 끝나지 않은 작업이 있습니다. /다시 로 이어가거나 /새대화 로 분리하세요.")
            return
        self.s.last_request = text
        working = None
        while True:
            self.s.last_options = options
            try:
                plan = self.s.plan(text, **options)
            except PlanError as exc:
                if working is None:  # keep the request so /다시 works after fixing the settings
                    self.s.pending = (Plan(text, "question", "easy", "auto", []), 0, [])
                    raise
                warn(f"{exc} 바꾸기 전 계획으로 돌아갑니다.")
                options, working = working, None
                continue
            working = options
            self.s.print_plan(plan)
            answer = ask("실행할까요? [y=실행 / e=바꾸기 / n=취소] ")
            low = (answer or "").lower()
            if low in ("y", "yes", "예", "네", "ㅛ"):
                self.after(self.s.execute(plan))
                return
            if low in ("e", "ㄷ", "바꾸기"):
                changed = self.edit(options)
                options = changed if changed is not None else options
            elif answer is None or low in ("n", "no", "아니오", "아니요", "취소", "ㅜ"):
                self.s.pending = (plan, 0, [])
                say("실행하지 않았습니다. 같은 요청은 /다시 로 이어갈 수 있습니다.")
                return
            else:
                say("y, e, n 중에서 골라 주세요.")

    def edit(self, options: dict) -> dict | None:
        say("바꿀 항목만 입력하세요. 예: 유형=코드 난이도=어려움 전략=품질 서비스=claude 모델=opus 강도=high\n"
            "역할 나누기: 코드=claude 검토=codex 문서=agy (이번 요청에만 적용)")
        out = dict(options)
        for word in (ask("변경 > ") or "").split():
            key, _, value = word.partition("=")
            if key.lower() in ROLE_NAMES:
                try:
                    out["assign"] = {**(out.get("assign") or {}), **parse_roles(word)}
                except ValueError as exc:
                    say(str(exc))
                    return None
                continue
            table = {"유형": ("kind", KIND_NAMES), "type": ("kind", KIND_NAMES),
                     "난이도": ("difficulty", LEVEL_NAMES), "difficulty": ("difficulty", LEVEL_NAMES),
                     "전략": ("strategy", STRATEGY_NAMES), "strategy": ("strategy", STRATEGY_NAMES),
                     "서비스": ("provider", providers.ALIASES), "provider": ("provider", providers.ALIASES),
                     "강도": ("effort", None), "effort": ("effort", None),
                     "모델": ("model", None), "model": ("model", None)}.get(key.lower())
            if not table:
                say(f"알 수 없는 항목입니다: {word}")
                return None
            name, choices = table
            if value.lower() in AUTO and name != "strategy":
                out.pop(name, None)
            elif name == "effort" and EFFORT_NAME.fullmatch(value.lower()):
                out[name] = value.lower()
            elif name == "model" and MODEL_NAME.fullmatch(value):
                out[name] = value
            elif choices and value.lower() in choices:
                out[name] = choices[value.lower()]
            else:
                say(f"사용할 수 없는 값입니다: {word}")
                return None
        return out

    def after(self, code: int) -> None:
        if code != OK and self.s.pending:
            say("이어서 실행하려면 /다시, 담당이나 모델을 바꾸려면 먼저 /역할, /서비스, /모델 을 사용하세요.")

    def retry(self) -> None:
        if not self.s.pending:
            say("이어서 할 작업이 없습니다.")
            return
        plan, index, results = self.s.pending
        uncertain = self.s.journal.state == "uncertain"
        if uncertain and not yes("이미 처리됐을 수 있습니다. 변경을 확인했고 이 단계 재실행을 허용할까요? [y/N] "):
            return
        if not results and (not plan.stages or not self.s.journal.rev or self.s.journal.state in ("done", "issues")):
            self.request(plan.request, **self.s.last_options)
            return
        # Current settings apply to the remaining stages; finished work is kept as it is.
        try:
            fresh = self.s.plan(plan.request, **self.s.last_options)
        except PlanError:
            fresh = None
        if fresh and [s.role for s in fresh.stages] == [s.role for s in plan.stages] and all(
                (a.write, a.web) == (b.write, b.web) for a, b in zip(fresh.stages, plan.stages)):
            fresh.stages[:index] = plan.stages[:index]
            plan = fresh
        else:
            say("바뀐 설정으로는 단계 구성이 달라져 처음 승인한 계획을 유지합니다.")
        self.s.print_plan(plan)
        if yes(f"{index + 1}단계 '{plan.stages[index].role}'부터 다시 실행할까요? [y/N] "):
            self.after(self.s.execute(plan, index, results, confirm_unknown=uncertain))

    def command(self, line: str) -> bool:
        """Run one slash command. False means exit."""
        word, _, rest = line[1:].partition(" ")
        name, rest = COMMANDS.get(word.lower(), word.lower()), rest.strip()
        args = rest.split()
        if name == "exit":
            return False
        if name == "help":
            say(HELP)
        elif name == "services":
            self.services_menu()
        elif name == "status":
            self.s.print_status()
        elif name in ("login", "open", "enable", "disable"):
            chosen = [resolve_name(a) for a in args]
            if not chosen or None in chosen:
                say(f"서비스를 적어 주세요: codex, claude, agy (예: /{word} claude)")
            elif name in ("enable", "disable"):
                self.s.switch([c for c in chosen if c], name == "enable")
            else:
                getattr(self.s, name)(chosen[0])
        elif name == "strategy":
            self.s.set_strategy(rest) if rest else say("예: /전략 자동 (자동·절약·빠름·균형·품질)")
        elif name == "role":
            try:
                self.s.set_roles(parse_roles(rest)) if rest else self.roles_menu()
            except ValueError as exc:
                say(str(exc))
        elif name == "update":
            self.s.update(args)
        elif name == "models":
            chosen = [resolve_name(a) for a in args]
            say("서비스 이름을 확인해 주세요.") if None in chosen else self.s.print_models([c for c in chosen if c])
        elif name == "model":
            who = resolve_name(args[0]) if args else None
            if not who or len(args) not in (2, 3):
                say("예: /모델 claude opus high  또는  /모델 claude 자동")
            else:
                values = [None if a.lower() in AUTO else a for a in args[1:]] + [None]
                self.s.set_model(who, values[0], values[1])
        elif name == "project":
            path = Path(rest.strip('"')).expanduser() if rest else None
            if path is None:
                say(f"작업 폴더: {self.s.cwd}")
            elif not path.is_dir():
                say(f"폴더를 찾을 수 없습니다: {path}")
            else:
                self.s.reset(str(path.resolve()))
                say(f"작업 폴더: {self.s.cwd} (대화 내용을 새로 시작합니다)")
        elif name == "plan":
            text = rest or self.s.last_request
            self.s.print_plan(self.s.plan(text)) if text else say("예: /계획 로그인 화면 만들어줘")
        elif name == "retry":
            self.retry()
        elif name == "sessions":
            self.s.list_sessions()
        elif name == "resume":
            self.s.restore(rest or "last")
        elif name == "add":
            self.s.add(rest, self.s.journal.sid)
        elif name == "new":
            self.s.reset()
            say("새 대화를 시작합니다. 이전 기록은 /세션 에서 열 수 있습니다.")
        else:
            say(f"모르는 명령입니다: /{word}. /도움말 을 확인하세요.")
        return True

    def loop(self) -> int:
        say(f"Nexus 터미널 {__version__} - 하고 싶은 일을 입력하세요. (/세션, /복구, /도움말, /종료)")
        interrupted = False
        first = True
        while True:
            try:
                if first:
                    first = False
                    if self.s.enabled():
                        self.s.print_status()
                    else:
                        say("처음이시군요. 사용할 서비스를 켜고 로그인해 주세요. 켜지 않은 서비스에는 아무것도 보내지 않습니다.")
                        self.services_menu()
                        say("새 모델은 자동으로 반영됩니다. 담당 지정은 /역할, CLI 자동 설치는 /업데이트 자동 으로 켤 수 있습니다.")
                    if sys.stdin.isatty():  # scripts must not install software by surprise
                        self.s.auto_update()
                partial = self.s.live_input.partial
                self.s.live_input.partial = ""
                if partial:
                    say("입력 중 작업이 끝났습니다. 계속 입력하면 새 요청이 됩니다.")
                line = partial + read_request("\nnexus> " + partial)
                interrupted = False
                if not line:
                    continue
                if line.startswith("/") and "\n" not in line:
                    if not self.command(line):
                        break
                else:
                    self.request(line)
            except EOFError:
                say()
                break
            except KeyboardInterrupt:
                if interrupted:
                    break
                interrupted = True
                say("\n취소했습니다. 한 번 더 Ctrl+C를 누르거나 /종료 로 끝낼 수 있습니다.")
            except (PlanError, ConfigError) as exc:
                warn(str(exc))
        say("안녕히 가세요.")
        return OK


# --- command line ---------------------------------------------------------

class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(USAGE, f"[오류] 명령을 확인해 주세요: {message}\n")


def _provider(text: str) -> str:
    name = resolve_name(text)
    if not name:
        raise argparse.ArgumentTypeError(f"알 수 없는 서비스 '{text}' (codex, claude, agy)")
    return name


def _pick(table: dict):
    def convert(text: str) -> str:
        if text.lower() not in table:
            raise argparse.ArgumentTypeError(f"'{text}' 값을 쓸 수 없습니다 ({', '.join(dict.fromkeys(table.values()))})")
        return table[text.lower()]
    return convert


def _roles(text: str) -> dict:
    try:
        return parse_roles(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _effort(text: str) -> str:
    if not EFFORT_NAME.fullmatch(text.lower()):
        raise argparse.ArgumentTypeError("추론 강도 이름을 확인하세요.")
    return text.lower()


def _minutes(text: str) -> float:
    value = float(text)
    if not 0 < value <= 1440:
        raise argparse.ArgumentTypeError("0보다 크고 1440 이하인 분 단위 값이어야 합니다")
    return value


def build_parser() -> argparse.ArgumentParser:
    def common(default):
        p = argparse.ArgumentParser(add_help=False)
        p.add_argument("--config", metavar="PATH", default=default, help="설정 파일 위치")
        p.add_argument("--project", metavar="DIR", default=default, help="작업 폴더 (기본: 현재 폴더)")
        p.add_argument("--timeout", metavar="MIN", type=_minutes, default=default, help="단계별 제한 시간(분, 기본 60)")
        return p

    top = Parser(prog="nexus-terminal", parents=[common(None)],
                 description="Codex, Claude, Antigravity를 골라 쓰는 한국어 터미널. 명령 없이 실행하면 대화형으로 시작합니다.")
    top.add_argument("--version", action="version", version=__version__)
    sub = top.add_subparsers(dest="command", metavar="명령", parser_class=Parser)
    shared = common(argparse.SUPPRESS)

    def add(name, text):
        return sub.add_parser(name, help=text, description=text, parents=[shared])

    add("status", "연결 상태 (꺼진 서비스는 조회하지 않음)").add_argument("--json", action="store_true")
    add("sessions", "이 프로젝트에 저장한 대화 목록").add_argument("--json", action="store_true")
    add("resume", "꺼내 보기만 합니다. 모델은 호출하지 않습니다.").add_argument("sid", nargs="?", default="last")
    p = add("add", "진행 중인 작업에 추가 요청 전달")
    p.add_argument("text")
    p.add_argument("--session", metavar="ID", help="진행 중인 대화 번호")
    p = add("retry", "저장한 단계부터 이어서 실행")
    p.add_argument("--session", metavar="ID", default="last")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--confirm-unknown", action="store_true", help="결과 불확실 시 상태를 직접 확인한 뒤에만 사용")
    for name, text in (("enable", "서비스 켜기"), ("disable", "서비스 끄기")):
        add(name, text).add_argument("providers", nargs="+", type=_provider, metavar="codex|claude|agy")
    for name, text in (("login", "공식 로그인 화면 열기"), ("open", "공식 CLI 직접 열기")):
        add(name, text).add_argument("provider", type=_provider, metavar="codex|claude|agy")
    add("models", "켜진 서비스의 모델 목록").add_argument("providers", nargs="*", type=_provider)
    add("strategy", "기본 전략 저장").add_argument("name", metavar="auto|economy|fast|balanced|quality")
    add("role", "역할별 담당 서비스 저장 (인수 없으면 보기)").add_argument(
        "choices", nargs="*", metavar="code=claude", help="code|review|docs|research|question = codex|claude|agy|auto")
    add("update", "공식 CLI 업데이트 또는 자동 업데이트 설정").add_argument(
        "words", nargs="*", metavar="codex|claude|agy|auto|off")
    p = add("model", "서비스별 모델 고정 또는 자동")
    p.add_argument("provider", type=_provider)
    p.add_argument("model", help="모델 이름 또는 auto")
    p.add_argument("--effort", type=_effort, help="모델별 지원 강도 (" + ", ".join(EFFORTS) + " 등)")
    for name, text in (("plan", "보내지 않고 계획만 보기"), ("run", "계획을 보여 주고 확인받은 뒤 실행")):
        p = add(name, text)
        p.add_argument("request")
        p.add_argument("--type", dest="kind", type=_pick(KIND_NAMES), help="question|research|docs|code|review")
        p.add_argument("--difficulty", type=_pick(LEVEL_NAMES), help="easy|normal|hard")
        p.add_argument("--strategy", type=_pick(STRATEGY_NAMES))
        p.add_argument("--provider", type=_provider, help="이 서비스만 사용")
        p.add_argument("--role", dest="assign", type=_roles, action="append", metavar="code=claude",
                       help="이번 요청의 역할 담당 (여러 번 가능)")
        p.add_argument("--model")
        p.add_argument("--effort", type=_effort, help="모델별 지원 강도 (" + ", ".join(EFFORTS) + " 등)")
        if name == "plan":
            p.add_argument("--json", action="store_true")
        else:
            p.add_argument("--session", metavar="ID", help="저장된 대화에 새 요청 보내기 (최근 대화는 last)")
            p.add_argument("--new-folder", action="store_true", help="첫 파일 작업을 대화 전용 결과물 폴더에서 실행")
            p.add_argument("--yes", action="store_true", help="이 요청의 계획만 승인 (서비스 권한은 건너뛰지 않음)")
    return top


def dispatch(args, session: Session) -> int:
    name = args.command
    if name is None:
        with interactive_input():
            return Terminal(session).loop()
    if name == "status":
        session.print_status(args.json)
    elif name == "sessions":
        session.list_sessions(args.json)
    elif name == "resume":
        session.restore(args.sid)
    elif name == "add":
        session.add(args.text, args.session)
    elif name == "retry":
        session.restore(args.session)
        if not session.pending:
            warn("이어갈 단계가 없습니다. run --session 으로 새 요청을 보내세요.")
            return USAGE
        if session.journal.state == "uncertain" and not args.confirm_unknown:
            warn("결과가 불분명합니다. 상태 확인 뒤 --confirm-unknown 을 사용하세요. 재실행하지 않았습니다.")
            return DECLINED
        plan, index, results = session.pending
        session.print_plan(plan)
        if not args.yes and not yes(f"{index + 1}단계부터 실행할까요? [y/N] "):
            return DECLINED
        return session.execute(plan, index, results, confirm_unknown=args.confirm_unknown)
    elif name in ("enable", "disable"):
        session.switch(list(dict.fromkeys(args.providers)), name == "enable")
    elif name in ("login", "open"):
        return getattr(session, name)(args.provider)
    elif name == "models":
        return session.print_models(args.providers)
    elif name == "strategy":
        return session.set_strategy(args.name)
    elif name == "update":
        return session.update(args.words)
    elif name == "role":
        if not args.choices:
            session.print_roles()
            return OK
        try:
            return session.set_roles(parse_roles(" ".join(args.choices)))
        except ValueError as exc:
            warn(str(exc))
            return USAGE
    elif name == "model":
        return session.set_model(args.provider, None if args.model.lower() in AUTO else args.model, args.effort)
    else:
        if args.model and not MODEL_NAME.fullmatch(args.model):
            warn("모델 이름이 올바르지 않습니다.")
            return USAGE
        if not session.enabled():
            warn("켜진 서비스가 없습니다. 예: enable claude")
            return NO_SERVICE
        if name == "run" and args.session:
            session.restore(args.session)
            if session.pending:
                warn("아직 끝나지 않은 단계가 있습니다. retry 로 이어가거나 새 대화를 시작하세요.")
                return DECLINED
        session.last_options = dict(kind=args.kind, difficulty=args.difficulty, strategy=args.strategy,
                                    provider=args.provider, model=args.model, effort=args.effort,
                                    assign={k: v for one in args.assign or [] for k, v in one.items()})
        try:
            plan = session.plan(args.request, **session.last_options)
        except PlanError as exc:
            warn(str(exc))
            return NO_SERVICE if "서비스가 없습니다" in str(exc) else USAGE
        if name == "plan" and args.json:
            say(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2))
            return OK
        session.print_plan(plan)
        if name == "run":
            new_output = None
            if args.new_folder:
                if not plan.writes or not session.journal.can_choose:
                    raise ConfigError("새 결과물 폴더는 대화의 첫 파일 작업에서만 선택할 수 있습니다.")
                new_output = session.new_output()
                say(f"  새 결과물 폴더: {Path(session.cwd) / new_output[0] / 'output'}")
            if not args.yes and not yes("실행할까요? [y/N] "):
                say("실행하지 않았습니다.")
                return DECLINED
            return session.execute(plan, new_output=new_output)
    return OK


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", **({} if stream.isatty() else {"encoding": "utf-8"}))
    args = build_parser().parse_args(argv)
    project = Path(args.project or os.getcwd()).expanduser()
    if not project.is_dir():
        warn(f"작업 폴더를 찾을 수 없습니다: {project}")
        return USAGE
    try:
        if args.command in (None, "run", "retry"):
            scratch.sweep()
        session = Session(ConfigStore(args.config), str(project.resolve()), args.timeout or 60)
        try:
            return dispatch(args, session)
        finally:
            session.close()
    except ConfigError as exc:
        warn(str(exc))
        return USAGE
    except KeyboardInterrupt:
        say("\n취소했습니다.")
        return CANCELLED
