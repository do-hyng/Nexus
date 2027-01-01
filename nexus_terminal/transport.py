"""Long-lived, owned JSONL subprocess. Reads and writes never block the UI thread."""
from __future__ import annotations

import contextlib
import json
import queue
import subprocess
import threading
import time
from collections import deque

from . import outbox, process, providers
from .scratch import Scratch


class Interrupted(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(detail)
        self.kind, self.detail = kind, detail


class Refused(Interrupted):
    """The client answered a request with an error and keeps running."""


class CannotResume(Interrupted):
    """A definitive refusal of the linked conversation, before the client can do work."""
    def __init__(self):
        super().__init__("session", "이 AI의 대화를 이어갈 수 없어 압축하지 않았습니다.")


def prompt_queued(worker, receipt):
    """Later additions have their own receipts. Keep the first for an interrupted command."""
    if not getattr(worker, "started", False):
        worker.written = receipt
        worker.started = True


class Pipe:
    def __init__(self, argv, cwd, provider, *, journal=None, write=False, main=False):
        env = providers.run_env(provider)
        if main and provider == "claude":
            # Otherwise the user's connectors may arrive behind the second prompt.
            env.setdefault("MCP_CONNECTION_NONBLOCKING", "0")
            env.setdefault("MCP_CONNECT_TIMEOUT_MS", "3000")
            if "--resume" in argv:
                env["CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"] = "1"
        self.scratch = Scratch(journal, provider, env, write)
        try:
            self.child = process.Child(argv, cwd, env)
        except BaseException:
            self.scratch.close()
            raise
        self.proc = self.child.proc
        self.lines = queue.Queue()
        self.send_queue = queue.Queue()
        self.cancelled = lambda: False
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
                for payload, cancelled, written in iter(self.send_queue.get, None):
                    # Configuration, resume and instructions go through the same gate as prompts.
                    if cancelled and (process.clients.closed or cancelled()):
                        continue
                    stream.write(payload)
                    stream.flush()
                    written.set()
        except (OSError, ValueError):
            self.lines.put(None)

    def send(self, obj):
        return self._queue(obj, self.cancelled)

    def _queue(self, obj, cancelled):
        if self.closed or self.proc.poll() is not None:
            self._ended()
        payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        written = threading.Event()
        self.send_queue.put((payload, cancelled, written))
        return written

    def interrupt(self, packet, acknowledged):
        """Give this child a short chance to cancel its turn before process cleanup."""
        deadline = time.monotonic() + .35
        try:
            self._queue(packet, None)  # only this interrupt can still go out
            while (left := deadline - time.monotonic()) > 0:
                if acknowledged(self.receive(left)):
                    return
        except (Interrupted, OSError, TypeError, AttributeError):
            # Cancellation wins over EOF or a malformed acknowledgement.
            pass

    def _ended(self):
        detail = " ".join(self.errors.copy()).strip()
        if not detail and not self.closed:
            detail = "작업이 끝나기 전에 공식 CLI 프로그램이 종료됐습니다."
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

    def wake(self):
        """End the current wait in ``receive``. To the reader it is one more quiet moment."""
        self.lines.put(b"{}")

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
            # Closing a stream that is still being read waits for whoever holds its other end.
            for stream, reader in zip((self.proc.stdout, self.proc.stderr), self.threads):
                if not reader.is_alive():
                    with contextlib.suppress(OSError, ValueError):
                        stream.close()


class Clock:
    """One time budget per stage, including all joined user messages."""
    def __init__(self, timeout, progress, take, cancelled=None, owed=None):
        self.start = self.last = time.monotonic()
        self.deadline = self.start + timeout
        self.progress, self.take = progress, take
        self.poll_at = self.start
        self.cancelled = cancelled
        self.approval = None
        self.crew = None  # helpers working beside the main agent
        self.direct = None  # whole-request reply for this run only
        self.collector = None
        self.added = False
        self.nudged = False
        self.owed = [] if owed is None else owed  # what the client has not confirmed yet, saved with the request
        # What went out as a reply or into a running turn, by the number it was sent with. The client shows that number again
        # once it has the content. Nothing else proves it: other events come in between, and the same words may come twice.
        self.replied = {}
        self.unsure = set()  # entries that go out once more although they may have arrived
        self.watch = self.confirmed = None  # called before each message, and when that list changed

    def received(self, rows):
        """The client confirmed these entries, so a retry must not send them again."""
        if outbox.drop(self.owed, rows):
            self.store()

    def arrived(self, call, only=None):
        """The client showed that it has what was sent for this call. ``only``: no more than these reports of it."""
        self.received([*self.replied.pop(call, ()), *(self.crew.arrived(call, only) if self.crew else ())])

    def ended(self, call, error=None):
        """The client is done with this call. ``error``: what it says instead of a result.

        A helper that failed is reported as an error as well, so it depends on whether the error is our own reply."""
        if self.direct and self.direct.ref == call:
            self.direct.received = error is None
            return  # the report stays durable until the answer is committed
        if error is None or self.crew and self.crew.echoed(call, error):
            self.arrived(call)

    def doubt(self):
        """The turn is over, and the client never showed that it has these. They go out again, marked as uncertain.

        A sign that comes later still counts, for exactly what went out with that number."""
        left = {row["id"] for row in self.owed}
        rows = [row for sent in self.replied.values() for row in sent if row["id"] in left]
        for row in rows:
            row["state"] = outbox.WAITING
        self.unsure |= {row["id"] for row in (*rows, *(self.crew.doubt() if self.crew else ()))}

    def store(self):
        if self.confirmed:
            self.confirmed()

    def ask(self, request) -> bool | None:
        """Only True grants access. False records a refusal, None means no decision was made."""
        if not self.approval:
            return None
        self.check_cancel()
        before = time.monotonic()
        try:
            response = self.approval(request)
            self.check_cancel()
            return response if response is True or response is False else None
        finally:
            pause = time.monotonic() - before
            self.deadline += pause
            self.last += pause

    def check_cancel(self):
        if self.cancelled and self.cancelled():
            raise KeyboardInterrupt

    def receive(self, pipe):
        self.check_cancel()
        if self.watch:
            self.watch()
        if self.crew:
            self.crew.tick(self)
        now = time.monotonic()
        if now >= self.deadline:
            raise Interrupted("timeout")
        if now - self.last >= 15:
            self.progress(f"작업 중… {int(now - self.start)}초")
            self.last = now
        return pipe.receive(self.deadline - now)

    def fetch(self, close=False):
        """Take what the user has sent so far. It goes out before anything that follows. ``take`` notes it in ``owed``."""
        new = self.take(close)
        self.added |= bool(new)
        self.nudged = self.nudged or bool(new) and not close

    def poll(self):
        """Look for new messages, but not with every event."""
        self.check_cancel()
        now = time.monotonic()
        if now >= self.poll_at:
            self.poll_at = now + 0.18
            self.fetch()
            self.check_cancel()

    def waiting(self):
        return [row for row in self.owed if row["state"] == outbox.WAITING]

    def outgoing(self):
        """What goes out now, in order. It stays noted until the client confirms it."""
        rows = self.waiting()
        for row in rows:
            row["state"] = outbox.SENT
        return rows

    def additions(self):
        self.poll()
        # Never steer a turn that we are ending. The next prompt drains this same
        # queue after the completed answer is recorded, with each receipt intact.
        if self.direct:
            return []
        return self.outgoing()
