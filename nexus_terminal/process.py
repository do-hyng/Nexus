"""Child processes: argv only, whole tree owned, cancellable, never through a shell."""
from __future__ import annotations

import contextlib
import os
import queue
import signal
import subprocess
import sys
import threading
import time

WINDOWS = sys.platform == "win32"
_NO_WINDOW, _NEW_GROUP, _SUSPENDED = 0x08000000, 0x00000200, 0x00000004
_api = None


def _kernel():
    global _api
    if _api is None:
        import ctypes
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", w.DWORD),
                        ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", w.DWORD),
                        ("f", ctypes.c_size_t), ("g", w.DWORD), ("h", w.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("io", ctypes.c_ulonglong * 6), ("m", ctypes.c_size_t * 4)]

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes, k.CreateJobObjectW.restype = [ctypes.c_void_p, w.LPCWSTR], w.HANDLE
        k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.QueryInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD,
                                                ctypes.POINTER(w.DWORD)]
        k.OpenProcess.argtypes, k.OpenProcess.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
        k.QueryFullProcessImageNameW.argtypes = [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)]
        k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        k.CloseHandle.argtypes = [w.HANDLE]
        k.CreateToolhelp32Snapshot.argtypes, k.CreateToolhelp32Snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE
        k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, ctypes.c_void_p]
        k.GetProcessTimes.argtypes = [w.HANDLE, *[ctypes.POINTER(ctypes.c_uint64)] * 4]
        k.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        nt = ctypes.WinDLL("ntdll")
        nt.NtResumeProcess.argtypes, nt.NtResumeProcess.restype = [w.HANDLE], ctypes.c_long
        _api = (ctypes, k, nt, Extended)
    return _api


def _born(handle):
    """When a process started, or None once it has ended."""
    ctypes, k, _, _ = _kernel()
    start, end, a, b = (ctypes.c_uint64() for _ in range(4))
    if not k.GetProcessTimes(handle, *map(ctypes.byref, (start, end, a, b))) or end.value:
        return None
    return start.value


def _descendants(pid):
    """Numbers and open handles of a process and everything that ``pid`` started, directly or not.

    Windows starts Store apps, such as its Python, outside the job of their caller.
    A process counts only if its parent still runs and is older, because Windows
    reuses process numbers.
    """
    ctypes, k, _, _ = _kernel()
    from ctypes import wintypes as w

    class Entry(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD), ("heap", ctypes.c_size_t),
                    ("module", w.DWORD), ("threads", w.DWORD), ("parent", w.DWORD), ("base", w.LONG),
                    ("flags", w.DWORD), ("name", w.WCHAR * 260)]

    children, entry = {}, Entry()
    entry.size = ctypes.sizeof(entry)
    snapshot = k.CreateToolhelp32Snapshot(2, 0)
    if snapshot in (None, ctypes.c_void_p(-1).value):
        return []
    try:
        more = k.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            children.setdefault(entry.parent, []).append(entry.pid)
            more = k.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        k.CloseHandle(snapshot)
    root = k.OpenProcess(0x1001, False, pid)  # PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION
    found, seen = [(pid, root)] if root else [], {pid, os.getpid()}
    for parent, handle in found:  # grows while it is walked
        since = _born(handle)
        for child in children.get(parent, ()) if since else ():
            if child in seen:
                continue
            seen.add(child)
            opened = k.OpenProcess(0x1001, False, child)
            if opened and (_born(opened) or 0) >= since:
                found.append((child, opened))
            elif opened:
                k.CloseHandle(opened)
    return found


def _image(pid):
    """The program file of a running process, or None."""
    ctypes, kernel, _, _ = _kernel()
    handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        path = ctypes.create_unicode_buffer(32768)
        length = ctypes.wintypes.DWORD(len(path))
        found = kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length))
        return os.path.normcase(os.path.realpath(path.value)) if found else None
    finally:
        kernel.CloseHandle(handle)


