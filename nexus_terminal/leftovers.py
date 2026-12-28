"""Records that Nexus itself created inside the official clients, and tidying them up.

Every such record is noted here when it is made. Only a noted record is ever removed, and only
when no chat in Nexus continues it any more. What the user did in a client is never noted.
"""
from __future__ import annotations

from contextlib import closing, suppress
import os
from pathlib import Path
import re
import sqlite3
import stat
import time

from . import __version__, agy_acp, process, providers, scratch, workspace
from .config import ConfigError, base_dir, file_lock
from .sessions import seal, unseal, valid_id
from .transport import Interrupted, Pipe

WAIT = 25  # seconds
AGE = 6 * 3600  # seconds. A new conversation is linked to its chat long before that.
BEGAN = time.time()
BRIEF = "helper"  # marks the record of a helper. No chat ever continues it, so it need not grow old first.
_NOTE = re.compile(r"(codex|claude|agy)-(.+)")
_spent = set()  # records of helpers that were stopped, for ``sweep``


def folder():
    return base_dir() / "made"


def note(provider, ident, base="", brief=False):
    """``base`` is the empty conversation that a hidden Codex one hangs on. It goes together with it."""
    if valid_id(ident):
        with suppress(OSError):  # without a note the record simply stays
            folder().mkdir(parents=True, exist_ok=True, mode=0o700)
            (folder() / f"{provider}-{ident}").write_text(f"{base} {BRIEF}" if brief else base, encoding="ascii")
            if base:
                done(provider, base)


def _content(file):
    """(the conversation it hangs on, whether it was a helper's)"""
    base, _, mark = file.read_text(encoding="ascii").partition(" ")
    return base, mark == BRIEF


def spent(provider, ident):
    """A helper was stopped before it could remove its own record."""
    _spent.add((provider, ident))


def take_spent():
    """What ``sweep`` can remove now."""
    out = tuple(_spent)
    _spent.difference_update(out)
    return out


def noted(provider, ident):
    return (folder() / f"{provider}-{ident}").exists()


def retire_chat(db, journal, sid, saved):
    """Queue only this chat's dedicated ACP folders, in the transaction deleting the chat.

    The first shared release reused a whole project's profile. Since 0.4.1 a shared
    main chat has a different directory for each access level, with its ID in the key.
    A matching native conversation must actually exist in that directory.
    """
    with suppress(ConfigError, OSError, RuntimeError, KeyError, TypeError, AttributeError, ValueError):
        data = unseal(saved)
        if data["id"] != sid or data["scope"] != journal.scope:
            return
        ids = {v["id"] for v in data["links"].values() if v.get("chat_home") is True and valid_id(v["id"])}
        if not ids:
            return
        cwd = workspace.check(journal.project, data.get("output"))
        for write, full in ((False, False), (True, False), (True, True)):
            path = agy_acp.client_folder(cwd, write=write, web=True, full=full, shared=True, chat_id=sid)
            with suppress(OSError):
                stamp = workspace.directory(path)
                records = path / "antigravity-cli" / "conversations"
                with workspace.pin(records, workspace.directory(records)):
                    if not any(p.stem in ids and _regular(p.lstat()) for p in records.glob("*.db")):
                        continue
                ticket = seal({"scope": journal.scope, "sid": sid, "name": path.name, "at": time.time(), "stamp": stamp})
                db.execute("CREATE TABLE IF NOT EXISTS retired_agy (name TEXT PRIMARY KEY, ticket BLOB NOT NULL)")
                db.execute("INSERT OR REPLACE INTO retired_agy VALUES (?,?)", (path.name, ticket))


def _linked(retired=None):
    """Every conversation some chat continues, in all folders. An unreadable chat stops the cleanup."""
    found = set()
    for db in (base_dir() / "sessions").glob("*/sessions.db"):
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=4)) as conn:
            for (data,) in conn.execute("SELECT data FROM sessions"):
                found.update(link["id"] for link in unseal(data)["links"].values())
            if retired is not None and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='retired_agy'").fetchone():
                for name, ticket in conn.execute("SELECT name,ticket FROM retired_agy"):
                    retired[name] = (db, ticket)
    return found


