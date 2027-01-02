"""Track actual new outputs, never treat an AI's list of edits as ownership."""
from __future__ import annotations

from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import unquote, urlsplit

from nexus_terminal.config import PROVIDERS, ConfigError, file_lock
from nexus_terminal.lead import key_for as main_key
from nexus_terminal.sessions import Journal, seal, unseal, workspace_lock
from nexus_terminal import leftovers, workspace
from .library import SidebarState, exists

PROTECTED = {".git", ".svn", ".hg", ".idea", ".vs", ".vscode", ".venv", "venv", "node_modules",
             ".tox", "__pycache__", ".cache", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".gradle",
             ".codex", ".claude", ".gemini", ".ssh", ".aws", "appdata", "$recycle.bin", "system volume information"}
SECRET_SUFFIX = {".key", ".pem", ".p12", ".pfx", ".kdbx", ".db", ".sqlite", ".sqlite3", ".lnk", ".url"}
LIMIT = 1 << 30
SHARED = "다른 대화에서도 변경한 파일"
MODIFIED = "다른 작업에서 변경되거나 교체된 파일"
EXISTING = "원래 있던 파일"
UNCERTAIN = "생성 여부를 확인할 수 없음"
UNSAFE = "보호 경로, 링크 또는 일반 파일이 아님"
MISSING = "삭제됨"
LEGACY = "이전 버전 기록 · 생성 시각과 경로를 직접 확인하세요"
INDIRECT = "직접 생성 보고가 없어 개별 확인이 필요합니다"
OBSERVED = "작업 중 새로 생긴 파일 · 선택 시 경로 확인"
_TEST_PATH = re.compile(r"test|check|capture|screen|검증|테스트|캡처", re.I)


def _screenshot(path):
    return path.suffix.casefold() in {".png", ".jpg", ".jpeg", ".webp"} and _TEST_PATH.search(path.as_posix())
PACKAGE_DIRS = {"dist", "build", "out", "publish", "release"}
PACKAGES = {".exe", ".msi", ".msix", ".appx"}


class Ineligible(Exception):
    pass


def _link(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _forbidden(name):
    key = name.casefold()
    return (key in PROTECTED or key.startswith((".env", ".nexus-", "id_rsa", "id_ed25519"))
            or key in {"credentials.json", "secrets.json", "auth.json", "desktop.ini"}
            or name.endswith((" ", ".")) or ":" in name or key in (".", "..")
            or any(ord(c) < 32 or c in '\u202e\u202d\u202c\u2066\u2067\u2068\u2069' for c in name))


def relative(root, name):
    """Reject ambiguous drives, ADS, namespace prefixes and root escapes, without accessing them."""
    if not isinstance(name, str) or not name or name.startswith(("\\\\", "//", "file:")) or "\0" in name:
        raise Ineligible(UNSAFE)
    path = Path(name)
    if path.is_absolute():
        try:
            path = path.relative_to(root)
        except ValueError:
            raise Ineligible("작업 폴더 밖의 파일") from None
    if (not path.parts or path.drive or path.root or len(str(path)) > 2048
            or any(_forbidden(x) for x in path.parts) or path.suffix.casefold() in SECRET_SUFFIX):
        raise Ineligible(UNSAFE)
    if os.name == "nt" and any(os.path.isreserved(x) if hasattr(os.path, "isreserved")
                               else Path(x).is_reserved() for x in path.parts):
        raise Ineligible(UNSAFE)
    return path.as_posix()


def local_root(folder):
    path = Path(folder)
    if not path.is_absolute() or not path.name or str(path).startswith(("\\\\", "//")):
        raise Ineligible("로컬 프로젝트 폴더만 지원합니다.")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
            raise Ineligible("고정식 로컬 디스크만 지원합니다.")
    try:
        if _link(path.lstat()) or path.resolve(strict=True) != path:
            raise Ineligible(UNSAFE)
    except (OSError, RuntimeError):
        raise Ineligible(UNSAFE) from None
    return path


def identity(st):
    # On Windows 3.13, lstat and fstat can expose different meanings of ctime
    # for the same handle. Use the explicit creation field and the content digest.
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
            getattr(st, "st_birthtime_ns", 0), 0 if os.name == "nt" else st.st_ctime_ns]


