"""Thin default delegation: `nexus delegate code|record`.

The normal Codex flow with author substitution only.  Claude authors product code
and tests, and performs its own verification, directly in the current project workspace (no task worktree, snapshot,
review JSON, verification registry, acceptance, integration or commit); Gemini
writes prose/records text once from caller-supplied verified facts and returns it
for Codex to apply after review.  Everything reuses the existing Store, controller,
PersistentWorker, adapters, session resume and preflight; a thin "session" is a
task row with mode='thin' whose worktree is the project root itself.

A provider completion may include that provider's checks; it is not Codex review
or acceptance. Codex retains final completion judgment.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from . import gitops, preflight, review
from .policy import check_paths, normcase_collisions, protected_ignored
from .procutil import process_identity, same_process_alive
from .store import TERMINAL_TURN
from .tasks import (CODE_WRITER_ROLES, KIND_STATES, ROLES, Ctx, activate, is_thin, project_id_for, queue_command,
                    queued_wait_reason, shared_changes, unreconciled_unknown, workspace_key,
                    workspace_writer_conflict, writer_policy)
from .util import AutoDispatchError, atomic_write_text, clip, new_id, new_uuid, now, read_json, sha256_text

ROLE_FOR = {"code": "claude", "record": "gemini", "research": "gemini-research"}
EVIDENCE_KINDS = ("record", "research")
RESPONSE_CHARS = 4000
PROGRESS_EVERY_S = 60.0
MAX_CONTROLLER_RESTARTS = 2


# ------------------------------------------------------------- waiter liveness
def turn_context(turn: dict | None) -> dict:
    try:
        obj = json.loads((turn or {}).get("context_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}


def waiter_alive(context: dict) -> bool | None:
    """True/False for the recorded `nexus delegate` process; None when none was recorded."""
    w = context.get("waiter")
    if not isinstance(w, dict) or not w.get("pid"):
        return None
    if w.get("released") or not w.get("identity"):
        return False
    try:
        if not same_process_alive(int(w["pid"]), w["identity"]):
            return False
        caller = context.get("caller")
        return (same_process_alive(int(caller["pid"]), caller["identity"])
                if isinstance(caller, dict) else True)
    except (TypeError, ValueError, KeyError):
        return False


# ------------------------------------------------- dirty-workspace attribution
def _head(root: str) -> str | None:
    return gitops.git(["rev-parse", "-q", "--verify", "HEAD"], root, check=False).strip() or None


def capture_baseline(root: str, deny: list[str]) -> dict:
    """Pre-turn state of the user's workspace: content ids of every already-dirty path
    (tracked and untracked), staged index entries, protected ignored files, plus HEAD."""
    changed = gitops.changed_paths(root)
    prot = sorted({v["path"] for v in protected_ignored(gitops.ignored_new_files(root), deny)})
    head = _head(root)
    return {
        "head": head,
        "dirty": gitops.blob_hashes(root, changed),
        "index_base": head,
        "index": gitops.index_entries(root, head),
        "protected_ignored": gitops.blob_hashes(root, prot),
    }


def _review_signals(rel: str, data: bytes) -> tuple[bool, bool]:
    return review.signals(rel, data)[:2]


def _dialog_reentry(rel: str, data: bytes) -> bool:
    return _review_signals(rel, data)[0]


def turn_delta(root: str, baseline: dict, deny: list[str], *, review: bool = False) -> dict:
    """Paths this turn changed relative to its baseline (pre-existing dirt is not attributed)."""
    base = baseline.get("dirty") or {}
    now_changed = set(gitops.changed_paths(root))
    from .review import ReviewRanges, signals

    dialog = sync = layout = persisted = False
    anchors = ReviewRanges()

    def observe(path: str, digest: str, data: bytes) -> None:
        nonlocal dialog, sync, layout, persisted
        if path not in now_changed or digest == base.get(path):
            return
        complete = dialog and sync and layout and persisted
        if not complete or anchors.needs_write(data):
            paired, observed, scaled, stored = signals(path, data, anchors=anchors)
            dialog |= paired
            sync |= observed
            layout |= scaled
            persisted |= stored

    cur = gitops.blob_hashes(root, sorted(now_changed | set(base)), observe=observe if review else None)
    changed = sorted(p for p, digest in cur.items()
                     if p not in base or p not in now_changed or digest != base[p])
    staged_changed: list[str] = []
    if "index" in baseline:
        idx_base = baseline.get("index") or {}
        idx_now = gitops.index_entries(root, baseline.get("index_base"))
        staged_changed = sorted(
            p for p in (set(idx_base) | set(idx_now))
            if idx_base.get(p) != idx_now.get(p)
        )
    pbase = baseline.get("protected_ignored") or {}
    prot_now = {v["path"] for v in protected_ignored(gitops.ignored_new_files(root), deny)}
    pcur = gitops.blob_hashes(root, sorted(prot_now | set(pbase)))
    protected = [{"path": p, "reason": "DENIED_IGNORED_PATH"} for p, digest in sorted(pcur.items())
                 if p not in pbase or digest != pbase[p]]
    return {"changed": changed, "staged_changed": staged_changed, "protected": protected,
            "head": _head(root), "dialog_reentry": dialog, "client_sync": sync,
            "text_layout": layout, "stored_records": persisted, **({"review_ranges": list(anchors)} if anchors else {})}


def check_turn_delta(ctx: Ctx, t: dict, baseline: dict | None, role: str, *, review: bool = False) -> dict:
    root = t["worktree"]
    pol = writer_policy(ctx.cfg, role)
    d = turn_delta(root, baseline or {}, pol["deny"], review=review)
    all_changed = sorted(set(d["changed"]) | set(d["staged_changed"]))
    rep = check_paths(root, all_changed, pol["allow"], pol["deny"])
    violations = list(rep["violations"]) + d["protected"]
    for p in d["staged_changed"]:
        violations.append({"path": p, "reason": "INDEX_CHANGED"})
    if baseline is None:
        violations.append({"path": "", "reason": "NO_BASELINE (every dirty path is attributed to this turn)"})
    elif baseline.get("head") != d["head"]:
        violations.append({"path": ".git/HEAD", "reason": f"HEAD_MOVED ({(baseline.get('head') or '')[:12]} -> "
                                                          f"{(d['head'] or '')[:12]})"})
    shared = shared_changes(ctx, t["task_id"])
    collisions = normcase_collisions(all_changed)
    return {"ok": not violations and not shared and not collisions, "changed": all_changed,
            "staged_changed": d["staged_changed"],
            "violations": violations, "shared_dir_changes": shared, "review_checkout_changes": [],
            "review_ranges": d.get("review_ranges"),
            "case_collisions": collisions, "dialog_reentry": d["dialog_reentry"],
            "client_sync": d["client_sync"], "text_layout": d["text_layout"], "stored_records": d["stored_records"]}


# ------------------------------------------------------------ session + turns
def create_session(ctx: Ctx, project: str, first_message: str, title: str | None = None) -> dict:
    root = gitops.repo_root(project)
    pid = project_id_for(root)
    proj = ctx.store.q1("SELECT * FROM projects WHERE project_id=?", (pid,))
    if proj is None:
        activate(ctx, root, None)
        proj = ctx.store.q1("SELECT * FROM projects WHERE project_id=?", (pid,))
    elif not proj["active"]:
        raise AutoDispatchError("NOT_ACTIVE", f"Nexus was deactivated for {root}; run `nexus activate --project "
                                f"{root}` to use it again")
    prof = ctx.cfg.profile(proj["profile"])
    task_id = new_id("t")
    shared = ctx.task_dir(task_id) / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    raw_path = shared / "request.raw.txt"
    atomic_write_text(raw_path, first_message)
    with ctx.store.tx():
        ctx.store.insert("tasks", {
            "task_id": task_id, "project_id": pid, "parent_id": None, "title": title, "status": "QUEUED",
            "profile": prof["name"], "request_hash": sha256_text(first_message), "raw_request_path": str(raw_path),
            "base_sha": _head(root) or "", "base_ref": gitops.current_ref(root), "branch": "",
            "worktree": root, "shared_dir": str(shared), "dirty_policy": "preserve", "dirty_fingerprint": None,
            "attributed_fingerprint": None, "max_rounds": int(ctx.cfg.get("tasks.max_rounds", 3)),
            "created_at": now(), "updated_at": now(), "mode": "thin"})
        ctx.store.notice(task_id, "task_created", mode="thin", worktree=root, profile=prof["name"])
    return ctx.store.task(task_id)


def validate_record_mode(ctx: Ctx, task: dict, context_only: bool, *, role: str = "gemini",
                         exclude_turn_id: str | None = None) -> None:
    """A Gemini conversation keeps its original read scope, including queued turns."""
    from .record_context import reader_directory
    rname = "research-reader" if role == "gemini-research" else "record-reader"
    kind = "research" if role == "gemini-research" else "record"
    reader = reader_directory(ctx, task, name=rname) if context_only else str(ctx.task_dir(task["task_id"]) / rname)
    session = ctx.store.q1("SELECT cwd FROM sessions WHERE task_id=? AND role=?", (task["task_id"], role))
    if session:
        established = workspace_key(session["cwd"]) == workspace_key(reader)
        if established != context_only:
            raise AutoDispatchError("RECORD_CONTEXT_MODE", "this Gemini session has a different read scope; "
                                    "continue with its original --context-only setting or start a new session")
    previous = ctx.store.q("SELECT turn_id,context_json FROM turns WHERE task_id=? AND role=? "
                           "AND kind=? AND (status IN ('QUEUED','SENT') OR sent_at IS NOT NULL)",
                           (task["task_id"], role, kind))
    for turn in previous:
        if turn["turn_id"] != exclude_turn_id and (turn_context(turn).get("record_context_only") is True) != context_only:
            raise AutoDispatchError("RECORD_CONTEXT_MODE", "a pending or delivered turn has a different read scope; "
                                    "do not change scope within this Gemini conversation")


def _record_ready(ctx: Ctx, root: str, since: int | None = None) -> None:
    """Check before reading and again under the submission lock, without locking Git I/O."""
    conflict = workspace_writer_conflict(ctx.store, {"worktree": root})
    if conflict:
        if conflict["conflict"] == "OUTCOME_UNKNOWN_PENDING":
            raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING", "reconcile the workspace writer before recording",
                                    turn_id=conflict["turn_id"])
        raise AutoDispatchError("CONTEXT_IN_FLIGHT", "wait for the workspace writer before collecting evidence",
                                task_id=conflict["task_id"])
    if since is None:
        return
    # A writer may already have finished during capture or provider preflight.
    changed = ctx.store.q(
        "SELECT DISTINCT t.worktree FROM notices n JOIN tasks t ON t.task_id=n.task_id "
        "LEFT JOIN turns u ON u.turn_id=n.turn_id WHERE n.notice_id>? AND "
        "(n.kind='record_applied' OR (n.kind IN ('turn_sent','turn_finished','turn_outcome_unknown') "
        "AND u.role IN ('claude','gemini-fix')))", (since,))
    if changed:
        key = workspace_key(root)
        if any(workspace_key(row["worktree"]) == key for row in changed):
            raise AutoDispatchError("CONTEXT_STALE", "workspace changed during capture; verify and collect fresh evidence")


def submit(ctx: Ctx, task_id: str, kind: str, message: str, *, waiter_pid: int | None = None,
           parent: tuple[int, str] | None = None, context_sources: list[dict] | None = None,
           context_only: bool = False, structured: bool = False, evidence_since: int | None = None) -> str:
    """Queue one thin turn with its waiting process recorded; returns the turn id."""
    if kind not in ROLE_FOR:
        raise AutoDispatchError("BAD_KIND", f"delegate kind must be one of {sorted(ROLE_FOR)}")
    role = ROLE_FOR[kind]
    if not message.strip():
        raise AutoDispatchError("EMPTY_MESSAGE", "the message is empty")
    if context_sources and kind not in EVIDENCE_KINDS:
        raise AutoDispatchError("BAD_CONTEXT_KIND", "context files are only supported for delegate record/research")
    if context_only and kind not in EVIDENCE_KINDS:
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--context-only is only supported for delegate record/research")
    if structured and kind != "record":
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--structured is only supported for delegate record")
    if context_only and not context_sources:
        raise AutoDispatchError("CONTEXT_REQUIRED",
                                "--context-only requires a file, a Git diff or a record excerpt")
    pid = waiter_pid or os.getpid()
    waiter = {"pid": pid, "identity": process_identity(pid)}
    context = {"waiter": waiter}
    if kind in EVIDENCE_KINDS:
        context["record_context_only"] = bool(context_only)
    if kind == "record":
        context["record_structured"] = bool(structured)
    if parent:
        context["caller"] = {"pid": parent[0], "identity": parent[1]}
    if waiter_alive(context) is not True:
        raise AutoDispatchError("OWNER_INVALID", "delegate needs a live waiting process and caller")
    with ctx.store.tx():
        t = ctx.store.task(task_id)
        if not is_thin(t):
            raise AutoDispatchError("NOT_THIN_SESSION", f"{task_id} is an audited task; use the audited commands "
                                    "(`nexus claude|gemini ... --task`) for it", task_id=task_id)
        proj = ctx.store.q1("SELECT active FROM projects WHERE project_id=?", (t["project_id"],))
        if not proj or not proj["active"]:
            raise AutoDispatchError("NOT_ACTIVE", f"Nexus is not active for {t['worktree']}")
        if t["status"] not in KIND_STATES[kind]:
            raise AutoDispatchError("BAD_TASK_STATE", f"thin session {task_id} is {t['status']}" + (
                f"; `nexus resume --task {task_id}` first" if t["status"] == "PAUSED" else
                f"; see `nexus recover --task {task_id}`"), status=t["status"])
        active = ctx.store.q1("SELECT * FROM turns WHERE task_id=? AND role=? AND status IN "
                              "('QUEUED','SENT') ORDER BY submitted_at, turn_id", (task_id, role))
        append_to = None
        if kind == "code" and active and active["kind"] == "code":
            append_to = turn_context(active).get("joined_to") or active["turn_id"]
            context["append_to"] = append_to
        if role in CODE_WRITER_ROLES:
            c = workspace_writer_conflict(ctx.store, t)
            same_writer = (append_to and c and c["conflict"] == "WRITER_IN_FLIGHT"
                           and c["task_id"] == task_id and c["role"] == "claude"
                           and c.get("state") != "STOPPING")
            if c and not same_writer:
                hint = (f"; inspect the workspace and run `nexus reconcile --turn {c['turn_id']} --as "
                        "completed|failed|abandoned --note <why>`" if c["conflict"] == "OUTCOME_UNKNOWN_PENDING"
                        else "; wait for it to finish")
                identity = c.get("turn_id") or c.get("worker_id")
                raise AutoDispatchError(c["conflict"], f"workspace {t['worktree']} already has {c['role']} "
                                        f"{identity} (task {c['task_id']}, {c.get('state') or c.get('status')})"
                                        + hint, task_id=c["task_id"], conflict=c)
        else:
            unk = unreconciled_unknown(ctx.store, task_id, role)
            if unk:
                raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING", f"{role} turn {unk['turn_id']} has an unknown "
                                        "outcome; reconcile it first", turn_id=unk["turn_id"])
        if active and not append_to:
            raise AutoDispatchError("TURN_IN_FLIGHT", f"{role} turn {active['turn_id']} is {active['status']}",
                                    turn_id=active["turn_id"])
        if kind in EVIDENCE_KINDS:
            validate_record_mode(ctx, t, context_only, role=role)
        if context_sources:
            # Snapshot writes affect the task's shared baseline. Fence them with
            # submission so no running author sees caller-added evidence as its
            # own shared-directory mutation, including worker shutdown windows.
            if kind == "record":
                _record_ready(ctx, t["worktree"], evidence_since)
            else:
                for writer_role in CODE_WRITER_ROLES:
                    unknown = unreconciled_unknown(ctx.store, task_id, writer_role)
                    if unknown:
                        raise AutoDispatchError("OUTCOME_UNKNOWN_PENDING", "reconcile this session's unknown writer "
                                                "outcome before attaching evidence", turn_id=unknown["turn_id"])
            pending = ctx.store.q1("SELECT turn_id FROM turns WHERE task_id=? AND status IN ('QUEUED','SENT')",
                                   (task_id,))
            worker = ctx.store.q1("SELECT worker_id FROM workers WHERE task_id=? AND state IN ('BUSY','STOPPING')",
                                  (task_id,))
            if pending or worker:
                raise AutoDispatchError("CONTEXT_IN_FLIGHT", "wait for this session's active turns and workers "
                                        "to settle before attaching record evidence", task_id=task_id)
            from .record_context import stage_sources
            message += stage_sources(ctx, t, context_sources, record=kind == "record" and context_only)
        if kind == "record":
            gaps = review.evidence(review.pending(ctx.store, task_id), context_sources or [])
            if gaps:
                context["review_gaps"] = gaps
        turn_id = new_id("u")
        msg_path = ctx.task_dir(task_id) / "turns" / f"{turn_id}.message.txt"
        atomic_write_text(msg_path, message)
        ctx.store.insert("turns", {
            "turn_id": turn_id, "task_id": task_id, "role": role, "kind": kind, "idempotency_key": turn_id,
            "request_hash": sha256_text(message), "input_delta_hash": sha256_text(message),
            "message_path": str(msg_path), "msg_uuid": new_uuid(), "snapshot_sha": None, "support_id": None,
            "status": "QUEUED", "submitted_at": now(), "context_json": json.dumps(context)})
        queue_command(ctx.store, "turn", task_id, {}, turn_id)
        if t["status"] == "QUEUED":
            ctx.store.set_task_status(task_id, "RUNNING")
        ctx.store.notice(task_id, "turn_queued", turn_id, role=role, turn_kind=kind, mode="thin",
                         append_to=append_to)
    return turn_id


def ensure_preflight(ctx: Ctx, provider: str, profile: str | None, progress=None) -> None:
    """Metadata-only preflight of the one provider needed, only when no valid evidence exists."""
    reason = preflight.require_ok(ctx.store, ctx.cfg, provider, profile, live_check=False)
    if reason is None:
        return
    _say(progress, f"{provider} preflight needed ({clip(reason, 160)}); running metadata-only checks")
    preflight.run_preflight(ctx.store, ctx.cfg, [provider], profile)
    reason = preflight.require_ok(ctx.store, ctx.cfg, provider, profile, live_check=False)
    if reason:
        raise AutoDispatchError("PREFLIGHT", reason, provider=provider)


# --------------------------------------------------------------------- waiting
def _say(progress, text: str) -> None:
    if progress is None:
        return
    try:
        progress.write(f"nexus: {text}\n")
        progress.flush()
    except (OSError, ValueError):
        pass


def _parent() -> tuple[int, str] | None:
    ppid = os.getppid()
    ident = process_identity(ppid) if ppid and ppid > 1 else None
    return (ppid, ident) if ident else None


def _compact_activity(activity: str | None, workspace: str | None) -> str:
    if not activity:
        return ""
    text = activity
    if workspace:
        ws_norm = os.path.normpath(workspace)
        for prefix in (ws_norm + os.sep, ws_norm.replace("\\", "/") + "/"):
            if prefix and len(prefix) > 1:
                # Case-insensitive replacement on Windows; exact otherwise.
                if os.name == "nt":
                    low_t, low_p = text.lower(), prefix.lower()
                    idx = low_t.find(low_p)
                    if idx >= 0:
                        text = text[:idx] + text[idx + len(prefix):]
                        break
                elif prefix in text:
                    text = text.replace(prefix, "", 1)
                    break
    return clip(text, 90)


def wait_turn(ctx: Ctx, turn_id: str, *, progress=None, poll: float = 0.5,
              parent: tuple[int, str] | None = None, workspace: str | None = None) -> dict:
    """Software wait until the turn is terminal, watching the controller and the caller.

    The per-turn waiter/caller identity is separate from the audited global owner.
    Caller loss abandons only this turn, never refreshes another session's heartbeat,
    and the controller preserves an interrupted turn as OUTCOME_UNKNOWN."""
    from .controller import ensure_controller, lease_running
    store = ctx.store
    started = time.monotonic()
    last_status, last_reason, last_line, restarts = None, None, 0.0, 0
    joined = False
    while True:
        # Read the three states in the same SQLite snapshot. No backoff or
        # cached PID checks: new inputs and dead owners still need prompt handling.
        turn = store.q1(
            "SELECT t.status, t.worker_id, w.state AS worker_state, l.state, l.pid, l.proc_identity "
            "FROM turns t LEFT JOIN workers w ON w.worker_id=t.worker_id "
            "LEFT JOIN controller_lease l ON l.id=1 WHERE t.turn_id=?", (turn_id,))
        if turn is None:
            raise AutoDispatchError("UNKNOWN_TURN", f"turn {turn_id} does not exist")
        if turn["status"] in TERMINAL_TURN and turn["worker_state"] not in ("BUSY", "STOPPING"):
            return {"status": turn["status"], "worker_id": turn["worker_id"]}
        if parent is not None and not same_process_alive(*parent):
            raise AutoDispatchError("OWNER_EXITED", f"the calling process {parent[0]} exited; turn {turn_id} is "
                                    "abandoned by this waiter (in-flight work becomes OUTCOME_UNKNOWN)",
                                    turn_id=turn_id)
        t = time.monotonic()
        if not lease_running(turn):
            if restarts >= MAX_CONTROLLER_RESTARTS:
                raise AutoDispatchError("CONTROLLER_DOWN", f"controller keeps stopping while turn {turn_id} is "
                                        f"{turn['status']}; see `nexus doctor` and the controller log", turn_id=turn_id)
            restarts += 1
            _say(progress, "controller not running; restarting it (an in-flight turn becomes OUTCOME_UNKNOWN "
                           "and is never replayed)")
            ensure_controller(ctx.state_root, ctx.cfg, store)
            continue
        if progress is None:
            time.sleep(poll)
            continue
        # Only a confirmed joined input shares the root's periodic activity.
        # An addition can instead become an independent turn after a send race.
        if turn["status"] != last_status:
            joined = turn["status"] == "SENT" and bool(turn_context(
                store.q1("SELECT context_json FROM turns WHERE turn_id=?", (turn_id,))).get("joined_to"))
        reason = queued_wait_reason(store, turn_id) if turn["status"] == "QUEUED" else None
        if (turn["status"] != last_status or (reason and reason != last_reason)
                or (not joined and t - last_line >= PROGRESS_EVERY_S)):
            act = store.q1("SELECT last_activity FROM workers WHERE worker_id=?",
                           (turn["worker_id"],)) if turn["worker_id"] else None
            short = f"waiting: {reason}" if reason else _compact_activity(
                act["last_activity"] if act else None, workspace)
            detail = f" {short}" if short else ""
            _say(progress, f"{turn_id} {turn['status']} {int(t - started)}s{detail}")
            last_status, last_reason, last_line = turn["status"], reason, t
        time.sleep(poll)


def _elapsed_ms(start, end) -> int | None:
    if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
        return round((end - start) * 1000)
    return None


def _shared_result_owner(ctx: Ctx, turn: dict, result: dict, joined: str | None) -> str | None:
    """Reference only the same completed result, never a planned or abandoned join."""
    if not joined or joined == turn["turn_id"] or joined != result.get("turn_id"):
        return None
    owner = ctx.store.q1(
        "SELECT result_path FROM turns WHERE turn_id=? AND task_id=? AND role='claude' "
        "AND kind='code' AND status='COMPLETED' AND gate=?",
        (joined, turn["task_id"], turn["gate"]))
    if owner and owner["result_path"] and owner["result_path"] == turn["result_path"]:
        return joined
    return None


_LOCAL_DOC_PATH = re.compile(
    r"(?i)(?<![\w:/])(?:[a-z]:[\\/]|/(?:users|home|private/tmp|tmp|var/folders|mnt/[a-z])/)"
    r"|(?<![\w:/\\.-])(?:\.{1,2}[\\/])*\.nexus-captures-[\w-]+[\\/]")


def _needs_portable_record(text: str, task_id: str) -> bool:
    """Advisory only. Check proposed prose, excluding old text removed by a replacement."""
    def local(part):
        return isinstance(part, str) and (task_id in part or bool(_LOCAL_DOC_PATH.search(part)))

    # Decode first. A JSON newline before a drive letter otherwise looks like a word prefix.
    try:
        proposal = json.loads(text) if text.lstrip().startswith("{") else None
    except (ValueError, RecursionError):
        return local(text)
    if not isinstance(proposal, dict) or not isinstance(proposal.get("files"), list):
        return local(text)
    for entry in proposal["files"]:
        if not isinstance(entry, dict):
            return local(text)
        if local(entry.get("content")):
            return True
        replacements = entry.get("replacements", [])
        if not isinstance(replacements, list):
            return local(text)
        if any(local(r.get("new_text")) for r in replacements if isinstance(r, dict)):
            return True
    return False


def brief_receipt(result: dict) -> dict:
    """Thin CLI display only. Preserve the full record, diagnostics and any unknown fields."""
    if (result.get("ok") is not True or result.get("gate") != "PASS" or result.get("status") != "COMPLETED"
            or not result.get("evidence_path") or result.get("response_included")
            or any(result.get(k) for k in ("error", "denials", "denials_count", "violations", "violations_count"))):
        return result
    out = result.copy()
    out.pop("workspace", None)
    if out.get("result_text_path") and out["result_text_path"] == out.get("result_path"):
        del out["result_path"]
    if out.get("changed_files_from") and out["changed_files_from"] == out.get("accounting_turn_id"):
        out.pop("changed_files", None)
    for key in ("error", "error_truncated", "response_included", "checks", "checks_truncated",
                "denials", "denials_count", "denials_truncated", "violations", "violations_count",
                "violations_truncated", "joined_to", "pending_code_turns", "changed_files_truncated"):
        if not out.get(key):
            out.pop(key, None)
    return out


def result_view(ctx: Ctx, turn_id: str, *, include_response: bool = False) -> dict:
    """A compact receipt; full provider output and evidence remain in their files."""
    turn = ctx.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
    if not turn:
        raise AutoDispatchError("UNKNOWN_TURN", f"turn {turn_id} does not exist")
    t = ctx.store.task(turn["task_id"])
    res = read_json(turn["result_path"], default={}) if turn["result_path"] else {}
    post = res.get("post") or {}
    text_path = res.get("result_text_path")
    code = turn["role"] in CODE_WRITER_ROLES
    # The writer's delta, not its prose, determines receipt eligibility. Joined
    # additions can share a large response, so open it only for a requested preview.
    text = None
    if (include_response or not code) and text_path and Path(text_path).is_file():
        text = Path(text_path).read_text(encoding="utf-8")
    outcome = res.get("outcome") or {}
    errors = {k: post[k] for k in ("policy_violations", "shared_dir_changes", "case_collisions",
                                   "post_process_error") if post.get(k)}
    ok = (turn["status"] == "COMPLETED" and turn["gate"] == "PASS" and not errors
          and not outcome.get("denials") and not (outcome.get("result") or {}).get("permission_denials")
          and (post.get("delta_checked") is True if code else bool(text and text.strip())))

    def display(value):
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)

    def bounded_items(value, limit, chars):
        items = value if isinstance(value, list) else [value] if value else []
        rendered = [display(item) for item in items[:limit]]
        return ([clip(item, chars) for item in rendered], len(items),
                len(items) > limit or any(len(item) > chars for item in rendered))

    checks = {key: display(value) for key, value in errors.items()}
    denied = []
    for source, value in (("tool", outcome.get("denials")),
                          ("permission", (outcome.get("result") or {}).get("permission_denials"))):
        items = value if isinstance(value, list) else [value] if value else []
        for item in items:
            # Put the tool before a potentially long target in the clipped preview.
            if isinstance(item, dict):
                item = {k: item[k] for k in ("tool_name", "tool") if k in item} | item
            denied.append(json.dumps({"source": source, "detail": item}, ensure_ascii=False,
                                     separators=(",", ":")))
    error = turn["error"]
    context = turn_context(turn)
    denied_only = (code and turn["status"] == "COMPLETED" and turn["gate"] == "PASS_WITH_DENIALS"
                   and bool(denied) and not error and not errors and not post.get("violations")
                   and post.get("delta_checked") is True)
    owner = None
    compact = (code and (ok or denied_only) and not include_response
               and not error and not post.get("violations"))
    if compact:
        owner = _shared_result_owner(ctx, turn, res, context.get("joined_to"))
    denials, denial_count, denials_truncated = bounded_items(denied, 0 if owner else 5, 240)
    out = {
        "ok": ok, "session": t["task_id"], "turn_id": turn_id, "role": turn["role"], "status": turn["status"],
        "gate": turn["gate"], "error": clip(error, 300), "error_truncated": isinstance(error, str) and len(error) > 300,
        "provider": ROLES[turn["role"]],
        "model": res.get("model"), "effort": res.get("effort"), "workspace": t["worktree"],
        "result_path": text_path or turn["result_path"], "result_text_path": text_path,
        "evidence_path": turn["result_path"], "response_included": include_response,
        "checks": {key: clip(value, 300) for key, value in checks.items()},
        "checks_truncated": any(len(value) > 300 for value in checks.values()),
        "denials": denials, "denials_count": denial_count, "denials_truncated": denials_truncated,
    }
    if include_response:
        out.update(response=text[:RESPONSE_CHARS] if text is not None else None,
                   response_chars=len(text) if text is not None else 0,
                   response_truncated=text is not None and len(text) > RESPONSE_CHARS)
    if code:
        if owner and denied_only:
            out["denials_from"] = owner
        pending = ctx.store.q("SELECT turn_id FROM turns WHERE task_id=? AND role='claude' "
                              "AND kind='code' AND status IN ('QUEUED','SENT') ORDER BY submitted_at",
                              (t["task_id"],))
        out.update(delivery=context.get("delivery", "new_turn"),
                   joined_to=context.get("joined_to"),
                   accounting_turn_id=res.get("turn_id", turn_id),
                   pending_code_turns=[row["turn_id"] for row in pending])
        if context.get("joined_to"):
            out["delivery_ms"] = {
                "submit_to_send": _elapsed_ms(turn["submitted_at"], turn["sent_at"]),
                "send_to_start": _elapsed_ms(turn["sent_at"], context.get("provider_started_at")),
            }
        # Keep scratch paths in evidence and expanded receipts. Never group a failed check.
        paths = post.get("changed") or []
        captures = 0
        if compact and isinstance(paths, list):
            visible = [p for p in paths if not (isinstance(p, str) and
                       re.match(r"^\.nexus-captures-[A-Za-z0-9_-]+[/\\]", p))]
            captures = len(paths) - len(visible)
            if captures:
                out["capture_files_count"] = captures
                paths = visible
        limit = 20
        if owner and isinstance(paths, list) and len(paths) > 3:
            out["changed_files_from"] = owner
            limit = 3
        changed, changed_count, changed_truncated = bounded_items(paths, limit, 240)
        violations, violation_count, violations_truncated = bounded_items(post.get("violations") or [], 5, 240)
        out.update(changed_files=changed, changed_files_count=changed_count + captures,
                   changed_files_truncated=changed_truncated or bool(captures), violations=violations,
                   violations_count=violation_count, violations_truncated=violations_truncated)
        meta = (outcome.get("result") or {}).get("meta") or {}
        web_search = meta.get("web_search")
        if web_search:
            out["web_search"] = web_search
        if not owner and (ok or denied_only) and not error and not post.get("violations"):
            targets = review.scope(post)
            if targets:
                out["review_hint"] = review.hint(targets)
                if post.get("review_ranges"):
                    out["review_ranges"] = post["review_ranges"]
        if meta.get("powershell_early_limit") is True:
            out["verification_warning"] = (
                "Possible early PowerShell output cutoff. If this affected a native check, "
                "verify its full result and exit code before relying on it."
            )
        if not owner and meta.get("masked_check_exit") is True:
            warning = "Shell reported a nonzero exit before success. Confirm the affected check's final result."
            out["verification_warning"] = (out.get("verification_warning", "") + " " + warning).strip()
        out["note"] = ("Codex has not reviewed, accepted or committed. Match hints to assertions before drafting."
                       if out.get("review_hint") else
                       "Provider finished. Codex has not reviewed, accepted or committed this work.")
    elif turn["kind"] == "research":
        out["note"] = "read-only research brief: nothing was written; verify cited facts before acting"
        out["context_only"] = context.get("record_context_only") is True
        out["record_reader_path"] = res.get("cwd") if out["context_only"] else None
    else:
        structured_flag = context.get("record_structured") is True
        if not ok:
            out["note"] = "No verified proposal. Do not apply this turn."
        elif structured_flag:
            out["note"] = "structured proposal only, nothing written"
        else:
            out["note"] = "text proposal only, nothing written"
        out["context_only"] = context.get("record_context_only") is True
        out["structured"] = structured_flag
        if context.get("review_gaps"):
            out["review_gaps"] = context["review_gaps"]
        out["record_reader_path"] = res.get("cwd") if out["context_only"] else None
    if turn["status"] == "OUTCOME_UNKNOWN":
        out["next"] = (f"inspect the workspace, then `nexus reconcile --turn {turn_id} --as "
                       "completed|failed|abandoned --note <why>` (never replayed automatically)")
    elif denied_only:
        fields = []
        if outcome.get("denials"):
            fields.append("outcome.denials")
        if (outcome.get("result") or {}).get("permission_denials"):
            fields.append("outcome.result.permission_denials")
        out["next"] = (f"Shared result with {owner}. Review denied tools once via evidence_path. Never retry automatically."
                       if owner else f"Inspect denied tools in evidence_path ({', '.join(fields)}). "
                       "Verify affected work. Never retry automatically.")
    elif code and ok:
        joined = out.get("joined_to")
        if joined:
            out["next"] = f"Joined into {joined}; collect all handles and review this shared result once."
        else:
            start = "review_ranges first" if out.get("review_ranges") else "--locate then FILE:START-END"
            out["next"] = (
                f"ranges.py {start}. Resume [remaining]. Verify, fix, retest. "
                "One in-session record --context-only --structured with targets and actual logs. "
                "Fill gaps via --context-range or --from-git-diff --diff-summary."
            )
    elif code:
        out["next"] = (
            "Inspect failure and preserve partial changes; confirm writing stopped before continuing. "
            "Codex repairs defects; user-requested features stay with this Claude session. Never retry automatically."
        )
    elif turn["kind"] == "research" and ok:
        out["next"] = (
            "Read result_text_path for cited findings; pass only concise relevant facts to Claude "
            "or use them during Codex review."
        )
    elif (turn["kind"] == "record" and not ok and out["context_only"] and not errors
          and turn["status"] == "COMPLETED" and turn["gate"] in {"PASS", "PASS_WITH_DENIALS"}):
        out["next"] = (
            "Check evidence_path for denials or empty output. Never auto-replay or widen access. "
            "Any approved follow-up needs the same --session and --context-only plus "
            "--context-file <evidence> or --from-git-diff --diff-summary."
        )
    elif ok and _needs_portable_record(text, t["task_id"]):
        out["record_warning"] = "Check local paths or session references before publishing."
        out["next"] = ("Review proposed text. Use repository-relative commands and describe external checks. "
                       "Apply reviewed edits locally if the proposal needs changes.")
    elif ok and out.get("review_gaps", {}).get("failed"):
        out["next"] = "Resolve failed checks and verify the proposal against current results."
    elif ok and out.get("review_gaps", {}).get("missing"):
        out["next"] = "Coverage unconfirmed. Match saved assertions first. Retest or disclose only gaps."
    elif ok and not out["structured"]:
        out["next"] = "Verify prose against actual results. Use normal edits."
    elif ok:
        out["next"] = f"Verify facts and preview `nexus apply-record --turn {turn_id}` before --apply."
    else:
        out["next"] = "Inspect failure, preserve any usable proposal, and resolve the blocker before retrying."
    return out


def release_waiter(ctx: Ctx, turn_id: str) -> None:
    """Abandon a wait without replaying or claiming delivered work was canceled safely."""
    with ctx.store.tx():
        row = ctx.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
        if row and row["status"] in ("QUEUED", "SENT"):
            context = turn_context(row)
            context.setdefault("waiter", {})["released"] = True
            ctx.store.update("turns", {"turn_id": turn_id}, {"context_json": json.dumps(context)})
            ctx.store.notice(row["task_id"], "waiter_released", turn_id)


def delegate(ctx: Ctx, kind: str, message: str, *, project: str | None = None, session: str | None = None,
             title: str | None = None, progress=None, parent: tuple[int, str] | None = None,
             include_response: bool = False, context_files: list[str] | None = None,
             context_ranges: list[str] | None = None,
             context_only: bool = False, from_git_diff: bool = False, structured: bool = False,
             diff_paths: list[str] | None = None, diff_excludes: list[str] | None = None,
             diff_stat_only: bool = False, diff_summary: bool = False) -> dict:
    """Create or continue a thin session, run one turn and wait for it (no LLM polling)."""
    if kind not in ROLE_FOR:
        raise AutoDispatchError("BAD_KIND", f"delegate kind must be one of {sorted(ROLE_FOR)}")
    if not message.strip():
        raise AutoDispatchError("EMPTY_MESSAGE", "the message is empty")
    if context_files and kind not in EVIDENCE_KINDS:
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--context-file is only supported for delegate record/research")
    if context_ranges and (kind != "record" or not context_only):
        raise AutoDispatchError("BAD_CONTEXT_ARGS", "--context-range requires delegate record --context-only")
    if from_git_diff and kind not in EVIDENCE_KINDS:
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--from-git-diff is only supported for delegate record/research")
    if diff_summary and kind != "record":
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--diff-summary is only supported for delegate record")
    if (diff_paths or diff_excludes or diff_stat_only) and kind not in EVIDENCE_KINDS:
        raise AutoDispatchError("BAD_CONTEXT_KIND",
                                "--diff-path/--diff-exclude/--diff-stat-only are only supported for delegate record/research")
    if (diff_paths or diff_excludes or diff_stat_only or diff_summary) and not from_git_diff:
        raise AutoDispatchError("BAD_CONTEXT_ARGS",
                                "--diff-path/--diff-exclude/--diff-stat-only/--diff-summary require --from-git-diff")
    if diff_stat_only and (diff_paths or diff_excludes or diff_summary):
        raise AutoDispatchError("BAD_CONTEXT_ARGS",
                                "--diff-stat-only cannot be combined with path filters or --diff-summary")
    if context_only and kind not in EVIDENCE_KINDS:
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--context-only is only supported for delegate record/research")
    if structured and kind != "record":
        raise AutoDispatchError("BAD_CONTEXT_KIND", "--structured is only supported for delegate record")
    if context_only and not (context_files or context_ranges or from_git_diff):
        raise AutoDispatchError("CONTEXT_REQUIRED",
                                "--context-only requires a file, a Git diff or a record excerpt")
    role = ROLE_FOR[kind]
    provider = ROLES[role]
    if session:
        t = ctx.store.task(session)
        if not is_thin(t):
            raise AutoDispatchError("NOT_THIN_SESSION", f"{session} is an audited task; use the audited commands")
        if project and workspace_key(gitops.repo_root(project)) != workspace_key(t["worktree"]):
            raise AutoDispatchError("SESSION_PROJECT_MISMATCH", f"session {session} works in {t['worktree']}, "
                                    f"not {project}")
        profile = t["profile"]
        if kind in EVIDENCE_KINDS:
            validate_record_mode(ctx, t, context_only, role=role)
        diff_root = t["worktree"]
    else:
        if not project:
            raise AutoDispatchError("PROJECT_REQUIRED", "give --project PATH for a new session or --session HANDLE")
        diff_root = gitops.repo_root(project)
        row = ctx.store.q1("SELECT profile FROM projects WHERE project_id=?",
                           (project_id_for(diff_root),))
        profile = ctx.cfg.profile(row["profile"] if row else None)["name"]
        t = None
    evidence_since = None
    if kind == "record" and (context_files or context_ranges or from_git_diff):
        evidence_since = ctx.store.max_notice()
        _record_ready(ctx, diff_root)
    sources = []
    if context_files:
        from .record_context import load_sources
        sources = load_sources(context_files)
    if context_ranges:
        from .record_context import build_excerpt, validate_combined_sources
        sources.append(build_excerpt(diff_root, context_ranges))
        validate_combined_sources(sources)
    if from_git_diff:
        from .record_context import build_git_diff_source, validate_combined_sources
        sources = [
            build_git_diff_source(
                diff_root,
                diff_paths=diff_paths,
                diff_excludes=diff_excludes,
                diff_stat_only=diff_stat_only,
                diff_summary=diff_summary,
                record_request=message if kind == "record" else None,
                attachments=sources if kind == "record" else None,
            ),
            *sources,
        ]
        validate_combined_sources(sources)
    ensure_preflight(ctx, provider, profile if provider == "agy" else None, progress)
    from .controller import ensure_controller
    ensure_controller(ctx.state_root, ctx.cfg, ctx.store)
    if t is None:
        t = create_session(ctx, project, message, title)
        _say(progress, f"session {t['task_id']} in {t['worktree']}")
    turn_id = submit(ctx, t["task_id"], kind, message, parent=parent, context_sources=sources,
                     context_only=context_only, structured=structured, evidence_since=evidence_since)
    submitted = ctx.store.q1("SELECT context_json FROM turns WHERE turn_id=?", (turn_id,))
    if turn_context(submitted).get("append_to"):
        _say(progress, f"addition {turn_id} queued for active Claude session {t['task_id']}; "
                       "waiting for provider-confirmed completion")
    try:
        wait_turn(ctx, turn_id, progress=progress, parent=parent, workspace=t["worktree"])
    except BaseException:
        release_waiter(ctx, turn_id)
        raise
    return result_view(ctx, turn_id, include_response=include_response)
