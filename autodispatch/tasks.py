"""Task operations executed on explicit Codex commands.

Python never chooses the next workflow step.  Each function validates that
the requested step is allowed in the current state, records it durably, and
returns a JSON-able view.  Worker-touching steps are queued as `commands` for
the controller, which owns the processes.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from . import PROTOCOL, gitops, support
from .config import Config
from .delegation import THIN_ROUTES, is_thin, turn_context
from .policy import check_paths, normcase_collisions, normalize_rel, protected_ignored
from .workspace_delta import (CONTROLLER_SHARED_PREFIXES, check_turn_delta, record_shared_manifest,
                              shared_changes, shared_manifest, writer_policy)
from .schemas import check, decision_envelope
from .store import ACTIVE_TURN, TERMINAL_TASK, Store
from .util import (AutoDispatchError, atomic_write_json, atomic_write_text, canonical_json, iso, new_id, new_uuid,
                   now, sha256_file, sha256_text)

ROLES = {"claude": "claude", "gemini": "agy", "gemini-fix": "agy", "gemini-research": "agy"}
# "gemini-fix" stays a code-writer role so legacy rows keep blocking writers, stay
# visible to OUTCOME_UNKNOWN detection and remain reconcilable.  New gemini-fix
# turns are refused (RETIRED_ROUTES).
CODE_WRITER_ROLES = ("claude", "gemini-fix")
KINDS = {
    "claude": {"implement", "continue", "fix"},
    "gemini": {"organize", "review", "docs"},
    "gemini-fix": {"fix"},
    # image: native agy image-generator request, routed from an image support request
    # through the same research role/session/provider slot (no extra worker category).
    "gemini-research": {"research", "image"},
}
SUPPORT_ROUTED_KINDS = ("research", "image")
# Routes kept only so historical rows stay readable; new submissions and queued
# legacy turns are refused at both submission and controller dispatch.
RETIRED_ROUTES = {
    ("gemini", "review"): "code review is done locally by Codex: run `nexus review prepare --task <ID> --sha <SHA>`, "
                          "review the checkout, then `nexus review record --task <ID> --sha <SHA> --result-file <json>`",
    ("gemini-fix", "fix"): "code fixes belong to Claude: after `nexus decide --decision fix`, run "
                           "`nexus claude fix --task <ID> --sha <SHA> --message-file <path>`",
}
# Task states in which a turn kind may be submitted.
KIND_STATES = {
    "implement": {"QUEUED", "RUNNING"},
    "continue": {"RUNNING", "WAITING_SUPPORT"},
    "fix": {"FIX_PENDING"},
    "organize": {"QUEUED", "RUNNING"},
    "review": {"REVIEW_TEST"},
    # Prose drafts run on a separate read-only checkout, so they may overlap Claude coding.
    "docs": {"QUEUED", "RUNNING", "REVIEW_TEST", "MERGING"},
    "research": {"QUEUED", "RUNNING", "WAITING_SUPPORT", "REVIEW_TEST", "FIX_PENDING", "MERGING"},
    "image": {"QUEUED", "RUNNING", "WAITING_SUPPORT", "REVIEW_TEST", "FIX_PENDING", "MERGING"},
    # Thin (`nexus delegate`) kinds: submitted only through thin.submit, never through submit_turn.
    "code": {"QUEUED", "RUNNING"},
    "record": {"QUEUED", "RUNNING"},
}
AUDITED_ROUTES = {(role, kind) for role, kinds in KINDS.items() for kind in kinds}
SNAPSHOT_ALLOWED_STATES = {"RUNNING", "REVIEW_TEST", "MERGING"}
DOCS_APPLY_STATES = SNAPSHOT_ALLOWED_STATES | {"QUEUED"}
# Severities that make a "pass" verdict self-contradictory.
MATERIAL_SEVERITIES = ("critical", "high", "medium")
MIN_REVIEW_SUMMARY_CHARS = 20


def retired_route_error(role: str, kind: str) -> AutoDispatchError:
    return AutoDispatchError(
        "ROLE_ROUTING_POLICY",
        f"`{role} {kind}` is retired: {RETIRED_ROUTES[(role, kind)]}. No automatic provider fallback is used.",
        role=role, kind=kind,
    )


def require_audited(t: dict, op: str) -> None:
    """Audited snapshot/review/verify/decide/integrate steps never run on a thin task (its
    worktree is the user's own workspace: no snapshot commits, no integration)."""
    if is_thin(t):
        raise AutoDispatchError(
            "THIN_TASK", f"{op} is an audited-workflow step; task {t['task_id']} is a thin `nexus delegate` "
            "session working directly in the project (review the diff, test and commit with normal Git)",
            task_id=t["task_id"])


def workspace_key(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def workspace_writer_conflict(store: Store, t: dict, *, exclude_turn_id: str | None = None,
                              statuses: tuple[str, ...] = ACTIVE_TURN, include_workers: bool = True,
                              exclude_worker_id: str | None = None,
                              reconcile_group: frozenset[str] = frozenset()) -> dict | None:
    """Writer exclusion for one physical workspace across every task (thin or audited) using it.

    Reports an active writer turn, a busy/stopping writer worker, or an unreconciled
    OUTCOME_UNKNOWN writer turn of any task whose worktree is the same directory.
    """
    key = workspace_key(t["worktree"])
    # An audited worktree can itself be registered as another project's thin workspace.
    # Project ids therefore cannot partition ownership of physical directories.
    # Filter in SQLite before resolving paths. Historical worktrees can be slow
    # or disconnected. Resolve aliases only for candidates in this lookup.
    keys = {t["worktree"]: key}

    def matches(row):
        path = row.pop("worktree")
        if path not in keys:
            keys[path] = workspace_key(path)
        return keys[path] == key

    smarks = ",".join("?" for _ in statuses)
    candidates = store.q(
        "SELECT u.turn_id, u.task_id, u.role, u.status, t.worktree FROM turns u "
        "JOIN tasks t ON t.task_id=u.task_id WHERE u.role IN ('claude','gemini-fix') "
        "AND u.turn_id!=? AND ((u.status='OUTCOME_UNKNOWN' AND u.reconciled_as IS NULL) "
        f"OR u.status IN ({smarks})) ORDER BY (u.status='OUTCOME_UNKNOWN') DESC",
        (exclude_turn_id or "", *statuses))
    for row in candidates:
        if matches(row):
            if row["status"] == "OUTCOME_UNKNOWN":
                # Only a reconciliation may inspect siblings of this same stopped write.
                if row["turn_id"] in reconcile_group:
                    continue
                del row["status"]
                return dict(row, conflict="OUTCOME_UNKNOWN_PENDING")
            return dict(row, conflict="WRITER_IN_FLIGHT")
    if include_workers:
        workers = store.q(
            "SELECT w.worker_id, w.task_id, w.role, w.state, t.worktree FROM workers w "
            "JOIN tasks t ON t.task_id=w.task_id WHERE w.role IN ('claude','gemini-fix') "
            "AND w.state IN ('BUSY','STOPPING') AND w.worker_id!=?", (exclude_worker_id or "",))
        for row in workers:
            if matches(row):
                return dict(row, conflict="WRITER_IN_FLIGHT")
    return None


def writer_expected_head(t: dict, turn: dict) -> str | None:
    """HEAD a code-writer turn must start from and leave untouched."""
    return turn["snapshot_sha"] if turn["kind"] == "fix" else t["base_sha"]


class Ctx:
    def __init__(self, state_root: Path, cfg: Config, store: Store):
        self.state_root = Path(state_root)
        self.cfg = cfg
        self.store = store
        gitops.set_hooks_dir(self.state_root / "empty-hooks")

    def task_dir(self, task_id: str) -> Path:
        return self.state_root / "tasks" / task_id

    def checkout_dir(self, task_id: str, purpose: str) -> Path:
        return self.state_root / "checkouts" / task_id / purpose


def project_id_for(path: str) -> str:
    return "p-" + sha256_text(os.path.normcase(os.path.realpath(path)))[:12]


# ------------------------------------------------------------------ projects
def activate(ctx: Ctx, project: str, profile: str | None) -> dict:
    root = gitops.repo_root(project)
    prof = ctx.cfg.profile(profile)
    pid = project_id_for(root)
    with ctx.store.tx():
        ctx.store.ex("INSERT INTO projects(project_id, path, active, profile, activated_at) VALUES(?,?,1,?,?) "
                     "ON CONFLICT(project_id) DO UPDATE SET active=1, profile=excluded.profile, "
                     "activated_at=excluded.activated_at, deactivated_at=NULL",
                     (pid, root, prof["name"], now()))
        ctx.store.notice(None, "project_activated", project_id=pid, path=root, profile=prof["name"])
    return {"ok": True, "project_id": pid, "path": root, "profile": prof["name"], "active": True}


def deactivate(ctx: Ctx, project: str) -> dict:
    root = gitops.repo_root(project)
    pid = project_id_for(root)
    with ctx.store.tx():
        n = ctx.store.update("projects", {"project_id": pid}, {"active": 0, "deactivated_at": now()})
        if not n:
            raise AutoDispatchError("UNKNOWN_PROJECT", f"{root} was never activated")
        queue_command(ctx.store, "stop_workers", None, {"project_id": pid, "graceful": True})
        ctx.store.notice(None, "project_deactivated", project_id=pid, path=root)
    return {"ok": True, "project_id": pid, "active": False,
            "note": "idle workers of this project stop gracefully; in-flight turns finish first"}


def active_project(ctx: Ctx, project: str) -> dict:
    root = gitops.repo_root(project)
    row = ctx.store.q1("SELECT * FROM projects WHERE project_id=?", (project_id_for(root),))
    if not row or not row["active"]:
        raise AutoDispatchError("NOT_ACTIVE", f"Nexus is not active for {root}; run `nexus activate --project {root}` first")
    return row


# --------------------------------------------------------------------- tasks
def create_task(ctx: Ctx, project: str, request_text: str, title: str | None, profile: str | None,
                dirty_policy: str | None, idempotency_key: str | None) -> dict:
    proj = active_project(ctx, project)
    root = proj["path"]
    if not request_text.strip():
        raise AutoDispatchError("EMPTY_REQUEST", "the request text is empty")
    dirty_policy = dirty_policy or ctx.cfg.get("tasks.dirty_policy", "reject")
    if dirty_policy not in ("reject", "head"):
        raise AutoDispatchError("BAD_DIRTY_POLICY", "dirty policy must be 'reject' or 'head'")
    prof = ctx.cfg.profile(profile or proj["profile"])
    req_hash = sha256_text(request_text)
    key = idempotency_key or f"{proj['project_id']}:{req_hash}"
    existing = ctx.store.idem_get("task_create", key)
    if existing:
        view = task_view(ctx, existing)
        view["deduplicated"] = True
        return view
    dirty = gitops.changed_paths(root)
    fingerprint = None
    if dirty:
        if dirty_policy == "reject":
            raise AutoDispatchError("DIRTY_PROJECT", "the project has uncommitted changes; commit them, or create "
                                    "the task with --dirty-policy head (the task then starts from HEAD and your "
                                    "uncommitted changes stay untouched in the project)", files=dirty[:50])
        fingerprint = gitops.worktree_fingerprint(root)
    base_sha = gitops.head_sha(root)
    base_ref = gitops.current_ref(root)
    task_id = new_id("t")
    branch = f"autodispatch/{task_id}"
    wt = ctx.state_root / "worktrees" / proj["project_id"] / task_id
    tdir = ctx.task_dir(task_id)
    shared = tdir / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    raw_path = shared / "request.raw.txt"
    atomic_write_text(raw_path, request_text)
    gitops.create_task_worktree(root, wt, branch, base_sha)
    attributed = gitops.worktree_fingerprint(wt)
    with ctx.store.tx():
        ctx.store.insert("tasks", {
            "task_id": task_id, "project_id": proj["project_id"], "parent_id": None, "title": title,
            "status": "QUEUED", "profile": prof["name"], "request_hash": req_hash,
            "raw_request_path": str(raw_path), "base_sha": base_sha, "base_ref": base_ref, "branch": branch,
            "worktree": str(wt), "shared_dir": str(shared), "dirty_policy": dirty_policy,
            "dirty_fingerprint": fingerprint, "attributed_fingerprint": attributed,
            "max_rounds": int(ctx.cfg.get("tasks.max_rounds", 3)), "created_at": now(), "updated_at": now()})
        ctx.store.idem_put("task_create", key, task_id)
        ctx.store.notice(task_id, "task_created", base_sha=base_sha, worktree=str(wt), profile=prof["name"],
                         dirty_policy=dirty_policy, project_dirty_files=len(dirty))
    atomic_write_json(shared / "manifest.json", {"protocol": PROTOCOL, "task_id": task_id,
                                                 "raw_request_sha256": req_hash})
    return task_view(ctx, task_id)


def task_view(ctx: Ctx, task_id: str) -> dict:
    t = ctx.store.task(task_id)
    proj = ctx.store.q1("SELECT path FROM projects WHERE project_id=?", (t["project_id"],))
    organized = Path(t["shared_dir"]) / "organized.md"
    turns = ctx.store.q("SELECT turn_id, role, kind, status, gate, acked, reconciled_as, submitted_at, finished_at "
                        "FROM turns WHERE task_id=? ORDER BY submitted_at", (task_id,))
    for r in turns:
        r["submitted_at"] = iso(r["submitted_at"])
        r["finished_at"] = iso(r["finished_at"]) if r["finished_at"] else None
    sessions = ctx.store.q("SELECT role, provider, provider_session_id, model_id, effort, cwd, starts, resumes, "
                           "status, last_turn_id FROM sessions WHERE task_id=?", (task_id,))
    return {
        "ok": True, "protocol": PROTOCOL, "kind": "job", "task_id": task_id, "project": proj["path"],
        "title": t["title"], "status": t["status"], "prev_status": t["prev_status"], "profile": t["profile"],
        "base_sha": t["base_sha"], "base_ref": t["base_ref"], "branch": t["branch"], "worktree": t["worktree"],
        "shared_dir": t["shared_dir"], "raw_request_path": t["raw_request_path"],
        "organized_path": str(organized) if organized.exists() else None,
        "dirty_policy": t["dirty_policy"], "latest_snapshot_sha": t["latest_snapshot_sha"],
        "rounds_used": t["rounds_used"], "max_rounds": t["max_rounds"], "error": t["error"],
        "turns": turns, "sessions": sessions,
    }


def queue_command(store: Store, kind: str, task_id: str | None, args: dict, turn_id: str | None = None) -> str:
    cmd_id = new_id("c")
    store.insert("commands", {"cmd_id": cmd_id, "kind": kind, "task_id": task_id, "turn_id": turn_id,
                              "args_json": canonical_json(args), "status": "PENDING", "created_at": now()})
    return cmd_id


def queued_wait_reason(store: Store, turn_id: str) -> str | None:
    """Why the controller last deferred this still-undelivered turn, if it recorded a reason."""
    try:
        row = store.q1("SELECT result_json FROM commands WHERE turn_id=? AND kind='turn' AND status='PENDING'",
                       (turn_id,))
        detail = json.loads(row["result_json"]) if row and row["result_json"] else None
    except (sqlite3.Error, ValueError, TypeError, RecursionError):
        # Progress is optional. A damaged diagnostic must not release the live waiter.
        return None
    reason = detail.get("waiting_for") if isinstance(detail, dict) else None
    return reason if isinstance(reason, str) and reason else None


def unreconciled_unknown(store: Store, task_id: str, role: str | None = None) -> dict | None:
    if role is None:
        return store.q1("SELECT turn_id, role FROM turns WHERE task_id=? AND status='OUTCOME_UNKNOWN' "
                        "AND reconciled_as IS NULL LIMIT 1", (task_id,))
    return store.q1("SELECT turn_id, role FROM turns WHERE task_id=? AND role=? AND status='OUTCOME_UNKNOWN' "
                    "AND reconciled_as IS NULL LIMIT 1", (task_id, role))


def unreconciled_writer_unknown(store: Store, task_id: str) -> dict | None:
    return store.q1("SELECT turn_id, role FROM turns WHERE task_id=? AND role IN ('claude','gemini-fix') "
                    "AND status='OUTCOME_UNKNOWN' AND reconciled_as IS NULL LIMIT 1", (task_id,))


def active_writer_turn(store: Store, task_id: str, *, exclude_turn_id: str | None = None,
                       statuses: tuple[str, ...] = ACTIVE_TURN) -> dict | None:
    marks = ",".join("?" for _ in statuses)
    sql = (f"SELECT turn_id, role, status FROM turns WHERE task_id=? AND role IN ('claude','gemini-fix') "
           f"AND status IN ({marks})")
    args: list = [task_id, *statuses]
    if exclude_turn_id:
        sql += " AND turn_id!=?"
        args.append(exclude_turn_id)
    sql += " LIMIT 1"
    return store.q1(sql, tuple(args))


def busy_or_stopping_worker(store: Store, task_id: str, roles: tuple[str, ...]) -> dict | None:
    marks = ",".join("?" for _ in roles)
    return store.q1(
        f"SELECT worker_id, role, state FROM workers WHERE task_id=? AND role IN ({marks}) "
        "AND state IN ('BUSY','STOPPING') LIMIT 1",
        (task_id, *roles),
    )


def validate_writer_worktree(t: dict, role: str, *, expected_sha: str | None = None,
                             require_clean: bool = False) -> None:
    wt = t["worktree"]
    if not Path(wt).exists():
        raise AutoDispatchError("WORKTREE_MISSING", f"task worktree {wt} does not exist", worktree=wt)
    head = gitops.head_sha(wt)
    if expected_sha and head != expected_sha:
        raise AutoDispatchError(
            "WRONG_BASE",
            f"worktree HEAD {head} does not match expected base {expected_sha}",
            head=head, expected=expected_sha, role=role,
        )
    changed = gitops.changed_paths(wt)
    if require_clean and changed:
        raise AutoDispatchError(
            "DIRTY_WORKTREE",
            f"{role} requires a clean worktree at {expected_sha or head}; resolve or snapshot changes first",
            files=changed[:50], role=role,
        )
    fp = gitops.worktree_fingerprint(wt)
    if t["attributed_fingerprint"] is not None and fp != t["attributed_fingerprint"]:
        raise AutoDispatchError(
            "UNATTRIBUTED_CHANGES",
            "worktree has unattributed changes outside recorded code-writer turns; inspect or reconcile first",
            files=changed[:50], role=role,
        )


def check_writer_outputs(ctx: Ctx, t: dict, role: str, *, expected_head: str | None = None) -> dict:
    wt = t["worktree"]
    pol = writer_policy(ctx.cfg, role)
    changed = gitops.changed_paths(wt)
    ignored = gitops.ignored_new_files(wt)
    rep = check_paths(wt, changed, pol["allow"], pol["deny"])
    ignored_v = protected_ignored(ignored, pol["deny"])
    collisions = normcase_collisions(changed)
    violations = list(rep["violations"]) + list(ignored_v)
    head = gitops.head_sha(wt)
    if expected_head and head != expected_head:
        violations.append({"path": ".git/HEAD", "reason": f"HEAD_MOVED ({expected_head[:12]} -> {head[:12]})"})
    shared = shared_changes(ctx, t["task_id"])
    rev_co = ctx.checkout_dir(t["task_id"], "review")
    rev_modified = gitops.changed_paths(rev_co) if rev_co.exists() else []
    ok = not violations and not shared and not rev_modified and not collisions
    return {
        "ok": ok,
        "changed": changed,
        "ignored": ignored,
        "allowed": rep["allowed"],
        "violations": violations,
        "shared_dir_changes": shared,
        "review_checkout_changes": rev_modified,
        "case_collisions": collisions,
        "head": head,
    }


def submit_turn(ctx: Ctx, task_id: str, role: str, kind: str, message: str, sha: str | None = None,
                support_id: str | None = None, attachments: list[str] | None = None,
                idempotency_key: str | None = None) -> dict:
    if (role, kind) in RETIRED_ROUTES:
        raise retired_route_error(role, kind)
    if role not in ROLES:
        raise AutoDispatchError("BAD_ROLE", f"role must be one of {sorted(ROLES)}")
    if kind not in KINDS[role]:
        raise AutoDispatchError("BAD_KIND", f"{role} accepts kinds {sorted(KINDS[role])}")
    if not message.strip():
        raise AutoDispatchError("EMPTY_MESSAGE", "turn message is empty")
    if kind in SUPPORT_ROUTED_KINDS and not support_id:
        raise AutoDispatchError("SUPPORT_ID_REQUIRED", f"{kind} turns are routed from a support request")
    for a in attachments or []:
        if not Path(a).is_file():
            raise AutoDispatchError("ATTACHMENT_MISSING", f"attachment {a} does not exist")
    key = idempotency_key or sha256_text(canonical_json([task_id, role, kind, message, sha, support_id]))
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        dup = ctx.store.q1("SELECT turn_id, status FROM turns WHERE task_id=? AND idempotency_key=?", (task_id, key))
        if dup:
            return {"ok": True, "turn_id": dup["turn_id"], "status": dup["status"], "deduplicated": True}
        require_audited(t, f"`{role} {kind}`")
        proj = ctx.store.q1("SELECT active, path FROM projects WHERE project_id=?", (t["project_id"],))
        if not proj or not proj["active"]:
            raise AutoDispatchError("NOT_ACTIVE", f"Nexus is not active for {proj['path'] if proj else t['project_id']}; "
                                    "run `nexus activate` first")
        if t["status"] in TERMINAL_TASK:
            raise AutoDispatchError("BAD_TASK_STATE", f"{kind} turns are not allowed while the task is {t['status']}",
                                    status=t["status"], allowed=sorted(KIND_STATES[kind]))
        if role == "claude" and kind != "fix":
            has_snap = bool(t["latest_snapshot_sha"]) or bool(
                ctx.store.q1("SELECT 1 FROM snapshots WHERE task_id=? LIMIT 1", (task_id,))
            )
            if has_snap:
                raise AutoDispatchError(
                    "ROLE_ROUTING_POLICY",
                    "Claude implement/continue run only before the first draft snapshot; after review use "
                    "`nexus decide --decision fix` and `nexus claude fix --task <ID> --sha <SHA> --message-file <path>` "
                    "for fixes or scoped additions within this same task. No automatic provider fallback is used.",
                    role=role, kind=kind, latest_snapshot_sha=t["latest_snapshot_sha"],
                )
        if t["status"] not in KIND_STATES[kind]:
            raise AutoDispatchError("BAD_TASK_STATE", f"{kind} turns are not allowed while the task is {t['status']}",
                                    status=t["status"], allowed=sorted(KIND_STATES[kind]))
        unk = unreconciled_writer_unknown(ctx.store, task_id) if role in CODE_WRITER_ROLES else unreconciled_unknown(
            ctx.store, task_id, role)
        if unk:
            raise AutoDispatchError(
                "OUTCOME_UNKNOWN_PENDING",
                f"a previous {unk['role']} turn ({unk['turn_id']}) has an unknown outcome; "
                "inspect it with `nexus recover --task` and `nexus reconcile` before sending new work",
                turn_id=unk["turn_id"], role=unk["role"],
            )
        active = ctx.store.q1("SELECT turn_id, status FROM turns WHERE task_id=? AND role=? AND status IN (?,?)",
                              (task_id, role) + ACTIVE_TURN)
        if active:
            raise AutoDispatchError("TURN_IN_FLIGHT", f"{role} already has turn {active['turn_id']} "
                                    f"({active['status']}); wait for it first", turn_id=active["turn_id"])
        if role in CODE_WRITER_ROLES:
            other_writer = active_writer_turn(ctx.store, task_id)
            if other_writer:
                raise AutoDispatchError(
                    "WRITER_IN_FLIGHT",
                    f"only one code writer may run at a time: {other_writer['role']} turn "
                    f"{other_writer['turn_id']} is {other_writer['status']}",
                    turn_id=other_writer["turn_id"], role=other_writer["role"],
                )
        wcheck_roles = CODE_WRITER_ROLES if role in CODE_WRITER_ROLES else (role,)
        wbusy = busy_or_stopping_worker(ctx.store, task_id, wcheck_roles)
        if wbusy:
            code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else (
                "WRITER_IN_FLIGHT" if role in CODE_WRITER_ROLES and wbusy["role"] != role else "TURN_IN_FLIGHT"
            )
            raise AutoDispatchError(
                code,
                f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}; wait until it finishes exiting",
                worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"],
            )
        if role in CODE_WRITER_ROLES:
            conflict = workspace_writer_conflict(ctx.store, t)
            if conflict:
                raise AutoDispatchError(conflict["conflict"],
                                        "another task owns this physical workspace", conflict=conflict)
        if kind == "review":
            if not sha:
                raise AutoDispatchError("SHA_REQUIRED", "review turns need --sha of the snapshot to review")
            _require_latest(t, sha)
        elif kind == "fix":
            if not sha:
                raise AutoDispatchError("SHA_REQUIRED", "fix turns need --sha of the latest snapshot to fix")
            _require_latest(t, sha)
            validate_writer_worktree(t, role, expected_sha=sha, require_clean=True)
        elif kind == "docs" and sha:
            _require_latest(t, sha)
        elif kind in SUPPORT_ROUTED_KINDS:
            req = support.get(ctx.store, support_id)
            if req["task_id"] != task_id:
                raise AutoDispatchError(
                    "SUPPORT_TASK_MISMATCH",
                    f"support request {support_id} belongs to task {req['task_id']}, not {task_id}",
                    support_id=support_id, request_task_id=req["task_id"], task_id=task_id,
                )
            if req["type"] != kind:
                raise AutoDispatchError(
                    "BAD_SUPPORT_TYPE",
                    f"support request {support_id} has type {req['type']!r}, expected {kind!r}",
                    support_id=support_id, type=req["type"],
                )
            if req["status"] not in ("PENDING", "CLAIMED", "ROUTED"):
                raise AutoDispatchError(
                    "BAD_SUPPORT_STATE",
                    f"support request {support_id} is {req['status']}, cannot route closed request",
                    support_id=support_id, status=req["status"],
                )
        if role == "claude" and kind != "fix":
            validate_writer_worktree(t, role, expected_sha=t["base_sha"], require_clean=False)
        turn_id = new_id("u")
        tdir = ctx.task_dir(task_id) / "turns"
        msg_path = tdir / f"{turn_id}.message.txt"
        atomic_write_text(msg_path, message)
        shared_attachments = _share_attachments(Path(t["shared_dir"]), turn_id, attachments or [])
        ctx.store.insert("turns", {
            "turn_id": turn_id, "task_id": task_id, "role": role, "kind": kind, "idempotency_key": key,
            "request_hash": sha256_text(message), "input_delta_hash": sha256_text(message),
            "message_path": str(msg_path), "msg_uuid": new_uuid(), "snapshot_sha": sha, "support_id": support_id,
            "status": "QUEUED", "submitted_at": now()})
        cmd = queue_command(ctx.store, "turn", task_id, {"attachments": shared_attachments}, turn_id)
        # A fix turn leaves the task FIX_PENDING until the controller actually sends it
        # (dispatch flips it to RUNNING); otherwise the FIX_PENDING dispatch check would fail.
        if role == "claude" and kind != "fix" and t["status"] != "RUNNING":
            ctx.store.set_task_status(task_id, "RUNNING")
        ctx.store.notice(task_id, "turn_queued", turn_id, role=role, turn_kind=kind, command=cmd)
    return {"ok": True, "turn_id": turn_id, "status": "QUEUED", "role": role, "kind": kind,
            "next": f"nexus wait --task {task_id}"}


def route_research(ctx: Ctx, support_id: str, message: str, *, task_id: str | None = None,
                   attachments: list[str] | None = None, idempotency_key: str | None = None) -> dict:
    """Validate and atomically submit a research turn + mark its support request ROUTED."""
    return _route_support(ctx, "research", support_id, message, task_id, attachments, idempotency_key)


def route_image(ctx: Ctx, support_id: str, message: str, *, task_id: str | None = None,
                attachments: list[str] | None = None, idempotency_key: str | None = None) -> dict:
    """Atomically submit a native agy image-generation turn + mark its image support request ROUTED.

    The request stays ROUTED after the turn: only Codex fulfills it, after inspecting the native
    generation events and importing the actual artifact (`nexus support fulfill --path`).
    """
    out = _route_support(ctx, "image", support_id, message, task_id, attachments, idempotency_key)
    out["next"] = (f"nexus wait --task {out['task_id']}; then `nexus result --turn {out['turn_id']}` and the native "
                   "generation events; copy the verified artifact into the task shared dir and run `nexus support "
                   f"fulfill --id {support_id} --result-file <json: source, license, image_model> --path <image>` "
                   "(or `nexus support block`)")
    return out


def _route_support(ctx: Ctx, kind: str, support_id: str, message: str, task_id: str | None,
                   attachments: list[str] | None, idempotency_key: str | None) -> dict:
    if not support_id:
        raise AutoDispatchError("SUPPORT_ID_REQUIRED", f"gemini {kind} needs --support ID")
    with ctx.store.tx():
        req = support.get(ctx.store, support_id)
        if task_id is not None and req["task_id"] != task_id:
            raise AutoDispatchError(
                "SUPPORT_TASK_MISMATCH",
                f"support request {support_id} belongs to task {req['task_id']}, not {task_id}",
                support_id=support_id, request_task_id=req["task_id"], task_id=task_id,
            )
        if req["type"] != kind:
            raise AutoDispatchError(
                "BAD_SUPPORT_TYPE",
                f"support request {support_id} has type {req['type']!r}, expected {kind!r}",
                support_id=support_id, type=req["type"],
            )
        if req["status"] not in ("PENDING", "CLAIMED"):
            raise AutoDispatchError(
                "BAD_SUPPORT_STATE",
                f"support request {support_id} is {req['status']}, expected ('PENDING', 'CLAIMED')",
                support_id=support_id, status=req["status"],
            )
        out = submit_turn(
            ctx, req["task_id"], "gemini-research", kind, message,
            support_id=support_id, attachments=attachments, idempotency_key=idempotency_key,
        )
        support.mark_routed(ctx.store, support_id, f"agy-{kind}")
    out["support_id"] = support_id
    out["support_status"] = "ROUTED"
    out["task_id"] = req["task_id"]
    return out


def _share_attachments(shared: Path, turn_id: str, attachments: list[str]) -> list[str]:
    """Copy attachment files into the shared dir so read-only workers can open them."""
    out = []
    if not attachments:
        return out
    dest_dir = shared / "attachments" / turn_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    for a in attachments:
        src = Path(a)
        dest = dest_dir / src.name
        dest.write_bytes(src.read_bytes())
        out.append(str(dest))
    return out


def _require_latest(t: dict, sha: str) -> None:
    require_audited(t, "snapshot verification/integration")
    if not t["latest_snapshot_sha"]:
        raise AutoDispatchError("NO_SNAPSHOT", "no snapshot exists yet; run `snapshot` first")
    if sha != t["latest_snapshot_sha"]:
        raise AutoDispatchError("STALE_SHA", f"{sha} is not the latest snapshot {t['latest_snapshot_sha']}",
                                latest=t["latest_snapshot_sha"])


# ------------------------------------------------------------------ snapshots
def _snapshot_writer_role(store: Store, task_id: str) -> str:
    row = store.q1(
        "SELECT role FROM turns WHERE task_id=? AND role IN ('claude','gemini-fix') "
        "AND (status='COMPLETED' OR reconciled_as='completed') "
        "ORDER BY COALESCE(finished_at, submitted_at) DESC, rowid DESC LIMIT 1",
        (task_id,),
    )
    return row["role"] if row else "claude"


def snapshot(ctx: Ctx, task_id: str, accept_unattributed: str | None = None) -> dict:
    policy_fail: tuple[list, str] | None = None
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        require_audited(t, "snapshot")
        if t["status"] not in SNAPSHOT_ALLOWED_STATES:
            raise AutoDispatchError(
                "BAD_TASK_STATE",
                f"snapshot is not allowed while task is {t['status']} (allowed: {', '.join(sorted(SNAPSHOT_ALLOWED_STATES))})",
                status=t["status"], allowed=sorted(SNAPSHOT_ALLOWED_STATES),
            )
        unk = unreconciled_unknown(ctx.store, task_id)
        if unk:
            raise AutoDispatchError(
                "OUTCOME_UNKNOWN_PENDING",
                f"turn {unk['turn_id']} ({unk['role']}) has an unreconciled OUTCOME_UNKNOWN; "
                "run `nexus recover --task` and `nexus reconcile` before snapshotting",
                turn_id=unk["turn_id"], role=unk["role"],
            )
        active = active_writer_turn(ctx.store, task_id)
        if active:
            raise AutoDispatchError("TURN_IN_FLIGHT",
                                    f"{active['role']} turn {active['turn_id']} is still {active['status']}",
                                    turn_id=active["turn_id"], role=active["role"])
        wbusy = busy_or_stopping_worker(ctx.store, task_id, CODE_WRITER_ROLES)
        if wbusy:
            code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
            raise AutoDispatchError(code, f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                    worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])
        wt = t["worktree"]
        if not Path(wt).exists():
            raise AutoDispatchError("WORKTREE_MISSING", f"task worktree {wt} does not exist", worktree=wt)
        expected_head = t["latest_snapshot_sha"] or t["base_sha"]
        parent = gitops.head_sha(wt)
        if expected_head and parent != expected_head:
            raise AutoDispatchError(
                "WRONG_BASE",
                f"worktree HEAD {parent} does not match expected commit {expected_head}",
                head=parent, expected=expected_head,
            )
        changed = gitops.changed_paths(wt)
        if not changed:
            if t["latest_snapshot_sha"]:
                if t["status"] == "RUNNING":
                    last_w = ctx.store.q1(
                        "SELECT turn_id, role, status, gate FROM turns WHERE task_id=? "
                        "AND role IN ('claude','gemini-fix') "
                        "ORDER BY COALESCE(finished_at, submitted_at) DESC, rowid DESC LIMIT 1",
                        (task_id,),
                    )
                    if not last_w or last_w["status"] != "COMPLETED":
                        raise AutoDispatchError(
                            "NO_CHANGES",
                            "no file changes since last snapshot and latest code-writer turn did not complete; "
                            "cannot infer a successful fix from failure",
                            latest_turn=last_w,
                        )
                    ctx.store.set_task_status(
                        task_id, "REVIEW_TEST",
                        reason="no file changes since last snapshot; returned to REVIEW_TEST",
                    )
                    ctx.store.notice(task_id, "snapshot_no_changes", sha=t["latest_snapshot_sha"])
                    return {
                        "ok": True, "sha": t["latest_snapshot_sha"], "new": False, "status": "REVIEW_TEST",
                        "note": "no changes since last snapshot; returned to REVIEW_TEST — fresh review/verify or decide fix required",
                    }
                return {"ok": True, "sha": t["latest_snapshot_sha"], "new": False, "status": t["status"],
                        "note": "no changes since last snapshot"}
            raise AutoDispatchError("NO_CHANGES", "the worktree has no changes to snapshot")
        fp = gitops.worktree_fingerprint(wt)
        if fp != t["attributed_fingerprint"] and not accept_unattributed:
            raise AutoDispatchError("UNATTRIBUTED_CHANGES", "the worktree changed outside recorded code-writer turns "
                                    "(Claude draft/fix turns; docs come from approved exports). Inspect the "
                                    "files; if legitimate, pass --accept-unattributed REASON", files=changed[:50])
        writer_role = _snapshot_writer_role(ctx.store, task_id)
        pol = writer_policy(ctx.cfg, writer_role)
        report = check_paths(wt, changed, pol["allow"], pol["deny"])
        ignored = gitops.ignored_new_files(wt)
        ignored_v = protected_ignored(ignored, pol["deny"])
        collisions = normcase_collisions(changed)
        all_violations = list(report["violations"]) + list(ignored_v)
        if collisions:
            all_violations.append({"path": ", ".join(collisions[0]), "reason": "CASE_COLLISION"})
        if not report["ok"] or ignored_v or collisions:
            policy_fail = (all_violations[:50], writer_role)
        else:
            docs_exported = _docs_exported_since_snapshot(ctx, t)
            docs_only = bool(t["latest_snapshot_sha"]) and set(changed) <= docs_exported
            sha = gitops.commit_all(wt, f"nexus snapshot {task_id} round {t['rounds_used']}", task_id)
            clean_fp = gitops.worktree_fingerprint(wt)
            warnings = []
            if ignored:
                warnings.append({"kind": "ignored_files_not_in_snapshot", "files": ignored[:50]})
            ctx.store.insert("snapshots", {
                "task_id": task_id, "sha": sha, "parent_sha": parent, "round": t["rounds_used"],
                "files_json": canonical_json(changed), "policy_json": canonical_json(report),
                "docs_only": 1 if docs_only else 0, "warnings_json": canonical_json(warnings), "created_at": now()})
            ctx.store.update("tasks", {"task_id": task_id}, {"latest_snapshot_sha": sha,
                                                             "attributed_fingerprint": clean_fp, "updated_at": now()})
            if accept_unattributed and fp != t["attributed_fingerprint"]:
                ctx.store.insert("decisions", {"decision_id": new_id("d"), "task_id": task_id,
                                               "decision": "accept_unattributed", "sha": sha,
                                               "reason": accept_unattributed, "payload_json": canonical_json(changed),
                                               "actor": "codex", "created_at": now()})
            if t["status"] != "REVIEW_TEST":
                ctx.store.set_task_status(task_id, "REVIEW_TEST")
            ctx.store.notice(task_id, "snapshot_created", sha=sha, files=len(changed), docs_only=docs_only)
    if policy_fail is not None:
        with ctx.store.tx():
            ctx.store.notice(task_id, "policy_violation", violations=policy_fail[0], role=policy_fail[1])
        raise AutoDispatchError("SNAPSHOT_POLICY_VIOLATION", "changed paths violate the write policy; nothing was "
                                "committed and the files were left in place", violations=policy_fail[0])
    return {"ok": True, "sha": sha, "new": True, "parent": parent, "files": changed, "docs_only": docs_only,
            "warnings": warnings,
            "next": f"nexus review prepare --task {task_id} --sha {sha}, review locally, `nexus review record`, "
                    f"and verify the same sha"}