def sweep(recycle, names, now=()):
    """Remove what no chat needs, only in the services in ``names``: the ones the user has switched on.

    ``now`` names the records of a chat the user has just deleted, also from before Nexus took notes.
    """
    try:
        folder().mkdir(parents=True, exist_ok=True, mode=0o700)
        with file_lock(folder() / "sweep.lock", 30 if now else 0):
            retired = {}
            linked, old = _linked(retired), time.time() - AGE
            due = {"codex": [], "claude": [], "agy": []}
            for provider, ident in now:
                if ident not in linked and not noted(provider, ident):
                    due[provider].append(ident)
            for file in folder().iterdir():
                match = _NOTE.fullmatch(file.name)
                if match and match[2] not in linked and (match.groups() in now or file.stat().st_mtime < (
                        BEGAN if _content(file)[1] else old)):
                    due[match[1]].append(match[2])
            for provider, work in (("codex", _codex), ("claude", _claude), ("agy", _agy)):
                if provider not in names:
                    continue
                with suppress(ConfigError, Interrupted, providers.CliMissing, OSError, KeyError, TypeError, ValueError, AttributeError):
                    work(due[provider], linked, old, retired if provider == "agy" else recycle)
    except (ConfigError, TimeoutError, OSError, sqlite3.Error, KeyError, TypeError, ValueError, AttributeError):
        pass  # the next start tries again


def done(provider, ident):
    (folder() / f"{provider}-{ident}").unlink(missing_ok=True)


class _Codex:
    """An app server that only manages records. It asks no model."""

    def __init__(self):
        self.pipe, self.count = Pipe([*providers.command("codex"), "app-server", "--stdio"], str(base_dir()), "codex"), 0
        try:
            self.call("initialize", {"clientInfo": {"name": "nexus_desktop", "version": __version__},
                                     "capabilities": {"experimentalApi": True}})
            self.pipe.send({"method": "initialized", "params": {}})
        except BaseException:
            self.pipe.close(force=True)
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.pipe.close(force=True)

    def call(self, method, params):
        self.count += 1
        self.pipe.send({"id": self.count, "method": method, "params": params})
        limit = time.monotonic() + WAIT
        while (left := limit - time.monotonic()) > 0:
            msg = self.pipe.receive(left)
            if msg.get("id") == self.count and "method" not in msg:
                if not isinstance(msg.get("result"), dict):
                    raise ConfigError(str((msg.get("error") or {}).get("message") or ""))
                return msg["result"]
            if "method" in msg and "id" in msg:
                self.pipe.send({"id": msg["id"], "error": {"code": -32601, "message": "Unsupported"}})
        raise ConfigError("timeout")


def _codex(due, linked, old, _):
    finished = folder() / "earlier-codex"
    if not due and finished.exists():
        return
    with _Codex() as client:
        for ident in due:
            if not noted("codex", ident):  # the user may have gone on with it in Codex, where it was visible
                with suppress(ConfigError):
                    client.call("thread/archive", {"threadId": ident})
                continue
            base, _ = _content(folder() / f"codex-{ident}")
            if _deleted(client, ident) and (not valid_id(base) or _deleted(client, base)):
                done("codex", ident)
        if not finished.exists() and _earlier(client, linked, old):
            finished.touch()


def _deleted(client, ident):
    try:
        client.call("thread/delete", {"threadId": ident})
    except ConfigError as exc:  # in use, unless it is gone already
        return "no rollout found" in str(exc)
    return True


def _earlier(client, linked, old):
    """Earlier versions left visible records without a note. Those are archived, so they can come back."""
    cursor, complete = None, True
    rows = []
    while True:
        page = client.call("thread/list", {"limit": 100, "sortKey": "updated_at", "useStateDbOnly": True,
                                           **({"cursor": cursor} if cursor else {})})
        rows += page["data"]
        cursor = page.get("nextCursor")
        if not cursor or not page["data"]:
            break
    for row in rows:
        if (str(row.get("originator") or "") not in ("nexus_terminal", "nexus_desktop") or row["id"] in linked
                or noted("codex", row["id"])):
            continue
        if row["updatedAt"] > old:
            complete = False
            continue
        with suppress(ConfigError):
            client.call("thread/archive", {"threadId": row["id"]})
    return complete


