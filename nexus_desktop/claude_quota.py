"""Read the built-in Claude Code /usage command outside the user's project."""
from __future__ import annotations

import json
import re
import tempfile
import time

from PySide6.QtCore import QDate, QDateTime, QTime, QTimeZone

from nexus_terminal import process, providers

# Older clients may interpret a slash command in print mode as a model prompt.
# Start at the version verified to emit local_command=usage with zero turns.
_MIN_VERSION = (2, 1, 358)
_ARGS = ["-p", "/usage", "--output-format", "json", "--no-session-persistence",
         "--safe-mode", "--strict-mcp-config", "--setting-sources", "", "--no-chrome",
         "--tools", "", "--permission-prompts", "none", "--max-turns", "0"]
_blocked = set()
_WINDOW = re.compile(r"Current (session|week(?: \((all models|(?:Opus|Sonnet)(?: only)?)\))?)"
                     r":?\s+(\d{1,3}(?:\.\d+)?)%\s+used\b(.*)", re.I)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_DATE = re.compile(r"(?:([a-z]{3}) (\d{1,2})(?:,| at)? )?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?"
                   r"(?: \(([A-Za-z0-9_+./-]{1,72})\))?", re.I)


def _reset(text, now):
    """The CLI prints a wall clock and IANA zone, usually without the year."""
    relative = re.fullmatch(r"in\s+(?:(\d{1,2})d\s*)?(?:(\d{1,3})h\s*)?(?:(\d{1,2})m)?", text, re.I)
    if relative:
        days, hours, minutes = (int(v or 0) for v in relative.groups())
        seconds = (days * 24 + hours) * 3600 + minutes * 60
        return now + seconds if 0 < seconds <= 604800 else None
    hit = _DATE.fullmatch(text)
    if not hit:
        return None
    month, day, hour, minute, suffix, zone = hit.groups()
    hour = int(hour)
    if suffix:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if suffix.lower() == "pm" else 0)
    clock = QTime(hour, int(minute or 0))
    tz = QTimeZone(zone.encode("ascii")) if zone else QTimeZone.systemTimeZone()
    if not tz.isValid() or not clock.isValid():
        return None
    today = QDateTime.fromSecsSinceEpoch(now, tz).date()
    if month:
        if month.lower() not in _MONTHS:
            return None
        number = _MONTHS.index(month.lower()) + 1
        dates = [QDate(today.year() + n, number, int(day)) for n in (-1, 0, 1)]
    else:
        dates = [today, today.addDays(1)]
    # Do not roll an expired dated window into next year or invent a DST time.
    for date in dates:
        stamp = QDateTime(date, clock, tz, QDateTime.TransitionResolution.Reject)
        if not stamp.isValid():
            continue
        epoch = stamp.toSecsSinceEpoch()
        if (abs(epoch - now) <= 8 * 86400 if month else now <= epoch <= now + 86400):
            return epoch
    return None


def parse(text, now):
    """Read only quota headings. Never use per-session shares or prompt excerpts."""
    events = {}
    lines = text.splitlines()
    for i, raw in enumerate(lines):
        line = raw.strip()
        if line.lower().startswith(("what's contributing", "what’s contributing", "last 24h", "extra usage")):
            break
        if not line.lower().startswith("current "):
            continue
        if "%" not in line and i + 1 < len(lines):
            line += " " + lines[i + 1].strip()
            if i + 2 < len(lines) and lines[i + 2].strip().lower().startswith("resets "):
                line += " " + lines[i + 2].strip()
        match = _WINDOW.fullmatch(line)
        if not match or float(match[3]) > 100:
            continue
        kind = "five_hour" if match[1].lower() == "session" else "seven_day"
        if match[2] and match[2].lower() != "all models":
            kind += "_" + match[2].split()[0].lower()
        reset = re.search(r"\bresets\s+(.+)$", match[4], re.I)
        events.setdefault(kind, (float(match[3]) / 100, _reset(reset[1], now) if reset else None))
    return events


def _local_only(data):
    if not isinstance(data, dict) or data.get("type") != "result" or data.get("local_command") != "usage":
        return False
    usage = data.get("usage")
    return (isinstance(usage, dict) and not data.get("modelUsage")
            and all(type(data.get(k)) in (int, float) and data[k] == 0
                    for k in ("num_turns", "duration_api_ms", "total_cost_usd"))
            and all(type(usage.get(k)) is int and usage[k] == 0
                    for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")))


def query():
    """Return reported windows, {} if unsupported, or None for a transient failure."""
    exe = providers.command("claude")
    env = providers.run_env("claude")
    with tempfile.TemporaryDirectory(prefix="nexus-quota-", dir=env.get("TEMP")) as folder:
        code, version = process.capture(exe + ["--version"], folder, env, timeout=5, merge=False)
        if code != 0:
            return None
        match = re.fullmatch(r"(\d{1,5})\.(\d{1,5})\.(\d{1,5}) \(Claude Code\)", version.strip())
        if not match or tuple(map(int, match.groups())) < _MIN_VERSION:
            return {}
        key = (*exe, version.strip())
        if key in _blocked:
            return {}
        code, text = process.capture(exe + _ARGS, folder, env, timeout=12, merge=False)
    if code != 0:
        return None
    data = json.loads(text)
    if not _local_only(data):
        # A changed client must not get another automatic attempt this run.
        _blocked.add(key)
        return {}
    if data.get("is_error") is not False or data.get("subtype") != "success" or not isinstance(data.get("result"), str):
        return None
    return parse(data["result"], int(time.time())) or None