def _docs_exported_since_snapshot(ctx: Ctx, t: dict) -> set:
    since = 0.0
    if t["latest_snapshot_sha"]:
        row = ctx.store.q1("SELECT created_at FROM snapshots WHERE task_id=? AND sha=?",
                           (t["task_id"], t["latest_snapshot_sha"]))
        since = row["created_at"] if row else 0.0
    rows = ctx.store.q("SELECT payload_json FROM notices WHERE task_id=? AND kind='docs_exported' AND created_at>=?",
                       (t["task_id"], since))
    out = set()
    for r in rows:
        out.update(json.loads(r["payload_json"]).get("files", []))
    return out


def review_checkout(ctx: Ctx, t: dict, sha: str) -> str:
    info = gitops.ensure_detached_checkout(_project_path(ctx, t), ctx.checkout_dir(t["task_id"], "review"), sha,
                                           private_refresh=False)
    return info["path"]


def prose_checkout(ctx: Ctx, t: dict, sha: str) -> str:
    """Read-only source checkout for Gemini prose/records work.

    Separate from the Codex review checkout and from the writer worktree, so
    Gemini drafts can run while Claude codes without moving either of them.
    """
    info = gitops.ensure_detached_checkout(_project_path(ctx, t), ctx.checkout_dir(t["task_id"], "prose"), sha,
                                           private_refresh=False)
    return info["path"]


