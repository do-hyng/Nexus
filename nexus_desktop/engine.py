"""Serial work lane, short background lookups, and private desktop history."""
from __future__ import annotations

import copy
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot, Qt

from nexus_terminal import app, planner, providers
from nexus_terminal.config import ConfigError, ConfigStore, PROVIDERS
from nexus_terminal.sessions import Journal, seal, unseal
from nexus_terminal.textutil import clean, one_line, redact
from nexus_terminal.workers import key_for
from .library import SidebarState
from .locales import CATALOGS, DEFAULT, Strings
from .locales.interface import ui
from .locales.notifications import notice
from .outputs import Capture, Ineligible, reported_path
from . import exports

DEFAULTS = {
    "folder": "", "restore": False, "history": True, "remember_folder": True,
    "theme": "light", "send_key": "enter", "timeout": 60, "show_activity": True,
    "font_size": 15, "recent": [], "language": DEFAULT,
    "export_mode": "ask", "ask_read":True,"ask_write":True,"ask_command":True,"ask_network":True,
}
CHOICES = {"theme": ("system", "dark", "light"), "send_key": ("enter", "ctrl")}
CHOICES.update(export_mode=("ask","trusted","block"))
CHOICES["language"] = ("auto", *CATALOGS)


def strings(data):
    return Strings(preferences(data)["language"])


def permission_switches(config):
    # A native reviewer can decide before Nexus sees an approval request.
    # With any category disabled, keep the host in charge of extra access.
    stored = config.get("desktop", {})
    return tuple(isinstance(stored, dict) and stored.get("ask_" + key, True) is True
                 for key in exports.PROMPTS)


def session_access(config, folder, access):
    return access.mode(config, folder), permission_switches(config)


def preferences(data):
    opts = copy.deepcopy(DEFAULTS)
    entry = data.get("desktop")
    if isinstance(entry, dict):
        # Carry forward a previously explicit choice, never a separate override.
        legacy = entry.get("permission_language")
        if "language" not in entry and isinstance(legacy, str) and legacy in CATALOGS:
            opts["language"] = legacy
        for k, v in entry.items():
            if k not in opts or type(v) is not type(opts[k]):
                continue
            if k in CHOICES and v not in CHOICES[k]:
                continue
            if k == "timeout" and not 1 <= v <= 1440 or k == "font_size" and not 13 <= v <= 21:
                continue
            if k == "recent":
                v = [path for path in v if isinstance(path, str) and path and "\0" not in path][:7]
            if k == "folder" and "\0" in v:
                continue
            opts[k] = v
    return opts


def edit_preferences(config, **changes):
    if not isinstance(config.get("desktop"), dict):
        config["desktop"] = {}
    if "language" in changes:
        config["desktop"].pop("permission_language", None)
    config["desktop"].update(changes)


def starting_folder(data, explicit=None):
    if explicit:
        folder = Path(explicit).expanduser()
        if not folder.is_dir():
            raise ConfigError("작업 폴더가 없습니다. 경로를 확인하세요.")
        return str(folder.resolve())
    preferred = preferences(data)["folder"]
    if preferred and Path(preferred).is_dir():
        return str(Path(preferred).resolve())
    raise ConfigError("사용할 작업 폴더를 선택하세요.")


def save_folder(config, folder):
    pref = preferences(config)
    recent = [folder, *(d for d in pref["recent"] if os.path.normcase(d) != os.path.normcase(folder))]
    edit_preferences(config, recent=recent[:7], **({"folder": folder} if pref["remember_folder"] else {}))


def ui_error(error):
    if isinstance(error, (planner.PlanError, ConfigError, providers.CliMissing, ValueError)):
        msg = str(error)
    else:
        msg = f"{type(error).__name__} · {error}"
    return notice(redact(msg)[:1800])


def display_verdict(text):
    return planner.show_verdict(text, passed=ui("판정: 통과"), changes=ui("판정: 수정 필요"))


STOPPED_TURN = "[Nexus] 사용자가 중단한 요청입니다. 명시적으로 요청하기 전에는 재개하지 마세요."


def turn_record(stage, result, elapsed):
    return {"role": stage.role, "provider": stage.provider, "model": result.model or stage.model,
            "effort": stage.effort, "usage": dict(result.usage), "files": list(result.files),
            "denials": list(result.denials), "elapsed": round(elapsed, 2),
            "text": display_verdict(clean(result.text)), "ok": result.ok}