def _same_object(before, after):
    """Only the original file may be considered for an in-place revision."""
    return (isinstance(before, (tuple, list)) and len(before) == len(after) == 7
            and bool(after[1]) and tuple(before[:2]) == tuple(after[:2]) and before[4] == after[4])


def _file_clock_ns():
    if os.name != "nt":
        return time.time_ns()
    # NTFS creation timestamps use the system tick. Python 3.13's precise time.time_ns()
    # can lead that tick and make an immediately created file look older than the scan.
    import ctypes
    ticks = ctypes.c_uint64()
    ctypes.windll.kernel32.GetSystemTimeAsFileTime(ctypes.byref(ticks))
    return (ticks.value - 116444736000000000) * 100


def inspect_file(root, name):
    rel = relative(root, name)
    current = root
    try:
        if _link(root.lstat()) or root.resolve(strict=True) != root:
            raise Ineligible(UNSAFE)
        for part in Path(rel).parts:
            current = current / part
            info = current.lstat()
            if _link(info):
                raise Ineligible(UNSAFE)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or current.resolve(strict=True) != current
                or not current.resolve(strict=True).is_relative_to(root)):
            raise Ineligible(UNSAFE)
        if info.st_size > LIMIT:
            raise Ineligible("1 GB를 넘는 파일은 직접 확인하세요.")
        return current, info
    except FileNotFoundError:
        raise Ineligible(MISSING) from None
    except (OSError, RuntimeError, ValueError):
        raise Ineligible(UNSAFE) from None


def signature(root, name):
    path, info = inspect_file(root, name)
    key = identity(info)
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            if identity(os.fstat(stream.fileno())) != key:
                raise Ineligible(MODIFIED)
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
            if identity(os.fstat(stream.fileno())) != key:
                raise Ineligible(MODIFIED)
    except OSError:
        raise Ineligible("파일을 읽을 수 없습니다.") from None
    if identity(inspect_file(root, name)[1]) != key:
        raise Ineligible(MODIFIED)
    return [*key, digest.hexdigest()]


def key_of(rel):
    return os.path.normcase(rel.replace("/", os.sep))


def _folders(root, budget=.20, limit=30000):
    """Breadth-first names only. Incomplete directories never prove a file was absent."""
    tree = {}
    queue = deque([root])
    deadline = time.monotonic() + budget
    while queue and limit > 0 and time.monotonic() < deadline:
        folder = queue.popleft()
        names = set()
        try:
            if _link(folder.lstat()):
                continue
            children = []
            with os.scandir(folder) as entries:
                for item in entries:
                    limit -= 1
                    if limit < 0 or (limit % 256 == 0 and time.monotonic() > deadline):
                        return tree
                    names.add(os.path.normcase(item.name))
                    if (not _forbidden(item.name) and item.is_dir(follow_symlinks=False)
                            and not _link(item.stat(follow_symlinks=False))):
                        children.append(Path(item.path))
            tree[folder] = names
            queue.extend(children)
        except OSError:
            continue
    return tree


def _new_component(tree, root, rel):
    folder = root
    for part in Path(rel).parts:
        if folder not in tree:
            return None
        if os.path.normcase(part) not in tree[folder]:
            return folder / part
        folder /= part
    return False


def mentions(text):
    """Untrusted text yields hints only, never an automatically selected file."""
    if not isinstance(text, str):
        return
    for match in re.finditer(r"\]\(([^)\n]{1,1000})\)|\x60([^\x60\n]{1,1000})\x60", text[:250000]):
        raw = match[1] or match[2]
        if raw.startswith("file:///"):
            try:
                u = urlsplit(raw)
                if u.netloc:
                    continue
                raw = unquote(u.path)
                if os.name == "nt" and re.match(r"^/[a-zA-Z]:/", raw):
                    raw = raw[1:]
            except ValueError:
                continue
        if "://" not in raw and "." in Path(raw).name:
            yield raw


