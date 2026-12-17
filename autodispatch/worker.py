"""Persistent stream-json worker process.

One PersistentWorker owns exactly one provider CLI process inside an owned
process tree.  Ordinary turns are serialized. Claude additions may join the
active logical turn; provider results must account for every submitted UUID
before it completes. Process exit is never turn success.
stdout and stderr are drained concurrently; a failing log sink never stops
draining (which would deadlock the provider on a full pipe).

Outcome status / gate
  COMPLETED  PASS | PASS_WITH_DENIALS          provider result success
  FAILED     FAIL_RESULT | FAIL_QUOTA          provider result reported failure
  OUTCOME_UNKNOWN  FAIL_EOF | FAIL_TIMEOUT | FAIL_MALFORMED | FAIL_WRITE |
                   FAIL_MODEL | FAIL_INIT | FAIL_OVERAGE | FAIL_CORRELATION |
                   FAIL_QUOTA | FAIL_RESULT (interrupted joined inputs)
             the turn was (or may have been) delivered and then interrupted:
             side effects are uncertain, so it must be reconciled explicitly
             and is never replayed automatically.
  CANCELED   CANCELED                          explicit cancel; files preserved
"""
from __future__ import annotations

import collections
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import adapters
from .adapters.base import LaunchSpec, ParsedEvent, TurnResult
from .procutil import OwnedProcess, spawn_owned
from .usage import agy_turn_usage, claude_turn_usage
from .util import clip, new_uuid, redact, scrub_text

SEEN_UUID_LIMIT = 20000


@dataclass
class TurnOutcome:
    status: str
    gate: str
    result: TurnResult | None
    usage: list = field(default_factory=list)
    error: str | None = None
    elapsed: float = 0.0
    acked: bool = False
    session_id: str | None = None
    models_seen: list = field(default_factory=list)
    denials: list = field(default_factory=list)

    def to_dict(self) -> dict:
        r = self.result
        return {
            "status": self.status, "gate": self.gate, "error": self.error,
            "elapsed_s": round(self.elapsed, 3), "acked": self.acked, "session_id": self.session_id,
            "models_seen": self.models_seen, "denials": self.denials,
            "result": None if r is None else {
                "success": r.success, "detail": r.detail, "is_error": r.is_error,
                "error_kind": r.error_kind, "permission_denials": r.permission_denials,
                "meta": r.meta, "text_chars": len(r.text) if r.text else 0},
            "usage": [u.to_dict() for u in self.usage],
        }


class TurnHandle:
    def __init__(self, turn_id: str, msg_uuid: str, timeout: float | None):
        self.turn_id = turn_id
        self.msg_uuid = msg_uuid
        self.timeout = timeout
        self.started = time.monotonic()
        self.acked = False
        self.message_uuids = [msg_uuid]
        self.acknowledged_uuids: set[str] = set()
        self.command_started_at: dict[str, float] = {}
        self.completed_message_uuids: set[str] = set()
        self.native_results: list[TurnResult] = []
        self.native_usage: list = []
        self.web_search: dict | None = None
        self.powershell_early_limit = False
        self.pending_shell_status: dict[str, set[str]] = {}
        self.masked_check_exit = False
        self.finalizing = False
        self.write_started = False
        self.activity: str | None = None
        self.denials: list = []
        self.quota_rejected = False
        self.lines_seen: set = set()
        self.done = threading.Event()
        self.outcome: TurnOutcome | None = None


class WorkerBusy(Exception):
    pass


class WorkerDead(Exception):
    pass


