"""SQLite state: schema, transactions, controller lease fencing, task state machine.

Every mutation the controller makes on behalf of its workers runs inside
``fenced(owner, epoch)``: the transaction first re-reads the single lease row
and aborts with LostLease if another controller took over.  Epochs only grow,
so a stale controller can never overwrite a newer owner's state.
"""
from __future__ import annotations

import json
import socket
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from . import SCHEMA_VERSION
from .util import AutoDispatchError, canonical_json, iso, now

SCHEMA = r"""
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS controller_lease(
  id INTEGER PRIMARY KEY CHECK(id = 1),
  owner_id TEXT, epoch INTEGER NOT NULL DEFAULT 0, pid INTEGER, proc_identity TEXT,
  host TEXT, acquired_at REAL, heartbeat_at REAL, state TEXT NOT NULL DEFAULT 'STOPPED');
CREATE TABLE IF NOT EXISTS projects(
  project_id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, active INTEGER NOT NULL DEFAULT 0,
  profile TEXT, activated_at REAL, deactivated_at REAL);
CREATE TABLE IF NOT EXISTS tasks(
  task_id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(project_id),
  parent_id TEXT, title TEXT, status TEXT NOT NULL, prev_status TEXT, control_stack TEXT NOT NULL DEFAULT '[]',
  snapshot_intent TEXT, profile TEXT NOT NULL,
  request_hash TEXT NOT NULL, raw_request_path TEXT NOT NULL, base_sha TEXT NOT NULL,
  base_ref TEXT, branch TEXT NOT NULL, worktree TEXT NOT NULL, shared_dir TEXT NOT NULL,
  dirty_policy TEXT NOT NULL, dirty_fingerprint TEXT, latest_snapshot_sha TEXT,
  attributed_fingerprint TEXT, rounds_used INTEGER NOT NULL DEFAULT 0,
  max_rounds INTEGER NOT NULL, error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  mode TEXT NOT NULL DEFAULT 'audited');
CREATE TABLE IF NOT EXISTS idempotency(
  scope TEXT NOT NULL, key TEXT NOT NULL, ref TEXT NOT NULL, created_at REAL NOT NULL,
  PRIMARY KEY(scope, key));
CREATE TABLE IF NOT EXISTS workers(
  worker_id TEXT PRIMARY KEY, task_id TEXT, role TEXT NOT NULL, provider TEXT NOT NULL,
  pid INTEGER, proc_identity TEXT, state TEXT NOT NULL, cwd TEXT NOT NULL, model TEXT,
  effort TEXT, session_id TEXT, start_mode TEXT, argv_json TEXT, config_hash TEXT,
  controller_epoch INTEGER, started_at REAL, last_event_at REAL, last_activity TEXT,
  stopped_at REAL, exit_code INTEGER, error TEXT, cli_version TEXT);
CREATE TABLE IF NOT EXISTS sessions(
  session_pk INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT, task_id TEXT NOT NULL,
  role TEXT NOT NULL, provider TEXT NOT NULL, provider_session_id TEXT, model_id TEXT,
  effort TEXT, cwd TEXT NOT NULL, config_hash TEXT, last_turn_id TEXT, owner_worker_id TEXT,
  status TEXT NOT NULL DEFAULT 'ACTIVE', starts INTEGER NOT NULL DEFAULT 0,
  resumes INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(task_id, role), UNIQUE(provider, provider_session_id));
CREATE TABLE IF NOT EXISTS turns(
  turn_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL,
  session_pk INTEGER, worker_id TEXT, idempotency_key TEXT NOT NULL, request_hash TEXT NOT NULL,
  input_delta_hash TEXT, message_path TEXT NOT NULL, msg_uuid TEXT NOT NULL, snapshot_sha TEXT,
  support_id TEXT, status TEXT NOT NULL, gate TEXT, acked INTEGER NOT NULL DEFAULT 0,
  submitted_at REAL NOT NULL, sent_at REAL, finished_at REAL, retry_count INTEGER NOT NULL DEFAULT 0,
  result_path TEXT, error TEXT, reconciled_as TEXT, reconcile_note TEXT, context_json TEXT,
  UNIQUE(task_id, idempotency_key));
CREATE TABLE IF NOT EXISTS owner(
  id INTEGER PRIMARY KEY CHECK(id = 1), owner_pid INTEGER, owner_identity TEXT,
  heartbeat_at REAL, registered_at REAL, detection TEXT);
CREATE TABLE IF NOT EXISTS shared_writes(
  write_pk INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, rel_path TEXT NOT NULL,
  sha256 TEXT NOT NULL, writer TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS violations(
  violation_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, turn_id TEXT, kind TEXT NOT NULL,
  detail_json TEXT, resolved INTEGER NOT NULL DEFAULT 0, resolution TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS commands(
  cmd_id TEXT PRIMARY KEY, kind TEXT NOT NULL, task_id TEXT, turn_id TEXT, args_json TEXT,
  status TEXT NOT NULL, created_at REAL NOT NULL, started_at REAL, finished_at REAL,
  result_json TEXT, error TEXT, controller_epoch INTEGER);
CREATE INDEX IF NOT EXISTS commands_pending ON commands(turn_id) WHERE status='PENDING';
CREATE TABLE IF NOT EXISTS events(
  event_pk INTEGER PRIMARY KEY AUTOINCREMENT, worker_id TEXT NOT NULL, turn_id TEXT,
  seq INTEGER NOT NULL, provider_uuid TEXT, kind TEXT, subtype TEXT, received_at REAL NOT NULL,
  summary TEXT, UNIQUE(worker_id, seq));
CREATE UNIQUE INDEX IF NOT EXISTS events_uuid ON events(worker_id, provider_uuid)
  WHERE provider_uuid IS NOT NULL;
CREATE TABLE IF NOT EXISTS usage_events(
  usage_pk INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, model TEXT,
  session_id TEXT, turn_id TEXT, worker_id TEXT, metric_scope TEXT NOT NULL, source_key TEXT NOT NULL,
  raw_json TEXT, normalized_json TEXT, notes TEXT, measured_at REAL NOT NULL,
  UNIQUE(provider, source_key));
CREATE TABLE IF NOT EXISTS quota_snapshots(
  quota_pk INTEGER PRIMARY KEY AUTOINCREMENT, provider TEXT NOT NULL, source TEXT NOT NULL,
  window TEXT, status TEXT, utilization REAL, resets_at REAL, overage_status TEXT,
  is_using_overage INTEGER, session_id TEXT, raw_json TEXT, source_key TEXT NOT NULL UNIQUE,
  observed_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots(
  task_id TEXT NOT NULL, sha TEXT NOT NULL, parent_sha TEXT, round INTEGER NOT NULL,
  files_json TEXT NOT NULL, policy_json TEXT, docs_only INTEGER NOT NULL DEFAULT 0,
  warnings_json TEXT, created_at REAL NOT NULL, PRIMARY KEY(task_id, sha));
CREATE TABLE IF NOT EXISTS reviews(
  review_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, sha TEXT NOT NULL, turn_id TEXT,
  verdict TEXT, valid INTEGER NOT NULL, findings_json TEXT, errors_json TEXT,
  disputed INTEGER NOT NULL DEFAULT 0, dispute_reason TEXT, created_at REAL NOT NULL,
  reviewer TEXT NOT NULL DEFAULT 'gemini');
CREATE TABLE IF NOT EXISTS verifications(
  verify_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, sha TEXT NOT NULL, runner TEXT NOT NULL,
  command_json TEXT, exit_code INTEGER, passed INTEGER NOT NULL, log_path TEXT,
  started_at REAL, finished_at REAL, note TEXT);
CREATE TABLE IF NOT EXISTS decisions(
  decision_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, decision TEXT NOT NULL, sha TEXT,
  reason TEXT, payload_json TEXT, actor TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS support_requests(
  request_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, turn_id TEXT, origin TEXT NOT NULL,
  type TEXT NOT NULL, capability TEXT NOT NULL, purpose TEXT NOT NULL, inputs_json TEXT,
  output_contract TEXT, blocking INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL,
  assignee TEXT, result_json TEXT, result_paths_json TEXT, reason TEXT,
  request_hash TEXT NOT NULL, created_at REAL NOT NULL, updated_at REAL NOT NULL,
  UNIQUE(task_id, request_hash));
CREATE TABLE IF NOT EXISTS capabilities(
  name TEXT PRIMARY KEY, status TEXT NOT NULL, provider TEXT, reason TEXT, evidence TEXT,
  updated_at REAL NOT NULL, updated_by TEXT);
CREATE TABLE IF NOT EXISTS progress(
  progress_pk INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, turn_id TEXT,
  source TEXT NOT NULL, message TEXT, data_json TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS structured_results(
  turn_id TEXT PRIMARY KEY, task_id TEXT NOT NULL, payload_json TEXT NOT NULL,
  valid INTEGER NOT NULL, errors_json TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS notices(
  notice_id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT, kind TEXT NOT NULL, turn_id TEXT,
  payload_json TEXT, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS notices_task ON notices(task_id, notice_id);
CREATE TABLE IF NOT EXISTS context_cache(
  cache_key TEXT PRIMARY KEY, project_id TEXT NOT NULL, artifact_type TEXT NOT NULL,
  scope TEXT NOT NULL, base_sha TEXT NOT NULL, file_hashes_json TEXT NOT NULL,
  config_hash TEXT NOT NULL, tool_scope TEXT NOT NULL, source_paths_json TEXT NOT NULL,
  result_path TEXT NOT NULL, dirty INTEGER NOT NULL DEFAULT 0, hits INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS preflight_runs(
  run_id TEXT PRIMARY KEY, provider TEXT NOT NULL, profile TEXT, status TEXT NOT NULL,
  report_json TEXT NOT NULL, created_at REAL NOT NULL);
"""

