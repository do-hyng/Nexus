"""Schedule writes in the window and keep the cross-process lock intact."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Callable

from nexus_terminal.config import file_lock
from nexus_terminal.sessions import path_key, workspace_lock


class ProjectLeases:
    """Only private output directories in this window can share a parent lease.

    Each output still has its own exclusive lock in Session.execute. A standalone
    another window or a deletion cannot enter while a writer is live.
    """

    def __init__(self):
        self._lock = Lock()
        self._owners = {}

    @contextmanager
    def share(self, folder):
        key = workspace_lock(folder)
        with self._lock:
            if key not in self._owners:
                stack = ExitStack()
                stack.enter_context(file_lock(key, timeout=0.3))
                self._owners[key] = (stack, 0)
            stack, count = self._owners[key]
            self._owners[key] = (stack, count + 1)
        try:
            yield
        finally:
            with self._lock:
                stack, count = self._owners[key]
                if count == 1:
                    del self._owners[key]
                    stack.close()
                else:
                    self._owners[key] = (stack, count - 1)


@dataclass
class Write:
    page: object
    target: Path
    start: Callable

    def conflicts(self, other):
        return self.target.is_relative_to(other.target) or other.target.is_relative_to(self.target)


class Writers:
    """GUI thread only. A queued direct edit keeps its place ahead of later writers."""

    def __init__(self):
        self.active = {}
        self.pending = []
        self.leases = ProjectLeases()

    def claim(self, page, folder):
        """Take a folder at once for a deletion, or not at all. Work above or below it counts as well."""
        job = Write(page, Path(path_key(folder)), None)
        if any(job.conflicts(other) for other in (*self.active.values(), *self.pending)):
            return False
        self.active[page] = job
        return True

    def submit(self, page, target, start):
        job = Write(page, Path(path_key(target)), start)
        self.pending.append(job)
        self.drain()
        return page in self.active

    def finish(self, page, *, closing=False):
        self.active.pop(page, None)
        self.pending = [job for job in self.pending if job.page is not page]
        if not closing:
            self.drain()

    def drain(self):
        waiting = []
        ready = []
        for job in self.pending:
            if any(job.conflicts(other) for other in self.active.values()) or any(
                    job.conflicts(other) for other in waiting):
                waiting.append(job)
            else:
                self.active[job.page] = job
                ready.append(job)
        self.pending = waiting
        for job in ready:
            job.start()
