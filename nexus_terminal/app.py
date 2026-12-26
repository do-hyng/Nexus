"""One conversation in one folder: saved state, a single live turn and safe recovery."""
from __future__ import annotations

import os
import time
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from pathlib import Path

from . import planner, providers, team, workspace
from .config import PROVIDERS, ConfigError, ConfigStore, file_lock
from .planner import Plan
from .sessions import Journal, workspace_lock, writing
from .workers import Pool

OK, FAILED, DECLINED, CANCELLED = 0, 1, 5, 130
CATALOG_TTL = 600
UPDATE_EVERY = 24 * 3600
STOPPED_TURN = "[Nexus] The user stopped this request. Do not resume it unless they ask for it."
# Chats saved before 0.2.5 hold the first one.
STOPPED_TURNS = ("[Nexus] 사용자가 중단한 요청입니다. 명시적으로 요청하기 전에는 재개하지 마세요.", STOPPED_TURN)
# On a retry the client gets only this, so it has to say which language to answer in.
CONTINUE = ("Continue the interrupted task. Check the current state first and do not repeat what is already done. "
            "Answer in the language the user has been writing in.")


class Session:
    def __init__(self, store: ConfigStore, project: str, timeout_minutes: float = 60):
        self.store = store
        self.cwd = project
        self.timeout = timeout_minutes * 60
        self.history: list[tuple[str, str]] = []
        self.pending: tuple[Plan, int, list[dict]] | None = None
        self.last_request = ""
        self.last_options: dict = {}
        self._catalogs: dict[str, tuple[float, list]] = {}
        self.pool = Pool()
        self._journal = None
        self.cancelled = None

    def notify(self, event: str, **data):
        """Structured events for the window. A session without one needs no listener."""

    def last_words(self):
        """What the AI said during a turn that ended without an answer."""
        return ""

    def progress(self, text):
        self.notify("progress", text=text)

    @property
    def journal(self) -> Journal:
        if self._journal is None:
            self._journal = Journal(self.store.path, self.cwd)
        return self._journal

    @property
    def workdir(self):
        return str(workspace.location(Path(self.cwd), self.journal.output))

    def close(self):
        self.pool.close()

    def reset(self, cwd=None):
        self.close()
        self.cwd = cwd or self.cwd
        self._journal = None
        self.history, self.pending = [], None
        self.last_request, self.last_options = "", {}
        self._catalogs.clear()

    def drop(self):
        """Let go of a chat whose record failed."""
        self.reset()

    def restore(self, sid="last"):
        """Open a saved conversation. Nothing runs until the user asks."""
        candidate = Journal(self.store.path, self.cwd)
        history, pending, options = candidate.load(sid)
        self.reset()
        self._journal, self.history, self.pending, self.last_options = candidate, history, pending, options
        if pending:
            self.last_request = pending[0].request
        elif history:
            self.last_request = history[-1][0]

    # --- settings and services --------------------------------------------
    def config(self) -> dict:
        return self.store.load()

    def enabled(self, data: dict | None = None) -> list[str]:
        data = data or self.config()
        return [p for p in PROVIDERS if data["providers"][p]["enabled"] is True]

    def catalog(self, name: str) -> list:
        hit = self._catalogs.get(name)
        if hit and time.monotonic() - hit[0] < CATALOG_TTL:
            return hit[1]
        models = providers.catalog(name, self.cwd)
        if models:  # a failed lookup is not remembered
            self._catalogs[name] = (time.monotonic(), models)
        return models

    def _update(self, names: list[str]) -> list[str]:
        """One updater at a time across every Nexus window."""
        states = []
        try:
            with file_lock(self.store.path.with_name(self.store.path.name + ".update-lock"), timeout=0):
                for name in names:
                    self.pool.close(name)
                    states.append(providers.update(name, self.cwd)[0])
                    self._catalogs.pop(name, None)  # new versions may bring new models
        except TimeoutError:
            states.append("busy")
        except OSError:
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
        if "busy" in self._update(on):
            return  # look again next time instead of waiting a day
        try:
            stamp.write_bytes(b"")
            os.utime(stamp)
        except OSError:
            pass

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
            planner.add_requests(plan, i, [text for _, text in entries], unsent=True)
        self._save_job("uncertain" if uncertain else "paused", consume=entries[-1][0] if entries else 0)

    def writer_guard(self):
        return writing(self.cwd)

    def execute(self, plan: Plan, start: int = 0, results: list[dict] | None = None, *, confirm_unknown=False) -> int:
        if plan.waiting or self.journal.state == "uncertain" and not confirm_unknown:
            return DECLINED
        results = list(results or [])
        try:
            exclusive = plan.writes or self.pool.full_access
            with self.writer_guard() if exclusive else nullcontext(), self.journal.own(), ExitStack() as guards:
                journal = self.journal
                if journal.output:
                    target = workspace.check(Path(self.cwd), journal.output)
                    try:
                        guards.enter_context(workspace.pin(target.parent, journal.output["chat"]))
                        guards.enter_context(workspace.pin(target, journal.output["output"]))
                    except OSError:
                        raise ConfigError("결과물 폴더를 확인할 수 없어 실행을 중단했습니다.") from None
                    if exclusive:
                        guards.enter_context(file_lock(workspace_lock(target), timeout=0.3))
                    self.progress(f"결과물 폴더 · {target}")
                self.pending = (plan, start, results)
                self._save_job("ready")
                try:
                    code = self._execute(plan, start, results)
                except KeyboardInterrupt:
                    self.pool.close(force=True)
                    self._pause_job(self.journal.state == "running")
                    raise
                except ConfigError:
                    self.pool.close(force=True)
                    # A failed store must be reopened from its last durable checkpoint.
                    self.drop()
                    raise
                if code == OK:
                    self.journal.rounds += 1
                    self._save_job("done")
                return code
        except TimeoutError:
            return FAILED

    def _prompt(self, plan, i, results):
        """The user's own words. A client that already holds the conversation needs nothing else."""
        link = self.journal.links.get(self.pool.link_key(plan.stages[i]))
        rounds = self.journal.rounds
        if link and link["round"] > rounds:
            # The client already has the request. Only messages it never received are new.
            return "\n\n".join(filter(None, (CONTINUE, plan.stages[i].addition)))
        gap = rounds - link["round"] if link else rounds
        return (self.recap(gap) if gap > 0 else "") + plan.request

    def recap(self, gap):
        """The last turns, for a client that was not part of them."""
        return team.recap(self.history[-gap:])

    def _take(self, plan, i, close):
        stage = plan.stages[i]
        entries = self.journal.incoming(close)
        if not entries:
            return []
        pref = self.config()["providers"][stage.provider]
        if not pref["enabled"]:
            raise ConfigError("서비스가 꺼져 추가 요청을 보류했습니다.")
        if not providers.model_allowed(stage.provider, stage.model, pref.get("allowed_models")):
            raise ConfigError("모델의 사용 허용이 해제되어 추가 요청을 보류했습니다.")
        batch = [text for _, text in entries]
        planner.add_requests(plan, i, batch, unsent=True)  # until the client confirms them
        self.last_request = plan.request
        self._save_job("running", route=None if close else stage.role, consume=entries[-1][0])
        self.notify("accepted", index=i, messages=batch, numbers=[seq for seq, _ in entries])
        return batch

    def _execute(self, plan: Plan, i: int, results: list[dict]) -> int:
        """Run the turn's only step. Nothing is retried or moved to another service."""
        stage = plan.stages[i]
        started = time.monotonic()
        self.notify("stage", index=i, stage=stage, total=len(plan.stages))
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
                stage, actual, self.journal, status, lambda: self._prompt(plan, i, results),
                progress=self.progress, timeout=self.timeout, cancelled=self.cancelled,
                take=lambda close: self._take(plan, i, close),
                checkpoint=lambda: self._save_job("running", route=stage.role))
            if res.ok and not providers.model_allowed(stage.provider, res.model, pref.get("allowed_models")):
                self.pool.close(stage.provider)
                res = replace(res, ok=False, kind="switched", text="",
                              detail="허용한 모델로 실행됐는지 확인할 수 없어 중단했습니다.")
        except KeyboardInterrupt:
            res = providers.Result(False, "cancel", started=self.journal.state == "running")
        self.notify("result", index=i, stage=stage, result=res, elapsed=time.monotonic() - started)
        if not res.ok:
            reason = providers.ADVICE[res.kind] + (f"\n  내용: {res.detail}" if res.detail else "")
            unknown = res.started and (stage.write or planner.uses_full(stage, self.pool.full_access)
                                       or res.kind in ("timeout", "cancel", "unfinished", "session"))
            code = self._stopped(plan, i, reason, unknown)
            return CANCELLED if res.kind == "cancel" else code
        self.pending = None
        self.history = planner.remember_turn(self.history, plan, res.text or self.last_words())
        return OK

    def _stopped(self, plan: Plan, index: int, reason: str, uncertain: bool) -> int:
        self._pause_job(uncertain)
        self.notify("stopped", index=index, reason=reason, uncertain=uncertain)
        return FAILED