class PersistentWorker:
    def __init__(self, worker_id: str, provider: str, spec: LaunchSpec, log_dir, *, env=None,
                 malformed_limit: int = 200, on_event=None, on_turn_done=None, on_exit=None, on_ack=None):
        self.worker_id = worker_id
        self.provider = provider
        self.adapter = adapters.get(provider)
        self.spec = spec
        self.argv = self.adapter.build_argv(spec)
        self.env = env
        self.log_dir = Path(log_dir)
        self.malformed_limit = malformed_limit
        self.on_event = on_event
        self.on_turn_done = on_turn_done
        self.on_exit = on_exit
        self.on_ack = on_ack
        self.task_id = None
        self.role = None
        self.lock = threading.RLock()
        self.write_lock = threading.Lock()
        self.owned: OwnedProcess | None = None
        self.current: TurnHandle | None = None
        self.expected_session = spec.resume_session_id or spec.new_session_id
        self.new_conversation = spec.resume_session_id is None
        self.session_id: str | None = self.expected_session
        self.init_info: dict | None = None
        self.init_problems: list[str] = []
        self.init_verified = False
        self.model_violation: str | None = None
        self.invalid_gate: str | None = None
        self.invalid_reason: str | None = None
        self.quota_rejected = False
        self.last_quota: list = []
        self.malformed = 0
        self.seq = 0
        self.turns_sent = 0
        self.results = 0
        self.stray_results = 0
        self.duplicates = 0
        self.prev_cumulative: dict | None = None
        self.search_ledger = self.adapter.SearchLedger(spec) if provider == "claude" else None
        self.unknown_kinds: dict[str, list] = {}
        self.stderr_tail = collections.deque(maxlen=40)
        self.exit_code: int | None = None
        self.exited = threading.Event()
        self.stopping = False
        self._cancel_reason: str | None = None
        self._seen = collections.OrderedDict()
        self._readers: list[threading.Thread] = []
        self.started_at: float | None = None
        self.last_event_at: float | None = None

    # ---------------------------------------------------------------- lifecycle
    @property
    def pid(self) -> int | None:
        return self.owned.pid if self.owned else None

    @property
    def identity(self) -> str | None:
        return self.owned.identity if self.owned else None

    def alive(self) -> bool:
        return self.owned is not None and self.owned.alive()

    def busy(self) -> bool:
        with self.lock:
            return self.current is not None

    def start(self) -> int:
        """Spawn inside an owned tree (raises procutil.OwnershipError otherwise)."""
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.owned = spawn_owned(self.argv, cwd=self.spec.cwd, env=self.env)
        self.started_at = time.time()
        out = threading.Thread(target=self._read_stdout, name=f"{self.worker_id}-stdout", daemon=True)
        err = threading.Thread(target=self._read_stderr, name=f"{self.worker_id}-stderr", daemon=True)
        self._readers = [out, err]
        out.start()
        err.start()
        return self.owned.pid

    def send(self, text: str, turn_id: str, timeout: float | None = None,
             msg_uuid: str | None = None) -> TurnHandle:
        msg_uuid = msg_uuid or new_uuid()
        data = self.adapter.encode_user_message(text, msg_uuid)
        write_error = None
        with self.write_lock:
            with self.lock:
                if self.invalid_reason is not None:
                    raise WorkerDead(
                        f"worker {self.worker_id} is invalid ({self.invalid_gate}): {self.invalid_reason}"
                    )
                if not self.alive():
                    raise WorkerDead(f"worker {self.worker_id} is not running")
                if self.stopping:
                    raise WorkerDead(f"worker {self.worker_id} is stopping")
                if self.current is not None:
                    raise WorkerBusy(f"worker {self.worker_id} is busy with {self.current.turn_id}")
                handle = TurnHandle(turn_id, msg_uuid, timeout)
                self.current = handle
                self.turns_sent += 1
            try:
                handle.write_started = True
                self.owned.proc.stdin.write(data)
                self.owned.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                with self.lock:
                    handle.finalizing = True
                write_error = exc
        if write_error is not None:
            # Some bytes may have reached the provider: the outcome is unknown.
            self._abort(handle, "FAIL_WRITE", f"stdin write failed: {write_error}")
        return handle

    def append_message(self, text: str, turn_id: str, msg_uuid: str) -> TurnHandle:
        """Join an active Claude turn without interrupting its tools.

        WorkerBusy/WorkerDead is a pre-write rejection. A write error instead
        aborts the existing group as unknown and returns its completed handle;
        the caller must never replay that message automatically.
        """
        data = self.adapter.encode_user_message(text, msg_uuid)
        write_error = None
        with self.write_lock:
            with self.lock:
                if self.provider != "claude":
                    raise WorkerBusy("active-turn additions are supported only for Claude")
                if self.invalid_reason is not None or not self.alive() or self.stopping:
                    raise WorkerDead(f"worker {self.worker_id} cannot accept an addition")
                handle = self.current
                if handle is None or handle.turn_id != turn_id or handle.finalizing or handle.done.is_set():
                    raise WorkerBusy("the requested Claude turn is no longer accepting additions")
                if not msg_uuid or msg_uuid in handle.message_uuids:
                    raise WorkerBusy("addition UUID must be new and nonempty")
                # The native result correlation list is bounded to 64 entries.
                if len(handle.message_uuids) >= 64:
                    raise WorkerBusy("active Claude turn already contains 64 messages")
                handle.message_uuids.append(msg_uuid)
            try:
                # Register pending coverage before bytes leave. A result for
                # older input cannot release the writer while this is pending.
                # Do not hold the state lock across potentially blocking I/O.
                self.owned.proc.stdin.write(data)
                self.owned.proc.stdin.flush()
            except (OSError, ValueError) as exc:
                with self.lock:
                    handle.finalizing = True
                write_error = exc
        if write_error is not None:
            self._abort(handle, "FAIL_WRITE", f"addition stdin write failed: {write_error}")
        return handle

    def wait_turn(self, handle: TurnHandle, timeout: float | None) -> TurnOutcome | None:
        handle.done.wait(timeout)
        return handle.outcome

    def check_timeout(self) -> bool:
        with self.lock:
            h = self.current
            if h is None or not h.timeout or time.monotonic() - h.started <= h.timeout:
                return False
        self._abort(h, "FAIL_TIMEOUT", f"turn exceeded {h.timeout:.0f}s; process tree stopped")
        return True

    def cancel(self, reason: str = "canceled by explicit command") -> str:
        """Stop the owned process tree now. Partial file changes are left as they are."""
        with self.lock:
            h = self.current
            self._cancel_reason = reason
            self.stopping = True
        if h is not None:  # record first so the EOF reader cannot report FAIL_EOF
            self._finish(h, "CANCELED", "CANCELED", None, error=reason)
        step = self.owned.terminate_tree() if self.owned else "no process"
        self._join(5)
        self._wait_exit(10)
        if self.owned:
            self.owned.close()
        return step

    def stop(self, grace: float = 15.0) -> list[str]:
        """Graceful stop: close stdin, wait, then stop the tree if still running."""
        steps: list[str] = []
        with self.lock:
            self.stopping = True
        if not self.owned:
            return ["never started"]
        proc = self.owned.proc
        if proc.poll() is None:
            if self.write_lock.acquire(timeout=5):
                try:
                    proc.stdin.close()
                    steps.append("closed stdin")
                except (OSError, ValueError) as exc:
                    steps.append(f"close stdin failed: {exc}")
                finally:
                    self.write_lock.release()
            try:
                proc.wait(timeout=grace)
                steps.append("exited gracefully")
            except Exception:
                steps.append(self.owned.terminate_tree())
                try:
                    proc.wait(timeout=10)
                except Exception:
                    steps.append("process did not exit after termination")
        else:
            steps.append("already exited")
        self._join(5)
        self._wait_exit(10)
        self.owned.close()
        return steps

    def _wait_exit(self, timeout: float) -> None:
        if threading.current_thread() not in self._readers:
            self.exited.wait(timeout)

    def _join(self, timeout: float) -> None:
        for t in self._readers:
            if t is not threading.current_thread():
                t.join(timeout)

    def _mark_invalid(self, gate: str, reason: str) -> tuple[str, str]:
        """Persist fatal worker invalidation; never cleared by subsequent events."""
        if self.invalid_reason is None:
            self.invalid_gate = gate
            self.invalid_reason = reason
        if gate == "FAIL_INIT":
            self.init_verified = False
        if self.model_violation is None and gate in ("FAIL_INIT", "FAIL_MODEL", "FAIL_OVERAGE"):
            self.model_violation = reason
        self.stopping = True
        return self.invalid_gate or gate, self.invalid_reason

    def abort_current(self, gate: str, error: str) -> bool:
        """Interrupt the in-flight turn (if any) as OUTCOME_UNKNOWN and stop the tree."""
        with self.lock:
            h = self.current
        if h is None:
            return False
        self._abort(h, gate, error)
        return True

    def _abort(self, handle: TurnHandle, gate: str, error: str,
               result: TurnResult | None = None, usage: list | None = None) -> None:
        """Interrupt a delivered/possibly-delivered turn: outcome unknown, tree stopped."""
        with self.lock:
            self.stopping = True
        self._finish(handle, "OUTCOME_UNKNOWN", gate, result, usage, error=error)
        if self.owned:
            self.owned.terminate_tree()

    # ---------------------------------------------------------------- outcomes
    def _finish(self, handle: TurnHandle, status: str, gate: str, result: TurnResult | None,
                usage: list | None = None, error: str | None = None) -> None:
        with self.lock:
            if handle.done.is_set():
                return
            handle.finalizing = True
            if result is not None:
                result.meta.update({
                    "message_uuids": list(handle.message_uuids),
                    "completed_message_uuids": [m for m in handle.message_uuids
                                                if m in handle.completed_message_uuids],
                    "native_result_count": len(handle.native_results),
                })
                if handle.web_search:
                    result.meta["web_search"] = dict(handle.web_search)
                if handle.powershell_early_limit:
                    result.meta["powershell_early_limit"] = True
                if handle.masked_check_exit:
                    result.meta["masked_check_exit"] = True
            outcome = TurnOutcome(status=status, gate=gate, result=result,
                                  usage=list(handle.native_usage) if usage is None else usage, error=error,
                                  elapsed=time.monotonic() - handle.started, acked=handle.acked,
                                  session_id=self.session_id,
                                  models_seen=list(result.models_seen) if result else [],
                                  denials=list(handle.denials))
            handle.outcome = outcome
            if self.current is handle:
                self.current = None
            handle.done.set()
        if self.on_turn_done:
            self.on_turn_done(self, handle, outcome)

    def _gate_result(self, handle: TurnHandle, ev: ParsedEvent) -> None:
        r = ev.result
        foreign = [m for m in r.models_seen if m != self.spec.model]
        search_problem = None
        if self.provider == "claude":
            with self.lock:
                if handle.done.is_set() or self.current is not handle:
                    return
                search_problem, search = self.search_ledger.settle(ev.raw or {})
                if search_problem is None:
                    foreign = []
                if search:
                    seen = handle.web_search or {"models": [], "requests": 0, "tool_calls": 0}
                    handle.web_search = {"models": sorted({*seen["models"], search["model"]}),
                                         "requests": seen["requests"] + search["requests"],
                                         "tool_calls": seen["tool_calls"] + search["tool_calls"]}
                handle.native_results.append(r)
                handle.native_usage.extend(claude_turn_usage(ev.raw or {}, self.spec.model, search))
                usage = list(handle.native_usage)
        else:
            usage, self.prev_cumulative = agy_turn_usage(r.raw_usage, self.prev_cumulative, self.spec.model,
                                                         same_process=True, new_conversation=self.new_conversation)
            self.new_conversation = False
        with self.lock:
            invalid_gate = self.invalid_gate
            invalid_reason = self.invalid_reason
            init_verified = self.init_verified
            model_violation = self.model_violation
            turn_quota_rejected = handle.quota_rejected
        if invalid_reason is not None:
            self._abort(handle, invalid_gate or "FAIL_INIT", invalid_reason, result=r, usage=usage)
            return
        if not init_verified:
            with self.lock:
                gate, reason = self._mark_invalid(
                    "FAIL_INIT",
                    "UNVERIFIED_INIT: result arrived before valid initialization was verified",
                )
            self._abort(handle, gate, reason, result=r, usage=usage)
            return
        if model_violation or foreign:
            reason = model_violation or (f"non-pinned model(s) in result: {foreign}"
                                         + (f" ({search_problem})" if search_problem else ""))
            with self.lock:
                gate, reason = self._mark_invalid("FAIL_MODEL", reason)
            self._abort(handle, gate, reason, result=r, usage=usage)
            return
        if r.success:
            if self.provider == "claude":
                correlation_error = None
                with self.lock:
                    if handle.done.is_set() or self.current is not handle:
                        return
                    ids = r.meta.get("user_message_uuids")
                    if ids is None and "user_message_uuid" in r.meta:
                        ids = [r.meta["user_message_uuid"]]
                    if ids is None and len(handle.message_uuids) == 1:
                        # Existing providers may omit correlation for one input.
                        ids = [handle.msg_uuid]
                    if (not isinstance(ids, list) or not ids
                            or any(not isinstance(m, str) or not m for m in ids)
                            or len(set(ids)) != len(ids)
                            or not set(ids).issubset(handle.message_uuids)):
                        correlation_error = "Claude result cannot be correlated to submitted message UUIDs"
                    elif not (set(ids) - handle.completed_message_uuids):
                        correlation_error = "Claude result repeats already completed messages without new coverage"
                    if correlation_error:
                        handle.finalizing = True
                    else:
                        handle.completed_message_uuids.update(ids)
                        if set(handle.message_uuids) != handle.completed_message_uuids:
                            return  # A queued input starts a later native response.
                        handle.finalizing = True
                        if len(handle.native_results) > 1:
                            r.text = "\n\n".join(x.text for x in handle.native_results if x.text)
                            r.permission_denials = [d for x in handle.native_results
                                                    for d in x.permission_denials]
                if correlation_error:
                    self._abort(handle, "FAIL_CORRELATION", correlation_error, result=r,
                                usage=list(handle.native_usage))
                    return
            gate = "PASS_WITH_DENIALS" if (r.permission_denials or handle.denials) else "PASS"
            self._finish(handle, "COMPLETED", gate, r, usage)
            return
        if r.error_kind == "auth":
            with self.lock:
                gate, reason = self._mark_invalid(
                    "FAIL_INIT",
                    "usage reported a non-first-party provider (subscription-only policy)",
                )
            self._abort(handle, gate, reason, result=r, usage=usage)
            return
        quota = r.error_kind == "quota" or turn_quota_rejected
        gate = "FAIL_QUOTA" if quota else "FAIL_RESULT"
        if self.provider == "claude" and len(handle.message_uuids) > 1:
            # A known failure cause does not prove which queued inputs executed.
            cause = "Claude quota/rate limit reached" if quota else "Claude failed"
            self._abort(handle, gate, f"{cause} while added messages were in flight; "
                        "inspect partial changes before continuing", result=r, usage=usage)
            return
        self._finish(handle, "FAILED", gate, r, usage,
                     error=clip(r.text or r.detail or "provider reported failure", 500))

    # ----------------------------------------------------------------- readers
    def _remember(self, key: str) -> bool:
        if key in self._seen:
            return False
        self._seen[key] = None
        if len(self._seen) > SEEN_UUID_LIMIT:
            self._seen.popitem(last=False)
        return True

    def _log_line(self, sink, ev: ParsedEvent, line: str):
        if sink is None:
            return None
        try:
            if ev.raw is not None:
                rec = {"seq": self.seq, "at": time.time(), "event": redact(ev.raw)}
            else:
                rec = {"seq": self.seq, "at": time.time(), "malformed": clip(scrub_text(line), 2000)}
            sink.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            sink.flush()
            return sink
        except (OSError, ValueError):
            return None  # disable the sink, keep draining

    def _read_stdout(self) -> None:
        proc = self.owned.proc
        try:
            sink = open(self.log_dir / f"{self.worker_id}.events.ndjson", "a", encoding="utf-8", newline="\n")
        except OSError:
            sink = None
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                self.seq += 1
                ev = self.adapter.parse_line(line)
                sink = self._log_line(sink, ev, line)
                try:
                    self._handle(ev, line)
                except Exception as exc:  # keep draining no matter what
                    self.stderr_tail.append(f"[handler error] {exc!r}")
        except Exception as exc:
            self.stderr_tail.append(f"[reader error] {exc!r}")
        finally:
            if sink is not None:
                try:
                    sink.close()
                except OSError:
                    pass
            self._on_eof()

    def _read_stderr(self) -> None:
        proc = self.owned.proc
        try:
            fh = open(self.log_dir / f"{self.worker_id}.stderr.log", "a", encoding="utf-8", newline="\n")
        except OSError:
            fh = None
        try:
            for raw in iter(proc.stderr.readline, b""):
                line = scrub_text(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
                if not line.strip():
                    continue
                self.stderr_tail.append(clip(line, 400))
                if fh is not None:
                    try:
                        fh.write(line + "\n")
                        fh.flush()
                    except (OSError, ValueError):
                        fh = None  # sink failed: keep draining the pipe
        except Exception:
            pass
        finally:
            if fh is not None:
                try:
                    fh.close()
                except OSError:
                    pass

    def _handle(self, ev: ParsedEvent, line: str) -> None:
        to_abort: tuple | None = None
        terminate_now = False
        already_invalid = False
        acked_now = False
        with self.lock:
            self.last_event_at = time.time()
            h = self.current
            duplicate = False
            if self.invalid_reason is not None:
                already_invalid = True
                if h is not None:
                    to_abort = (h, self.invalid_gate or "FAIL_INIT", self.invalid_reason)
            elif ev.fatal_gate:
                reason = ev.error_text or f"fatal protocol error ({ev.fatal_gate})"
                if ev.is_init:
                    self.init_info = ev.init_info
                    self.init_problems = self.adapter.check_init(
                        ev.init_info or {}, self.spec, self.expected_session, ev.session_id
                    )
                elif ev.kind == "init":
                    self.init_problems = [reason]
                if ev.quota_rejected:
                    self.quota_rejected = True
                    if h is not None:
                        h.quota_rejected = True
                gate, reason = self._mark_invalid(ev.fatal_gate, reason)
                if h is not None:
                    to_abort = (h, gate, reason)
                else:
                    terminate_now = True
            elif ev.malformed:
                self.malformed += 1
                if self.malformed > self.malformed_limit:
                    reason = f"more than {self.malformed_limit} malformed lines"
                    gate, reason = self._mark_invalid("FAIL_MALFORMED", reason)
                    if h is not None:
                        to_abort = (h, gate, reason)
                    else:
                        terminate_now = True
            else:
                if ev.uuid and not (ev.is_ack and h is not None and ev.uuid in h.message_uuids):
                    duplicate = not self._remember(ev.uuid)
                elif ev.uuid is None and ev.is_result:
                    # identical uuid-less result lines are duplicates only within one turn
                    if h is not None:
                        duplicate = line in h.lines_seen
                        h.lines_seen.add(line)
                if duplicate:
                    self.duplicates += 1
                if not duplicate:
                    if ev.kind not in ("system", "assistant", "user", "result", "rate_limit_event", "stream_event",
                                       "command_lifecycle", "init", "step_update"):
                        self.unknown_kinds.setdefault(ev.kind, sorted((ev.raw or {}).keys()))
                    if ev.is_init:
                        self.init_info = ev.init_info
                        problems = self.adapter.check_init(ev.init_info or {}, self.spec, self.expected_session,
                                                           ev.session_id)
                        self.init_problems = problems
                        fatal = [p for p in problems if self.adapter.is_fatal_init_problem(p)]
                        if fatal:
                            gate, reason = self._mark_invalid("FAIL_INIT", "; ".join(fatal))
                            if h is not None:
                                to_abort = (h, gate, reason)
                            else:
                                terminate_now = True
                    if ev.session_id and to_abort is None and not terminate_now:
                        if self.session_id is None:
                            self.session_id = ev.session_id
                        elif ev.session_id != self.session_id:
                            reason = f"SESSION_MISMATCH: {ev.session_id} != {self.session_id}"
                            gate, reason = self._mark_invalid("FAIL_INIT", reason)
                            if h is not None:
                                to_abort = (h, gate, reason)
                            else:
                                terminate_now = True
                    if ev.is_init and to_abort is None and not terminate_now:
                        self.init_verified = True
                    if ev.model and ev.model != self.spec.model and not ev.is_init and to_abort is None and not terminate_now:
                        reason = f"non-pinned model {ev.model!r} in {ev.kind} event"
                        gate, reason = self._mark_invalid("FAIL_MODEL", reason)
                        if h is not None:
                            to_abort = (h, gate, reason)
                        else:
                            terminate_now = True
                    # Observation only. A start never acknowledges delivery or completes an input.
                    if (ev.kind == "command_lifecycle" and self.provider == "claude" and h is not None
                            and to_abort is None and not terminate_now and ev.session_id
                            and ev.session_id == self.session_id):
                        command = (ev.raw or {}).get("command_uuid")
                        if (isinstance(command, str) and command in h.message_uuids
                                and ev.raw.get("state") == "started"):
                            h.command_started_at.setdefault(command, self.last_event_at)
                    if ev.is_ack and h is not None and to_abort is None and not terminate_now:
                        ack_uuid = ev.uuid if self.provider == "claude" else h.msg_uuid
                        if ack_uuid in h.message_uuids and ack_uuid not in h.acknowledged_uuids:
                            h.acknowledged_uuids.add(ack_uuid)
                            h.acked = h.msg_uuid in h.acknowledged_uuids
                            acked_now = True
                    if ev.quota:
                        self.last_quota = ev.quota
                    if ev.quota_rejected:
                        self.quota_rejected = True
                        if h is not None:
                            h.quota_rejected = True
                    if ev.overage and to_abort is None and not terminate_now:
                        reason = "provider reports paid overage in use; worker stopped (subscription-only policy)"
                        gate, reason = self._mark_invalid("FAIL_OVERAGE", reason)
                        if h is not None:
                            to_abort = (h, gate, reason)
                        else:
                            terminate_now = True
                    if ev.denial and h is not None and to_abort is None and not terminate_now:
                        h.denials.append(ev.denial)
                    if ev.activity and h is not None and to_abort is None and not terminate_now:
                        h.activity = ev.activity
                        if self.provider == "claude" and ev.kind == "assistant" and not h.powershell_early_limit:
                            h.powershell_early_limit = self.adapter.powershell_early_limit(ev)
                    if (h is not None and self.provider == "claude" and not h.masked_check_exit
                            and (ev.kind == "assistant" or (ev.kind == "user" and h.pending_shell_status))
                            and to_abort is None and not terminate_now):
                        h.masked_check_exit = self.adapter.masked_check_exit(ev, h.pending_shell_status)
                    if (self.search_ledger is not None and (h is not None or ev.is_init)
                            and to_abort is None and not terminate_now):
                        self.search_ledger.observe(ev)
        if acked_now and self.on_ack:
            self.on_ack(self, h)
        if self.on_event:
            self.on_event(self, ev, self.seq, duplicate)
        if to_abort is not None:
            self._abort(*to_abort)
            return
        if terminate_now:
            if self.owned:
                self.owned.terminate_tree()
            return
        if already_invalid:
            return
        if ev.is_result and not ev.malformed and not duplicate:
            with self.lock:
                h = self.current
                self.results += 1
                if h is None:
                    self.stray_results += 1
            if h is not None:
                self._gate_result(h, ev)

    def _on_eof(self) -> None:
        proc = self.owned.proc
        try:
            code = proc.wait(timeout=10)
        except Exception:
            # stdout closed but the process lives on: stop the owned tree so a
            # replacement can never overlap with it.
            self.stderr_tail.append("[stdout closed while process alive; tree stopped]")
            self.owned.terminate_tree()
            try:
                code = proc.wait(timeout=15)
            except Exception:
                code = None
        with self.lock:
            self.exit_code = code
            h = self.current
            cancel = self._cancel_reason
        if h is not None:
            if cancel:
                self._finish(h, "CANCELED", "CANCELED", None, error=cancel)
            else:
                tail = " | ".join(list(self.stderr_tail)[-5:])
                self._finish(h, "OUTCOME_UNKNOWN", "FAIL_EOF", None,
                             error=f"stdout closed before a result event (exit code {code}); stderr: {clip(tail, 600)}")
        self.exited.set()
        if self.on_exit:
            self.on_exit(self, code)

    def protocol_evidence(self) -> dict:
        return {"provider": self.provider, "init_info": self.init_info, "init_problems": self.init_problems,
                "init_verified": self.init_verified, "invalid_gate": self.invalid_gate,
                "invalid_reason": self.invalid_reason,
                "unknown_event_kinds": self.unknown_kinds, "malformed_lines": self.malformed,
                "duplicates": self.duplicates, "stray_results": self.stray_results,
                "results": self.results, "turns_sent": self.turns_sent}
