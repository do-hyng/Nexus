"""Project-local logical sessions, durable handoffs and a small transactional inbox.

Only the process with the per-session OS lease can advance a checkpoint. An
external 'add' writes an inbox entry, never the checkpoint or a worker's pipe.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path

from . import outbox, team, workspace
from .config import ConfigError, EFFORT_NAME, MODEL_NAME, PROVIDERS, base_dir, file_lock
from .planner import ADDED, CHAT, COMPACT, KINDS, LEVELS, MAX_REQUEST, STRATEGIES, Plan, Stage, add_requests

LIMIT = 24
NAMES = {"ready": "대기", "running": "진행 중", "waiting": "답변 대기 중", "paused": "중단", "done": "완료",
         "uncertain": "결과 확인 필요", "issues": "검토 미통과"}


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def path_key(path) -> str:
    return os.path.normcase(os.path.realpath(path))


def workspace_lock(path) -> Path:
    """The terminal writer and desktop output cleanup share this exact lease."""
    return Path(tempfile.gettempdir()) / "nexus-terminal-locks" / (digest(path_key(path))[:24] + ".lock")


def _enter_project(held, lock, timeout):
    """Allow peers at this exact root. Remember overlaps even after a shorter run exits."""
    stamp = lock.with_suffix(".join")
    token = uuid.uuid4().bytes
    with file_lock(stamp, timeout) as gate:
        try:
            with file_lock(lock, 0):
                alone = True
        except TimeoutError:
            alone = False
        held.enter_context(file_lock(lock, timeout, shared=True))
        # Only the first byte is locked. The marker contains no path, prompt or chat ID.
        gate.seek(1)
        gate.truncate()
        gate.write(token)
        gate.flush()

    def overlapping():
        if not alone:
            return True
        try:
            with stamp.open("rb") as src:
                src.seek(1)
                return src.read(17) != token
        except OSError:
            return True

    return overlapping


@contextlib.contextmanager
def writing(path, timeout=0.3, *, shared=False):
    """Hold a project folder for changes, also against another window that works above or below it.

    Projects beside each other stay independent: each writer leaves a mark at the folders
    above it, and whoever wants one of those folders finds the mark. Everybody marks first
    and looks afterwards, so two writers can never miss each other.
    """
    folder = Path(path_key(path))
    with contextlib.ExitStack() as held:
        own = workspace_lock(folder)
        overlapping = None
        if shared:
            overlapping = _enter_project(held, own, timeout)
        else:
            held.enter_context(file_lock(own, timeout))
        for above in folder.parents:
            for n in range(32):
                try:
                    held.enter_context(file_lock(workspace_lock(above).with_suffix(f".in{n}"), 0))
                    break
                except TimeoutError:
                    continue
            else:
                raise TimeoutError(str(above))
        for lock in (*map(workspace_lock, folder.parents), *own.parent.glob(own.stem + ".in*")):
            if lock.exists():
                with file_lock(lock, timeout):
                    pass
        yield overlapping


def _dpapi(data: bytes, encrypt: bool) -> bytes:
    """Windows user-bound encryption. No plaintext fallback on failure."""
    import ctypes as c
    from ctypes import wintypes as w

    class Blob(c.Structure):
        _fields_ = [("length", w.DWORD), ("ptr", c.c_void_p)]

    raw = c.create_string_buffer(data)
    src, dst = Blob(len(data), c.addressof(raw)), Blob()
    dll = c.WinDLL("crypt32", use_last_error=True)
    fn = dll.CryptProtectData if encrypt else dll.CryptUnprotectData
    if not fn(c.byref(src), None, None, None, None, 1, c.byref(dst)):
        raise ConfigError("Windows 사용자 키로 세션을 저장하거나 열 수 없습니다.")
    try:
        return c.string_at(dst.ptr, dst.length)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(dst.ptr))


def seal(value) -> bytes:
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return b"W" + _dpapi(raw, True) if os.name == "nt" else b"J" + raw


class InvalidRecord(ConfigError):
    """The stored record is damaged. An unavailable Windows key remains a separate read failure."""


def _decrypt(data: bytes) -> bytes:
    """Damage and an unavailable key share their error codes. Only a fresh record tells them apart."""
    try:
        return _dpapi(data, False)
    except ConfigError:
        _dpapi(_dpapi(b"Nexus", True), False)  # fails too while the key is unavailable
    try:
        return _dpapi(data, False)  # the key may have come back in between
    except ConfigError:
        raise ValueError("damaged") from None


def unseal(blob: bytes):
    try:
        if os.name == "nt" and blob[:1] == b"W":
            return json.loads(_decrypt(blob[1:]))
        if os.name != "nt" and blob[:1] == b"J":
            return json.loads(blob[1:])
    except (ValueError, TypeError, RecursionError):
        pass
    raise InvalidRecord("세션 기록을 읽을 수 없습니다. 기존 기록은 그대로 두었습니다.")


def _check_meeting(plan, options):
    """A retry must keep the original participants and never count an empty reply as finished."""
    chosen = (options.get("provider"), options.get("model")) == team.MEETING and plan.request != COMPACT
    meeting = plan.meeting
    if chosen != (meeting is not None):
        raise ValueError
    if not chosen:
        return
    stage, = plan.stages
    if (stage.kind != "chat" or not isinstance(meeting, dict) or meeting["lead"] != stage.provider
            or not meeting.keys() <= {"lead", "members", "topic", "rounds"}):
        raise ValueError
    members = meeting["members"]
    if not isinstance(members, dict) or members.keys() != set(PROVIDERS):
        raise ValueError
    for name, member in members.items():
        if (not isinstance(member, dict) or member.keys() != {"provider", "model", "effort"}
                or member["provider"] != name
                or member["model"] is not None and not MODEL_NAME.fullmatch(member["model"])
                or member["effort"] is not None and not EFFORT_NAME.fullmatch(member["effort"])):
            raise ValueError
    lead = members[stage.provider]
    if (stage.model, stage.effort) != (lead["model"], lead["effort"]):
        raise ValueError
    if "topic" in meeting or "rounds" in meeting:
        if not re.fullmatch(r"[0-9a-f]{64}", meeting["topic"]):
            raise ValueError
    rounds = meeting.get("rounds", {})
    if not isinstance(rounds, dict) or not rounds.keys() <= {"proposal", "review", "response"}:
        raise ValueError
    for replies in rounds.values():
        if (not isinstance(replies, dict) or not replies.keys() <= members.keys()
                or any(not isinstance(text, str) or not text.strip() for text in replies.values())):
            raise ValueError
    # A failed phase may have any subset of replies. No later phase can have started yet.
    for earlier, later in (("proposal", "review"), ("review", "response")):
        if later in rounds and rounds[earlier].keys() != members.keys():
            raise ValueError


def unpack(data: dict):
    """Decode data, never a command line, executable, or Python object."""
    try:
        if not isinstance(data, dict) or data["v"] not in (1, 2):
            raise ValueError
        if data["v"] == 2:
            workspace.validated_layout(data["output"])
        elif data.get("output") is not None:
            raise ValueError
        previous = data["history"]
        if (not isinstance(previous, list) or len(previous) > 4
                or not all(isinstance(x, list) and len(x) == 2 and all(isinstance(y, str) for y in x)
                           for x in previous)):
            raise ValueError
        if (not isinstance(data["links"], dict) or not isinstance(data["accounts"], dict)
                or type(data["rounds"]) is not int or data["rounds"] < 0 or not isinstance(data["options"], dict)
                or not data["options"].keys() <= {"provider", "model", "kind", "assign", "difficulty",
                                                 "strategy", "effort"}):
            raise ValueError
        if not outbox.valid(data.get("unread", [])):
            raise ValueError
        if any(not isinstance(v, dict) or not valid_id(v.get("id")) or type(v.get("round")) is not int
               or not isinstance(v.get("total"), dict) or any(type(n) is not int or n < 0 for n in v["total"].values())
               or not outbox.valid(v.get("missed", []))
               for v in data["links"].values()):
            raise ValueError
        job = data.get("job")
        if not job:
            return None
        raw = job["plan"]
        plan = Plan(**{**raw, "stages": [Stage(**st) for st in raw["stages"]]})
        plan.completed_at = job.get("completed_at", [])
        plan.full_inputs = job.get("full_inputs", [])
        index = job["index"]
        if (not isinstance(plan.request, str) or not isinstance(index, int)
                or not 0 <= index < len(plan.stages) <= 128 or not isinstance(job["results"], list)
                or plan.difficulty not in LEVELS or plan.strategy not in STRATEGIES
                or any(k not in KINDS for k in plan.kind.split("+")) or not isinstance(plan.notes, list)):
            raise ValueError
        for position, s in enumerate(plan.stages):
            chat = (position == 0 and s.kind == "chat" and s.role == CHAT
                    and not s.only_if_issues)
            if (s.provider not in PROVIDERS or (s.kind not in KINDS and not chat) or not isinstance(s.role, str)
                    or not isinstance(s.addition, str) or not outbox.valid(s.owed)
                    or not all(type(b) is bool for b in (s.write, s.web, s.only_if_issues, s.assigned))
                    or (s.write and s.kind not in ("code", "docs") and not chat)
                    or (s.model is not None and not MODEL_NAME.fullmatch(s.model))
                    or (s.effort is not None and not EFFORT_NAME.fullmatch(s.effort))):
                raise ValueError
        _check_meeting(plan, data["options"])
        for r in job["results"]:
            if (r["provider"] not in PROVIDERS or not isinstance(r["text"], str) or not isinstance(r["role"], str)
                    or not all(isinstance(r[k], list) and all(isinstance(x, str) for x in r[k])
                               for k in ("files", "denials"))):
                raise ValueError
        if (not isinstance(plan.dialog, list) or not isinstance(plan.stop_reason, str) or not isinstance(plan.spent, list)
                or not isinstance(plan.completed, str)
                or not isinstance(plan.completed_at, list)
                or not isinstance(plan.full_inputs, list) or any(type(flag) is not bool for flag in plan.full_inputs)
                or len(plan.full_inputs) > len(plan.added) + 1
                or any(not isinstance(pair, list) or len(pair) != 2 or any(type(n) is not int or n < 0 for n in pair)
                       for pair in plan.completed_at)
                or not isinstance(plan.added, list) or any(type(n) is not int or n < 0 for n in plan.added)
                or plan.sizes is not None and (not isinstance(plan.sizes, list)
                                               or any(type(n) is not int or n < 0 for n in plan.sizes))
                or not all(isinstance(s, dict) and s.get("provider") in PROVIDERS and isinstance(s.get("usage"), dict)
                           for s in plan.spent)):
            raise ValueError
        position = 0
        for n, entry in enumerate(plan.dialog):
            q = entry["question"]
            if (type(entry["at"]) is not int or not position <= entry["at"] <= len(job["results"])
                    or q["provider"] not in PROVIDERS or not isinstance(q["role"], str)
                    or not isinstance(q["text"], str) or not q["text"].strip()
                    or type(entry["multiple"]) is not bool or type(entry.get("local_only", False)) is not bool
                    or not all(isinstance(q.get(k), list) and all(isinstance(x, str) for x in q[k])
                               for k in ("files", "denials"))):
                raise ValueError
            position = entry["at"]
            if entry["answer"] is None:
                stage = plan.stages[index]
                if (n != len(plan.dialog) - 1 or position != len(job["results"])
                        or (q["role"], q["provider"]) != (stage.role, stage.provider)):
                    raise ValueError
            elif entry["answer"] == "" and q.get("asked") is True:
                continue  # No reply in this attempt. Unlike a legacy waiting step, it is over.
            elif not isinstance(entry["answer"], str) or not entry["answer"].strip():
                raise ValueError
        for s in plan.stages:
            if s.addition:
                outbox.add(s.owed, outbox.MESSAGE, s.addition, "earlier")
                s.addition = ""
        return plan, index, job["results"]
    except (AttributeError, TypeError, IndexError, KeyError, ValueError):
        raise ConfigError("지원하지 않거나 손상된 세션입니다. 기존 기록은 변경하지 않았습니다.") from None


def valid_id(value) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{5,127}", value))


def _alive(path: Path) -> bool:
    try:
        with file_lock(path, 0):
            return False
    except TimeoutError:
        return True


class Superseded(ConfigError):
    """Someone else has stored a newer state of this chat."""


class InboxClosed(ConfigError):
    """The chat closed its inbox before this message could be inserted."""


class Journal:
    brief = False

    def __init__(self, config: Path, project: str):
        self.project = Path(project)
        self.output = None
        self.scope = digest(path_key(config) + "\0" + path_key(project))
        self.directory = base_dir() / "sessions" / self.scope
        self.db = self.directory / "sessions.db"
        self.sid: str | None = None
        self.rev = 0
        self.state = "ready"
        self.active = False
        self.links: dict = {}
        self.accounts: dict = {}
        self.unread: list = []  # what an earlier task left behind for the user's next message
        self.blocked = []  # turn numbers only, alongside the four recovery summaries
        self.rounds = self.stored_rounds = 0  # finished turns, also as last stored from here
        self.recovered_seq = 0

    @contextlib.contextmanager
    def connect(self, transaction=False):
        try:
            self.directory.mkdir(mode=0o700, exist_ok=True, parents=True)
            with contextlib.closing(sqlite3.connect(self.db, timeout=4, isolation_level=None)) as conn:
                conn.row_factory = sqlite3.Row
                if conn.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                    raise ConfigError("더 최신 버전의 세션입니다. 변경하지 않았습니다.")
                conn.execute("PRAGMA synchronous=FULL")
                if transaction:
                    conn.execute("BEGIN IMMEDIATE")
                with conn:
                    if not conn.execute("PRAGMA user_version").fetchone()[0]:
                        conn.execute("""CREATE TABLE IF NOT EXISTS sessions (
                            id TEXT PRIMARY KEY, rev INTEGER NOT NULL, state TEXT NOT NULL,
                            updated REAL NOT NULL, route TEXT, data BLOB NOT NULL)""")
                        conn.execute("""CREATE TABLE IF NOT EXISTS inbox (
                            seq INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT NOT NULL,
                            body BLOB NOT NULL, n INTEGER NOT NULL)""")
                        conn.execute("PRAGMA user_version=1")
                    yield conn
        except (OSError, sqlite3.Error) as e:
            raise ConfigError(f"세션 저장소 오류({type(e).__name__}). 작업을 다시 보내지 않았습니다.") from e

    def _lock(self, sid):
        if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{12}", sid):
            raise ConfigError("세션 번호를 확인하세요.")
        return self.directory / (sid + ".lock")

    def sessions(self):
        if not self.db.exists():
            return []
        with self.connect() as c:
            records = c.execute("SELECT id, state, updated, route FROM sessions ORDER BY updated DESC").fetchall()
        out = []
        for row in records:
            sid = row["id"]
            status = row["state"]
            # Listing a row doesn't authorize opening it. load() checks its state.
            if status == "running" and not _alive(self._lock(sid)):
                status = "uncertain"
            updated = row["updated"]
            out.append({"id": sid, "state": status, "updated": updated if isinstance(updated, (int, float)) else 0,
                        "role": row["route"] if status == "running" else None})
        return out

    def load(self, sid="last"):
        if not self.db.exists():
            raise ConfigError("이 폴더에서 복구할 세션이 없습니다.")
        with self.connect() as c:
            row = (c.execute("SELECT * FROM sessions ORDER BY updated DESC LIMIT 1") if sid == "last"
                   else c.execute("SELECT * FROM sessions WHERE id=?", (sid,))).fetchone()
            if not row:
                raise ConfigError("이 폴더에서 해당 세션을 찾을 수 없습니다. 최근 대화를 확인하세요.")
            if row["state"] not in NAMES:
                raise ConfigError("지원하지 않는 세션 상태입니다.")
            if _alive(self._lock(row["id"])):
                raise ConfigError("다른 창에서 진행 중입니다. 그 창에서 이어가세요.")
            data = unseal(row["data"])
            pending = unpack(data)
            if (row["state"] == "waiting") != bool(pending and pending[0].waiting):
                raise ConfigError("지원하지 않거나 손상된 세션입니다. 기존 기록은 변경하지 않았습니다.")
            if data.get("scope") != self.scope or data.get("id") != row["id"]:
                raise ConfigError("선택한 작업 폴더와 세션 기록이 다릅니다.")
            last = 0
            stored = [(q["seq"], unseal(q["body"])) for q in
                      c.execute("SELECT seq,body FROM inbox WHERE sid=? ORDER BY seq", (row["id"],))]
            if pending:
                if row["state"] == "running":
                    # Nexus was cut off. Whatever was still open may have gone out a moment before.
                    for entry in pending[0].stages[pending[1]].owed:
                        entry["state"] = outbox.SENT
                if stored:
                    last = stored[-1][0]
                    add_requests(pending[0], pending[1], [text for _, text in stored], turn=data.get("rounds", 0) + 1)
        self.sid, self.rev = row["id"], row["rev"]
        self.output = data.get("output")
        self.links, self.accounts, self.rounds = data["links"], data["accounts"], data.get("rounds", 0)
        self.unread = data.get("unread", [])
        blocked = data.get("blocked")
        self.blocked = [n for n in blocked if type(n) is int and self.rounds - 4 < n <= self.rounds] if isinstance(blocked, list) else []
        late, self.recovered_seq = (stored, stored[-1][0]) if stored and not pending else ([], last)
        taken = pending[0].stages[pending[1]].owed if pending else []
        outbox.dated([*self.unread, *outbox.split(taken)[0]], self.links, self.rounds)
        self.leave([outbox.add([], outbox.MESSAGE, text) for _, text in late])
        self.stored_rounds = self.rounds
        self.state = "uncertain" if row["state"] == "running" else row["state"]
        return [tuple(p) for p in data["history"]], pending, data.get("options", {})

    def leave(self, rows):
        """The last task has ended without these. They go to whoever works next, after what was left before them."""
        rows = outbox.carried(rows, self.rounds)
        self.unread = [*self.unread, *rows]
        for link in self.links.values():
            if rows and link["round"] >= self.rounds:  # it counts as knowing that task, so it has to be told
                link["missed"] = [*link.get("missed", []), *(dict(row) for row in rows)]

    @contextlib.contextmanager
    def own(self):
        sid = self.sid or uuid.uuid4().hex[:12]
        try:
            with file_lock(self._lock(sid), 0):
                if self.rev:
                    with self.connect() as c:
                        row = c.execute("SELECT rev FROM sessions WHERE id=?", (sid,)).fetchone()
                        if not row or row["rev"] != self.rev:
                            raise Superseded("다른 창에서 세션이 변경됐습니다. 대화를 다시 여세요.")
                self.sid, self.active = sid, True
                try:
                    yield
                finally:
                    self.active = False
        except TimeoutError:
            raise ConfigError("다른 창이 이 세션을 사용 중입니다.") from None

    def save(self, state, history, pending, options, *, route=None, consume=0):
        if not self.active:
            raise ConfigError("세션의 실행 권한을 잃었습니다.")
        job = None
        if pending:
            plan, i, results = pending
            job = {"plan": plan.to_dict(), "index": i, "results": results}
            # Older versions can still open the job and display its combined excerpt.
            for field in ("completed_at", "full_inputs"):
                if field in job["plan"]:
                    job[field] = job["plan"].pop(field)
        # An older client must refuse a nested session instead of running in its parent.
        body = seal({"v": 2 if self.output else 1, "output": self.output,
                     "scope": self.scope, "id": self.sid, "history": history, "job": job,
                     "links": self.links, "accounts": self.accounts, "rounds": self.rounds,
                     "options": options if pending else {}, **({"unread": self.unread} if self.unread else {}),
                     **({"blocked": self.blocked} if self.blocked else {})})
        with self.connect(True) as c:
            if not self.rev:
                c.execute("INSERT INTO sessions VALUES (?,1,?,?,?,?)",
                          (self.sid, state, time.time(), route, body))
            elif not c.execute("""UPDATE sessions SET rev=rev+1,state=?,updated=?,route=?,data=?
                                  WHERE id=? AND rev=?""",
                               (state, time.time(), route, body, self.sid, self.rev)).rowcount:
                raise Superseded("세션이 변경되어 중단했습니다. 대화를 다시 여세요.")
            if consume or self.recovered_seq:
                c.execute("DELETE FROM inbox WHERE sid=? AND seq<=?", (self.sid, max(consume, self.recovered_seq)))
        self.recovered_seq = 0
        self.state = state
        self.stored_rounds = self.rounds
        self.rev += 1

    def enqueue(self, text: str, sid=None, noted=None):
        """Store a message for the running turn. ``noted`` hears its number before anyone else can read it."""
        if not text.strip() or len(text) > MAX_REQUEST:
            raise ConfigError(f"추가 요청은 1~{MAX_REQUEST}자로 입력하세요.")
        if not self.db.exists():
            raise ConfigError("이 폴더에 진행 중인 작업이 없습니다.")
        with self.connect(True) as c:
            rows = c.execute("SELECT id,route FROM sessions WHERE route IS NOT NULL").fetchall()
            rows = [r for r in rows if (sid is None or r["id"] == sid)
                    and (self.active and self.sid == r["id"] or _alive(self._lock(r["id"])))]
            if len(rows) > 1:
                raise ConfigError("여러 대화가 진행 중입니다. 이어갈 대화를 선택하세요.")
            if not rows:
                reason = "진행 중인 단계가 없어 전송하지 않았습니다."
                if sid and c.execute("SELECT 1 FROM sessions WHERE id=? AND route IS NULL", (sid,)).fetchone():
                    raise InboxClosed(reason)
                raise ConfigError(reason)
            row = rows[0]
            record = c.execute("SELECT data FROM sessions WHERE id=?", (row["id"],)).fetchone()
            job = unseal(record["data"])["job"]
            if not job or len(job["plan"]["stages"]) >= 128:
                raise ConfigError("이 작업에 더 추가할 수 없습니다. 완료 후 새 요청으로 보내세요.")
            n, size = c.execute("SELECT COUNT(*), COALESCE(SUM(n),0) FROM inbox WHERE sid=?",
                                (row["id"],)).fetchone()
            if n >= LIMIT:
                raise ConfigError("추가 입력 대기열이 가득 찼습니다. 잠시 후 확인하세요.")
            marks = (n + 1) * len(f"\n\n{ADDED}\n")
            if len(job["plan"]["request"]) + size + len(text) + marks > MAX_REQUEST:
                raise ConfigError(f"원문과 추가 요청을 합쳐 {MAX_REQUEST}자까지 가능합니다.")
            seq = c.execute("INSERT INTO inbox(sid,body,n) VALUES (?,?,?)",
                            (row["id"], seal(text), len(text))).lastrowid
            if noted:
                noted(seq)
        return row["id"], seq, row["route"]

    def incoming(self, close=False):
        # Close and drain in one transaction: no entry can slip through handoff.
        if not self.active:
            raise ConfigError("실행 중인 세션이 아닙니다.")
        with self.connect(close) as c:
            if close:
                c.execute("UPDATE sessions SET route=NULL WHERE id=?", (self.sid,))
            return [(r["seq"], unseal(r["body"])) for r in c.execute(
                "SELECT seq, body FROM inbox WHERE sid=? ORDER BY seq", (self.sid,))]