def ledger(db, scope, sid):
    if exists(db, "desktop_outputs"):
        row = db.execute("SELECT body FROM desktop_outputs WHERE sid=?", (sid,)).fetchone()
        if row:
            record = unseal(row[0])
            if (not isinstance(record, dict) or record.get("sid") != sid or record.get("scope") != scope
                    or record.get("v") != 1 or not isinstance(record.get("files"), dict)):
                raise ConfigError("파일 생성 기록을 확인할 수 없습니다.")
            return record["files"]
    return {}


def _store(db, scope, sid, files):
    db.execute("CREATE TABLE IF NOT EXISTS desktop_outputs (sid TEXT PRIMARY KEY, body BLOB NOT NULL)")
    payload = seal({"scope": scope, "sid": sid, "v": 1, "files": files})
    db.execute("INSERT OR REPLACE INTO desktop_outputs VALUES(?,?)", (sid, payload))


def _folders_for(db, scope, sid):
    if exists(db, "desktop_folders"):
        row = db.execute("SELECT body FROM desktop_folders WHERE sid=?", (sid,)).fetchone()
        if row:
            data = unseal(row[0])
            if (not isinstance(data, dict) or data.get("sid") != sid or data.get("scope") != scope
                    or not isinstance(data.get("created"), dict)):
                raise ConfigError("생성 폴더 기록을 확인할 수 없습니다.")
            return data["created"]
    return {}


def _prune(root, folders, selected):
    """After a successful recycle, only remove verified, empty ancestors of selected files."""
    parents = set()
    for name in selected:
        try:
            parents.update(p.as_posix() for p in Path(relative(root, name)).parents if p.parts)
        except Ineligible:
            continue
    for name in sorted(parents & folders.keys(), key=lambda s: s.count("/"), reverse=True):
        try:
            folder = root / relative(root, name)
            if workspace.directory(folder) == folders[name]:
                folder.rmdir()
        except (OSError, RuntimeError, Ineligible, ValueError):
            pass  # Includes nonempty, busy, replaced and linked directories.


def reported_path(root, actual, value):
    """Worker paths are relative to the active output folder. Ledgers use the workspace."""
    return (actual / relative(actual, value)).relative_to(root).as_posix()