TERMINAL_TASK = {"DONE", "CANCELED", "FAILED"}

TASK_TRANSITIONS: dict[str, set[str]] = {
    # QUEUED/RUNNING -> DONE only via the explicit `decide complete` path for read-only
    # (organize/research) work that produced no repository change and no snapshot.
    "QUEUED": {"RUNNING", "PAUSED", "BLOCKED", "CANCELED", "MANUAL", "FAILED", "DONE"},
    "RUNNING": {"REVIEW_TEST", "FIX_PENDING", "WAITING_SUPPORT", "PAUSED", "BLOCKED", "FAILED", "CANCELED", "MANUAL",
                "DONE"},
    "REVIEW_TEST": {"FIX_PENDING", "MERGING", "PAUSED", "BLOCKED", "CANCELED", "MANUAL", "FAILED"},
    "FIX_PENDING": {"RUNNING", "PAUSED", "BLOCKED", "CANCELED", "MANUAL", "FAILED"},
    "WAITING_SUPPORT": {"RUNNING", "PAUSED", "BLOCKED", "CANCELED", "MANUAL", "FAILED"},
    "MERGING": {"DONE", "REVIEW_TEST", "BLOCKED", "FAILED", "CANCELED", "PAUSED"},
    "PAUSED": {"QUEUED", "RUNNING", "REVIEW_TEST", "FIX_PENDING", "WAITING_SUPPORT", "MERGING",
               "BLOCKED", "CANCELED", "MANUAL"},
    "MANUAL": {"QUEUED", "RUNNING", "REVIEW_TEST", "FIX_PENDING", "MERGING", "CANCELED", "BLOCKED"},
    "BLOCKED": {"QUEUED", "RUNNING", "REVIEW_TEST", "FIX_PENDING", "MERGING", "CANCELED", "MANUAL",
                "FAILED", "PAUSED"},
    "FAILED": set(),
    "CANCELED": set(),
    "DONE": set(),
}