# ------------------------------------------------------------- Codex review
def _review_blockers(ctx: Ctx, t: dict, sha: str) -> None:
    require_audited(t, "review")
    proj = ctx.store.q1("SELECT active, path FROM projects WHERE project_id=?", (t["project_id"],))
    if not proj or not proj["active"]:
        raise AutoDispatchError("NOT_ACTIVE", f"Nexus is not active for {proj['path'] if proj else t['project_id']}")
    if t["status"] != "REVIEW_TEST":
        raise AutoDispatchError("BAD_TASK_STATE", f"Codex review needs REVIEW_TEST, task is {t['status']}",
                                status=t["status"])
    _require_latest(t, sha)
    unk = unreconciled_unknown(ctx.store, t["task_id"])
    if unk:
        raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING",
                                f"unresolved {unk['role']} OUTCOME_UNKNOWN turn {unk['turn_id']}; reconcile first",
                                turn_id=unk["turn_id"], role=unk["role"])
    active = active_writer_turn(ctx.store, t["task_id"])
    if active:
        raise AutoDispatchError("TURN_IN_FLIGHT", f"{active['role']} turn {active['turn_id']} is {active['status']}",
                                turn_id=active["turn_id"], role=active["role"])
    wbusy = busy_or_stopping_worker(ctx.store, t["task_id"], CODE_WRITER_ROLES)
    if wbusy:
        code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
        raise AutoDispatchError(code, f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])