class Clients:
    """Only processes owned by this application. Login consoles are independent."""

    def __init__(self):
        self.closed = False
        self.running = set()

    def close(self):
        self.closed = True

    def check(self):
        if self.closed:
            raise InterruptedError("작업을 취소했습니다.")

    def kill(self):
        for child in self.running.copy():
            child.kill(wait=False)


clients = Clients()


class Child:
    """A process plus everything it starts. On Windows it cannot run before it is owned."""

    def __init__(self, argv: list[str], cwd: str, env: dict, stdin=subprocess.PIPE, stderr=subprocess.PIPE):
        self.job = None
        self._lock = threading.Lock()
        kwargs: dict = {"creationflags": _NO_WINDOW | _NEW_GROUP | _SUSPENDED} if WINDOWS \
            else {"start_new_session": True}
        clients.check()
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, shell=False, stdin=stdin,
                                     stdout=subprocess.PIPE, stderr=stderr, **kwargs)
        try:
            if WINDOWS:
                self._own()
            clients.running.add(self)
            clients.check()  # closing can overtake process creation
        except BaseException:
            self.proc.kill()
            self.proc.wait(10)
            self.close()
            raise

    def _own(self) -> None:
        ctypes, k, nt, extended = _kernel()
        self.job = k.CreateJobObjectW(None, None)
        info = extended()
        info.Basic.LimitFlags = 0x2000  # kill on job close
        handle = int(self.proc._handle)  # type: ignore[attr-defined]
        if not (self.job
                and k.SetInformationJobObject(self.job, 9, ctypes.byref(info), ctypes.sizeof(info))
                and k.AssignProcessToJobObject(self.job, handle)
                and not clients.closed and nt.NtResumeProcess(handle) >= 0):
            raise OSError("프로세스를 안전하게 관리할 수 없어 시작하지 않았습니다")

    def alone(self):
        """Only the long-lived CLI remains. Never assume an unknown child tree is idle."""
        if not self.job or self.proc.poll() is not None:
            return False
        ctypes, kernel, _, _ = _kernel()

        class Jobs(ctypes.Structure):
            _fields_ = [("assigned", ctypes.c_uint32), ("count", ctypes.c_uint32), ("pids", ctypes.c_size_t * 16)]

        info = Jobs()
        if (not kernel.QueryInformationJobObject(self.job, 3, ctypes.byref(info), ctypes.sizeof(info), None)
                or info.count != info.assigned or not 1 <= info.count <= 16):
            return False
        ids = set(info.pids[:info.count])
        if self.proc.pid not in ids:
            return False
        for pid, handle in _descendants(self.proc.pid):
            kernel.CloseHandle(handle)
            ids.add(pid)  # a Store program runs outside the job, but it still works for this client
        # Windows also puts conhost and the venv launcher/interpreter pair in the job.
        helpers = {os.path.normcase(os.path.join(os.environ.get("SystemRoot", ""), "System32", "conhost.exe"))}
        if self.proc.args[0] == sys.executable and sys.executable != getattr(sys, "_base_executable", sys.executable):
            helpers.add(_image(os.getpid()))  # this very interpreter, wherever the launcher found it
        for pid in ids - {self.proc.pid}:
            image = _image(pid)
            if not image or image not in helpers:
                return False
            helpers.remove(image)
        return True

    def kill(self, *, wait=True) -> None:
        if WINDOWS and self.job:
            kernel = _kernel()[1]
            outside = _descendants(self.proc.pid) if self.proc.poll() is None else []
            with self._lock:  # the application deadline may coincide with ordinary cleanup
                if self.job:
                    kernel.TerminateJobObject(self.job, 1)
            for _, handle in outside:
                kernel.TerminateProcess(handle, 1)
                kernel.CloseHandle(handle)
        elif not WINDOWS:
            with contextlib.suppress(OSError):
                os.killpg(self.proc.pid, signal.SIGKILL)
        with contextlib.suppress(OSError):
            self.proc.kill()
        if wait:
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(10)

    def close(self) -> None:
        clients.running.discard(self)
        with self._lock:
            if self.job:
                _kernel()[1].CloseHandle(self.job)  # also ends any leftover descendant
                self.job = None
        if not WINDOWS:
            with contextlib.suppress(OSError):
                os.killpg(self.proc.pid, signal.SIGKILL)


