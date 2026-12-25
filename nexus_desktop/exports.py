"""Host-mediated, create-only exports to human-selected folders.

The model never supplies a destination. Revalidate both the approved source
fingerprint and the directory identity before the first byte is published.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import tempfile

from nexus_terminal import workspace
from nexus_terminal.config import ConfigError, file_lock
from nexus_terminal.sessions import unseal, seal, workspace_lock
from .outputs import (
    Candidate,
    Removal,
    Ineligible,
    identity,
    inspect_file,
    local_root,
    signature,
    relative,
    ledger,
    _store,
    key_of,
)

SAFE_AUTO = {
    ".txt",
    ".md",
    ".csv",
    ".tsv",
    ".json",
    ".html",
    ".htm",
    ".css",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".docx",
    ".xlsx",
    ".pptx",
}
BLOCKED_DIRS = {
    "appdata",
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "startup",
    ".git",
    ".ssh",
    ".aws",
    ".codex",
    ".claude",
    ".gemini",
    "system volume information",
    "$recycle.bin",
}
SHELL_BLOCKED = {
    ".lnk",
    ".url",
    ".scf",
    ".library-ms",
    ".search-ms",
    ".reg",
    ".website",
    ".local",
    ".folder",
    ".settingcontent-ms",
    ".theme",
    ".themepack",
    ".desktop",
}


def places():
    from PySide6.QtCore import QStandardPaths as Paths

    rows = [
        ("바탕화면", Paths.StandardLocation.DesktopLocation),
        ("문서", Paths.StandardLocation.DocumentsLocation),
        ("다운로드", Paths.StandardLocation.DownloadLocation),
    ]
    return {label: str(Path(value)) for label, key in rows if (value := Paths.writableLocation(key))}


def cancelled(text):
    destination = r"(?:바탕\s*화면|다운로드\s*폴더|문서\s*폴더|외부)"
    return bool(
        re.search(
            r"(?:저장|넣|내보내|복사|만들|옮기|생성)\s*(?:하|되)?지\s*(?:마|말|않)"
            r"|(?:저장|내보내기|복사)(?:은|는|을|를)?\s*(?:취소|제외|안\s*해|하지\s*마)"
            rf"|{destination}(?:에|은|는|엔|로|으로|에는|에서)?\s*(?:말고|제외|빼고|아니|안\s*해|취소)"
            r"|(?:do not|don't|without|cancel)\s+(?:save|saving|copy|copying|export|create|creating)"
            r"|(?:except|not (?:on|to))\s+(?:the )?(?:desktop|documents|downloads)\b",
            text,
            re.I,
        )
    )


def requested(text):
    """Only recognize user text. Never interpret an AI answer as export consent."""
    if not isinstance(text, str):
        return ""
    text = re.sub(r"\s+", " ", text).strip().lower()
    if not re.search(
        r"저장|넣어|내보내|내보내기|복사|만들|옮겨|생성|놔줘|두고|둬|save|copy|export|create", text
    ) or cancelled(text):
        return ""
    if re.search(r"바탕\s*화면|\bdesktop\b", text):
        return "바탕화면"
    if re.search(r"다운로드\s*(폴더|디렉터리)|\bdownloads\b", text):
        return "다운로드"
    if re.search(r"(?:내\s*)?문서\s*(폴더|디렉터리)|\bdocuments\b", text):
        return "문서"
    return ""


def save_only(text):
    """A copy of an existing result always goes through the file chooser."""
    label = requested(text)
    if not label:
        return ""
    compact = re.sub(r"\s+", "", text.strip().rstrip(".!。！")).casefold()
    if re.fullmatch(
        r"(?:(?:이거|그거|이걸|그걸|방금만든파일|현재파일|결과물|파일|사본)(?:을|를|만)?)?"
        r"(?:바탕화면|다운로드폴더|(?:내)?문서폴더)(?:에도|에|로|으로|엔)?"
        r"(?:저장|복사|내보내기|내보내)(?:해)?(?:줘|주세요|줘요|주라|줘봐)?"
        r"|(?:save|copy|export)(?:it|this|thefile)?(?:to|on)(?:the|my)?(?:desktop|documents|downloads)",
        compact,
    ):
        return label
    return ""


def previous_place(journal, history, config):
    """Suggest a known destination from a completed copy, never from model text."""
    if not journal.sid or not journal.db.is_file():
        return ""
    try:
        with journal.connect() as db:
            copies = [v for v in ledger(db, journal.scope, journal.sid).values() if v.get("exported")]
        recent = [v for v in copies if v.get("export_rev") == journal.rev]
        if not recent and copies and not any("export_rev" in v for v in copies):
            # A previous build could have answered a remake in read-only mode.
            # Require both an explicit user request and a still-trusted receipt.
            from nexus_terminal.planner import remake
            turns = [q for q, _ in history[-2:]]
            if turns and remake(turns[-1]):
                turns.pop()
            label = requested(turns[-1]) if turns else ""
            path = places().get(label)
            if path and trusted(config, journal.scope, path):
                recent = [v for v in copies if Path(v["name"]).parent == Path(path)]
        if not recent or len({Path(v["name"]).parent for v in recent}) != 1:
            return ""
        for label, folder in places().items():
            if Path(folder) == Path(recent[0]["name"]).parent:
                _, stamp = folder_info(folder)
                return label if all(v["exported"] == stamp[:2] for v in recent) else ""
    except (ConfigError, AttributeError, KeyError, OSError, TypeError, ValueError):
        pass
    return ""


def folder_info(value):
    try:
        folder = local_root(value)
        if any(p.casefold() in BLOCKED_DIRS for p in folder.parts):
            raise ConfigError("시스템이나 인증 정보를 저장하는 폴더는 선택할 수 없습니다.")
        stat = folder.lstat()
        if not folder.is_dir() or not stat.st_ino:
            raise ConfigError("저장 폴더를 확인할 수 없습니다.")
        return folder, [stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", 0)]
    except (Ineligible, OSError, ValueError, RuntimeError) as exc:
        raise ConfigError(f"저장 위치를 확인하세요. {exc}") from None


def grants(config, scope):
    tokens = config.get("desktop", {})
    if not isinstance(tokens, dict) or not isinstance(tokens.get("export_grants"), dict):
        return {}
    data = tokens["export_grants"].get(scope)
    if not isinstance(data, str):
        return {}
    try:
        info = unseal(base64.b64decode(data, validate=True))
        if (
            isinstance(info, dict)
            and info.get("purpose") == "create-only"
            and info.get("scope") == scope
            and isinstance(info.get("folders"), dict)
        ):
            return {p: v for p, v in info["folders"].items() if isinstance(p, str) and isinstance(v, list)}
    except (ValueError, TypeError, KeyError, ConfigError):
        pass
    return {}


def trusted(config, scope, folder):
    try:
        path, mark = folder_info(folder)
        return grants(config, scope).get(str(path)) == mark
    except ConfigError:
        return False


def set_grant(config, scope, folder, enabled=True, expected=None):
    current = grants(config, scope)
    if enabled:
        path, mark = folder_info(folder)
        if expected is not None and list(expected) != mark:
            raise ConfigError("승인할 폴더가 바뀌었습니다. 다시 확인하세요.")
        current[str(path)] = mark
    else:
        current.pop(str(folder), None)
    if not isinstance(config.get("desktop"), dict):
        config["desktop"] = {}
    opts = config["desktop"]
    if not isinstance(opts.get("export_grants"), dict):
        opts["export_grants"] = {}
    if current:
        content = seal({"purpose": "create-only", "scope": scope, "folders": current})
        opts["export_grants"][scope] = base64.b64encode(content).decode("ascii")
    else:
        opts["export_grants"].pop(scope, None)


@dataclass(frozen=True)
class Prepared:
    plan: object
    destination: Path
    identity: tuple
    files: tuple


def chosen_by_user(folder, filenames, *, output_root=""):
    directory = local_root(folder)
    actual = local_root(directory / output_root)
    result = []
    for path in filenames:
        rel = relative(directory, path)
        if not (directory / rel).is_relative_to(actual):
            raise Ineligible("이 대화의 결과물 폴더 안에서 파일을 선택하세요.")
        mark = signature(directory, rel)
        result.append(Candidate(rel, tuple(mark), "직접 고른 프로젝트 파일", True))
    return result


def prepare(config, source, sid, target, names=None, extra=()):
    target, mark = folder_info(target)
    if target == Path(source):
        raise ConfigError("현재 작업 폴더가 이미 저장 위치입니다. 원본 파일은 그대로 유지됩니다.")
    plan = Removal(config, source).preview(sid, for_export=True)
    actual = Path(source) / plan.output_root
    if target == actual:
        raise ConfigError("선택한 결과물 폴더에 원본이 이미 있습니다.")
    match = None
    if names is not None:
        match = set()
        for name in names:
            try:
                match.add(key_of(relative(Path(source), name)))
            except Ineligible:
                continue
    files = {}
    for item in plan.files:
        if item.external or not (Path(source) / item.name).is_relative_to(actual):
            continue
        key = key_of(item.name)
        if match and key not in match:
            continue
        if item.copy_mark:
            # A prior version may have logged only the draft. The current
            # revision needs explicit selection and remains protected from deletion.
            files[key] = Candidate(item.name, item.copy_mark, "내용이 변경된 파일 · 현재 버전을 직접 선택", True)
        elif item.enabled:
            if match is not None and not match:
                # A follow-up that only asks to save may not include a new write.
                item = Candidate(item.name, item.mark, "이 대화에서 앞서 만든 파일 · 직접 선택", True)
            files[key] = item
    for f in extra:
        if f.enabled and not f.external and f.manual and (Path(source) / f.name).is_relative_to(actual):
            files[key_of(f.name)] = f
    return Prepared(plan, target, tuple(mark), tuple(files.values()))


def can_auto(prepared, config, mode):
    files = prepared.files
    return (
        mode != "block"
        and len(files) == 1
        and not files[0].manual
        and Path(files[0].name).suffix.lower() in SAFE_AUTO
        and trusted(config, prepared.plan.scope, prepared.destination)
        and not os.path.lexists(prepared.destination / Path(files[0].name).name)
    )


def _publish(source, item, target, expected):
    filename = Path(item.name).name
    suffix = Path(filename).suffix
    if suffix.casefold() in SHELL_BLOCKED or filename.casefold() in {"autorun.inf", "desktop.ini"}:
        raise ConfigError("바로가기와 시스템 동작 파일은 내보낼 수 없습니다.")
    relative(target, filename)
    path, _ = inspect_file(source, item.name)
    digest = hashlib.sha256()
    with path.open("rb") as read:
        if tuple(identity(os.fstat(read.fileno()))) != item.mark[:-1]:
            raise ConfigError("원본 파일이 바뀌었습니다.")
        if tuple(folder_info(target)[1]) != expected:
            raise ConfigError("승인한 폴더가 변경되었습니다.")
        fd, temp = tempfile.mkstemp(dir=target, prefix=".nexus-save-", suffix=".tmp")
        pending = Path(temp)
        staged = identity(os.fstat(fd))[:2]
        try:
            with os.fdopen(fd, "wb") as write:
                while chunk := read.read(1024 * 1024):
                    write.write(chunk)
                    digest.update(chunk)
                write.flush()
                os.fsync(write.fileno())
            if (
                digest.hexdigest() != item.mark[-1]
                or tuple(identity(os.fstat(read.fileno()))) != item.mark[:-1]
            ):
                raise ConfigError("복사 도중 원본이 바뀌어 중단했습니다.")
            if tuple(folder_info(target)[1]) != expected or identity(pending.lstat())[:2] != staged:
                raise ConfigError("저장 도중 폴더나 임시 파일이 변경되었습니다.")
            for n in range(1, 1001):
                name = filename if n == 1 else f"{Path(filename).stem} ({n}){suffix}"
                destination = target / name
                if os.path.lexists(destination):
                    continue
                try:
                    if os.name == "nt":
                        os.rename(pending, destination)  # Windows rename never replaces an existing target.
                        pending = None
                    else:
                        os.link(pending, destination)
                    return destination
                except FileExistsError:
                    continue
            raise ConfigError("저장할 이름을 찾지 못했습니다. 다른 위치를 선택하세요.")
        finally:
            if pending is not None:
                try:
                    if tuple(folder_info(target)[1]) == expected and identity(pending.lstat())[:2] == staged:
                        pending.unlink(missing_ok=True)
                except (ConfigError, FileNotFoundError):
                    pass


def publish(config, source, prepared, selected, *, automatic=False, access=None):
    from nexus_terminal.config import ConfigStore

    operation = Removal(config, source)
    j = operation.journal
    plan = prepared.plan
    allowed = {f.name: f for f in prepared.files}
    selected = list(dict.fromkeys(selected))
    if j.scope != plan.scope or not selected or not set(selected) <= allowed.keys():
        raise ConfigError("선택한 대화와 저장 대상을 확인하세요.")
    root = local_root(source)
    saved = []
    try:
        with file_lock(workspace_lock(source), 0), file_lock(j._lock(plan.sid), 0), j.connect(True) as db:
            row, state, pending = operation._state(db, plan.sid)
            if row["rev"] != plan.rev or pending != plan.pending:
                raise ConfigError("대화가 변경되었습니다. 다시 선택하세요.")
            state.check(plan.version)
            actual = workspace.check(root, unseal(row["data"]).get("output"))
            if actual != root / plan.output_root or any(not (root / name).is_relative_to(actual) for name in selected):
                raise ConfigError("작업 폴더가 변경되었습니다. 원본 파일을 다시 선택하세요.")
            data = ConfigStore(config).load()
            if access is not None and access.scope != j.scope:
                raise ConfigError("선택한 대화와 저장 대상을 확인하세요.")
            active_mode = access.mode(data, source) if access else access_mode(data, source, j.scope)
            if active_mode == "read":
                raise ConfigError("읽기 전용 모드에서는 외부에 파일을 저장할 수 없습니다.")
            policy = data.get("desktop", {})
            mode = policy.get("export_mode", "ask") if isinstance(policy, dict) else "ask"
            if mode == "block" or (
                (automatic or mode == "trusted") and not trusted(data, j.scope, prepared.destination)
            ):
                raise ConfigError("외부 폴더 저장 권한이 없습니다. 설정의 권한을 확인하세요.")
            if automatic and not can_auto(prepared, data, mode):
                raise ConfigError("자동 저장 조건이 변경됐습니다. 대화 메뉴에서 직접 저장해 주세요.")
            for name in selected:
                if tuple(signature(root, name)) != allowed[name].mark:
                    raise ConfigError("승인한 파일이 변경되었습니다. 다시 선택하세요.")
            records = ledger(db, j.scope, plan.sid)
            issue = None
            for name in selected:
                try:
                    path, stamp = folder_info(prepared.destination)
                    if tuple(stamp) != prepared.identity:
                        raise ConfigError("승인한 폴더가 변경되었습니다.")
                    output = _publish(root, allowed[name], path, prepared.identity)
                    saved.append(str(output))
                    mark = signature(path, output.name)
                    if mark[-1] != allowed[name].mark[-1]:
                        raise ConfigError("저장 직후 파일이 바뀌어 자동 관리에서 제외했습니다.")
                    records["external:" + key_of(str(output))] = {
                        "name": str(output),
                        "signature": mark,
                        "exported": stamp[:2],
                        "export_rev": plan.rev,
                    }
                except (ConfigError, Ineligible, OSError, ValueError) as exc:
                    issue = exc
                    break
            if saved:
                _store(db, j.scope, plan.sid, records)
        if issue:
            raise ConfigError(str(issue))
    except TimeoutError:
        raise ConfigError("프로젝트나 대화가 사용 중입니다. 다시 시도하세요.") from None
    except (ConfigError, Ineligible, OSError, ValueError) as exc:
        note = " 저장된 파일\n" + "\n".join(saved) if saved else ""
        raise ConfigError(f"저장을 완료하지 못했습니다. {exc}{note}") from None
    return saved


# Keep the existing "ask" value for the default service-managed approval path.
ACCESS_NAMES = {
    "manual": "직접 승인",
    "ask": "자동 검토",
    "full": "전체 허용",
    "read": "읽기 전용",
    "block": "추가 권한 차단",
}
PROMPT_MODES = ("manual", "ask")
PROMPTS = {"read": "파일 읽기", "write": "파일 생성·수정", "command": "명령 실행", "network": "네트워크"}


def access_mode(config, folder, scope):
    """A project default of Full access requires a sealed grant for this exact folder."""
    entry = config.get("desktop", {})
    modes = entry.get("workspace_access", {}) if isinstance(entry, dict) else {}
    value = modes.get(scope, "ask") if isinstance(modes, dict) else "ask"
    if not isinstance(value, str):
        return "ask"
    if value in ("read", "block", *PROMPT_MODES):
        return value
    if not value.startswith("full."):
        return "ask"
    try:
        path, stamp = folder_info(folder)
        proof = unseal(base64.b64decode(value[5:], validate=True))
        if proof == {"scope": scope, "mode": "full", "folder": str(path), "stamp": stamp}:
            return "full"
    except (ConfigError, ValueError, TypeError):
        pass
    return "ask"


def _validate_mode(mode, folder, confirmed, expected):
    if mode not in ACCESS_NAMES or (mode == "full" and confirmed is not True):
        raise ConfigError("전체 허용을 사용하려면 위험 안내를 확인하세요.")
    if mode == "full":
        identity = folder_info(folder)
        if expected is not None and identity != expected:
            raise ConfigError("승인할 폴더가 바뀌었습니다. 다시 확인하세요.")
        return identity


def set_access(config, folder, scope, mode, *, confirmed=False, expected=None):
    identity = _validate_mode(mode, folder, confirmed, expected)
    if not isinstance(config.get("desktop"), dict):
        config["desktop"] = {}
    data = config["desktop"]
    if not isinstance(data.get("workspace_access"), dict):
        data["workspace_access"] = {}
    value = mode
    if mode == "full":
        path, stamp = identity
        payload = seal({"scope": scope, "mode": "full", "folder": str(path), "stamp": stamp})
        value = "full." + base64.b64encode(payload).decode("ascii")
    data["workspace_access"][scope] = value


def default_for(window):
    return access_mode(window.cfg, window.session.cwd, window.session.journal.scope)


class SessionAccess:
    """Live window state only. Never serialize this into a config or conversation."""

    def __init__(self, scope):
        self.scope = scope
        self.override = None
        self._full_folder = None

    def select(self, mode, folder, *, confirmed=False, expected=None):
        self._full_folder = _validate_mode(mode, folder, confirmed, expected)
        self.override = mode

    def mode(self, config, folder):
        if self.override is None:
            return access_mode(config, folder, self.scope)
        if self.override == "full":
            try:
                if self._full_folder == folder_info(folder):
                    return "full"
            except ConfigError:
                pass
            # A replaced workspace must never recover an earlier full-access grant.
            self.override, self._full_folder = "read", None
        return self.override


def mode_for(window):
    return window.session.access.mode(window.cfg, window.session.cwd)