def review_prepare(ctx: Ctx, task_id: str, sha: str) -> dict:
    t = ctx.store.task(task_id)
    _review_blockers(ctx, t, sha)
    path = review_checkout(ctx, t, sha)
    return {"ok": True, "task_id": task_id, "sha": sha, "checkout": path, "reviewer": "codex",
            "result_schema": "review_result",
            "note": "read-only exact-SHA checkout: do not modify it. Write a review_result JSON (protocol, kind, "
                    "snapshot_sha, verdict, summary, findings) and record it",
            "next": f"nexus review record --task {task_id} --sha {sha} --result-file <path>"}


def validate_codex_review(obj, sha: str) -> list[str]:
    if not isinstance(obj, dict):
        return ["review result must be a JSON object"]
    errors = list(check("review_result", obj))
    if errors:
        return errors
    if obj["snapshot_sha"] != sha:
        errors.append(f"review is for {obj['snapshot_sha']!r}, expected {sha}")
    summary = obj.get("summary")
    if not isinstance(summary, str) or len(summary.strip()) < MIN_REVIEW_SUMMARY_CHARS:
        errors.append(f"a Codex review needs a meaningful summary (at least {MIN_REVIEW_SUMMARY_CHARS} characters)")
    if obj["verdict"] == "pass":
        material = [f["id"] for f in obj["findings"] if f["severity"] in MATERIAL_SEVERITIES]
        if material:
            errors.append("verdict 'pass' contradicts material findings (" + ", ".join(material[:10])
                          + "); use changes_requested")
    return errors


