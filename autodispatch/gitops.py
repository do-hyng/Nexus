"""Git operations used by tasks.

Never used here: stash, reset, push, rebase, clean of a user's project, or any
force operation on a user's checkout.  The only forced refresh is of a private
*verify* checkout that auto-dispatch created itself under the state root.
"""
from __future__ import annotations

import atexit
import errno
import os
import stat
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from .util import AutoDispatchError, git_blob_sha1, sha256_text

_HOOKS_DIR: str | None = None
_FALLBACK_HOOKS_DIR: str | None = None
_IDENTITY = ["-c", "user.name=nexus", "-c", "user.email=nexus@localhost"]
SNAPSHOT_TRAILER = "Nexus-Task:"
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def _cleanup_fallback_hooks() -> None:
    global _FALLBACK_HOOKS_DIR
    p = _FALLBACK_HOOKS_DIR
    _FALLBACK_HOOKS_DIR = None
    if p:
        try:
            os.rmdir(p)  # removes only if empty; never deletes user files
        except OSError:
            pass


atexit.register(_cleanup_fallback_hooks)


def _is_reparse_or_link(path: str, lst: os.stat_result) -> bool:
    if stat.S_ISLNK(lst.st_mode):
        return True
    if hasattr(os.path, "isjunction") and os.path.isjunction(path):
        return True
    if os.name == "nt" and bool(getattr(lst, "st_file_attributes", 0) & _REPARSE_ATTR):
        return True
    return False


def _validate_hooks_dir(path) -> str:
    abs_p = os.path.abspath(os.fspath(path))
    try:
        lst = os.lstat(abs_p)
    except OSError as exc:
        raise AutoDispatchError("INVALID_HOOKS_DIR", f"git hooks directory {abs_p} is unavailable: {exc}",
                                path=abs_p)
    if _is_reparse_or_link(abs_p, lst):
        raise AutoDispatchError("INVALID_HOOKS_DIR",
                                f"git hooks directory {abs_p} must be a real directory, not a symlink or reparse point",
                                path=abs_p)
    if not stat.S_ISDIR(lst.st_mode):
        raise AutoDispatchError("INVALID_HOOKS_DIR", f"git hooks path {abs_p} is not a directory", path=abs_p)
    try:
        with os.scandir(abs_p) as it:
            first = next(it, None)
    except OSError as exc:
        raise AutoDispatchError("INVALID_HOOKS_DIR", f"cannot inspect git hooks directory {abs_p}: {exc}",
                                path=abs_p)
    if first is not None:
        raise AutoDispatchError(
            "INVALID_HOOKS_DIR",
            f"git hooks directory {abs_p} is not empty (found {first.name!r}); refusing to run git or delete files",
            path=abs_p, entry=first.name,
        )
    return abs_p


def set_hooks_dir(path) -> None:
    """Use a controller-owned, empty, real absolute hooks directory (outside every
    worker-writable root) so repository-provided hooks never run for our git calls."""
    global _HOOKS_DIR
    abs_p = os.path.abspath(os.fspath(path))
    if not os.path.lexists(abs_p):
        Path(abs_p).mkdir(parents=True, exist_ok=True)
    _HOOKS_DIR = _validate_hooks_dir(abs_p)


def _hooks_dir() -> str:
    global _FALLBACK_HOOKS_DIR
    if _HOOKS_DIR is None:
        if _FALLBACK_HOOKS_DIR is None or not os.path.lexists(_FALLBACK_HOOKS_DIR):
            _FALLBACK_HOOKS_DIR = tempfile.mkdtemp(prefix="nexus-empty-hooks-")
        return _validate_hooks_dir(_FALLBACK_HOOKS_DIR)
    return _validate_hooks_dir(_HOOKS_DIR)


def _base_opts() -> list[str]:
    return ["-c", f"core.hooksPath={_hooks_dir()}", "-c", "core.quotepath=off", "-c", "commit.gpgsign=false",
            "-c", "advice.detachedHead=false", "-c", "core.fsmonitor=false"]


