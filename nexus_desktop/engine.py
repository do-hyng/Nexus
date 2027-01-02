"""Serial work lane, short background lookups, and private desktop history."""
from __future__ import annotations

import contextlib
import copy
import itertools
import os
import re
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot, Qt

from nexus_terminal import app, evidence, images, inquiries, outbox, planner, providers, team, workspace
from nexus_terminal.agy_acp import NOTICES
from nexus_terminal.approvals import ToolRequest
from nexus_terminal.config import ConfigError, ConfigStore, PROVIDERS
from nexus_terminal.steps import COMMAND, EDIT, READ, compact
from nexus_terminal.sessions import InvalidRecord, Journal, Superseded, digest, seal, unseal, unpack, writing
from nexus_terminal.lead import Lead, key_for as main_key
from nexus_terminal.textutil import clean, clip_middle, one_line, redact, trim_message
from nexus_terminal.transport import Interrupted
from nexus_terminal.crew import Crew
from .library import Library, SidebarState, exists as exists_table
from .locales import CATALOGS, DEFAULT, Strings
from .locales.interface import ui
from .locales.notifications import english, notice
from .outputs import Capture, Ineligible
from . import handover, modes, questions, room
from . import helpers, meeting

ROLE_LOCK = threading.RLock()
STEPS_KEPT = 200  # per request, so that a stored conversation stays small
SAID_KEPT = 60  # messages of one helper, besides its report
INSTRUCTIONS_LIMIT = 4_000


DEFAULTS = {
    "folder": "", "folder_chosen": False, "restore": False, "history": True, "remember_folder": True,
    "theme": "light", "send_key": "enter", "timeout": 60, "live_tokens": True,
    "font_size": 15, "recent": [], "language": DEFAULT, "instructions": "",
}
CHOICES = {"theme": ("system", "dark", "light"), "send_key": ("enter", "ctrl")}
CHOICES["language"] = ("auto", *CATALOGS)


def strings(data):
    return Strings(preferences(data)["language"])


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
            if k == "instructions" and (len(v) > INSTRUCTIONS_LIMIT or "\0" in v):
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
    edit_preferences(config, recent=recent[:7])
    if pref["remember_folder"] and folder != pref["folder"]:
        edit_preferences(config, folder=folder, folder_chosen=False)


def ui_error(error):
    if isinstance(error, (planner.PlanError, ConfigError, providers.CliMissing, ValueError)):
        msg = str(error)
    else:
        msg = f"{type(error).__name__} · {error}"
    return notice(redact(msg)[:1800])


_REVIEW_END = re.compile(r"(?im)^[ \t*#\x60]*NEXUS_VERDICT:[ \t]*(PASS|CHANGES|UNKNOWN)[ \t*\x60]*\Z")


def display_answer(record):
    """Keep the assistant's own words. The review control line belongs to the run log."""
    if record.get("role") not in ("변경 검토", "문서 검토", planner.FINAL_CHECK):
        return record
    text = record["text"].rstrip()
    match = _REVIEW_END.search(text)
    if not match or text[:match.start()].count("\x60\x60\x60") % 2:
        return record
    return {**record, "text": text[:match.start()].rstrip(), "verdict": match[1].upper()}


def usage_record(answer):
    return {k: answer[k] for k in ("role", "provider", "model", "usage")}


def repeated(messages, text):
    """A client may return several messages of one prompt together as its final result. How many are in there?"""
    text = clean(text).strip()
    for count in range(1, len(messages) + 1) if text else ():
        said = "\n\n".join(messages[-count:]).strip()
        if said == text:
            return count
        if not text.endswith(said):
            break
    return 0


def turn_record(stage, result, elapsed):
    return display_answer({"role": stage.role, "provider": stage.provider, "model": result.model or stage.model,
            "effort": stage.effort, "usage": dict(result.usage), "files": list(result.files),
            "denials": list(result.denials), "elapsed": round(elapsed, 2),
            "text": str(ui(NOTICES[result.text])) if result.text in NOTICES else clean(result.text), "ok": result.ok})


TURNS_KEPT = 100  # turns of one chat that are shown, or wait in memory to be stored
UNRECORDED = "전체 기록을 저장하지 못했습니다. 복구용 세션은 저장됐으며, Nexus가 열려 있는 동안 자동으로 다시 저장합니다."
UNSAVED = "작업 내용을 저장하지 못했습니다. Nexus가 열려 있는 동안 보관하고 자동으로 다시 저장합니다."
HELPER_ENDED = "메인 AI의 작업이 끝나 중단했습니다"


def same_choice(name, one, other):
    """Compare two stored choices. A missing one is the default."""
    return (one or None) == (other or None) or name == "model" and list(one or (None, None)) == list(other or (None, None))


class Archive:
    """Extra encrypted transcripts use a separate table. CLI checkpoints stay authoritative."""
    def __init__(self, store_path, folder):
        self.journal = Journal(store_path, folder)

    @staticmethod
    def exists(db):
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='desktop_turns'").fetchone())

    @staticmethod
    def record(journal, row, sid=None, number=None, *, late=False):
        """``late``: an earlier try failed. Another program may have gone on with the chat since."""
        sid, number = sid or journal.sid, journal.rounds if number is None else number
        with journal.connect(True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS desktop_turns (
                 sid TEXT NOT NULL, round INTEGER NOT NULL, body BLOB NOT NULL,
                 PRIMARY KEY(sid,round))""")
            if late or row.get("open"):
                known = db.execute("SELECT rev FROM sessions WHERE id=?", (sid,)).fetchone()
                if row.get("open") and known and known[0] != journal.rev:
                    return  # it belongs to a state that someone else has replaced
                known = db.execute("SELECT body FROM desktop_turns WHERE sid=? AND round=?", (sid, number)).fetchone()
                with contextlib.suppress(ConfigError):
                    if known and not unseal(known[0]).get("open"):
                        return  # a finished turn stays as it is
            db.execute("INSERT OR REPLACE INTO desktop_turns SELECT id, ?, ? FROM sessions WHERE id=?",
                       (number, seal(row), sid))

    def list(self):
        return self.index()[0]

    def mark_unread(self, sid, revision, unread):
        """An older window must never acknowledge or re-mark a more recent answer."""
        with self.journal.connect(True) as db:
            if unread:
                db.execute("CREATE TABLE IF NOT EXISTS desktop_unread (sid TEXT PRIMARY KEY, rev INTEGER NOT NULL)")
                db.execute("""INSERT OR REPLACE INTO desktop_unread
                              SELECT id, rev FROM sessions WHERE id=? AND rev=?""", (sid, revision))
            elif exists_table(db, "desktop_unread"):
                db.execute("DELETE FROM desktop_unread WHERE sid=? AND rev<=?", (sid, revision))

    def keep_choices(self, sid, choices, changed=None, seen=None):
        """The model, effort and permission picked for a chat.

        With ``changed`` only those replace what is stored: another window may have set the rest.
        ``seen`` holds what this window last saw stored, for choices whose write failed. A value that
        another window has stored meanwhile stays. Read and merge in one transaction. A temporary
        failure to read the old row leaves the whole change pending. Returns what is stored now.
        """
        with self.journal.connect(True) as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_choices (sid TEXT PRIMARY KEY, body BLOB NOT NULL)")
            row = db.execute("SELECT body FROM desktop_choices WHERE sid=?", (sid,)).fetchone()
            if row and changed is not None:
                try:
                    stored = unseal(row[0])
                except InvalidRecord:
                    # Nobody can ever read a damaged record again. The next pick replaces it, with safe defaults for the rest.
                    stored = None
                if isinstance(stored, dict):
                    ours = [n for n in changed if n not in (seen or {}) or same_choice(n, stored.get(n), seen[n])]
                    choices = {**choices, **stored, **{name: choices[name] for name in ours}}
            db.execute("INSERT OR REPLACE INTO desktop_choices SELECT id, ? FROM sessions WHERE id=?", (seal(choices), sid))
        return choices

    @staticmethod
    def choices(session, *, sid=None, fallback=True, deferred=None):
        row = None
        try:
            with session.journal.connect() as db:
                row = (db.execute("SELECT body FROM desktop_choices WHERE sid=?", (sid or session.journal.sid,)).fetchone()
                       if exists_table(db, "desktop_choices") else None)
            choices = unseal(row[0]) if row else {}
        except InvalidRecord:
            choices = None
        except ConfigError:
            if row and deferred is not None:
                # Retry decoding this exact row, never a newer window's choices, as the baseline.
                deferred.setdefault(session.journal.sid, lambda: unseal(row[0]))
            return {"access": "read"} if fallback else None
        # The last message still says which model it used. The permission is lost, and it may have been a strict one.
        if isinstance(choices, dict):
            return choices
        return {"access": "read"}

    def index(self):
        sessions = self.journal.sessions()
        if not self.journal.db.exists():
            return [], SidebarState()
        with self.journal.connect() as db:
            has_history = self.exists(db)
            unread = (dict(db.execute("""SELECT u.sid, u.rev FROM desktop_unread u
                                          JOIN sessions s ON s.id=u.sid AND s.rev=u.rev"""))
                      if exists_table(db, "desktop_unread") else {})
            try:
                state = SidebarState.load(db, self.journal.scope)
            except ConfigError:
                # Only the list can fall back. Every edit still has to load the original.
                state = SidebarState(unreadable=True)
            for row in sessions:
                sid = row["id"]
                if row["state"] == "waiting":
                    try:
                        stored = db.execute("SELECT data FROM sessions WHERE id=?", (sid,)).fetchone()
                        if stored and questions.legacy(unpack(unseal(stored[0]))):
                            row["state"] = "done"
                    except ConfigError:
                        pass
                if sid in unread:
                    row["unread"] = unread[sid]
                if state.threads.get(sid, {}).get("title") or state.threads.get(sid, {}).get("auto"):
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
                row["title"] = one_line(room.public_text(images.shown(str(label or "이름 없는 대화"))), 100)
        return state.decorate(sessions), state

    @staticmethod
    def turns(session, since=0, limit=TURNS_KEPT, *, saved=True):
        """Finished turns by number, and whether some could not be read."""
        journal = session.journal
        turns = {}
        missing = False
        if saved:
            try:
                for number, body in Archive.saved(journal, since, limit):
                    if body is None:
                        missing = True
                    else:
                        turns[number] = body
            except ConfigError:
                missing = True
            for owner, sid, number, body in getattr(session, "unrecorded", ()):
                if owner is journal and sid == journal.sid and since < number <= journal.rounds and not body.get("open"):
                    turns[number] = body
        start = journal.rounds - len(session.history) + 1
        for index, (q, a) in enumerate(session.history, start):
            if index not in turns and index > since:
                turns[index] = ({"request": q, "short": True, "answers": [], "stopped": True,
                                 "progress": trim_message(next(a.removeprefix(s) for s in app.STOPPED_TURNS if a.startswith(s)))}
                                if a.startswith(app.STOPPED_TURNS) else
                                {"request": q, "short": True, "answers": [{"role": "저장된 요약", "text": a}]})
                if index in getattr(journal, "blocked", ()):
                    turns[index]["blocked"] = True
        return turns, missing

    @staticmethod
    def _records(db, sid, high, since, limit, indexing):
        query = """SELECT round,body FROM desktop_turns WHERE sid=? AND round<=? AND round>?
                   ORDER BY round DESC LIMIT ?"""
        if not indexing:
            yield from db.execute(query, (sid, high, since, limit))
            return
        # A first lookup can span the whole chat. Release the read lock before decrypting each small batch
        # so that the UI can still save a follow-up or a new selection.
        while high > since and limit:
            rows = db.execute(query, (sid, high, since, min(8, limit) if limit > 0 else 8)).fetchall()
            if not rows:
                break
            yield from rows
            high = rows[-1][0] - 1
            if limit > 0:
                limit -= len(rows)

    @staticmethod
    def saved(journal, since, limit, until=None, *, indexing=False):
        """Stream one chat, without decrypting unrelated rows or materializing a search index."""
        high = journal.rounds if until is None else min(until, journal.rounds)
        with journal.connect() as db:
            if Archive.exists(db):
                for row in Archive._records(db, journal.sid, high, since, limit, indexing):
                    try:
                        body = unseal(row[1])
                    except ConfigError as error:
                        if indexing and not isinstance(error, InvalidRecord):
                            raise  # A temporary read failure must not leave a lasting hole in the index.
                        # A single damaged transcript must not invalidate unrelated turns.
                        yield row[0], None
                        continue
                    if isinstance(body, dict) and body.get("open"):
                        continue
                    if (not isinstance(body, dict) or not isinstance(body.get("request"), str)
                            or not isinstance(body.get("answers"), list) or not all(isinstance(a, dict) for a in body["answers"])):
                        yield row[0], None
                        continue
                    body["events"] = room.events(body)
                    yield row[0], body

    @staticmethod
    def searchable(session, number=None):
        """Newest first. Prefer an unsaved full record over its on-disk fallback."""
        journal = session.journal
        short, _ = Archive.turns(session, saved=False)
        if not session.preserve:
            yield from sorted(short.items(), reverse=True)
            return
        pending = {n: body for owner, sid, n, body in session.unrecorded
                   if owner is journal and sid == journal.sid and n <= journal.rounds and not body.get("open")}
        extra = sorted(set(short) | pending.keys())
        if number is not None:
            if not 0 < number <= journal.rounds:
                return
            extra = [n for n in extra if n == number]
        rows = Archive.saved(journal, number - 1 if number else 0, -1, number)
        with contextlib.closing(rows):
            for n, body in rows:
                if session.cancel.is_set():
                    return
                while extra and extra[-1] > n:
                    i = extra.pop()
                    yield i, pending.get(i) or short[i]
                if extra and extra[-1] == n:
                    extra.pop()
                if body is None and n not in pending:
                    yield n, {**short.get(n, {}), "unreadable": True}
                else:
                    yield n, pending.get(n, body)
        for i in reversed(extra):
            yield i, pending.get(i) or short[i]

    @staticmethod
    def recent(session, since=0):
        """The turns after that one, newest first, as far as they say anything. If the full records can't be read, the short ones do."""
        last = session.journal.rounds + 1
        try:
            with contextlib.closing(Archive.searchable(session)) as rows:
                for number, turn in rows:
                    if number <= since:
                        return
                    last = number
                    yield number, turn
        except ConfigError:
            short, _ = Archive.turns(session, since, saved=False)
            yield from ((number, short[number]) for number in sorted(short, reverse=True) if number < last)

    @staticmethod
    def attempt(session):
        """The record of a failed attempt at the open turn: what it left on screen. The job itself only keeps a summary for the next AI."""
        with contextlib.suppress(ConfigError), session.journal.connect() as db:
            row = (db.execute("SELECT body FROM desktop_turns WHERE sid=? AND round=?",
                              (session.journal.sid, session.journal.rounds + 1)).fetchone() if Archive.exists(db) else None)
            body = unseal(row[0]) if row else None
            if isinstance(body, dict) and body.get("open") and isinstance(body.get("events"), list):
                body["events"] = room.events(body)
                return body
        return {}

    @staticmethod
    def read(session):
        journal = session.journal
        turns, missing = Archive.turns(session)
        missing |= len(turns) < journal.rounds
        if session.pending:
            (plan, _, results), used = session.pending, session.last_options
            answers, events = questions.transcript(plan, results, Archive.attempt(session).get("events", ()))
            turns[journal.rounds + 1] = {"chat_model": [used.get("provider"), used.get("model")], "chat_effort": used.get("effort"),
                                         "request": questions.original_request(plan), "added": plan.added, "sizes": plan.sizes, "events": events, "helpers": plan.spent,
                                         "answers": [display_answer(r) for r in answers]}
        return [dict(turns[n], number=n) for n in sorted(turns)], missing


class RoleTurns:
    """Numbers only, scoped to an open chat. Look up the bodies again before quoting them."""

    def __init__(self):
        self.lock = threading.Lock()
        self.through = 0
        self.numbers = {"code": (), "docs": ()}

    def include(self, session, journal, prior, role, current):
        """Index older turns once for both writers, then only the gap since the preceding lookup."""
        until = min(prior, default=1) - 1
        if not until:
            return
        with self.lock:
            if not current():
                return
            if until > self.through:
                selected = self.numbers.copy()
                pending = {n: body for owner, sid, n, body in session.unrecorded
                           if owner is journal and sid == journal.sid and self.through < n <= until and not body.get("open")}
                with contextlib.closing(Archive.saved(journal, self.through, -1, until, indexing=True)) as rows:
                    for n, body in itertools.chain(rows, pending.items()):
                        if not current():
                            return
                        body = pending.get(n, body)
                        if not body or body.get("request") == planner.COMPACT:
                            continue
                        for writer, numbers in selected.items():
                            if room.role_work(body, team.HELPERS[writer]):
                                found = sorted({*numbers, n})
                                # The original assignment, the latest one and up to two corrections.
                                selected[writer] = tuple(found[:1] + found[1:][-3:])
                self.numbers, self.through = selected, until
            places = self.numbers[role]
        for n in places:
            if not current():
                return
            if n not in prior:
                with contextlib.closing(Archive.searchable(session, n)) as rows:
                    for _, body in rows:
                        if body.get("request") != planner.COMPACT and room.role_work(body, team.HELPERS[role]):
                            prior[n] = body


class Ticket:
    def __init__(self, request, repeat_key=None, expired=lambda: False):
        self.request = request
        self.expired = expired  # whether whoever asked has stopped meanwhile
        self.repeat_key = repeat_key
        self.event = threading.Event()
        self.approved = False

    def finish(self, approved=False):
        self.approved = approved is True
        self.event.set()


class Sending(threading.Event):
    """A message the user has sent. It is set once storing it is over, and has a number if that worked out."""
    number = None

    def noted(self, number):
        self.number = number


class InputTicket:
    """One live request on the calling worker. It cannot grant file access."""
    def __init__(self, stage, question, n, count):
        self.request = question
        self.question = {"role": stage.role, "provider": stage.provider, "model": stage.model,
                         "effort": stage.effort, "text": question.display(), "ok": True,
                         "files": [], "denials": [], "asked": True,
                         "shown": len(question.text)}  # once it is answered, the conversation shows no options
        self.current, self.count = n, count
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.answer = None
        self.after = ()  # messages the user sent before answering that are still being stored

    def reply(self, values, after=()):
        """An answer and a withdrawal (None) compete for the same question. Only the first counts. An empty answer skips it."""
        with self.lock:
            if self.event.is_set():
                return False
            self.answer, self.after = values, tuple(after)
            self.event.set()
            return True


@dataclass(slots=True, eq=False)
class TurnRecord:
    """One execution, including a retry. A helper holds this record even after the next turn starts."""

    events: list = field(default_factory=list)
    capture: list = field(default_factory=list)
    usage: list = field(default_factory=list)
    reports: list = field(default_factory=list)
    updates: list = field(default_factory=list)
    draft: tuple | None = None  # insertion point, provider, text
    joined: list = field(default_factory=list)  # follow-ups already in the request
    positions: dict = field(default_factory=dict)  # inbox number -> (turn, user message)
    queued: list = field(default_factory=list)  # follow-ups that no client has yet, as (turn, user message)
    attempt: int = 0  # first event of this attempt
    recovering: bool = False  # the previous client might already have acted
    unfinished: bool = False
    steps: dict = field(default_factory=dict)
    unstarted: list = field(default_factory=list)
    files: list = field(default_factory=list)
    unsure: list = field(default_factory=list)
    turn_files: list = field(default_factory=list)
    interrupted_files: list[str] = field(default_factory=list)  # main edits with no successful answer to carry them
    tracker: Capture | None = None
    running: object | None = None
    begun: set = field(default_factory=set)
    finished: set = field(default_factory=set)
    private: bool = False  # full history was off when this attempt began
    withheld: list = field(default_factory=list)  # events from earlier attempts that began like that
    brief_inputs: list[int] = field(default_factory=list)  # indices in the request as it stood before this attempt
    brief_questions: set[int] = field(default_factory=set)  # positions of questions asked without full history
    on_record: bool = False  # an earlier attempt began with it on, and left something there
    given: int = 0  # answers from before this attempt
    spent: int = 0  # and usage rows
    discussion: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)

    def finish_helper(self, job_id):
        with self.lock:
            if job_id in self.finished:
                return False
            self.finished.add(job_id)
            return True


