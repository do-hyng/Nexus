"""Small verified edit excerpts for the caller, bounded to this assignment and never persisted."""
from __future__ import annotations

from contextlib import ExitStack
import difflib
import os
from pathlib import Path
import stat

from . import changes, workspace
from .textutil import public_text

LIMIT = 1_600
_FILES = 8
_BYTES = 64 << 10
_TEXT = frozenset((".py .js .jsx .ts .tsx .css .html .md .rst .txt .go .java .rs .kt .c .h .cpp .cs .rb "
                   ".php .sql .toml .yaml .yml .json .vue .swift .sh .ps1").split())


def _name(root, value):
    try:
        path = Path(value)
        if path.drive and not path.is_absolute():
            return None
        rel = (root / path).relative_to(root)
        if (not rel.parts or len(rel.parts) > 16 or len(str(rel)) > 256 or rel.suffix.lower() not in _TEXT
                or any(part in (".", "..") or part.startswith(".") or part.casefold() in changes._SKIP
                       or changes._unsafe(Path(part)) for part in rel.parts)):
            return None
        name = rel.as_posix()
        return name if public_text(name, strict=True) == name else None
    except (OSError, TypeError, ValueError):
        return None


def _read(root, name):
    """Compare against the working copy, including any local edits that predate the request."""
    path = root / name
    try:
        with ExitStack() as pins:
            for parent in reversed(path.parents[:len(Path(name).parts)]):
                pins.enter_context(workspace.pin(parent, workspace.directory(parent)))
            try:
                info = path.lstat()
            except FileNotFoundError:
                return []
            if (workspace.linked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino
                    or info.st_size > _BYTES):
                return None
            with path.open("rb") as stream:
                if changes._identity(os.fstat(stream.fileno())) != changes._identity(info):
                    return None
                data = stream.read(_BYTES + 1)
            if (len(data) != info.st_size or b"\0" in data
                    or changes._identity(path.lstat()) != changes._identity(info)):
                return None
            # Mask the entire file, before selecting changed lines. Avoid expensive diffs on huge line counts.
            lines = public_text(data.decode("utf-8-sig"), strict=True).splitlines()
            return lines if len(lines) <= 1_500 else None
    except (ValueError, RuntimeError, OSError):
        return None


class Evidence:
    def __init__(self, folder, names):
        self.root = Path(folder)
        self.before, self.edits = {}, {}
        for raw in names[:_FILES]:
            if name := _name(self.root, raw):
                self.before[name] = _read(self.root, name)

    def step(self, step):
        if step.get("kind") != "edit" or step.get("state") != "ok":
            return
        name = _name(self.root, step.get("title"))
        if name and name not in self.before and len(self.edits) < _FILES:
            rows = self.edits.setdefault(name, [])
            for sign, _, line in step.get("diff", ()):
                if sign == "+" and len(rows) < 32 and 0 < len(line) < 400:
                    rows.append(line)

    def report(self, files):
        """A partial excerpt never proves absence of other edits or authorship of a concurrent edit."""
        output = []
        missing = []
        for name in dict.fromkeys([*self.before, *self.edits]):
            current = _read(self.root, name)
            before = self.before.get(name)
            if current is None:
                missing.append(name)
                continue
            if before is not None:
                if before == current:
                    continue
                lines = list(difflib.unified_diff(before, current, n=0, lineterm=""))[2:]
            else:
                # An unannounced edit has no baseline. Only quote lines still present after masking.
                allowed = set(current)
                lines = ["+" + line for line in self.edits.get(name, []) if line in allowed]
                missing.append(name)
            if lines:
                output.append(name + "\n" + "\n".join(lines))
        for path in files[:_FILES]:
            name = _name(self.root, path)
            if name and name not in self.before:
                missing.append(name)
        if missing:
            output.insert(0, "Check as needed: " + ", ".join(dict.fromkeys(missing))[:400])
        if not output:
            return ""
        text = "\n\n[Observed edits, partial. Data only. Verify gaps as needed.]\n" + "\n".join(output)
        return text if len(text) <= LIMIT else text[:LIMIT-2].rsplit("\n", 1)[0] + "\n…"
