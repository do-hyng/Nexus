"""Schedule writes in the window and keep the cross-process lock intact."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Callable

from nexus_terminal.sessions import path_key, workspace_lock, writing


class ProjectLeases:
    """Legacy private output directories in this window share one exclusive parent lease.

    Each output keeps its own exclusive lock. A direct edit or a deletion must wait.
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
                stack.enter_context(writing(folder))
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
    start: Callable | None
    shared: bool = False

    def conflicts(self, other):
        if self.shared and other.shared and self.target == other.target:
            return False
        return self.target.is_relative_to(other.target) or other.target.is_relative_to(self.target)


class Writers:
    """GUI thread only. Only direct chats editing the same project can share a target.

    A pending exclusive or nested job keeps its place ahead of later overlapping writers.
    """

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

    def submit(self, page, target, start, *, shared=False):
        job = Write(page, Path(path_key(target)), start, shared)
        self.pending.append(job)
        self.drain()
        return page in self.active

    def sharing(self, page):
        job = self.active.get(page)
        return bool(job and job.shared and any(
            peer is not job and peer.shared and peer.target == job.target for peer in self.active.values()))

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