def review_record(ctx: Ctx, task_id: str, sha: str, obj) -> dict:
    """Record a local Codex review of the exact latest snapshot SHA (no model call)."""
    errors = validate_codex_review(obj, sha)
    if errors:
        raise AutoDispatchError("INVALID_REVIEW", "review result rejected", errors=errors[:20])
    checkout = ctx.checkout_dir(task_id, "review")
    review_id = new_id("r")
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        _review_blockers(ctx, t, sha)
        if not checkout.exists():
            raise AutoDispatchError("REVIEW_CHECKOUT_MISSING", "run `nexus review prepare` for this SHA first")
        head = gitops.head_sha(checkout)
        if head != sha:
            raise AutoDispatchError("REVIEW_CHECKOUT_MISMATCH",
                                    f"review checkout is at {head}, not {sha}; run `nexus review prepare` again",
                                    head=head, expected=sha)
        modified = gitops.changed_paths(checkout)
        if modified:
            raise AutoDispatchError("CHECKOUT_MODIFIED", "the read-only review checkout was modified; a review of "
                                    "modified files does not describe the snapshot", files=modified[:50])
        artifact = Path(t["shared_dir"]) / "reviews" / f"{review_id}.json"
        atomic_write_json(artifact, obj)
        ctx.store.insert("reviews", {
            "review_id": review_id, "task_id": task_id, "sha": sha, "turn_id": None,
            "verdict": obj["verdict"], "valid": 1, "findings_json": canonical_json(obj["findings"]),
            "errors_json": canonical_json([]), "created_at": now(), "reviewer": "codex"})
        ctx.store.notice(task_id, "review_recorded", review_id=review_id, sha=sha, reviewer="codex",
                         verdict=obj["verdict"], findings=len(obj["findings"]))
    return {"ok": True, "review_id": review_id, "task_id": task_id, "sha": sha, "reviewer": "codex",
            "verdict": obj["verdict"], "findings": len(obj["findings"]), "artifact": str(artifact),
            "next": (f"nexus decide --task {task_id} --decision accept --sha {sha} --reason <why> "
                     "(needs passing verification on the same sha)" if obj["verdict"] == "pass"
                     else f"nexus decide --task {task_id} --decision fix --sha {sha} --reason <why>")}


def _project_path(ctx: Ctx, t: dict) -> str:
    return ctx.store.q1("SELECT path FROM projects WHERE project_id=?", (t["project_id"],))["path"]


# -------------------------------------------------------------- verification
def verify_prepare(ctx: Ctx, task_id: str, sha: str) -> dict:
    t = ctx.store.task(task_id)
    _require_latest(t, sha)
    info = gitops.ensure_detached_checkout(_project_path(ctx, t), ctx.checkout_dir(task_id, "verify"), sha,
                                           private_refresh=True)
    return {"ok": True, "sha": sha, "checkout": info["path"], "refreshed": info["refreshed"],
            "note": "run tests inside this checkout, then `nexus verify record`"}


def verify_record(ctx: Ctx, task_id: str, sha: str, passed: bool, runner: str = "codex", command=None,
                  exit_code: int | None = None, log_path: str | None = None, note: str | None = None) -> dict:
    t = ctx.store.task(task_id)
    _require_latest(t, sha)
    if passed and exit_code is not None and not isinstance(exit_code, bool) and exit_code != 0:
        raise AutoDispatchError(
            "INVALID_TEST_RESULT",
            f"passed=true cannot be recorded with nonzero exit_code {exit_code}",
            exit_code=exit_code,
        )
    rec = {"protocol": PROTOCOL, "kind": "test_result", "task_id": task_id, "snapshot_sha": sha, "runner": runner,
           "command": command, "exit_code": exit_code, "passed": bool(passed), "log_path": log_path, "note": note}
    errors = check("test_result", rec)
    if errors:
        raise AutoDispatchError("INVALID_TEST_RESULT", "test result does not match schema", errors=errors)
    vid = new_id("v")
    with ctx.store.tx():
        ctx.store.insert("verifications", {"verify_id": vid, "task_id": task_id, "sha": sha, "runner": runner,
                                           "command_json": canonical_json(command), "exit_code": exit_code,
                                           "passed": 1 if passed else 0, "log_path": log_path,
                                           "started_at": now(), "finished_at": now(), "note": note})
        ctx.store.notice(task_id, "verification_recorded", sha=sha, passed=bool(passed), verify_id=vid)
    return {"ok": True, "verify_id": vid, **rec}


def verify_run(ctx: Ctx, task_id: str, sha: str, argv: list[str], timeout: float) -> dict:
    """Run one test command (argv, no shell) in the fixed verify checkout and record it."""
    if not argv:
        raise AutoDispatchError("EMPTY_COMMAND", "give the test command after --")
    prep = verify_prepare(ctx, task_id, sha)
    log_dir = ctx.task_dir(task_id) / "verify"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{sha[:12]}-{int(time.time() * 1000)}.log"
    started = now()
    try:
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        cp = subprocess.run(argv, cwd=prep["checkout"], capture_output=True, timeout=timeout, shell=False,
                            stdin=subprocess.DEVNULL, **kwargs)
        code = cp.returncode
        out = cp.stdout + b"\n--- stderr ---\n" + cp.stderr
    except subprocess.TimeoutExpired as exc:
        code = None
        out = (exc.stdout or b"") + b"\n--- timeout ---\n"
    except OSError as exc:
        code = None
        out = f"failed to start: {exc}".encode()
    log_path.write_bytes(out)
    rec = verify_record(ctx, task_id, sha, passed=(code == 0), runner="python", command=list(argv),
                        exit_code=code, log_path=str(log_path),
                        note=f"ran {round(now() - started, 1)}s in {prep['checkout']}")
    rec["tail"] = out[-2000:].decode("utf-8", "replace")
    return rec


# ------------------------------------------------------------------ decisions
def decide(ctx: Ctx, task_id: str, decision: str, reason: str, sha: str | None = None,
           review_id: str | None = None) -> dict:
    env = decision_envelope(task_id, decision, reason, sha, review_id)
    errors = check("decision", env)
    if errors:
        raise AutoDispatchError("INVALID_DECISION", "decision envelope rejected", errors=errors)
    result: dict = {}
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        require_audited(t, "decide")
        if decision == "fix":
            if t["status"] != "REVIEW_TEST":
                raise AutoDispatchError("BAD_TASK_STATE", "fix decisions follow review/test (REVIEW_TEST)")
            if sha:
                _require_latest(t, sha)
            elif not t["latest_snapshot_sha"]:
                raise AutoDispatchError("NO_SNAPSHOT", "no snapshot exists yet; run `nexus snapshot` first")
            if t["rounds_used"] + 1 > t["max_rounds"]:
                raise AutoDispatchError("ROUND_BUDGET_EXHAUSTED", f"{t['rounds_used']} fix rounds used of "
                                        f"{t['max_rounds']}; decide extend_rounds, block or fail",
                                        rounds_used=t["rounds_used"])
            ctx.store.update("tasks", {"task_id": task_id}, {"rounds_used": t["rounds_used"] + 1})
            ctx.store.set_task_status(task_id, "FIX_PENDING")
            result["next"] = f"nexus claude fix --task {task_id} --sha {t['latest_snapshot_sha']} --message-file <path>"
        elif decision == "accept":
            if t["status"] != "REVIEW_TEST":
                raise AutoDispatchError("BAD_TASK_STATE", f"accept requires REVIEW_TEST, task is {t['status']}",
                                        status=t["status"])
            if not sha:
                raise AutoDispatchError("SHA_REQUIRED", "accept needs --sha")
            _require_latest(t, sha)
            unk = unreconciled_unknown(ctx.store, task_id)
            if unk:
                raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING",
                                        f"unresolved OUTCOME_UNKNOWN turn {unk['turn_id']} blocks acceptance",
                                        turn_id=unk["turn_id"])
            active = active_writer_turn(ctx.store, task_id)
            if active:
                raise AutoDispatchError("TURN_IN_FLIGHT",
                                        f"{active['role']} turn {active['turn_id']} is in flight",
                                        turn_id=active["turn_id"])
            wbusy = busy_or_stopping_worker(ctx.store, task_id, CODE_WRITER_ROLES)
            if wbusy:
                code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
                raise AutoDispatchError(code, f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                        worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])
            result["gates"] = acceptance_gates(ctx, task_id, sha)
            missing = [k for k, v in result["gates"].items() if not v["ok"]]
            if missing:
                raise AutoDispatchError("ACCEPT_GATES_FAILED", "acceptance gates not satisfied: " + ", ".join(missing),
                                        gates=result["gates"])
            ctx.store.set_task_status(task_id, "MERGING")
        elif decision == "block":
            ctx.store.set_task_status(task_id, "BLOCKED", reason=reason, remember_prev=True)
        elif decision == "unblock":
            ctx.store.pop_control(task_id, ("BLOCKED",), reason=None)
        elif decision == "fail":
            ctx.store.set_task_status(task_id, "FAILED", reason=reason)
        elif decision == "extend_rounds":
            ext = int(ctx.cfg.get("tasks.extension_rounds", 2))
            base = int(ctx.cfg.get("tasks.max_rounds", 3))
            if t["max_rounds"] >= base + ext:
                raise AutoDispatchError("EXTENSION_USED", "the round extension was already granted")
            ctx.store.update("tasks", {"task_id": task_id}, {"max_rounds": t["max_rounds"] + ext})
        elif decision in ("dispute_review", "waive_review"):
            if decision == "dispute_review":
                if not review_id:
                    raise AutoDispatchError("REVIEW_ID_REQUIRED", "dispute_review needs --review-id")
                n = ctx.store.update("reviews", {"review_id": review_id, "task_id": task_id},
                                     {"disputed": 1, "dispute_reason": reason})
                if not n:
                    raise AutoDispatchError("UNKNOWN_REVIEW", f"review {review_id} not found for this task")
            elif not sha:
                raise AutoDispatchError("SHA_REQUIRED", "waive_review needs --sha")
        elif decision == "done":
            ctx.store.set_task_status(task_id, "DONE", expect="MERGING")
        elif decision == "complete":
            result["completed"] = _complete_read_only(ctx, t)
        did = new_id("d")
        ctx.store.insert("decisions", {"decision_id": did, "task_id": task_id, "decision": decision, "sha": sha,
                                       "reason": reason, "payload_json": canonical_json(env), "actor": "codex",
                                       "created_at": now()})
        ctx.store.notice(task_id, "decision", decision=decision, sha=sha, decision_id=did)
    view = task_view(ctx, task_id)
    view.update(result)
    view["decision_id"] = did
    return view