def _claude(due, linked, old, recycle):
    base = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    folders = list(base.iterdir()) if base.is_dir() else []
    for ident in due:
        # The conversation and what its subagents wrote, whichever folder it began in.
        found = [p for d in folders for p in (d / f"{ident}.jsonl", d / ident) if p.exists()]
        if all(recycle(path) for path in found):
            done("claude", ident)


def _agy_file(folder, ident):
    return folder / "antigravity-cli" / "conversations" / f"{ident}.db"


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not workspace.linked(info)


def _agy(due, linked, old, retired):
    for ident in due:
        if _agy_file(Path.home() / ".gemini", ident).exists():
            process.capture([*providers.command("agy"), "conversations", "clean", "--yes", ident], str(base_dir()),
                            providers.run_env("agy"))
        if not _agy_file(Path.home() / ".gemini", ident).exists():
            done("agy", ident)
    root = base_dir() / "agy"
    if not root.is_dir():
        return
    with workspace.pin(root, workspace.directory(root)):
        for home in root.iterdir():
            with suppress(OSError, ConfigError, RuntimeError, sqlite3.Error, KeyError, TypeError, ValueError):
                stamp = workspace.directory(home)
                with workspace.pin(home, stamp):
                    # A worker in another window can still be open between prompts.
                    for marker in home.iterdir():
                        if not marker.name.startswith(".nexus-active-"):
                            continue
                        if not _regular(marker.lstat()):
                            raise OSError
                        with file_lock(marker, 0, existing=True):
                            pass
                    if home.name not in retired:
                        _agy_sessions(home, linked, old)
                        continue
                    db, ticket = retired[home.name]
                    record = unseal(ticket)
                    if (record["scope"] != db.parent.name or record["name"] != home.name
                            or record["stamp"] != stamp or record["at"] >= old):
                        continue
                    if not _unused(home, linked, old):
                        continue
                with closing(sqlite3.connect(f"{db.as_uri()}?mode=rw", uri=True, timeout=1)) as conn, conn:
                    conn.execute("BEGIN IMMEDIATE")
                    if conn.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                        continue
                    if not conn.execute("SELECT 1 FROM retired_agy WHERE name=? AND ticket=?", (home.name, ticket)).fetchone():
                        continue
                    if conn.execute("SELECT 1 FROM sessions WHERE id=?", (record["sid"],)).fetchone():
                        continue
                    scratch.empty_owned(home, stamp)
                    if workspace.directory(home) == stamp:
                        home.rmdir()  # only if empty; partial cleanups keep their ticket
                        conn.execute("DELETE FROM retired_agy WHERE name=? AND ticket=?", (home.name, ticket))


def _unused(home, linked, old):
    """A second client record in this directory may still be linked, new or in use."""
    client = home / "antigravity-cli"
    if not os.path.lexists(client):
        return True  # retry after a partial removal
    with workspace.pin(client, workspace.directory(client)):
        records = client / "conversations"
        if not os.path.lexists(records):
            return True
        with workspace.pin(records, workspace.directory(records)):
            for p in records.iterdir():
                if p.suffix.lower() == ".db":
                    info = p.lstat()
                    if not _regular(info) or not valid_id(p.stem) or p.stem in linked or info.st_mtime >= old:
                        return False
            return True


def _agy_sessions(home, linked, old):
    """Shared and legacy profiles keep their settings. Only expire individual conversations."""
    client = home / "antigravity-cli"
    records = client / "conversations"
    with workspace.pin(client, workspace.directory(client)), workspace.pin(records, workspace.directory(records)):
        for file in records.glob("*.db"):
            ident = file.stem
            if valid_id(ident) and ident not in linked and file.lstat().st_mtime < old:
                with suppress(OSError):
                    for extra in ("", "-wal", "-shm"):
                        file.with_name(file.name + extra).unlink(missing_ok=True)
                notes = client / "annotations"
                with suppress(OSError), workspace.pin(notes, workspace.directory(notes)):
                    (notes / f"{ident}.pbtxt").unlink(missing_ok=True)
                brain = client / "brain"
                with suppress(OSError), workspace.pin(brain, workspace.directory(brain)):
                    target = brain / ident
                    scratch.empty_owned(target, workspace.directory(target))
                    target.rmdir()
