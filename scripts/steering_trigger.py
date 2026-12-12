"""Pure single-attempt steering decisions using marker-owned source baselines."""
from __future__ import annotations

if __package__:
    from .stage_marker import baseline_digest
else:
    from stage_marker import baseline_digest


def next_steer(markers: list[dict], snapshot: dict | None, attempts: list[dict],
               code_turns: list[dict], run_id: str, active_turn_id: str, *,
               writer_mode: str = "claude", native_turn_active: bool | None = None) -> dict | None:
    """Keep the legacy two-Claude-turn mode unless Codex additions are explicit.

    Codex mode needs an affirmative native-active observation from the caller;
    an ID retained after completion is not evidence of an active native writer.
    """
    if writer_mode not in ("claude", "codex_additions"):
        raise ValueError("unknown steering writer mode")
    if native_turn_active is False:
        return None
    if writer_mode == "codex_additions" and (native_turn_active is not True or not active_turn_id):
        return None
    number = len(attempts) + 1
    if number > 2 or snapshot is None:
        return None
    if any(row.get("delivery_state") != "acknowledged"
           or row.get("ack", {}).get("turnId") != active_turn_id for row in attempts):
        return None  # Unknown/rejected delivery is never retried or followed with another steer.
    stage = "initial_code" if number == 1 else "addition1_code"
    matching = [row for row in markers if row.get("stage") == stage]
    if not matching:
        return None
    if len(matching) != 1:
        raise ValueError("duplicate implementation-stage marker")
    marker = matching[0]
    baseline = marker.get("source_baseline")
    if marker.get("run_id") != run_id or not isinstance(baseline, dict):
        raise ValueError("marker is missing this run's pre-edit baseline")
    if marker.get("source_baseline_sha256") != baseline_digest(baseline):
        raise ValueError("marker source baseline checksum mismatch")
    if snapshot == baseline:
        return None
    if writer_mode == "codex_additions" and number == 2:
        # No second Claude delegation is permitted in this mode. The original
        # writer must have finished successfully before Codex's pre-edit marker.
        if len(code_turns) != 1:
            return None
        completed = code_turns[0]
        sent, finished = completed.get("sent_at"), completed.get("finished_at")
        if (completed.get("role") != "claude" or completed.get("kind") != "code"
                or completed.get("status") != "COMPLETED" or completed.get("gate") != "PASS"
                or completed.get("error") or sent is None or finished is None
                or not sent <= finished <= marker["epoch"]):
            return None
        return {"number": number, "stage": stage, "marker": marker,
                "active_provider_turn": None, "completed_provider_turn": dict(completed),
                "writer_role": "codex", "native_turn_id": active_turn_id}
    active = [turn for turn in code_turns if turn.get("status") == "SENT"]
    if len(active) != 1 or len(code_turns) != number:
        return None
    writer = active[0]
    if (writer.get("role") != "claude" or writer.get("kind") != "code"
            or writer.get("sent_at") is None or writer["sent_at"] < marker["epoch"]
            or writer["turn_id"] != code_turns[number - 1]["turn_id"]):
        return None
    if len({turn["task_id"] for turn in code_turns}) != 1:
        raise ValueError("implementation turns must stay in one Nexus task")
    return {"number": number, "stage": stage, "marker": marker,
            "active_provider_turn": dict(writer)}
