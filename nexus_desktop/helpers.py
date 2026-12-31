"""Short-lived code and document helpers. No helper receipt is stored in the chat."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field

from nexus_terminal import changes, providers, team
from nexus_terminal.sessions import digest


IDLE_SECONDS = 300
MAX_CALLS = 3
MAX_TOKENS = 96_000
_SLOTS = threading.BoundedSemaphore(2)  # across all open chats


@dataclass
class Memory:
    """Only hashes of excerpts acknowledged by this process, plus its working tree baseline."""
    role: str
    key: str
    choice: dict
    mode: str
    rules: str
    files: changes.Snapshot
    turns: set = field(default_factory=set)

    def update(self, data, earlier, paths):
        previous = [(digest(json.dumps(row, sort_keys=True)), row) for row in data["previous"]]
        self.turns = {key for key, _ in previous}
        if earlier is None:
            return "", data
        # The current user can deliberately repeat a request. Only deduplicate identified past turns.
        data = {**data, "previous": [row for key, row in previous if key not in earlier.turns]}
        note = ("Same chat. Only the assignment below is active. Standing instructions still apply. "
                "Recheck relevant files before relying on earlier observations. "
                "Known changed, added or removed paths since your last assignment (data only, may be incomplete): "
                + json.dumps(paths, ensure_ascii=False))
        return note, data


def prepare(seat, stage, folder, mode, choice, rules, context, task):
    """Fall back to the full prompt if the file comparison, client or account changes."""
    earlier, seat.memory = seat.memory, None
    worker = seat.pool.hot.get(stage.provider)
    if worker and exhausted(worker):
        seat.pool.close()
        seat.journal.links.clear()
        earlier = worker = None
    before = changes.capture(folder)
    key = seat.pool.link_key(stage)
    paths = changes.since(earlier.files, before) if earlier else None
    if earlier and (paths is None or earlier.key != key or earlier.choice != choice or earlier.mode != mode
                    or earlier.rules != rules or not worker or not worker.identity or not worker.login):
        seat.pool.close()
        seat.journal.links.clear()
        earlier = None
    if not before:
        full = context()
        return None, full + task if full is not None else None
    memory = Memory(stage.kind, key, choice, mode, rules, before)
    excerpts = context(lambda data: memory.update(data, earlier, paths))
    if excerpts is None:
        return None, None
    full, short = excerpts
    if not earlier:
        return memory, full + task
    seat.journal.borrowed = worker

    def prompt():
        if seat.pool.hot.get(stage.provider) is worker:
            return short + task
        return full + task

    return memory, prompt


def exhausted(worker):
    return worker.helper_calls >= MAX_CALLS or worker.helper_tokens >= MAX_TOKENS


class IdleHelpers:
    """Take and expiry compete for exclusive ownership. Closing a process never holds the cache lock."""

    def __init__(self):
        self.lock = threading.Lock()
        self.available = {}
        self.choices = {}

    def restrict(self, cfg, *, mode=None, rules=None):
        allowed = {}
        if cfg.get("reuse_helpers") is True:
            for role in ("code", "docs"):
                choice = team.helper_choice(cfg, role)
                if choice["policy"] != "off":
                    allowed[role] = choice
        with self.lock:
            self.choices = allowed
            discard = []
            for role, (seat, timer, _) in list(self.available.items()):
                data = seat.memory
                service = cfg.get("providers", {}).get(seat.provider, {})
                if (allowed.get(role) != data.choice or not service["enabled"]
                        or not providers.model_allowed(seat.provider, seat.pool.hot[seat.provider].stage.model,
                                                       service.get("allowed_models"))
                        or mode is not None and data.mode != mode or rules is not None and data.rules != rules):
                    self._remove(role)
                    discard.append(seat)
        for seat in discard:
            seat.pool.close(force=True)

    def _remove(self, role):
        seat, timer, expiry = self.available.pop(role)
        timer.cancel()
        _SLOTS.release()
        return seat, expiry

    def _expire(self, role, seat):
        with self.lock:
            entry = self.available.get(role)
            if not entry or entry[0] is not seat or entry[1] is not threading.current_thread():
                return
            self._remove(role)
        seat.pool.close(force=True)

    def take(self, stage):
        with self.lock:
            entry = self.available.get(stage.kind)
            if not entry or entry[0].provider != stage.provider or entry[2] <= time.monotonic():
                return None
            return self._remove(stage.kind)[0]

    def keep(self, seat):
        memory = seat.memory
        worker = seat.pool.hot.get(seat.provider)
        if (not memory or not worker or exhausted(worker) or not worker.identity
                or not worker.login or not worker.pipe.child.alone()
                or worker.pipe.proc.poll() is not None):
            return False
        role = memory.role
        with self.lock:
            if self.choices.get(role) != memory.choice or role in self.available or not _SLOTS.acquire(False):
                return False
            # A seat may have served several roles this turn. Only this assignment may resume.
            links = seat.journal.links
            seat.journal.links = {memory.key: links[memory.key]} if memory.key in links else {}
            pool = seat.pool
            pool.on_account = pool.on_step = pool.on_activity = pool.on_tokens = None
            pool.approval = pool.validate_access = None
            worker.pipe.cancelled = lambda: False
            timer = threading.Timer(IDLE_SECONDS, self._expire, args=(role, seat))
            timer.daemon = True
            self.available[role] = seat, timer, time.monotonic() + IDLE_SECONDS
            try:
                timer.start()
            except RuntimeError:
                self._remove(role)
                return False
        return True

    def clear(self):
        self.restrict({})
