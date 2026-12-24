"""Launch only a test-owned desktop process with all providers off, then close its window."""

import ctypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from ctypes import wintypes as w

user = ctypes.WinDLL("user32")
enumtype = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
user.EnumWindows.argtypes = [enumtype, w.LPARAM]
user.GetWindowThreadProcessId.argtypes = [w.HWND, ctypes.POINTER(w.DWORD)]
user.GetWindowTextW.argtypes = [w.HWND, w.LPWSTR, ctypes.c_int]
user.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]


def windows(pid):
    matches = {}

    @enumtype
    def record(hwnd, param):
        owner = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            title = ctypes.create_unicode_buffer(1024)
            user.GetWindowTextW(hwnd, title, len(title))
            if title.value:
                matches[hwnd] = title.value
        return True

    user.EnumWindows(record, 0)
    return matches


def verify(exe):
    with tempfile.TemporaryDirectory(prefix="Nexus 실행 검사 ") as scratch:
        root = Path(scratch)
        project = root / "테스트 프로젝트"
        project.mkdir()
        cfg = root / "offline.json"
        local = root / "profile"
        local.mkdir()
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0
        proc = subprocess.Popen(
            [str(exe.resolve(strict=True)), "--config", str(cfg), "--project", str(project)],
            cwd=project,
            env={**os.environ, "LOCALAPPDATA": str(local)},
            startupinfo=si,
        )
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and proc.poll() is None:
                hwnd = next(
                    (h for h, t in windows(proc.pid).items() if project.name in t and "Nexus" in t), None
                )
                if hwnd:
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("Test window did not open")
            if hwnd not in windows(proc.pid) or not user.PostMessageW(hwnd, 0x10, 0, 0):
                raise RuntimeError("Could not close the test window")
            if proc.wait(timeout=30) != 0 or cfg.exists() or list(project.iterdir()):
                raise RuntimeError("Unexpected first-launch changes")
            print("Isolated startup and close passed")
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