ACTIVE_TURN = ("QUEUED", "SENT")
TERMINAL_TURN = ("COMPLETED", "FAILED", "CANCELED", "OUTCOME_UNKNOWN", "REJECTED")


class LostLease(AutoDispatchError):
    def __init__(self, message="controller lease lost (fenced by a newer owner)", **details):
        super().__init__("LOST_LEASE", message, **details)


class LeaseHeld(AutoDispatchError):
    def __init__(self, **details):
        super().__init__("LEASE_HELD", "another live controller owns this state root", **details)


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None,
                                    check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._in_tx = 0
        with self.lock:
            self.conn.execute("PRAGMA busy_timeout=30000")
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            self.conn.executescript(SCHEMA)
            self._migrate_additive()
            self.conn.execute("INSERT OR IGNORE INTO controller_lease(id, epoch, state) VALUES(1, 0, 'STOPPED')")
            self.conn.execute("INSERT OR IGNORE INTO owner(id, detection) VALUES(1, 'cli_heartbeat')")
            self.conn.execute("INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                              "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                              (str(SCHEMA_VERSION),))

    def _migrate_additive(self) -> None:
        """Additive column migrations for databases created by older versions.

        Existing review rows keep their historical provenance: the column default
        labels them 'gemini' (the only reviewer before local Codex review existed).
        Existing task rows are audited tasks: `mode` defaults to 'audited'
        ('thin' marks `nexus delegate` sessions working directly in the project).
        """
        for table, col, ddl in (("reviews", "reviewer", "reviewer TEXT NOT NULL DEFAULT 'gemini'"),
                                ("tasks", "mode", "mode TEXT NOT NULL DEFAULT 'audited'")):
            cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if col in cols:
                continue
            try:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")
            except sqlite3.OperationalError:
                cols = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if col not in cols:  # not a concurrent-open race: surface the real failure
                    raise

    def close(self):
        with self.lock:
            self.conn.close()

    # ------------------------------------------------------------------ basics
    @contextmanager
    def tx(self):
        with self.lock:
            if self._in_tx:
                self._in_tx += 1
                try:
                    yield self
                finally:
                    self._in_tx -= 1
                return
            self.conn.execute("BEGIN IMMEDIATE")
            self._in_tx = 1
            try:
                yield self
            except BaseException:
                self._in_tx = 0
                self.conn.execute("ROLLBACK")
                raise
            else:
                self._in_tx = 0
                self.conn.execute("COMMIT")

    def ex(self, sql: str, args=()):
        with self.lock:
            return self.conn.execute(sql, args)

    def q(self, sql: str, args=()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def q1(self, sql: str, args=()) -> dict | None:
        with self.lock:
            row = self.conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def insert(self, table: str, row: dict, or_ignore: bool = False) -> int:
        cols = ",".join(row)
        marks = ",".join("?" for _ in row)
        verb = "INSERT OR IGNORE" if or_ignore else "INSERT"
        cur = self.ex(f"{verb} INTO {table}({cols}) VALUES({marks})", tuple(row.values()))
        return cur.rowcount

    def update(self, table: str, where: dict, values: dict) -> int:
        sets = ",".join(f"{k}=?" for k in values)
        conds = " AND ".join(f"{k}=?" for k in where)
        cur = self.ex(f"UPDATE {table} SET {sets} WHERE {conds}", tuple(values.values()) + tuple(where.values()))
        return cur.rowcount

    # ------------------------------------------------------------------- lease
    def lease(self) -> dict:
        return self.q1("SELECT * FROM controller_lease WHERE id=1")

    def acquire_lease(self, owner_id: str, pid: int, identity: str | None, stale_seconds: float,
                      alive_check, force: bool = False) -> int:
        """Take ownership; returns the new fencing epoch.

        A held lease is only taken over when its owner process is provably gone
        (pid + creation-time mismatch) or with ``force`` after it went stale.
        """
        with self.tx():
            cur = self.lease()
            if cur["state"] == "RUNNING" and cur["owner_id"] and cur["owner_id"] != owner_id:
                owner_alive = alive_check(cur["pid"], cur["proc_identity"])
                stale = (now() - (cur["heartbeat_at"] or 0)) > stale_seconds
                if owner_alive and not (force and stale):
                    raise LeaseHeld(owner_pid=cur["pid"], heartbeat_age=round(now() - (cur["heartbeat_at"] or 0), 1),
                                    stale=stale)
            epoch = int(cur["epoch"]) + 1
            self.update("controller_lease", {"id": 1}, {
                "owner_id": owner_id, "epoch": epoch, "pid": pid, "proc_identity": identity,
                "host": socket.gethostname(), "acquired_at": now(), "heartbeat_at": now(), "state": "RUNNING"})
            return epoch

    def check_fence(self, owner_id: str, epoch: int) -> None:
        cur = self.lease()
        if cur["owner_id"] != owner_id or int(cur["epoch"]) != int(epoch) or cur["state"] != "RUNNING":
            raise LostLease(current_epoch=cur["epoch"], my_epoch=epoch)

    @contextmanager
    def fenced(self, owner_id: str, epoch: int):
        with self.tx():
            self.check_fence(owner_id, epoch)
            yield self

    def heartbeat(self, owner_id: str, epoch: int) -> None:
        with self.fenced(owner_id, epoch):
            self.update("controller_lease", {"id": 1}, {"heartbeat_at": now()})

    def release_lease(self, owner_id: str, epoch: int) -> None:
        with self.tx():
            cur = self.lease()
            if cur["owner_id"] == owner_id and int(cur["epoch"]) == int(epoch):
                self.update("controller_lease", {"id": 1}, {"state": "STOPPED", "heartbeat_at": now()})

    # ----------------------------------------------------------------- notices
    def notice(self, task_id: str | None, kind: str, turn_id: str | None = None, /, **payload) -> None:
        self.insert("notices", {"task_id": task_id, "kind": kind, "turn_id": turn_id,
                                "payload_json": canonical_json(payload), "created_at": now()})

    def notices_after(self, task_id: str | None, cursor: int, limit: int = 200) -> list[dict]:
        if task_id:
            rows = self.q("SELECT * FROM notices WHERE task_id=? AND notice_id>? ORDER BY notice_id LIMIT ?",
                          (task_id, cursor, limit))
        else:
            rows = self.q("SELECT * FROM notices WHERE notice_id>? ORDER BY notice_id LIMIT ?", (cursor, limit))
        for r in rows:
            r["payload"] = json.loads(r.pop("payload_json") or "{}")
            r["at"] = iso(r.pop("created_at"))
        return rows

    def max_notice(self) -> int:
        row = self.q1("SELECT MAX(notice_id) AS m FROM notices")
        return int(row["m"] or 0)

    # ------------------------------------------------------------------- tasks
    def task(self, task_id: str) -> dict:
        row = self.q1("SELECT * FROM tasks WHERE task_id=?", (task_id,))
        if not row:
            raise AutoDispatchError("UNKNOWN_TASK", f"task {task_id} does not exist")
        return row

    def set_task_status(self, task_id: str, new: str, expect: str | tuple | None = None,
                        reason: str | None = None, remember_prev: bool = False) -> str:
        with self.tx():
            t = self.task(task_id)
            old = t["status"]
            if expect is not None:
                allowed = (expect,) if isinstance(expect, str) else tuple(expect)
                if old not in allowed:
                    raise AutoDispatchError("BAD_TASK_STATE", f"task {task_id} is {old}, expected {allowed}",
                                            status=old)
            if new != old and new not in TASK_TRANSITIONS.get(old, set()):
                raise AutoDispatchError("BAD_TRANSITION", f"task {task_id}: {old} -> {new} is not allowed",
                                        status=old)
            values = {"status": new, "updated_at": now()}
            if remember_prev and new != old:  # push the interrupted state; resume/unblock pops it
                stack = json.loads(t.get("control_stack") or "[]")
                stack.append(old)
                values["control_stack"] = json.dumps(stack)
                values["prev_status"] = old
            if reason is not None:
                values["error"] = reason
            self.update("tasks", {"task_id": task_id}, values)
            if new != old:
                self.notice(task_id, "task_status", old=old, new=new, reason=reason)
            return old

    def pop_control(self, task_id: str, expect: tuple, reason: str | None = None) -> str:
        """Leave PAUSED/BLOCKED/MANUAL: return to the state that was interrupted."""
        with self.tx():
            t = self.task(task_id)
            if t["status"] not in expect:
                raise AutoDispatchError("BAD_TASK_STATE", f"task is {t['status']}, expected {expect}",
                                        status=t["status"])
            stack = json.loads(t.get("control_stack") or "[]")
            target = stack.pop() if stack else (t.get("prev_status") or "QUEUED")
            self.update("tasks", {"task_id": task_id}, {
                "control_stack": json.dumps(stack), "prev_status": stack[-1] if stack else None})
            self.set_task_status(task_id, target, reason=reason)
            return target

    # ------------------------------------------------------------------ owner
    def touch_owner(self, pid: int | None = None, identity: str | None = None) -> None:
        with self.tx():
            vals = {"heartbeat_at": now()}
            if pid:
                vals.update(owner_pid=pid, owner_identity=identity, registered_at=now(),
                            detection="cli_heartbeat+pid")
            self.update("owner", {"id": 1}, vals)

    def owner(self) -> dict:
        return self.q1("SELECT * FROM owner WHERE id=1")

    # ------------------------------------------------------------- idempotency
    def idem_get(self, scope: str, key: str) -> str | None:
        row = self.q1("SELECT ref FROM idempotency WHERE scope=? AND key=?", (scope, key))
        return row["ref"] if row else None

    def idem_put(self, scope: str, key: str, ref: str) -> None:
        self.insert("idempotency", {"scope": scope, "key": key, "ref": ref, "created_at": now()})


def open_store(state_root) -> Store:
    return Store(Path(state_root) / "state.db")
