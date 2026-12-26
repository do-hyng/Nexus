"""Permission modes: what is saved for a project and what a live conversation uses."""
from __future__ import annotations

import base64

from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import seal, unseal
from .outputs import Ineligible, local_root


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

def folder_info(value):
    try:
        folder = local_root(value)
        if any(p.casefold() in BLOCKED_DIRS for p in folder.parts):
            raise ConfigError("시스템이나 인증 정보를 저장하는 폴더는 선택할 수 없습니다.")
        stat = folder.lstat()
        if not folder.is_dir() or not stat.st_ino:
            raise ConfigError("작업 폴더를 확인할 수 없습니다.")
        return folder, [stat.st_dev, stat.st_ino, getattr(stat, "st_birthtime_ns", 0)]
    except (Ineligible, OSError, ValueError, RuntimeError) as exc:
        raise ConfigError(f"작업 폴더를 확인하세요. {exc}") from None


# Each service has its own form of these four. See CODEX_ACCESS and CLAUDE_ACCESS in the engine.
ACCESS_NAMES = {"auto": "자동", "manual": "직접 승인", "read": "읽기 전용", "full": "전체 허용"}
# Up to 0.1.1 the automatic mode was stored as "ask". A mode that refused every request now asks instead.
RENAMED = {"ask": "auto", "block": "manual"}
PROMPT_MODES = ("auto", "manual")


def access_mode(config, folder, scope):
    """Only grants approved for both writing and review apply to this exact folder."""
    entry = config.get("desktop", {})
    modes = entry.get("workspace_access", {}) if isinstance(entry, dict) else {}
    return _opened(modes.get(scope) if isinstance(modes, dict) else None, folder, scope) or "auto"


def _stored(mode, identity, scope):
    """Full access is sealed together with the folder the user approved it for."""
    if mode != "full":
        return mode
    path, stamp = identity
    payload = seal({"scope": scope, "mode": "full", "folder": str(path), "stamp": stamp, "version": 2})
    return "full." + base64.b64encode(payload).decode("ascii")


def _opened(value, folder, scope):
    if not isinstance(value, str):
        return None
    value = RENAMED.get(value, value)
    if value in ("read", *PROMPT_MODES):
        return value
    if not value.startswith("full."):
        return None
    try:
        path, stamp = folder_info(folder)
        proof = unseal(base64.b64decode(value[5:], validate=True))
        if proof == {"scope": scope, "mode": "full", "folder": str(path), "stamp": stamp, "version": 2}:
            return "full"
    except (ConfigError, ValueError, TypeError):
        pass
    return None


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
    data["workspace_access"][scope] = _stored(mode, identity, scope)


def default_for(window):
    return access_mode(window.cfg, window.session.cwd, window.session.journal.scope)


class SessionAccess:
    """What the user picked for one chat. None follows the project default."""

    def __init__(self, scope):
        self.scope = scope
        self.override = None
        self._full_folder = None

    def select(self, mode, folder, *, confirmed=False, expected=None):
        self._full_folder = _validate_mode(mode, folder, confirmed, expected)
        self.override = mode

    def stored(self):
        """For this chat's own record. Full access only opens again for the same folder."""
        return self.override and _stored(self.override, self._full_folder, self.scope)

    def recall(self, value, folder):
        mode = _opened(value, folder, self.scope)
        if mode:
            self.select(mode, folder, confirmed=True)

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
