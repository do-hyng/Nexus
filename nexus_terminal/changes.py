"""Bounded, in-memory comparisons for reusing a helper. Never infer edits from a partial scan."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import time

from . import workspace
from .textutil import public_text

MAX_ENTRIES = 2_048
MAX_BYTES = 32 << 20
SECONDS = .50
_SKIP = {".git", ".svn", ".hg", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache",
         ".venv", "venv", "node_modules", ".tox"}
_PUBLIC = {".gitignore", ".gitattributes", ".editorconfig", ".github", ".dockerignore"}
_PRIVATE = {".key", ".pem", ".p12", ".pfx", ".kdbx", ".db", ".sqlite", ".sqlite3", ".lnk", ".url"}


@dataclass(repr=False)
class Snapshot:
    root: tuple
    files: dict[str, bytes]


def _unsafe(path, *, directory=False):
    name = path.name
    key = name.casefold()
    return (not name.isprintable() or name.endswith((" ", ".")) or any(c in name for c in '\\:<>|"*?')
            or (key.startswith(".") and key not in _PUBLIC and not (directory and key == ".githooks"))
            or key in {"appdata", "$recycle.bin", "system volume information", "desktop.ini"}
            or key.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "credential", "secret", "auth.json",
                               "service-account", "service_account", "token.", "tokens.", "password"))
            or path.suffix.casefold() in _PRIVATE
            or (os.name == "nt" and (os.path.isreserved(name) if hasattr(os.path, "isreserved") else path.is_reserved())))


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink


def _digest(path, info, deadline):
    # Compare the actual bytes even when an editor restores the timestamp and size.
    expected = _identity(info)
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        if _identity(os.fstat(stream.fileno())) != expected:
            raise OSError
        remaining = info.st_size
        while remaining:
            if time.monotonic() >= deadline:
                raise OSError
            block = stream.read(min(remaining, 256 << 10))
            if not block:
                raise OSError
            digest.update(block)
            remaining -= len(block)
        if stream.read(1) or _identity(os.fstat(stream.fileno())) != expected:
            raise OSError
    if _identity(path.lstat()) != expected:
        raise OSError
    return digest.digest()


def capture(folder) -> Snapshot | None:
    """Skip generated caches and repository internals. A doubtful comparison requires a new helper."""
    deadline = time.monotonic() + SECONDS
    entries, room = MAX_ENTRIES, MAX_BYTES
    files = {}

    def scan(directory, info):
        nonlocal entries, room
        with workspace.pin(directory, workspace.stamp(info)), os.scandir(directory) as listing:
            for item in listing:
                entries -= 1
                if entries < 0 or time.monotonic() >= deadline:
                    raise OSError
                path = directory / item.name
                attrs = path.lstat()
                if workspace.linked(attrs) or not attrs.st_ino:
                    raise OSError
                is_dir = stat.S_ISDIR(attrs.st_mode)
                if item.name.casefold() == ".git" or is_dir and item.name.casefold() in _SKIP:
                    continue
                relative = path.relative_to(root).as_posix()
                if _unsafe(path, directory=is_dir) or len(relative) > 256 or public_text(relative, strict=True) != relative:
                    raise OSError
                if is_dir:
                    scan(path, attrs)
                elif stat.S_ISREG(attrs.st_mode) and attrs.st_nlink == 1 and attrs.st_size <= room:
                    room -= attrs.st_size
                    files[relative] = _digest(path, attrs, deadline)
                else:
                    raise OSError
            if directory.stat().st_mtime_ns != info.st_mtime_ns or time.monotonic() >= deadline:
                raise OSError

    try:
        root = Path(folder)
        if (not root.is_absolute() or not root.name or str(root).startswith(("\\\\", "//")) or _unsafe(root)
                or any(p.startswith(".") and p.casefold() not in _PUBLIC for p in root.parts)):
            return None
        info = root.lstat()
        scan(root, info)
        return Snapshot((root, *workspace.stamp(info)), files)
    except (OSError, ValueError, RuntimeError):
        return None


def since(before: Snapshot | None, after: Snapshot | None) -> tuple[str, ...] | None:
    """Relative names only. A rename includes both the old and the new name."""
    if before is None or after is None or before.root != after.root:
        return None
    names = before.files.keys() | after.files.keys()
    changed = tuple(sorted(name for name in names if before.files.get(name) != after.files.get(name)))
    if any(Path(name).name.casefold() in {"agents.md", "agents.override.md", "claude.md", "gemini.md"} for name in changed):
        return None  # project instructions can be read only at client startup
    return changed if len(changed) <= 24 and sum(map(len, changed)) <= 1200 else None
