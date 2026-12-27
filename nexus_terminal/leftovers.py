"""Records that Nexus itself created inside the official clients, and tidying them up.

Every such record is noted here when it is made. Only a noted record is ever removed, and only
when no chat in Nexus continues it any more. What the user did in a client is never noted.
"""
from __future__ import annotations

from contextlib import closing, suppress
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time

from . import __version__, process, providers
from .config import ConfigError, base_dir, file_lock
from .sessions import unseal, valid_id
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


def _linked():
    """Every conversation some chat continues, in all folders. An unreadable chat stops the cleanup."""
    found = set()
    for db in (base_dir() / "sessions").glob("*/sessions.db"):
        with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=4)) as conn:
            for (data,) in conn.execute("SELECT data FROM sessions"):
                found.update(link["id"] for link in unseal(data)["links"].values())
    return found


def sweep(recycle, names, now=()):
    """Remove what no chat needs, only in the services in ``names``: the ones the user has switched on.

    ``now`` names the records of a chat the user has just deleted, also from before Nexus took notes.
    """
    try:
        folder().mkdir(parents=True, exist_ok=True, mode=0o700)
        with file_lock(folder() / "sweep.lock", 30 if now else 0):
            linked, old = _linked(), time.time() - AGE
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
                    work(due[provider], linked, old, recycle)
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


def _agy(due, linked, old, recycle):
    for ident in due:
        if _agy_file(Path.home() / ".gemini", ident).exists():
            process.capture([*providers.command("agy"), "conversations", "clean", "--yes", ident], str(base_dir()),
                            providers.run_env("agy"))
        if not _agy_file(Path.home() / ".gemini", ident).exists():
            done("agy", ident)
    # Client folders that belong to Nexus alone. Helpers leave a conversation there each time.
    for file in (base_dir() / "agy").glob("*/antigravity-cli/conversations/*.db"):
        ident, client = file.stem, file.parent.parent
        if valid_id(ident) and ident not in linked and file.stat().st_mtime < old:
            with suppress(OSError):
                for extra in ("", "-wal", "-shm"):
                    file.with_name(file.name + extra).unlink(missing_ok=True)
                (client / "annotations" / f"{ident}.pbtxt").unlink(missing_ok=True)
                shutil.rmtree(client / "brain" / ident, ignore_errors=True)