class DesktopSession(app.Session):
    leases = None
    _overlapping = None

    @property
    def chat_events(self):
        return self.turn.events

    @property
    def capture(self):
        return self.turn.capture

    @property
    def helper_usage(self):
        return self.turn.usage

    @property
    def helper_files(self):
        return self.turn.files

    @property
    def unstarted(self):
        return self.turn.unstarted

    @property
    def turn_files(self):
        return self.turn.turn_files

    @property
    def updates(self):
        return self.turn.updates

    @contextlib.contextmanager
    def writer_guard(self):
        if self.journal.output:
            with self.leases.share(self.cwd) if self.leases else super().writer_guard():
                yield
            return
        with writing(self.cwd, shared=True) as overlapping:
            self._overlapping = overlapping
            try:
                yield
            finally:
                self._overlapping = None

    def __init__(self, store, folder, emit, *, closing=lambda: False):
        self.crew, self.written, self.has_title = None, {}, False
        self.unrecorded = []  # full records whose write failed
        self.unsaved = None  # the state the last turn ended in, while that is not stored yet
        self._gui_roles = None
        self._meeting = None
        self._meeting_clients = {}
        self.idle_helpers = helpers.IdleHelpers()
        self.read_choices = Archive.choices
        self._asking = threading.Lock()
        super().__init__(store, folder)
        self.send_event = emit
        self._access_lock = threading.Lock()
        self._saving = threading.Lock()
        self._stop_saved = False
        self.cancel = threading.Event()
        self.closing = closing
        self.cancelled = lambda: closing() or self.cancel.is_set()
        self.pool.on_message = self.public_message
        self.pool.on_answer = self.answered
        self.pool.on_complete = self.mark_complete
        self.pool.on_followup = lambda: self.updates.clear()  # only echoes of this prompt can replace its messages
        self.pool.on_title = self.titled
        self.pool.on_input = self.ask_user
        self.pool.on_step = self.show_step
        self.pool.on_draft = self.drafting
        self.pool.on_activity = self.tool_activity
        self._clear_turn()

    def reset(self, cwd=None):
        journal = self._journal
        super().reset(cwd)  # closing stores what is left
        if self.unsaved:
            self.disown(journal)
        self.unsaved = None
        self.has_title = False
        self.written = {}  # (service, file) for every change in this chat, so that nobody reviews their own work
        self._clear_turn()

    def drop(self):
        with self._access_lock:
            picked = self.access, self.next_access
        super().drop()
        with self._access_lock:  # what follows must not run with more than the user picked
            self.access, self.next_access = picked

    def hold(self, error):
        """Keep a turn whose end could not be stored. It stays complete in memory and is stored later.

        Without this a chat would open as interrupted, without what the AI had done and said until then.
        """
        if not self.pending or isinstance(error, Superseded):
            self.unsaved = None
            self.disown(self.journal)
            return self.drop()
        plan, index, _ = self.pending
        self.stop_helpers()
        if not self.turn.unfinished:  # storing failed in the middle of the work
            self.turn.unfinished = True
            plan.stop_reason = redact(str(error))
            self.remember_attempt(plan)
        self.unsaved = "paused" if self.by_user else self.unsaved or (
            "uncertain" if self.journal.state == "running" else "paused")
        self.journal.state = self.unsaved
        try:
            self._store_end(silent=False)
        except ConfigError:
            return None
        if self.by_user:
            return app.CANCELLED
        self.notify("stopped", index=index, reason=plan.stop_reason, uncertain=self.journal.state == "uncertain")
        return app.FAILED

    def _store_end(self, *, silent=True):
        if self.pending and self.by_user:
            plan, index, _ = self.pending
            self.end_turn(plan, index, silent=silent)
        elif self.pending:
            if self.unclosed:
                self.collect_due(self.pending[0].stages[self.pending[1]])
            self._save_job(self.unsaved)
            self.keep_attempt()
        else:
            self.settle_inbox()
            self.journal.save(self.unsaved, self.history, None, {})
        self.unsaved = None

    @property
    def unstored(self):
        """Something of this chat exists only in memory."""
        return bool(self.unsaved or self.unrecorded)

    @property
    def retryable(self):
        """A task the user ended is over, also while that could not be stored."""
        return bool(self.pending and not (self.unsaved and self.by_user))

    def save_again(self):
        """Store how the last turn ended, if that has failed before. False while it still does."""
        if self.unsaved:
            try:
                with self.journal.own():
                    self._store_end()
            except Superseded:
                self.unsaved = None  # there is a newer state, and it stays
                self.disown(self.journal)
            except ConfigError:
                return False
        return self.record_turns()

    def disown(self, journal):
        """The chat goes on without the turns whose end was never stored. Their records must not replace newer ones."""
        self.unrecorded = [e for e in self.unrecorded if e[0] is not journal or e[2] <= journal.stored_rounds]

    def close(self):
        self.save_again()
        self.pool.close(force=self.closing())
        self.stop_helpers()
        self.idle_helpers.clear()
        self.record_turns()

    def record_turns(self, row=None, number=None):
        """Store a turn in full, together with earlier ones that could not be written.

        A record stays in the list until it is stored: meanwhile the window must not take the chat for a stored one.
        """
        if row:
            place = self.journal.sid, self.journal.rounds if number is None else number
            self.unrecorded = [e for e in self.unrecorded if e[1:3] != place] + [(self.journal, *place, row)]
        for entry in self.unrecorded:
            journal, sid, number, body = entry
            if number > journal.stored_rounds + bool(body.get("open")):
                continue  # the end of this turn is not stored yet, and it may turn out to belong to someone else
            try:
                Archive.record(journal, body, sid, number, late=body is not row)
            except ConfigError:
                continue
            self.unrecorded = [e for e in self.unrecorded if e is not entry]
        del self.unrecorded[:-TURNS_KEPT]
        return not self.unrecorded

    def _save_job(self, state, *, route=None, consume=0):
        with self._saving:
            if self._stop_saved and self.pending:
                return  # only the final record may replace the stop
            self._checkpoint(state, route=route, consume=consume)

    def _checkpoint(self, state, *, route=None, consume=0):
        if state in ("done", "paused") and self.pending is None:
            journal = self.journal
            journal.blocked = [n for n in journal.blocked if journal.rounds - len(self.history) < n < journal.rounds]
            if room.blocked({"answers": self.capture, "events": self.chat_events}):
                journal.blocked.append(journal.rounds)
        try:
            super()._save_job(state, route=route, consume=consume)
        except ConfigError:
            if state in ("done", "paused", "uncertain"):
                self.unsaved = state
                if state == "done" and (row := self.final_body(False)):
                    # A new turn with different settings may be the one that finally drains this inbox.
                    self._private_inbox = self.turn.private
                    self.unrecorded.append((self.journal, self.journal.sid, self.journal.rounds, row))
            raise
        self.unsaved = None

    def ready_failed(self, error):
        """Nothing has started. The request waits in this chat, behind an earlier turn that may not be stored either."""
        self.unsaved = self.journal.state = "uncertain" if self.journal.state == "uncertain" else "paused"
        if self.cancelled() and not isinstance(error, Superseded):
            self.by_user = True  # the user ended this task, so there is nothing to retry
            return self.hold(error)

    def came_late(self, numbers, rows):
        """The finished task's record has them where the user sent them: before the answer that did not know of them."""
        journal = self.journal
        places = [outbox.place(row) for row in rows]
        self.turn.positions.update({number: place for number, place in zip(numbers, places) if place[1]})
        body = next((b for owner, _, number, b in self.unrecorded if owner is journal and number == journal.rounds and not b.get("open")), None)
        if not body and self.pending:
            return  # the next task has begun, and there is no record of this one
        events, answers = (body["events"], body["answers"]) if body else (self.chat_events, self.capture)
        at = max(0, len(answers) - 1)
        texts = [row["text"] for row in rows]
        if body and self._private_inbox:  # final_body already shortened this record. Delivery keeps the originals.
            texts = planner.cut(texts, 1500)
        for text, (_, said) in zip(texts, places):
            events.append((at, "", text))
            if said:
                events.append((at, room.QUEUED, said))

    def note_request(self, plan):
        self.original_request, self.original_added = questions.original_request(plan), list(plan.added)
        self.original_sizes = None if plan.sizes is None else list(plan.sizes)
        # A crash can leave inbox rows with no history setting. They still go to the client in full.
        unknown = 1 + len(plan.added) - len(plan.full_inputs)
        plan.full_inputs.extend([self.preserve and not self.pending] * unknown)

    def recorded_request(self):
        """Shorten only the archive copy. The retry itself still needs the exact messages and boundaries."""
        brief = self.turn.brief_inputs
        if not brief:
            return self.original_request, self.original_sizes
        parts = planner.split_request(self.original_request, self.original_sizes)
        indices = [i for i in brief if i < len(parts)]
        for i, short in zip(indices, planner.cut([parts[i] for i in indices], 1000)):
            parts[i] = short
        return f"\n\n{planner.ADDED}\n".join(parts), list(map(len, parts[1:]))

    def recorded(self, events, *, brief=False):
        """These events as the full record may hold them, and how many of them come before this attempt.

        The setting counts that was on while an attempt ran, whatever it is by the time the turn is stored. Without full history
        only what recovery needs stays, in its place: the user's messages, complete answers and how each helper ended.
        ``brief``: nothing is left to recover. Without full history the recovery summary has no helpers then."""
        turn = self.turn
        if not (turn.private or turn.withheld or turn.brief_questions):
            return events, turn.attempt
        rows = list(events)
        withheld = {id(e) for e in turn.withheld}
        # A restart can restore a question reply from the plan without its original event identity.
        private = [i for i, e in enumerate(rows)
                   if id(e) in withheld or turn.private and i >= turn.attempt
                   or i < turn.attempt and e[1] == "" and e[0] - 1 in turn.brief_questions]
        whole = room.completed([tuple(e[1:]) for e in rows])
        answers = [i for i in private if i in whole]
        short = dict(zip(answers, planner.cut([rows[i][2] for i in answers], 2400)))  # as in the recovery summary
        said = [i for i in private if rows[i][1] == ""]
        short.update(zip(said, planner.cut([rows[i][2] for i in said], 1500)))
        for i in private:
            at, kind, body = rows[i]
            if kind in PROVIDERS or i in short:
                rows[i] = (at, kind, short[i]) if i in short else None
            elif kind == "step":  # what it was about is not kept, but a refusal still counts
                rows[i] = (at, "blocked", True) if room.blocked({"events": [rows[i]]}) else None
            elif kind in ("said", "native") or brief and kind in ("begun", "helper"):
                rows[i] = None
            elif kind == "helper":
                rows[i] = (at, kind, {k: v for k, v in body.items() if k not in ("speech", "native")})
        return [e for e in rows if e], sum(e is not None for e in rows[:turn.attempt])

    def turn_body(self, ended):
        """All there is of a turn, whatever full history may hold of it. ``ended``: it was cut off."""
        return {"request": self.original_request, "added": self.original_added, "sizes": self.original_sizes, "answers": self.capture,
                "events": self.chat_events, "attempt": self.turn.attempt, "stopped": ended,
                "picked": self.turn_picks,
                "helpers": self.helper_usage, **self.shared_reports(), **self.main_edits(),
                "stop_reason": self.stopped_reason if ended else "",
                "by_user": ended and self.by_user,
                **({"provider": self.worked, "progress": self.progress_note} if ended else {}),
                "chat_model": [self.last_options.get("provider"), self.last_options.get("model")],
                "chat_effort": self.last_options.get("effort"),
                "output_root": Path(self.workdir).relative_to(self.cwd).as_posix(),
                "outputs_version": 1}

    def final_body(self, ended):
        """The full record of a turn that is over, or None if it gets none.

        Full history can be off by now and still have what an earlier attempt left. That stays as it is, and an answer
        joins it the way the recovery summary has it: shortened, without steps, helpers, files or usage."""
        turn = self.turn
        if not self.preserve and (ended or not turn.on_record):
            return None
        events, attempt = self.recorded(self.chat_events, brief=not self.preserve)
        request, sizes = self.recorded_request()
        kept = [({**a, "text": one_line(a["text"].strip().partition("\n")[0], 200)}
                 if i in turn.brief_questions else a) for i, a in enumerate(turn.capture)]
        body = {**self.turn_body(ended), "events": events, "attempt": attempt, "request": request, "sizes": sizes}
        if self.preserve:
            return {**body, "answers": kept}
        _, summary = planner.split_answer(self.history[-1][1])
        complete = room.completed([tuple(e[1:]) for e in events])  # the summary repeats these, which have their own places here

        def brief(answer):
            if answer.get("asked"):
                return answer
            return {"role": "저장된 요약", "text": planner.remember([], "", answer["text"])[0][1] if complete else summary}

        answers = kept[turn.given:]
        return {**body, "provider": self.worked, "answers": [*kept[:turn.given], *map(brief, answers)],
                "helpers": self.helper_usage[:turn.spent],
                **({"blocked": True} if any(a.get("denials") for a in answers) else {})}

    def main_edits(self):
        """Only attempts with full history leave structured files here. Never parse paths out of private progress notes."""
        if self.turn.interrupted_files:
            return {"provider": self.worked, "files": self.turn.interrupted_files}
        return {}

    def shared_reports(self):
        """Like the files, only from attempts with full history."""
        with self.turn.lock:
            shown = {r["author"]["id"] for r in self.turn.capture if r.get("author")}
            reports = [r for r in self.turn.reports if r.get("job") not in shown]
            return {"reports": reports} if reports else {}

    def keep_attempt(self):
        """A failed attempt stays visible after a restart. The finished turn replaces this record. False: it has to wait."""
        if not (self.turn.unfinished and self.pending and self.preserve):
            return True
        return self.record_turns({"open": True, "answers": [], "events": self.recorded(self.lasting_events())[0], "outputs_version": 1,
                                  **self.shared_reports(), **self.main_edits()},
                                 self.journal.rounds + 1)

    def lasting_events(self):
        """Keep the positions of messages folded into the request, without copying their text."""
        joined = self.turn.joined
        first = len(self.pending[0].added) - len(joined)
        positions = {id(e): (e[0], "added", i) for i, e in enumerate(joined, first)}
        return [positions.get(id(e), e) for e in self.chat_events]

    def last_words(self):
        """Some turns end with a progress update instead of an answer."""
        return "\n".join([e[2] for e in self.chat_events[self.turn.attempt:] if e[1] in PROVIDERS][-3:])

    def earlier_answers(self, plan):
        if not plan.added and not plan.dialog:
            return ()
        events = self.lasting_events()
        return handover.before_correction({"request": plan.request, "added": plan.added, "sizes": plan.sizes,
                                           "events": events, "answers": self.capture})

    def stop_helpers(self):
        if self.crew:
            self.crew.finish()
            self.crew = None

    def _clear_turn(self):
        with self._access_lock:
            self.access = modes.SessionAccess(self.journal.scope)
            self.next_access = None
        self.pool.approval = self.pool.validate_access = self.pool.lead = None
        self.pool.full_access = self.pool.native_review = False
        self.turn = TurnRecord()
        self._private_inbox = False
        self.original_request, self.original_added, self.original_sizes = "", [], None
        self.stopped_reason = self.progress_note = self.worked = ""
        self.by_user = False
        self._earlier_turn = None
        self.planned_mode = None
        self._prepared_cli = None
        self.role_turns = RoleTurns()
        self.choices, self.access_lost = {}, False
        self.choices_unread = self.choices_lost = False  # not now, or never again
        # What the user changed since the last request, before this one, and while this one waited for the folder.
        self.picks, self.turn_picks, self.queued_picks = [], [], []
        self.asked = 0  # 1 while a question is answered whose reply is not noted yet
        self.told_missing = set()
        self.sending = []  # messages the user has sent in this turn, in order. Some may not be stored yet.
        self.held = None  # an answer that has to wait for its place among them
        self.preserve = False

    def defer_access(self, selected, journal):
        """Do not mutate the permission object an in-flight worker is validating."""
        with self._access_lock:
            if self.journal is not journal or selected.scope != journal.scope:
                raise ConfigError("승인할 폴더가 바뀌었습니다. 다시 확인하세요.")
            self.next_access = selected if selected.override != self.access.override else None

    @property
    def access_change(self):
        """Pinning the mode already in use needn't delay a message or restart the client."""
        selected = self.next_access
        return selected if selected and selected.override != self.planned_mode else None

    def apply_next_access(self):
        with self._access_lock:
            if self.next_access is None:
                return False
            changed = self.access_change is not None
            self.access, self.next_access = self.next_access, None
            return changed

    @contextlib.contextmanager
    def asking(self, stopped):
        """Several agents may need the user at once. Show one question at a time."""
        while not self._asking.acquire(timeout=.1):
            if stopped():
                raise KeyboardInterrupt
        try:
            yield
        finally:
            self._asking.release()

    def confirm(self, request, pool=None, stopped=None):
        stopped = stopped or self.cancel.is_set
        try:
            with self.asking(stopped):
                if stopped():
                    return None  # withdrawn while another prompt had the floor
                return self._confirm(request, pool or self.pool, stopped)
        except KeyboardInterrupt:
            return None

    def _confirm(self, request, pool, stopped):
        def allowed():
            mode = self.access.mode(self.config(), self.cwd)
            if self.pool.full_access:
                # Claude and Antigravity may still require a one-off decision in
                # full access mode. The CLI remains responsible for hard denials.
                return bool(mode == "full" and request.provider in ("claude", "agy") and not request.for_turn
                            and self.pool.validate_access and self.pool.validate_access())
            return mode in modes.PROMPT_MODES and bool(request.categories)
        granted = allowed()  # reads the settings, and the task may end meanwhile
        if stopped():
            return None
        if not granted:
            self.send_event("progress", {"text": "설정에 따라 추가 권한을 거부했습니다."})
            return None
        worker = pool.hot.get(request.provider)
        identity = self.journal.accounts.get(request.provider)
        repeat_key = None
        if (not self.pool.full_access and request.repeat_id and not request.for_turn and worker and worker.remote and identity
                and self.journal.sid):
            repeat_key = (self.journal.sid, request.provider, identity, worker.remote, worker.key,
                          worker.stage.model, worker.cwd, request.repeat_id)
        ticket = Ticket(request, repeat_key, stopped)
        self.send_event("permission", ticket)
        while not ticket.event.wait(.1):
            if stopped():
                self.send_event("withdrawn", ticket)
                return None
        if stopped():
            return None
        if not ticket.approved:
            return False
        return True if allowed() else None

    def ask_user(self, provider, request, n, count):
        with self.asking(self.cancel.is_set):
            return self._ask_user(provider, request, n, count)

    def _ask_user(self, provider, request, n, count):
        plan, index, results = self.pending
        stage = plan.stages[index]
        before = tuple(self.sending)
        worker = self.pool.hot.get(provider)
        if (not worker or provider != stage.provider or not worker.remote or self.cancel.is_set()):
            raise KeyboardInterrupt
        self.stored(before)
        self.pool.fetch()  # what was sent before this question belongs before it
        self.updates.clear()
        ticket = InputTicket(stage, request, n, count)
        # The question already belongs to this attempt. Only the reply can still be missing.
        entry = dict(at=len(results), question=ticket.question, answer="", multiple=request.multiple)
        first = len(plan.added)
        plan.dialog.append(entry)
        place = len(self.capture)
        if self.turn.private:
            entry["brief"] = True
            self.turn.brief_questions.add(place)
        self.capture.append(dict(ticket.question, unanswered=True))
        self.send_event("inquiry", ticket)
        while not ticket.event.wait(.1):
            # An answer that came a moment before a stop or the end of the client was given all the same.
            if self.cancel.is_set() and ticket.reply(None):
                raise KeyboardInterrupt
            if worker.pipe.proc.poll() is not None and ticket.reply(None):
                raise Interrupted("unfinished", "질문에 대한 답변을 확인할 수 없습니다.")
        if ticket.answer is None:
            raise KeyboardInterrupt
        answer = "\n".join(ticket.answer) or inquiries.SKIPPED

        def note():
            outbox.add(stage.owed, outbox.ANSWER, inquiries.exchange(request.text, ticket.answer),
                       outbox.name(planner.said(plan), self.journal.rounds + 1))
            self.chat_events.append((len(self.capture), "", answer))
            # The second fetch can have collected messages sent before the question appeared.
            plan.added[first:] = [len(plan.dialog) - 1] * (len(plan.added) - first)
            entry["answer"] = answer
            self.capture[place] = ticket.question

        self.asked = 1
        try:
            if self.stored(ticket.after):
                raise KeyboardInterrupt
            self.pool.fetch()  # sent while the question was on its way to the window
        except (KeyboardInterrupt, ConfigError):
            # On stop or a failed read, take_over still needs to put earlier instructions before this answer.
            self.held = note, ticket.after
            raise
        finally:
            self.asked = 0
        note()
        self._save_job("running", route=stage.role)
        if self.pool.validate_access and not self.pool.validate_access():
            raise Interrupted("permission", "작업 권한이 변경됐습니다. 실행 계획을 다시 확인하세요.")
        return ticket.answer

    def _join(self, plan, i, entries, before):
        """Record each addition when it joins the request, even if this attempt cannot be saved yet."""
        owed, at = plan.stages[i].owed, len(self.capture) - before
        known = len(owed)
        texts = super().take_over(plan, i, entries)
        plan.full_inputs.extend([not self.turn.private] * len(texts))
        for text, row in zip(texts, owed[known:]):
            self.turn.joined.append(event := (at, "", text))
            self.turn.queued.append(place := outbox.place(row))
            self.chat_events.extend((event, (at, room.QUEUED, place[1])))
        return texts

    def delivered(self, waiting):
        """The conversation shows a message where the client got it, which can be long after the user sent it."""
        for place in [place for place in self.turn.queued if place not in waiting]:
            self.turn.queued.remove(place)
            self.chat_events.append((len(self.capture), room.DELIVERED, place[1]))

    def take_over(self, plan, i, entries):
        """An answer that the user gave after messages that were still being stored takes its place behind them."""
        owed = plan.stages[i].owed
        start = len(owed)
        held, self.held = self.held, None
        count = 0
        if held:
            note, before = held
            numbers = {message.number for message in before}
            count = max((n for n, (number, _) in enumerate(entries, 1) if number in numbers), default=0)
            self._join(plan, i, entries[:count], before=1)
            note()
        batch = self._join(plan, i, entries[count:], before=self.asked)
        added = [row for row in owed[start:] if row["kind"] == outbox.MESSAGE]
        for (seq, _), row in zip(entries[-len(added):], added):
            self.turn.positions[seq] = outbox.place(row)
        return batch

    def undelivered(self):
        """Inbox acceptance alone does not mean that the client got the message."""
        rows = self.journal.unread
        if self.pending:
            plan, index, _ = self.pending
            rows = [*rows, *plan.stages[index].owed]
        return {outbox.place(row) for row in rows if row["kind"] == outbox.MESSAGE}

    def submitting(self):
        """The window calls this the moment the user sends a message, before it is stored."""
        message = Sending()
        self.sending = [*self.sending, message]
        return message

    def stored(self, messages):
        """Messages keep the order in which the user sent them, also when storing one takes a while.

        Returns those that a stop did not wait for."""
        for done in messages:
            while not done.wait(.05) and not self.cancel.is_set():
                pass
        return [done for done in messages if not done.is_set()]

    def tool_activity(self, provider, action, helper=None):
        if action != "other":
            self.send_event("activity", {"provider": provider, "action": action, "helper": helper})

    def show_step(self, provider, step, job=None):
        """Show what an agent does right now, and keep a short record of it with the conversation."""
        now = time.monotonic()
        key = (job.id if job else "", step["id"])
        steps, events, capture = ((job.records.steps, job.records.events, job.records.capture) if job else
                                  (self.turn.steps, self.chat_events, self.capture))
        since, kept = steps.setdefault(key, (now, {}))
        step["seconds"] = round(now - since, 1)
        step["title"] = self.short_title(step)
        data = {"provider": provider, "helper": job.id if job else "", "role": job.stage.role if job else ""}
        if not kept and len(steps) <= STEPS_KEPT:
            events.append((len(capture), "step", kept))
        kept.update(data, step=compact(step))
        if job:
            self.tell_of(job, "step", {**data, "step": step})
        else:
            self.send_event("step", {**data, "step": step})

    def keep_place(self, notes, ident, stage):
        """Where its line begins. Of several side by side, the first to act would otherwise come first in a reopened chat."""
        with notes.lock:
            if ident not in notes.begun:
                notes.begun.add(ident)
                notes.events.append((len(notes.capture), "begun", {"provider": stage.provider, "helper": ident, "role": stage.role}))

    def follow(self, pool, job):
        """Show a helper's own screen: what it says and writes, next to its steps. Nothing of it goes to another AI from here.

        Returns what to call with its report. Most clients have said that by then."""
        notes, said = job.records, deque(maxlen=SAID_KEPT)
        total = 0

        def show(provider, text):
            data = {"provider": provider, "helper": job.id, "role": job.stage.role, "text": room.public_text(text)}
            notes.events.append((len(notes.capture), "said", data))
            self.tell_of(job, "said", data)

        def says(provider, text):
            nonlocal total
            if text := trim_message(clean(text)):
                said.append(text)
                total += 1
                if total <= SAID_KEPT:
                    show(provider, text)
                # ACP sends everything since its last acknowledged boundary, even after the display limit.
                return provider == "agy"

        def reports(text, *, follows=False):
            """However much it has said before, its report is always there.

            ``follows``: its row in the record carries the report, so the messages it repeats are not kept twice."""
            tail = list(said)
            number = repeated(tail, text)
            unseen = min(number, max(0, total - SAID_KEPT))  # those of them that were too many to show
            if follows:
                number -= unseen
                with notes.lock:  # another one can end at the same moment, and may have said the very same
                    own = [i for i, e in enumerate(notes.events) if e[1] == "said" and e[2]["helper"] == job.id]
                    for i in reversed(own[len(own) - number:]):
                        notes.events.pop(i)
            elif number:
                for message in tail[len(tail) - unseen:]:
                    show(job.stage.provider, message)
            elif text := trim_message(clean(text)):
                show(job.stage.provider, text)
            return number

        pool.on_message = says
        pool.on_draft = lambda provider, text: self.tell_of(job, "draft", {"provider": provider, "helper": job.id, "text": text})
        pool.on_step = lambda provider, step: self.show_step(provider, step, job)
        return reports

    def short_title(self, step):
        """Paths inside the project read better without the project in front of them."""
        base, title = self.workdir, step["title"]
        if step["kind"] in (READ, EDIT):
            names = []
            for name in title.split(", "):
                with contextlib.suppress(ValueError):  # another drive
                    inside = os.path.relpath(os.path.join(base, name.lstrip("/") if re.match(r"/[A-Za-z]:", name) else name), base)
                    name = name if inside.startswith("..") else inside
                names.append(name)
            return ", ".join(names)
        if step["kind"] == COMMAND:
            # The clients often enter the project first, although they are in it already.
            moved = re.match(r"""(?:Set-Location|cd)\s+(?:-LiteralPath\s+)?(['"]?)(.+?)\1\s*(?:;|&&)\s*(?=\S)""", title)
            if moved and os.path.normcase(os.path.normpath(moved[2])) == os.path.normcase(os.path.normpath(base)):
                return title[moved.end():]
        return title

    # --- helpers ------------------------------------------------------------
    @staticmethod
    def _turn_config(cfg, direct):
        """Limit just this request. The user's role choices still apply on return to Nexus."""
        if not direct:
            return cfg
        return {**cfg, "helpers": {role: {"provider": None, "policy": "off"} for role in team.HELPERS}}

    def toolbox(self, cfg, stage, enabled, write, *, retry=False):
        """(the tools of the main AI for this turn, what its conversation would need a new start for)"""
        link = self.journal.links.get(main_key(stage.provider), {})
        tools, search = team.tools(cfg, enabled, stage.provider, write), (team.recall_tool(),)
        if stage.provider != "codex" or not link:
            return (*tools, *search), set()
        # Codex only takes tools when a conversation starts. An older one goes on without the search.
        late, known = team.lacks(cfg, enabled, link, write), link.get("tools")
        if link.get("deferred"):
            models = getattr(self._catalogs.get("codex"), "models", ())
            if any(m.name == stage.model and not m.opens_tools for m in models):
                late.add("definitions")
        if retry:
            # A received report may live only in this interrupted thread. Upgrade optional fields on the next new task.
            late.discard("choices")
        return ((*tools, *search) if late or isinstance(known, list) and team.RECALL in known else tools), late

    def attach_record(self, crew, turn):
        """Capabilities are per turn. Neither callers nor older workers can choose a different chat."""
        journal, note = self.journal, preferences(self.config())["instructions"]
        role_turns = self.role_turns
        previous_edits = self.main_edits()
        # With history off, keep this execution's reports out of the transcript a retry or stop can save later.
        crew.room_reports = turn.reports if self.preserve else []

        def current():
            return (self.journal is journal and self.crew is crew and self.turn is turn and not crew.closed
                    and not self.cancel.is_set())

        def live():
            with turn.lock:
                reports = list(crew.room_reports)
            return {"request": self.original_request, "added": self.original_added, "sizes": self.original_sizes,
                    "answers": list(turn.capture), "events": list(turn.events), "live": True, "reports": reports,
                    **previous_edits}

        def entries(number):
            if current():
                yield journal.rounds + 1, live()
                yield from Archive.searchable(self, number)

        def recall(args):
            if not current():
                return "This chat is no longer available."
            with contextlib.closing(entries(args.get("turn"))) as stream:
                result = room.recall(args, stream)
            return result if current() else "This chat is no longer available."

        def snapshot(shorten=None, role=None, *, source=None, assignment=None):
            # A queued helper sees earlier results when it actually starts, even in a later batch.
            if not current():
                return None
            if not self.preserve or role not in ("code", "docs"):
                role = None
            with contextlib.closing(Archive.recent(self)) as rows:
                said = (row for row in rows if row[1].get("request") not in (None, planner.COMPACT))
                prior = dict(itertools.islice(said, 16 if role else 2))
            if role and journal.rounds > 16:
                with contextlib.suppress(ConfigError):
                    role_turns.include(self, journal, prior, role, current)
            if not current():
                return None
            text = handover.snapshot(note, prior, live(), shorten, role, number=journal.rounds + 1,
                                     source=source, assignment=assignment)
            return text if current() else None

        crew.recall, crew.snapshot = recall, snapshot

        def whole():
            return (current() and not turn.discussion and self.preserve and not turn.recovering and not turn.capture and not self.original_added
                    and not self.original_sizes and 0 < len(self.original_request) <= 1600
                    and room.public_text(self.original_request, strict=True) == self.original_request
                    and not any(kind == "" for _, kind, _ in turn.events))

        crew.whole = whole

    @staticmethod
    def assignments(cfg):
        return {"main": team.main_choice(cfg), "parallel": team.parallel(cfg),
                "reuse_helpers": cfg.get("reuse_helpers") is True,
                "helpers": {role: team.helper_choice(cfg, role) for role in team.HELPERS}}

    def pin_roles(self, cfg):
        # One immutable snapshot per send. Only a known edit from this window can be deferred.
        self._meeting = team.meeting_choice(cfg)
        saved = self.assignments(cfg)
        self._gui_roles = saved, saved
        return saved

    def allow_roles(self, cfg):
        if self._gui_roles:
            self._gui_roles = self._gui_roles[0], self.assignments(cfg)

    def evict_helpers(self, cfg):
        self.idle_helpers.restrict(cfg)

    def _request_config(self):
        with ROLE_LOCK:
            live = self.config()
            pair = self._gui_roles
        if pair and pair[1] != pair[0] and self.assignments(live) == pair[1]:
            # Provider availability, allowed models and access are always checked live.
            return {**live, **pair[0]}
        return live

    def _request_source(self, number, clock, worker):
        """Only a main AI that could read the original may send a public request from this same chat."""
        crew = self.crew
        if self.preserve and crew and crew.can_recall(clock, worker) and number <= self.journal.rounds:
            try:
                with contextlib.closing(Archive.searchable(self, number)) as rows:
                    turn = next((t for n, t in rows if n == number), {})
                if not (turn.get("short") or turn.get("unreadable") or turn.get("request") == planner.COMPACT):
                    words = [s for _, s in room.public_messages(turn, users_only=True, helper=True)]
                    if (words and len(words) <= 16 and sum(map(len, words)) <= 4_000
                            and self.crew is crew and not crew.closed and not self.cancelled()):
                        return number, words
            except ConfigError:
                pass
        raise planner.PlanError("The requested turn is unavailable or too long. No part was started. The call also works without request_turn.")

    def begin_helper(self, raw, clock, worker):
        """Check the main agent's tool call. A helper never holds more access than the main agent."""
        if not any(tool["name"] == team.TOOL for tool in worker.lead.tools):
            raise planner.PlanError("No Nexus helpers are available for this request.")
        cfg = self._request_config()
        lead = worker.stage
        calls, background = team.arguments(raw)
        parts = []

        def models(name):
            # A helper can wait for a seat after selection. Preserve the client that supplied this model.
            call["client"] = app.PreparedClient.current(name)
            return self.catalog(name)

        # Whoever writes a part of this call must be known before its reviewer is chosen.
        for call in sorted(calls, key=lambda c: c["role"] == "review"):
            if not (lead.write and worker.can_write) and call["role"] not in team.READ_ONLY:
                raise planner.PlanError(f"{call['role']}: {team.LOOK_ONLY} Nothing of this call was started.")
            if "request_turn" in call:
                call["source"] = self._request_source(call["request_turn"], clock, worker)
            try:
                stage = team.helper_stage(cfg, call, self.enabled(cfg), models, main=lead.provider,
                                          write=lead.write and worker.can_write,
                                          authors=self.crew.authors(call["files"], parts) if call["role"] == "review" else None)
            except planner.PlanError as exc:
                raise planner.PlanError(f"{call['role']}: {english(str(exc))}\nNothing was started. {team.instead(cfg, call['role'])}") from exc
            call["choice"] = team.helper_choice(cfg, stage.kind)
            call["ask"] = stage.write and worker.asks_edits
            call["reviewed"] = worker.reviewed
            if (raw.get("final") is True and len(raw.get("parts") or []) == 1 and not background
                    and lead.provider in PROVIDERS and stage.kind in ("code", "docs")
                    and "source" not in call and "review" not in worker.lead.always and not self.crew.jobs
                    and self.crew.whole()):
                call["final"] = True
            parts.append((stage, call))
        return sorted(parts, key=lambda part: calls.index(part[1])), background

    def run_helper(self, job):
        """One hand-off, in its own thread and with its own client process."""
        stage, call = job.stage, job.call
        stopped = lambda: job.stop.is_set() or self.cancelled()  # noqa: E731

        def blocked(cfg):
            # Settings may change while waiting for a seat, approval or the shared history.
            choice = team.helper_choice(cfg, stage.kind)
            if choice["policy"] == "off":
                reason = "This role is set to be done by the main AI itself."
            elif stage.provider not in self.enabled(cfg):
                reason = f"{providers.LABELS[stage.provider]}, which is assigned to this role, is off."
            elif not providers.model_allowed(stage.provider, stage.model, cfg["providers"][stage.provider].get("allowed_models")):
                reason = "This model is no longer allowed."
            elif any(choice[k] not in (None, call["choice"][k], getattr(stage, k)) for k in ("provider", "model", "effort")):
                reason = "The user changed the assignment."
            else:
                return False
            job.finish(False, f"{stage.kind}: {reason}\nThis part was not started. {team.instead(cfg, stage.kind)}")
            return True

        cfg = self._request_config()
        if blocked(cfg):
            return
        fallback = team.instead(cfg, stage.kind)
        folder = str(workspace.check(Path(self.cwd), self.journal.output))
        status = providers.probe(stage.provider, folder)
        if stopped():
            return job.halt()
        if not status.ready:
            return job.finish(False, f"{providers.LABELS[stage.provider]}: {english(status.detail)}\n{fallback}")
        if call.get("client") and call["client"].changed(status):
            return job.finish(False, "The CLI changed after this helper was assigned. It did not start.\n" + fallback)

        def active(action):
            if action != "other":
                self.tell_of(job, "activity", {"provider": stage.provider, "action": action, "helper": job.id})

        def approve(request, pool=None):
            """The wait is the user's. Say so in the window and, if it takes long, to the main agent."""
            if stopped():
                return False
            job.asking = time.monotonic()
            active("asking")
            try:
                return self.confirm(request, pool, stopped)
            finally:
                job.asking = 0
                active("working")

        details = call["task"]
        if "source" in call:
            details += f"\n\n[#{call['request_turn']}]\n" + "\n".join(call["source"][1])
        allowed = not call["ask"] or approve(ToolRequest(stage.provider, "delegate", folder, details, "", ("tool",),
                                                        files=tuple(call["files"])))
        if stopped():
            return job.halt()  # an open question was withdrawn, and nobody declined anything
        if allowed is not True:
            reason = ("The user declined this hand-off." if allowed is False else
                      "The current permission settings prevented this hand-off.")
            return job.finish(False, f"{reason}\n{fallback}")

        def account(name, identity, changed):
            job.call["identity"] = identity
            self.send_event("identity", (name, identity))

        def prepare(pool):
            pool.on_account = account
            pool.approval = lambda request: approve(request, pool)
            if stage.provider == "agy" and stage.kind == "research":
                pool.approval = None  # print mode: fixed read-only rules, and its own subagents need no questions
            pool.validate_access = self.pool.validate_access
            # A reviewer stays read-only even when the main agent may do anything.
            pool.full_access = self.pool.full_access and stage.write
            pool.native_review = call["reviewed"]
            pool.free_reading = self.pool.free_reading
            pool.on_tokens = lambda provider, usage: self.tell_of(job, "tokens", {
                "provider": provider, "model": stage.model, "role": stage.role, "helper": job.id, "usage": usage})
            pool.on_activity = lambda provider, action: active(action)
            job.reports = self.follow(pool, job)
            shown = pool.on_step
            def observe(provider, step):
                if edits:
                    edits.step(step)
                shown(provider, step)
            pool.on_step = observe

        seat = job.crew.seat(stage, prepare)
        started = time.monotonic()
        try:
            edits = evidence.Evidence(folder, call["files"]) if stage.write and stage.kind in ("code", "docs") else None
            prompt = team.helper_prompt(stage, call, folder)
            memory = None

            def context(shorten=None):
                return job.crew.snapshot(shorten, stage.kind, source=call.get("source"), assignment=call["task"])

            if getattr(job.crew, "idle", None) and stage.kind in ("code", "docs") and stage.write:
                # A later part of this request often reaches the client that just had these excerpts.
                memory, prompt = helpers.prepare(seat, stage, folder, job.crew.mode, call["choice"],
                                                 job.crew.rules, context, prompt, returning=seat.returning)
            elif getattr(job.crew, "snapshot", None):
                excerpt = context()
                prompt = excerpt + prompt if excerpt is not None else None
            if prompt is None:
                return job.halt()
            if stopped():
                return job.halt()
            cfg = self._request_config()
            if blocked(cfg):
                return
            fallback = team.instead(cfg, stage.kind)
            job.started = True
            result = seat.pool.run(
                stage, folder, seat.journal, status, prompt,
                progress=lambda text: self.tell_of(job, "progress", {"text": text, "provider": stage.provider}),
                timeout=self.timeout, take=lambda close: [], checkpoint=lambda: None, cancelled=stopped)
            if memory and result.ok and not (result.denials or stopped()):
                seat.memory = memory
        finally:
            seat.returning = False
            seat.journal.borrowed = None
            seat.busy = False
        elapsed = time.monotonic() - started
        job.started = result.started
        if result.ok:
            job.reports(result.text)
        result.text = room.public_text(result.text)  # Filter the whole helper report before clipping or forwarding it.
        call["limits"] = result.limits
        if self.preserve and getattr(result, "native", None):
            call["native"] = result.native
        call["answer"] = answer = {**turn_record(stage, result, elapsed), "text": ""}
        # Only what the client reported counts. Nobody reads the answer to guess how it went.
        answer["state"] = ("limited" if result.denials else "done") if result.ok else "stopped" if result.kind == "cancel" else "failed"
        if result.ok:
            if edits and not result.denials and not stopped():
                job.evidence = edits.report(result.files)
            if (call.get("final") and not result.denials and not result.native.get("unconfirmed")
                    and result.text.strip() and len(result.text) <= team.REPORT_LIMIT):
                job.reply_text = room.public_text(result.text, strict=True).strip()
            if getattr(job.crew, "snapshot", None) and result.text:
                # Filter the whole excerpt before shortening it. A clipped tail can lose the
                # key that identifies a multiline credential. The direct reply keeps its wording.
                call["report"] = clip_middle(room.public_text(result.text, strict=True), team.REPORT_LIMIT)
            return job.finish(True, team.report(stage, result, elapsed), answer["files"])
        advice = HELPER_ENDED if result.kind == "cancel" and not self.cancel.is_set() else providers.ADVICE.get(result.kind, "")
        # Without a cause of its own the general explanation is all there is to show.
        shown = result.detail if result.kind == "unfinished" and result.detail else advice
        answer["reason"] = redact(self._reason(result)) if result.kind == "model" else redact(shown)[:300]
        reason = f"{english(advice)} {english(result.detail)}".strip()
        if result.kind == "cancel":
            job.halt(answer["files"])
            if result.text:
                job.text += ("\n\nThis helper answered before its own subagents were stopped:\n"
                             + clip_middle(result.text, team.REPORT_LIMIT))
            return
        warning = "\nSome files may already have changed." if result.started and stage.write else ""
        said = result.text
        for ending in NOTICES:
            said = said.removesuffix(ending)
        said = clip_middle(trim_message(said), 1_500)
        said = f"\nIt said until then:\n{said}\n" if said else ""
        job.finish(False, f"{providers.LABELS[stage.provider]} did not finish: {reason}{warning}{said}\n{fallback}", answer["files"])

    def helper_changed(self, job):
        """Runs on whichever thread moved the job. The window only receives a snapshot."""
        notes = job.records
        if job.state == "done" and not notes.finish_helper(job.id):
            return
        if job.state != "done":  # it can already be running when its first news comes
            self.keep_place(notes, job.id, job.stage)
        data = {"id": job.id, "stage": job.stage, "state": job.state}
        answer = job.call.get("answer")
        if job.state == "done" and answer:
            if job.call.get("report"):
                report = {"job": job.id, "provider": job.stage.provider, "text": job.call["report"]}
                if answer["state"] == "limited":
                    report["state"] = "limited"
                if job.crew.concurrent_files(job):
                    report["concurrent"] = True
                with notes.lock:
                    job.crew.room_reports.append(report)
            data.update(answer=answer, limits=job.call["limits"], identity=job.call.get("identity"))
            # A failed helper cannot vouch for a file. Its files are listed, but never preselected.
            files = notes.files if answer["ok"] else notes.unsure
            files.extend(f for f in answer["files"] if f not in files)
            notes.usage.append(usage_record(answer))
            notes.events.append((len(notes.capture), "helper", {
                "helper": job.id, "provider": job.stage.provider, "role": job.stage.role, "ok": answer["ok"],
                **({"native": job.call["native"]} if job.call.get("native") else {}),
                "state": answer["state"], "usage": dict(answer.get("usage", {})),
                "elapsed": answer["elapsed"], "reason": answer.get("reason", ""), "model": answer["model"],
                "effort": answer["effort"], "files": len(answer["files"]), "changed": answer["files"][:200],
                "task": one_line(room.public_text(job.call["task"]), 200)}))
        elif job.state == "done":
            notes.unstarted.append({"provider": job.stage.provider, "role": job.stage.role, "waiting": True,
                                   "task": one_line(room.public_text(job.call["task"]), 200)})
        self.tell_of(job, "helper", data)

    def tell_of(self, job, event, data):
        """The window hears of a helper only while its task is on. ``crew`` lets it check that once more when it reads this."""
        if job.crew is self.crew:
            self.send_event(event, {**data, "crew": job.crew, "turn": job.records})

    # --- one turn -----------------------------------------------------------
    def consult(self, attempt, folder, status):
        return meeting.Conference(self, attempt.plan, folder, status, self._meeting_clients).discuss()

    def meeting_history(self):
        with contextlib.closing(Archive.recent(self, max(0, self.journal.rounds - 12))) as recent:
            return meeting.history(recent)

    def _finish_attempt(self, attempt, res, elapsed):
        code = super()._finish_attempt(attempt, res, elapsed)
        if code == app.OK and attempt.plan.meeting is not None:
            # The writer already completed its action. A review failure must not
            # turn that action into a pending task or erase the completed answer.
            try:
                review = meeting.Conference(self, attempt.plan, self.workdir, None, self._meeting_clients)
                outcome = review.verify(res)
            except (KeyboardInterrupt, ConfigError, OSError, RuntimeError, ValueError):
                outcome = meeting.INCOMPLETE
            if outcome:
                self.chat_events.append((len(self.capture), "verification", outcome))
                self.send_event("verification", {"text": outcome})
        return code

    def _retry_context(self, plan, i, continuing):
        """Only bridge work the target conversation may not have seen."""
        if not self.turn.recovering:
            return "", None
        key = self.pool.link_key(plan.stages[i])
        attempts = [row for row in plan.spent if row.get("source")]
        since = None
        if continuing:
            if attempts:
                if attempts[-1]["source"] == key:
                    return "", None
            elif sum(link["round"] > self.journal.rounds for link in self.journal.links.values()) < 2:
                return "", None  # before 0.4.1 only the links tell us which clients participated
            known = next((a.get("heard") for a in reversed(attempts) if a["source"] == key), None)
            since = known if type(known) is int and known >= 1 else 1
        commands = sum(a["commands"] for a in attempts if type(a.get("commands")) is int)
        lines = [] if continuing else [app.CONTINUE]
        lines.append("[Nexus · earlier attempts, incomplete record]")
        if commands:
            lines.append(f"Successful commands recorded: {commands}.")
        if plan.progress:
            lines.append(clip_middle(images.named(room.progress_text(plan.progress)), 4_000))
        if self.preserve and (work := room.subwork({"events": self.chat_events})):
            lines.append(images.named(work))
        lines.append("If you cannot tell whether a side effect already happened, ask before repeating it.")
        return "\n".join(lines) + "\n\n", since

    def _prompt(self, plan, i, results):
        continuing = self.continues(plan, i)
        context, since = self._retry_context(plan, i, continuing)
        text = context + super()._prompt(plan, i, results, since=since)
        if plan.meeting is not None:
            text = self.turn.discussion + text
        return text

    def restated(self, plan):
        return questions.restated(plan) if plan.dialog else plan.request

    def recap(self, gap, held=(), *, stage=None):
        """The turns this client missed. The full record says more than the short history."""
        search = self.preserve and team.RECALL in team.offered(self.pool.lead.tools if self.pool.lead else ())
        link = self.journal.links.get(self.pool.link_key(stage), {}) if stage and search else {}
        free = handover.remaining(link, stage.model) if link else None
        with contextlib.closing(Archive.recent(self, self.journal.rounds - gap)) as recent:
            rows = handover.within(recent)
            turns = {n: turn for n, turn in reversed(rows) if turn.get("request") != planner.COMPACT}
            gap -= len(rows) - len(turns)  # 0.4.3 counted /compact as a turn
            pending = [[row for row in held if outbox.place(row)[0] == n] for n in turns]
            return handover.recap(list(turns.values()), gap, pending, numbers=list(turns), search=search,
                                  request=self.last_request, free_tokens=free, tail=recent if not held else ())

    def titled(self, text):
        """The main AI named this chat. The first name stays, and one the user typed always wins."""
        title = one_line(room.public_text(text), 60).strip(" \"'“”‘’`*#.")
        if not title or self.has_title:
            return
        self.has_title = True
        try:
            library = Library(self.store.path, self.cwd)
            with library.journal.connect() as db:
                known = SidebarState.load(db, library.journal.scope).threads.get(self.journal.sid, {})
            if known.get("title") or known.get("auto"):
                return
            library.thread(self.journal.sid, auto=title)
        except ConfigError:
            return  # the first message stays as the name
        self.send_event("titled", {"sid": self.journal.sid, "title": title})

    def remember_attempt(self, plan):
        earlier = self.earlier_answers(plan)
        parts = planner.cut([text for _, text in earlier], 2400)
        plan.completed_at = [[at, len(part)] for (at, _), part in zip(earlier, parts)]
        plan.completed = "\n\n".join(parts) if earlier else handover.completed(self.chat_events)
        plan.progress = self.left_behind(plan)

    def left_behind(self, plan):
        """How far a turn came that did not finish, together with earlier attempts at it."""
        events = [*self.chat_events[self.turn.attempt:], *((0, "helper", h) for h in self.turn.unstarted)]
        text = handover.progress({"stopped": True, "events": events, "files": self.turn_files}, 2_400,
                                 earlier=plan.progress)
        return clip_middle(text, 4_000)

    def drafting(self, provider, text):
        at = self.turn.draft[0] if self.turn.draft else len(self.chat_events)
        self.turn.draft = (at, provider, text) if text else None
        self.send_event("draft", {"provider": provider, "text": text})

    def public_message(self, provider, text):
        """Keep the original for handover. Mask only the copy sent to the window."""
        if not self.pending or len(self.updates) >= 256:
            return
        plan, index, _ = self.pending
        if provider != plan.stages[index].provider or len(text) > planner.MAX_REQUEST:
            return
        text = trim_message(clean(text))
        if not text:
            return
        self.updates.append(text)
        draft, self.turn.draft = self.turn.draft, None
        self.chat_events.insert(draft[0] if draft else len(self.chat_events), (len(self.capture), provider, text))
        self.send_event("message", {"provider": provider, "text": room.public_text(text)})
        return True

    def echoes(self, text):
        return repeated(self.updates, text)

    def mark_complete(self, count=1, *, helper=None):
        """A final message can also reach the checkpoint before a helper or follow-up."""
        for _, kind, _ in reversed(self.chat_events):
            if kind == handover.COMPLETE:
                return
            if kind in PROVIDERS:
                marker = {"messages": count}
                if helper:
                    marker["helper"] = helper
                self.chat_events.append((len(self.capture), handover.COMPLETE, marker))
                self.send_event(handover.COMPLETE, {"messages": count})
                return

    def answered(self, provider, text):
        """A complete answer that the turn does not end with. It counts, also when the user stops at this very moment.

        Some clients send it as a message as well, others only with the result. True: it is in the conversation now."""
        job = getattr(self.crew, "author", None)
        direct = job and job.stage.provider == provider and text == job.reply_text
        text = str(ui(NOTICES[text])) if text in NOTICES else trim_message(clean(text))
        if not self.pending or not text:
            return False
        place, count = len(self.capture), 0 if direct else self.echoes(text)
        self.turn.draft = None
        if not count:
            self.chat_events.append((place, provider, text))
            self.updates.append(text)
            self.send_event("message", {"provider": provider, "text": room.public_text(text)})
        self.mark_complete(count or 1, helper=job.id if direct else None)
        if direct:
            # The completed message now owns the text. The next prompt (including
            # an identical answer) belongs to its own writer.
            with self.turn.lock:
                self.turn.reports[:] = [r for r in self.turn.reports if r.get("job") != job.id]
            self.crew.author = None
            self.updates.clear()
        if self.preserve:
            # Nexus itself may be cut off before the turn ends.
            self.record_turns({"open": True, "answers": [], "events": self.recorded(self.lasting_events())[0], "outputs_version": 1,
                               **self.shared_reports(), **self.main_edits(),
                               "progress": self.left_behind(self.pending[0])}, self.journal.rounds + 1)
        return True

    def settle_messages(self, data):
        """Match protocol echoes only. A repeated phrase is not a duplicate message."""
        self.turn.draft = None
        # Claude's final assistant block can also arrive as a result event.
        # Remove that echo, never an earlier explanation or user turn.
        data["echo"] = left = self.echoes(data["result"].retract or data["answer"]["text"])
        while left:
            at = max(i for i, event in enumerate(self.chat_events) if event[1] == data["answer"]["provider"])
            for i in range(len(self.chat_events) - 1, at - 1, -1):  # one by one: a helper may add an event at any time
                if i == at or self.chat_events[i][1] == handover.COMPLETE:
                    self.chat_events.pop(i)
            left -= 1
        self.updates.clear()

    def _stopped(self, plan, index, reason, uncertain):
        if not self.cancelled():
            self.turn.unfinished = True
            plan.stop_reason = redact(reason)[:1400]
            self.remember_attempt(plan)
            return super()._stopped(plan, index, reason, uncertain)
        self.stop_helpers()
        self.remember_attempt(plan)
        self.by_user = True
        self.end_turn(plan, index)
        return app.CANCELLED

    def _restore_transcript(self, plan, results):
        # Even the first save can be interrupted, before the stage starts.
        before = self.turn
        kept = self.lasting_events() if before.unfinished else []
        answers, events = questions.transcript(plan, results, kept)
        reports = list(before.reports) if before.unfinished else []
        edits = list(before.interrupted_files) if before.unfinished else []  # like the reports, only from attempts with full history
        withheld = [*before.withheld, *(kept[before.attempt:] if before.private else ())] if kept else []
        on_record = before.unfinished and (before.on_record or not before.private and bool(kept[before.attempt:] or reports or edits))
        queued = sorted(place for place in self.undelivered() if place[0] == self.journal.rounds + 1 and place[1])
        known = {said for _, kind, said in events if kind == room.QUEUED}
        events = [*events, *((len(answers), room.QUEUED, said) for _, said in queued if said not in known)]
        self.turn = TurnRecord(events=events, attempt=len(events), capture=[display_answer(r) for r in answers], reports=reports,
                               usage=list(plan.spent), interrupted_files=edits, unfinished=before.unfinished, queued=queued,
                               brief_inputs=[i for i, full in enumerate(plan.full_inputs) if not full],
                               brief_questions={i + d["at"] for i, d in enumerate(plan.dialog) if d.get("brief")},
                               private=not self.preserve, withheld=withheld, on_record=on_record, given=len(answers),
                               spent=len(plan.spent))

    def finish_paused(self, *, silent=False):
        """Let interrupted chats take a new message without retrying a step."""
        if not self.pending:
            raise ConfigError("이어갈 단계가 없습니다.")
        plan, index, results = self.pending
        with self.journal.own():
            self.preserve = preferences(self.config())["history"]
            self.note_request(plan)
            self._restore_transcript(plan, results)
            self.end_turn(plan, index, silent=silent)

    def stays_recorded(self):
        """Ending a task adds nothing to it. What an earlier attempt left in the full record stays there, also if that is off by now."""
        return self.preserve or self.turn.on_record or bool(Archive.attempt(self))  # it can still wait in memory

    def end_turn(self, plan, index, *, silent=False):
        """Finish a user-stopped turn under the existing session lease, with no retry job."""
        if self.unclosed:
            # Recover the earlier task before the snapshot. Retrying this stop must keep its receipts.
            self.collect_due(plan.stages[index])
        before, state = (self.pending, self.history, self.journal.rounds, self.journal.unread, self.journal.blocked), self.journal.state
        links = {key: dict(link) for key, link in self.journal.links.items()}
        preserve, self.preserve = self.preserve, self.stays_recorded()
        try:
            self._end_turn(plan, index)
        except ConfigError:
            # Nothing is stored, so nothing has ended. What was moved into the request stays there.
            self.pending, self.history, self.journal.rounds, self.journal.unread, self.journal.blocked = before
            self.journal.links = links
            self.turn.unfinished = True
            if not self.by_user:  # the task is open again, and its outcome is as unknown as before
                self.unsaved = self.journal.state = state if state in ("uncertain", "waiting") else "paused"
            raise
        finally:
            self.preserve = preserve
        self.turn.unfinished = False  # it is over now, also when storing that took a second try
        self.last_options = {}
        if not silent:
            self.send_event("ended", {"sid": self.journal.sid, "provider": self.worked})

    def _last_participant(self, key):
        """Only the session that finished this turn knows its outcome. Other attempts need a recap."""
        active = {k: v for k, v in self.journal.links.items() if v["round"] > self.journal.rounds}
        if len(active) > 1:
            for other, link in active.items():
                if other != key:
                    link["round"] = self.journal.rounds
            return active.get(key)
        return next(iter(active.values()), None)

    def _leave_unread(self, plan, index):
        journal = self.journal
        earlier, owed = outbox.split(plan.stages[index].owed)
        turn = journal.rounds + 1
        source = next((a["source"] for a in reversed(plan.spent) if a.get("source")), None)
        link = self._last_participant(source)
        if not link:
            # No client has shown that it has the request itself either. A summary may shorten it, so it goes along in full.
            first = planner.split_request(plan.request, plan.sizes)[0]
            owed = [outbox.add([], outbox.MESSAGE, first, outbox.name(0, turn),
                               outbox.SENT if journal.state in ("running", "uncertain") else outbox.WAITING), *owed]
        rows = outbox.carried([*earlier, *planner.unheard(plan, turn, owed)], turn)
        journal.unread = outbox.still_unread(rows, journal.links)
        if link:
            # This conversation counts as knowing the turn from here on. It hears the rest whenever it comes back.
            link.pop("missed", None)
            if rows:
                link["missed"] = [dict(row) for row in rows]

    def _end_turn(self, plan, index):
        journal = self.journal
        self.pool.close(plan.stages[index].provider, force=True)
        self.stop_helpers()
        # Close before draining. A racing enqueue must either be accounted for or fail.
        waiting = journal.incoming(close=True)
        self.take_over(plan, index, waiting)
        self._finish_stop(plan, index)
        self._save_job("paused", consume=waiting[-1][0] if waiting else 0)

    def _finish_stop(self, plan, index):
        journal = self.journal
        self._leave_unread(plan, index)
        earlier = self.earlier_answers(plan)
        progress = room.answer_block(plan.progress)[1] if earlier else plan.progress
        if earlier and progress.startswith("…["):
            progress = handover.progress_notes(self.chat_events, self.turn_files)
        self.history = planner.remember_stopped(self.history, plan, app.STOPPED_TURN, progress, earlier)
        self.last_request = plan.request
        self.pending = None
        journal.rounds += 1
        self.stopped_reason = plan.stop_reason
        self.progress_note = plan.progress
        self.worked = plan.stages[index].provider

    def save_stop(self):
        """On close the client can outlive the app. Store the visible stop under the turn's lease
        without taking the worker's plan or its receipts away. The worker replaces it on return.
        """
        with self._saving:
            pending = self.pending
            if not pending or not self.journal.active:
                return
            saved = copy.copy(self)
            saved._journal = copy.deepcopy(self.journal)
            saved.turn = copy.copy(self.turn)
            saved.turn.events = list(self.chat_events)
            if saved.turn.draft:
                at, provider, text = saved.turn.draft
                saved.chat_events.insert(at, (len(saved.capture), provider, trim_message(clean(text))))
            plan, index, _ = pending
            plan = copy.deepcopy(plan)
            if saved.crew:
                saved.crew.note_stop(plan.stages[index].owed)
            saved.by_user = True
            saved.preserve = saved.stays_recorded()
            saved.remember_attempt(plan)
            saved._finish_stop(plan, index)
            row = copy.deepcopy(saved.final_body(True))
            if self.pending is not pending:
                return  # the worker already has the final record, waiting for this lock
            saved.journal.save("paused", saved.history, None, {})
            self.journal.rev = saved.journal.rev
            self._stop_saved = True
            if row:
                Archive.record(saved.journal, row)

    def _record_result(self, turn, data):
        """Settle a result once, independently of how many times its record needs saving."""
        answer = data["answer"] = {**turn_record(data["stage"], data["result"], data["elapsed"]), "ended": round(time.time())}
        self.settle_messages(data)
        job = getattr(self.crew, "author", None)
        if job and answer["ok"] and answer["text"] == job.reply_text:
            writer = job.call["answer"]
            answer["author"] = {**{k: writer[k] for k in ("provider", "model", "role", "effort")}, "id": job.id}
        if self.preserve and (native := getattr(data["result"], "native", None)):
            turn.events.append((len(turn.capture), "native", {"provider": answer["provider"], "native": native}))
        turn.turn_files = list(answer["files"])
        self.written.update({(answer["provider"], name): True for name in answer["files"]})
        if self.preserve and turn.turn_files:
            # A retry keeps its main provider. Keep edits across attempts, but never attribute
            # an earlier attempt's output to a successful one or count the same path twice.
            if not answer["ok"]:
                turn.interrupted_files = list(dict.fromkeys([*turn.interrupted_files, *turn.turn_files]))
            elif turn.interrupted_files:
                done = set(turn.turn_files)
                turn.interrupted_files = [name for name in turn.interrupted_files if name not in done]
        tracker, turn.tracker = turn.tracker, None
        if tracker:
            try:
                tracker.finish({**answer, "files": [*answer["files"], *turn.files, *turn.unsure],
                                "unsure": [f for f in turn.unsure if f not in answer["files"] and f not in turn.files]})
            except (ConfigError, Ineligible, OSError, RuntimeError, ValueError, TypeError, KeyError):
                self.send_event("warning", {"text": "파일 생성 기록을 저장하지 못했습니다. 파일은 보호됩니다."})
        if data["result"].ok:
            if turn.recovering:
                # The short history needs completed answers from before Retry, without the private progress notes.
                if earlier := handover.completed(turn.events[:turn.attempt]):
                    data["result"].earlier.insert(0, earlier)
                self._last_participant(self.pool.link_key(data["stage"]))
            turn.capture.append(answer)
        elif self.pending:
            # A turn that ends early used its tokens as well. Reopening the chat still has to show them.
            record = usage_record(answer)
            if data["result"].started:
                # Store only counts and the local link key. Never copy command bodies or output.
                plan = self.pending[0]
                missed = [n for row in data["stage"].owed if (t := outbox.place(row))[0] == self.journal.rounds + 1
                          and (n := t[1]) is not None]
                commands = sum(1 for _, kind, event in turn.events[turn.attempt:] if kind == "step"
                               and not event.get("helper") and event["step"]["kind"] == COMMAND
                               and event["step"]["state"] == "ok")
                record.update(source=self.pool.link_key(data["stage"]), heard=min(missed, default=planner.said(plan)),
                              commands=commands)
            turn.usage.append(record)
            self.pending[0].spent = list(turn.usage)

    def notify(self, event, **data):
        if event == "checkpoint":
            # Both belong to this moment. Another message may join before the window reads them.
            data.update(undelivered=self.undelivered(), positions=dict(self.turn.positions))
            self.delivered(data["undelivered"])
        if event == "checkpoint" and self._earlier_turn is not None and data["state"] == "ready":
            # Merely opening the chat never writes a record. Keep the old
            # answer intact when the user actually sends the next message.
            if self.preserve and not self.record_turns(self._earlier_turn):
                self.send_event("warning", {"text": UNRECORDED})
            self._earlier_turn = None
        elif event == "checkpoint" and data["state"] == "ready" and self.unrecorded:
            self.record_turns()  # before the next AI reads what happened
        if event == "stage":
            self.turn.unfinished = False
            self.turn.running = data.pop("attempt")
            if data["stage"].write:
                try:
                    self.turn.tracker = Capture(self.journal, self.cwd, overlapping=self._overlapping or (lambda: False))
                except (ConfigError, Ineligible, OSError, ValueError, RuntimeError):
                    self.send_event("warning", {"text": "생성 파일을 추적할 수 없어 이번 단계의 파일은 자동 선택하지 않습니다."})
        if event == "result":
            turn = self.turn
            if turn.running is None or data.pop("attempt") is not turn.running:
                return
            turn.running = None
            self._record_result(turn, data)
        ended = event == "checkpoint" and data["state"] == "paused" and self.pending is None
        if event == "checkpoint" and (data["state"] == "done" or ended) and (row := self.final_body(ended)):
            if not self.record_turns(row):
                self.send_event("warning", {"text": UNRECORDED})
        self.send_event(event, data)

    def prepare(self, text, options, *, retry=None):
        """Resolve the main agent only. What the request needs is the agent's decision."""
        cfg = self._request_config()
        self.planned_mode = self.access.mode(cfg, self.cwd)
        self._prepared_cli = None
        client = None

        def models(name):
            nonlocal client
            client = app.PreparedClient.current(name)
            return self.catalog(name)

        if retry is None:
            if (options.get("provider"), options.get("model")) == team.MEETING:
                cfg = meeting.settings(cfg, self._meeting)
            plan = team.make_plan(text, cfg, self.enabled(cfg), models, access=self.planned_mode, **options)
        else:
            # The pickers can say "automatic". The saved stage holds the choice that actually ran.
            plan = retry
            stage = plan.stages[0]
            name = team.main_provider(cfg, self.enabled(cfg), stage.provider)
            allowed = cfg["providers"][name].get("allowed_models")
            if stage.model is None:
                # There was no catalog choice. Leave both flags unset, as on the first attempt.
                client = app.PreparedClient.current(name)
                available = stage.effort is None
            else:
                # A failed lookup is different from a successful list without the original model.
                hit = self._catalogs.get(name)
                if isinstance(hit, app.Catalog) and any(item.provisional for item in hit.models):
                    self._catalogs.pop(name, None)
                client = app.PreparedClient.current(name)
                for attempt in range(2):
                    choices = self.catalog(name)
                    if client.changed(app.PreparedClient.current(name)):
                        raise ConfigError(app.PREPARED_CHANGED)
                    available = any((item.name == stage.model or name == "claude" and item.family == stage.model)
                                    and (not stage.effort or stage.effort in item.efforts) for item in choices)
                    if available or any(not item.provisional for item in choices):
                        break
                    self._catalogs.pop(name, None)
                else:
                    raise planner.PlanError("모델 목록을 읽지 못했습니다. 서비스 연결을 확인한 뒤 다시 시도하세요.")
            if not available or not providers.model_allowed(name, stage.model, allowed):
                raise planner.PlanError("처음 사용한 모델이나 추론 강도를 확인할 수 없습니다. 서비스 연결과 모델 설정을 확인한 뒤 다시 시도하세요.")
            stage.write = self.planned_mode != "read"
        # The configured Nexus main can resolve to exactly the same model as a
        # direct pick. Keep the original picker choice, also for retry and /compact.
        direct = team.direct_choice(options.get("provider"), options.get("model"))
        if (options.get("provider"), options.get("model")) == team.MEETING and text != planner.COMPACT:
            self._meeting_clients = meeting.prepare(self, plan, cfg, client, retry is not None)
        elif plan.meeting is not None:
            raise planner.PlanError(meeting.INVALID)
        self._prepared_cli = (plan, client, direct)
        return plan

    def reauthorize(self, plan):
        """Only the permission changed while waiting. Keep the original choice and its CLI check."""
        self.planned_mode = self.access.mode(self.config(), self.cwd)
        plan.stages[0].write = self.planned_mode != "read"
        return plan

    def _approved(self, plan, approved_mode):
        """The client this was prepared with, the settings and the permission. Any of them may have changed in between."""
        prepared, self._prepared_cli = self._prepared_cli, None
        _, client, direct = prepared if prepared and prepared[0] is plan else (plan, None, False)
        if client and client.changed(app.PreparedClient.current(plan.stages[0].provider)):
            raise ConfigError(app.PREPARED_CHANGED)
        cfg, access = self._turn_config(self._request_config(), direct), self.access
        mode = access.mode(cfg, self.cwd)
        if mode != approved_mode or (mode != "read") != plan.writes:
            raise ConfigError("현재 권한으로 변경 작업을 실행할 수 없습니다. 설정 → 권한을 확인하세요.")
        self._rights(self.pool, access, mode)
        prefs = preferences(cfg)
        self.timeout, self.preserve = prefs["timeout"] * 60, prefs["history"]
        return client, cfg, mode

    def _rights(self, pool, access, mode):
        pool.full_access = mode == "full"
        pool.native_review = mode == "auto"
        pool.free_reading = mode != "manual"  # only this mode asks about files outside the folder
        pool.approval = self.confirm if mode in (*modes.PROMPT_MODES, "full") else None
        pool.validate_access = lambda: self.access is access and access.mode(self.config(), self.cwd) == mode

    def peer_rights(self, pool, name):
        """In Assemble nobody writes. What the three read follows the chat, as for a main AI of the same service."""
        pool.free_reading = self.pool.free_reading
        if name == "claude" and self.pool.approval:  # the others read outside the folder without asking
            pool.approval = lambda request: self.confirm(request, pool)

    def start_early(self, checking, choice, catalog):
        """On the chat lane, share only the process. A draft owns no turn, permissions or account receipt."""
        name, _, folder, job = checking
        status = job.result()
        if (self.pending or name in self.pool.hot or self.checking is not checking or not status or not status.fingerprint
                or folder != str(workspace.check(Path(self.cwd), self.journal.output))):
            return
        (provider, model), effort = choice
        cfg = self._turn_config(self.config(), team.direct_choice(provider, model))
        enabled, mode = self.enabled(cfg), self.access.mode(cfg, self.cwd)
        # Do not wait on another CLI lookup. Sending still resolves and verifies the actual selection.
        models = getattr(self._catalogs.get(name) or catalog, "models", ())
        stage = team.main_stage(cfg, enabled, lambda _: models, mode, provider, model, effort)
        if stage.provider != name or (name != "codex" and not status.identity):
            return
        tools, late = self.toolbox(cfg, stage, enabled, stage.write)
        if late:
            return
        pool, journal = copy.copy(self.pool), copy.copy(self.journal)
        journal.accounts = {}
        journal.sid = journal.sid or uuid.uuid4().hex[:12]  # temporary directory only
        self._rights(pool, self.access, mode)
        pool.lead = self._lead(cfg, mode, stage, tools, stage.write, None)
        if name == "agy" and pool.link_key(stage) not in journal.links:
            return  # ACP would create a session on disk.
        pool.run(stage, folder, journal, status, None, lambda _: None, 45, None, None,
                 cancelled=lambda: self.checking is not checking, early=True)
        if name not in pool.hot and self.checking is checking:
            self.checking = None  # After a failed start even the login may be stale.

    def _staff(self, cfg, mode, stage, tools, write, *, compacting=None):
        """The rules and tools for this turn and the crew to answer its calls."""
        turn = self.turn

        def changed(job):
            job.records = turn
            self.helper_changed(job)

        def account(name, identity, changed):
            self.send_event("identity", (name, identity))
            if not changed:
                return
            line = {"kind": "account", "value": name}
            if compacting is None:
                self.chat_events.append((len(self.capture), "picked", line))
            else:
                compacting.append(line)
            self.send_event("account", line)

        self.pool.on_account = account
        self.pool.on_tokens = lambda provider, usage: self.send_event("tokens", {
            "provider": provider, "model": stage.model, "role": stage.role, "helper": None, "usage": usage, "turn": turn})
        self.crew = Crew(self.workdir, self.journal, self.begin_helper, self.run_helper, changed,
                         waiting=lambda idle: self.send_event("waiting", {"idle": idle, "turn": turn}), parallel=team.parallel(cfg),
                         main=stage.provider, written=self.written, instead=lambda roles: team.instead_of(self._request_config(), roles))
        self.pool.lead = self._lead(cfg, mode, stage, tools, write, self.crew)

    def _lead(self, cfg, mode, stage, tools, write, crew):
        instructions = team.standing(preferences(cfg)["instructions"])
        rules = "\n\n".join(filter(None, (team.rules(cfg, self.enabled(cfg), stage.provider, write=write), instructions)))
        listed = getattr(self._catalogs.get(stage.provider), "models", ())
        return Lead(mode, tools, rules, crew, team.always(cfg, write), providers.open_tools(listed, stage.model), instructions)

    def compact(self, plan, picks=(), approved_mode="auto", *, focus="", on_sent=None):
        """The client of this plan shortens its own conversation, the way its command does.

        ``picks``: lines about changed settings that wait for the next request. Returns the record of this run, the limits
        of the client, why nothing was shortened, and the lines that still have to wait."""
        client, cfg, mode = self._approved(plan, approved_mode)
        if self.unsaved or self.held:
            self.save_again()
            if self.unsaved or self.held:
                raise ConfigError(UNSAVED)
        stage, write = plan.stages[0], plan.writes
        tools, _ = self.toolbox(cfg, stage, self.enabled(cfg), write)  # a new conversation for more tools can wait
        lines = []
        self._staff(cfg, mode, stage, tools, write, compacting=lines)
        started = time.monotonic()
        try:
            result, reason = super().compact(stage, client, focus=focus, on_sent=on_sent)
        finally:
            self.stop_helpers()
        if not reason:
            lines.append({"kind": "compact", "value": stage.provider})
        if lines:
            picks = self.leave_lines([*picks, *lines])
        return turn_record(stage, result, time.monotonic() - started), result.limits, reason, picks

    def _keep_links(self):
        try:
            super()._keep_links()
        except Superseded:
            raise
        except ConfigError:
            self.unsaved = self.journal.state  # stored again with whatever else is left

    def leave_lines(self, lines):
        """Add them to the last record, where they are still shown after a restart. Returns those that have to wait for the next."""
        if self.pending:
            if not self.turn.unfinished:
                return lines
            self.chat_events.extend((len(self.capture), "picked", line) for line in lines)
            self.keep_attempt()
            return []
        number = self.journal.rounds
        turn = Archive.turns(self, number - 1, 1)[0].get(number) if self.preserve else None
        if not turn or turn.get("short"):
            return lines
        self.record_turns({**turn, "after": [*(turn.get("after") or ()), *lines]}, number)
        return []

    def execute_gui(self, plan, options, retry=False, confirmed=False, approved_mode="auto", *, picks=()):
        self.unclaimed = None if retry else plan
        client, cfg, mode = self._approved(plan, approved_mode)
        return self.with_writer(plan, lambda: self._run_gui(plan, options, retry, confirmed, client, cfg, mode, picks))

    def _run_gui(self, plan, options, retry, confirmed, client, cfg, mode, picks):
        # Planning, waiting for a writer and the local approval checks can still return the draft.
        if not retry and self.pending:
            self.finish_paused(silent=True)
        self.turn_picks = [*(self.turn_picks if retry else ()), *picks]
        stage, write = plan.stages[0], plan.writes
        enabled = self.enabled(cfg)
        tools, late = self.toolbox(cfg, stage, enabled, write, retry=retry)
        if late:
            self.send_event("warning", {"text": "Codex는 도우미 구성을 대화를 시작할 때만 받습니다. 바뀐 구성을 쓰도록 지금까지의 내용을 "
                                                "전달하고 새 Codex 세션에서 이어갑니다."})
        # Only what really applies to this turn: a read-only chat needs no writer, and one line must not hide another.
        off = team.missing(cfg, enabled, stage.provider, write)
        lines = []
        self.told_missing = {told for told in self.told_missing if told[1] not in enabled}  # off again later is news again
        news = {role: given for role, given in off.items() if given[0] and (role, *given) not in self.told_missing}
        self.told_missing |= {(role, *given) for role, given in news.items()}
        for who, policy in dict.fromkeys(news.values()):
            roles = ", ".join(team.HELPERS[role] for role, given in news.items() if given == (who, policy))
            then = "이 일은 메인 AI가 먼저 물어보고 합니다." if policy == "always" else "이 일은 메인 AI가 직접 합니다."
            lines.append(f"{roles} 역할을 맡긴 {providers.LABELS[who]}이(가) 꺼져 있습니다. {then}")
        if lines:
            self.send_event("warning", {"text": "\n".join(lines)})
        self.last_options = dict(options)
        self.last_request = plan.request
        self.note_request(plan)
        plan.stop_reason = ""
        self.by_user = False
        self.sending = [message for message in self.sending if not message.is_set()]
        if retry != bool(self.pending):
            raise ConfigError("이어갈 단계가 없습니다." if retry else
                              "이어갈 단계가 있습니다. 먼저 이어서 실행하거나 새 대화를 열어 주세요.")
        index, results = self.pending[1:] if retry else (0, [])
        self.worked = stage.provider
        self._restore_transcript(plan, results)
        self.turn.recovering = retry and bool(plan.progress or self.journal.state == "uncertain"
                                              or any(row.get("source") for row in plan.spent)
                                              or any(link["round"] > self.journal.rounds for link in self.journal.links.values()))
        if late:
            self.journal.links.pop(main_key(stage.provider), None)  # the next one takes over with a summary
        self.chat_events.extend((len(self.capture), "picked", picked) for picked in self.queued_picks)
        self.queued_picks = []
        self._staff(cfg, mode, stage, tools, write)
        self.attach_record(self.crew, self.turn)
        if plan.meeting is not None:
            self.meeting_instructions = preferences(cfg)["instructions"]
        if cfg.get("reuse_helpers") is True and self.preserve and write and mode != "full" and not retry:
            self.crew.mode = mode
            self.crew.rules = digest(preferences(cfg)["instructions"])
            self.idle_helpers.restrict(cfg, mode=mode, rules=self.crew.rules)
            self.crew.idle = self.idle_helpers
        else:
            self.idle_helpers.clear()
        code = None
        try:
            code = self._run_plan(plan, index, results, client, confirmed)
            return code
        finally:
            self.stop_helpers()
            if code != app.OK or self.cancelled():
                self.idle_helpers.clear()
            elif cfg.get("reuse_helpers") is True:
                try:
                    self.evict_helpers(self.config())
                except ConfigError:
                    self.idle_helpers.clear()
            if not self.keep_attempt():
                self.send_event("warning", {"text": UNRECORDED})

    def open_saved(self, sid):
        self.restore(sid)
        if self.pending and self.pending[0].request == planner.COMPACT:
            # 0.4.3 kept a compaction that did not work out as a task to retry, and noted it as known to its client.
            self.pending, self.last_options, self.journal.state = None, {}, "done"
            for link in self.journal.links.values():
                link["round"] = min(link["round"], self.journal.rounds)
        self.choices = self.read_choices(self)
        self.access.recall(self.choices.get("access"), self.cwd)
        # A permission was picked, but it can't be read or no longer fits. It may have been a strict one.
        lost = "model" not in self.choices or self.choices.get("access", self) is not None and self.access.override is None
        self.access_lost = self.choices_unread or (bool(self.choices) and lost)
        self.choices_lost = not self.choices_unread and bool(self.choices) and "model" not in self.choices
        if self.access_lost:
            self.access.select("read", self.cwd)
        if self.pending and (kept := Archive.attempt(self)):
            self.turn.events, self.turn.unfinished = kept["events"], True
            if isinstance(kept.get("files"), list) and kept.get("provider") == self.pending[0].stages[self.pending[1]].provider:
                # A compact marker can save this attempt again before its author runs another turn.
                self.worked = kept["provider"]
                self.turn.interrupted_files = [name for name in kept["files"] if isinstance(name, str) and name]
                self.written.update({(kept["provider"], name): True for name in self.turn.interrupted_files})
            if isinstance(kept.get("reports"), list):
                self.turn.reports = kept["reports"]
            if not self.pending[0].stop_reason and isinstance(kept.get("progress"), str):
                self.pending[0].progress = kept["progress"]  # Nexus was cut off before it could note this with the task
        turns, missing = Archive.read(self)
        for turn in turns:
            made = [a for a in turn["answers"] if isinstance(a, dict)]
            if turn.get("provider") in PROVIDERS:
                made.append(turn)
            made += [{**e[2], "files": e[2].get("changed")} for e in turn.get("events") or ()
                     if e[1] == "helper" and isinstance(e[2], dict)]
            self.written.update({(a.get("provider"), name): True for a in made if isinstance(a.get("files"), list)
                                 for name in a["files"] if isinstance(name, str)})
        if self.pending and questions.legacy(self.pending):
            # Earlier versions split a request into fixed steps. Keep what was
            # said and let the main agent answer the next message instead.
            plan, index, results = self.pending
            waiting = plan.waiting
            last = waiting["question"]["text"] if waiting else results[-1]["text"] if results else app.STOPPED_TURN
            self.history = planner.remember(self.history, plan.request, planner.show_verdict(last))
            if turns:
                self._earlier_turn = turns[-1]
                if not waiting:
                    turns[-1].update(stopped=True, provider=plan.stages[index].provider)
            self.journal.rounds += 1
            self.journal.state = "done"
            self.pending = None
            self.last_options = {}
        self.has_title = bool(self.journal.rounds)  # the user knows this chat by the name it has
        return turns, missing

    def close_clients(self, provider=None):
        """Release idle helpers too when permissions, login or the CLI itself change."""
        super().close_clients(provider)
        if provider is None:
            self.idle_helpers.clear()
        else:
            self.idle_helpers.close_provider(provider)

    def maintain(self, who, *, install=False):
        if who == "auto":
            self.auto_update()
            return None
        self.close_clients(who)
        self._catalogs.pop(who, None)
        from nexus_terminal.config import file_lock
        try:
            with file_lock(self.store.path.with_name(self.store.path.name + ".update-lock"), 0):
                return providers.install(who) if install else providers.update(who, self.cwd)
        except TimeoutError:
            raise ConfigError("다른 창에서 업데이트를 진행 중입니다.") from None