def _complete_read_only(ctx: Ctx, t: dict) -> dict:
    """Close a task whose only output is read-only text (organize/research/docs drafts).

    Refuses anything that could hide unfinished code: snapshots, pending or
    unattributed worktree changes, in-flight/unknown turns, busy workers, or
    open blocking support requests.  Must run inside the caller's transaction.
    """
    task_id = t["task_id"]
    if t["status"] not in ("QUEUED", "RUNNING"):
        raise AutoDispatchError("BAD_TASK_STATE", f"complete needs QUEUED or RUNNING, task is {t['status']}",
                                status=t["status"])
    if t["latest_snapshot_sha"] or ctx.store.q1("SELECT 1 FROM snapshots WHERE task_id=? LIMIT 1", (task_id,)):
        raise AutoDispatchError("HAS_SNAPSHOT", "this task produced a snapshot; finish it through review, "
                                "verification, accept and integrate")
    unk = unreconciled_unknown(ctx.store, task_id)
    if unk:
        raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING",
                                f"unresolved {unk['role']} OUTCOME_UNKNOWN turn {unk['turn_id']}; reconcile first",
                                turn_id=unk["turn_id"], role=unk["role"])
    active = ctx.store.q1("SELECT turn_id, role, status FROM turns WHERE task_id=? AND status IN (?,?) LIMIT 1",
                          (task_id,) + ACTIVE_TURN)
    if active:
        raise AutoDispatchError("TURN_IN_FLIGHT", f"{active['role']} turn {active['turn_id']} is {active['status']}",
                                turn_id=active["turn_id"], role=active["role"])
    wbusy = ctx.store.q1("SELECT worker_id, role, state FROM workers WHERE task_id=? AND state IN ('BUSY','STOPPING') "
                         "LIMIT 1", (task_id,))
    if wbusy:
        code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
        raise AutoDispatchError(code, f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])
    writer = ctx.store.q1("SELECT turn_id, role, status FROM turns WHERE task_id=? AND role IN ('claude','gemini-fix') "
                          "AND sent_at IS NOT NULL LIMIT 1", (task_id,))
    if writer:
        raise AutoDispatchError("CODE_WORK_PRESENT", f"code-writer turn {writer['turn_id']} ({writer['role']}, "
                                f"{writer['status']}) ran on this task; finish it through snapshot/review/verify or "
                                "decide fail/cancel", turn_id=writer["turn_id"])
    blocking = ctx.store.q1("SELECT request_id, status FROM support_requests WHERE task_id=? AND blocking=1 "
                            "AND status IN ('PENDING','CLAIMED','ROUTED','BLOCKED') LIMIT 1", (task_id,))
    if blocking:
        raise AutoDispatchError("SUPPORT_PENDING", f"blocking support request {blocking['request_id']} is "
                                f"{blocking['status']}; fulfill it, or cancel it explicitly with a reason",
                                support_id=blocking["request_id"], status=blocking["status"])
    wt = t["worktree"]
    if not Path(wt).exists():
        raise AutoDispatchError("WORKTREE_MISSING", f"task worktree {wt} does not exist", worktree=wt)
    changed = gitops.changed_paths(wt)
    if changed or gitops.head_sha(wt) != t["base_sha"]:
        raise AutoDispatchError("WORKTREE_CHANGED", "the task worktree has changes; snapshot and review them, or "
                                "inspect/cancel the task", files=changed[:50])
    if t["attributed_fingerprint"] is not None and gitops.worktree_fingerprint(wt) != t["attributed_fingerprint"]:
        raise AutoDispatchError("UNATTRIBUTED_CHANGES", "worktree state differs from the attributed state")
    unverified = ctx.store.q1("SELECT request_id FROM support_requests WHERE task_id=? AND type='image' "
                              "AND status='ROUTED' LIMIT 1", (task_id,))
    if unverified:
        raise AutoDispatchError("IMAGE_PENDING_VERIFICATION", f"image request {unverified['request_id']} was "
                                "generated but not yet verified/imported by Codex; fulfill or block it first",
                                support_id=unverified["request_id"])
    # Image turns count as output only once Codex verified and imported the artifact (FULFILLED).
    outputs = ctx.store.q(
        "SELECT turn_id, role, kind FROM turns WHERE task_id=? AND status='COMPLETED' AND ("
        "(role='gemini' AND kind IN ('organize','docs')) OR (role='gemini-research' AND kind='research') OR "
        "(role='gemini-research' AND kind='image' AND support_id IN "
        "(SELECT request_id FROM support_requests WHERE task_id=? AND status='FULFILLED')))",
        (task_id, task_id))
    if not outputs:
        raise AutoDispatchError("NO_READ_ONLY_OUTPUT", "no completed organize/docs/research turn or verified image "
                                "to complete with; "
                                "cancel the task instead if nothing was produced")
    ctx.store.set_task_status(task_id, "DONE", expect=("QUEUED", "RUNNING"),
                              reason="completed with read-only output only")
    return {"turns": [o["turn_id"] for o in outputs]}


def _is_after(cand_nid: int, cand_ts: float | None, cutoff_nid: int, cutoff_ts: float) -> bool:
    if cutoff_nid == 0 and cutoff_ts == 0.0:
        return True
    if cand_nid > 0 and cutoff_nid > 0:
        return cand_nid > cutoff_nid
    return float(cand_ts or 0.0) > cutoff_ts


def _notice_index(store: Store, task_id: str, sha: str) -> dict:
    snap_nid = 0
    dec_nids: dict[str, int] = {}
    turn_nids: dict[str, int] = {}
    review_nids: dict[str, int] = {}
    verify_nids: dict[str, int] = {}
    for n in store.q("SELECT notice_id, kind, turn_id, payload_json FROM notices WHERE task_id=? ORDER BY notice_id ASC",
                     (task_id,)):
        nid = int(n["notice_id"])
        p = json.loads(n["payload_json"] or "{}")
        nkind = n["kind"]
        if nkind == "snapshot_created" and p.get("sha") == sha:
            snap_nid = nid
        elif nkind == "decision" and p.get("decision_id"):
            dec_nids[p["decision_id"]] = nid
        elif nkind == "verification_recorded" and p.get("verify_id"):
            verify_nids[p["verify_id"]] = nid
        elif nkind == "review_recorded" and p.get("review_id"):
            review_nids[p["review_id"]] = nid
        elif nkind in ("turn_finished", "turn_rejected", "turn_outcome_unknown", "turn_queued") and n.get("turn_id"):
            turn_nids[n["turn_id"]] = nid
            if p.get("review_id"):
                review_nids[p["review_id"]] = nid
    return {"snap": snap_nid, "dec": dec_nids, "turn": turn_nids, "review": review_nids, "verify": verify_nids}


def acceptance_gates(ctx: Ctx, task_id: str, sha: str) -> dict:
    """A local Codex review PASS and verification must both pass for this exact snapshot SHA.

    No old-review inheritance (including on docs-only snapshots), any later
    verification failure on the same SHA invalidates an earlier pass, and a
    subsequent fix decision / fix attempt (any writer, including failed and
    no-change attempts) on the same SHA invalidates earlier reviews and
    verifications.  Legacy Gemini reviews, disputes and waivers stay in the
    history but never satisfy the review gate.
    """
    snap = ctx.store.q1("SELECT sha, docs_only, created_at FROM snapshots WHERE task_id=? AND sha=?", (task_id, sha))
    idx = _notice_index(ctx.store, task_id, sha)
    snap_nid = idx["snap"]
    snap_ts = float(snap["created_at"]) if snap else 0.0

    # Any fix decision after this snapshot (or fix turn targeting this SHA)
    # invalidates earlier pre-fix reviews/verifications on the same SHA.
    fix_dec = None
    for d in ctx.store.q("SELECT decision_id, sha, created_at FROM decisions WHERE task_id=? AND decision='fix' "
                         "ORDER BY created_at DESC, rowid DESC", (task_id,)):
        dnid = idx["dec"].get(d["decision_id"], 0)
        if snap and _is_after(dnid, d["created_at"], snap_nid, snap_ts):
            fix_dec = d
            break
    fix_turn = ctx.store.q1(
        "SELECT turn_id, status, gate, submitted_at, finished_at FROM turns "
        "WHERE task_id=? AND kind='fix' AND snapshot_sha=? "
        "ORDER BY COALESCE(finished_at, submitted_at) DESC, rowid DESC LIMIT 1",
        (task_id, sha),
    )
    fix_cutoff_nid = 0
    fix_cutoff_ts = 0.0
    if fix_dec:
        fix_cutoff_nid = max(fix_cutoff_nid, idx["dec"].get(fix_dec["decision_id"], 0))
        fix_cutoff_ts = max(fix_cutoff_ts, float(fix_dec["created_at"]))
    if fix_turn:
        fix_cutoff_nid = max(fix_cutoff_nid, idx["turn"].get(fix_turn["turn_id"], 0))
        fix_cutoff_ts = max(fix_cutoff_ts, float(fix_turn["finished_at"] or fix_turn["submitted_at"]))
    fix_required = bool(fix_dec or fix_turn)
    fix_attempt_ok = (not fix_required) or bool(fix_turn and fix_turn["status"] == "COMPLETED")

    # Only the latest local Codex review of this exact SHA counts.
    rev = ctx.store.q1(
        "SELECT review_id, turn_id, verdict, valid, disputed, reviewer, created_at FROM reviews "
        "WHERE task_id=? AND sha=? AND reviewer='codex' ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (task_id, sha),
    )
    legacy_reviews = ctx.store.q1("SELECT COUNT(*) AS n FROM reviews WHERE task_id=? AND sha=? AND reviewer!='codex'",
                                  (task_id, sha))["n"]
    waived = ctx.store.q1(
        "SELECT 1 FROM decisions WHERE task_id=? AND sha=? AND decision='waive_review' LIMIT 1", (task_id, sha),
    )
    rev_nid = 0
    if rev:
        rev_nid = idx["review"].get(rev["review_id"], 0) or idx["turn"].get(rev.get("turn_id") or "", 0)
    rev_fresh = bool(rev) and _is_after(rev_nid, rev["created_at"], fix_cutoff_nid, fix_cutoff_ts)
    review_ok = rev_fresh and bool(rev["valid"]) and rev["verdict"] == "pass" and not rev["disputed"]

    verifs = ctx.store.q(
        "SELECT verify_id, runner, command_json, exit_code, passed, finished_at "
        "FROM verifications WHERE task_id=? AND sha=? ORDER BY finished_at ASC, rowid ASC",
        (task_id, sha),
    )
    latest_by_cmd: dict[str | None, dict] = {}
    for v in verifs:
        latest_by_cmd[v["command_json"]] = v
    failed_latest = [
        {"verify_id": v["verify_id"], "command": json.loads(v["command_json"] or "null"), "exit_code": v["exit_code"]}
        for v in latest_by_cmd.values()
        if not v["passed"] or (v["exit_code"] is not None and v["exit_code"] != 0)
    ]
    # After a fix decision/attempt every check's latest run must postdate it: an older
    # pass of a command that was not re-run cannot vouch for the post-fix state.
    stale_latest = [
        {"verify_id": v["verify_id"], "command": json.loads(v["command_json"] or "null")}
        for v in latest_by_cmd.values()
        if fix_required and not _is_after(idx["verify"].get(v["verify_id"], 0), v["finished_at"],
                                          fix_cutoff_nid, fix_cutoff_ts)
    ]
    verify_ok = bool(verifs) and not failed_latest and not stale_latest
    latest_v = verifs[-1] if verifs else None
    # Unresolved blocking support blocks acceptance: open (e.g. a ROUTED image awaiting Codex artifact
    # verification) or BLOCKED (a required result failed). Only FULFILLED or an explicit CANCELED resolves it.
    open_blocking = ctx.store.q(
        "SELECT request_id, type, status FROM support_requests WHERE task_id=? AND blocking=1 "
        "AND status IN ('PENDING','CLAIMED','ROUTED','BLOCKED') ORDER BY created_at", (task_id,))
    return {
        "support": {"ok": not open_blocking, "open_blocking": open_blocking},
        "snapshot": {"ok": bool(snap), "sha": sha},
        "fix_attempt": {
            "ok": fix_attempt_ok,
            "required": fix_required,
            "turn_id": fix_turn["turn_id"] if fix_turn else None,
            "status": fix_turn["status"] if fix_turn else None,
        },
        "review": {"ok": review_ok, "review_sha": sha, "review": rev, "reviewer": "codex",
                   "fresh": rev_fresh, "waived": False, "waiver_ignored": bool(waived),
                   "legacy_reviews_ignored": int(legacy_reviews)},
        "verification": {
            "ok": verify_ok,
            "verify_id": latest_v["verify_id"] if (verify_ok and latest_v) else None,
            "checks": len(latest_by_cmd),
            "failed_checks": failed_latest,
            "stale_checks": stale_latest,
        },
    }


