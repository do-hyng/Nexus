"""Usage and quota normalization.

Rules (design 8.6):
* Provider fields are kept verbatim in ``raw``; normalized fields are only
  filled from a field that is actually present.  Missing -> None, never 0.
* Each record carries a ``scope``: "turn" (per-turn values reported by the
  provider), "session_cumulative" (a counter that grows across turns) or
  "turn_derived" (difference of two cumulative readings in one process).
* No conversion of tokens to subscription quota is performed anywhere.
"""
from __future__ import annotations

from dataclasses import dataclass, field

NORMALIZED_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning", "total")


@dataclass
class UsageRecord:
    provider: str
    scope: str
    model: str | None
    normalized: dict            # NORMALIZED_FIELDS -> int | None
    raw: dict                   # verbatim provider fields
    notes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"provider": self.provider, "scope": self.scope, "model": self.model,
                "normalized": self.normalized, "raw": self.raw, "notes": self.notes}


@dataclass
class QuotaObservation:
    provider: str
    source: str                 # e.g. "claude_rate_limit_event", "agy_usage"
    window: str | None
    status: str | None
    utilization: float | None
    resets_at: float | None
    overage_status: str | None = None
    is_using_overage: bool | None = None
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"provider": self.provider, "source": self.source, "window": self.window,
                "status": self.status, "utilization": self.utilization, "resets_at": self.resets_at,
                "overage_status": self.overage_status, "is_using_overage": self.is_using_overage}


def _num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def claude_turn_usage(result_event: dict, model_hint: str | None,
                      search: dict | None = None) -> list[UsageRecord]:
    """Per-turn usage records from a Claude stream-json ``result`` event.

    ``model_usage_since_last_result`` (observed on 2.1.339, named per-turn by
    the CLI) yields one record per reported model - every model is kept so a
    foreign model is visible, never folded away.  Without it, top-level
    ``usage`` is recorded with scope "unverified": its scope across resumes is
    not proven, so it is not summed as per-turn usage. ``search`` is the
    verified WebSearch report for this result, if any.
    """
    raw = {k: result_event.get(k) for k in ("usage", "modelUsage", "model_usage_since_last_result",
                                            "total_cost_usd", "num_turns", "duration_ms",
                                            "duration_api_ms", "result_index")
           if k in result_event}
    notes: list[str] = []
    if "total_cost_usd" in result_event:
        notes.append("total_cost_usd is a provider list-price estimate, not a subscription charge")
    per = result_event.get("model_usage_since_last_result")
    out: list[UsageRecord] = []
    if isinstance(per, dict) and per:
        for model in sorted(per):
            m = per.get(model) if isinstance(per.get(model), dict) else {}
            norm = {k: None for k in NORMALIZED_FIELDS}
            norm.update(input=_num(m.get("inputTokens")), output=_num(m.get("outputTokens")),
                        cache_read=_num(m.get("cacheReadInputTokens")),
                        cache_write=_num(m.get("cacheCreationInputTokens")),
                        reasoning=_num(m.get("thinkingTokens")))
            n = list(notes)
            if search and model == search["model"]:
                n.append(f"WebSearch background usage: {search['requests']} request(s) matched to tool calls")
            elif model != model_hint:
                n.append(f"model {model!r} is not the pinned model")
            out.append(UsageRecord("claude", "turn", model, norm, raw if not out else {}, n))
        return out
    norm = {k: None for k in NORMALIZED_FIELDS}
    if isinstance(result_event.get("usage"), dict):
        u = result_event["usage"]
        details = u.get("output_tokens_details") if isinstance(u.get("output_tokens_details"), dict) else {}
        norm.update(input=_num(u.get("input_tokens")), output=_num(u.get("output_tokens")),
                    cache_read=_num(u.get("cache_read_input_tokens")),
                    cache_write=_num(u.get("cache_creation_input_tokens")),
                    reasoning=_num(details.get("thinking_tokens")))
        notes.append("from result.usage without model_usage_since_last_result; scope not verified")
        return [UsageRecord("claude", "unverified", model_hint, norm, raw, notes)]
    notes.append("result event carried no usage fields")
    return [UsageRecord("claude", "unknown", model_hint, norm, raw, notes)]


