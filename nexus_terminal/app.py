"""One conversation in one folder: saved state, a single live turn and safe recovery."""
from __future__ import annotations

import os
import time
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path

from . import outbox, planner, providers, team, workspace
from .config import PROVIDERS, ConfigError, ConfigStore, file_lock
from .lead import join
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


REQUEST = "[This request]"  # sets the new request apart from what goes out before it
# Antigravity takes a summary for its own shortened history. It would search its logs and folders for the rest first.
NEWCOMER = ("This is the start of your own conversation: your logs and folders hold nothing more of the summary above. "
            "Look at files only when the request needs them.")
PREPARED_CHANGED = "요청을 준비한 뒤 CLI 실행 파일이 바뀌었습니다. 서비스 연결을 다시 확인하세요."


def installed_cli(name: str) -> tuple:
    """Identify the program without launching it. An unknown program cannot reuse a catalog."""
    try:
        return providers.fingerprint(providers.command(name))
    except (providers.CliMissing, OSError):
        return ()


@dataclass(frozen=True)
class Catalog:
    when: float
    models: list
    fingerprint: tuple
    client_version: str = ""


@dataclass(frozen=True)
class PreparedClient:
    """Keep the CLI that supplied this plan's model list, even if a refresh replaces the shared catalog."""
    fingerprint: tuple
    version: str

    @classmethod
    def current(cls, name):
        stamp = installed_cli(name)
        return cls(stamp, providers.compatibility.checked_version(name, stamp))

    def changed(self, current):
        if self.fingerprint != getattr(current, "fingerprint", ()):
            return True
        version = getattr(current, "version", "")
        return bool(self.version and version and self.version != version)


@dataclass(frozen=True)
class FinishedInbox:
    """A finished turn whose last messages still need to be read. Older journals may lack its plan."""
    plan: Plan | None = None
    index: int = 0
    answer: str = ""
    earlier: tuple = ()


@dataclass
class SessionInput:
    """Both can exist while a new request waits for the lease of a chat with late input."""
    draft: Plan | None = None
    previous: FinishedInbox | None = None


@dataclass(eq=False)
class Attempt:
    """These belong to one execution only. A failed final read cannot affect the next attempt."""
    plan: Plan
    index: int
    results: list[dict]
    defer_inbox: bool = False
    client: PreparedClient | None = None


