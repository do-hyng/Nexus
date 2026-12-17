"""Thin routes and persisted turn metadata shared by dispatch and recovery."""
from __future__ import annotations

import json

ROLE_FOR = {"code": "claude", "record": "gemini", "research": "gemini-research"}
QUOTA_PAUSE_REASON = "provider quota/rate limit reached"
EVIDENCE_KINDS = ("record", "research")
THIN_ROUTES = {(role, kind) for kind, role in ROLE_FOR.items()}


def is_thin(t: dict) -> bool:
    return (t.get("mode") or "audited") == "thin"


def turn_context(turn: dict | None) -> dict:
    try:
        obj = json.loads((turn or {}).get("context_json") or "{}")
    except (TypeError, ValueError):
        return {}
    return obj if isinstance(obj, dict) else {}
