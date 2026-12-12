"""Child-process and loopback-HTTP harness for the inventory reservation evaluator.

Standard library only. Never imports target code; the service is always run as a
separate child process (current sys.executable) with a temp DB and temp clock file.
"""
import atexit
import http.client
import json
import os
import select
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import Counter

T0 = 1_700_000_000
MAX_BODY = 1_048_576

STARTUP_TIMEOUT_S = 20.0
REQUEST_TIMEOUT_S = 20.0
CONNECT_WAIT_S = 10.0          # allowed wait for refused connects (full backlog); no bytes sent yet
STOP_TIMEOUT_S = 10.0
CONCURRENCY_JOIN_S = 90.0
EARLY_RESPONSE_WAIT_S = 2.0     # oversize-body probe: time to wait for an early 413 before sending body
MAX_CONSECUTIVE_START_FAILURES = 3

NO_BODY = object()
ANY = object()
MISSING = "<missing>"


class ServiceError(Exception):
    """The target service could not be started, died, or could not be reached."""


class _State:
    target = None
    consecutive_start_failures = 0
    live = set()
    lock = threading.Lock()


def configure(target_dir):
    _State.target = target_dir
    _State.consecutive_start_failures = 0


def _stop_all_live():
    with _State.lock:
        servers = list(_State.live)
    for srv in servers:
        try:
            srv.stop()
        except Exception:
            pass


atexit.register(_stop_all_live)


def remove_tree(path):
    for _ in range(20):
        shutil.rmtree(path, ignore_errors=True)
        if not os.path.exists(path):
            return
        time.sleep(0.1)


class Resp:
    def __init__(self, method, path, status, raw):
        self.method = method
        self.path = path
        self.status = status
        self.raw = raw or b""
        self.json = None
        if self.raw:
            try:
                self.json = json.loads(self.raw.decode("utf-8"))
            except Exception:
                self.json = None

    @property
    def label(self):
        p = self.path if len(self.path) <= 100 else self.path[:100] + "..."
        return f"{self.method} {p}"

    @property
    def error_code(self):
        j = self.json
        if isinstance(j, dict) and isinstance(j.get("error"), dict):
            return j["error"].get("code")
        return None

    def snippet(self, n=240):
        text = self.raw[:n].decode("utf-8", "replace")
        return text + ("..." if len(self.raw) > n else "")