def git(args: list[str], cwd, check: bool = True, timeout: float = 120, identity: bool = False) -> str:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_OPTIONAL_LOCKS"] = "0"
    argv = ["git"] + _base_opts() + (_IDENTITY if identity else []) + list(args)
    try:
        cp = subprocess.run(argv, cwd=str(cwd), env=env, capture_output=True, timeout=timeout,
                            shell=False, **_hidden())
    except OSError as exc:
        if exc.errno == errno.E2BIG or getattr(exc, "winerror", None) == 206:
            raise AutoDispatchError("GIT_ARGS_TOO_LONG", "Git command line exceeds the OS limit") from exc
        if isinstance(exc, FileNotFoundError):
            raise AutoDispatchError("GIT_MISSING", "git executable not found on PATH") from exc
        raise
    except subprocess.TimeoutExpired:
        raise AutoDispatchError("GIT_TIMEOUT", f"git {' '.join(args[:2])} timed out")
    out = cp.stdout.decode("utf-8", errors="replace")
    if check and cp.returncode != 0:
        raise AutoDispatchError("GIT_FAILED", f"git {' '.join(args)} failed: "
                                f"{cp.stderr.decode('utf-8', errors='replace').strip()[:800]}",
                                returncode=cp.returncode)
    return out


# Leave space for Git options, the hooks path and the terminating NUL. Estimate
# both the quoted Windows command line and the UTF-8 argv used on POSIX.
_DIFF_PATH_BUDGET = 24000