def integrate(ctx: Ctx, task_id: str, sha: str, apply: bool) -> dict:
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        _require_latest(t, sha)
        if t["status"] != "MERGING":
            raise AutoDispatchError("BAD_TASK_STATE",
                                    f"integration needs an accepted task (MERGING), task is {t['status']}")
        unk = unreconciled_unknown(ctx.store, task_id)
        if unk:
            raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING",
                                    f"unresolved OUTCOME_UNKNOWN turn {unk['turn_id']} blocks integration",
                                    turn_id=unk["turn_id"])
        active = active_writer_turn(ctx.store, task_id)
        if active:
            raise AutoDispatchError("TURN_IN_FLIGHT",
                                    f"{active['role']} turn {active['turn_id']} is in flight",
                                    turn_id=active["turn_id"])
        wbusy = busy_or_stopping_worker(ctx.store, task_id, CODE_WRITER_ROLES)
        if wbusy:
            code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
            raise AutoDispatchError(code, f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                    worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])
        gates = acceptance_gates(ctx, task_id, sha)
        missing = [k for k, v in gates.items() if not v["ok"]]
        if missing:
            raise AutoDispatchError("ACCEPT_GATES_FAILED",
                                    "acceptance gates not satisfied before integration: " + ", ".join(missing),
                                    gates=gates)
        project = _project_path(ctx, t)
        head = gitops.head_sha(project)
        ref = gitops.current_ref(project)
        checks = {"base_unchanged": head == t["base_sha"], "same_branch": ref == t["base_ref"],
                  "snapshot_descends_from_base": gitops.is_ancestor(project, t["base_sha"], sha)}
        dirty = gitops.changed_paths(project)
        touched = gitops.diff_names(project, t["base_sha"], sha)
        overlap = sorted(set(dirty) & set(touched))
        checks["no_overlap_with_uncommitted_user_changes"] = not overlap
        plan = {"project": project, "head": head, "ref": ref, "base_sha": t["base_sha"], "target_sha": sha,
                "files": touched, "user_dirty_files": dirty, "overlap": overlap, "checks": checks, "gates": gates,
                "method": "git merge --ff-only (no push, no stash, no reset)"}
        if not all(checks.values()):
            plan["ok"] = False
            plan["reason"] = ("base moved or user changes overlap; integration needs an explicit decision "
                              "(e.g. create a new task on the updated base)")
            return plan
        if not apply:
            plan["ok"] = True
            plan["applied"] = False
            return plan
        gitops.ff_merge(project, sha)
        ctx.store.set_task_status(task_id, "DONE", expect="MERGING")
        ctx.store.notice(task_id, "integrated", sha=sha, project=project)
        plan.update(ok=True, applied=True, new_head=gitops.head_sha(project))
        return plan