class Session:
    def __init__(self, store: ConfigStore, project: str, timeout_minutes: float = 60):
        self.store = store
        self.cwd = project
        self.timeout = timeout_minutes * 60
        self.history: list[tuple[str, str]] = []
        self.pending: tuple[Plan, int, list[dict]] | None = None
        self._input = SessionInput()
        self.last_request = ""
        self.last_options: dict = {}
        self._catalogs: dict[str, Catalog] = {}
        self.checking = None
        self.pool = Pool()
        self._journal = None
        self.cancelled = None

    def capture_request(self, plan: Plan):
        """A new request still belongs to the editor until the session takes it. A retry already belongs here."""
        self._input.draft = None if self.pending else plan

    @property
    def unclaimed(self) -> Plan | None:
        return self._input.draft

    @unclaimed.setter
    def unclaimed(self, plan: Plan | None):
        self._input.draft = plan

    @property
    def unclosed(self) -> FinishedInbox | None:
        return self._input.previous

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
        self._input = SessionInput()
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
        join(candidate.links, pending[0].spent if pending else ())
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
        current = installed_cli(name)
        version = providers.compatibility.checked_version(name, current)
        hit = self._catalogs.get(name)
        same = (isinstance(hit, Catalog) and current and current == hit.fingerprint
                and (not hit.client_version or hit.client_version == version))
        if same and time.monotonic() - hit.when < CATALOG_TTL:
            return hit.models
        models = providers.catalog(name, self.cwd)
        if (current != installed_cli(name)
                or (version and version != providers.compatibility.checked_version(name, current))):
            current, models = (), []  # The executable changed during the lookup. Neither list is reliable.
        elif same and not providers.reported(models):
            return hit.models  # The lookup failed. This very client has listed its models before.
        entry = Catalog(time.monotonic(), models, current, version)
        if models and current:
            self._catalogs[name] = entry
        else:
            self._catalogs.pop(name, None)
        self.notify("catalog", name=name, entry=entry)
        return models

    def close_clients(self, provider=None):
        self.pool.close(provider)

    def _update(self, names: list[str]) -> list[str]:
        """One updater at a time across every Nexus window."""
        states = []
        try:
            with file_lock(self.store.path.with_name(self.store.path.name + ".update-lock"), timeout=0):
                for name in names:
                    self.close_clients(name)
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
        if state == "done":
            self.settle_inbox()
        elif state in ("paused", "uncertain") and self.pending:
            # Also on a save retry: if the first drain failed, the retry prompt must already include late input.
            # Journal.save consumes recovered_seq in the same transaction as the updated plan.
            plan, i, _ = self.pending
            self.take_over(plan, i, self.journal.incoming(close=True))
        self.journal.save(state, self.history, self.pending, self.last_options, route=route, consume=consume)
        self.notify("checkpoint", sid=self.journal.sid, state=state, route=route)

    def _pause_job(self, uncertain):
        self._save_job("uncertain" if uncertain else "paused")

    def take_over(self, plan, i, entries):
        """Move waiting messages into the request, once, even if storing that has to be repeated."""
        new = [(seq, text) for seq, text in entries if seq > self.journal.recovered_seq]
        texts = [text for _, text in new]
        if texts:
            planner.add_requests(plan, i, texts, turn=self.journal.rounds + 1)
            self.journal.recovered_seq = entries[-1][0]
        return texts

    def settle_inbox(self):
        """Messages that came too late for a finished task go to whoever works next, before any newer request."""
        previous = self.unclosed
        if not previous:
            return
        plan, i = previous.plan, previous.index
        journal = self.journal
        entries = journal.incoming(close=True)
        texts = [text for seq, text in entries if seq > journal.recovered_seq]
        if texts:
            rows = []
            if plan:  # they keep their numbers among the words of that task
                planner.add_requests(plan, i, texts, turn=journal.rounds)
                rows = plan.stages[i].owed[-len(texts):]
                # The next client receives the originals. Clients joining later read the short record.
                self.history = planner.remember_turn(self.history[:-1], plan, previous.answer, previous.earlier)
            else:
                for text in texts:
                    outbox.add(rows, outbox.MESSAGE, text)
            journal.leave(rows)
            journal.recovered_seq = entries[-1][0]
            self.came_late(texts)
        self._input.previous = None

    def came_late(self, texts):
        """Hook: these messages belong to the record of the task that has just ended."""

    def collect_due(self, stage):
        """What earlier tasks left behind goes out before the request, oldest first."""
        self.settle_inbox()
        known = {row["id"] for row in stage.owed}
        due = outbox.due(self.journal.links.get(self.pool.link_key(stage), {}), self.journal.unread)
        stage.owed[:0], self.journal.unread = [row for row in due if row["id"] not in known], []

    def ready_failed(self, error):
        """Storing the request failed, so nothing was sent. Returns a code if the task could be ended after all."""

    def hold(self, error):
        """The state could not be stored. Returns a code if that worked out after all."""
        self.drop()  # it must be opened again from its last durable checkpoint

    def writer_guard(self):
        return writing(self.cwd)

    @contextmanager
    def workplace(self, exclusive):
        """Nobody can exchange the chat's output folder while a client works in it."""
        output = self.journal.output
        with ExitStack() as guards:
            if output:
                target = workspace.check(Path(self.cwd), output)
                try:
                    guards.enter_context(workspace.pin(target.parent, output["chat"]))
                    guards.enter_context(workspace.pin(target, output["output"]))
                except OSError:
                    raise ConfigError("결과물 폴더를 확인할 수 없어 실행을 중단했습니다.") from None
                if exclusive:
                    guards.enter_context(file_lock(workspace_lock(target), timeout=0.3))
                self.progress(f"결과물 폴더 · {target}")
            yield

    def execute(self, plan: Plan, start: int = 0, results: list[dict] | None = None, *, confirm_unknown=False,
                client: PreparedClient | None = None) -> int:
        self.capture_request(plan)
        return self.with_writer(plan, lambda: self._run_plan(plan, start, results, client, confirm_unknown))

    def with_writer(self, plan, run):
        """Keep the writer from the first change to the previous task through the end of the new one."""
        try:
            exclusive = plan.writes or self.pool.full_access
            with self.writer_guard() if exclusive else nullcontext():
                return run()
        except TimeoutError:
            return FAILED

    def _run_plan(self, plan, start, results, client, confirm_unknown):
        if plan.waiting or self.journal.state == "uncertain" and not confirm_unknown:
            return DECLINED
        attempt = Attempt(plan, start, list(results or []), client=client)
        with self.journal.own(), self.workplace(plan.writes or self.pool.full_access):
            journal = self.journal
            retry = self.pending is not None
            if not retry and journal.rev and not self.unclosed:
                self._input.previous = FinishedInbox()
            self.pending = (plan, start, attempt.results)
            self.unclaimed = None
            try:
                self.collect_due(plan.stages[start])
                # The user may retry before a failed pause has been saved at all.
                if retry and self.take_over(plan, start, journal.incoming(close=True)):
                    self.last_request = plan.request
                self._save_job("ready")
            except ConfigError as error:
                code = self.ready_failed(error)
                if code is None:
                    raise
                return code
            try:
                code = self._execute(attempt)
            except KeyboardInterrupt:
                self.pool.close(force=True)
                self._pause_job(self.journal.state == "running")
                raise
            except ConfigError as error:
                self.pool.close(force=True)
                code = self.hold(error)
                if code is None:
                    raise
            if code == OK:
                self.journal.rounds += 1
                self._save_job("done")
            return code

    def compact(self, stage, client: PreparedClient | None = None, *, focus="", on_sent=None) -> tuple[providers.Result, str]:
        """The client shortens its own conversation. That is no turn: an open task, the exchanges so far and what
        somebody still has to hear stay as they are. Returns the result, and why nothing was shortened."""
        with self.journal.own(), self.workplace(False):
            folder, status, reason = self._ready(stage, client)
            if reason is not None:
                return providers.Result(False, "missing", detail=reason), reason or providers.ADVICE["missing"]
            res = self.pool.run(stage, folder, self.journal, status, planner.COMPACT, progress=self.progress, timeout=self.timeout,
                                cancelled=self.cancelled, take=lambda close: [], checkpoint=lambda: None, compact_focus=focus)
            if res.started and on_sent:
                on_sent()  # A later failure to save cannot undo delivery.
            self._keep_links()
        if res.ok:
            return res, res.text.strip()  # a client that can't do it may just say so
        return res, res.detail if res.kind in ("session", "unfinished") and res.detail else self._reason(res)

    def _keep_links(self):
        """Store what the clients know about their conversations. The chat itself has not changed."""
        self.journal.save(self.journal.state, self.history, self.pending, self.last_options)

    def _prompt(self, plan, i, results, *, since=None):
        """The user's own words. A client that already holds the conversation needs nothing else."""
        rounds = self.journal.rounds
        earlier, owed = outbox.split(plan.stages[i].owed)
        owed = team.reopened(owed)
        if self.continues(plan, i):
            # The client already has the request. Only what it never received is new.
            messages = planner.unheard(plan, rounds + 1, owed, since=since)
            return "\n\n".join(filter(None, (CONTINUE, outbox.unread(earlier), outbox.again(messages))))
        link = self.journal.links.get(self.pool.link_key(plan.stages[i]), {})
        gap = rounds - link.get("round", 0)
        # What it missed in its own turns is older than the turns it was not part of.
        old = [row for row in earlier if outbox.holds(link, row)]
        recap = self.recap(gap, earlier, stage=plan.stages[i]) if gap > 0 else ""
        parts = (outbox.unread(old), recap, outbox.unread([row for row in earlier if row not in old]),
                 NEWCOMER if recap and plan.stages[i].provider == "agy" and not link.get("id") else "")
        before = "".join(f"{part}\n\n" for part in parts if part)
        return (f"{before}{REQUEST}\n" if before else "") + self.restated(plan) + self.reported(owed)

    def continues(self, plan, i):
        """Whether this client's own conversation already holds the request."""
        return self.journal.links.get(self.pool.link_key(plan.stages[i]), {}).get("round", 0) > self.journal.rounds

    def restated(self, plan):
        """The request as a client reads it that knows nothing of it. It includes every message added later."""
        return plan.request

    @staticmethod
    def reported(owed):
        """Reports from an earlier attempt are no part of the request, so they follow it."""
        late = outbox.words([row for row in owed if row["kind"] == outbox.REPORT])
        return f"\n\n{late}" if late else ""

    def recap(self, gap, held=(), *, stage=None):
        """The last turns, for a client that was not part of them. ``held``: entries that go out in full beside this."""
        return team.recap(self.history[-gap:])

    def _take(self, attempt: Attempt, close):
        plan, i = attempt.plan, attempt.index
        stage = plan.stages[i]
        try:
            entries = self.journal.incoming(close)
        except ConfigError:
            if not close:
                raise
            attempt.defer_inbox = True
            return []
        if not entries:
            return []
        pref = self.config()["providers"][stage.provider]
        if not pref["enabled"]:
            raise ConfigError("서비스가 꺼져 추가 요청을 보류했습니다.")
        if not providers.model_allowed(stage.provider, stage.model, pref.get("allowed_models")):
            raise ConfigError("모델의 사용 허용이 해제되어 추가 요청을 보류했습니다.")
        batch = self.take_over(plan, i, entries)
        self.last_request = plan.request
        self._save_job("running", route=None if close else stage.role, consume=entries[-1][0])
        if batch:
            self.notify("accepted", index=i, messages=batch, numbers=[seq for seq, _ in entries[-len(batch):]])
        return batch

    def _probe(self, name, folder):
        """Use a completed check from this draft once. Never wait for an early check."""
        checking, self.checking = self.checking, None
        if checking and checking[0] == name:
            _, when, cwd, job = checking
            if cwd == folder and time.monotonic() - when <= 60 and job.done() and not job.cancelled() and not job.exception():
                status = job.result()
                if status and status.fingerprint and status.fingerprint == installed_cli(name):
                    return status
        return providers.probe(name, folder)

    def _ready(self, stage, client):
        """Where the client works, its state, and why it may not start now. None if it may."""
        pref = self.config()["providers"][stage.provider]
        folder = status = reason = None
        if not pref["enabled"]:
            reason = "서비스가 꺼져 있어 요청을 보내지 않았습니다"
        elif not providers.model_allowed(stage.provider, stage.model, pref.get("allowed_models")):
            reason = "현재 허용 목록에 없는 모델이라 요청을 보내지 않았습니다."
        else:
            folder = str(workspace.check(Path(self.cwd), self.journal.output))
            status = self._probe(stage.provider, folder)
            if not status.ready:
                reason = status.detail
            elif client and client.changed(status):
                reason = PREPARED_CHANGED
        if reason is not None:
            self.pool.close(stage.provider)
        return folder, status, reason

    def consult(self, attempt, folder, status):
        """Only a desktop meeting can dispatch to more than one client."""
        raise ConfigError(PREPARED_CHANGED)

    def _execute(self, attempt: Attempt) -> int:
        """Run the turn's only step. Nothing is retried or moved to another service."""
        plan, i = attempt.plan, attempt.index
        stage = plan.stages[i]
        started = time.monotonic()
        self.notify("stage", index=i, stage=stage, total=len(plan.stages), attempt=attempt)
        try:
            if self.cancelled and self.cancelled():
                raise KeyboardInterrupt
            allowed = self.config()["providers"][stage.provider].get("allowed_models")
            actual, status, reason = self._ready(stage, attempt.client)
            if reason is not None:
                return self._stopped(plan, i, reason, False)
            if plan.meeting is not None:
                problem = self.consult(attempt, actual, status)
                if problem:
                    return self._stopped(plan, i, problem, False)
                # A discussion can outlast permission changes and even a CLI upgrade.
                actual, status, reason = self._ready(stage, attempt.client)
                if reason is not None:
                    return self._stopped(plan, i, reason, False)
            res = self.pool.run(
                stage, actual, self.journal, status, lambda: self._prompt(plan, i, attempt.results),
                progress=self.progress, timeout=self.timeout, cancelled=self.cancelled,
                take=lambda close: self._take(attempt, close),
                context=lambda rows: planner.unheard(plan, self.journal.rounds + 1, rows),
                checkpoint=lambda: self._save_job("running", route=stage.role))
            # A reported spelling is valid only for the exact Claude ID allowed at dispatch.
            reported = res.model
            if (stage.provider == "claude" and stage.model and reported
                    and providers.reported_as(stage.model, reported)):
                reported = stage.model
            if res.ok and not providers.model_allowed(stage.provider, reported, allowed):
                self.pool.close(stage.provider)
                res = replace(res, ok=False, kind="switched", text="",
                              detail="허용한 모델로 실행됐는지 확인할 수 없어 중단했습니다.")
        except KeyboardInterrupt:
            res = providers.Result(False, "cancel", started=self.journal.state == "running")
        return self._finish_attempt(attempt, res, time.monotonic() - started)

    def _finish_attempt(self, attempt: Attempt, res: providers.Result, elapsed: float) -> int:
        """Publish the result once, before handling any failure to store the turn."""
        plan, i = attempt.plan, attempt.index
        stage = plan.stages[i]
        if res.error and self.cancelled and self.cancelled():
            res = replace(res, kind="cancel", detail="", error=None)  # the user ended it, whatever else went wrong
        self.notify("result", index=i, stage=stage, result=res, elapsed=elapsed, attempt=attempt)
        if res.error:
            raise res.error  # its own words say why, and ``hold`` keeps the task
        if not res.ok:
            unknown = res.started and (stage.write or planner.uses_full(stage, self.pool.full_access)
                                       or res.kind in ("timeout", "cancel", "unfinished", "session"))
            code = self._stopped(plan, i, self._reason(res), unknown)
            return CANCELLED if res.kind == "cancel" else code
        earlier = self.earlier_answers(plan) if res.earlier else ()
        self.pending = None
        answer = "\n\n".join(filter(None, (*res.earlier, res.text))) or self.last_words()
        if attempt.defer_inbox:
            self._input.previous = FinishedInbox(plan, i, answer, earlier)
        self.history = planner.remember_turn(self.history, plan, answer, earlier)
        return OK

    def earlier_answers(self, plan):
        """A desktop transcript can also tell where an answer came before a correction."""
        return ()

    @staticmethod
    def _reason(res):
        return providers.ADVICE[res.kind] + (f"\n  내용: {res.detail}" if res.detail else "")

    def _stopped(self, plan: Plan, index: int, reason: str, uncertain: bool) -> int:
        self._pause_job(uncertain)
        self.notify("stopped", index=index, reason=reason, uncertain=uncertain)
        return FAILED