class Capture:
    """One approved write stage. Existing edits remain protected for the full conversation."""

    def __init__(self, journal, folder, *, created_this_run=(), overlapping=lambda: False):
        self.journal = journal
        self.root = local_root(folder)
        self.actual = workspace.check(self.root, journal.output)
        self.overlapping = overlapping
        self.created_this_run = set(created_this_run)
        self.created = set()
        self.copy_evidence = {}
        with journal.connect() as db:
            self.owned = ledger(db, journal.scope, journal.sid)
        self.unchanged = set()
        for key, entry in self.owned.items():
            if "signature" in entry:
                try:
                    if signature(self.root, entry["name"]) == entry["signature"]:
                        self.unchanged.add(key)
                except Ineligible:
                    pass
        self.tree = _folders(self.actual)
        if self.actual != self.root:
            for path in (self.actual.parent, self.actual):
                self.tree[path.parent] = {os.path.normcase(path.name)}
        self.start = _file_clock_ns()

    def _revised(self, changes):
        """Shell edits can omit file events. Follow exact files, never shell text or a directory scan."""
        if not self.journal.output:
            return
        end = _file_clock_ns()
        for key in (self.created_this_run & self.unchanged) - changes.keys():
            old = self.owned[key]
            if old.get("manual") or old.get("exported") or old.get("blocked"):
                continue
            name = old["name"]
            if not (self.root / name).is_relative_to(self.actual):
                continue
            try:
                previous = old["signature"]
                # Avoid hashing unrelated or unchanged builds again. A same-tick
                # update may have exactly the old size and modification time.
                _, info = inspect_file(self.root, name)
                if not self.start <= info.st_mtime_ns <= end:
                    continue
                current = signature(self.root, name)
            except Ineligible:
                continue
            if (current != previous and _same_object(previous, current)
                    and self.start <= current[3] <= end):
                changes[key] = {**old, "signature": current}

    def _observed(self):
        """Find new files even when the CLI reported no writes for a screenshot command."""
        left, until = 30000, time.monotonic() + .35
        queue = deque([(self.actual, False)])
        while queue and left:
            folder, fresh = queue.popleft()
            before = self.tree.get(folder)
            if before is None and not fresh:
                continue
            try:
                if _link(folder.lstat()) or folder.resolve(strict=True) != folder:
                    continue
                with os.scandir(folder) as children:
                    for child in children:
                        left -= 1
                        if not left or (left % 128 == 0 and time.monotonic() > until):
                            return
                        if _forbidden(child.name):
                            continue
                        new = fresh or os.path.normcase(child.name) not in before
                        if child.is_dir(follow_symlinks=False):
                            if not _link(child.stat(follow_symlinks=False)):
                                queue.append((Path(child.path), new))
                        elif child.is_file(follow_symlinks=False):
                            path = Path(child.path)
                            if not new:
                                if path.suffix.casefold() not in {".png", ".jpg", ".jpeg", ".webp"}:
                                    continue
                                key = key_of(path.relative_to(self.root).as_posix())
                                if key not in self.unchanged or not self.owned[key].get("manual"):
                                    continue
                            # On shared projects offer only new images from test/capture paths.
                            if self.actual == self.root and not _screenshot(path.relative_to(self.root)):
                                continue
                            yield str(path)
            except (OSError, RuntimeError):
                continue

    def _record_folders(self, db, entries):
        j = self.journal
        folders = _folders_for(db, j.scope, j.sid)
        if j.output:
            folders[j.output["name"]] = j.output["chat"]
            folders[j.output["name"] + "/output"] = j.output["output"]
        for entry in entries:
            if "signature" not in entry:
                continue
            for parent in Path(entry["name"]).parents:
                if not parent.parts or parent.as_posix() in folders:
                    break
                if not _new_component(self.tree, self.root, parent.as_posix()):
                    break
                try:
                    folders[parent.as_posix()] = workspace.directory(self.root / parent)
                except (OSError, RuntimeError):
                    break
        if folders:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_folders (sid TEXT PRIMARY KEY, body BLOB NOT NULL)")
            payload = seal({"sid": j.sid, "scope": j.scope, "created": folders})
            db.execute("INSERT OR REPLACE INTO desktop_folders VALUES(?,?)", (j.sid, payload))

    def _evidence(self, rel, direct, unsure=False):
        """``unsure``: whoever worked on the file failed, so it can be anybody's by now."""
        key = key_of(rel)
        previous = self.owned.get(key)
        if previous and "signature" not in previous:
            return previous
        try:
            new = _new_component(self.tree, self.root, rel)
            if previous:
                if key not in self.unchanged:
                    raise Ineligible(MODIFIED)
            elif not new:
                raise Ineligible(EXISTING if new is False else UNCERTAIN)
            _, info = inspect_file(self.root, rel)
            born = getattr(info, "st_birthtime_ns", 0)
            if not previous and born and born < self.start:
                raise Ineligible(EXISTING)
            if not direct and not previous and info.st_mtime_ns < self.start:
                raise Ineligible(UNCERTAIN)
            manual = previous.get("manual", "") if previous else "" if direct else INDIRECT
            mark = signature(self.root, rel)
            if unsure and previous and list(mark) != list(previous["signature"]):
                manual = INDIRECT  # changed meanwhile, and nobody can say by whom
            return {"name": rel, "signature": mark, "manual": manual}
        except Ineligible as exc:
            return {"name": rel, "blocked": str(exc)}

    def _related(self, reported):
        # Newly created app directories can contain sibling build files the CLI did
        # not list. Only offer them for individual inspection. Never recycle a tree.
        seen = set()
        for name in reported:
            path = _new_component(self.tree, self.root, name)
            if not path or path in seen or path == self.root / name:
                continue
            seen.add(path)
            pending = [path]
            left = 1000
            while pending and left:
                node = pending.pop()
                try:
                    if _link(node.lstat()) or node.resolve(strict=True) != node:
                        continue
                    with os.scandir(node) as children:
                        for child in children:
                            if not left:
                                break
                            left -= 1
                            if _forbidden(child.name) or _link(child.stat(follow_symlinks=False)):
                                continue
                            if child.is_dir(follow_symlinks=False):
                                pending.append(Path(child.path))
                            elif child.is_file(follow_symlinks=False):
                                yield Path(child.path).relative_to(self.root).as_posix()
                except (OSError, RuntimeError, ValueError):
                    continue

    def _packages(self, reported):
        """Compiler outputs often have no per-file CLI event. Suggest, never select.

        Inspect only the immediate source folders and their common build folders.
        Do not sweep unrelated projects in the workspace for executables.
        """
        parents = {self.actual}
        for name in reported:
            parent = (self.root / name).parent
            if parent in self.tree:
                parents.add(parent)
            if len(parents) >= 15:
                break
        pending = [(p, 0) for p in parents]
        seen = set()
        left = 1600
        until = time.monotonic() + .08
        while pending and left and time.monotonic() < until:
            folder, depth = pending.pop()
            if folder in seen:
                continue
            seen.add(folder)
            try:
                if _link(folder.lstat()) or folder.resolve(strict=True) != folder:
                    continue
                with os.scandir(folder) as entries:
                    for item in entries:
                        if not left:
                            break
                        left -= 1
                        if (depth == 0 and item.name.casefold() not in PACKAGE_DIRS
                                and Path(item.name).suffix.casefold() not in PACKAGES):
                            continue
                        if _forbidden(item.name) or _link(item.stat(follow_symlinks=False)):
                            continue
                        if item.is_dir(follow_symlinks=False):
                            if depth < 3:
                                pending.append((Path(item.path), depth + 1))
                        elif Path(item.name).suffix.casefold() in PACKAGES:
                            rel = Path(item.path).relative_to(self.root).as_posix()
                            if _new_component(self.tree, self.root, rel):
                                yield rel
            except (OSError, RuntimeError, ValueError):
                continue

    def _collect(self, answer, explicit, unsure):
        hints = {}
        observed = set()
        if answer.get("ok"):
            for path in mentions(answer.get("text", "")):
                try:
                    rel = reported_path(self.root, self.actual, path)
                    if _new_component(self.tree, self.root, rel):
                        inspect_file(self.root, rel)
                        hints[key_of(rel)] = rel
                except Ineligible:
                    pass
                if len(hints) >= 150:
                    break
            for path in self._packages([*explicit.values(), *hints.values()]):
                try:
                    rel = relative(self.root, path)
                    hints[key_of(rel)] = rel
                except Ineligible:
                    continue
                if len(hints) >= 180:
                    break
        for path in self._related([*explicit.values(), *hints.values()]):
            try:
                rel = relative(self.root, path)
                hints[key_of(rel)] = rel
            except Ineligible:
                continue
            if len(hints) >= 500:
                break
        for path in self._observed():
            try:
                rel = relative(self.root, path)
                key = key_of(rel)
                if key not in explicit:
                    observed.add(key)
                    hints[key] = rel
                if len(hints) >= 650:
                    break
            except Ineligible:
                continue
        changes = {}
        for key, rel in {**hints, **explicit}.items():
            doubtful = key in unsure or not answer.get("ok")
            changes[key] = self._evidence(rel, key in explicit and not doubtful, doubtful)
            if (key in observed and changes[key].get("manual") == INDIRECT and self.journal.output
                    and _screenshot(Path(rel))):
                changes[key]["manual"] = OBSERVED
        return changes, observed

    def finish(self, answer):
        workspace.check(self.root, self.journal.output)
        explicit, unsure = {}, set()
        for path in answer.get("files", []):
            if not isinstance(path, str) or (path.startswith("(") and path.endswith(")")):
                continue
            try:
                rel = reported_path(self.root, self.actual, path)
                explicit[key_of(rel)] = rel
                if path in answer.get("unsure", ()):
                    unsure.add(key_of(rel))
            except Ineligible:
                continue
        successful = bool(answer.get("ok")) and not answer.get("denials")
        shared = self.overlapping()
        changes, observed = {}, set()
        if not shared:
            changes, observed = self._collect(answer, explicit, unsure)
            if successful:
                self._revised(changes)
        if not changes and not explicit:
            return []
        j = self.journal
        with j.connect(True) as db:
            # Another chat can have marked old entries as shared since our initial snapshot.
            self.owned = ledger(db, j.scope, j.sid)
            # A writer may have joined even while we collected signatures. Its shell edits can
            # go unreported, so a reported path proves neither creation nor the final contents.
            if shared or self.overlapping():
                changes = {key: {"name": rel, "blocked": UNCERTAIN} for key, rel in explicit.items()}
                if not changes:
                    return []
            for key in changes.keys() & self.owned.keys():
                if self.owned[key].get("blocked"):
                    changes[key] = self.owned[key]
            self._record_folders(db, changes.values())
            others = db.execute("SELECT sid FROM desktop_outputs WHERE sid<>?", (j.sid,)).fetchall() if exists(db, "desktop_outputs") else ()
            for other in others:
                prior = ledger(db, j.scope, other[0])
                common = prior.keys() & changes.keys()
                if not common:
                    continue
                for key in common:
                    prior[key] = {"name": prior[key]["name"], "blocked": SHARED}
                    changes[key] = {"name": changes[key]["name"], "blocked": SHARED}
                _store(db, j.scope, other[0], prior)
            if successful:
                self.created = {k for k in explicit if k not in self.owned
                                and changes[k].get("signature") and not changes[k].get("manual")}
                # A shell command may have no structured write event. A new file
                # in this chat's private output can prove a copy for this turn,
                # never ownership for deletion. Do not trust a path in prose.
                end = _file_clock_ns()
                for key, entry in changes.items():
                    mark = entry.get("signature")
                    if mark:
                        entry["turn"] = j.rounds + 1
                    if not mark or not mark[1] or not mark[2]:
                        continue
                    path = self.root / entry["name"]
                    if (not path.is_relative_to(self.actual) or path.name.startswith(".")
                            or _screenshot(path.relative_to(self.actual))):
                        continue
                    direct = key in self.created or (key in self.created_this_run and not entry.get("manual"))
                    observed_new = (j.output and key in observed and key not in self.owned
                                    and entry.get("manual") == INDIRECT and path.parent == self.actual
                                    and self.start <= mark[3] <= end
                                    and (not mark[4] or self.start <= mark[4] <= end))
                    if direct or observed_new:
                        self.copy_evidence[entry["name"]] = tuple(mark)
            self.owned.update(changes)
            _store(db, j.scope, j.sid, self.owned)
        return [v["name"] for v in changes.values() if v.get("signature")]


