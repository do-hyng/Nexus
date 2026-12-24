"""A stable workspace holds the journal. A new conversation can own a child folder."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import time
import uuid

from .config import ConfigError

NAME = re.compile(r"Nexus-[0-9]{8}-[a-f0-9]{8}")


def propose() -> str:
    return time.strftime("Nexus-%Y%m%d-") + uuid.uuid4().hex[:8]


def linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0)
                                             & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def stamp(info):
    return [info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0)]


def directory(path: Path):
    info = path.lstat()
    if (not path.is_absolute() or not stat.S_ISDIR(info.st_mode) or linked(info)
            or not info.st_ino or path.resolve(strict=True) != path):
        raise OSError("폴더의 실제 경로를 확인할 수 없습니다.")
    return stamp(info)


@contextmanager
def pin(path: Path, expected):
    """An open Windows directory handle prevents renaming its entry while in use."""
    handle = None
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes as w
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = (w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
        create.restype = w.HANDLE
        kernel.CloseHandle.argtypes = (w.HANDLE,)
        # FILE_READ_ATTRIBUTES, SHARE_READ|SHARE_WRITE, OPEN_EXISTING, BACKUP_SEMANTICS|OPEN_REPARSE_POINT.
        handle = create(str(path), 0x80, 3, None, 3, 0x02200000, None)
        if handle == w.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
    try:
        if directory(path) != expected:
            raise OSError("폴더가 변경되었습니다.")
        yield
    finally:
        if handle is not None:
            kernel.CloseHandle(handle)


def validated_layout(value):
    if (not isinstance(value, dict) or not isinstance(value.get("name"), str)
            or not NAME.fullmatch(value["name"])):
        raise ConfigError("저장된 결과물 폴더 정보가 올바르지 않습니다.")
    for k in ("root", "chat", "output"):
        key = value.get(k)
        if not isinstance(key, list) or len(key) != 3 or not all(type(n) is int for n in key):
            raise ConfigError("저장된 폴더 식별 정보가 올바르지 않습니다.")
    return value


def create(root: Path, name: str, expected_root):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ConfigError("새 결과물 폴더 이름이 올바르지 않습니다.")
    chat = root / name
    try:
        with pin(root, expected_root):
            chat.mkdir()
            parent = directory(chat)
            with pin(chat, parent):
                output = chat / "output"
                output.mkdir()
                return dict(name=name, root=expected_root, chat=parent, output=directory(output))
    except FileExistsError:
        raise ConfigError("같은 이름의 폴더가 있어 기존 파일을 보호했습니다. 계획을 다시 확인하세요.") from None
    except (OSError, RuntimeError):
        raise ConfigError("결과물 폴더를 만들 수 없습니다. 작업 폴더의 위치와 권한을 확인하세요.") from None


def location(root: Path, layout):
    if layout is None:
        return root
    return root / validated_layout(layout)["name"] / "output"


def check(root: Path, layout):
    target = location(root, layout)
    if layout is not None:
        try:
            if (directory(root) != layout["root"] or directory(target.parent) != layout["chat"]
                    or directory(target) != layout["output"]):
                raise OSError
        except (RuntimeError, OSError):
            raise ConfigError("이 대화의 결과물 폴더가 이동·삭제되었거나 교체되었습니다. 원래 폴더를 확인하세요.") from None
    return target
