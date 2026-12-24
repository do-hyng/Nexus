"""Read subscription windows from official clients. Never start a model turn."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace

from nexus_terminal import codex_rpc, process, providers, transport
from nexus_terminal.config import ConfigStore
from nexus_terminal.sessions import digest
from . import __version__, claude_quota


@dataclass(frozen=True)
class Limit:
    period: str
    remaining: float
    reset: int | None
    group: str = ""

    def active(self, now):
        return self.reset is None or self.reset > now


def _valid(value, maximum):
    return type(value) in (float, int) and 0 <= value <= maximum


def _epoch(raw):
    if isinstance(raw, str):
        try:
            value = datetime.fromisoformat(raw)
            raw = value.timestamp() if value.tzinfo else None
        except (ValueError, OSError, OverflowError):
            return None
    if _valid(raw, 253370764800) and raw:
        return int(raw)
    return None


def _group(raw):
    # Never display a provider's free-form description, email or arbitrary markup.
    if isinstance(raw, str) and re.fullmatch(r"[\w .()+/-]{1,52}", raw):
        return re.sub(r" models?$", "", raw.strip(), flags=re.I).replace(" and ", " · ")
    return ""


def _period(minutes):
    if not isinstance(minutes, int) or isinstance(minutes, bool) or not 0 < minutes <= 525600:
        return "한도"
    if minutes == 10080:
        return "주간"
    if minutes % 1440 == 0:
        return f"{minutes // 1440}일"
    if minutes % 60 == 0:
        return f"{minutes // 60}시간"
    return f"{minutes}분"


def codex_limits(data):
    if not isinstance(data, dict):
        return []
    by_id = data.get("rateLimitsByLimitId")
    groups = dict(by_id) if isinstance(by_id, dict) else {}
    default = data.get("rateLimits")
    if isinstance(default, dict):
        key = default.get("limitId")
        groups.setdefault(key if isinstance(key, str) and key else "codex", default)
    out = []
    for key, group in groups.items():
        if not isinstance(group, dict):
            continue
        name = _group(group.get("limitName")) or _group(key) or "기타"
        for label in ("primary", "secondary"):
            item = group.get(label)
            if isinstance(item, dict) and _valid(item.get("usedPercent"), 100):
                out.append(Limit(_period(item.get("windowDurationMins")), 100 - item["usedPercent"],
                                 _epoch(item.get("resetsAt")), name))
    return out


def agy_limits(data):
    command = data.get("command") if isinstance(data, dict) else None
    detail = command.get("data") if isinstance(command, dict) else None
    groups = detail.get("groups") if isinstance(detail, dict) else None
    if not isinstance(groups, list):
        return []
    out = []
    for index, group in enumerate(groups, 1):
        if not isinstance(group, dict) or not isinstance(group.get("buckets"), list):
            continue
        name = _group(group.get("name")) or f"그룹 {index}"
        for item in group["buckets"]:
            if not isinstance(item, dict) or not _valid(item.get("remaining_fraction"), 1):
                continue
            period = item.get("window")
            if not period and isinstance(item.get("id"), str):
                period = item["id"].rsplit("-", 1)[-1]
            if not isinstance(period, str):
                continue
            label = {"weekly": "주간", "daily": "일간", "monthly": "월간"}.get(period, _group(period) or "한도")
            hours = re.fullmatch(r"(\d{1,3})h", period)
            if hours:
                label = _period(int(hours[1]) * 60)
            out.append(Limit(label, item["remaining_fraction"] * 100, _epoch(item.get("reset_time")), name))
    return sorted(out, key=lambda x: x.period in ("주간", "월간"))


def claude_limits(events):
    """A rate_limit_event can report a status alone. Never infer a % from it."""
    out = []
    for kind, (fraction, reset) in events.items():
        if not _valid(fraction, 1):
            continue
        remaining = 100 - fraction * 100
        if kind == "five_hour":
            out.append(Limit("5시간", remaining, _epoch(reset)))
        elif kind == "seven_day":
            out.append(Limit("주간", remaining, _epoch(reset)))
        elif kind in ("seven_day_opus", "seven_day_sonnet"):
            out.append(Limit("주간", remaining, _epoch(reset), kind.split("_")[-1].title()))
    return out


def reported_tokens(provider, counts):
    """Sum only reported counters. Codex already includes cache reads in input."""
    keys = ("input", "output") if provider == "codex" else ("input", "cached", "write", "output")
    values = [counts[k] for k in keys if type(counts.get(k)) is int and 0 <= counts[k] <= 2**63 - 1]
    return sum(values) if values else None


def _codex(folder):
    args = codex_rpc.arguments(providers.command("codex"), SimpleNamespace(web=False, write=False))
    pipe = transport.Pipe(args, folder, "codex")
    try:
        clock = transport.Clock(8, None, None)
        rpc = codex_rpc.Codex(SimpleNamespace(pipe=pipe, interactive=False))
        rpc.call(clock, "initialize", {"clientInfo": {"name": "nexus", "version": __version__}})
        pipe.send({"method": "initialized", "params": {}})
        result = rpc.call(clock, "account/read", {"refreshToken": False})
        info = result.get("account") if isinstance(result, dict) else None
        if not isinstance(info, dict) or info.get("type") != "chatgpt":
            return [], None
        user = result.get("userId") or info.get("email")
        account = digest(str(user) + "\0" + str(info.get("workspaceName") or "")) if user else None
        try:
            return codex_limits(rpc.call(clock, "account/rateLimits/read", None)), account
        except (transport.Interrupted, OSError, ValueError, KeyError):
            return None, account
    finally:
        pipe.close()


def fetch(name, folder, config):
    """Metadata only, off the GUI thread. Never read credentials or save raw replies."""
    if name not in ("codex", "claude", "agy") or not ConfigStore(config).load()["providers"][name]["enabled"]:
        return [], None
    try:
        if name == "codex":
            return _codex(folder)
        if name == "claude":
            events = claude_quota.query()
            return (claude_limits(events) if events is not None else None), None
        code, text = process.capture(providers.command(name) + ["usage", "--json"], folder,
                                     providers.child_env(), timeout=10, merge=False)
        if code == 0:
            return agy_limits(json.loads(text)), None
    except (providers.CliMissing, transport.Interrupted, OSError, ValueError, KeyError, RecursionError):
        pass
    return None, None