@dataclass(frozen=True)
class Candidate:
    name: str
    mark: tuple = ()
    reason: str = ""
    manual: bool = False
    external: bool = False

    @property
    def enabled(self):
        return bool(self.mark)


@dataclass(frozen=True)
class Preview:
    scope: str
    sid: str
    rev: int
    version: int
    files: tuple
    state: str
    pending: int
    legacy: bool
    output_root: str = ""
    links: tuple = ()  # what Nexus made for this chat in the official clients: (service, id)


def _links(row):
    """Antigravity's own list only has what was noted. The rest lies in folders of Nexus and goes at a later start."""
    try:
        links = unseal(row["data"])["links"]
        main = {main_key(name): name for name in ("codex", "claude")}  # from before Nexus took notes
        return tuple((name, link["id"]) for key, link in links.items() for name in PROVIDERS
                     if main.get(key) == name or leftovers.noted(name, link["id"]))
    except (ConfigError, AttributeError, KeyError, TypeError):
        return ()


def _legacy_candidates(db, root, sid, session, records):
    """Only the last completed legacy turn has an end timestamp. Require NTFS
    creation + modification inside that turn, and individual opt-in on top."""
    if not exists(db, "desktop_turns"):
        return False
    previous = False
    updated = session["updated"]
    rows = db.execute("SELECT body,round FROM desktop_turns WHERE sid=? ORDER BY round DESC", (sid,))
    for n, row in enumerate(rows):
        body = unseal(row[0])
        if body.get("outputs_version") == 1:
            continue
        previous = True
        answers = body.get("answers", [])
        duration = sum(max(0, float(a.get("elapsed") or 0)) for a in answers)
        start = updated - min(3600 * 24, duration)
        timing_known = (n == 0 and duration > 0 and session["state"] in ("done", "issues")
                        and unseal(session["data"]).get("rounds") == row["round"])
        for answer in answers:
            if not answer.get("files"):
                continue
            for path in [*answer["files"], *mentions(answer.get("text", ""))]:
                if not isinstance(path, str) or path.startswith("("):
                    continue
                try:
                    rel = relative(root, path)
                    key = key_of(rel)
                    if key in records:
                        continue
                    records[key] = {"name": rel, "blocked": UNCERTAIN}
                    _, info = inspect_file(root, rel)
                    born = getattr(info, "st_birthtime_ns", 0) / 1e9
                    if not timing_known:
                        continue
                    if not (start <= born <= updated and start <= info.st_mtime <= updated):
                        continue
                    records[key] = {"name": rel, "signature": signature(root, rel), "manual": LEGACY}
                except Ineligible as exc:
                    if str(exc) == MISSING:
                        records[key] = {"name": rel, "blocked": MISSING}
                    continue
    return previous


