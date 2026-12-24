"""Long-lived, owned JSONL subprocess. Reads and writes never block the UI thread."""
from __future__ import annotations

import contextlib
import json
import queue
import subprocess
import threading
import time
from collections import deque

from . import process, providers
from .scratch import Scratch


class Interrupted(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail)
        self.kind, self.detail = kind, detail


class Pipe:
    def __init__(self, argv, cwd, provider, *, journal=None, write=False):
        env = providers.run_env(provider)
        self.scratch = Scratch(journal, provider, env, write)
        try:
            self.child = process.Child(argv, cwd, env)
        except BaseException:
            self.scratch.close()
            raise
        self.proc = self.child.proc
        self.lines = queue.Queue()
        self.send_queue = queue.Queue()
        self.errors = deque(maxlen=10)
        self.closed = False
        self.threads = []
        try:
            for target in (self._read, self._drain, self._write):
                t = threading.Thread(target=target, daemon=True)
                t.start()
                self.threads.append(t)
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            with contextlib.suppress(OSError, ValueError):
                for line in self.proc.stdout:
                    self.lines.put(line)
        finally:
            self.lines.put(None)

    def _drain(self):
        with contextlib.suppress(OSError, ValueError):
            for line in self.proc.stderr:
                self.errors.append(line.decode("utf-8", "replace")[-800:])

    def _write(self):
        try:
            with self.proc.stdin as stream:
                for payload in iter(self.send_queue.get, None):
                    stream.write(payload)
                    stream.flush()
        except (OSError, ValueError):
            self.lines.put(None)

    def send(self, obj):
        if self.closed or self.proc.poll() is not None:
            self._ended()
        self.send_queue.put(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")

    def _ended(self):
        detail = " ".join(self.errors.copy()).strip()
        kind = providers.classify_error(detail)
        raise Interrupted(kind if kind != "error" else "unfinished", detail)

    def receive(self, seconds):
        try:
            line = self.lines.get(timeout=min(0.12, max(0, seconds)))
        except queue.Empty:
            if self.proc.poll() is not None:
                self._ended()
            return {}
        if line is None:
            self._ended()
        try:
            item = json.loads(line)
            if isinstance(item, dict):
                return item
        except (ValueError, RecursionError):
            pass
        return {}  # vendor banner or progress outside the JSON channel

    def close(self, force=False):
        if self.closed:
            return
        self.closed = True
        self.send_queue.put(None)
        try:
            if not force:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    self.proc.wait(1.5)
        finally:
            if self.proc.poll() is None:
                self.child.kill()
            self.child.close()
            self.scratch.close()
            for thread in self.threads:
                thread.join(0.4)
            for stream in (self.proc.stdout, self.proc.stderr):
                with contextlib.suppress(OSError, ValueError):
                    stream.close()


class Clock:
    """One time budget per stage, including all joined user messages."""
    def __init__(self, timeout, progress, take, cancelled=None):
        self.start = self.last = time.monotonic()
        self.deadline = self.start + timeout
        self.progress, self.take = progress, take
        self.poll_at = self.start
        self.cancelled = cancelled
        self.approval = None

    def ask(self, request):
        if not self.approval:
            return False
        self.check_cancel()
        before = time.monotonic()
        try:
            response = self.approval(request)
            self.check_cancel()
            return response is True
        finally:
            pause = time.monotonic() - before
            self.deadline += pause
            self.last += pause

    def check_cancel(self):
        if self.cancelled and self.cancelled():
            raise KeyboardInterrupt

    def receive(self, pipe):
        self.check_cancel()
        now = time.monotonic()
        if now >= self.deadline:
            raise Interrupted("timeout")
        if now - self.last >= 15:
            self.progress(f"작업 중… {int(now - self.start)}초")
            self.last = now
        return pipe.receive(self.deadline - now)

    def additions(self):
        self.check_cancel()
        now = time.monotonic()
        if now < self.poll_at:
            return []
        self.poll_at = now + 0.18
        batch = self.take(False)
        self.check_cancel()
        return batch
