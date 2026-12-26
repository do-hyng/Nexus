"""Helpers that work beside the main agent during one of its turns.

The main agent keeps its own client loop. A hand-off runs in its own thread with
its own client process, and the tool call is answered when the result is wanted:
at once for a background hand-off, or when the helper finishes.

Rules kept here, so that no caller has to repeat them:
- helpers that change files run together only when each named its files and none overlap, and there is a limit per service;
- a review waits for the writing helpers whose files it would read, also when both came in one call;
- who changed which file is remembered, so that a review can go to someone else;
- a finished result is always delivered, and an unfinished one is never replayed;
- a helper that waits for the user says so, so that nobody takes it for stuck.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import os
import re
import threading
import time
import uuid

from .planner import PlanError
from .providers import LABELS
from .team import COLLECT, TOOL, TURN_PARTS, TURN_REVIEWS
from .workers import Pool

LIMITS = {"codex": 1, "claude": 1, "agy": 2}
CLOSING = 12  # seconds a stopped helper may take to close its own client
ANSWERING = 20  # seconds the user has for a question before the main agent hears about it


class Links:
    """Give a helper its own short-lived conversations. They never touch the main one."""
    brief = True  # nothing continues them after the turn, so the clients need not keep a record

    def __init__(self, journal):
        self._journal, self.links = journal, {}

    def __getattr__(self, name):
        return getattr(self._journal, name)


class Seat:
    """One client process at a time. A later job of the same kind continues its conversation."""
    def __init__(self, provider, journal):
        self.provider, self.pool, self.journal = provider, Pool(), Links(journal)
        self.busy = False


@dataclass(eq=False)
class Job:
    stage: object
    call: dict
    background: bool = False
    id: str = ""
    state: str = "queued"  # queued, running, done
    ok: bool = False
    text: str = ""
    files: list = field(default_factory=list)
    delivered: bool = False
    claims: tuple = ()
    touched: set = field(default_factory=set)  # files someone else changed meanwhile
    asking: float = 0  # when it began to wait for the user
    told: bool = False  # the main agent knows that it may wait
    batch: int = 0  # parts of one call share it
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def finish(self, ok, text, files=()):
        self.ok, self.text, self.files = ok, text, list(files)

    @property
    def title(self):
        return f"{self.id} ({LABELS[self.stage.provider]})"


@dataclass
class Waiter:
    """An open tool call of the main agent."""
    ref: object
    jobs: list
    reply: Callable


class Crew:
    def __init__(self, cwd, journal, begin, work, changed, *, waiting=None, parallel=True, main="", written=None):
        """``begin(raw, clock, worker)`` checks a call and returns ([(stage, call), ...], background).

        ``work(job)`` runs the helper in the job's own thread and calls ``job.finish``.
        ``changed(job)`` reports every state change. ``waiting(bool)`` reports an idle main agent.
        ``written`` holds (service, file) for every change in this chat, ``main`` is the main agent's service.
        """
        self.main, self.written = main, {} if written is None else written
        self.cwd, self.journal = cwd, journal
        self._begin, self._work, self._changed, self._waiting = begin, work, changed, waiting
        self.parallel = parallel
        self.jobs, self.seats, self.waiters = {}, [], []
        self.lock = threading.RLock()
        self.closed = False
        self.batches = 0
        self._ticked = None
        self._idle = False

    # --- the main agent's tool calls ------------------------------------------
    def call(self, name, raw, clock, worker, reply, ref=None):
        """Answer through ``reply(ok, text)``, now or in a later ``tick``."""
        try:
            if name == COLLECT:
                self._collect(raw, reply, ref)
            elif name == TOOL:
                self._start(*self._begin(raw, clock, worker), reply, ref)
            else:
                reply(False, "Unsupported tool")
        except PlanError as exc:
            reply(False, str(exc))

    def _start(self, parts, background, reply, ref):
        # Without named files there is nothing the main agent could safely work on meanwhile.
        # The whole project is no name either.
        claims = [self._claims(call["files"]) for _, call in parts]
        background = bool(self.parallel and background
                          and all(claim or not stage.write for claim, (stage, _) in zip(claims, parts)))
        jobs, new = [], []
        with self.lock:
            if self.closed:
                raise PlanError("This turn is ending. Do this part yourself.")
            self.batches += 1
            for claim, (stage, call) in zip(claims, parts):
                # The same open work is never paid for twice.
                job = next((j for j in self.jobs.values() if j.state != "done" and j.stage.kind == stage.kind
                            and (j.call["task"], j.call["files"]) == (call["task"], call["files"])), None)
                if not job:
                    job = Job(stage, call, background, claims=claim, batch=self.batches)
                    while not job.id or job.id in self.jobs:
                        job.id = f"{stage.kind}-{uuid.uuid4().hex[:4]}"
                    self.jobs[job.id] = job
                    new.append(job)
                if job not in jobs:
                    jobs.append(job)
            reviews = sum(j.stage.kind == "review" for j in self.jobs.values())
            if len(self.jobs) > TURN_PARTS or new and reviews > TURN_REVIEWS and any(j.stage.kind == "review" for j in new):
                for job in new:
                    del self.jobs[job.id]
                raise PlanError(("This request already had its review" if reviews > TURN_REVIEWS else
                                 "This request already used its helpers") + ". Nothing was started. Finish the rest yourself.")
        for job in new:
            self._changed(job)
        self._dispatch()
        if not background:
            self._wait(ref, jobs, reply)
            return
        lines = []
        for job in jobs:
            reason = self._blocked(job) if job.state == "queued" else ""
            lines.append(f"{job.title} is queued: {reason}. It starts by itself." if reason else f"{job.title} is working now.")
        lines.append("Continue with work that does not depend on this, then call collect once."
                     + (" Do not change the files you handed over until then." if any(j.stage.write for j in jobs) else ""))
        reply(True, "\n".join(lines))

    def _collect(self, raw, reply, ref):
        raw = raw if raw is not None else {}
        ids = raw.get("ids") if isinstance(raw, dict) else 0
        if ids is not None and not (isinstance(ids, list) and all(isinstance(i, str) for i in ids)):
            raise PlanError("ids must be a list of helper ids.")
        with self.lock:
            unknown = [i for i in ids or () if i not in self.jobs]
            jobs = ([self.jobs[i] for i in dict.fromkeys(ids) if i in self.jobs] if ids else
                    [j for j in self.jobs.values() if not j.delivered])
        if unknown:
            raise PlanError("Unknown id: " + ", ".join(unknown) + ". A helper ends with the turn that started it. "
                            "Check the files themselves instead of sending the work again.")
        if not jobs:
            reply(True, "No helper is working and every report was delivered.")
        else:
            self._wait(ref, jobs, reply)

    def _wait(self, ref, jobs, reply):
        self.waiters.append(Waiter(ref, jobs, reply))
        self._ticked = time.monotonic()
        self._answer()

    def drop(self, ref):
        """The client gave up on a call. Its result is delivered later instead."""
        self.waiters = [w for w in self.waiters if w.ref != ref]

    def _asking(self, busy):
        """Helpers that wait for the user, once each. Without collect there is no way to resume the wait."""
        now = time.monotonic()
        return [j for j in busy if self.parallel and j.asking and not j.told and now - j.asking >= ANSWERING]

    def _answer(self, release=False):
        for waiter in list(self.waiters):
            with self.lock:
                busy = [j for j in waiter.jobs if j.state != "done"]
            asking = self._asking(busy)
            if busy and not release and not asking:
                continue
            self.waiters.remove(waiter)
            ready = [j for j in waiter.jobs if j not in busy]
            text = self._reports(ready) if ready else ""
            for job in asking:
                job.told = True
            if busy:
                why = ("The user sent a new message, so this wait ended early. Read it first. " if release else
                       ", ".join(j.title for j in asking) + " is waiting until the user answers an approval request in "
                       "Nexus. It is not stuck. Do not stop it or do its part again. Call collect to go on waiting. ")
                text = "\n\n".join(filter(None, (text, why +
                                                 "Still working: " + ", ".join(j.title for j in busy) + ". Leave their files "
                                                 "alone. Their reports follow with collect or before your turn ends.")))
            waiter.reply(bool(busy) or any(j.ok for j in ready), text)
        self._show(bool(self.waiters))

    def _show(self, idle):
        if idle != self._idle:
            self._idle = idle
            if self._waiting:
                self._waiting(idle)

    def _reports(self, jobs):
        parts = []
        for job in jobs:
            job.delivered = True
            head = f"## {job.title}\n" if len(jobs) > 1 or job.background else ""
            parts.append(head + job.text + self._changed_meanwhile(job))
        return "\n\n".join(parts)

    def _changed_meanwhile(self, job):
        """Name files whose content moved under this helper, so nobody trusts an outdated reading."""
        own = {self.path(f) for f in job.files}
        said = os.path.normcase(job.text)
        with self.lock:
            hit = sorted(p for p in job.touched if p in own or job.claims and self.claimed_by(job, p)
                         or not job.stage.write and os.path.basename(p) in said)
        if not hit:
            return ""
        names = ", ".join(os.path.relpath(p, self.cwd) if self.inside(p, self.path(".")) else p for p in hit[:20])
        return ("\n\nSomeone else, you or another helper, worked on these files at the same time: " + names
                + ". Read them again and make sure no change was lost." if job.stage.write else
                "\n\nThese files changed while this helper was reading: " + names
                + ". Check those points against the current files.")

    # --- called from the main agent's own loop --------------------------------
    def tick(self, clock):
        """Time spent waiting for a helper does not count against the turn."""
        now = time.monotonic()
        if self.waiters:
            pause = max(0, now - (self._ticked or now))
            clock.deadline += pause
            clock.last += pause
        self._ticked = now
        released, clock.nudged = clock.nudged, False
        if self.waiters:
            self._answer(release=released)

    def settle(self, clock):
        """Before the turn ends, wait for every helper and return what the main agent has not read."""
        started = False
        try:
            while True:
                clock.check_cancel()
                with self.lock:
                    left = [j for j in self.jobs.values() if not j.delivered]
                    if not left:
                        return []
                    if all(j.state == "done" for j in left):
                        clock.progress("도우미의 결과를 메인 AI에게 전달합니다.")
                        return ["[Nexus] These helper reports arrived after your last message. Check them against the "
                                "request, finish what is still open, and add only what is new.\n\n" + self._reports(left)]
                if not started:
                    started = True
                    self._show(True)
                    clock.progress("도우미가 끝나기를 기다립니다.")
                extra = clock.additions()
                if extra:
                    clock.nudged = False
                    return extra
                before = time.monotonic()
                time.sleep(.05)
                clock.deadline += time.monotonic() - before
        finally:
            self._show(False)

    # --- files ----------------------------------------------------------------
    def path(self, name):
        # A pattern stands for the folder above its first wildcard.
        head, *rest = re.split(r"[*?]", name, maxsplit=1)
        return os.path.normcase(os.path.abspath(os.path.join(self.cwd, os.path.dirname(head) if rest else head)))

    def _claims(self, names):
        paths = tuple(self.path(n) for n in names)
        return () if any(self.inside(self.path("."), p) for p in paths) else paths

    @staticmethod
    def inside(path, folder):
        return path == folder or path.startswith(folder.rstrip(os.sep) + os.sep)

    def claimed_by(self, job, path):
        return not job.claims or any(self.inside(path, c) for c in job.claims)

    def touched(self, name):
        """The main agent changed a file. Remember it for a review and for the helpers that work right now."""
        self.written[self.main, name] = True
        self._moved([name])

    def authors(self, names, parts=()):
        """How many of these files each service changed. Without names, all files of this chat count."""
        claims = self._claims(names)
        near = lambda paths: not claims or not paths or any(  # noqa: E731
            self.inside(p, c) or self.inside(c, p) for p in paths for c in claims)
        with self.lock:
            planned = [(j.stage, j.claims) for j in self.jobs.values() if j.state != "done"]
            found = {(who, path) for who, path in ((who, self.path(name)) for who, name in tuple(self.written)) if near([path])}
        # A review waits for work that is still open, so its writers count as well.
        for stage, paths in (*planned, *((stage, self._claims(call["files"])) for stage, call in parts)):
            if stage.write and near(paths):
                found.update((stage.provider, p) for p in paths or ("",))
        return Counter(who for who, _ in found)

    def _moved(self, names, by=None):
        paths = {self.path(n) for n in names}
        with self.lock:
            for job in self.jobs.values():
                if job.state == "running" and job is not by:
                    job.touched |= paths

    def holder(self, name):
        """The writing helper this file was handed to, if it still works on it."""
        path = self.path(name)
        with self.lock:
            return next((j for j in self.jobs.values()
                         if j.state != "done" and j.stage.write and self.claimed_by(j, path)), None)

    def _overlap(self, a, b):
        return (not a.claims or not b.claims
                or any(self.inside(x, y) or self.inside(y, x) for x in a.claims for y in b.claims))

    # --- scheduling -----------------------------------------------------------
    def _blocked(self, job):
        """Why a queued job cannot start yet. Empty when it can."""
        with self.lock:
            jobs = list(self.jobs.values())
            running = [j for j in jobs if j.state == "running"]
            if not self.parallel and running:
                return "helpers take turns"
            if job.stage.write:
                # Earlier work on the same files comes first, also while it waits itself.
                earlier = jobs[:jobs.index(job)] if job in jobs else []
                if any(j.stage.write and j.state != "done" and (j.state == "running" or j in earlier) and self._overlap(job, j)
                       for j in jobs if j is not job):
                    return "an earlier part works on the same files, or one of them named no files"
            if job.stage.kind == "review":
                if any(j.state != "done" and j.stage.write and j.batch <= job.batch and self._overlap(job, j)
                       for j in jobs):
                    return "the files to review are still being changed"
            who = job.stage.provider
            if sum(j.stage.provider == who for j in running) >= LIMITS.get(who, 1):
                return f"{LABELS[who]} is busy with another part"
            return ""

    def _dispatch(self):
        started = []
        with self.lock:
            for job in list(self.jobs.values()):
                if job.state == "queued" and not self.closed and not self._blocked(job):
                    job.state = "running"
                    job.thread = threading.Thread(target=self._run, args=(job,), name=job.id, daemon=True)
                    started.append(job)
        for job in started:
            self._changed(job)
            job.thread.start()

    def _run(self, job):
        try:
            self._work(job)
        except (Exception, KeyboardInterrupt) as exc:
            # A lost thread must never look like a helper that is still working.
            job.finish(False, f"This helper stopped unexpectedly ({type(exc).__name__}). Check its files before going on.")
        finally:
            with self.lock:
                job.state = "done"
                if job.stage.write:
                    self.written.update({(job.stage.provider, name): True for name in job.files})
                    self._moved(job.files, by=job)
            self._changed(job)
            self._dispatch()

    def seat(self, stage, prepare) -> Seat:
        """Reuse an idle client of the same service, first the one that knows this kind of work."""
        with self.lock:
            if self.closed:
                raise KeyboardInterrupt  # the turn ended while this helper was getting ready
            free = [s for s in self.seats if not s.busy and s.provider == stage.provider]
            for seat in free:
                prepare(seat.pool)
            free.sort(key=lambda s: s.pool.link_key(stage) not in s.journal.links)
            if not free:
                free = [Seat(stage.provider, self.journal)]
                prepare(free[0].pool)
                self.seats.append(free[0])
            free[0].busy = True
            return free[0]

    def active(self):
        with self.lock:
            return [j for j in self.jobs.values() if j.state != "done"]

    def finish(self, force=False):
        """End with the turn. A helper that is still working is stopped and never sent again."""
        with self.lock:
            self.closed = True
            self.waiters.clear()
            left = self.active()
            for job in left:
                job.stop.set()
                if job.state == "queued":
                    job.finish(False, "Not started.")
                    job.state = "done"
                    self._changed(job)
            seats, self.seats = self.seats, []
        self._show(False)
        limit = time.monotonic() + CLOSING
        for job in left:
            if job.thread and job.thread is not threading.current_thread() and job.thread.ident:
                job.thread.join(max(0, limit - time.monotonic()))
        for seat in seats:
            seat.pool.close(force=force or bool(left))