def _shared(j, db, root, sid, keys):
    if not keys:
        return set()
    conflicts = set()
    if exists(db, "desktop_outputs"):
        for row in db.execute("SELECT sid FROM desktop_outputs WHERE sid<>?", (sid,)):
            conflicts.update(ledger(db, j.scope, row[0]).keys() & keys)
    if exists(db, "desktop_turns"):
        for row in db.execute("SELECT body FROM desktop_turns WHERE sid<>?", (sid,)):
            record = unseal(row[0])
            active = root / record.get("output_root", "")
            for answer in record.get("answers", []):
                for raw in answer.get("files", []):
                    try:
                        key = key_of(reported_path(root, active, raw))
                    except (Ineligible, ValueError):
                        continue
                    if key in keys:
                        conflicts.add(key)
    return conflicts


def _candidate(root, entry):
    name = entry["name"]
    try:
        if entry.get("exported"):
            root = local_root(Path(name).parent)
            if identity(root.lstat())[:2] != entry["exported"]:
                return Candidate(name, reason=MODIFIED, external=True)
        if entry.get("blocked"):
            inspect_file(root, name)
            return Candidate(name, reason=entry["blocked"])
        stamp = signature(root, name)
        if stamp != entry.get("signature"):
            return Candidate(name, reason=MODIFIED)
        if entry.get("exported"):
            return Candidate(name, tuple(stamp), "Nexus가 외부 폴더에 저장한 사본 · 직접 선택", True, True)
        message = entry.get("manual")
        return Candidate(name, tuple(stamp), message or "이 대화에서 새로 만든 파일", bool(message))
    except Ineligible as exc:
        return Candidate(name, reason=str(exc), external=bool(entry.get("exported")))


