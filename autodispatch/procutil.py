"""Process identity, owned process trees and hidden/detached spawning.

Process identity = (pid, creation time).  A recorded pid is only treated as the
same process when its creation time still matches, which defeats PID reuse.

Owned trees: on Windows every worker is placed in its own kill-on-close Job
Object, so terminating the job (cancel) or losing the controller (crash) ends
the worker and everything it spawned.  On POSIX the worker leads its own
process group.  Nothing is ever killed by executable name.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
from functools import partial

IS_WINDOWS = sys.platform == "win32"

_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

_WIN: dict = {}
_WIN_LOCK = threading.Lock()


def _win():
    """Load the Win32 API once. Concurrent first calls must not mix two sets of ctypes types."""
    with _WIN_LOCK:
        return _WIN or _load_win()


def _load_win() -> dict:
    if sys.platform != "win32":
        raise OSError("Win32 process handles are unavailable")
    import ctypes
    from ctypes import wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("lo", wintypes.DWORD), ("hi", wintypes.DWORD)]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class EXTENDED(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", BASIC),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(FILETIME)] * 4
    k32.GetProcessTimes.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.SetInformationJobObject.restype = wintypes.BOOL
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.AssignProcessToJobObject.restype = wintypes.BOOL
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.TerminateJobObject.restype = wintypes.BOOL
    _WIN.update(ctypes=ctypes, wintypes=wintypes, k32=k32, FILETIME=FILETIME, EXTENDED=EXTENDED)
    return _WIN


def process_identity(pid: int | None) -> str | None:
    """Stable identity string for a live process, or None if it is not running."""
    if not pid or pid <= 0:
        return None
    if IS_WINDOWS:
        try:
            api = _win()
        except Exception:
            return None
        ctypes, k32 = api["ctypes"], api["k32"]
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return None
        try:
            code = api["wintypes"].DWORD()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)) or code.value != _STILL_ACTIVE:
                return None
            ft = [api["FILETIME"]() for _ in range(4)]
            if not k32.GetProcessTimes(h, *[ctypes.byref(f) for f in ft]):
                return None
            created = (ft[0].hi << 32) | ft[0].lo
            return f"win:{pid}:{created}"
        finally:
            k32.CloseHandle(h)
    stat = f"/proc/{int(pid)}/stat"
    if os.path.exists(stat):
        try:
            with open(stat, "r", encoding="utf-8", errors="replace") as fh:
                data = fh.read()
            fields = data[data.rindex(")") + 2:].split()
            if fields and fields[0] == "Z":
                return None
            return f"proc:{pid}:{fields[19]}"
        except (OSError, ValueError, IndexError):
            return None
    try:
        os.kill(int(pid), 0)
    except OSError:
        return None
    return f"pid:{pid}"  # no start-time source on this platform


def same_process_alive(pid: int | None, identity: str | None) -> bool:
    """True only when the pid is alive AND still the process we recorded."""
    if not pid:
        return False
    current = process_identity(pid)
    if current is None:
        return False
    if not identity:
        return False  # cannot prove it is ours
    return current == identity


class OwnedProcess:
    """A child process plus the OS handle that owns its whole tree."""

    def __init__(self, proc: subprocess.Popen, job=None):
        self.proc = proc
        self.job = job
        self.pid = proc.pid
        self.identity = process_identity(proc.pid)

    def alive(self) -> bool:
        return self.proc.poll() is None

    def terminate_tree(self) -> str:
        """Hard-stop the process and all descendants it owns."""
        if IS_WINDOWS and self.job is not None:
            try:
                if _win()["k32"].TerminateJobObject(self.job, 1):
                    return "terminated job (process tree)"
            except Exception:
                pass
        if sys.platform != "win32":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
                return "killed process group"
            except OSError:
                pass
        try:
            self.proc.kill()
            return "killed process"
        except OSError as exc:
            return f"kill failed: {exc}"

    def close(self) -> None:
        if IS_WINDOWS and self.job is not None:
            try:
                _win()["k32"].CloseHandle(self.job)
            except Exception:
                pass
            self.job = None


def _kill_on_close_job(pid: int):
    if not IS_WINDOWS:
        return None
    try:
        api = _win()
        ctypes, k32 = api["ctypes"], api["k32"]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = api["EXTENDED"]()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                           ctypes.byref(info), ctypes.sizeof(info)):
            k32.CloseHandle(job)
            return None
        hproc = k32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
        if not hproc:
            k32.CloseHandle(job)
            return None
        try:
            ok = k32.AssignProcessToJobObject(job, hproc)
        finally:
            k32.CloseHandle(hproc)
        if not ok:
            k32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


class OwnershipError(OSError):
    """The child could not be placed in an owned process tree; it was terminated."""


CREATE_SUSPENDED = 0x00000004


def _resume_process(proc: subprocess.Popen) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        ntdll = ctypes.WinDLL("ntdll")
        ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
        ntdll.NtResumeProcess.restype = ctypes.c_long
        return ntdll.NtResumeProcess(ctypes.c_void_p(int(proc._handle))) >= 0  # type: ignore[attr-defined]
    except Exception:
        return False


def spawn_owned(argv: list[str], cwd: str, env: dict | None = None, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE) -> OwnedProcess:
    """Start a hidden child inside its own owned tree, or fail without leaving it running.

    Windows: the child is created suspended, assigned to a kill-on-close job,
    and only then resumed, so it cannot run (or spawn descendants) unowned.
    If job assignment fails the child is killed and OwnershipError is raised.
    """
    kwargs: dict = {}
    if IS_WINDOWS:
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED
    else:
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(argv, cwd=cwd, env=env, shell=False, stdin=stdin, stdout=stdout, stderr=stderr,
                            **kwargs)
    if not IS_WINDOWS:
        return OwnedProcess(proc, None)
    job = _kill_on_close_job(proc.pid)
    if job is None or not _resume_process(proc):
        try:
            if job is not None:
                _win()["k32"].TerminateJobObject(job, 1)
                _win()["k32"].CloseHandle(job)
            proc.kill()
            proc.wait(10)
        except Exception:
            pass
        raise OwnershipError("could not place the child in an owned job object; it was terminated before running")
    return OwnedProcess(proc, job)


def run_owned(argv: list[str], cwd: str, timeout: float, env: dict | None = None) -> tuple[int | None, bytes, bool]:
    """Run a command in an owned tree; on timeout the whole tree is stopped.

    Returns (exit_code or None, combined output, timed_out).
    """
    owned = spawn_owned(argv, cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT)
    try:
        out, _ = owned.proc.communicate(timeout=timeout)
        return owned.proc.returncode, out or b"", False
    except subprocess.TimeoutExpired:
        owned.terminate_tree()
        try:
            out, _ = owned.proc.communicate(timeout=15)
        except Exception:
            out = b""
        return None, (out or b"") + b"\n--- timeout: process tree stopped ---\n", True
    finally:
        owned.close()


def spawn_detached(argv: list[str], cwd: str, env: dict | None = None, log_path: str | None = None) -> int:
    """Start a background process with no console window that outlives the caller."""
    log = open(log_path, "ab") if log_path else None
    try:
        out = log if log is not None else subprocess.DEVNULL
        spawn = partial(subprocess.Popen, argv, cwd=cwd, env=env, shell=False, close_fds=True,
                        stdin=subprocess.DEVNULL, stdout=out, stderr=out)
        if IS_WINDOWS:
            flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            try:
                child = spawn(creationflags=flags | CREATE_BREAKAWAY_FROM_JOB)
            except OSError:
                child = spawn(creationflags=flags)
        else:
            child = spawn(start_new_session=True)
        return child.pid
    finally:
        if log is not None:
            log.close()


def python_argv() -> list[str]:
    """Interpreter argv for spawning our own helpers (UTF-8 mode, unbuffered)."""
    return [sys.executable, "-X", "utf8", "-u"]
