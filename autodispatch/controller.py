"""The local persistent controller.

* Runs hidden in the background, one per state root (SQLite lease + fencing epoch).
* Executes only explicit commands queued by the Codex-driven CLI.  It never
  decides the next workflow step and never issues model calls on its own:
  no keep-alive pings, no automatic retries, no replay after a crash.
* Owns worker processes (kill-on-close job objects): if the controller dies,
  its workers die with it; in-flight turns become OUTCOME_UNKNOWN on the next
  start and must be reconciled explicitly.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
import traceback
from pathlib import Path

from . import gitops, preflight, prompts, review, support, tasks, thin
from .delegation import QUOTA_PAUSE_REASON, turn_context
from .adapters import agy as agy_adapter
from .adapters import claude as claude_adapter
from .adapters.base import LaunchSpec
from .config import CONFIG_FILE, Config, validate_delegate_mcp_servers
from .procutil import process_identity, python_argv, same_process_alive, spawn_detached
from .schemas import SCHEMA_DIR, check, extract_json_object
from .store import LostLease, open_store
from .util import (AutoDispatchError, atomic_write_json, atomic_write_text, canonical_json, clip, iso, new_id,
                   new_uuid, now, sha256_bytes, sha256_text)
from .worker import PersistentWorker, WorkerBusy, WorkerDead

RUN_PY = str(Path(__file__).resolve().parent.parent / "run.py")
NOTABLE_EVENTS = {"result", "rate_limit_event", "malformed", "error"}


def _config_file_sig(state_root: Path) -> tuple[bool, str | None]:
    p = Path(state_root) / CONFIG_FILE
    if not p.exists():
        return (False, None)
    try:
        return (True, sha256_bytes(p.read_bytes()))
    except OSError as exc:
        return (True, f"ERR:{exc}")


def _defer(reason: str) -> tuple:
    """Keep a command pending and tell its waiter why (see tasks.queued_wait_reason)."""
    return "DEFER", {"waiting_for": reason}, None


class Controller:
    def __init__(self, state_root, cfg: Config | None = None):
        self.state_root = Path(state_root)
        self.cfg = cfg or Config.load(self.state_root)
        self._config_file_sig = _config_file_sig(self.state_root)
        self.store = open_store(self.state_root)
        self.ctx = tasks.Ctx(self.state_root, self.cfg, self.store)
        self.owner_id = new_id("ctl")
        self.epoch: int | None = None
        self.lock = threading.RLock()
        self.workers: dict[str, PersistentWorker] = {}
        self.by_key: dict[tuple, str] = {}
        self._starting: dict[str, threading.Event] = {}
        self.stop_event = threading.Event()
        self.force_stop = False
        self.lost = False
        self.last_busy = time.time()
        self._activity_written: dict[str, float] = {}
        self.log_path = self.state_root / "logs" / "controller.log"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    # ----------------------------------------------------------------- logging
    def log(self, msg: str) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8") as fh:
                fh.write(f"{iso()} [{self.owner_id} e{self.epoch}] {msg}\n")
        except OSError:
            pass

    def fenced(self):
        return self.store.fenced(self.owner_id, self.epoch)

    # --------------------------------------------------------------- lifecycle
    def run(self, force: bool = False) -> int:
        support.ensure_capabilities(self.store)
        self.epoch = self.store.acquire_lease(
            self.owner_id, os.getpid(), process_identity(os.getpid()),
            float(self.cfg.get("controller.lease_stale_seconds", 30)), same_process_alive, force=force)
        self.log(f"lease acquired pid={os.getpid()}")
        hb_every = float(self.cfg.get("controller.heartbeat_seconds", 2))
        poll = float(self.cfg.get("controller.poll_interval", 0.2))
        next_hb = 0.0
        abnormal = False
        try:
            self.recover()
            while not self.stop_event.is_set() and not self.lost:
                if time.time() >= next_hb:
                    self.store.heartbeat(self.owner_id, self.epoch)
                    next_hb = time.time() + hb_every
                self.process_commands()
                self.check_timeouts()
                self.check_owner()
                self.idle_shutdown()
                if self.should_exit():
                    self.log("idle exit")
                    break
                self.stop_event.wait(poll)
        except LostLease:
            self.lost = True
            abnormal = True
            self.log("lease lost; stopping owned workers")
        except BaseException:
            abnormal = True
            self.log("controller crash:\n" + traceback.format_exc())
            raise
        finally:
            self.shutdown(graceful=not self.lost and not self.force_stop, uncertain=abnormal or self.lost)
            if not self.lost:
                try:
                    self.store.release_lease(self.owner_id, self.epoch)
                except Exception:
                    pass
            self.log("stopped")
        return 0

    def recover(self) -> None:
        """Reconcile state left by a previous controller. Never resends anything."""
        ttl = float(self.cfg.get("controller.queued_turn_ttl_seconds", 600))
        orphans = []
        with self.fenced():
            for t in self.store.q("SELECT turn_id, task_id, acked FROM turns WHERE status='SENT'"):
                self.store.update("turns", {"turn_id": t["turn_id"]}, {
                    "status": "OUTCOME_UNKNOWN", "finished_at": now(),
                    "error": "controller stopped while the turn was in flight; provider "
                             + ("acknowledged" if t["acked"] else "did not acknowledge") + " delivery"})
                self.store.notice(t["task_id"], "turn_outcome_unknown", t["turn_id"], acked=bool(t["acked"]))
            pending = {c["turn_id"]: c for c in self.store.q(
                "SELECT cmd_id, turn_id, created_at FROM commands WHERE kind='turn' AND status='PENDING'")}
            for t in self.store.q("SELECT turn_id, task_id FROM turns WHERE status='QUEUED'"):
                cmd = pending.get(t["turn_id"])
                if cmd is None or now() - cmd["created_at"] > ttl:
                    self.store.update("turns", {"turn_id": t["turn_id"]}, {
                        "status": "REJECTED", "gate": "STALE_QUEUE", "finished_at": now(),
                        "error": "queued before a controller restart; resubmit explicitly"})
                    if cmd:
                        self.store.update("commands", {"cmd_id": cmd["cmd_id"]},
                                          {"status": "CANCELED", "finished_at": now()})
                    self.store.notice(t["task_id"], "turn_rejected", t["turn_id"], gate="STALE_QUEUE")
            self.store.ex("UPDATE commands SET status='FAILED', finished_at=?, error='controller restarted' "
                          "WHERE status='RUNNING'", (now(),))
            for w in self.store.q("SELECT worker_id, pid, proc_identity FROM workers WHERE state!='DEAD'"):
                if same_process_alive(w["pid"], w["proc_identity"]):
                    orphans.append(w)
                self.store.update("workers", {"worker_id": w["worker_id"]},
                                  {"state": "DEAD", "stopped_at": now(), "error": "previous controller gone"})
            self.store.ex("UPDATE sessions SET owner_worker_id=NULL")
        for w in orphans:  # still-running process of a dead controller: stop it, never adopt it
            self._kill_pid(w["pid"])
            self.log(f"terminated orphan worker {w['worker_id']} pid={w['pid']}")

    @staticmethod
    def _kill_pid(pid: int) -> None:
        try:
            if os.name == "nt":
                import subprocess
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               creationflags=0x08000000)
            else:
                os.kill(pid, 9)
        except OSError:
            pass

    def shutdown(self, graceful: bool, uncertain: bool = False) -> None:
        with self.lock:
            workers = list(self.workers.values())
        for w in workers:
            try:
                if uncertain and w.busy():
                    w.abort_current("FAIL_CONTROLLER", "controller interrupted the turn; inspect partial changes "
                                    "and reconcile explicitly (never replayed automatically)")
                elif graceful and not w.busy():
                    w.stop(float(self.cfg.get("workers.stop_grace_seconds", 15)))
                else:
                    w.cancel("controller shutdown" if graceful else "controller lost its lease")
            except Exception:
                self.log("worker stop error:\n" + traceback.format_exc())

    def should_exit(self) -> bool:
        with self.lock:
            if self.workers:
                self.last_busy = time.time()
                return False
        if self.store.q1("SELECT cmd_id FROM commands WHERE status='PENDING' LIMIT 1"):
            self.last_busy = time.time()
            return False
        return time.time() - self.last_busy > float(self.cfg.get("controller.idle_exit_seconds", 3600))

    # ----------------------------------------------------------------- commands
    def _owner_problem(self) -> str | None:
        owner = self.store.owner()
        if not owner:
            return "owner record missing"
        if owner.get("owner_pid") is not None:
            if not same_process_alive(owner["owner_pid"], owner.get("owner_identity")):
                return f"registered owner pid {owner['owner_pid']} is no longer alive"
        hb = owner.get("heartbeat_at")
        if hb is None:
            return "no owner CLI heartbeat recorded"
        max_silence = float(self.cfg.get("owner.max_silence_seconds", 300))
        age = now() - float(hb)
        if age > max_silence:
            return f"owner CLI heartbeat expired ({int(age)}s > {int(max_silence)}s)"
        return None

    @staticmethod
    def _thin_waiter_problem(turn: dict) -> str | None:
        if thin.waiter_alive(turn_context(turn)) is True:
            return None
        return "the waiting `nexus delegate` process is gone; the turn is not delivered (resubmit explicitly)"

    def _abort_orphaned_thin_turns(self) -> None:
        """A thin turn whose waiting `nexus delegate` process died is stopped: process tree
        terminated, partial changes kept, outcome UNKNOWN (never replayed automatically)."""
        with self.lock:
            busy = [w for w in self.workers.values() if w.busy()]
        for w in busy:
            h = w.current
            if h is None:
                continue
            rows = self.store.q("SELECT u.context_json, t.mode FROM turns u JOIN tasks t ON t.task_id=u.task_id "
                                "WHERE u.worker_id=? AND u.status='SENT'", (w.worker_id,))
            if any(row["mode"] == "thin" and thin.waiter_alive(turn_context(row)) is False for row in rows):
                self.log(f"thin waiter gone; aborting turn {h.turn_id} on worker {w.worker_id}")
                w.abort_current("FAIL_OWNER", "the waiting `nexus delegate` process exited mid-turn; partial "
                                "changes are kept and the outcome is unknown (reconcile explicitly)")

    def check_owner(self) -> None:
        self._abort_orphaned_thin_turns()
        reason = self._owner_problem()
        if not reason:
            return
        with self.lock:
            ws = list(self.workers.values())
        for w in ws:
            task = self.store.q1("SELECT mode FROM tasks WHERE task_id=?", (w.task_id,))
            if task and tasks.is_thin(task):
                continue  # thin waiters have their own liveness; keep idle conversations reusable
            if not w.busy() and not w.stopping and w.alive():
                self._stop_async(w, f"owner invalid: {reason}")

    def process_commands(self) -> None:
        stops = self.store.q("SELECT * FROM commands WHERE kind='controller_stop' AND status='PENDING' "
                             "ORDER BY created_at")
        if stops:
            for cmd in stops:
                args = json.loads(cmd["args_json"] or "{}")
                status, result, error = self.cmd_controller_stop(cmd, args)
                with self.fenced():
                    self.store.update("commands", {"cmd_id": cmd["cmd_id"]}, {
                        "status": status, "finished_at": now(), "result_json": canonical_json(result),
                        "error": error, "controller_epoch": self.epoch})
            return
        for cmd in self.store.q("SELECT * FROM commands WHERE status='PENDING' ORDER BY created_at"):
            if self.stop_event.is_set() or self.lost:
                break
            handler = getattr(self, "cmd_" + cmd["kind"], None)
            args = json.loads(cmd["args_json"] or "{}")
            try:
                if handler is None:
                    status, result, error = "FAILED", None, f"unknown command {cmd['kind']}"
                else:
                    status, result, error = handler(cmd, args)
            except LostLease:
                raise
            except AutoDispatchError as exc:
                status, result, error = "FAILED", None, f"{exc.code}: {exc.message}"
            except Exception as exc:
                self.log("command error:\n" + traceback.format_exc())
                status, result, error = "FAILED", None, repr(exc)
            if status == "DEFER":
                self._note_wait(cmd, result)
                continue
            with self.fenced():
                self.store.update("commands", {"cmd_id": cmd["cmd_id"]}, {
                    "status": status, "finished_at": now(), "result_json": canonical_json(result),
                    "error": error, "controller_epoch": self.epoch})
                if status == "FAILED" and cmd["kind"] == "turn":
                    # A local pre-send error must finish its queued turn too; otherwise
                    # a synchronous waiter sees QUEUED forever with no runnable command.
                    pending = self.store.q1("SELECT * FROM turns WHERE turn_id=?", (cmd["turn_id"],))
                    if pending and pending["status"] == "QUEUED":
                        self._reject_in_tx(pending, "FAIL_DISPATCH", error or "dispatch failed before delivery")
            self.last_busy = time.time()

    def _note_wait(self, cmd: dict, result: dict | None) -> None:
        """Persist a changed defer reason; a failed diagnostic write must not stop dispatching."""
        value = canonical_json(result) if result else None
        if value == cmd["result_json"]:
            return
        try:
            with self.fenced():
                self.store.ex("UPDATE commands SET result_json=? WHERE cmd_id=? AND status='PENDING'",
                              (value, cmd["cmd_id"]))
        except sqlite3.Error as exc:
            self.log(f"wait reason not recorded for {cmd['cmd_id']}: {exc}")

    def cmd_controller_stop(self, cmd, args):
        self.stop_event.set()
        if args.get("force"):
            self.force_stop = True
            with self.fenced():
                self.store.ex(
                    "UPDATE turns SET status='CANCELED', gate='CANCELED', finished_at=?, error=? "
                    "WHERE status='QUEUED'",
                    (now(), "controller force-stopped before delivery"),
                )
                self.store.ex(
                    "UPDATE commands SET status='CANCELED', finished_at=? WHERE kind='turn' AND status='PENDING'",
                    (now(),),
                )
        return "DONE", {"stopping": True, "force": bool(args.get("force"))}, None

    def cmd_cancel_task(self, cmd, args):
        steps = []
        for w in self._workers_for(task_id=cmd["task_id"]):
            steps.append({w.worker_id: w.cancel(args.get("reason") or "canceled")})
        return "DONE", {"stopped": steps}, None

    def cmd_stop_workers(self, cmd, args):
        targets = self._workers_for(task_id=args.get("task_id"), project_id=args.get("project_id"))
        if any(w.busy() for w in targets) and args.get("graceful", True):
            return "DEFER", None, None
        for w in targets:
            self._stop_async(w, "requested")
        return "DONE", {"stopping": [w.worker_id for w in targets]}, None

    def _workers_for(self, task_id=None, project_id=None) -> list[PersistentWorker]:
        with self.lock:
            ws = list(self.workers.values())
        if task_id:
            return [w for w in ws if w.task_id == task_id]
        if project_id:
            ids = {r["task_id"] for r in self.store.q("SELECT task_id FROM tasks WHERE project_id=?", (project_id,))}
            return [w for w in ws if w.task_id in ids]
        return ws

    def _reject_in_tx(self, turn: dict, gate: str, error: str) -> tuple:
        self.store.update("turns", {"turn_id": turn["turn_id"]}, {
            "status": "REJECTED", "gate": gate, "error": error, "finished_at": now()})
        self.store.notice(turn["task_id"], "turn_rejected", turn["turn_id"], gate=gate, error=error)
        return "DONE", {"rejected": gate}, None

    def _reject(self, turn: dict, gate: str, error: str) -> tuple:
        with self.fenced():
            return self._reject_in_tx(turn, gate, error)

    def _patch_paused_running_to_fix_pending(self, task_id: str) -> None:
        t = self.store.task(task_id)
        stack = json.loads(t.get("control_stack") or "[]")
        if stack and stack[-1] == "RUNNING":
            stack[-1] = "FIX_PENDING"
            self.store.update("tasks", {"task_id": task_id}, {
                "control_stack": json.dumps(stack), "prev_status": "FIX_PENDING", "updated_at": now()})
        elif not stack and t.get("prev_status") == "RUNNING":
            self.store.update("tasks", {"task_id": task_id}, {"prev_status": "FIX_PENDING", "updated_at": now()})

    def _restore_fix_pending_on_failure(self, task_id: str, gate: str) -> None:
        cur = self.store.task(task_id)["status"]
        if cur == "RUNNING":
            self.store.set_task_status(
                task_id, "FIX_PENDING",
                reason=f"fix turn failed ({gate}); retry explicitly or decide",
            )
        elif cur == "PAUSED":
            self._patch_paused_running_to_fix_pending(task_id)

    def _wait_registered(self, worker_id: str) -> None:
        with self.lock:
            ev = self._starting.get(worker_id)
        if ev is not None:
            ev.wait(timeout=30.0)

    def _reload_effective_config(self) -> str | None:
        """Detect on-disk config.json edits and reload safely, or fail closed."""
        sig = _config_file_sig(self.state_root)
        if sig == self._config_file_sig:
            return None
        try:
            new_cfg = Config.load(self.state_root)
        except (AutoDispatchError, ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
            detail = exc.message if isinstance(exc, AutoDispatchError) else f"{type(exc).__name__}: {exc}"
            self.log(f"config reload failed: {detail}")
            return (f"effective config.json changed on disk and failed validation ({detail}); "
                    "fix config.json and re-run `nexus preflight`")
        self.cfg = new_cfg
        self.ctx.cfg = new_cfg
        self._config_file_sig = sig
        self.log("reloaded effective config.json from disk")
        return None

    def _support_problem(self, task_id: str, support_id: str, kind: str = "research") -> tuple[str, str] | None:
        sup = self.store.q1("SELECT task_id, type, status FROM support_requests WHERE request_id=?", (support_id,))
        if sup is None:
            return ("SUPPORT_NOT_FOUND", f"support request {support_id} not found")
        if sup["task_id"] != task_id or sup["type"] != kind:
            return ("SUPPORT_INVALID", f"support request {support_id} is not a {kind} request for {task_id}")
        if sup["status"] in ("FULFILLED", "BLOCKED", "CANCELED"):
            return ("SUPPORT_CLOSED", f"support request {support_id} is already {sup['status']}")
        return None

    def _worker_plan(self, task: dict, role: str, cwd: str, *, structured: bool = False) -> dict:
        provider = tasks.ROLES[role]
        json_schema_path: str | None = None
        if provider == "claude":
            c = dict(self.cfg.section("claude"))
            delegate_tools = c.pop("delegate_tools")
            delegate_mcp_servers = c.pop("delegate_mcp_servers", {})
            if tasks.is_thin(task):
                c["tools"] = delegate_tools
                c["delegate_mcp_servers"] = validate_delegate_mcp_servers(delegate_mcp_servers)
            # Hash and launch the effective mode's tools only. Changing the thin
            # command permission must not silently retain an old worker, or alter
            # the audited route's file-only permission set.
            if not isinstance(c["tools"], list) or any(
                    not isinstance(tool, str) or not tool.strip() for tool in c["tools"]):
                raise AutoDispatchError("CONFIG_INVALID", "Claude tools must be a list of nonempty tool names")
            exe = preflight.resolve_exe(c["exe"])
            if not exe:
                raise AutoDispatchError("EXE_MISSING", "claude executable not found")
            payload = claude_adapter.settings_payload(
                c["model"], user_settings_path=c.get("user_settings_path")
                if tasks.is_thin(task) and "Skill" in c["tools"] else None,
            )
            model = c["model"]
            effort = c["effort"]
            mode = None
            section = c
            add_dirs = [task["shared_dir"]]
            scope = {"claude": c, "policy": tasks.writer_policy(self.cfg, role)}
        else:
            a = self.cfg.section("agy")
            exe = preflight.resolve_exe(a["exe"])
            if not exe:
                raise AutoDispatchError("EXE_MISSING", "agy executable not found")
            prof = self.cfg.profile(task["profile"])
            cwd_posix = Path(cwd).resolve().as_posix()
            shared_posix = Path(task["shared_dir"]).resolve().as_posix()
            read_roots = [f"{cwd_posix}/**", f"{shared_posix}/**"]
            add_dirs = [task["shared_dir"]]
            role_policy = None
            if role in ("gemini", "gemini-research"):
                # Native skills (instructions + reference assets) are readable but never writable;
                # existing provider-defined directories only, each scoped as its own workspace dir.
                skill_roots = agy_adapter.native_skill_roots()
                read_roots += [f"{r}/**" for r in skill_roots]
                add_dirs += skill_roots
                deny_skill_writes = skill_roots
            else:
                deny_skill_writes = []
            if role == "gemini-fix":
                fix_mode = str(a.get("fix_mode") or "accept-edits")
                deny_write = [
                    shared_posix,
                    self.ctx.task_dir(task["task_id"]).resolve().as_posix(),
                    self.ctx.checkout_dir(task["task_id"], "review").resolve().as_posix(),
                    self.ctx.checkout_dir(task["task_id"], "verify").resolve().as_posix(),
                    (self.state_root / "empty-hooks").resolve().as_posix(),
                    (self.state_root / "workers").resolve().as_posix(),
                    (self.state_root / "logs").resolve().as_posix(),
                ]
                payload = agy_adapter.settings_payload(
                    read_roots,
                    allow_research_urls=False,
                    write_roots=[f"{cwd_posix}/**"],
                    deny_write_roots=deny_write,
                    agent_mode=fix_mode,
                )
                mode = fix_mode
                role_policy = tasks.writer_policy(self.cfg, role)
            elif role == "gemini-research":
                payload = agy_adapter.settings_payload(read_roots, allow_research_urls=True,
                                                       deny_write_roots=deny_skill_writes)
                mode = None
            elif role == "gemini":
                payload = agy_adapter.settings_payload(read_roots, allow_research_urls=False,
                                                       deny_write_roots=deny_skill_writes)
                mode = a.get("review_mode")
                role_policy = self.cfg.get("policy.gemini_docs")
            else:
                raise AutoDispatchError("BAD_ROLE", f"unsupported agy role {role!r}")
            model = prof["agy_model"]
            effort = a["effort"]
            section = a
            if tasks.is_thin(task) and role == "gemini" and structured:
                json_schema_path = str(SCHEMA_DIR / "record_proposal.schema.json")
            scope = {"agy": a, "profile": prof, "policy": role_policy, "structured": bool(json_schema_path)}
        is_thin = tasks.is_thin(task)
        if provider == "claude":
            system_prompt = prompts.THIN_CLAUDE_SYSTEM if is_thin else prompts.CLAUDE_SYSTEM
        elif is_thin and role == "gemini-research":
            system_prompt = prompts.THIN_RESEARCH_SYSTEM
        else:
            system_prompt = prompts.THIN_GEMINI_SYSTEM if is_thin else prompts.gemini_prefix(role)
        scope["mode"] = "thin" if is_thin else "audited"
        # Scoped to this provider, the selected profile and this role's effective policy, so an
        # unrelated policy/profile edit (e.g. the Gemini docs allowlist) keeps other sessions alive.
        config_hash = (sha256_text(canonical_json(scope))[:16] + ":"
                       + sha256_text(system_prompt)[:12]
                       + ":" + sha256_text(canonical_json(payload))[:12])
        return {
            "provider": provider,
            "exe": exe,
            "exe_fingerprint": preflight._exe_fingerprint(exe),
            "payload": payload,
            "model": model,
            "effort": effort,
            "mode": mode,
            "add_dirs": add_dirs,
            "json_schema_path": json_schema_path,
            "config_hash": config_hash,
            "section": section,
        }

    def _worker_stale(self, w: PersistentWorker, task: dict, role: str, cwd: str,
                      plan: dict, preflight_evidence: str | None) -> bool:
        if os.path.normcase(w.spec.cwd) != os.path.normcase(cwd):
            return True
        # An equivalent re-preflight (new row id/time/quota, same qualification) keeps the worker;
        # changed binding/auth/version/check outcomes restart it.  Unknown evidence on either side
        # restarts once rather than being trusted silently.
        worker_ev = getattr(w, "preflight_evidence", None)
        if worker_ev is None or preflight_evidence is None or worker_ev != preflight_evidence:
            return True
        return (
            getattr(w, "config_hash", None) != plan["config_hash"]
            or getattr(w, "exe_fingerprint", None) != plan["exe_fingerprint"]
            or w.spec.model != plan["model"]
            or w.spec.effort != plan["effort"]
            or w.spec.json_schema_path != plan["json_schema_path"]
            or list(w.spec.add_dirs) != list(plan["add_dirs"])
        )

    def cmd_turn(self, cmd, args):
        turn = self.store.q1("SELECT * FROM turns WHERE turn_id=?", (cmd["turn_id"],))
        if not turn or turn["status"] != "QUEUED":
            return "DONE", {"skipped": turn["status"] if turn else "missing"}, None
        if self.stop_event.is_set() or self.lost or self.store.q1(
                "SELECT 1 FROM commands WHERE kind='controller_stop' AND status='PENDING' LIMIT 1"):
            self.stop_event.set()
            return self._reject(turn, "CONTROLLER_STOPPING", "controller is stopping; refusing new inference")
        cfg_err = self._reload_effective_config()
        if cfg_err:
            return self._reject(turn, "CONFIG_INVALID", cfg_err)
        cfg_sig_checked = self._config_file_sig
        task = self.store.task(turn["task_id"])
        proj = self.store.q1("SELECT active FROM projects WHERE project_id=?", (task["project_id"],))
        if not proj or not proj["active"]:
            return self._reject(turn, "PROJECT_INACTIVE", "project is inactive; refusing to start worker or send turn")
        is_thin = tasks.is_thin(task)
        # Thin turns are owned by their waiting `nexus delegate` process, not the global owner record.
        owner_err = self._thin_waiter_problem(turn) if is_thin else self._owner_problem()
        if owner_err:
            return self._reject(turn, "OWNER_INVALID", owner_err)
        if task["status"] == "PAUSED":
            return _defer(f"session is paused; run `nexus resume --task {task['task_id']}`")
        if task["status"] in ("CANCELED", "DONE", "FAILED", "MANUAL", "BLOCKED"):
            return self._reject(turn, "TASK_" + task["status"], f"task is {task['status']}")
        role = turn["role"]
        kind = turn["kind"]
        if (role, kind) in tasks.RETIRED_ROUTES:  # legacy queued turn: never replayed or re-routed
            return self._reject(turn, "ROLE_ROUTING_POLICY", tasks.retired_route_error(role, kind).message)
        allowed_routes = tasks.THIN_ROUTES if is_thin else tasks.AUDITED_ROUTES
        if (role, kind) not in allowed_routes:
            return self._reject(turn, "ROLE_ROUTING_POLICY",
                                f"`{role} {kind}` does not belong to a {'thin' if is_thin else 'audited'} task")
        provider = tasks.ROLES[role]
        if role == "claude" and kind != "fix":
            has_snap = bool(task["latest_snapshot_sha"]) or bool(
                self.store.q1("SELECT 1 FROM snapshots WHERE task_id=? LIMIT 1", (task["task_id"],))
            )
            if has_snap:
                return self._reject(turn, "ROLE_ROUTING_POLICY",
                                    "a snapshot already exists; Claude runs only before the first draft snapshot")
        if task["status"] not in tasks.KIND_STATES[kind]:
            return self._reject(turn, "BAD_TASK_STATE",
                                f"{kind} turns are not allowed while the task is {task['status']}")
        if kind in tasks.SUPPORT_ROUTED_KINDS and turn["support_id"]:
            sup_err = self._support_problem(task["task_id"], turn["support_id"], kind)
            if sup_err:
                return self._reject(turn, sup_err[0], sup_err[1])
        unk = (tasks.unreconciled_writer_unknown(self.store, task["task_id"])
               if role in tasks.CODE_WRITER_ROLES
               else tasks.unreconciled_unknown(self.store, task["task_id"], role))
        if unk:
            return self._reject(turn, "OUTCOME_UNKNOWN_PENDING",
                                f"unresolved {unk['role']} OUTCOME_UNKNOWN turn {unk['turn_id']}; reconcile first")
        w = self._worker(task["task_id"], role)
        if is_thin and kind == "code" and turn_context(turn).get("append_to"):
            parent = self.store.q1("SELECT * FROM turns WHERE turn_id=?",
                                  (turn_context(turn)["append_to"],))
            if not parent or parent["status"] not in ("QUEUED", "SENT", "COMPLETED"):
                return self._reject(turn, "PARENT_NOT_COMPLETED",
                                    "the preceding request did not complete; preserve partial work and resolve it explicitly")
            if parent["status"] == "QUEUED":
                return _defer(f"preceding request {parent['turn_id']} has not started yet")
            if w is not None and w.busy() and not w.stopping:
                return self._append_code_message(turn, task, w, cfg_sig_checked)
            if parent["status"] == "SENT":  # result callback is still committing the preceding outcome
                return _defer(f"preceding request {parent['turn_id']} is finishing")
        if w is not None and (w.busy() or w.stopping or w.exited.is_set() or not w.alive()):
            return _defer(f"this session's {role} worker is "
                          + ("still working" if w.busy() and not w.stopping else "shutting down"))
        if role in tasks.CODE_WRITER_ROLES:
            conflict = tasks.workspace_writer_conflict(self.store, task, exclude_turn_id=turn["turn_id"],
                                                       statuses=("SENT",),
                                                       exclude_worker_id=w.worker_id if w else None)
            if conflict and conflict["conflict"] == "OUTCOME_UNKNOWN_PENDING":
                return self._reject(turn, "OUTCOME_UNKNOWN_PENDING",
                                    f"workspace writer turn {conflict['turn_id']} (task {conflict['task_id']}) has an "
                                    "unknown outcome; reconcile first")
            if conflict:
                return _defer(f"session {conflict['task_id']} is still writing in the same workspace")
        sess = self.store.q1("SELECT * FROM sessions WHERE task_id=? AND role=?", (task["task_id"], role))
        if sess and sess["owner_worker_id"]:
            ow = self.store.q1("SELECT worker_id, state FROM workers WHERE worker_id=?", (sess["owner_worker_id"],))
            if ow and ow["state"] != "DEAD":
                if ow["state"] in ("BUSY", "STOPPING") or w is None or ow["worker_id"] != w.worker_id:
                    return _defer(f"this session's previous {role} worker has not settled yet")
        if tasks.busy_or_stopping_worker(self.store, task["task_id"], (role,)):
            return _defer(f"this session's previous {role} worker has not settled yet")
        if role in tasks.CODE_WRITER_ROLES:
            settling = "this session's previous code writer has not settled yet"
            with self.lock:
                if any(x.task_id == task["task_id"] and x.role in tasks.CODE_WRITER_ROLES
                       and (x.busy() or x.stopping or x.exited.is_set() or not x.alive())
                       for x in self.workers.values()):
                    return _defer(settling)
            if tasks.active_writer_turn(self.store, task["task_id"], exclude_turn_id=turn["turn_id"],
                                        statuses=("SENT",)):
                return _defer(settling)
            if tasks.busy_or_stopping_worker(self.store, task["task_id"], tasks.CODE_WRITER_ROLES):
                return _defer(settling)
        cap = self.cfg.section("workers")["max_busy_per_provider"].get(provider, 1)
        with self.lock:
            busy = sorted(x.task_id for x in self.workers.values() if x.provider == provider and x.busy())
        if len(busy) >= cap:
            return _defer(f"{provider} concurrency limit reached ({len(busy)}/{cap} busy: {', '.join(busy)}; "
                          f"workers.max_busy_per_provider.{provider})")
        pf_profile = task["profile"] if provider == "agy" else None
        reason = preflight.require_ok(self.store, self.cfg, provider, pf_profile)
        if reason:
            return self._reject(turn, "PREFLIGHT", reason)
        pf_row = preflight.latest(self.store, provider, pf_profile, self.cfg.get("preflight.max_age_hours", 24))
        pf_run_id = pf_row["run_id"] if pf_row else None
        pf_evidence = preflight.qualification_evidence(pf_row)
        structured = is_thin and role == "gemini" and turn_context(turn).get("record_structured") is True
        try:
            cwd, sha = self._turn_cwd(task, turn)
            plan = self._worker_plan(task, role, cwd, structured=structured)
        except AutoDispatchError as exc:
            return self._reject(turn, exc.code, f"{exc.code}: {exc.message}")
        if w is not None and self._worker_stale(w, task, role, cwd, plan, pf_evidence):
            why = "cwd changed" if os.path.normcase(w.spec.cwd) != os.path.normcase(cwd) else "effective config or preflight changed"
            self._stop_async(w, why)
            return _defer(f"restarting this session's {role} worker ({why})")
        if w is None:
            try:
                w = self.start_worker(task, role, cwd, preflight_run_id=pf_run_id,
                                      preflight_evidence=pf_evidence, structured=structured)
            except LostLease:
                raise
            except Exception as exc:
                return self._reject(turn, "FAIL_START", clip(f"{type(exc).__name__}: {exc}", 500))
        # The read scope is pinned, but a resumed records session may switch output formats.
        sess = self.store.q1(
            "SELECT s.session_pk, s.last_turn_id, prev.context_json FROM sessions s "
            "LEFT JOIN turns prev ON s.role='gemini' AND prev.turn_id=s.last_turn_id "
            "WHERE s.task_id=? AND s.role=?", (task["task_id"], role))
        first = sess is None or sess["last_turn_id"] is None
        message_path = Path(turn["message_path"])
        # Preserve LF/CRLF and indentation in both normal and streaming code requests.
        message = (message_path.read_bytes().decode("utf-8") if is_thin and role == "claude"
                   else message_path.read_text(encoding="utf-8"))
        attachments = args.get("attachments") or []
        if is_thin:  # compact delta; the stable role prompt is the system prompt / first message only
            if role == "claude":
                text = prompts.thin_claude_turn(task, message, first, tools=w.spec.tools)
            elif role == "gemini-research":
                text = prompts.thin_research_turn(
                    task, message, first,
                    context_only=turn_context(turn).get("record_context_only") is True,
                    cwd=cwd,
                )
            else:
                text = prompts.thin_gemini_turn(
                    task, message, first,
                    context_only=turn_context(turn).get("record_context_only") is True,
                    cwd=cwd,
                    structured=structured,
                    refresh_format=not first and (turn_context(sess).get("record_structured") is True) != structured,
                )
        elif role == "claude":
            text = prompts.claude_turn(kind, task, message, first, task["rounds_used"], attachments,
                                       sha if kind == "fix" else task["latest_snapshot_sha"])
        else:
            text = prompts.gemini_turn(kind, task, message, first, sha, cwd, attachments)
        atomic_write_text(Path(turn["message_path"]).with_suffix(".sent.txt"), text)
        timeout = float(self.cfg.get(f"{provider}.turn_timeout_seconds", 3600))
        with self.fenced():  # durable "SENT" before the bytes leave: serialized with snapshot/submit/docs_apply
            cur_turn = self.store.q1("SELECT status FROM turns WHERE turn_id=?", (turn["turn_id"],))
            if not cur_turn or cur_turn["status"] != "QUEUED":
                return "DONE", {"skipped": cur_turn["status"] if cur_turn else "missing"}, None
            if self.stop_event.is_set() or self.lost or self.store.q1(
                    "SELECT 1 FROM commands WHERE kind='controller_stop' AND status='PENDING' LIMIT 1"):
                self.stop_event.set()
                return self._reject_in_tx(turn, "CONTROLLER_STOPPING", "controller is stopping; refusing new inference")
            if _config_file_sig(self.state_root) != cfg_sig_checked:
                cfg_err_now = self._reload_effective_config()
                if cfg_err_now:
                    return self._reject_in_tx(turn, "CONFIG_INVALID", cfg_err_now)
                return "DEFER", None, None
            cur_task = self.store.task(task["task_id"])
            cur_proj = self.store.q1("SELECT active FROM projects WHERE project_id=?", (cur_task["project_id"],))
            if not cur_proj or not cur_proj["active"]:
                return self._reject_in_tx(turn, "PROJECT_INACTIVE", "project became inactive before delivery")
            cur_owner_err = self._thin_waiter_problem(turn) if is_thin else self._owner_problem()
            if cur_owner_err:
                return self._reject_in_tx(turn, "OWNER_INVALID", cur_owner_err)
            if cur_task["status"] == "PAUSED":
                return "DEFER", None, None
            if cur_task["status"] in ("CANCELED", "DONE", "FAILED", "MANUAL", "BLOCKED"):
                return self._reject_in_tx(turn, "TASK_" + cur_task["status"], f"task is {cur_task['status']}")
            if role == "claude" and kind != "fix":
                has_snap_now = bool(cur_task["latest_snapshot_sha"]) or bool(
                    self.store.q1("SELECT 1 FROM snapshots WHERE task_id=? LIMIT 1", (task["task_id"],))
                )
                if has_snap_now:
                    return self._reject_in_tx(
                        turn, "ROLE_ROUTING_POLICY",
                        "a snapshot was created before delivery; Claude runs only before the first draft snapshot",
                    )
            if cur_task["status"] not in tasks.KIND_STATES[kind]:
                return self._reject_in_tx(
                    turn, "BAD_TASK_STATE",
                    f"{kind} turns are not allowed while the task is {cur_task['status']}",
                )
            if kind in tasks.SUPPORT_ROUTED_KINDS and turn["support_id"]:
                sup_err_now = self._support_problem(task["task_id"], turn["support_id"], kind)
                if sup_err_now:
                    return self._reject_in_tx(turn, sup_err_now[0], sup_err_now[1])
            cur_unk = (tasks.unreconciled_writer_unknown(self.store, task["task_id"])
                       if role in tasks.CODE_WRITER_ROLES
                       else tasks.unreconciled_unknown(self.store, task["task_id"], role))
            if cur_unk:
                return self._reject_in_tx(
                    turn, "OUTCOME_UNKNOWN_PENDING",
                    f"unresolved {cur_unk['role']} OUTCOME_UNKNOWN turn {cur_unk['turn_id']}; reconcile first",
                )
            if kind in ("fix", "review") or (kind == "docs" and turn["snapshot_sha"]):
                if not cur_task["latest_snapshot_sha"]:
                    return self._reject_in_tx(turn, "NO_SNAPSHOT", "no snapshot exists yet")
                if turn["snapshot_sha"] != cur_task["latest_snapshot_sha"]:
                    return self._reject_in_tx(
                        turn, "STALE_SHA",
                        f"{turn['snapshot_sha']} is not the latest snapshot {cur_task['latest_snapshot_sha']}",
                    )
            if w.exited.is_set() or not w.alive():
                return self._reject_in_tx(turn, "FAIL_START", f"worker {w.worker_id} exited before turn delivery")
            if w.stopping or w.busy():
                return "DEFER", None, None
            context = turn_context(turn) if is_thin else None
            if is_thin and context.get("append_to"):
                context["delivery"] = "next_turn"
            if role in tasks.CODE_WRITER_ROLES:
                conflict = tasks.workspace_writer_conflict(
                    self.store, cur_task, exclude_turn_id=turn["turn_id"],
                    statuses=("SENT",), exclude_worker_id=w.worker_id)
                if conflict and conflict["conflict"] == "OUTCOME_UNKNOWN_PENDING":
                    return self._reject_in_tx(turn, "OUTCOME_UNKNOWN_PENDING",
                                              f"workspace turn {conflict['turn_id']} needs reconciliation")
                if conflict:
                    return "DEFER", None, None
            if is_thin and role in tasks.CODE_WRITER_ROLES:
                # Baseline of the user's already-dirty workspace: only this turn's delta is attributed.
                context["baseline"] = thin.capture_baseline(
                    cur_task["worktree"], tasks.writer_policy(self.cfg, role)["deny"])
                tasks.record_shared_manifest(self.ctx, task["task_id"])
            elif role in tasks.CODE_WRITER_ROLES:
                if tasks.active_writer_turn(self.store, task["task_id"], exclude_turn_id=turn["turn_id"],
                                            statuses=("SENT",)):
                    return "DEFER", None, None
                other_w = self.store.q1(
                    "SELECT worker_id FROM workers WHERE task_id=? AND role IN ('claude','gemini-fix') "
                    "AND state IN ('BUSY','STOPPING') AND worker_id!=? LIMIT 1",
                    (task["task_id"], w.worker_id),
                )
                if other_w:
                    return "DEFER", None, None
                try:
                    tasks.validate_writer_worktree(
                        cur_task, role, expected_sha=tasks.writer_expected_head(cur_task, turn),
                        require_clean=(kind == "fix"),
                    )
                except AutoDispatchError as exc:
                    return self._reject_in_tx(turn, exc.code, f"{exc.code}: {exc.message}")
                tasks.record_shared_manifest(self.ctx, task["task_id"])
                if cur_task["status"] in ("QUEUED", "FIX_PENDING", "WAITING_SUPPORT"):
                    self.store.set_task_status(task["task_id"], "RUNNING")
            sent = {"status": "SENT", "sent_at": now(), "worker_id": w.worker_id, "session_pk": sess["session_pk"]}
            if is_thin:
                sent["context_json"] = canonical_json(context)
            elif role == "gemini":  # docs/organize source checkout, checked again at docs export
                sent["context_json"] = canonical_json({"source_sha": sha})
            self.store.update("turns", {"turn_id": turn["turn_id"]}, sent)
            self.store.ex("UPDATE workers SET state='BUSY' WHERE worker_id=? AND state!='DEAD'", (w.worker_id,))
            self.store.notice(task["task_id"], "turn_sent", turn["turn_id"], worker_id=w.worker_id, pid=w.pid,
                              session_id=w.session_id, role=role, turn_kind=kind)
        try:
            w.send(text, turn["turn_id"], timeout=timeout, msg_uuid=turn["msg_uuid"])
        except (WorkerBusy, WorkerDead) as exc:
            with self.fenced():
                self.store.update("turns", {"turn_id": turn["turn_id"]}, {
                    "status": "FAILED", "gate": "FAIL_WRITE", "error": str(exc), "finished_at": now()})
                if not w.busy() and not w.exited.is_set():
                    self.store.ex(
                        "UPDATE workers SET state=? WHERE worker_id=? AND state!='DEAD'",
                        ("IDLE" if w.alive() and not w.stopping else "STOPPING", w.worker_id),
                    )
                if kind == "fix":
                    self._restore_fix_pending_on_failure(task["task_id"], "FAIL_WRITE")
                self.store.notice(task["task_id"], "turn_finished", turn["turn_id"], status="FAILED",
                                  gate="FAIL_WRITE", error=str(exc), role=role, turn_kind=kind)
        return "DONE", {"sent": turn["turn_id"], "worker_id": w.worker_id, "pid": w.pid}, None

    def _append_code_message(self, turn: dict, task: dict, w: PersistentWorker, config_sig) -> tuple:
        """Deliver an additional input to one existing writer, never start a concurrent author.

        Each input retains its own waiter and durable row. Only the worker's native
        result coverage can finish it; a successful pipe write/ack is not completion.
        A result that wins before the write leaves this request QUEUED for the next
        normal turn. No possibly delivered message is ever resent.
        """
        reason = preflight.require_ok(self.store, self.cfg, "claude", None)
        if reason:
            return self._reject(turn, "PREFLIGHT", reason)
        pf = preflight.latest(self.store, "claude", None, self.cfg.get("preflight.max_age_hours", 24))
        plan = self._worker_plan(task, "claude", task["worktree"])
        if self._worker_stale(w, task, "claude", task["worktree"], plan,
                              preflight.qualification_evidence(pf)):
            return _defer("active work finishes before the changed config or preflight applies")
        text = prompts.thin_claude_turn(task, Path(turn["message_path"]).read_bytes().decode("utf-8"), False)
        atomic_write_text(Path(turn["message_path"]).with_suffix(".sent.txt"), text)
        with self.fenced():
            fresh = self.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn["turn_id"],))
            if not fresh or fresh["status"] != "QUEUED":
                return "DONE", {"skipped": fresh["status"] if fresh else "missing"}, None
            if _config_file_sig(self.state_root) != config_sig:
                return "DEFER", None, None
            current_task = self.store.task(task["task_id"])
            if current_task["status"] not in tasks.KIND_STATES["code"]:
                return self._reject_in_tx(turn, "BAD_TASK_STATE", "task no longer accepts code additions")
            project = self.store.q1("SELECT active FROM projects WHERE project_id=?", (task["project_id"],))
            if not project or not project["active"] or self.stop_event.is_set():
                return self._reject_in_tx(turn, "PROJECT_INACTIVE", "project or controller stopped before delivery")
            if self.store.q1("SELECT 1 FROM commands WHERE kind='controller_stop' AND status='PENDING' LIMIT 1"):
                return "DEFER", None, None
            if self._thin_waiter_problem(fresh):
                return self._reject_in_tx(turn, "OWNER_INVALID", "addition caller exited before delivery")
            h = w.current
            root = self.store.q1("SELECT * FROM turns WHERE turn_id=?", (h.turn_id,)) if h else None
            if (not root or root["status"] != "SENT" or root["task_id"] != task["task_id"]
                    or root["role"] != "claude" or root["kind"] != "code" or w.stopping):
                return "DEFER", None, None
            if self._thin_waiter_problem(root):
                return self._reject_in_tx(turn, "OWNER_INVALID", "original caller exited before delivery")
            conflict = tasks.workspace_writer_conflict(self.store, current_task,
                                                       exclude_worker_id=w.worker_id)
            if conflict and (conflict["conflict"] == "OUTCOME_UNKNOWN_PENDING"
                             or conflict["task_id"] != task["task_id"] or conflict["role"] != "claude"):
                return self._reject_in_tx(turn, conflict["conflict"], "workspace ownership changed before delivery")
            context = turn_context(fresh)
            context.update(joined_to=root["turn_id"], delivery="streaming_input")
            self.store.update("turns", {"turn_id": turn["turn_id"]}, {
                "status": "SENT", "sent_at": now(), "worker_id": w.worker_id,
                "session_pk": root["session_pk"], "context_json": canonical_json(context)})
        # Never hold the Store lock across pipe I/O: stdout callbacks must keep
        # draining even while a large input waits for pipe capacity.
        try:
            w.append_message(text, root["turn_id"], turn["msg_uuid"])
        except WorkerBusy:
            with self.fenced():
                # append guarantees it has not written any bytes when it raises.
                self.store.update("turns", {"turn_id": turn["turn_id"]}, {
                    "status": "QUEUED", "sent_at": None, "worker_id": None, "session_pk": None,
                    "context_json": fresh["context_json"]})
            return "DEFER", None, None
        except WorkerDead as exc:
            return self._reject(turn, "FAIL_WRITE", str(exc))
        with self.fenced():
            self.store.notice(task["task_id"], "turn_sent", turn["turn_id"], worker_id=w.worker_id,
                              role="claude", turn_kind="code", joined_to=root["turn_id"],
                              delivery="streaming_input")
        return "DONE", {"sent": turn["turn_id"], "joined_to": root["turn_id"],
                        "worker_id": w.worker_id, "delivery": "streaming_input"}, None

    def _turn_cwd(self, task: dict, turn: dict) -> tuple[str, str | None]:
        role, kind = turn["role"], turn["kind"]
        if tasks.is_thin(task):  # the user's own project workspace (read-only for Gemini)
            if (role == "gemini" and kind == "record") or (role == "gemini-research" and kind == "research"):
                context_only = turn_context(turn).get("record_context_only") is True
                thin.validate_record_mode(self.ctx, task, context_only, role=role, exclude_turn_id=turn["turn_id"])
                if context_only:
                    from .record_context import reader_directory
                    rname = "research-reader" if role == "gemini-research" else "record-reader"
                    return reader_directory(self.ctx, task, create=True, name=rname), None
            if not Path(task["worktree"]).is_dir():
                raise AutoDispatchError("WORKTREE_MISSING", f"project workspace {task['worktree']} does not exist")
            return task["worktree"], None
        if role == "claude" and kind != "fix":
            tasks.validate_writer_worktree(task, role, expected_sha=task["base_sha"], require_clean=False)
            return task["worktree"], None
        if role in tasks.CODE_WRITER_ROLES and kind == "fix":
            sha = turn["snapshot_sha"]
            if not sha:
                raise AutoDispatchError("SHA_REQUIRED", "fix turn is missing target snapshot_sha")
            if not task["latest_snapshot_sha"]:
                raise AutoDispatchError("NO_SNAPSHOT", "no snapshot exists yet")
            if sha != task["latest_snapshot_sha"]:
                raise AutoDispatchError("STALE_SHA", f"{sha} is not the latest snapshot {task['latest_snapshot_sha']}",
                                        latest=task["latest_snapshot_sha"])
            tasks.validate_writer_worktree(task, role, expected_sha=sha, require_clean=True)
            return task["worktree"], sha
        if role == "gemini-research":
            d = self.ctx.task_dir(task["task_id"]) / "research"
            d.mkdir(parents=True, exist_ok=True)
            return str(d), None
        # Gemini prose (organize/docs): own read-only checkout, never the Codex review
        # checkout or the writer worktree, so it can overlap Claude coding.
        sha = turn["snapshot_sha"] or task["latest_snapshot_sha"] or task["base_sha"]
        return tasks.prose_checkout(self.ctx, task, sha), sha

    def _worker(self, task_id: str, role: str) -> PersistentWorker | None:
        with self.lock:
            wid = self.by_key.get((task_id, role))
            return self.workers.get(wid) if wid else None

    def _stop_async(self, w: PersistentWorker, why: str) -> None:
        def run():
            try:
                w.stop(float(self.cfg.get("workers.stop_grace_seconds", 15)))
            except Exception:
                self.log("stop error:\n" + traceback.format_exc())
        # Keep STOPPING ownership in by_key and sessions.owner_worker_id until _record_exit runs.
        with w.lock:
            w.stopping = True
        try:
            with self.fenced():
                self.store.ex("UPDATE workers SET state='STOPPING' WHERE worker_id=? AND state!='DEAD'",
                              (w.worker_id,))
                self.store.notice(w.task_id, "worker_stopping", worker_id=w.worker_id, reason=why)
        except LostLease:
            self.lost = True
        threading.Thread(target=run, name=f"stop-{w.worker_id}", daemon=True).start()

    # ------------------------------------------------------------------ workers
    def start_worker(self, task: dict, role: str, cwd: str, *,
                     preflight_run_id: str | None = None,
                     preflight_evidence: str | None = None,
                     structured: bool = False) -> PersistentWorker:
        provider = tasks.ROLES[role]
        existing = self._worker(task["task_id"], role)
        if existing is not None:
            raise AutoDispatchError("WORKER_STOPPING" if existing.stopping else "WORKER_EXISTS",
                                    f"{role} worker {existing.worker_id} still owns this session")
        sess = self.store.q1("SELECT * FROM sessions WHERE task_id=? AND role=?", (task["task_id"], role))
        if sess and sess["owner_worker_id"]:
            ow = self.store.q1("SELECT worker_id, state FROM workers WHERE worker_id=?", (sess["owner_worker_id"],))
            if ow and ow["state"] != "DEAD":
                raise AutoDispatchError("WORKER_STOPPING" if ow["state"] == "STOPPING" else "WORKER_EXISTS",
                                        f"{role} worker {ow['worker_id']} ({ow['state']}) still owns this session")
        wcheck_roles = tasks.CODE_WRITER_ROLES if role in tasks.CODE_WRITER_ROLES else (role,)
        wbusy = tasks.busy_or_stopping_worker(self.store, task["task_id"], wcheck_roles)
        if wbusy:
            raise AutoDispatchError("WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "WRITER_IN_FLIGHT",
                                    f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}")
        plan = self._worker_plan(task, role, cwd, structured=structured)
        exe = plan["exe"]
        payload = plan["payload"]
        config_hash = plan["config_hash"]
        worker_id = new_id("w")
        wdir = self.state_root / "workers" / worker_id
        wdir.mkdir(parents=True, exist_ok=True)
        resume = sess["provider_session_id"] if sess and sess["provider_session_id"] else None
        if provider == "claude":
            c = plan["section"]
            settings = wdir / "settings.json"
            atomic_write_json(settings, payload)
            mcp = wdir / "mcp.json"
            thin_task = tasks.is_thin(task)
            thin_mcp_servers = dict(c.get("delegate_mcp_servers") or {}) if thin_task else {}
            allowed_mcp_servers = sorted(thin_mcp_servers)
            # Thin sessions keep --strict-mcp-config and load only explicitly allowlisted
            # delegate_mcp_servers (empty by default); audited tasks expose only nexus MCP.
            atomic_write_json(mcp, {"mcpServers": thin_mcp_servers if thin_task else {claude_adapter.MCP_SERVER_NAME: {
                "type": "stdio", "command": sys.executable,
                "args": ["-X", "utf8", RUN_PY, "--state-root", str(self.state_root), "mcp-serve",
                         "--task", task["task_id"], "--role", role]}}})
            new_sid = None if resume else new_uuid()
            extra_allowed = ([f"mcp__{name}__*" for name in allowed_mcp_servers]
                             if thin_task else claude_adapter.mcp_tool_names())
            spec = LaunchSpec(exe=exe, cwd=cwd, model=plan["model"], effort=plan["effort"],
                              resume_session_id=resume, new_session_id=new_sid,
                              settings_path=str(settings), mcp_config_path=str(mcp),
                              append_system_prompt=prompts.THIN_CLAUDE_SYSTEM if thin_task else prompts.CLAUDE_SYSTEM,
                              add_dirs=[task["shared_dir"]],
                              tools=list(c["tools"]),
                              allowed_tools=list(c["tools"]) + extra_allowed,
                              allowed_mcp_servers=allowed_mcp_servers,
                              permission_mode=c["permission_mode"], restricted=bool(c["restricted"]))
        else:
            a = plan["section"]
            settings = wdir / "settings.json"
            atomic_write_json(settings, payload)
            new_sid = None
            spec = LaunchSpec(exe=exe, cwd=cwd, model=plan["model"], effort=plan["effort"],
                              resume_session_id=resume, settings_path=str(settings),
                              mode=plan["mode"], sandbox=bool(a.get("sandbox_flag")),
                              json_schema_path=plan["json_schema_path"],
                              stream_args=list(a["stream_args"]), add_dirs=list(plan["add_dirs"]))
        worker_env = preflight.scrubbed_env(provider)
        if provider == "claude":
            # Pin native subagents in this child only. WebSearch keeps Claude Code's own
            # background model, so drop an inherited override of it; the result gate
            # accepts only usage matched to real search calls (claude.SearchLedger).
            worker_env["CLAUDE_CODE_SUBAGENT_MODEL"] = plan["model"]
            worker_env["CLAUDE_CODE_SUBAGENT_MODEL_FORCE"] = "1"
            worker_env.pop("ANTHROPIC_DEFAULT_HAIKU_MODEL", None)
            worker_env.pop("ANTHROPIC_SMALL_FAST_MODEL", None)
        w = PersistentWorker(worker_id, provider, spec, self.state_root / "logs", env=worker_env,
                             malformed_limit=int(self.cfg.get("workers.malformed_line_limit", 200)),
                             on_event=self._on_event, on_turn_done=self._on_turn_done, on_exit=self._on_exit,
                             on_ack=self._on_ack)
        if any(arg.startswith("--dangerously") or arg.startswith("--allow-dangerously") for arg in w.argv):
            raise AutoDispatchError("FORBIDDEN_ARG", "forbidden --dangerously flag in worker argv")
        w.task_id = task["task_id"]
        w.role = role
        w.config_hash = config_hash
        w.exe_fingerprint = plan["exe_fingerprint"]
        if preflight_run_id is None or preflight_evidence is None:
            pf_profile = task["profile"] if provider == "agy" else None
            pf_row = preflight.latest(self.store, provider, pf_profile, self.cfg.get("preflight.max_age_hours", 24))
            if preflight_run_id is None:
                preflight_run_id = pf_row["run_id"] if pf_row else None
            if preflight_evidence is None:
                preflight_evidence = preflight.qualification_evidence(pf_row)
        w.preflight_run_id = preflight_run_id  # informational only; staleness uses the evidence digest
        w.preflight_evidence = preflight_evidence
        reg_done = threading.Event()
        with self.lock:
            self._starting[worker_id] = reg_done
            self.workers[worker_id] = w
            self.by_key[(task["task_id"], role)] = worker_id
        try:
            w.start()
        except BaseException:
            with self.lock:
                self.workers.pop(worker_id, None)
                if self.by_key.get((task["task_id"], role)) == worker_id:
                    del self.by_key[(task["task_id"], role)]
                self._starting.pop(worker_id, None)
            reg_done.set()
            raise
        start_mode = "resume" if resume else "new"
        exited_early = False
        try:
            with self.fenced():
                exited_early = w.exited.is_set()
                state = "DEAD" if exited_early else "IDLE"
                owner_wid = None if exited_early else worker_id
                self.store.insert("workers", {
                    "worker_id": worker_id, "task_id": task["task_id"], "role": role, "provider": provider,
                    "pid": w.pid, "proc_identity": w.identity, "state": state, "cwd": cwd, "model": spec.model,
                    "effort": spec.effort, "session_id": w.session_id or resume or new_sid,
                    "start_mode": start_mode, "argv_json": canonical_json(_safe_argv(w.argv)),
                    "config_hash": config_hash, "controller_epoch": self.epoch, "started_at": now(),
                    "stopped_at": now() if exited_early else None,
                    "exit_code": w.exit_code if exited_early else None,
                    "error": "exited immediately on startup" if exited_early else None})
                if sess:
                    self.store.update("sessions", {"session_pk": sess["session_pk"]}, {
                        "owner_worker_id": owner_wid, "cwd": cwd, "config_hash": config_hash, "status": "ACTIVE",
                        "starts": sess["starts"] + 1, "resumes": sess["resumes"] + (1 if resume else 0),
                        "updated_at": now()})
                else:
                    self.store.insert("sessions", {
                        "project_id": task["project_id"], "task_id": task["task_id"], "role": role,
                        "provider": provider, "provider_session_id": new_sid, "model_id": spec.model,
                        "effort": spec.effort, "cwd": cwd, "config_hash": config_hash, "owner_worker_id": owner_wid,
                        "status": "ACTIVE", "starts": 1, "resumes": 0, "created_at": now(), "updated_at": now()})
                self.store.notice(task["task_id"], "worker_started", worker_id=worker_id, role=role, pid=w.pid,
                                  start_mode=start_mode, session_id=resume or new_sid, cwd=cwd, model=spec.model,
                                  effort=spec.effort)
                if exited_early:
                    w._exit_recorded = True
                    self.store.notice(task["task_id"], "worker_exited", worker_id=worker_id,
                                      exit_code=w.exit_code, expected=False, evidence=w.protocol_evidence())
        except BaseException:
            w._exit_recorded = True
            with self.lock:
                self.workers.pop(worker_id, None)
                if self.by_key.get((task["task_id"], role)) == worker_id:
                    del self.by_key[(task["task_id"], role)]
                self._starting.pop(worker_id, None)
            reg_done.set()
            w.cancel("failed to persist worker start")
            raise
        if exited_early:
            with self.lock:
                self.workers.pop(worker_id, None)
                if self.by_key.get((task["task_id"], role)) == worker_id:
                    del self.by_key[(task["task_id"], role)]
                self._starting.pop(worker_id, None)
            reg_done.set()
            self.log(f"worker {worker_id} exited immediately on startup code={w.exit_code}")
            raise WorkerDead(f"worker {worker_id} exited immediately on startup (code={w.exit_code})")
        with self.lock:
            self._starting.pop(worker_id, None)
        reg_done.set()
        self.log(f"started {provider} worker {worker_id} pid={w.pid} role={role} mode={start_mode} cwd={cwd}")
        return w

    def check_timeouts(self) -> None:
        with self.lock:
            ws = list(self.workers.values())
        for w in ws:
            w.check_timeout()

    def idle_shutdown(self) -> None:
        limit = float(self.cfg.get("workers.idle_shutdown_seconds", 1800))
        with self.lock:
            ws = list(self.workers.values())
        for w in ws:
            if w.busy() or w.stopping or not w.alive():
                continue
            last = max(w.last_event_at or 0, w.started_at or 0)
            if time.time() - last > limit:
                self._stop_async(w, f"idle for more than {int(limit)}s (local resource policy, no model call)")

    # ---------------------------------------------------------------- callbacks
    def _guard(self, fn, *a):
        try:
            fn(*a)
        except LostLease:
            self.lost = True
            self.stop_event.set()
        except Exception:
            self.log("callback error:\n" + traceback.format_exc())

    def _on_event(self, w: PersistentWorker, ev, seq: int, duplicate: bool) -> None:
        self._guard(self._record_event, w, ev, seq, duplicate)

    def _record_event(self, w: PersistentWorker, ev, seq: int, duplicate: bool) -> None:
        self._wait_registered(w.worker_id)
        if getattr(w, "_exit_recorded", False):
            return
        notable = duplicate or ev.kind in NOTABLE_EVENTS or ev.is_init or ev.malformed or \
            ev.kind not in ("system", "assistant", "user", "stream_event")
        h = w.current
        stamp = time.time()
        write_activity = stamp - self._activity_written.get(w.worker_id, 0) > 1.0
        if not notable and not write_activity and not ev.quota:
            return
        with self.fenced():
            if write_activity or notable:
                vals = {"last_event_at": stamp}
                if h is not None and h.activity:
                    vals["last_activity"] = h.activity
                if w.session_id:
                    vals["session_id"] = w.session_id
                if ev.is_init and ev.init_info:
                    vals["cli_version"] = ev.init_info.get("claude_code_version") or ev.init_info.get("version")
                self.store.update("workers", {"worker_id": w.worker_id}, vals)
                self._activity_written[w.worker_id] = stamp
                if w.session_id:
                    self.store.ex("UPDATE sessions SET provider_session_id=? WHERE task_id=? AND role=? AND "
                                  "provider_session_id IS NULL", (w.session_id, w.task_id, w.role))
            if notable:
                summary = {"kind": "duplicate" if duplicate else ev.kind, "subtype": ev.subtype}
                if ev.malformed:
                    summary["line"] = ev.error_text
                if ev.is_init:
                    summary["init"] = ev.init_info
                    summary["problems"] = w.init_problems
                if ev.error_text and not ev.malformed:
                    summary["error"] = ev.error_text
                self.store.insert("events", {
                    "worker_id": w.worker_id, "turn_id": h.turn_id if h else None, "seq": seq,
                    "provider_uuid": None if duplicate else ev.uuid, "kind": "duplicate" if duplicate else ev.kind,
                    "subtype": ev.subtype, "received_at": stamp, "summary": canonical_json(summary)}, or_ignore=True)
            for q in ev.quota:
                key = f"{ev.uuid or (w.worker_id + ':' + str(seq))}:{q.window}"
                self.store.insert("quota_snapshots", {
                    "provider": q.provider, "source": q.source, "window": q.window, "status": q.status,
                    "utilization": q.utilization, "resets_at": q.resets_at, "overage_status": q.overage_status,
                    "is_using_overage": None if q.is_using_overage is None else int(q.is_using_overage),
                    "session_id": w.session_id, "raw_json": canonical_json(q.raw), "source_key": key,
                    "observed_at": stamp}, or_ignore=True)
            if ev.quota_rejected or any(q.is_using_overage for q in ev.quota):
                self.store.notice(w.task_id, "quota_warning", h.turn_id if h else None,
                                  quota=[q.to_dict() for q in ev.quota])

    def _on_ack(self, w: PersistentWorker, handle) -> None:
        self._guard(self._record_ack, w, handle)

    def _record_ack(self, w: PersistentWorker, handle) -> None:
        self._wait_registered(w.worker_id)
        with self.fenced():
            acked_uuids = getattr(handle, "acknowledged_uuids", {handle.msg_uuid})
            for row in self.store.q("SELECT turn_id,msg_uuid FROM turns WHERE worker_id=? AND status='SENT'",
                                    (w.worker_id,)):
                if row["msg_uuid"] in acked_uuids:
                    self.store.update("turns", {"turn_id": row["turn_id"]}, {"acked": 1})
            self.store.notice(w.task_id, "turn_acked", handle.turn_id, worker_id=w.worker_id, role=w.role)

    def _on_turn_done(self, w: PersistentWorker, handle, outcome) -> None:
        self._guard(self._finish_turn, w, handle, outcome)

    def _finish_turn(self, w: PersistentWorker, handle, outcome) -> None:
        self._wait_registered(w.worker_id)
        turn = self.store.q1("SELECT * FROM turns WHERE turn_id=?", (handle.turn_id,))
        if turn is None:
            return
        task = self.store.task(turn["task_id"])
        tdir = self.ctx.task_dir(task["task_id"]) / "turns"
        text = outcome.result.text if outcome.result else None
        if text is not None:
            atomic_write_text(tdir / f"{turn['turn_id']}.result.txt", text)
        extra = self._post_process(turn, task, outcome, text)
        result = {"turn_id": turn["turn_id"], "role": turn["role"], "kind": turn["kind"], "worker_id": w.worker_id,
                  "pid": w.pid, "session_id": w.session_id, "cwd": w.spec.cwd, "model": w.spec.model,
                  "effort": w.spec.effort, "outcome": outcome.to_dict(), "post": extra,
                  "result_text_path": str(tdir / f"{turn['turn_id']}.result.txt") if text is not None else None}
        result_path = tdir / f"{turn['turn_id']}.result.json"
        atomic_write_json(result_path, result)
        acked = 1 if (outcome.acked or turn["acked"]) else 0
        with self.fenced():
            fields = {"status": outcome.status, "gate": outcome.gate, "finished_at": now(), "acked": acked,
                      "result_path": str(result_path), "error": outcome.error}
            if text is not None and turn["kind"] == "record" and tasks.is_thin(task):
                # Pin the received bytes, even if the first preview is rejected.
                context = turn_context(turn)
                context["provider_text_sha256"] = sha256_text(text)
                fields["context_json"] = canonical_json(context)
            self.store.update("turns", {"turn_id": turn["turn_id"]}, fields)
            # Joined input rows share one result/evidence record. Account native
            # result usage once on the root, never once per accepted message.
            messages = set(getattr(handle, "message_uuids", [handle.msg_uuid]))
            for child in self.store.q("SELECT * FROM turns WHERE worker_id=? AND status='SENT' AND turn_id!=?",
                                      (w.worker_id, turn["turn_id"])):
                context = turn_context(child)
                if child["msg_uuid"] in messages and context.get("joined_to") == turn["turn_id"]:
                    child_acked = child["msg_uuid"] in getattr(handle, "acknowledged_uuids", set())
                    started = handle.command_started_at.get(child["msg_uuid"])
                    if started is not None:
                        context["provider_started_at"] = started
                    self.store.update("turns", {"turn_id": child["turn_id"]}, {
                        "status": outcome.status, "gate": outcome.gate, "finished_at": now(),
                        "acked": int(child_acked or child["acked"]), "result_path": str(result_path),
                        "context_json": canonical_json(context), "error": outcome.error})
                    self.store.notice(task["task_id"], "turn_finished", child["turn_id"],
                                      status=outcome.status, gate=outcome.gate, role=child["role"],
                                      turn_kind=child["kind"], joined_to=turn["turn_id"])
            for index, u in enumerate(outcome.usage):
                self.store.insert("usage_events", {
                    "provider": u.provider, "model": u.model, "session_id": w.session_id, "turn_id": turn["turn_id"],
                    "worker_id": w.worker_id, "metric_scope": u.scope,
                    "source_key": f"{turn['turn_id']}:{u.scope}:{index}", "raw_json": canonical_json(u.raw),
                    "normalized_json": canonical_json(u.normalized), "notes": canonical_json(u.notes),
                    "measured_at": now()}, or_ignore=True)
            self.store.ex("UPDATE sessions SET last_turn_id=?, provider_session_id=COALESCE(provider_session_id, ?), "
                          "updated_at=? WHERE task_id=? AND role=?",
                          (turn["turn_id"], w.session_id, now(), task["task_id"], turn["role"]))
            if not w.exited.is_set():
                self.store.ex(
                    "UPDATE workers SET state=? WHERE worker_id=? AND state!='DEAD'",
                    ("IDLE" if w.alive() and not w.stopping else "STOPPING", w.worker_id),
                )
            cur = self.store.task(task["task_id"])["status"]
            is_fix = turn["role"] in tasks.CODE_WRITER_ROLES and turn["kind"] == "fix"
            if outcome.gate == "FAIL_QUOTA":
                if is_fix:
                    if cur == "RUNNING":
                        self.store.set_task_status(
                            task["task_id"], "FIX_PENDING",
                            reason=f"{turn['role']} fix hit provider quota; resume to retry explicitly",
                        )
                        self.store.set_task_status(
                            task["task_id"], "PAUSED",
                            reason=QUOTA_PAUSE_REASON, remember_prev=True,
                        )
                    elif cur == "PAUSED":
                        self._patch_paused_running_to_fix_pending(task["task_id"])
                    elif cur not in ("MANUAL", "CANCELED", "DONE", "FAILED"):
                        self.store.set_task_status(
                            task["task_id"], "PAUSED",
                            reason=QUOTA_PAUSE_REASON, remember_prev=True,
                        )
                elif cur not in ("PAUSED", "MANUAL", "CANCELED", "DONE", "FAILED"):
                    self.store.set_task_status(task["task_id"], "PAUSED", reason=QUOTA_PAUSE_REASON,
                                               remember_prev=True)
            elif outcome.gate in ("FAIL_INIT", "FAIL_MODEL") and cur not in (
                    "BLOCKED", "PAUSED", "MANUAL", "CANCELED", "DONE", "FAILED"):
                self.store.set_task_status(task["task_id"], "BLOCKED", reason=outcome.error, remember_prev=True)
            elif is_fix and outcome.status == "FAILED":
                self._restore_fix_pending_on_failure(task["task_id"], outcome.gate)
            elif (is_fix and outcome.status == "COMPLETED"
                  and extra.get("attributed") and extra.get("changed_files") == 0 and cur == "RUNNING"):
                self.store.set_task_status(
                    task["task_id"], "REVIEW_TEST",
                    reason=f"{turn['role']} fix completed with no file changes; re-review/verify or decide fix",
                )
            targets = review.scope(extra) if turn["kind"] == "code" and tasks.is_thin(task) else []
            self.store.notice(task["task_id"], "turn_finished", turn["turn_id"], status=outcome.status,
                              **({"review_targets": targets} if targets else {}),
                              gate=outcome.gate, error=clip(outcome.error, 300), role=turn["role"],
                              turn_kind=turn["kind"],
                              denials=len(outcome.result.permission_denials) if outcome.result else 0,
                              acked=bool(acked), **{k: v for k, v in extra.items() if k in (
                                  "writer_role", "attributed", "changed_files", "policy_violations",
                                  "shared_dir_changes", "review_id", "verdict", "valid", "support_status",
                                  "image_report")})

    def _post_process(self, turn: dict, task: dict, outcome, text: str | None) -> dict:
        """Role-specific bookkeeping. Model text is parsed as data only, never executed."""
        role, kind = turn["role"], turn["kind"]
        out: dict = {}
        try:
            if role in tasks.CODE_WRITER_ROLES and tasks.is_thin(task):
                out.update(self._thin_writer_report(turn, task))
            elif role in tasks.CODE_WRITER_ROLES and Path(task["worktree"]).exists():
                chk = tasks.check_writer_outputs(self.ctx, task, role,
                                                 expected_head=tasks.writer_expected_head(task, turn))
                attributed = False
                with self.fenced():
                    if outcome.status == "COMPLETED" and chk["ok"]:
                        self.store.update("tasks", {"task_id": task["task_id"]},
                                          {"attributed_fingerprint": gitops.worktree_fingerprint(task["worktree"]),
                                           "updated_at": now()})
                        attributed = True
                    if not chk["ok"]:
                        self.store.insert("violations", {
                            "violation_id": new_id("vio"), "task_id": task["task_id"], "turn_id": turn["turn_id"],
                            "kind": "writer_policy_violation",
                            "detail_json": canonical_json({
                                "role": role,
                                "violations": chk["violations"][:50],
                                "shared_dir_changes": chk["shared_dir_changes"][:50],
                                "review_checkout_changes": chk["review_checkout_changes"][:50],
                                "case_collisions": chk["case_collisions"][:20],
                            }),
                            "resolved": 0, "created_at": now()})
                        self.store.notice(task["task_id"], "policy_violation", turn["turn_id"], role=role,
                                          violations=chk["violations"][:50],
                                          shared_dir_changes=chk["shared_dir_changes"][:50],
                                          review_checkout_changes=chk["review_checkout_changes"][:50],
                                          case_collisions=chk["case_collisions"][:20])
                out.update(
                    writer_role=role,
                    attributed=attributed,
                    changed_files=len(chk["changed"]),
                    policy_violations=len(chk["violations"]),
                    violations=chk["violations"][:20],
                    shared_dir_changes=chk["shared_dir_changes"][:20],
                    review_checkout_changes=chk["review_checkout_changes"][:20],
                    case_collisions=chk["case_collisions"][:10],
                )
                if role == "claude":
                    sr = self.store.q1("SELECT valid FROM structured_results WHERE turn_id=?", (turn["turn_id"],))
                    out["structured_result"] = None if sr is None else bool(sr["valid"])
            elif role == "gemini" and kind == "review":
                out.update(self._record_review(turn, task, outcome, text))
            elif role == "gemini" and kind == "organize" and outcome.status == "COMPLETED" and text:
                atomic_write_text(Path(task["shared_dir"]) / "organized.md", text)
                out["organized_path"] = str(Path(task["shared_dir"]) / "organized.md")
            elif role == "gemini" and kind == "docs" and outcome.status == "COMPLETED":
                obj = extract_json_object(text)
                errors = check("docs_export", obj) if obj is not None else ["no JSON object found"]
                if not errors:
                    atomic_write_json(self.ctx.task_dir(task["task_id"]) / "docs" / f"{turn['turn_id']}.json", obj)
                out.update(valid=not errors, errors=errors[:20])
            elif role == "gemini-research" and kind == "image" and turn["support_id"]:
                out.update(self._record_image_report(turn, task, outcome, text))
            elif role == "gemini-research" and turn["support_id"]:
                if outcome.status == "COMPLETED":
                    obj = extract_json_object(text)
                    support.fulfill(self.store, turn["support_id"],
                                    obj if isinstance(obj, dict) else {"text": text or ""}, [], by="agy-research")
                    out["support_status"] = "FULFILLED"
                else:
                    support.block(self.store, turn["support_id"], f"research turn {outcome.gate}: {outcome.error}")
                    out["support_status"] = "BLOCKED"
        except LostLease:
            raise
        except Exception as exc:
            self.log("post-process error:\n" + traceback.format_exc())
            out["post_process_error"] = repr(exc)
        return out

    def _thin_writer_report(self, turn: dict, task: dict) -> dict:
        """Attribute only this turn's delta against its pre-turn baseline; report, never repair."""
        if not Path(task["worktree"]).is_dir():
            return {"writer_role": turn["role"], "post_process_error": "project workspace is missing"}
        chk = thin.check_turn_delta(self.ctx, task, turn_context(turn).get("baseline"), turn["role"],
                                    review=True)
        if not chk["ok"]:
            with self.fenced():
                self.store.insert("violations", {
                    "violation_id": new_id("vio"), "task_id": task["task_id"], "turn_id": turn["turn_id"],
                    "kind": "writer_policy_violation",
                    "detail_json": canonical_json({"role": turn["role"], "violations": chk["violations"][:50],
                                                   "shared_dir_changes": chk["shared_dir_changes"][:50],
                                                   "case_collisions": chk["case_collisions"][:20]}),
                    "resolved": 0, "created_at": now()})
                self.store.notice(task["task_id"], "policy_violation", turn["turn_id"], role=turn["role"],
                                  violations=chk["violations"][:50], shared_dir_changes=chk["shared_dir_changes"][:50],
                                  case_collisions=chk["case_collisions"][:20])
        return {"writer_role": turn["role"], "attributed": False, "delta_checked": True,
                **{k: True for k in ("dialog_reentry", "client_sync", "text_layout", "stored_records")
                   if chk["ok"] and chk.get(k) is True},
                **{k: chk[k] for k in ("review_ranges", "capture_refs") if chk["ok"] and chk.get(k)},
                "changed_files": len(chk["changed"]),
                "changed": chk["changed"][:200], "policy_violations": len(chk["violations"]),
                "violations": chk["violations"][:20], "shared_dir_changes": chk["shared_dir_changes"][:20],
                "case_collisions": chk["case_collisions"][:10]}

    def _record_image_report(self, turn: dict, task: dict, outcome, text: str | None) -> dict:
        """Store a native image turn's report; never fulfill from model text or a bare SUCCESS.

        A well-formed report leaves the image request ROUTED until Codex verifies the actual
        native artifact and fulfills it; a failed/denied turn or a report without artifact
        paths/provenance blocks the request.
        """
        errors: list[str] = []
        denials = list(outcome.result.permission_denials) if outcome.result else []
        clean = outcome.status == "COMPLETED" and outcome.gate == "PASS" and not denials
        obj = extract_json_object(text) if clean else None
        if outcome.status != "COMPLETED":
            errors.append(f"image turn {outcome.gate}: {clip(outcome.error, 200)}")
        elif not clean:
            # A denied tool call (e.g. the native generator) makes any reported artifact unverifiable.
            errors.append(f"image turn finished with {outcome.gate} and {len(denials)} permission denial(s); "
                          "the report is not trusted")
        elif not isinstance(obj, dict):
            errors.append("no JSON report found")
        else:
            paths = obj.get("artifact_paths")
            if obj.get("status") != "generated":
                errors.append(f"native generation not reported (status={obj.get('status')!r})")
            if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
                errors.append("artifact_paths must list the actual native artifact paths")
            if obj.get("source") != "native-agy-generation":
                errors.append("source must be 'native-agy-generation'")
            for key in ("license", "image_model"):
                if not isinstance(obj.get(key), str) or not obj[key].strip():
                    errors.append(f"{key} is required (provider terms / actual model or 'unknown')")
        report_path = self.ctx.task_dir(task["task_id"]) / "images" / f"{turn['turn_id']}.json"
        atomic_write_json(report_path, {
            "turn_id": turn["turn_id"], "support_id": turn["support_id"], "valid": not errors, "errors": errors,
            "report": obj if isinstance(obj, dict) else None, "verified": False,
            "note": "model-reported data only: Codex must inspect the native generation events and the actual "
                    "artifact, import it, then `nexus support fulfill`"})
        if errors:
            support.block(self.store, turn["support_id"],
                          clip("no verifiable native image artifact: " + "; ".join(errors), 500))
            return {"support_status": "BLOCKED", "image_report": str(report_path), "errors": errors[:10]}
        return {"support_status": "ROUTED", "image_report": str(report_path)}

    def _record_review(self, turn: dict, task: dict, outcome, text: str | None) -> dict:
        sha = turn["snapshot_sha"]
        errors: list[str] = []
        obj = extract_json_object(text) if outcome.status == "COMPLETED" else None
        if outcome.status != "COMPLETED":
            errors.append(f"review turn {outcome.gate}")
        elif obj is None:
            errors.append("no JSON object found in review output")
        else:
            errors += check("review_result", obj)
            if obj.get("snapshot_sha") != sha:
                errors.append(f"review is for {obj.get('snapshot_sha')!r}, expected {sha}")
        checkout = self.ctx.checkout_dir(task["task_id"], "review")
        modified = gitops.changed_paths(checkout) if checkout.exists() else []
        if modified:
            errors.append("reviewer modified the read-only checkout: " + ", ".join(modified[:10]))
        review_id = new_id("r")
        valid = not errors
        verdict = obj.get("verdict") if isinstance(obj, dict) else None
        rdir = Path(task["shared_dir"]) / "reviews"
        if isinstance(obj, dict):
            atomic_write_json(rdir / f"{review_id}.json", obj)
        with self.fenced():
            self.store.insert("reviews", {
                "review_id": review_id, "task_id": task["task_id"], "sha": sha, "turn_id": turn["turn_id"],
                "verdict": verdict, "valid": 1 if valid else 0, "reviewer": "gemini",
                "findings_json": canonical_json(obj.get("findings") if isinstance(obj, dict) else None),
                "errors_json": canonical_json(errors), "created_at": now()})
            if modified:
                self.store.insert("violations", {
                    "violation_id": new_id("vio"), "task_id": task["task_id"], "turn_id": turn["turn_id"],
                    "kind": "reviewer_modified_checkout",
                    "detail_json": canonical_json({"files": modified[:50]}),
                    "resolved": 0, "created_at": now()})
                self.store.notice(task["task_id"], "policy_violation", turn["turn_id"],
                                  reviewer_modified=modified[:50])
        return {"review_id": review_id, "verdict": verdict, "valid": valid, "errors": errors[:20],
                "review_path": str(rdir / f"{review_id}.json") if isinstance(obj, dict) else None}

    def _on_exit(self, w: PersistentWorker, code) -> None:
        self._guard(self._record_exit, w, code)

    def _record_exit(self, w: PersistentWorker, code) -> None:
        self._wait_registered(w.worker_id)
        if getattr(w, "_exit_recorded", False):
            return
        w._exit_recorded = True
        with self.lock:
            self.workers.pop(w.worker_id, None)
            if self.by_key.get((w.task_id, w.role)) == w.worker_id:
                del self.by_key[(w.task_id, w.role)]
        with self.fenced():
            self.store.update("workers", {"worker_id": w.worker_id}, {
                "state": "DEAD", "exit_code": code, "stopped_at": now(), "session_id": w.session_id,
                "error": None if w.stopping else "exited unexpectedly"})
            self.store.ex("UPDATE sessions SET owner_worker_id=NULL WHERE owner_worker_id=?", (w.worker_id,))
            self.store.notice(w.task_id, "worker_exited", worker_id=w.worker_id, exit_code=code,
                              expected=bool(w.stopping), evidence=w.protocol_evidence())
        self.log(f"worker {w.worker_id} exited code={code} expected={w.stopping}")