def recycle(path):
    """Never substitute unlink, a recursive delete, or a shell command."""
    from PySide6.QtCore import QFile
    if not QFile.supportsMoveToTrash():
        return False
    result = QFile.moveToTrash(str(path))
    # PySide returns a bool or a (bool, trash_path) pair depending on version.
    ok = result[0] if isinstance(result, tuple) else result
    return ok is True and not os.path.lexists(path)


class Removal:
    def __init__(self, config, folder):
        self.journal = Journal(config, folder)
        self.folder = folder

    def _state(self, db, sid):
        row = db.execute("SELECT rev,state,updated,data FROM sessions WHERE id=?", (sid,)).fetchone()
        if not row:
            raise ConfigError("다른 창에서 이미 삭제한 대화입니다.")
        state = SidebarState.load(db, self.journal.scope)
        pending = db.execute("SELECT COUNT(*) FROM inbox WHERE sid=?", (sid,)).fetchone()[0]
        return row, state, pending

    def _files(self, db, sid, session):
        j = self.journal
        root = local_root(self.folder)
        records = ledger(db, j.scope, sid)
        old = _legacy_candidates(db, root, sid, session, records)
        available = {k for k, v in records.items() if not v.get("blocked")}
        for k in _shared(j, db, root, sid, available):
            records[k] = {"name": records[k]["name"], "blocked": SHARED}
        files = tuple(sorted((_candidate(root, entry) for entry in records.values()),
                             key=lambda f: (not f.enabled, f.manual, f.name.casefold())))
        return files, old

    def preview(self, sid):
        j = self.journal
        try:
            with file_lock(j._lock(sid), 0), j.connect() as db:
                row, state, pending = self._state(db, sid)
                prefix = ""
                try:
                    layout = unseal(row["data"]).get("output")
                    if layout is not None:
                        prefix = workspace.validated_layout(layout)["name"] + "/output/"
                    files, old = self._files(db, sid, row)
                except (ConfigError, Ineligible, ValueError, AttributeError, TypeError, KeyError, OSError):
                    files = (Candidate("", reason="생성 기록을 확인할 수 없어 보호합니다."),)
                    old = False
                return Preview(j.scope, sid, row["rev"], state.version, files, row["state"], pending, old, prefix,
                               _links(row))
        except TimeoutError:
            raise ConfigError("진행 중인 대화입니다. 작업이 끝난 뒤 다시 시도하세요.") from None

    def _leases(self, paths):
        """Every folder in which another window could be working on one of these files."""
        if not paths:
            return []
        root = Path(os.path.realpath(self.folder))
        folders = {root, *root.parents}
        for name in paths:
            folders.update((root / name).parents)
        return sorted({workspace_lock(folder) for folder in folders})

    def commit(self, plan, selected=()):
        j = self.journal
        sid = plan.sid
        paths = set(selected)
        allowed = {item.name: item for item in plan.files if item.enabled}
        if plan.scope != j.scope or not paths <= allowed.keys():
            raise ConfigError("삭제하려는 대상이 확인한 목록과 다릅니다.")
        held = self._leases(paths)
        sent = 0
        try:
            with ExitStack() as leases, file_lock(j._lock(sid), 0), j.connect(True) as db:
                for path in held:
                    leases.enter_context(file_lock(path, 0))
                row, state, pending = self._state(db, sid)
                state.check(plan.version)
                if plan.rev != row["rev"] or pending != plan.pending:
                    raise ConfigError("대화가 변경되어 중단했습니다. 목록을 새로고침해 주세요.")
                if paths:
                    root = local_root(self.folder)
                    folders = _folders_for(db, j.scope, sid)
                    live, _ = self._files(db, sid, row)
                    current = {item.name: item for item in live if item.enabled}
                    if any(current.get(path) != allowed[path] for path in paths):
                        raise ConfigError("확인한 파일이 변경됐습니다. 대화와 파일을 유지했습니다.")
                db.execute("PRAGMA secure_delete=ON")
                leftovers.retire_chat(db, j, sid, row["data"])
                for table in ("inbox", "desktop_turns", "desktop_outputs", "desktop_folders", "desktop_unread", "desktop_choices"):
                    if exists(db, table):
                        db.execute(f"DELETE FROM {table} WHERE sid=?", (sid,))
                if sid in state.threads:
                    state.threads.pop(sid)
                    state.save(db, j.scope)
                if db.execute("DELETE FROM sessions WHERE id=? AND rev=?", (sid, plan.rev)).rowcount != 1:
                    raise ConfigError("선택한 대화를 찾지 못했습니다.")
                for name in sorted(paths):
                    source = local_root(Path(name).parent) if allowed[name].external else root
                    path, info = inspect_file(source, name)
                    if tuple(identity(info)) != allowed[name].mark[:-1] or tuple(signature(source,name)) != allowed[name].mark:
                        raise Ineligible(MODIFIED)
                    if not recycle(path):
                        raise ConfigError(f"휴지통으로 이동하지 못했습니다. {name}")
                    sent += 1
                if paths:
                    _prune(root, folders, (p for p in paths if not allowed[p].external))
            return sent
        except TimeoutError:
            raise ConfigError("이 프로젝트나 대화가 사용 중입니다. 완료 후 다시 시도하세요.") from None
        except (ConfigError, Ineligible, OSError, RuntimeError, TypeError, ValueError) as exc:
            detail = f" 휴지통으로 이동한 파일 {sent}개는 휴지통에서 복원할 수 있습니다." if sent else ""
            raise ConfigError(f"대화는 삭제하지 않았습니다. {exc}{detail}") from None