class Server:
    """One owned service process bound to a private DB (+ optional clock file)."""

    def __init__(self, workdir, use_clock=True):
        self.workdir = workdir
        self.db_path = os.path.join(workdir, "service.sqlite3")
        self.clock_path = os.path.join(workdir, "clock.txt") if use_clock else None
        self.proc = None
        self.port = None
        self.startup_info = None
        self.now = None
        self._pump = None
        self._stderr_file = None
        self._stderr_path = None
        self._starts = 0
        if use_clock:
            self.set_clock(T0)

    # ----- deterministic clock (atomic replace between requests) -----
    def set_clock(self, t):
        t = int(t)
        tmp = self.clock_path + ".next"
        with open(tmp, "w", encoding="ascii") as f:
            f.write(str(t))
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(100):
            try:
                os.replace(tmp, self.clock_path)
                break
            except PermissionError:
                if attempt == 99:
                    raise ServiceError("could not atomically replace clock file (held open by service?)")
                time.sleep(0.02)
        self.now = t

    # ----- process lifecycle -----
    def start(self):
        with _State.lock:
            if _State.consecutive_start_failures >= MAX_CONSECUTIVE_START_FAILURES:
                raise ServiceError(
                    f"not started: service failed to start in {MAX_CONSECUTIVE_START_FAILURES} consecutive attempts")
        try:
            self._start()
        except BaseException:
            with _State.lock:
                _State.consecutive_start_failures += 1
            raise
        with _State.lock:
            _State.consecutive_start_failures = 0

    def _stderr_tail(self, limit=800):
        if not self._stderr_path:
            return ""
        try:
            with open(self._stderr_path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                f.seek(max(0, size - limit))
                data = f.read()
            return data.decode("utf-8", "replace").strip()
        except OSError:
            return ""

    def _fail_start(self, msg):
        proc = self.proc
        code = proc.poll() if proc is not None else None
        self.stop()
        tail = self._stderr_tail()
        detail = msg
        if code is not None:
            detail += f" (exit code {code})"
        if tail:
            detail += f"; stderr tail: {tail}"
        raise ServiceError(detail)

    def _start(self):
        if self.proc is not None:
            raise ServiceError("harness bug: server already running")
        app = os.path.join(_State.target, "app.py")
        if not os.path.isfile(app):
            raise ServiceError("app.py not found in target directory")
        cmd = [sys.executable, app, "--db", self.db_path, "--port", "0"]
        if self.clock_path:
            cmd += ["--clock-file", self.clock_path]
        self._starts += 1
        self._stderr_path = os.path.join(self.workdir, f"service-stderr-{self._starts}.log")
        self._stderr_file = open(self._stderr_path, "wb")
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"   # keep target directory unchanged
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.Popen(cmd, cwd=self.workdir, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=self._stderr_file, env=env)
        self.proc = proc
        with _State.lock:
            _State.live.add(self)

        got = threading.Event()
        box = {}

        def pump():
            try:
                box["line"] = proc.stdout.readline()
            except Exception as exc:  # pragma: no cover - defensive
                box["exc"] = exc
            finally:
                got.set()
            try:  # keep draining so the child never blocks on a full stdout pipe
                while proc.stdout.read(65536):
                    pass
            except Exception:
                pass

        self._pump = threading.Thread(target=pump, name="service-stdout", daemon=True)
        self._pump.start()
        if not got.wait(STARTUP_TIMEOUT_S):
            self._fail_start(f"no complete first stdout line within {STARTUP_TIMEOUT_S:.0f}s")
        line = box.get("line") or b""
        if not line.strip():
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                pass
            self._fail_start("service closed stdout or exited before writing the startup line")
        try:
            info = json.loads(line.decode("utf-8").strip())
        except Exception:
            self._fail_start(f"first stdout line is not JSON: {line[:200]!r}")
        port = info.get("port") if isinstance(info, dict) else None
        if not (isinstance(info, dict) and info.get("host") == "127.0.0.1"
                and type(port) is int and 0 < port < 65536):
            self._fail_start('first stdout line must be {"host":"127.0.0.1","port":BOUND_PORT}; got '
                             + repr(line[:200]))
        self.port = port
        self.startup_info = info

    def stop(self):
        proc = self.proc
        if proc is None:
            return
        self.proc = None
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(STOP_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(STOP_TIMEOUT_S)
        finally:
            if self._pump is not None:
                self._pump.join(5)
                self._pump = None
            try:
                proc.stdout.close()
            except Exception:
                pass
            if self._stderr_file is not None:
                try:
                    self._stderr_file.close()
                except Exception:
                    pass
                self._stderr_file = None
            with _State.lock:
                _State.live.discard(self)

    def restart(self):
        self.stop()
        self.start()

    # ----- HTTP -----
    def _connect(self, timeout):
        deadline = time.monotonic() + CONNECT_WAIT_S
        while True:
            proc = self.proc
            if proc is None:
                raise ServiceError("service process is not running")
            code = proc.poll()
            if code is not None:
                tail = self._stderr_tail(400)
                raise ServiceError(f"service process exited unexpectedly (exit code {code})"
                                   + (f"; stderr tail: {tail}" if tail else ""))
            try:
                return socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
            except (ConnectionRefusedError, ConnectionResetError):
                # Connection never established, so nothing was sent: safe to retry connect only.
                if time.monotonic() >= deadline:
                    raise ServiceError(f"connection refused for {CONNECT_WAIT_S:.0f}s")
                time.sleep(0.05)

    def request(self, method, path, body=NO_BODY, raw=None, headers=None, timeout=REQUEST_TIMEOUT_S):
        """Exactly one HTTP request on a fresh connection; never retried after sending."""
        hdrs = {"Connection": "close"}
        data = None
        if body is not NO_BODY:
            data = json.dumps(body).encode("utf-8")
        elif raw is not None:
            data = raw
        if data is not None:
            hdrs["Content-Type"] = "application/json"
        if headers:
            hdrs.update(headers)
        sock = self._connect(timeout)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn.sock = sock
        try:
            conn.request(method, path, body=data, headers=hdrs)
            resp = conn.getresponse()
            payload = resp.read()
            return Resp(method, path, resp.status, payload)
        finally:
            conn.close()

    def request_oversized(self, method, path, body, headers=None, timeout=REQUEST_TIMEOUT_S):
        """Send headers first; if the server answers early (e.g. 413 from Content-Length) do not
        push the body (avoids RST races); otherwise send the body and read the response."""
        lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}",
                 "Content-Type: application/json", f"Content-Length: {len(body)}", "Connection: close"]
        for k, v in (headers or {}).items():
            lines.append(f"{k}: {v}")
        sock = self._connect(timeout)
        try:
            sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            readable, _, _ = select.select([sock], [], [], EARLY_RESPONSE_WAIT_S)
            if not readable:
                try:
                    sock.sendall(body)
                except OSError:
                    pass
            resp = http.client.HTTPResponse(sock, method=method)
            try:
                resp.begin()
                payload = resp.read()
                return Resp(method, path, resp.status, payload)
            finally:
                resp.close()
        finally:
            try:
                sock.close()
            except OSError:
                pass


def run_concurrently(calls, join_timeout=CONCURRENCY_JOIN_S):
    """Run zero-arg callables simultaneously (barrier start). Transport failures are test failures."""
    n = len(calls)
    barrier = threading.Barrier(n)
    results = [None] * n

    def worker(i):
        try:
            barrier.wait(timeout=30)
        except threading.BrokenBarrierError:
            pass
        try:
            results[i] = calls[i]()
        except BaseException as exc:
            results[i] = exc

    threads = [threading.Thread(target=worker, args=(i,), daemon=True, name=f"client-{i}") for i in range(n)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + join_timeout
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    stuck = sum(1 for t in threads if t.is_alive())
    if stuck:
        raise AssertionError(f"{stuck} of {n} concurrent requests did not complete within {join_timeout:.0f}s")
    failures = [r for r in results if isinstance(r, BaseException)]
    if failures:
        first = failures[0]
        raise AssertionError(f"{len(failures)} of {n} concurrent requests got no HTTP response; first: "
                             f"{type(first).__name__}: {first}")
    return results


def tally(resps):
    return dict(Counter(f"{r.status} {r.error_code}" if r.error_code else str(r.status) for r in resps))


def norm(v):
    """Tag bools/floats so that JSON true/1.0 never compare equal to the integer 1."""
    if isinstance(v, bool):
        return f"<bool {v}>"
    if isinstance(v, float):
        return f"<float {v!r}>"
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return [norm(x) for x in v]
    return v