def _safe_argv(argv: list[str]) -> list[str]:
    """argv for the record: the system prompt body is replaced by its length."""
    out, skip = [], False
    for a in argv:
        if skip:
            out.append(f"<{len(a)} chars>")
            skip = False
            continue
        out.append(a)
        if a == "--append-system-prompt":
            skip = True
    return out


# ------------------------------------------------------------------ CLI side
def lease_running(lease: dict) -> bool:
    """Check the live process identity even when the lease was read with a turn."""
    return lease["state"] == "RUNNING" and same_process_alive(lease["pid"], lease["proc_identity"])


def controller_status(store) -> dict:
    lease = store.lease()
    alive = lease_running(lease)
    age = None if not lease["heartbeat_at"] else round(now() - lease["heartbeat_at"], 1)
    return {"running": bool(alive), "pid": lease["pid"], "epoch": lease["epoch"], "state": lease["state"],
            "heartbeat_age_s": age, "stale_record": lease["state"] == "RUNNING" and not alive}


def ensure_controller(state_root: Path, cfg: Config, store, wait_s: float = 20.0) -> dict:
    st = controller_status(store)
    if st["running"]:
        return st
    if not cfg.get("controller.autostart", True):
        raise AutoDispatchError("CONTROLLER_DOWN", "controller is not running; run `nexus controller start`")
    return start_background(state_root, store, wait_s)


def start_background(state_root: Path, store, wait_s: float = 20.0) -> dict:
    st = controller_status(store)
    if st["running"]:
        return st
    before = store.lease()["epoch"]
    log = Path(state_root) / "logs" / "controller.out.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    pid = spawn_detached(python_argv() + [RUN_PY, "--state-root", str(state_root), "controller", "run"],
                         cwd=str(state_root), log_path=str(log))
    deadline = time.time() + wait_s
    while time.time() < deadline:
        lease = store.lease()
        if lease["epoch"] > before and lease["state"] == "RUNNING":
            st = controller_status(store)
            st["spawned_pid"] = pid
            return st
        time.sleep(0.2)
    raise AutoDispatchError("CONTROLLER_START_FAILED", f"controller did not take the lease within {wait_s}s",
                            spawned_pid=pid, log=str(log))