class Dispatch(QObject):
    """Serialize library changes, isolate each chat's CLI state and deliver results on Qt."""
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

    def submit(self, action, done, info=False, *, lane=None):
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

        return (self.info if info else lane or self.lane).submit(run)

    @Slot(int, object, object)
    def deliver(self, job, result, error):
        callback = self.callbacks.pop(job, None)
        if callback and not self.closed:
            callback(result, error)

    def shutdown(self):
        self.closed = True
        self.callbacks.clear()
        self.info.shutdown(wait=False, cancel_futures=True)
        # A just-finished answer or a just-opened chat can still have a pending
        # read marker. Drain ordered library work even when its UI has closed.
        self.lane.shutdown(wait=False)


def available_models(name, folder, store_path, refresh=False, recent=None):
    if not ConfigStore(store_path).load()["providers"][name]["enabled"]:
        return None
    stat = providers.probe(name, folder, refresh=True) if refresh else providers.probe(name, folder)
    models = []
    if stat.ready and ConfigStore(store_path).load()["providers"][name]["enabled"]:
        if (recent and stat.fingerprint and recent.fingerprint == stat.fingerprint
                and (not recent.client_version or recent.client_version == stat.version)):
            models = recent.models  # planning already read this version's list
        else:
            models = providers.catalog(name, folder)
        version = providers.compatibility.checked_version(name, stat.fingerprint)
        if ((stat.fingerprint and stat.fingerprint != app.installed_cli(name))
                or (version and stat.version and version != stat.version)):
            # Neither the connection nor its model list describes the installed program now.
            stat = providers.Status(name, "unknown", providers.compatibility.CHANGED)
            models = []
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


def effort_label(key):
    return "XHigh" if key == "xhigh" else key.capitalize()


def model_used(model, effort):
    """Model and effort as the client names them. Antigravity's names end with the effort already."""
    model, effort = str(model or ""), str(effort or "")
    return " · ".join(filter(None, (model, effort if effort and not model.endswith("-" + effort) else "")))


def main_choice(cfg, choice=(None, None)):
    """What a composer selection resolves to, or the selection itself when nothing is ready."""
    try:
        return team.selection(cfg, [p for p in PROVIDERS if cfg["providers"][p]["enabled"]], *choice)[:2]
    except planner.PlanError:
        return tuple(choice)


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