def agy_usage_fields(usage: dict) -> dict:
    """Map agy usage keys (seen in `agy -p --output-format json`) to normalized names."""
    return {"input": _num(usage.get("input_tokens")), "output": _num(usage.get("output_tokens")),
            "cache_read": _num(usage.get("cache_read_tokens")),
            "cache_write": _num(usage.get("cache_write_tokens")) if "cache_write_tokens" in usage else None,
            "reasoning": _num(usage.get("thinking_tokens")), "total": _num(usage.get("total_tokens"))}


def agy_turn_usage(usage: dict | None, previous_cumulative: dict | None, model: str | None,
                   same_process: bool, new_conversation: bool = False) -> tuple[list[UsageRecord], dict | None]:
    """agy results report session-cumulative counters.

    Returns (records, new_cumulative).  A per-turn record is derived only when a
    previous reading from the *same process and conversation* exists and no
    counter went backwards, or when this process created the conversation
    (proven zero baseline).  Otherwise per-turn values stay None (UNKNOWN).
    """
    if previous_cumulative is None and same_process and new_conversation:
        previous_cumulative = {k: 0 for k in NORMALIZED_FIELDS}
    if not isinstance(usage, dict):
        return [UsageRecord("agy", "unknown", model, {k: None for k in NORMALIZED_FIELDS}, {},
                            ["result event carried no usage object"])], previous_cumulative
    cum = agy_usage_fields(usage)
    records = [UsageRecord("agy", "session_cumulative", model, cum, dict(usage))]
    derived = {k: None for k in NORMALIZED_FIELDS}
    notes: list[str] = []
    if previous_cumulative is not None and same_process:
        reset = False
        for key in NORMALIZED_FIELDS:
            cur, prev = cum.get(key), previous_cumulative.get(key)
            if cur is None or prev is None:
                continue
            if cur < prev:
                reset = True
                break
            derived[key] = cur - prev
        if reset:
            derived = {k: None for k in NORMALIZED_FIELDS}
            notes.append("cumulative counter decreased (reset); per-turn values unknown")
    elif previous_cumulative is None and same_process:
        # First result of a fresh process.  For a brand-new conversation the
        # cumulative value equals the turn value only if counters start at 0,
        # which is not verified for resumed conversations.
        notes.append("first reading in this process; per-turn values unknown")
    else:
        notes.append("no comparable previous reading; per-turn values unknown")
    records.append(UsageRecord("agy", "turn_derived", model, derived, {}, notes))
    return records, cum


def claude_quota_from_event(event: dict) -> list[QuotaObservation]:
    """Parse a Claude ``rate_limit_event`` (observed fields only)."""
    info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return []
    out: list[QuotaObservation] = []
    windows = info.get("unifiedWindows")
    common = dict(overage_status=info.get("overageStatus") if isinstance(info.get("overageStatus"), str) else None,
                  is_using_overage=info.get("isUsingOverage") if isinstance(info.get("isUsingOverage"), bool) else None)
    if isinstance(windows, dict) and windows:
        for name, w in sorted(windows.items()):
            if not isinstance(w, dict):
                continue
            out.append(QuotaObservation("claude", "claude_rate_limit_event", name,
                                        w.get("status") if isinstance(w.get("status"), str) else None,
                                        _num(w.get("utilization")), _num(w.get("resetsAt")),
                                        raw=dict(w), **common))
    else:
        out.append(QuotaObservation("claude", "claude_rate_limit_event", info.get("rateLimitType"),
                                    info.get("status") if isinstance(info.get("status"), str) else None,
                                    _num(info.get("utilization")), _num(info.get("resetsAt")),
                                    raw={k: v for k, v in info.items() if k != "unifiedWindows"}, **common))
    return out


def quota_blocked(info: dict | None) -> bool:
    """True when the overall rate-limit status says requests are rejected."""
    if not isinstance(info, dict):
        return False
    return str(info.get("status", "")).lower() in ("rejected", "blocked", "exhausted")
