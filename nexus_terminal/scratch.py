"""Private scratch for a Nexus worker. A lease is the only authority to clean it."""
from __future__ import annotations

from contextlib import ExitStack, suppress
import os
from pathlib import Path
import re
import stat
import time
import uuid

from .config import PROVIDERS, ConfigError, base_dir, file_lock
from .sessions import seal, unseal
from .workspace import NAME, directory, linked, pin, stamp


_FAILURE = (OSError, RuntimeError, ValueError, TypeError, KeyError, ConfigError)
_TOKEN = re.compile(r"(claude|codex|agy)-[0-9a-f]{20}")
_PROFILES = ("cdp-", "playwright_chromiumdev_profile-", "puppeteer_dev_chrome_profile-", "scoped_dir")
_PRIVATE = ".nexus-tmp"


def _local():
    appdata = base_dir().parent
    if not appdata.is_absolute() or str(appdata).startswith(("//", "\\\\")):
        raise OSError("No local storage")
    return appdata / "Temp" / "NexusWork" / "runs"


def _registry():
    return base_dir() / "scratch-v1"


def _make(path, hidden=False):
    path.mkdir(mode=0o700, exist_ok=True)
    key = directory(path)
    if os.name == "nt":
        import ctypes
        attrs = path.lstat().st_file_attributes
        extra = stat.FILE_ATTRIBUTE_NOT_CONTENT_INDEXED | (stat.FILE_ATTRIBUTE_HIDDEN if hidden else 0)
        if attrs & extra != extra:
            set_attrs = ctypes.WinDLL("kernel32", use_last_error=True).SetFileAttributesW
            set_attrs.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
            if not set_attrs(str(path), attrs | extra):
                raise ctypes.WinError(ctypes.get_last_error())
    return key


def empty_owned(path, key, *, profiles_only=False, depth=0):
    """Never traverse a link or remove a shared file. Leave busy items for the next sweep."""
    if depth > 80:
        return
    with pin(path, key), os.scandir(path) as entries:
        for entry in entries:
            child = Path(entry.path)
            try:
                # DirEntry.stat() reports zero for file IDs and link counts on Windows.
                info = child.lstat()
                if linked(info):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if profiles_only:
                        if not entry.name.startswith(_PROFILES):
                            continue
                        with pin(child, stamp(info)):
                            if not ((child / "Default" / "Preferences").is_file()
                                    or (child / "Local State").is_file()):
                                continue
                    empty_owned(child, stamp(info), depth=depth+1)
                    if directory(child) == stamp(info):
                        child.rmdir()  # empty only, including after races and partial failures
                elif not profiles_only and stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    child.unlink()
            except _FAILURE:
                continue


def _clean(data, token, *, profiles_only=False):
    if (not isinstance(data, dict) or data.get("v") != 1 or not _TOKEN.fullmatch(token)
            or data.get("token") != token):
        return False
    base = Path(data["parent"])
    if not base.is_absolute() or str(base).startswith(("//", "\\\\")):
        return False
    if base.name == _PRIVATE:
        if not NAME.fullmatch(base.parent.name):
            return False
    elif base.parent != _local() or not re.fullmatch(r"[0-9a-f]{10}-[0-9a-f]{12}", base.name):
        return False
    target = base / token
    try:
        with pin(base, data["parent_id"]):
            empty_owned(target, data["id"], profiles_only=profiles_only)
            if profiles_only:
                return False
            if directory(target) != data["id"]:
                return False
            target.rmdir()
    except FileNotFoundError:
        if os.path.lexists(target):
            return False
    # The parent can hold other live workers. Never recursively remove it.
    with suppress(*_FAILURE):
        if directory(base) == data["parent_id"]:
            base.rmdir()
    return True


def _forget(path, expected):
    with suppress(*_FAILURE):
        info = path.lstat()
        if not linked(info) and stat.S_ISREG(info.st_mode) and stamp(info) == expected:
            path.unlink()


class Scratch:
    """One unique TEMP per process lifetime, including all its follow-up turns."""

    def __init__(self, journal, provider, env, write):
        self.lease = ExitStack()
        self.record = None
        env.pop("NEXUS_WORKER_TEMP", None)
        if not journal or not journal.sid or provider not in PROVIDERS:
            return
        # The registry lives outside the workspace. Cleanup never searches arbitrary Temp folders.
        try:
            if not re.fullmatch(r"[0-9a-f]{12}", journal.sid):
                return
            index = _registry()
            index.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory(index)
            if write and journal.output and os.name == "nt":
                from .workspace import check
                chat = check(journal.project, journal.output).parent
                parent = chat / _PRIVATE
                parent_id = _make(parent, True)
            else:
                local = _local()
                local.mkdir(parents=True, exist_ok=True, mode=0o700)
                directory(local)
                parent = local / (journal.scope[:10] + "-" + journal.sid)
                parent_id = _make(parent)
            self.token = provider + "-" + uuid.uuid4().hex[:20]
            self.ticket = index / (self.token + ".lease")
            self.ticket.touch(exist_ok=False)
            self.ticket_id = stamp(self.ticket.lstat())
            stream = self.lease.enter_context(file_lock(self.ticket, .3, existing=True))
            path = parent / self.token
            with pin(parent, parent_id):
                path.mkdir(mode=0o700)
                key = directory(path)
            record = {"v": 1, "token": self.token, "parent": str(parent),
                      "parent_id": parent_id, "id": key}
            stream.write(seal(record))
            stream.flush()
            os.fsync(stream.fileno())
            self.record = record
            if provider == "claude":
                # Keep Claude's resumable scratchpad at the same stable, provider-owned location.
                native = os.environ.get("CLAUDE_CODE_TMPDIR") or env.get("TEMP")
                if native:
                    env["CLAUDE_CODE_TMPDIR"] = native
            env.update(dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(path)))
            # An explicit child-only path also works when a CLI sets its own TMPDIR.
            env["NEXUS_WORKER_TEMP"] = str(path)
        except _FAILURE:
            self.lease.close()
            if hasattr(self, "ticket_id"):
                _forget(self.ticket, self.ticket_id)
            # An unavailable scratch root never grants permission to clean the fallback.

    def idle(self):
        if self.record:
            with suppress(*_FAILURE):
                _clean(self.record, self.token, profiles_only=True)

    def close(self):
        done = False
        try:
            if self.record:
                with suppress(*_FAILURE):
                    done = _clean(self.record, self.token)
        finally:
            self.record = None
            self.lease.close()
        if done:
            _forget(self.ticket, self.ticket_id)


def sweep(limit=64):
    """Retry abandoned workers only. Each open app/CLI holds its own OS lease."""
    count = 0
    try:
        index = _registry()
        deadline = time.monotonic() + 2
        with pin(index, directory(index)), os.scandir(index) as entries:
            for entry in entries:
                if count >= limit or time.monotonic() >= deadline:
                    break
                path = Path(entry.path)
                if path.suffix != ".lease" or not _TOKEN.fullmatch(path.stem):
                    continue
                try:
                    info = path.lstat()
                    if linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
                        continue
                    with file_lock(path, 0, existing=True) as fh:
                        fh.seek(0)
                        if _clean(unseal(fh.read(16385)), path.stem):
                            count += 1
                        else:
                            continue
                    _forget(path, stamp(info))
                except _FAILURE:
                    continue
    except _FAILURE:
        pass
    return count
