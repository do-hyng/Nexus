"""Read-side views for the Codex tool loop: wait, result, status, usage."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import support
from .controller import controller_status
from .tasks import Ctx, queued_wait_reason, task_view
from .util import AutoDispatchError, clip, iso, now, read_json

WAKE_KINDS = {"turn_finished", "turn_rejected", "turn_outcome_unknown", "support_requested", "task_status",
              "policy_violation", "worker_exited", "structured_result", "quota_warning", "support_fulfilled",
              "support_blocked", "progress"}
HARD_MAX_WAIT = 30.0


def wait(ctx: Ctx, task_id: str, since: int, timeout: float) -> dict:
    """Block at most min(timeout, 30s) for a notable event, then report state.

    Returns as soon as a wake-worthy notice arrives, or immediately when the
    task has nothing in flight (no active turn, no open support request).
    """
    timeout = max(0.0, min(float(timeout), float(ctx.cfg.get("wait.max_seconds", 30)), HARD_MAX_WAIT))
    ctx.store.task(task_id)
    deadline = time.time() + timeout
    notices: list = []
    woke = False
    while True:
        notices = ctx.store.notices_after(task_id, since)
        if any(n["kind"] in WAKE_KINDS for n in notices):
            woke = True
            break
        if not _in_flight(ctx, task_id):
            break
        if time.time() >= deadline:
            break
        time.sleep(0.25)
    cursor = notices[-1]["notice_id"] if notices else since
    return {
        "ok": True, "task_id": task_id, "cursor": cursor, "woke": woke,
        "timed_out": not woke and _in_flight(ctx, task_id),
        "task": _task_brief(ctx, task_id),
        "active_turns": _active_turns(ctx, task_id),
        "notices": [_brief_notice(n) for n in notices],
        "support_open": [_brief_support(s) for s in support.list_requests(ctx.store, task_id, open_only=True)],
        "controller": controller_status(ctx.store),
        "next": "call wait again with --since cursor" if _in_flight(ctx, task_id) else
                "nothing in flight: read results, then decide",
    }


def _in_flight(ctx: Ctx, task_id: str) -> bool:
    return bool(ctx.store.q1("SELECT 1 FROM turns WHERE task_id=? AND status IN ('QUEUED','SENT') LIMIT 1",
                             (task_id,)))


def _task_brief(ctx: Ctx, task_id: str) -> dict:
    t = ctx.store.task(task_id)
    return {k: t[k] for k in ("status", "prev_status", "latest_snapshot_sha", "rounds_used", "max_rounds", "error")}


def _active_turns(ctx: Ctx, task_id: str) -> list[dict]:
    rows = ctx.store.q("SELECT t.turn_id, t.role, t.kind, t.status, t.sent_at, t.submitted_at, t.acked, "
                       "w.pid, w.session_id, w.last_activity, w.last_event_at FROM turns t "
                       "LEFT JOIN workers w ON w.worker_id=t.worker_id "
                       "WHERE t.task_id=? AND t.status IN ('QUEUED','SENT') ORDER BY t.submitted_at", (task_id,))
    for r in rows:
        r["elapsed_s"] = round(now() - (r["sent_at"] or r["submitted_at"]), 1)
        r["idle_s"] = round(now() - r["last_event_at"], 1) if r.get("last_event_at") else None
        for k in ("sent_at", "submitted_at", "last_event_at"):
            r.pop(k, None)
        reason = queued_wait_reason(ctx.store, r["turn_id"]) if r["status"] == "QUEUED" else None
        if reason:
            r["waiting_for"] = reason
    return rows


def _brief_notice(n: dict) -> dict:
    p = dict(n["payload"])
    p.pop("evidence", None)
    out = dict(p)
    out.update({"id": n["notice_id"], "kind": n["kind"], "at": n["at"]})
    if n.get("turn_id"):
        out["turn_id"] = n["turn_id"]
    return out


def _brief_support(s: dict) -> dict:
    return {k: s.get(k) for k in ("request_id", "type", "status", "purpose", "blocking", "reason", "turn_id")}


def turn_result(ctx: Ctx, turn_id: str, max_chars: int = 20000) -> dict:
    turn = ctx.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
    if not turn:
        raise AutoDispatchError("UNKNOWN_TURN", f"turn {turn_id} does not exist")
    out = {"ok": True, "turn_id": turn_id, "task_id": turn["task_id"], "role": turn["role"], "kind": turn["kind"],
           "status": turn["status"], "gate": turn["gate"], "acked": bool(turn["acked"]), "error": turn["error"],
           "reconciled_as": turn["reconciled_as"], "snapshot_sha": turn["snapshot_sha"],
           "message_path": turn["message_path"]}
    if turn["status"] in ("QUEUED", "SENT"):
        out["note"] = "turn still in flight; use wait"
        return out
    rec = read_json(turn["result_path"], default=None) if turn["result_path"] else None
    if rec:
        out["worker"] = {k: rec.get(k) for k in ("worker_id", "pid", "session_id", "cwd", "model", "effort")}
        out["outcome"] = rec.get("outcome")
        out["post"] = rec.get("post")
        if rec.get("result_text_path") and Path(rec["result_text_path"]).is_file():
            text = Path(rec["result_text_path"]).read_text(encoding="utf-8")
            out["text_chars"] = len(text)
            out["text"] = clip(text, max_chars)
            out["text_path"] = rec["result_text_path"]
    sr = ctx.store.q1("SELECT payload_json, valid, errors_json FROM structured_results WHERE turn_id=?", (turn_id,))
    if sr:
        out["structured_result"] = {"valid": bool(sr["valid"]), "payload": json.loads(sr["payload_json"]),
                                    "errors": json.loads(sr["errors_json"] or "[]")}
    if turn["kind"] == "review":
        rev = ctx.store.q1("SELECT review_id, verdict, valid, findings_json, errors_json, disputed FROM reviews "
                           "WHERE turn_id=?", (turn_id,))
        if rev:
            out["review"] = {"review_id": rev["review_id"], "verdict": rev["verdict"], "valid": bool(rev["valid"]),
                             "disputed": bool(rev["disputed"]),
                             "findings": json.loads(rev["findings_json"] or "null"),
                             "errors": json.loads(rev["errors_json"] or "[]")}
    return out


def status(ctx: Ctx, task_id: str | None) -> dict:
    if task_id:
        try:
            view = task_view(ctx, task_id)
        except AutoDispatchError as exc:
            if exc.code == "UNKNOWN_TASK":
                owner = ctx.store.q1("SELECT task_id FROM turns WHERE turn_id=?", (task_id,))
                if owner:
                    raise AutoDispatchError("UNKNOWN_TASK", "Got a turn ID. Use the session ID for --task.",
                                            task_id=owner["task_id"], turn_id=task_id) from exc
            raise
        view["active_turns"] = _active_turns(ctx, task_id)
        view["support_open"] = [_brief_support(s) for s in support.list_requests(ctx.store, task_id, open_only=True)]
        view["controller"] = controller_status(ctx.store)
        return view
    projects = ctx.store.q("SELECT project_id, path, active, profile FROM projects ORDER BY path")
    tasks = ctx.store.q("SELECT task_id, project_id, title, status, latest_snapshot_sha, updated_at FROM tasks "
                        "WHERE status NOT IN ('DONE','CANCELED','FAILED') ORDER BY updated_at DESC LIMIT 50")
    for t in tasks:
        t["updated_at"] = iso(t["updated_at"])
    workers = ctx.store.q("SELECT worker_id, task_id, role, provider, pid, state, session_id, cwd, model, effort, "
                          "start_mode, last_activity FROM workers WHERE state!='DEAD'")
    return {"ok": True, "controller": controller_status(ctx.store), "projects": projects, "open_tasks": tasks,
            "workers": workers, "capabilities": support.capabilities(ctx.store)}


def usage_report(ctx: Ctx, task_id: str | None) -> dict:
    sql = "SELECT * FROM usage_events"
    args: tuple = ()
    if task_id:
        sql += " WHERE turn_id IN (SELECT turn_id FROM turns WHERE task_id=?)"
        args = (task_id,)
    rows = ctx.store.q(sql + " ORDER BY measured_at", args)
    per_turn = []
    totals: dict = {}
    for r in rows:
        norm = json.loads(r["normalized_json"] or "{}")
        per_turn.append({"turn_id": r["turn_id"], "provider": r["provider"], "model": r["model"],
                         "scope": r["metric_scope"], "session_id": r["session_id"], "normalized": norm,
                         "raw": json.loads(r["raw_json"] or "{}"), "notes": json.loads(r["notes"] or "[]")})
        if r["metric_scope"] in ("turn", "turn_derived"):
            bucket = totals.setdefault(r["provider"], {"turns": 0, "unknown_turn_fields": 0})
            bucket["turns"] += 1
            for k, v in norm.items():
                if v is None:
                    bucket["unknown_turn_fields"] += 1
                    bucket.setdefault(k, None)
                else:
                    bucket[k] = (bucket.get(k) or 0) + v
    quotas = ctx.store.q("SELECT provider, source, window, status, utilization, resets_at, overage_status, "
                         "is_using_overage, observed_at FROM quota_snapshots WHERE quota_pk IN "
                         "(SELECT MAX(quota_pk) FROM quota_snapshots GROUP BY provider, source, window)")
    for q in quotas:
        q["observed_at"] = iso(q["observed_at"])
        q["resets_at_iso"] = iso(q["resets_at"]) if q["resets_at"] else None
    return {"ok": True, "task_id": task_id, "per_turn": per_turn, "totals_from_per_turn_scopes": totals,
            "latest_quota": quotas,
            "rules": ["None means the provider did not report the field (UNKNOWN), never zero",
                      "a provider total with any unknown turn field is a lower bound",
                      "no token-to-subscription-quota conversion is performed",
                      "agy session_cumulative rows are raw counters and are not summed"]}
