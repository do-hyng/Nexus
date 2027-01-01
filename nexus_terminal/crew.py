"""Helpers that work beside the main agent during one of its turns.

The main agent keeps its own client loop. A hand-off runs in its own thread with
its own client process, and the tool call is answered when the result is wanted:
at once for a background hand-off, or when the helper finishes.

Rules kept here, so that no caller has to repeat them:
- helpers that change files run together only when each named its files and none overlap, and there is a limit per service;
- a review waits for the writing helpers whose files it would read, also when both came in one call;
- who changed which file is remembered, so that a review can go to someone else;
- a finished result is always delivered, once, and an unfinished one is never replayed. It is kept with the request until the
  main agent's client went on with it, see ``outbox``;
- a helper that was cut off by the end of the turn is reported as well, or the main agent would take it for still at work;
- one request gets one review;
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

from . import outbox
from .config import ConfigError
from .planner import PlanError
from .providers import LABELS
from .sessions import Superseded
from .team import COLLECT, RECALL, TOOL, TURN_PARTS, halted
from .workers import Pool

LIMITS = {"codex": 1, "claude": 1, "agy": 2}
CLOSING = 12  # seconds a stopped helper may take to close its own client
ANSWERING = 20  # seconds the user has for a question before the main agent hears about it


class Links:
    """Give a helper its own short-lived conversations. They never touch the main one."""
    brief = True  # these conversations never resume from disk
    login = None  # whose they are, as in ``Worker.login``. Set here, or the main journal would be asked

    def __init__(self, journal):
        self._journal, self.links = journal, {}

    def __getattr__(self, name):
        return getattr(self._journal, name)


class Seat:
    """One client process at a time. A later job of the same kind continues its conversation."""
    def __init__(self, provider, journal):
        self.provider, self.pool, self.journal = provider, Pool(), Links(journal)
        self.busy = False
        self.memory = None
        self.returning = False


@dataclass(eq=False)
class Job:
    stage: object
    call: dict
    background: bool = False
    crew: Crew | None = None  # it belongs to this task, also when the next one has begun
    id: str = ""
    state: str = "queued"  # queued, running, done
    started: bool = False  # its client got the task, so files may have changed
    ok: bool = False
    text: str = ""
    reply_text: str = ""  # filtered, unabridged candidate for a whole-request answer
    evidence: str = ""  # optional, sent only with the live tool reply
    files: list = field(default_factory=list)
    delivered: bool = False
    claims: tuple = ()
    touched: set = field(default_factory=set)  # files someone else changed meanwhile
    halted: bool = False  # the report is a note of Nexus about how it ended
    records: object = None  # where the host notes what it did, see ``changed``
    asking: float = 0  # when it began to wait for the user
    told: bool = False  # the main agent knows that it may wait
    batch: int = 0  # parts of one call share it
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def finish(self, ok, text, files=()):
        self.ok, self.text, self.files, self.halted = ok, text, list(files), False

    def halt(self, files=()):
        """It ended with the task, and not because of anything it did or the user said about it."""
        self.finish(False, halted(self.started, self.stage.write), files)
        self.halted = True

    @property
    def report_id(self):
        return self.id + outbox.HALTED if self.halted else self.id

    @property
    def title(self):
        return f"{self.id} ({LABELS[self.stage.provider]})"


@dataclass
class Waiter:
    """An open tool call of the main agent."""
    ref: object
    jobs: list
    reply: Callable
    until: float = 0  # when the client would give up. 0 for never.
    again: tuple = ()  # reports it asked for although they were delivered before


class Crew:
    def __init__(self, cwd, journal, begin, work, changed, *, waiting=None, parallel=True, main="", written=None,
                 instead=lambda roles: "Do this part yourself."):
        """``begin(raw, clock, worker)`` checks a call and returns ([(stage, call), ...], background).

        ``work(job)`` runs the helper in the job's own thread and calls ``job.finish``.
        ``changed(job)`` reports every state change. ``waiting(bool)`` reports an idle main agent.
        ``written`` holds (service, file) for every change in this chat, ``main`` is the main agent's service.
        ``instead(roles)`` tells the main agent what to do when no helper takes a part.
        """
        self.main, self.written = main, {} if written is None else written
        self.cwd, self.journal = cwd, journal
        self._begin, self._work, self._changed, self._waiting = begin, work, changed, waiting
        self.parallel, self._instead = parallel, instead
        self.jobs, self.seats, self.waiters = {}, [], []
        self.lock = threading.RLock()
        self.closed = False
        self.idle = None  # optional desktop cache, scoped to one open chat
        self.stop_by = float("inf")  # the window can shorten an Esc already in progress
        self.recall = None  # current chat only, installed by the desktop for a main turn that may search it
        self.wake = lambda: None  # ends the main agent's current wait for its client, see ``Pool.run``
        self.batches = 0
        self.author = None
        self.owed, self._store = [], lambda: None
        self.handed = {}  # open call -> reports in our reply to it, until the client shows that it has them
        self.replies = {}  # call -> how our reply to it begins
        self._ticked = None
        self._idle = False

    def record(self, owed, store):
        """``owed`` is what the main agent still has to receive. ``store`` saves it with the request."""
        self.owed, self._store = owed, store

    def _note(self):
        """Put finished reports on the list. True when there was a new one."""
        new = [j for j in self.jobs.values() if j.state == "done" and not j.delivered and not self._noted(j)]
        for job in new:
            outbox.add(self.owed, outbox.REPORT, self._report(job), job.report_id, outbox.KEPT)
        return bool(new)

    def _noted(self, job):
        return any(row["id"] == job.report_id for row in self.owed)

    def undelivered(self):
        """Whether the turn cannot end yet, because the main agent still has to hear from a helper."""
        with self.lock:
            return any(not job.delivered for job in self.jobs.values())

    def _keep(self):
        """A finished report must survive a stop or a crash until it is delivered. Runs in the main agent's own loop."""
        with self.lock:
            new = self._note()
        if new:
            self._store()  # takes a moment, in which the next helper may finish

    def _mark(self, jobs, state):
        """Where the reports of these helpers are now."""
        rows = [row for row in self.owed if any(row["id"] == job.report_id for job in jobs)]
        for row in rows:
            row["state"] = state
        return rows

    # --- the main agent's tool calls ------------------------------------------
    def call(self, name, raw, clock, worker, reply, ref=None, patience=0):
        """Answer through ``reply(ok, text)``, now or in a later ``tick``. ``patience`` is how long the client waits for one call."""
        if name == RECALL:
            # A local read has no job, report, receipt or side effect in the delivery queue.
            return reply(*self._recall(raw, clock, worker))
        try:
            if name == COLLECT:
                self._collect(raw, reply, ref, patience)
            elif name == TOOL:
                self._start(*self._begin(raw, clock, worker), reply, ref, patience)
            else:
                reply(False, "Unsupported tool")
        except PlanError as exc:
            reply(False, str(exc))

    def can_recall(self, clock, worker):
        lead = getattr(worker, "lead", None)
        return bool(callable(self.recall) and not self.closed and lead and lead.crew is self and clock.crew is self
                    and worker.started and worker.remote and worker.stage.kind == "chat"
                    and worker.stage.provider == self.main and worker.name == self.main
                    and any(tool["name"] == RECALL for tool in lead.tools))

    def _recall(self, args, clock, worker):
        if not self.can_recall(clock, worker):
            return False, "Chat history is unavailable for this request."
        if (not isinstance(args, dict) or set(args) - {"query", "turn", "offset"}
                or "query" in args and (not isinstance(args["query"], str) or not args["query"].strip() or len(args["query"]) > 200)
                or any(type(args[k]) is not int or args[k] < minimum for k, minimum in (("turn", 1), ("offset", 0)) if k in args)):
            return False, "Use only a literal query of 1 to 200 characters, a positive turn number and a nonnegative offset. All are optional."
        try:
            text = self.recall(args)
            if isinstance(text, str):
                return True, text
        except Exception:
            pass  # never disclose local paths or other exception details to the client
        return False, "Could not read this chat's history."

    def _one_review(self, parts):
        """One request gets one review. (parts to start, an open review to wait for, what to say about it)"""
        with self.lock:
            last = next((j for j in reversed(self.jobs.values()) if j.stage.kind == "review"), None)
        if not last or not any(stage.kind == "review" for stage, _ in parts):
            return parts, None, ""
        rest = [part for part in parts if part[0].kind != "review"]
        if last.state != "done":
            return rest, last, (f"A request gets one review, and {last.title} is already at work, so no other one was started. "
                                "Its report counts for this call as well.")
        if last.ok:
            return rest, None, "This request already had its review, so no other one was started. Go on without another one."
        return rest, None, "The review of this request did not finish, and no other one was started. " + self._instead(["review"])

    def _start(self, parts, background, reply, ref, patience=0):
        parts, review, note = self._one_review(parts)
        if note:
            if not parts and not review:
                raise PlanError(note)
            answer = reply

            def reply(ok, text):
                return answer(ok, f"{note}\n\n{text}")
        # Without named files there is nothing the main agent could safely work on meanwhile.
        # The whole project is no name either.
        claims = [self._claims(call["files"]) for _, call in parts]
        background = bool(self.parallel and background
                          and all(claim or not stage.write for claim, (stage, _) in zip(claims, parts)))
        jobs, new = [review] if review else [], []
        with self.lock:
            if self.closed:
                raise PlanError("This turn is ending. Nothing was started.")
            self.batches += 1
            for claim, (stage, call) in zip(claims, parts):
                # Two researchers can independently check the same question. Keep
                # coalescing repeats to one researcher and all duplicate writes.
                job = next((j for j in self.jobs.values() if j.state != "done" and j.stage.kind == stage.kind
                            and (j.call["task"], j.call["files"]) == (call["task"], call["files"])
                            and j.call.get("request_turn") == call.get("request_turn")
                            and (stage.kind != "research" or
                                 (j.stage.provider, j.stage.model, j.stage.effort) ==
                                 (stage.provider, stage.model, stage.effort))), None)
                if not job:
                    job = Job(stage, call, background, self, claims=claim, batch=self.batches)
                    while not job.id or job.id in self.jobs:
                        job.id = f"{stage.kind}-{uuid.uuid4().hex[:4]}"
                    self.jobs[job.id] = job
                    new.append(job)
                if job not in jobs:
                    jobs.append(job)
            if len(self.jobs) > TURN_PARTS:
                for job in new:
                    del self.jobs[job.id]
                raise PlanError("This request already used its helpers. Nothing was started. "
                                + self._instead([stage.kind for stage, _ in parts]))
        for job in new:
            self._changed(job)
        self._dispatch()
        if not background:
            self._wait(ref, jobs, reply, patience)
            return
        lines = []
        for job in jobs:
            reason = self._blocked(job) if job.state == "queued" else ""
            lines.append(f"{job.title} is queued: {reason}. It starts by itself." if reason else f"{job.title} is working now.")
        lines.append("Continue with work that does not depend on this, then call collect once."
                     + (" Do not change the files you handed over until then." if any(j.stage.write for j in jobs) else ""))
        reply(True, "\n".join(lines))

    def _collect(self, raw, reply, ref, patience=0):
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
        with self.lock:
            sent = [j for j in self.jobs.values() if self._noted(j)] if not jobs else []
        if sent:
            reply(True, "No helper is working. These reports went out with an earlier reply: " + ", ".join(j.title for j in sent)
                  + f". If you do not see one of them, call {COLLECT} once with its id in ids. Do not hand the same work over again.")
        elif not jobs:
            reply(True, "No helper is working and every report was delivered." if self.jobs else
                  "No helper is working. A helper ends with the task that started it, so there is nothing to wait for from an earlier "
                  "one. If you have no report of it here, check the files themselves.")
        else:
            self._wait(ref, jobs, reply, patience, tuple(j for j in jobs if j.delivered))

    def _wait(self, ref, jobs, reply, patience=0, again=()):
        self.waiters.append(Waiter(ref, jobs, reply, time.monotonic() + patience if patience else 0, again))
        self._ticked = time.monotonic()
        self._answer()

    def drop(self, ref):
        """The client gave up on a call. Its result is delivered later instead, also when the answer just missed it."""
        self.waiters = [w for w in self.waiters if w.ref != ref]
        with self.lock:
            lost = {row["id"] for row in self.handed.pop(ref, ())}
            lost -= {row["id"] for rows in self.handed.values() for row in rows}  # still on its way with another call
            self._undo([job for job in self.jobs.values() if job.report_id in lost and self._noted(job)])

    def _undo(self, jobs):
        """These reports did not arrive after all."""
        for job in jobs:
            job.delivered = False
        self._mark(jobs, outbox.KEPT)

    def arrived(self, ref, only=None):
        """The client has the reply to this call, or these reports of it. Returns what it has now."""
        rows = self.handed.pop(ref, [])
        there = [row for row in rows if only is None or row["id"] in only]
        if left := [row for row in rows if row not in there]:
            self.handed[ref] = left
        with self.lock:
            ids = {row["id"] for row in there}
            for job in self.jobs.values():  # also when the turn had ended meanwhile and this report counted as lost
                job.delivered = job.delivered or job.report_id in ids
        return there

    def echoed(self, ref, said):
        """Whether this text from the client is our own reply to that call. A long one may have been cut."""
        return bool(self.replies.get(ref)) and self.replies[ref] in " ".join(said.split())

    def doubt(self):
        """Reports in replies that the client never showed. They count as not delivered, but stay marked as sent."""
        with self.lock:
            left = {row["id"] for row in self.owed}
            rows = [row for sent in self.handed.values() for row in sent if row["id"] in left]
            jobs = [job for job in self.jobs.values() if any(row["id"] == job.report_id for row in rows)]
            for job in jobs:
                job.delivered = False
        return rows

    def _asking(self, busy):
        """Helpers that wait for the user, once each. Without collect there is no way to resume the wait."""
        now = time.monotonic()
        return [j for j in busy if self.parallel and j.asking and not j.told and now - j.asking >= ANSWERING]

    def _answer(self, release=False):
        self._keep()
        for waiter in list(self.waiters):
            with self.lock:
                # One that finished a moment ago counts once its report is noted.
                busy = [j for j in waiter.jobs if j.state != "done" or not (j.delivered or self._noted(j))]
            asking = self._asking(busy)
            late = bool(waiter.until and time.monotonic() >= waiter.until)
            if busy and not release and not asking and not late:
                continue
            self.waiters.remove(waiter)
            ready = [j for j in waiter.jobs if j not in busy]
            # Two open calls may wait for the same helper. The first one gets the report.
            fresh = [j for j in ready if not j.delivered or j in waiter.again]
            first = [j for j in fresh if not j.delivered]
            text = self._reports(fresh, waiter.ref) if fresh else ""
            if len(fresh) < len(ready):
                text = "\n\n".join(filter(None, (text, "Already delivered with your other call: "
                                                 + ", ".join(j.title for j in ready if j not in fresh) + ".")))
            for job in asking:
                job.told = True
            if busy:
                why = ("The user sent a new message, so this wait ended early. Read it first. " if release else
                       "This is normal: one call can only wait for a few minutes. Call collect now to go on waiting. " if not asking else
                       ", ".join(j.title for j in asking) + " is waiting until the user answers an approval request in "
                       "Nexus. It is not stuck. Do not stop it or do its part again. Call collect to go on waiting. ")
                text = "\n\n".join(filter(None, (text, why +
                                                 "Still working: " + ", ".join(j.title for j in busy) + ". Leave their files "
                                                 "alone. Their reports follow with collect or before your turn ends.")))
            if waiter.reply(bool(busy) or any(j.ok for j in ready), text) is False:
                # The call was answered without us a moment ago. The next one gets the reports.
                self._undo(first)
                for job in asking:
                    job.told = False
            else:
                self.handed.setdefault(waiter.ref, []).extend(self._mark(fresh, outbox.SENT))
                self.replies[waiter.ref] = " ".join(text.split())[:200]
        self._show(bool(self.waiters))

    def _show(self, idle):
        if idle != self._idle:
            self._idle = idle
            if self._waiting:
                self._waiting(idle)

    def _reports(self, jobs, ref=None):
        parts, wrap = [], getattr(ref, "wrap", lambda report, text: text)
        for job in jobs:
            job.delivered = True
            text = self._report(job, len(jobs) > 1 or job.background)
            if job.evidence and not self.concurrent_files(job):
                text += job.evidence
            parts.append(wrap(job.id, text))
        return "\n\n".join(parts)

    def _report(self, job, named=True):
        return (f"## {job.title}\n" if named else "") + job.text + self._changed_meanwhile(job)

    def concurrent_files(self, job):
        """Files this helper may have read or changed while someone else was editing them."""
        own = {self.path(f) for f in job.files}
        said = os.path.normcase(job.text)
        with self.lock:
            return sorted(p for p in job.touched if p in own or job.claims and self.claimed_by(job, p)
                          or not job.stage.write and os.path.basename(p) in said)

    def _changed_meanwhile(self, job):
        hit = self.concurrent_files(job)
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
        self._keep()
        if self.waiters:
            self._answer(release=released)

    def settle(self, clock):
        """Before the turn ends, wait for every helper. What the main agent has not read then goes out like a message."""
        started = False
        try:
            while True:
                clock.check_cancel()
                self._keep()
                with self.lock:
                    left = [j for j in self.jobs.values() if not j.delivered]
                    if not left:
                        return
                    if all(map(self._noted, left)):
                        clock.progress("도우미의 결과를 메인 AI에게 전달합니다.")
                        for job in left:
                            job.delivered = True
                            for row in self._mark([job], outbox.WAITING):
                                row["text"] = self._report(job)
                        return
                    if all(j.state == "done" for j in left):
                        continue  # one of them finished while the others were being saved
                if not started:
                    started = True
                    self._show(True)
                    clock.progress("도우미가 끝나기를 기다립니다.")
                clock.poll()
                if clock.waiting():
                    clock.nudged = False
                    return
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
            if isinstance(exc, KeyboardInterrupt) and job.stop.is_set():
                job.halt()
            else:
                job.finish(False, f"This helper stopped unexpectedly ({type(exc).__name__}). Check its files before going on. "
                                  + self._instead([job.stage.kind]))
        finally:
            with self.lock:
                job.state = "done"
                if job.stage.write:
                    self.written.update({(job.stage.provider, name): True for name in job.files})
                    self._moved(job.files, by=job)
            self._changed(job)
            self._dispatch()
            if not self.closed:
                self.wake()  # the turn's own loop still delivers the report

    def seat(self, stage, prepare) -> Seat:
        """Reuse an idle client of the same service, first the one that knows this kind of work."""
        with self.lock:
            if self.closed:
                raise KeyboardInterrupt  # the turn ended while this helper was getting ready
            # A code client and a documentation client can use the same provider and model.
            # Preserve each role's own conversation across successive delegations.
            free = [s for s in self.seats if not s.busy and s.provider == stage.provider
                    and (not s.memory or s.memory.role == stage.kind)]
            for seat in free:
                prepare(seat.pool)
            free.sort(key=lambda s: s.pool.link_key(stage) not in s.journal.links)
            borrowed = None
            if self.idle and stage.kind in ('code', 'docs') and not (free and free[0].memory):
                borrowed = self.idle.take(stage)
            if free and not borrowed:
                seat = free[0]
                # finish() parks seats in order. The last assignment for each role wins.
                if self.idle:
                    self.seats.remove(seat)
                    self.seats.append(seat)
            else:
                seat = borrowed or Seat(stage.provider, self.journal)
                seat.returning = borrowed is not None
                prepare(seat.pool)
                self.seats.append(seat)
            seat.busy = True
            return seat

    def active(self):
        with self.lock:
            return [j for j in self.jobs.values() if j.state != "done"]

    def note_stop(self, owed):
        """Complete the app's emergency copy only. The live crew still owns its reports.

        The saver holds the session's write lock. Never wait for a helper or take the
        crew lock here. A thread can have its answer before it marks itself done.
        """
        for job in self.jobs.copy().values():
            if job.delivered:
                continue
            text = job.text
            ident = job.report_id if text else job.id + outbox.HALTED
            body = text or halted(job.started, job.stage.write)
            outbox.add(owed, outbox.REPORT, f"## {job.title}\n{body}", ident, outbox.KEPT)

    def finish(self, force=False):
        """End with the turn. A helper that is still working is stopped and never sent again."""
        with self.lock:
            if self.closed:
                return  # who did not end in time then will not do so now
            self.closed = True
            new = self._note()  # the reports so far are for the next attempt
            self.waiters.clear()
            left = self.active()
            for job in left:
                job.stop.set()
                if job.state == "queued":
                    job.halt()
                    job.state = "done"
                    self._changed(job)
            seats, self.seats = self.seats, []
        self._show(False)
        failed = None
        try:
            if new:
                failed = self._save()
            limit = time.monotonic() + CLOSING
            for job in list(self.jobs.values()):  # one that is done may still be noting what it did
                if job.thread and job.thread is not threading.current_thread() and job.thread.ident:
                    while job.thread.is_alive() and (left_time := min(limit, self.stop_by) - time.monotonic()) > 0:
                        job.thread.join(min(.1, left_time))
            # Once someone else has stored a newer state, nothing of this one may follow.
            if self._note_cut_off(left) and not isinstance(failed, Superseded):
                failed = self._save()  # with everything that the first one may have missed
        finally:
            for seat in seats:
                if self.idle and not (force or left or failed or seat.busy) and self.idle.keep(seat):
                    continue
                seat.pool.close(force=force or bool(left))
        if failed:
            raise failed

    def _save(self):
        """Cleaning up goes on when this fails. Returns the error."""
        try:
            self._store()
        except ConfigError as exc:
            return exc

    def _note_cut_off(self, jobs):
        """What became of the helpers that were open when the turn ended. One may have finished at that very moment."""
        with self.lock:
            new = [j for j in jobs if not j.delivered and not self._noted(j)]
            for job in new:
                if job.state != "done":
                    job.halt()  # its client takes too long to close
                outbox.add(self.owed, outbox.REPORT, self._report(job), job.report_id, outbox.KEPT)
        return bool(new)