# -------------------------------------------------------------------- docs
def docs_apply(ctx: Ctx, task_id: str, turn_id: str) -> dict:
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        require_audited(t, "docs apply")
        if t["status"] not in DOCS_APPLY_STATES:
            raise AutoDispatchError("BAD_TASK_STATE", f"docs_apply is not allowed while task is {t['status']}",
                                    status=t["status"], allowed=sorted(DOCS_APPLY_STATES))
        proj = ctx.store.q1("SELECT active FROM projects WHERE project_id=?", (t["project_id"],))
        if not proj or not proj["active"]:
            raise AutoDispatchError("NOT_ACTIVE", "Nexus is not active for this project; run `nexus activate` first")
        turn = ctx.store.q1("SELECT * FROM turns WHERE turn_id=? AND task_id=?", (turn_id, task_id))
        if not turn or turn["kind"] != "docs" or turn["status"] != "COMPLETED":
            raise AutoDispatchError("BAD_TURN", "docs_apply needs a COMPLETED docs turn of this task")
        proposal_path = ctx.task_dir(task_id) / "docs" / f"{turn_id}.json"
        if not proposal_path.is_file():
            raise AutoDispatchError("NO_PROPOSAL", "that docs turn produced no valid docs_export proposal")
        proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
        errors = check("docs_export", proposal)
        if errors:
            raise AutoDispatchError("INVALID_DOCS_EXPORT", "docs proposal does not match schema", errors=errors)
        unk = unreconciled_writer_unknown(ctx.store, task_id)
        if unk:
            raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING",
                                    f"unresolved {unk['role']} OUTCOME_UNKNOWN turn {unk['turn_id']}; reconcile first",
                                    turn_id=unk["turn_id"], role=unk["role"])
        active = active_writer_turn(ctx.store, task_id)
        if active:
            raise AutoDispatchError("TURN_IN_FLIGHT",
                                    f"a code writer turn ({active['role']} {active['turn_id']}) is running; export docs between turns",
                                    turn_id=active["turn_id"], role=active["role"])
        wbusy = busy_or_stopping_worker(ctx.store, task_id, CODE_WRITER_ROLES)
        if wbusy:
            code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
            raise AutoDispatchError(code, f"{wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                    worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])
        wt = t["worktree"]
        if gitops.worktree_fingerprint(wt) != t["attributed_fingerprint"]:
            raise AutoDispatchError("UNATTRIBUTED_CHANGES", "worktree changed outside recorded turns; resolve first")
        paths = [f["path"] for f in proposal["files"]]
        pol = ctx.cfg.get("policy.gemini_docs")
        report = check_paths(wt, paths, pol["allow"], pol["deny"])
        if not report["ok"]:
            raise AutoDispatchError("DOCS_POLICY_VIOLATION", "proposed paths are outside the documentation allowlist",
                                    violations=report["violations"])
        # Duplicate or case-colliding entries would make the write order decide the result: refuse
        # them (portably, case-insensitively) before anything is written.
        rels = [normalize_rel(p) or p for p in paths]
        groups: dict[str, list[str]] = {}
        for raw, rel in zip(paths, rels):
            groups.setdefault(rel.lower(), []).append(raw)
        dups = [g for g in groups.values() if len(g) > 1]
        if dups:
            raise AutoDispatchError("DOCS_DUPLICATE_PATH", "the proposal names the same file more than once "
                                    "(exactly or differing only in case/separators); request a corrected proposal",
                                    collisions=dups[:20])
        pending = {_path_key(p): p for p in gitops.changed_paths(wt)}
        clash = sorted(r for r in rels if _path_key(r) in pending)
        if clash:
            raise AutoDispatchError("DOCS_CONFLICT", "files have uncommitted changes from another role", files=clash,
                                    worktree_files=sorted(pending[_path_key(r)] for r in clash))
        source_sha = _docs_source_sha(turn)
        stale = _docs_stale_paths(ctx, t, source_sha, rels)
        if stale:
            raise AutoDispatchError(
                "DOCS_STALE_SOURCE",
                f"the proposal was drafted from {source_sha}, but these files changed since then; request an updated "
                "docs proposal from the current source instead of overwriting newer content",
                source_sha=source_sha, files=[p for p, _ in stale][:50], worktree_files=[w for _, w in stale][:50])
        for f, rel in zip(proposal["files"], rels):
            atomic_write_text(Path(wt) / rel, f["content"])
        fp = gitops.worktree_fingerprint(wt)
        ctx.store.update("tasks", {"task_id": task_id}, {"attributed_fingerprint": fp, "updated_at": now()})
        if t["status"] == "QUEUED":  # docs-only task: exported files now await an explicit snapshot
            ctx.store.set_task_status(task_id, "RUNNING", reason=None)
        ctx.store.notice(task_id, "docs_exported", turn_id, files=report["allowed"], source_sha=source_sha)
    return {"ok": True, "files": report["allowed"], "source_sha": source_sha,
            "next": f"nexus snapshot --task {task_id}, then Codex review and verify the new snapshot SHA"}


def _docs_source_sha(turn: dict) -> str:
    """SHA of the read-only checkout the docs proposal was drafted from."""
    ctx_json = json.loads(turn.get("context_json") or "{}")
    src = ctx_json.get("source_sha") or turn.get("snapshot_sha")
    if not src:
        raise AutoDispatchError("DOCS_SOURCE_UNKNOWN", "this docs turn has no recorded source SHA; request a new "
                                "docs proposal", turn_id=turn["turn_id"])
    return src


_CASE_INSENSITIVE_FS = os.name == "nt" or sys.platform == "darwin"


def _path_key(rel: str) -> str:
    """Comparison key for repo-relative paths with the platform's filename case semantics."""
    key = (normalize_rel(rel) or rel).replace("\\", "/")
    return key.lower() if _CASE_INSENSITIVE_FS else key


def _docs_stale_paths(ctx: Ctx, t: dict, source_sha: str, paths: list[str]) -> list[tuple[str, str]]:
    """(proposed, worktree) path pairs whose worktree content differs from the proposal's source.

    The source must belong to this task's history (base or a snapshot that is an
    ancestor of the worktree HEAD); git compares the source commit with the
    working tree, so committed and uncommitted later edits both count.
    """
    wt = t["worktree"]
    known = source_sha == t["base_sha"] or bool(
        ctx.store.q1("SELECT 1 FROM snapshots WHERE task_id=? AND sha=?", (t["task_id"], source_sha)))
    if not known or not gitops.is_ancestor(wt, source_sha, gitops.head_sha(wt)):
        raise AutoDispatchError("DOCS_STALE_SOURCE", f"proposal source {source_sha} is not in this task's history",
                                source_sha=source_sha)
    if not paths:
        return []
    # Whole-tree diff (no pathspecs, so proposed names are never glob-interpreted).
    diff = gitops.git(["diff", "--name-only", "-z", source_sha], wt)
    moved = {_path_key(p): p for p in diff.split("\0") if p}
    moved.update({_path_key(p): p for xy, p in gitops.status_entries(wt) if xy == "??"})
    return sorted((p, moved[_path_key(p)]) for p in paths if _path_key(p) in moved)


# ------------------------------------------------------------------ controls
def pause(ctx: Ctx, task_id: str, reason: str) -> dict:
    ctx.store.set_task_status(task_id, "PAUSED", reason=reason, remember_prev=True)
    return {"ok": True, "status": "PAUSED", "note": "no new turns are sent; an in-flight turn finishes"}


def resume(ctx: Ctx, task_id: str) -> dict:
    allowed = ("PAUSED", "MANUAL", "BLOCKED") if is_thin(ctx.store.task(task_id)) else ("PAUSED", "MANUAL")
    target = ctx.store.pop_control(task_id, allowed, reason=None)
    return {"ok": True, "status": target}


def cancel(ctx: Ctx, task_id: str, reason: str) -> dict:
    with ctx.store.tx():
        ctx.store.set_task_status(task_id, "CANCELED", reason=reason)
        ctx.store.ex("UPDATE turns SET status='CANCELED', gate='CANCELED', finished_at=?, error=? "
                     "WHERE task_id=? AND status='QUEUED'", (now(), "canceled before delivery", task_id))
        ctx.store.ex("UPDATE commands SET status='CANCELED', finished_at=? WHERE task_id=? AND status='PENDING'",
                     (now(), task_id))
        cmd = queue_command(ctx.store, "cancel_task", task_id, {"reason": reason})
    return {"ok": True, "status": "CANCELED", "command": cmd,
            "note": "owned worker process trees are stopped; partial file changes stay in the worktree",
            "worktree": ctx.store.task(task_id)["worktree"]}


def manual(ctx: Ctx, task_id: str, reason: str) -> dict:
    with ctx.store.tx():
        ctx.store.set_task_status(task_id, "MANUAL", reason=reason, remember_prev=True)
        queue_command(ctx.store, "stop_workers", task_id, {"task_id": task_id, "graceful": True})
    sessions = ctx.store.q("SELECT role, provider, provider_session_id, cwd FROM sessions WHERE task_id=?", (task_id,))
    if is_thin(ctx.store.task(task_id)):
        return {"ok": True, "status": "MANUAL", "sessions": sessions,
                "note": "workers stop after any in-flight turn; preserve partial changes, then resume the "
                        "session and send only the remaining work"}
    return {"ok": True, "status": "MANUAL", "sessions": sessions,
            "note": "automation released: workers stop after any in-flight turn. Changes you make by hand are "
                    "unattributed; resume the task first, then `nexus snapshot --accept-unattributed REASON` records them."}


# ----------------------------------------------------------------- recovery
def recover_view(ctx: Ctx, task_id: str) -> dict:
    t = ctx.store.task(task_id)
    unknown = ctx.store.q("SELECT * FROM turns WHERE task_id=? AND status='OUTCOME_UNKNOWN'", (task_id,))
    changed = gitops.changed_paths(t["worktree"]) if Path(t["worktree"]).exists() else []
    out = []
    for u in unknown:
        events = ctx.store.q("SELECT kind, subtype, summary FROM events WHERE turn_id=? ORDER BY event_pk DESC LIMIT 8",
                             (u["turn_id"],))
        out.append({"turn_id": u["turn_id"], "role": u["role"], "kind": u["kind"], "acked": bool(u["acked"]),
                    "reconciled_as": u["reconciled_as"], "error": u["error"], "last_events": events})
    if is_thin(t):
        for item, turn in zip(out, unknown):
            if turn["role"] in CODE_WRITER_ROLES:
                try:
                    delta = check_turn_delta(ctx, t, turn_context(turn).get("baseline"), turn["role"])
                    item["changed_files"] = delta["changed"]
                    item["violations"] = delta["violations"]
                except AutoDispatchError as exc:
                    item["inspection_error"] = exc.to_dict()
    return {"ok": True, "task_id": task_id, "status": t["status"], "unknown_turns": out,
            "worktree_changes": changed,
            "attributed": None if is_thin(t) else gitops.worktree_fingerprint(t["worktree"]) == t["attributed_fingerprint"]
            if Path(t["worktree"]).exists() else None,
            "guidance": "acked=true means the provider received the message. Inspect worktree_changes, then "
                        "`nexus reconcile --turn ID --as completed|failed|abandoned`. Nothing is replayed automatically; "
                        "a follow-up turn resumes the same session and should describe only what remains."}


def _interrupted_group(store: Store, task: dict, turn: dict) -> tuple[dict, frozenset[str]]:
    """Identify delivered inputs of one interrupted writer, not pending appends.

    A stopped controller may leave no result file. Only the recorded delivery
    link within the same native run can associate a child with the root baseline.
    """
    if (not is_thin(task) or turn["role"] != "claude" or turn["kind"] != "code"
            or not turn["worker_id"] or turn["session_pk"] is None):
        return turn, frozenset()
    root_id = turn_context(turn).get("joined_to", turn["turn_id"])
    rows = store.q(
        "SELECT turn_id, context_json FROM turns WHERE task_id=? AND role='claude' AND kind='code' "
        "AND worker_id=? AND session_pk=? AND result_path IS ? AND status='OUTCOME_UNKNOWN'",
        (turn["task_id"], turn["worker_id"], turn["session_pk"], turn["result_path"]))
    root = next((row for row in rows if row["turn_id"] == root_id), None)
    if not root or "joined_to" in turn_context(root):
        return turn, frozenset()
    group = {root_id}
    for row in rows:
        ctx = turn_context(row)
        if ctx.get("delivery") == "streaming_input" and ctx.get("joined_to") == root_id:
            group.add(row["turn_id"])
    if turn["turn_id"] not in group:
        return turn, frozenset()
    return root, frozenset(group)


def reconcile(ctx: Ctx, turn_id: str, as_: str, note: str) -> dict:
    if as_ not in ("completed", "failed", "abandoned"):
        raise AutoDispatchError("BAD_RECONCILE", "--as must be completed, failed or abandoned")
    with ctx.store.tx():
        turn = ctx.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
        if not turn or turn["status"] != "OUTCOME_UNKNOWN":
            raise AutoDispatchError("BAD_TURN", "only OUTCOME_UNKNOWN turns can be reconciled")
        if turn["reconciled_as"] is not None:
            raise AutoDispatchError("ALREADY_RECONCILED",
                                    f"turn {turn_id} was already reconciled as {turn['reconciled_as']}")
        t = ctx.store.task(turn["task_id"])
        attributed = False
        if turn["role"] in CODE_WRITER_ROLES:
            owner, group = _interrupted_group(ctx.store, t, turn)
            conflict = workspace_writer_conflict(ctx.store, t, exclude_turn_id=turn_id,
                                                 reconcile_group=group)
            if conflict:
                raise AutoDispatchError(conflict["conflict"],
                                        "cannot reconcile while another writer owns this workspace", conflict=conflict)
            active = active_writer_turn(ctx.store, t["task_id"])
            if active:
                raise AutoDispatchError("TURN_IN_FLIGHT",
                                        f"cannot reconcile while {active['role']} turn {active['turn_id']} is {active['status']}",
                                        turn_id=active["turn_id"], role=active["role"])
            wbusy = busy_or_stopping_worker(ctx.store, t["task_id"], CODE_WRITER_ROLES)
            if wbusy:
                code = "WORKER_STOPPING" if wbusy["state"] == "STOPPING" else "TURN_IN_FLIGHT"
                raise AutoDispatchError(code,
                                        f"cannot reconcile while {wbusy['role']} worker {wbusy['worker_id']} is {wbusy['state']}",
                                        worker_id=wbusy["worker_id"], role=wbusy["role"], state=wbusy["state"])
            if as_ == "completed" and Path(t["worktree"]).exists():
                if is_thin(t):  # judge only this turn's delta, never the user's pre-existing changes
                    chk = check_turn_delta(ctx, t, turn_context(owner).get("baseline"), turn["role"])
                else:
                    chk = check_writer_outputs(ctx, t, turn["role"], expected_head=writer_expected_head(t, turn))
                if not chk["ok"]:
                    raise AutoDispatchError(
                        "POLICY_VIOLATION",
                        "cannot reconcile writer turn as completed while unauthorized writes or shared-dir changes exist; "
                        "revert them or reconcile as failed/abandoned",
                        violations=chk["violations"][:20],
                        shared_dir_changes=chk["shared_dir_changes"][:20],
                        review_checkout_changes=chk["review_checkout_changes"][:20],
                        case_collisions=chk["case_collisions"][:10],
                    )
                if not is_thin(t):
                    ctx.store.update("tasks", {"task_id": t["task_id"]},
                                     {"attributed_fingerprint": gitops.worktree_fingerprint(t["worktree"]),
                                      "updated_at": now()})
                    attributed = True
        ctx.store.update("turns", {"turn_id": turn_id}, {"reconciled_as": as_, "reconcile_note": note})
        if (turn["role"] in CODE_WRITER_ROLES and turn["kind"] == "fix" and as_ in ("failed", "abandoned")
                and t["status"] == "RUNNING" and not unreconciled_unknown(ctx.store, t["task_id"])):
            ctx.store.set_task_status(
                t["task_id"], "FIX_PENDING",
                reason=f"{turn['role']} fix reconciled as {as_}; clean worktree if needed and retry explicitly",
            )
        ctx.store.notice(t["task_id"], "turn_reconciled", turn_id, reconciled_as=as_, role=turn["role"],
                         attributed=attributed)
        result = {"ok": True, "turn_id": turn_id, "reconciled_as": as_, "attributed": attributed}
        if (turn["gate"] == "FAIL_QUOTA" and t["status"] == "PAUSED" and is_thin(t)
                and not unreconciled_unknown(ctx.store, t["task_id"])):
            result.update(status="PAUSED", next=(
                f"When capacity and authorization permit, use `nexus resume --task {t['task_id']}` "
                "before new work. Never replay automatically."))
    return result


def file_digest(path: str) -> str | None:
    try:
        return sha256_file(path)
    except OSError:
        return None
