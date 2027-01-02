"""Per-user choices. Only toggles and preferences are stored, never credentials.

Every change is one locked read-modify-write followed by an atomic replace, so
two windows changing different settings cannot lose each other's change.
"""
from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

VERSION = 1
PROVIDERS = ("codex", "claude", "agy")
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent")
EFFORT_NAME = re.compile(r"[a-z][a-z0-9_-]{0,31}")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,99}")


class ConfigError(Exception):
    pass


def base_dir() -> Path:
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        root = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(root) / "nexus-terminal"


def default_path() -> Path:
    return base_dir() / "config.json"


def defaults() -> dict:
    return {
        "version": VERSION,
        "updates": "off",
        "reuse_helpers": True,
        "providers": {p: {"enabled": False, "model": None, "effort": None} for p in PROVIDERS},
    }


def _shared_byte(fh, unlock=False):
    """Windows shared byte-range locks conflict with the existing msvcrt exclusive lock."""
    import ctypes
    import msvcrt
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = ctypes.c_void_p(msvcrt.get_osfhandle(fh.fileno()))
    offset = ctypes.create_string_buffer(32)  # zeroed OVERLAPPED, offset 0
    if unlock:
        ok = kernel.UnlockFileEx(handle, 0, 1, 0, offset)
    else:
        ok = kernel.LockFileEx(handle, 1, 0, 1, 0, offset)  # FAIL_IMMEDIATELY, shared
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


@contextlib.contextmanager
def file_lock(path: Path, timeout: float, *, existing=False, shared=False):
    """Cross-process lock the OS releases by itself if the holder dies."""
    if not existing:
        path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "r+b" if existing else "a+b")
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    fh.seek(0)
                    if shared:
                        _shared_byte(fh)
                    else:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fh, (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(str(path)) from None
                time.sleep(0.05)
        try:
            yield fh
        finally:
            if sys.platform == "win32":
                import msvcrt
                fh.seek(0)
                if shared:
                    _shared_byte(fh, unlock=True)
                else:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    finally:
        fh.close()


def _normalize(raw: object) -> tuple[dict, list[str]]:
    """Keep each valid value; fall back per field, and never to 'enabled'."""
    if not isinstance(raw, dict):
        raise ValueError("not an object")
    data, bad = defaults(), []
    # Unknown keys may belong to a newer build: carry them through.
    data.update({k: v for k, v in raw.items() if k not in data})
    if "reuse_helpers" in raw:
        data["reuse_helpers"] = raw["reuse_helpers"] is True
        if not isinstance(raw["reuse_helpers"], bool):
            bad.append("reuse_helpers")
    if raw.get("updates", "off") in ("auto", "off"):
        data["updates"] = raw.get("updates", "off")
    else:
        data["updates"] = "off"  # unclear choice: do not install anything
        bad.append("updates")
    providers = raw.get("providers", {})
    if not isinstance(providers, dict):
        return data, bad + ["providers"]
    data["providers"].update({k: v for k, v in providers.items() if k not in PROVIDERS})
    for name in PROVIDERS:
        entry = providers.get(name, {})
        if not isinstance(entry, dict):
            bad.append(f"providers.{name}")
            continue
        out = data["providers"][name]
        out.update({k: v for k, v in entry.items() if k not in out})
        # Missing means unrestricted. A damaged or empty list must never open access.
        if "allowed_models" in entry:
            choices = entry["allowed_models"]
            if isinstance(choices, list) and all(isinstance(v, str) and MODEL_NAME.fullmatch(v) for v in choices):
                out["allowed_models"] = list(dict.fromkeys(choices))
            else:
                out["allowed_models"] = []
                bad.append(f"providers.{name}.allowed_models")
        for key, ok in (("enabled", lambda v: isinstance(v, bool)),
                        ("model", lambda v: v is None or (isinstance(v, str) and MODEL_NAME.fullmatch(v))),
                        ("effort", lambda v: v is None or (isinstance(v, str) and EFFORT_NAME.fullmatch(v)))):
            if key in entry:
                if ok(entry[key]):
                    out[key] = entry[key]
                else:
                    bad.append(f"providers.{name}.{key}")
    return data, bad


class ConfigStore:
    def __init__(self, path: str | os.PathLike | None = None):
        self.path = Path(path).expanduser().absolute() if path else default_path()
        self.warnings: list[str] = []

    def _read(self) -> tuple[dict, bool, bool]:
        """Return (data, damaged, exists)."""
        self.warnings = []
        try:
            blob = self.path.read_bytes()
        except FileNotFoundError:
            return defaults(), False, False
        except OSError as exc:
            raise ConfigError(f"설정 파일을 읽을 수 없습니다: {self.path} ({exc.strerror or exc})") from exc
        try:
            raw = json.loads(blob.decode("utf-8-sig"))
            version = raw.get("version", VERSION) if isinstance(raw, dict) else VERSION
            if type(version) is int and version > VERSION:
                raise ConfigError(f"더 새로운 버전의 설정 파일입니다. 덮어쓰지 않았습니다: {self.path}")
            data, bad = _normalize(raw)
        except (ValueError, TypeError, RecursionError):
            self.warnings.append("설정 파일이 손상되어 모든 서비스를 꺼짐으로 처리합니다. "
                                 "다음 저장 때 원본을 백업합니다.")
            return defaults(), True, True
        if bad:
            self.warnings.append(f"잘못된 설정 값은 기본값으로 처리합니다: {', '.join(bad)}")
        return data, bool(bad), True

    def load(self) -> dict:
        return self._read()[0]

    def update(self, change) -> dict:
        """Apply ``change(data)`` to the newest saved state and store it durably."""
        try:
            with file_lock(self.path.with_name(self.path.name + ".lock"), timeout=5):
                data, damaged, exists = self._read()
                before = copy.deepcopy(data)
                change(data)
                if exists and not damaged and data == before:
                    return data
                if damaged:
                    self._backup()
                self._write(data)
                return data
        except TimeoutError as exc:
            raise ConfigError("다른 창에서 설정을 저장하고 있습니다. 잠시 뒤 다시 시도하세요.") from exc
        except OSError as exc:
            raise ConfigError(f"설정을 저장하지 못했습니다. 기존 설정은 그대로입니다: {exc.strerror or exc}") from exc

    def _backup(self) -> None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        blob = self.path.read_bytes()
        for n in range(100):
            target = self.path.with_name(f"{self.path.name}.corrupt-{stamp}-{n}")
            try:
                with open(target, "xb") as fh:
                    fh.write(blob)
                self.warnings.append(f"원본을 백업했습니다: {target}")
                return
            except FileExistsError:
                continue
        raise OSError("백업 이름을 만들 수 없습니다")

    def _write(self, data: dict) -> None:
        fd, tmp = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            for attempt in range(20):
                try:
                    os.replace(tmp, self.path)
                    return
                except PermissionError:  # an antivirus or reader holds it briefly
                    if attempt == 19:
                        raise
                    time.sleep(0.05)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