class Archive:
    """Extra encrypted transcripts use a separate table. CLI checkpoints stay authoritative."""
    def __init__(self, store_path, folder):
        self.journal = Journal(store_path, folder)

    @staticmethod
    def exists(db):
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desktop_turns'").fetchone())

    @staticmethod
    def record(journal, row):
        with journal.connect(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_turns (
                 sid TEXT NOT NULL, round INTEGER NOT NULL, body BLOB NOT NULL,
                 PRIMARY KEY(sid,round))""")
            db.execute("INSERT OR REPLACE INTO desktop_turns VALUES(?,?,?)",
                       (journal.sid, journal.rounds, seal(row)))

    @staticmethod
    def record_copy(journal, revision, text, saved):
        """Keep local chat actions out of worker prompts and native turn counters."""
        with journal.connect(True) as db:
            if not Archive.exists(db):
                return
            args = (journal.sid, journal.rounds, revision)
            row = db.execute("""SELECT t.body FROM desktop_turns t JOIN sessions s ON t.sid=s.id
                                WHERE t.sid=? AND t.round=? AND s.rev=?""", args).fetchone()
            if not row:
                return
            turn = unseal(row[0])
            turn.setdefault("copies", []).append([text, saved])
            db.execute("UPDATE desktop_turns SET body=? WHERE sid=? AND round=?",
                       (seal(turn), journal.sid, journal.rounds))

    def list(self):
        return self.index()[0]

    def index(self):
        sessions = self.journal.sessions()
        if not self.journal.db.exists():
            return [], SidebarState()
        with self.journal.connect() as db:
            has_history = self.exists(db)
            state = SidebarState.load(db, self.journal.scope)
            for row in sessions:
                sid = row["id"]
                if state.threads.get(sid, {}).get("title"):
                    continue
                label = ""
                try:
                    first = db.execute("SELECT body FROM desktop_turns WHERE sid=? ORDER BY round LIMIT 1",
                                       (sid,)).fetchone() if has_history else None
                    if first:
                        label = unseal(first[0]).get("request", "")
                    if not label:
                        data = unseal(db.execute("SELECT data FROM sessions WHERE id=?", (sid,)).fetchone()[0])
                        if data.get("history"):
                            label = data["history"][0][0]
                        elif data.get("job"):
                            label = data["job"]["plan"]["request"]
                except (ConfigError, KeyError, TypeError, AttributeError, IndexError):
                    label = "기록을 확인할 수 없는 대화"
                row["title"] = one_line(redact(str(label or "이름 없는 대화")), 100)
        return state.decorate(sessions), state

    @staticmethod
    def read(session):
        journal = session.journal
        turns = {}
        missing = False
        try:
            with journal.connect() as db:
                if Archive.exists(db):
                    for row in db.execute("""SELECT round,body FROM desktop_turns WHERE sid=? AND round<=?
                                          ORDER BY round DESC LIMIT 100""", (journal.sid, journal.rounds)):
                        body = unseal(row[1])
                        if isinstance(body, dict) and isinstance(body.get("answers"), list):
                            turns[row[0]] = body
        except ConfigError:
            missing = True
        start = journal.rounds - len(session.history) + 1
        for index, (q, a) in enumerate(session.history, start):
            if index not in turns:
                turns[index] = ({"request": q, "answers": [], "stopped": True} if a == STOPPED_TURN else
                                {"request": q, "answers": [{"role": "저장된 요약", "text": a}]})
        missing |= len(turns) < journal.rounds
        if session.pending:
            plan, _, results = session.pending
            turns[journal.rounds + 1] = {"request": plan.request,
                                          "answers": [{**r, "text": display_verdict(r["text"])} for r in results]}
        return [turns[n] for n in sorted(turns)], missing


class DesktopInput:
    """All additions enter through Journal.enqueue, never stdin or a shell."""
    def read(self, warn):
        return ()


class Ticket:
    def __init__(self, request, repeat_key=None):
        self.request = request
        self.repeat_key = repeat_key
        self.event = threading.Event()
        self.approved = False

    def finish(self, approved=False):
        self.approved = approved is True
        self.event.set()


class DesktopSession(app.Session):
    def __init__(self, store, folder, emit):
        super().__init__(store, folder)
        self.send_event = emit
        self.live_input = DesktopInput()
        self.cancel = threading.Event()
        self.cancelled = self.cancel.is_set
        self.pool.on_message = self.public_message
        self.pool.on_activity = lambda provider, action: self.send_event(
            "activity", {"provider": provider, "action": action})
        self._clear_outputs()

    def reset(self, cwd=None):
        super().reset(cwd)
        self._clear_outputs()

    def _clear_outputs(self):
        self.access = exports.SessionAccess(self.journal.scope)
        self.pool.approval = self.pool.validate_access = None
        self.pool.full_access = self.pool.native_review = False
        self.manual_stop = False
        self.updates = []
        self.original_request = ""
        self.chat_events = []
        self.chat_model = None
        self.chat_effort = None
        self.capture = []
        self.preserve = False
        self.tracker = None
        self.export_to = ""
        self.export_files = []
        self.created_this_run = set()
        self.export_disabled = False
        self.suggested_place = ""
        self.stopped_place = ""
        self.confirm_export = False

    def confirm(self, request):
        def allowed():
            cfg=self.config()
            mode, switches = session_access(cfg, self.cwd, self.access)
            enabled = dict(zip(exports.PROMPTS, switches))
            return (mode in exports.PROMPT_MODES and request.categories
                    and all(enabled.get(p) for p in request.categories))
        if not allowed():
            self.send_event("progress",{"text":"설정에 따라 추가 권한을 거부했습니다."})
            return False
        worker = self.pool.hot.get(request.provider)
        identity = self.journal.accounts.get(request.provider)
        repeat_key = None
        if (request.repeat_id and not request.for_turn and worker and worker.remote and identity
                and self.journal.sid):
            repeat_key = (self.journal.sid, request.provider, identity, worker.remote, worker.key,
                          worker.cwd, request.repeat_id)
        ticket = Ticket(request, repeat_key)
        self.send_event("permission", ticket)
        while not ticket.event.wait(.1):
            if self.cancel.is_set():
                return False
        return ticket.approved and not self.cancel.is_set() and allowed()

    def _delivery_note(self, *, brief=False):
        if self.export_to:
            if brief:
                return ("[Nexus 저장 처리] 외부 조회·쓰기 금지. 현재 폴더에 완성하고 상대 경로를 알린다. "
                        "앱이 승인 후 복사한다.")
            return ("[Nexus 저장 처리] 외부 폴더에 저장하는 단계는 사용자의 승인에 따라 Nexus 앱이 직접 수행한다. "
                    "파일은 현재 작업 폴더 안에서 완성하고 결과 파일의 상대 경로를 알린다. "
                    "바탕화면이나 외부 경로를 조회하거나 그곳에 직접 쓰려 하지 않는다. "
                    "검토는 프로젝트 안에서 결과물과 사용 흐름을 확인한다. "
                    "외부 복사는 앱의 후속 단계이므로 완료나 검토 실패로 간주하지 않는다.")
        if self.export_disabled:
            return "[Nexus 파일 권한] 외부 폴더에 저장하지 않는다. 작업 폴더에서만 결과를 만든다."
        return ""

    def _prompt(self, plan, i, results):
        text=super()._prompt(plan,i,results)
        brief = plan.stages[i].role == planner.FOLLOW_UP and plan.stages[i].write and not results
        if self.journal.output and brief:
            text = "임시 파일·캡처·브라우저 프로필은 NEXUS_WORKER_TEMP 안에만 둔다. 상위 경로 생성 금지.\n" + text
        elif self.journal.output and plan.stages[i].write:
            text = ("[Nexus 임시 파일] 검증용 스크립트·캡처·브라우저 프로필은 NEXUS_WORKER_TEMP 환경 변수가 "
                    "있으면 그 경로 아래에만 둔다. 상위 경로를 임의로 만들지 않는다. 요청한 결과물은 현재 폴더에 둔다.\n"
                    + text)
        if self.pool.full_access and plan.stages[i].write and not self.export_to and not self.export_disabled:
            text=text.replace("프로젝트 폴더 안의 파일만 수정할 수 있다. 요청과 무관한 파일은 건드리지 않는다.",
                              "사용자가 지정한 외부 위치도 작업할 수 있다. 요청과 무관한 파일은 건드리지 않는다.",1)
        elif (self.pool.approval and plan.stages[i].write and plan.stages[i].provider in ("claude","codex")
              and not self.export_to and not self.export_disabled):
            text=text.replace("프로젝트 폴더 안의 파일만 수정할 수 있다.",
                              "프로젝트 폴더 안에서 작업한다. 사용자가 직접 지정한 외부 파일을 수정해야 한다면 "
                              "공식 도구의 승인 절차를 먼저 거친다. 승인 없이 외부 파일을 수정하지 않는다.",1)
        note=self._delivery_note(brief=brief)
        return (note+"\n\n"+text) if note else text

    def _take(self, plan, i, close):
        messages=super()._take(plan,i,close)
        note=self._delivery_note()
        return [*messages[:-1],messages[-1]+"\n"+note] if note and messages else messages

    def public_message(self, provider, text):
        """Mirror public prose to the GUI only. Never put previews into handoffs or usage."""
        if self.cancel.is_set() or not self.pending or len(self.updates) >= 24:
            return
        plan, index, _ = self.pending
        if provider != plan.stages[index].provider or len(text) > 6000:
            return
        text = redact(text).strip()
        if not text or "NEXUS_VERDICT:" in text.upper() or text in self.updates:
            return
        self.updates.append(text)
        self.chat_events.append((len(self.capture), provider, text))
        self.send_event("message", {"provider": provider, "text": text})

    def settle_messages(self, keep=()):
        # An empty provider identifies the user's own follow-up. Keep its
        # position independently of any previews merged into the final text.
        self.chat_events = [row for row in self.chat_events
                            if row[0] < len(self.capture) or not row[1] or row[2] in keep]
        self.updates = []

    def _stopped(self, plan, index, reason, uncertain):
        if not self.manual_stop or not self.cancel.is_set():
            return super()._stopped(plan, index, reason, uncertain)
        self.end_turn(plan, index)
        return app.CANCELLED

    def finish_paused(self):
        """Let older interrupted chats take a new message without retrying a step."""
        if not self.pending:
            raise ConfigError("이어갈 단계가 없습니다.")
        plan, index, results = self.pending
        with self.journal.own():
            self.preserve = preferences(self.config())["history"]
            self.original_request, self.chat_events = plan.request, []
            self.capture = [{**r, "text": display_verdict(r["text"])} for r in results]
            self.end_turn(plan, index)

    def end_turn(self, plan, index):
        """Finish a user-stopped turn under the existing session lease, with no retry job."""
        journal = self.journal
        # Close before draining. A racing enqueue must either be accounted for or fail.
        waiting = journal.incoming(close=True)
        step = plan.stages[index]
        self.pool.close(step.provider, force=True)
        # A restored job may have run with a different permission mode.
        for full, native in ((False, False), (True, False), (False, True)):
            journal.links.pop(key_for(step, full, native), None)
        # Remember the role that was actually working, never the interrupted
        # command or its permissions. A new turn still needs a new user message.
        author = next((s for s in reversed(plan.stages[:index + 1])
                       if s.write and s.kind in ("code", "docs")), None)
        if author:
            journal.last_writer = author.kind
        # Only a location the user named can be offered again. Don't carry
        # forward an arbitrary path, one-off grant, or an excluded destination.
        place = exports.requested(plan.request) if author and self.export_to else ""
        self.stopped_place = place if place and exports.places().get(place) == self.export_to else ""
        self.export_to = ""
        self.history = planner.remember(self.history, plan.request, STOPPED_TURN)
        self.last_request = plan.request
        self.chat_events.extend((len(self.capture), "", text) for seq, text in waiting
                                if seq > journal.recovered_seq)
        self.pending = None
        self.last_options = {}
        journal.rounds += 1
        self._save_job("paused", consume=waiting[-1][0] if waiting else 0)
        self.send_event("ended", {"sid": journal.sid})

    def notify(self, event, **data):
        if event == "redirect":
            self.settle_messages()
        if event in ("accepted", "redirect"):
            self.chat_events.extend((len(self.capture), "", text) for text in data["messages"])
        if event in ("accepted","redirect") and not self.export_disabled:
            for message in data.get("messages",[]):
                if dest := exports.requested(message):
                    self.export_to=exports.places().get(dest,"")
                elif exports.cancelled(message):
                    self.export_to=""
        if event == "stage":
            self.updates = []
            self.tracker = None
            if data["stage"].write:
                try:
                    self.tracker = Capture(self.journal, self.cwd, created_this_run=self.created_this_run)
                except (ConfigError, Ineligible, OSError, ValueError, RuntimeError):
                    self.send_event("warning", {"text": "생성 파일을 추적할 수 없어 이번 단계의 파일은 자동 선택하지 않습니다."})
        if event == "result":
            data["answer"] = turn_record(data["stage"], data["result"], data["elapsed"])
            if self.updates and (data["result"].ok or self.manual_stop and self.cancel.is_set()):
                final = " ".join(redact(data["answer"]["text"]).split())
                data["updates"] = [s for s in self.updates if " ".join(s.split()) not in final]
            self.settle_messages(data.get("updates", ()))
            if self.tracker:
                try:
                    self.export_files.extend(self.tracker.finish(data["answer"]) or [])
                    self.created_this_run.update(self.tracker.created)
                except (ConfigError, Ineligible, OSError, RuntimeError, ValueError, TypeError, KeyError):
                    self.send_event("warning", {"text": "파일 생성 기록을 저장하지 못했습니다. 파일은 보호됩니다."})
                finally:
                    self.tracker = None
            if data["result"].ok:
                self.capture.append(data["answer"])
        ended = event == "checkpoint" and data["state"] == "paused" and self.pending is None
        if event == "checkpoint" and (data["state"] in ("done", "issues") or ended) and self.preserve:
            try:
                Archive.record(self.journal, {"request": self.original_request, "answers": self.capture,
                                              "events": self.chat_events, "stopped": ended,
                                              "stopped_place": self.stopped_place if ended else "",
                                              "chat_model": self.chat_model,
                                              "chat_effort": self.chat_effort,
                                              "output_root": Path(self.workdir).relative_to(self.cwd).as_posix(),
                                              "outputs_version": 1})
            except ConfigError:
                self.send_event("warning", {"text": "전체 기록을 저장하지 못했습니다. 복구용 세션은 저장됐습니다."})
        self.send_event(event, data)

    def prepare(self, text, options):
        self.suggested_place = ""
        data = self.config()
        plan = self.plan(text, previous=self.journal.last_writer, **options)
        if (plan.stages[0].role == planner.FOLLOW_UP and not self.pending
                and preferences(data)["export_mode"] != "block"):
            if self.journal.state == "paused":
                self.suggested_place = self.stopped_place
            elif planner.remake(text):
                self.suggested_place = exports.previous_place(self.journal, self.history, data)
        return plan

    def run_locations(self, plan, layout, destination, *, retry=False):
        """Resolve app-only options without creating files or authorizing a copy."""
        if not plan.writes:
            return {}
        result = {}
        if self.journal.can_choose and not retry:
            path = Path(self.cwd)
            direct = ("참고 파일 경로\n" in plan.request or "Attached file paths\n" in plan.request or
                      any(hint in plan.request.casefold() for hint in
                          ("기존 프로젝트", "기존 파일", "현재 프로젝트", "이 프로젝트", "이 저장소",
                           "이 코드", "in this repo", "in this project", "existing project",
                           "existing file", "current project")) or
                      any((path / name).exists() for name in
                          (".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod",
                           "pom.xml", "index.html")))
            if layout == "new" or layout is None and not direct:
                result["new_output"] = self.new_output()

        cfg = self.config()
        mode = preferences(cfg)["export_mode"]
        if destination == "" or mode == "block" or exports.cancelled(plan.request):
            return {**result, "local_only": True}
        if destination is None:
            label = exports.requested(plan.request)
            if not label and not retry and self.suggested_place:
                label = self.suggested_place
                # A previous destination is a suggestion, even in a trusted folder.
                result["confirm_export"] = True
            if not label:
                return result
            destination = exports.places().get(label)
            if not destination:
                raise ConfigError("요청한 저장 위치를 찾지 못했습니다. 요청 옵션에서 저장 폴더를 선택하세요.")
        if Path(destination) == Path(self.cwd):
            return {**result, "local_only": True}
        if mode == "trusted" and not exports.trusted(cfg, self.journal.scope, destination):
            plan.notes.append("허용한 저장 위치가 아니어서 작업 폴더에만 저장합니다.")
            return {**result, "local_only": True}
        result["destination"] = destination
        return result

    def execute_gui(self, plan, options, retry=False, confirmed=False, destination="", approved_mode="ask",
                    new_output=None, local_only=False, confirm_export=False):
        cfg=self.config()
        prefs = preferences(cfg)
        access = self.access
        mode, switches = session_access(cfg, self.cwd, access)
        if plan.writes and (mode!=approved_mode or mode=="read"):
            raise ConfigError("현재 권한으로 변경 작업을 실행할 수 없습니다. 설정 → 권한을 확인하세요.")
        self.pool.approval = self.confirm if mode in exports.PROMPT_MODES else None
        self.pool.native_review = mode == "ask" and all(switches)
        self.pool.full_access = mode == "full" and plan.writes
        self.pool.validate_access = lambda: self.access is access and session_access(
            self.config(), self.cwd, access) == (mode, switches)
        self.export_disabled = prefs["export_mode"]=="block" or local_only
        self.confirm_export = confirm_export
        self.export_to = destination if plan.writes and not self.export_disabled else ""
        self.export_files = []
        self.created_this_run.clear()
        self.timeout = prefs["timeout"] * 60
        self.preserve = prefs["history"]
        self.last_options = dict(options)
        self.last_request = plan.request
        self.original_request, self.chat_events = plan.request, []
        if retry:
            if not self.pending:
                raise ConfigError("이어갈 단계가 없습니다.")
            _, index, results = self.pending
        else:
            if self.pending:
                raise ConfigError("이어갈 단계가 있습니다. 먼저 이어서 실행하거나 새 대화를 열어 주세요.")
            index, results = 0, []
        self.capture = [{**r, "text": display_verdict(r["text"])} for r in results]
        if retry:
            for r in results:
                for name in r.get("files", []):
                    try:
                        self.export_files.append(reported_path(Path(self.cwd), Path(self.workdir), name))
                    except (Ineligible, ValueError):
                        continue
        outcome = self.execute(plan, index, results, confirm_unknown=confirmed, new_output=new_output)
        if confirm_export and not self.export_files:
            # An answer without a changed file is not a request to copy old work.
            self.export_to = ""
        return outcome

    def open_saved(self, sid):
        self.restore(sid)
        turns, missing = Archive.read(self)
        self.stopped_place = ""
        if not self.pending and turns and self.journal.state == "paused" and turns[-1].get("stopped"):
            self.stopped_place = turns[-1].get("stopped_place", "")
        # Earlier desktop builds lost the role on Stop. A recorded output
        # folder proves this chat had a writer. Recover only its role from a
        # saved user request, never permissions or a command from a reply.
        if not self.pending and self.journal.output and not self.journal.last_writer:
            root = Path(self.workdir).relative_to(self.cwd).as_posix()
            for turn in reversed(turns[-4:]):
                if turn.get("output_root") != root:
                    break
                if turn.get("stopped") is True and "stopped_place" not in turn:
                    kinds, _ = planner.classify(turn.get("request", ""))
                    if "code" in kinds:
                        self.journal.last_writer = "code"
                    break
                if any(a.get("role") != "답변" for a in turn["answers"]):
                    break
        return turns, missing

    def maintain(self, who):
        if who == "auto":
            self.auto_update()
            return None
        if who not in self.enabled():
            raise ConfigError("사용할 서비스를 먼저 켜 주세요.")
        self.pool.close(who)
        self._catalogs.pop(who, None)
        from nexus_terminal.config import file_lock
        try:
            with file_lock(self.store.path.with_name(self.store.path.name + ".update-lock"), 0):
                return providers.update(who, self.cwd)
        except TimeoutError:
            raise ConfigError("다른 창에서 업데이트를 진행 중입니다.") from None


class Dispatch(QObject):
    """Keep all mutable CLI state on one worker. Only queued signals reach Qt widgets."""
    event = Signal(str, object)
    completed = Signal(int, object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.lane = ThreadPoolExecutor(1, thread_name_prefix="nexus-runner")
        self.info = ThreadPoolExecutor(4, thread_name_prefix="nexus-info")
        self.callbacks = {}
        self.counter = 0
        self.closed = False
        self.completed.connect(self.deliver, Qt.ConnectionType.QueuedConnection)

    def submit(self, action, done, info=False):
        if self.closed:
            return
        self.counter += 1
        job = self.counter
        self.callbacks[job] = done

        def run():
            result = error = None
            try:
                result = action()
            except KeyboardInterrupt:
                error = ui("작업을 취소했습니다.")
            except Exception as exc:
                error = ui_error(exc)
            if not self.closed:
                try:
                    self.completed.emit(job, result, error)
                except RuntimeError:
                    pass

        (self.info if info else self.lane).submit(run)

    @Slot(int, object, object)
    def deliver(self, job, result, error):
        callback = self.callbacks.pop(job, None)
        if callback and not self.closed:
            callback(result, error)

    def shutdown(self, close_session=None):
        self.closed = True
        self.callbacks.clear()
        self.info.shutdown(wait=False, cancel_futures=True)
        if close_session:
            self.lane.submit(close_session)
        self.lane.shutdown(wait=False, cancel_futures=not close_session)


def available_models(name, folder, store_path):
    if not ConfigStore(store_path).load()["providers"][name]["enabled"]:
        return None
    stat = providers.probe(name, folder)
    models = providers.catalog(name, folder) if stat.ready and ConfigStore(store_path).load()["providers"][name]["enabled"] else []
    return stat, models, time.monotonic()


def model_options(name, models):
    """Expose Antigravity families once, with an effort selector for available variants."""
    result = {}
    for model in models:
        if model.hidden:
            continue
        key = providers.model_key(name, model)
        result[key] = providers.ordered_efforts(result.get(key, ()) + model.efforts)
    return result


def effort_routes(cfg, catalogs, choice=(None, None)):
    """List selectable strengths and eligible services using only cached, permitted models."""
    service, model = choice
    routes = {}
    for name in PROVIDERS:
        pref = cfg["providers"][name]
        if not pref["enabled"] or (service and service != name):
            continue
        allowed = pref.get("allowed_models")
        models = providers.permitted_models(name, catalogs.get(name, []), allowed)
        pinned = model or pref.get("model")
        options = model_options(name, models)
        if pinned:
            levels = options.get(selected_key(name, models, pinned), ())
        else:
            levels = providers.ordered_efforts(v for row in options.values() for v in row)
        for level in levels:
            # Apply the dispatcher's exact ID, alias and Antigravity variant rules.
            if level == "auto":
                continue
            try:
                providers.pick_model(name, models, "balanced", "medium", pinned, level, allowed=allowed)
            except ValueError:
                continue
            routes.setdefault(level, []).append(name)
    return {key: tuple(routes[key]) for key in providers.ordered_efforts(routes)}


def client_name(name):
    return "Claude Code" if name == "claude" else providers.LABELS[name]


def selected_key(name, models, value):
    """Map a legacy alias or exact agy variant back to the corresponding row."""
    model = next((m for m in models if m.name == value or (name == "claude" and m.family == value)), None)
    return providers.model_key(name, model) if model else value


def model_title(name, models, value):
    key = selected_key(name, models, value)
    match = next((m for m in models if providers.model_key(name, m) == key), None)
    title = (match.display if match else "") or key or ui("CLI 기본 모델")
    if name == "claude" and title.endswith(" (버전 미확인)"):
        title = title.removesuffix(" (버전 미확인)") + ui(" (버전 미확인)")
    return f"{client_name(name)} · {title}"


def normalize_model(name, selected, effort, models, allowed=None):
    if name not in PROVIDERS:
        raise ConfigError("서비스를 확인하세요.")
    if not selected:
        if effort:
            providers.pick_model(name, models, "balanced", "medium", None, effort, allowed=allowed)
        return None, effort
    from nexus_terminal.config import MODEL_NAME
    if not MODEL_NAME.fullmatch(selected):
        raise ConfigError("모델 식별자를 확인하세요.")
    providers.pick_model(name, models, "balanced", "medium", selected, effort, allowed=allowed)
    return selected, effort
