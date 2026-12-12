"""Asynchronous support queue and capability registry.

Routing (support only, not review order): a worker raises a request ->
the main Codex session sees it in `wait` and either fulfills it itself
(image, browser, tests) or explicitly routes research to the hidden agy
research worker -> the worker polls get_support_result.  A request whose
capability is UNAVAILABLE is BLOCKED immediately with the reason; that blocks
only work depending on it.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

from .schemas import check
from .store import Store
from .util import AutoDispatchError, canonical_json, new_id, now, sha256_file, sha256_text

TYPE_TO_CAPABILITY = {
    "image": "image",
    "research": "research",
    "browser_check": "browser",
    "test_run": "test_run",
    "asset_convert": "asset_convert",
}

DEFAULT_CAPABILITIES = {
    "image": ("UNKNOWN", "agy",
              "native agy image-generator via `nexus gemini image --support ID`; declare available only after a "
              "native generation was verified in this session; results are fulfilled by Codex after it inspects and "
              "imports the actual artifact; never assumed or emulated"),
    "browser": ("UNKNOWN", "codex-main", "browser checks are done by the main Codex session if it has a browser tool"),
    "research": ("UNKNOWN", "agy", "routed to the hidden agy research worker; needs a passing agy preflight"),
    "test_run": ("AVAILABLE", "codex-main", "main Codex runs tests on fixed snapshots (verify run/record)"),
    "asset_convert": ("UNKNOWN", "codex-main", "local conversion performed by the main Codex session"),
    "codex_app_server": ("UNAVAILABLE", None,
                         "a dedicated Codex App Server support thread is not implemented: it was not verified "
                         "runnable here, and must never become a competing orchestrator"),
}

STATUSES = ("AVAILABLE", "UNAVAILABLE", "UNKNOWN")
OPEN = ("PENDING", "CLAIMED", "ROUTED")


def ensure_capabilities(store: Store) -> None:
    with store.tx():
        for name, (status, provider, reason) in DEFAULT_CAPABILITIES.items():
            store.insert("capabilities", {"name": name, "status": status, "provider": provider, "reason": reason,
                                          "evidence": None, "updated_at": now(), "updated_by": "default"},
                         or_ignore=True)


def set_capability(store: Store, name: str, status: str, reason: str, by: str, evidence: str | None = None) -> dict:
    status = status.upper()
    if status not in STATUSES:
        raise AutoDispatchError("BAD_CAPABILITY_STATUS", f"status must be one of {STATUSES}")
    if name == "codex_app_server" and status == "AVAILABLE":
        raise AutoDispatchError("NOT_IMPLEMENTED", "no Codex App Server support handler is implemented; "
                                "marking it AVAILABLE would fabricate a capability")
    ensure_capabilities(store)
    with store.tx():
        store.ex("INSERT INTO capabilities(name, status, provider, reason, evidence, updated_at, updated_by) "
                 "VALUES(?,?,?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET status=excluded.status, "
                 "provider=COALESCE(excluded.provider, capabilities.provider), "
                 "reason=excluded.reason, evidence=excluded.evidence, updated_at=excluded.updated_at, "
                 "updated_by=excluded.updated_by",
                 (name, status, DEFAULT_CAPABILITIES.get(name, (None, None, None))[1], reason, evidence, now(), by))
        store.notice(None, "capability_changed", name=name, status=status, reason=reason)
    return store.q1("SELECT * FROM capabilities WHERE name=?", (name,))


def capabilities(store: Store) -> list[dict]:
    ensure_capabilities(store)
    return store.q("SELECT * FROM capabilities ORDER BY name")


def request(store: Store, task_id: str, turn_id: str | None, origin: str, payload: dict) -> dict:
    errors = check("support_request", payload)
    if errors:
        raise AutoDispatchError("INVALID_SUPPORT_REQUEST", "support request does not match schema", errors=errors)
    ensure_capabilities(store)
    cap_name = TYPE_TO_CAPABILITY[payload["type"]]
    explicit_key = payload.get("idempotency_key")
    content_key = {k: payload.get(k) for k in ("type", "purpose", "inputs", "output_contract")}
    with store.tx():
        t = store.task(task_id)
        code_sha = t["latest_snapshot_sha"] or t["base_sha"]
        round_no = int(t["rounds_used"])
        if turn_id is not None:
            scope = {"turn_id": turn_id, "code_sha": code_sha, "round": round_no}
        else:
            last_w = store.q1(
                "SELECT turn_id FROM turns WHERE task_id=? AND role IN ('claude','gemini-fix') "
                "ORDER BY submitted_at DESC, rowid DESC LIMIT 1",
                (task_id,),
            )
            scope = {
                "turn_id": None,
                "writer_turn_id": last_w["turn_id"] if last_w else None,
                "code_sha": code_sha,
                "round": round_no,
            }
        key_body = {"explicit": explicit_key, **scope} if explicit_key else {"default": content_key, **scope}
        key = sha256_text(canonical_json(key_body))
        existing = store.q1("SELECT * FROM support_requests WHERE task_id=? AND request_hash=?", (task_id, key))
        if existing:
            existing["deduplicated"] = True
            return _view(existing)
        cap = store.q1("SELECT * FROM capabilities WHERE name=?", (cap_name,))
        status, reason = "PENDING", None
        if cap and cap["status"] == "UNAVAILABLE":
            status, reason = "BLOCKED", f"capability {cap_name} unavailable: {cap['reason']}"
        rid = new_id("s")
        store.insert("support_requests", {
            "request_id": rid, "task_id": task_id, "turn_id": turn_id, "origin": origin,
            "type": payload["type"], "capability": cap_name, "purpose": payload["purpose"],
            "inputs_json": canonical_json(payload.get("inputs") or {}),
            "output_contract": payload.get("output_contract"), "blocking": 1 if payload.get("blocking") else 0,
            "status": status, "reason": reason, "request_hash": key, "created_at": now(), "updated_at": now()})
        store.notice(task_id, "support_requested", turn_id, request_id=rid, type=payload["type"],
                     status=status, blocking=bool(payload.get("blocking")), reason=reason)
    return get(store, rid)


def _view(row: dict) -> dict:
    out = dict(row)
    for k in ("inputs_json", "result_json", "result_paths_json"):
        if k in out:
            v = out.pop(k)
            out[k[:-5]] = json.loads(v) if v else None
    return out


def get(store: Store, request_id: str) -> dict:
    row = store.q1("SELECT * FROM support_requests WHERE request_id=?", (request_id,))
    if not row:
        raise AutoDispatchError("UNKNOWN_SUPPORT_REQUEST", f"support request {request_id} does not exist")
    return _view(row)


def list_requests(store: Store, task_id: str | None = None, open_only: bool = False) -> list[dict]:
    sql, args = "SELECT * FROM support_requests WHERE 1=1", []
    if task_id:
        sql += " AND task_id=?"
        args.append(task_id)
    if open_only:
        sql += " AND status IN ('PENDING','CLAIMED','ROUTED')"
    return [_view(r) for r in store.q(sql + " ORDER BY created_at", tuple(args))]


def _transition(store: Store, request_id: str, allowed: tuple, values: dict, notice_kind: str) -> dict:
    with store.tx():
        row = store.q1("SELECT * FROM support_requests WHERE request_id=?", (request_id,))
        if not row:
            raise AutoDispatchError("UNKNOWN_SUPPORT_REQUEST", f"support request {request_id} does not exist")
        if row["status"] not in allowed:
            raise AutoDispatchError("BAD_SUPPORT_STATE", f"request is {row['status']}, expected {allowed}")
        values["updated_at"] = now()
        store.update("support_requests", {"request_id": request_id}, values)
        store.notice(row["task_id"], notice_kind, row["turn_id"], request_id=request_id,
                     status=values.get("status"), reason=values.get("reason"))
    return get(store, request_id)


def claim(store: Store, request_id: str, assignee: str) -> dict:
    return _transition(store, request_id, ("PENDING",), {"status": "CLAIMED", "assignee": assignee},
                       "support_claimed")


def mark_routed(store: Store, request_id: str, assignee: str) -> dict:
    return _transition(store, request_id, ("PENDING", "CLAIMED"), {"status": "ROUTED", "assignee": assignee},
                       "support_routed")


def block(store: Store, request_id: str, reason: str) -> dict:
    return _transition(store, request_id, OPEN, {"status": "BLOCKED", "reason": reason}, "support_blocked")


def cancel(store: Store, request_id: str, reason: str) -> dict:
    """Explicit Codex withdrawal; also resolves a BLOCKED request (e.g. user-supplied replacement)."""
    if not isinstance(reason, str) or not reason.strip():
        raise AutoDispatchError("REASON_REQUIRED", "canceling a support request needs a reason")
    return _transition(store, request_id, OPEN + ("BLOCKED",), {"status": "CANCELED", "reason": reason},
                       "support_canceled")


def fulfill(store: Store, request_id: str, result: dict, paths: list[str], by: str) -> dict:
    row = get(store, request_id)
    assets = [describe_asset(p) for p in paths]
    if row["type"] == "image":
        missing = [k for k in ("source", "license") if not result.get(k)]
        if missing:
            raise AutoDispatchError("ASSET_PROVENANCE_REQUIRED", "image results must record source and license",
                                    missing=missing)
        if not assets:
            raise AutoDispatchError("ASSET_REQUIRED", "image results need at least one actual image file (--path)")
        not_images = [a["path"] for a in assets
                      if a.get("format") not in ("png", "gif", "jpeg")
                      or not a.get("width") or not a.get("height")]
        if not_images:
            raise AutoDispatchError("ASSET_NOT_IMAGE", "every image result file must be a recognized PNG/GIF/JPEG "
                                    "with nonzero dimensions", files=not_images[:20])
    return _transition(store, request_id, OPEN, {
        "status": "FULFILLED", "assignee": by, "result_json": canonical_json(result),
        "result_paths_json": canonical_json(assets)}, "support_fulfilled")


def describe_asset(path: str) -> dict:
    p = Path(path)
    if not p.is_file():
        raise AutoDispatchError("ASSET_MISSING", f"result file {path} does not exist")
    info = {"path": str(p.resolve()), "bytes": p.stat().st_size, "sha256": sha256_file(p),
            "format": p.suffix.lower().lstrip(".") or None}
    info.update(_image_header(p))
    return info


def _image_header(p: Path) -> dict:
    """Width/height/alpha from PNG/GIF/JPEG headers (stdlib only)."""
    try:
        with open(p, "rb") as fh:
            head = fh.read(64 * 1024)
    except OSError:
        return {}
    if head.startswith(b"\x89PNG\r\n\x1a\n") and len(head) >= 26:
        w, h = struct.unpack(">II", head[16:24])
        color_type = head[25]
        return {"format": "png", "width": w, "height": h, "alpha": color_type in (4, 6)}
    if head[:6] in (b"GIF87a", b"GIF89a") and len(head) >= 10:
        w, h = struct.unpack("<HH", head[6:10])
        return {"format": "gif", "width": w, "height": h}
    if head.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(head):
            if head[i] != 0xFF:
                i += 1
                continue
            marker = head[i + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", head[i + 5:i + 9])
                return {"format": "jpeg", "width": w, "height": h, "alpha": False}
            seg = struct.unpack(">H", head[i + 2:i + 4])[0]
            i += 2 + seg
    return {}