def _diff_batches(paths: list[str]):
    batch = []
    selected = set()
    used = 0
    for path in sorted(set(paths)):
        # Even a literal Git path includes descendants when a file becomes a
        # directory (or vice versa). Exclude the subtree and put explicitly
        # selected descendants in a later batch, outside that exclusion.
        specs = [f":(literal){path}", f":(exclude,literal){path}/"]
        quoted = subprocess.list2cmdline(specs)
        cost = 1 + max(len(quoted.encode("utf-16-le")) // 2, len(quoted.encode("utf-8")))
        if batch and (used + cost > _DIFF_PATH_BUDGET or
                      any(parent.as_posix() in selected for parent in Path(path).parents)):
            yield batch
            batch, used = [], 0
            selected.clear()
        batch.extend(specs)
        selected.add(path)
        used += cost
    if batch:
        yield batch


def diff_for_paths(root, paths: list[str], *, revision: str | None = None,
                   cached: bool = False, stats: bool = False,
                   with_stat: bool = False) -> str | tuple[str, str]:
    """Diff literal paths. Return (patch, stat) for a combined, same-scope request."""
    if not paths:
        return ("", "") if with_stat else ""
    batches = list(_diff_batches(paths))
    args = ["--no-literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv"]
    if cached:
        args.append("--cached")
    if with_stat:
        if stats:
            raise ValueError("choose stats only or a patch with stats")
        if len(batches) == 1:
            rev = [revision] if revision else []
            combined = git([*args, "--stat", "--patch", *rev, "--", *batches[0]], root)
            if not combined:
                return "", ""
            # Git terminates the stat block with a blank line. Only split on
            # the first real patch header, never on header-like hunk content.
            boundary = combined.find("\n\ndiff --git ")
            if boundary >= 0 and "\ndiff --" not in combined[:boundary]:
                return combined[boundary + 2:], combined[:boundary + 1]
        # Keep the original counts for batched pathspecs and unusual output,
        # including combined merge diffs without an ordinary patch header.
        return (diff_for_paths(root, paths, revision=revision, cached=cached),
                diff_for_paths(root, paths, revision=revision, cached=cached, stats=True))
    if len(batches) > 1:
        # A rename pair can straddle two batches. Render it as delete + add
        # consistently, and aggregate machine-readable counts, not localized totals.
        args.append("--no-renames")
    if stats:
        args.extend(["--numstat", "-z"] if len(batches) > 1 else ["--stat"])
    if revision:
        args.append(revision)
    args.append("--")
    chunks = (git([*args, *batch], root) for batch in batches)
    if not stats or len(batches) == 1:
        return "".join(chunks)

    lines = []
    added = removed = 0
    for chunk in chunks:
        for row in chunk.split("\0"):
            if not row:
                continue
            plus, minus, name = row.split("\t", 2)
            if plus == "-":
                lines.append(f" {name} | binary")
            else:
                added += int(plus)
                removed += int(minus)
                lines.append(f" {name} | +{plus} -{minus}")
    if lines:
        lines.append(f" {len(lines)} files changed, {added} insertions(+), {removed} deletions(-)")
    return "\n".join(lines)


def _hidden() -> dict:
    if os.name == "nt":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def repo_root(path) -> str:
    return os.path.normpath(git(["rev-parse", "--show-toplevel"], path).strip())


def repo_identity(path) -> tuple[str, str | None]:
    """Resolve the root and optional HEAD together, including an unborn branch."""
    raw = git(["rev-parse", "--show-toplevel", "--revs-only", "HEAD"], path)
    lines = raw.rstrip("\r\n").split("\n")
    if len(lines) == 1 and lines[0]:
        return os.path.normpath(lines[0].strip()), None
    if (len(lines) == 2 and len(lines[1]) in (40, 64)
            and all(c in "0123456789abcdef" for c in lines[1])
            and os.path.isdir(lines[0].strip())):
        return os.path.normpath(lines[0].strip()), lines[1]
    # Unusual paths (e.g. embedded newlines) or an unfamiliar object format.
    root = repo_root(path)
    return root, git(["rev-parse", "-q", "--verify", "HEAD"], root, check=False).strip() or None


def head_sha(path) -> str:
    return git(["rev-parse", "HEAD"], path).strip()


def current_ref(path) -> str | None:
    out = git(["symbolic-ref", "-q", "HEAD"], path, check=False).strip()
    return out or None


def rev_exists(path, sha: str) -> bool:
    return bool(git(["rev-parse", "-q", "--verify", f"{sha}^{{commit}}"], path, check=False).strip())


def status_entries(path) -> list[tuple[str, str]]:
    """(XY, path) entries incl. untracked files; renames contribute both paths."""
    raw = git(["status", "--porcelain=v1", "-z", "--untracked-files=all"], path)
    items = raw.split("\0")
    out: list[tuple[str, str]] = []
    i = 0
    while i < len(items):
        item = items[i]
        if not item:
            i += 1
            continue
        xy, p = item[:2], item[3:]
        out.append((xy, p))
        if xy[0] in "RC" or xy[1] in "RC":
            i += 1
            if i < len(items) and items[i]:
                out.append((xy, items[i]))
        i += 1
    return out


def changed_paths(path) -> list[str]:
    return sorted({p for _, p in status_entries(path)})


def is_clean(path) -> bool:
    return not status_entries(path)


def ignored_new_files(path) -> list[str]:
    raw = git(["status", "--porcelain=v1", "-z", "--ignored=matching", "--untracked-files=all"], path)
    return sorted(item[3:] for item in raw.split("\0") if item.startswith("!! "))


def worktree_fingerprint(path) -> str:
    """Hash of the uncommitted state: status lines plus content of every changed file."""
    parts = []
    for xy, p in sorted(status_entries(path)):
        full = Path(path) / p
        if full.is_file():
            try:
                digest = git_blob_sha1(full.read_bytes())
            except OSError:
                digest = "unreadable"
        else:
            digest = "absent"
        parts.append(f"{xy}\t{p}\t{digest}")
    return sha256_text("\n".join(parts))


def is_registered_worktree(project, wt_path) -> bool:
    out = git(["worktree", "list", "--porcelain"], project)
    target = os.path.normcase(os.path.normpath(str(wt_path)))
    for line in out.splitlines():
        if line.startswith("worktree "):
            if os.path.normcase(os.path.normpath(line[len("worktree "):])) == target:
                return True
    return False


def create_task_worktree(project, wt_path, branch: str, base_sha: str) -> str:
    """Create (or reuse, if already registered) the stable task worktree."""
    wt_path = Path(wt_path)
    if wt_path.exists() and is_registered_worktree(project, wt_path):
        return str(wt_path)
    if wt_path.exists() and any(wt_path.iterdir()):
        raise AutoDispatchError("WORKTREE_PATH_BUSY", f"{wt_path} exists and is not a registered worktree")
    wt_path.parent.mkdir(parents=True, exist_ok=True)
    git(["worktree", "add", "-b", branch, str(wt_path), base_sha], project)
    return str(wt_path)


def ensure_detached_checkout(project, path, sha: str, private_refresh: bool) -> dict:
    """Stable detached checkout of ``sha`` at ``path``.

    If the checkout has local modifications: for the review checkout this is a
    policy violation (reported, nothing discarded); for a private verify
    checkout (``private_refresh``) the build artefacts are discarded.
    """
    path = Path(path)
    if not path.exists() or not is_registered_worktree(project, path):
        if path.exists() and any(path.iterdir()):
            raise AutoDispatchError("CHECKOUT_PATH_BUSY", f"{path} exists and is not a registered worktree")
        path.parent.mkdir(parents=True, exist_ok=True)
        git(["worktree", "add", "--detach", str(path), sha], project)
        return {"path": str(path), "created": True, "refreshed": False}
    dirty = changed_paths(path)
    if dirty and not private_refresh:
        raise AutoDispatchError("CHECKOUT_MODIFIED", f"read-only checkout {path} was modified",
                                files=dirty[:50])
    refreshed = False
    if dirty:
        git(["checkout", "--detach", "--force", sha], path)
        git(["clean", "-fdq"], path)
        refreshed = True
    else:
        git(["checkout", "--detach", sha], path)
    if head_sha(path) != sha:
        raise AutoDispatchError("CHECKOUT_FAILED", f"{path} is not at {sha}")
    return {"path": str(path), "created": False, "refreshed": refreshed}


def commit_all(wt, message: str, task_id: str) -> str | None:
    """Stage every change in the task worktree and commit; None when nothing changed.

    The commit carries a "Nexus-Task: <id>" trailer so an interrupted
    commit->database sequence can be recognised and adopted later."""
    if is_clean(wt):
        return None
    git(["add", "-A"], wt)
    git(["commit", "--no-verify", "-q", "-m", message, "-m", f"{SNAPSHOT_TRAILER} {task_id}"], wt, identity=True)
    return head_sha(wt)


def commit_message(cwd, sha: str) -> str:
    return git(["log", "-1", "--format=%B", sha], cwd)


def parent_of(cwd, sha: str) -> str | None:
    out = git(["rev-parse", "-q", "--verify", f"{sha}^"], cwd, check=False).strip()
    return out or None


def diff_names(cwd, a: str, b: str) -> list[str]:
    out = git(["diff", "--name-only", "-z", a, b], cwd)
    return sorted(p for p in out.split("\0") if p)


def is_ancestor(cwd, a: str, b: str) -> bool:
    proc = subprocess.run(["git"] + _base_opts() + ["merge-base", "--is-ancestor", a, b], cwd=str(cwd),
                          capture_output=True, **_hidden())
    return proc.returncode == 0


def files_under(cwd, rel_dir: str) -> list[str]:
    """Tracked + untracked (not ignored) files below a directory."""
    raw = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", rel_dir], cwd)
    return sorted(p for p in raw.split("\x00") if p)


def ff_merge(project, sha: str) -> None:
    git(["merge", "--ff-only", "-q", sha], project)


def blob_hashes(root, rels: list[str], *, observe: Callable[[str, str, bytes], None] | None = None) -> dict:
    """Hash the worktree. An optional observer can reuse each file as it is read."""
    out = {}
    for rel in rels:
        full = Path(root) / rel
        try:
            data = full.read_bytes() if full.is_file() else None
        except OSError:
            data = None
        out[rel] = git_blob_sha1(data) if data is not None else None
        if observe is not None and data is not None:
            observe(rel, out[rel], data)
        del data
    return out


def tracked_blob_hashes(cwd, sha: str, rels: list[str]) -> dict:
    """Blob ids of ``rels`` at commit ``sha`` (None when absent)."""
    out = {r: None for r in rels}
    if not rels:
        return out
    raw = git(["ls-tree", "-r", "-z", sha, "--"] + rels, cwd)
    for item in raw.split("\0"):
        if not item:
            continue
        meta, _, name = item.partition("\t")
        fields = meta.split()
        if len(fields) >= 3 and name in out:
            out[name] = fields[2]
    return out


def ls_files(cwd) -> list[str]:
    raw = git(["ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd)
    return sorted(p for p in raw.split("\0") if p)


def index_entries(cwd, base: str | None = None) -> dict[str, list[str]]:
    """Record only entries different from a fixed commit, or all entries for a legacy/unborn base."""
    out: dict[str, list[str]] = {}
    if base:
        # Both reads use the exact same tree, even if HEAD moves during a turn.
        # With rename detection off each NUL-delimited header has one path.
        raw = git(["diff-index", "--cached", "--raw", "--no-abbrev", "--no-renames", "-z", base, "--"], cwd)
        parts = raw.split("\0")
        unmerged = False
        for i in range(0, len(parts) - 1, 2):
            _, mode, _, oid, status = parts[i].split()
            if status == "U":
                unmerged = True
            else:
                out[parts[i + 1]] = [] if status == "D" else [f"{mode}:{oid}:0"]
        if not unmerged:
            return out
    # A raw U record alone cannot distinguish changes to individual merge stages.
    raw = git(["ls-files", "--unmerged" if base else "--stage", "-z"], cwd)
    for item in raw.split("\0"):
        if not item:
            continue
        meta, sep, rel = item.partition("\t")
        if not sep or not rel:
            continue
        fields = meta.split()
        if len(fields) < 3:
            continue
        out.setdefault(rel, []).append(f"{fields[0]}:{fields[1]}:{fields[2]}")
    for vals in out.values():
        vals.sort()
    return out
