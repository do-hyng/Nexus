"""Functional path/write policy.

What this enforces: every path changed inside a task worktree is checked
against the writing role's allow/deny globs and rejected if it escapes the
worktree (absolute, drive-relative, '..', or a symlink/junction resolving
outside).  Snapshots are refused on any violation; the files stay untouched.

What this does NOT enforce: a git worktree is a directory, not an OS sandbox.
A provider process can technically write anywhere its user account can.  The
Claude worker is launched with `--restricted` (file tools confined to its
working directories); default delegation explicitly enables command tools for
the author's verification, while the legacy audited default stays file-only.
Command tools run as the current user and are not confined by file-tool rules.
The agy reviewer uses deny rules in
`--settings`; those are CLI-level controls, verified after the fact by this
module and by checksum checks on the shared/review directories.  No Windows
OS-level isolation is claimed.
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path, PurePosixPath

# An exact per-run folder name, shared by the summary filter and the
# early delivery check. A prefix or arbitrary working directory is not enough.
RUN_CAPTURE = re.compile(r"\.nexus-captures-(?:[a-f0-9]{32}|[a-f0-9]{8})(?![\w-])", re.I | re.ASCII)
_CAPTURE_LITERAL = re.compile(RUN_CAPTURE.pattern.encode(), re.I)


def capture_reference(path: str, data: bytes) -> str | None:
    """Locate one fixed scratch ID in already-hashed project text, never its value."""
    if (len(data) > 1024 * 1024 or b"\0" in data or path.startswith(".")
            or "/." in path or RUN_CAPTURE.search(path) or not re.fullmatch(r"\w[\w./-]{0,95}", path)):
        return None
    found = _CAPTURE_LITERAL.search(data)
    if found:
        line = 1 + data.count(b"\n", 0, found.start())
        return f"{path}:{line}"
    return None


LIMITS_NOTE = (
    "Worktrees isolate git state, not the OS. Provider CLIs run as the current user; "
    "isolation relies on CLI flags (--restricted / scoped or deny settings) plus post-turn diff and "
    "checksum verification. No OS sandbox is enforced on Windows by Nexus."
)


@lru_cache(maxsize=512)
def _glob_regex(pattern: str) -> re.Pattern:
    i, n, out = 0, len(pattern), []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 3] == "**/":
                out.append("(?:.*/)?")
                i += 3
                continue
            if pattern[i:i + 2] == "**":
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.compile("^" + "".join(out) + "$", flags)


def glob_match(pattern: str, path: str) -> bool:
    return bool(_glob_regex(pattern).match(path))


def is_test_source(path: Path) -> bool:
    """Shared test conventions for a case-folded source path."""
    return (bool({"test", "tests", "__tests__", "e2e"} & set(path.parts[:-1]))
            or path.name.startswith("test_") or path.stem.endswith((".test", ".spec", ".e2e", "_test")))


def normalize_rel(path: str) -> str | None:
    """Return a clean posix relative path or None if it is absolute/escaping."""
    if not path or "\x00" in path:
        return None
    p = path.replace("\\", "/")
    if p.startswith("/") or re.match(r"^[A-Za-z]:", p) or p.startswith("//"):
        return None
    parts = []
    for part in PurePosixPath(p).parts:
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    return "/".join(parts) if parts else None


def resolves_inside(root: str, rel: str) -> bool:
    """True if root/rel (following symlinks/junctions of existing parts) stays inside root."""
    base = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root, rel))
    try:
        return os.path.commonpath([os.path.normcase(base), os.path.normcase(target)]) == os.path.normcase(base)
    except ValueError:  # different drives
        return False


def check_paths(root: str, paths: list[str], allow: list[str], deny: list[str]) -> dict:
    ok, violations = [], []
    for raw in paths:
        rel = normalize_rel(raw)
        if rel is None:
            violations.append({"path": raw, "reason": "PATH_ESCAPE"})
            continue
        if not resolves_inside(root, rel):
            violations.append({"path": rel, "reason": "PATH_ESCAPE_LINK"})
            continue
        if any(glob_match(d, rel) for d in deny):
            violations.append({"path": rel, "reason": "DENIED_PATH"})
            continue
        if not any(glob_match(a, rel) for a in allow):
            violations.append({"path": rel, "reason": "NOT_ALLOWED"})
            continue
        ok.append(rel)
    return {"ok": not violations, "allowed": ok, "violations": violations}


def normcase_collisions(paths: list[str]) -> list[list[str]]:
    """Groups of distinct paths that name the same file on a case-insensitive filesystem."""
    groups: dict[str, set] = {}
    for p in paths:
        rel = normalize_rel(p) or p
        groups.setdefault(rel.lower(), set()).add(rel)
    return [sorted(g) for g in groups.values() if len(g) > 1]


def protected_ignored(ignored: list[str], deny: list[str]) -> list[dict]:
    """Git-ignored files are invisible to `git status`, but writes to protected
    names (secrets, .git internals) are still policy evidence."""
    out = []
    for raw in ignored:
        rel = normalize_rel(raw)
        if rel is None:
            out.append({"path": raw, "reason": "PATH_ESCAPE"})
        elif any(glob_match(d, rel) for d in deny):
            out.append({"path": rel, "reason": "DENIED_IGNORED_PATH"})
    return out


def dir_manifest(root) -> dict:
    """Content hashes of every file below ``root`` (used to detect writes to shared dirs)."""
    from .util import sha256_file
    out = {}
    root = Path(root)
    if not root.exists():
        return out
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[p.relative_to(root).as_posix()] = sha256_file(p)
    return out