def capture(argv: list[str], cwd: str, env: dict, timeout: float = 30, merge: bool = True,
            *, payload: bytes | None = None) -> tuple[int | None, str]:
    """Run a metadata command. Returns (exit code or None on timeout, output)."""
    child = Child(argv, cwd, env, stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
                  stderr=subprocess.STDOUT if merge else subprocess.DEVNULL)
    try:
        clients.check()
        out, _ = child.proc.communicate(input=payload, timeout=timeout)
        return child.proc.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return None, ""
    finally:
        if child.proc.poll() is None:
            child.kill()
        child.close()


def foreground(argv: list[str], cwd: str, env: dict) -> int:
    """Hand the real console to an official CLI (login or its own UI)."""
    clients.check()
    proc = subprocess.Popen(argv, cwd=cwd, env=env, shell=False)
    interrupts = 0
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:  # the CLI received Ctrl+C too; let it finish by itself
            interrupts += 1
            if interrupts >= 3:
                proc.kill()


class Outcome:
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.stderr = ""
        self.stopped: str | None = None  # cancel | timeout | fatal | linger


def stream(argv: list[str], cwd: str, env: dict, payload: bytes, collector, *, keep_stdin: bool = False,
           timeout: float = 3600, heartbeat=None, beat_every: float = 15, linger: float = 15) -> Outcome:
    """Feed ``payload`` and pass each stdout line to ``collector.feed`` until the turn ends.

    ``collector`` exposes ``done`` (terminal event seen) and ``fatal`` (stop now).
    """
    out = Outcome()
    child = Child(argv, cwd, env)
    proc = child.proc
    lines: queue.Queue = queue.Queue()

    def read(name, pipe):
        with contextlib.suppress(OSError, ValueError), pipe:
            for raw in iter(pipe.readline, b""):
                lines.put((name, raw.decode("utf-8", "replace")))
        lines.put((name, None))

    def write():
        with contextlib.suppress(OSError, ValueError):
            clients.check()
            proc.stdin.write(payload)
            proc.stdin.flush()
        if not keep_stdin:
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.close()

    threads = []
    for target, args in ((read, ("out", proc.stdout)), (read, ("err", proc.stderr)), (write, ())):
        thread = threading.Thread(target=target, args=args, daemon=True)
        thread.start()
        threads.append(thread)
    start = last = time.monotonic()
    done_at = exited_at = None
    open_pipes, errors = 2, []
    try:
        while True:
            try:
                name, line = lines.get(timeout=0.2)
            except queue.Empty:
                name = line = None
            now = time.monotonic()
            if name and line is None:
                open_pipes -= 1
            elif name == "err":
                errors = (errors + [line])[-20:]
            elif name:
                last = now
                collector.feed(line)
                if collector.fatal:
                    out.stopped = "fatal"
                    break
                if collector.done and done_at is None:
                    done_at = now
                    if keep_stdin:
                        with contextlib.suppress(OSError, ValueError):
                            proc.stdin.close()
            if proc.poll() is not None:
                exited_at = exited_at or now
                # A leftover grandchild may hold the pipes open after the CLI exits.
                if open_pipes == 0 or (name is None and now - exited_at > 1):
                    break
            elif done_at is not None and now - done_at > linger:
                out.stopped = "linger"
                break
            elif done_at is None and now - start > timeout:
                out.stopped = "timeout"
                break
            if heartbeat and now - last >= beat_every:
                last = now
                heartbeat(int(now - start))
    except KeyboardInterrupt:
        out.stopped = "cancel"
    finally:
        if proc.poll() is None:
            child.kill()
        child.close()
        # Reap the pipe readers after the process tree releases its handles.
        for thread in threads:
            thread.join(0.4)
        if keep_stdin and not threads[-1].is_alive():
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.close()
    out.returncode = proc.returncode
    out.stderr = "".join(errors)
    return out
