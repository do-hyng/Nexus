"""Optional browser cues from bounded bytes already being hashed. No source is returned."""
from __future__ import annotations

import re
from pathlib import Path

from .policy import is_test_source

_CUES = {
    "reopen": "switch back focus",
    "sync": "simultaneous two tabs, same-ID reset/revert, back mid-save, warn pending reload checkStale/checkUpdates",
    "focus": "peer edit>confirm checkReturn",
    "scale": "narrow 200% 10+/3+ digits together overlay edge checkBreakpoints 'auto',{fit:true}",
    "history": "past readback checkCommit/checkHistory/checkIsolation",
}
_STYLE = (".css", ".scss", ".less", ".sass", ".html", ".htm", ".vue", ".svelte")
_SCRIPT = (".js", ".jsx", ".cjs", ".mjs", ".ts", ".tsx", ".html", ".htm", ".vue", ".svelte")
_LAYOUT = re.compile(rb"@(?:media|container)\b|(?:font-size|grid-template-columns)\s*:", re.I)
_SIZE_QUERY = re.compile(rb"\b(?:width|height|inline-size|block-size)\b", re.I)


# A review cue, not a JavaScript parser or proof of a defect. Skip ordinary
# comments and string literals. Pair a direct receiver or the same function
# called with one short literal ID. Never infer aliases or evaluate expressions.
_SKIP = (
    rb"""//[^\n]*|/\*.*?(?:\*/|\Z)|<!--.*?(?:-->|\Z)"""
    rb"""|"[^"\\\n]*(?:\\.[^"\\\n]*)*"?|'[^'\\\n]*(?:\\.[^'\\\n]*)*'?"""
    rb"""|`[^`\\]*(?:\\.[^`\\]*)*`?"""
)
_EVENTS = re.compile(
    _SKIP +
    rb"""|(?P<sync>(?<![\w$.])(?:(?:(?:window|globalThis|self)\s*\??\.\s*)?"""
    rb"""(?:addEventListener\s*\(\s*['"]storage['"]\s*,|onstorage\s*=(?!=|>))\s*(?!null\b|undefined\b|\s|[,;)])"""
    rb"""|new\s+(?:(?:window|globalThis|self)\s*\.\s*)?BroadcastChannel\s*\()"""
    rb"""|(?<![\w$])navigator\s*\??\.\s*locks\s*\??\.\s*request\s*\()"""
    rb"""|(?P<guard>(?<![\w$])navigator\s*\??\.\s*locks(?=[ \t]*(?:[;),:&|\r\n}]|$)))"""
    rb"""|(?<![\w$.])(?P<parse>JSON\s*\.\s*parse\s*\()"""
    rb"""|(?P<storage>\.\s*getItem\s*\(|\b(?:localStorage|sessionStorage)\b(?=\s*(?:\[|\??\.)))"""
    rb"""|(?P<write>\.\s*setItem\s*\()"""
    rb"""|(?<![\w$.])(?P<target>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*){0,5})"""
    rb"""(?:\s*\(\s*(?P<quote>['"])(?P<key>[.#]?[\w:$\x80-\xff-]{1,128})(?P=quote)\s*\))?\s*\??\.\s*"""
    rb"""(?:(?P<open>showModal\s*\()|(?P<dismiss>close\s*\()|onclose\s*=(?!=|>)\s*(?!null\b|undefined\b|\s)"""
    rb"""|addEventListener\s*\(\s*['"]close['"]\s*,)""", re.S,
)


_LAYOUT_EVENT = re.compile(_SKIP + rb"|(?P<layout>" + _LAYOUT.pattern + rb")", re.I | re.S)
_NONE = (False, False, False, False)


# Keep one bounded batch across files. A late commit must still fit after
# several breakpoints and a view that only saves preferences.
_READ, _EXTRA_WIDTH, _WIDTH, _ACTION, _COMMIT = range(1, 6)


class ReviewRanges(dict[str, int]):
    """At most eight spans, returned in source order. Earlier ties win."""

    def offer(self, span: str, priority: int) -> None:
        candidates = {**self, span: priority}
        while len(candidates) > 8 or len(" ".join(candidates).encode()) > 512:
            weakest = min(reversed(candidates), key=candidates.__getitem__)
            if weakest == span:
                return  # The candidate did not fit. Keep every existing range.
            del candidates[weakest]
        self.clear()
        self.update(candidates)

    def needs_write(self, data: bytes) -> bool:
        return (_COMMIT not in self.values() and len(data) <= 128 * 1024
                and b"setItem" in data and b"getItem" in data)


def _ranges(rel: str, data: bytes, marks: list[tuple[int, int, int]], anchors: list[str] | ReviewRanges) -> None:
    """First-pass review locations only. Bound both CLI arguments and excerpt size."""
    if not marks:
        return
    lines = data.split(b"\n")
    total = len(lines) - (not lines[-1])
    def fits(lo, hi):
        return sum(map(len, lines[lo - 1:hi])) <= 1800

    merged = []
    for pos, radius, rank in sorted(marks):
        line = 1 + data.count(b"\n", 0, pos)
        # A long neighboring literal must not erase a short actionable location.
        while radius >= 0:
            start, last = max(1, line - radius), min(total, line + radius)
            if fits(start, last):
                break
            radius -= 1
        else:
            continue
        if merged and start <= merged[-1][1] + 1:
            left, right, prior = merged[-1]
            if fits(min(left, start), max(right, last)):
                merged.pop()
                start, last = min(left, start), max(right, last)
                rank = max(prior, rank)
            else:
                start = right + 1
        if start <= last:
            merged.append((start, last, rank))
    batch = anchors if isinstance(anchors, ReviewRanges) else ReviewRanges.fromkeys(anchors, _ACTION)
    for start, last, rank in merged:
        batch.offer(f"{rel}:{start}-{last}", rank)
    if isinstance(anchors, list):
        anchors[:] = batch


# Locate callers only for named, unambiguous wrappers of a real storage write.
# This is navigation, never a claim about execution or concurrency safety.
_CALLS = re.compile(
    _SKIP +
    rb"|(?<![\w$.])(?:function\s+(?P<fn>[\w$]+)\s*\([^()]{0,160}\)"
    rb"|(?:const|let|var)\s+(?P<arrow>[\w$]+)\s*=\s*(?:async\s*)?\([^(){}]{0,160}\)\s*=>)\s*\{"
    rb"|(?P<brace>[{}])|(?P<write>\.\s*setItem\s*\()|(?<![\w$.])(?P<call>[\w$]+)\s*\(", re.S,
)


def _write_callers(data: bytes, writes: set[int]) -> list[int]:
    """Two local call sites at most, without loading more files or returning identifiers."""
    if not writes or (b"function" not in data and b"=>" not in data):
        return []
    stack = [None]
    defined, ambiguous, callers, owners = set(), set(), {}, {}
    first_local = {}
    for token in _CALLS.finditer(data):
        if name := token["fn"] or token["arrow"]:
            if name in defined:
                ambiguous.add(name)
            defined.add(name)
            stack.append(name)
        elif token["brace"]:
            if token["brace"] == b"{":
                stack.append(stack[-1])
            elif len(stack) > 1:
                stack.pop()
        elif token["write"] and token.start() in writes and stack[-1]:
            owners[stack[-1]] = None
        elif name := token["call"]:
            if not data[max(0, token.start() - 48):token.start()].rstrip().endswith(b"."):
                call = token.start(), stack[-1]
                if stack[-1]:
                    first_local.setdefault(name, call)
                callers[name] = call

    sites = []
    for writer in owners:
        name = writer
        while name in callers and name not in ambiguous:
            # A shared transaction can precede one-off recovery or export calls.
            pos, parent = callers[name]
            if name in first_local:
                early, owner = first_local[name]
                if parent is None or (name != writer and owner in callers and parent not in callers
                                      and owner not in ambiguous):
                    pos, parent = early, owner
            name = parent
            if pos in sites:
                break
            sites.append(pos)
            if len(sites) == 2:
                return sites
    return sites


def _storage_slot(data: bytes, call: re.Match) -> tuple[bytes, bytes] | None:
    """Compare simple receivers and keys locally. No expressions or returned source."""
    owner = re.search(rb"(?<![\w$.])([\w$]+(?:\.[\w$]+)*)\s*\??$", data[max(0, call.start() - 96):call.start()])
    key = re.match(rb"""\s*([\w$.]+|"[^"\\]*"|'[^'\\]*')\s*[,)]""", data[call.end():call.end() + 96])
    return (owner[1], key[1]) if owner and key else None


def signals(rel: str, data: bytes, *, anchors: list[str] | ReviewRanges | None = None) -> tuple[bool, bool, bool, bool]:
    """Inspect only the bounded bytes already needed for a changed-file hash."""
    name = rel.casefold()
    if (not name.endswith(_STYLE + _SCRIPT) or name.endswith((".d.ts", ".min.js", ".min.css"))
            or len(data) > 1024 * 1024 or b"\0" in data):
        return _NONE
    path = Path(name)
    if (name.startswith(".nexus-captures-") or is_test_source(path)
            or set(path.parts) & {"node_modules", "vendor", "dist", "coverage"}):
        return _NONE
    locate = (anchors is not None and len(data) <= 128 * 1024
              and re.fullmatch(r"\w[\w./-]{0,95}", rel) and "/." not in rel)
    marks = []
    layout = False
    if name.endswith(_STYLE) and _LAYOUT.search(data):
        fallback = []
        for event in _LAYOUT_EVENT.finditer(data):
            if event["layout"]:
                layout = True
                if not locate or b"@" not in data:
                    break
                if event["layout"].startswith(b"@"):
                    query = data[event.end():event.end() + 256].partition(b"{")[0]
                    if _SIZE_QUERY.search(query):
                        marks.append((event.start(), 0, _EXTRA_WIDTH if marks else _WIDTH))
                    elif len(fallback) < 3:
                        fallback.append((event.start(), 0, _READ))
                    if len(marks) == 3:
                        break
        if not marks:
            marks.extend(fallback)
    dialog = b"showModal" in data and b"close" in data
    sync = (b"onstorage" in data or b"BroadcastChannel" in data or (b"storage" in data and b"addEventListener" in data)
            or (b"locks" in data and b"navigator" in data and b"request" in data))
    history = b"JSON" in data and b"parse" in data and (b"getItem" in data or b"Storage" in data)
    writer = locate and b"setItem" in data and b"getItem" in data
    if not name.endswith(_SCRIPT) or not (dialog or sync or history or writer):
        if locate:
            _ranges(rel, data, marks, anchors)
        return False, False, layout, False
    opened, closed, handlers = {}, {}, {}
    receiver = None
    lock_guard = None
    first = {}
    # Bound regex work even when an otherwise large file has all its cues up front.
    last_write = data.rfind(b"setItem") if locate and (history or writer) else -1
    read_end = max(last_write, data.rfind(b"getItem")) if last_write >= 0 else -1
    awaiting_read = readback = first_pair = None
    writes = set()
    last_handler = max(data.rfind(b"onclose"), data.rfind(b"addEventListener")) if locate and dialog else -1
    paired = observed = parsed = storage = False
    for event in _EVENTS.finditer(data):
        if locate and event.lastgroup in {"sync", "parse", "storage"}:
            first.setdefault(event.lastgroup, event.start())
        if event["sync"]:
            observed = True
        elif event["guard"] and writer and lock_guard is None:
            lock_guard = event.start()
        elif event["parse"]:
            parsed = True
        elif event["storage"]:
            storage = True
            if awaiting_read is not None and event["storage"].startswith(b"."):
                pos = awaiting_read.start()
                gap = data.count(b"\n", pos, event.start())
                if gap <= 3:
                    readback = pos, gap
                # A later cache write may have a shorter readback. Also keep
                # the first matching pair across intervening error handling.
                if first_pair is None and gap <= 8:
                    slot = _storage_slot(data, awaiting_read)
                    if slot and slot == _storage_slot(data, event):
                        first_pair = pos, event.start(), max(2, gap // 2)
                awaiting_read = None
        elif event["write"] and last_write >= 0:
            # Keep the final mutation even when initialization also writes.
            pos = event.start()
            owner = data[max(0, pos - 48):pos].rstrip().removesuffix(b"?").rstrip()
            if re.search(rb"(?<![\w$])sessionStorage$", owner):
                first["preference"] = pos
                awaiting_read = None
            else:
                first["write"], awaiting_read = pos, event
                writes.add(pos)
        elif event["target"]:
            target = event["target"], event["key"]
            (opened if event["open"] else closed).setdefault(target, event.start())
            if last_handler >= 0 and not (event["open"] or event["dismiss"]):
                handlers.setdefault(target, event.start())
            if not paired and target in opened and target in closed:
                paired, receiver = True, target
        if ((paired or not dialog) and (observed or not sync) and ((parsed and storage) or not history)
                and (not writer or storage) and event.end() > read_end
                and (event.end() > last_handler or receiver in handlers)):
            break
    if locate:
        if paired:
            # A method call and the deferred event that restores focus can be far apart.
            marks.extend([(opened[receiver], 3, _ACTION), (closed[receiver], 5, _ACTION)])
            if receiver in handlers and handlers[receiver] != closed[receiver]:
                marks.append((handlers[receiver], 5, _ACTION))
        # Leave room for the store when the UI also persists preferences.
        if paired and observed and parsed and storage:
            first.pop("storage", None)
            first.pop("preference", None)
        if "write" in first and storage:
            # Show optional-lock fallbacks near real writes. A feature check does not establish synchronization.
            if lock_guard is not None:
                marks.append((lock_guard, 3, _ACTION))
            callers = _write_callers(data, writes)
            marks.extend((pos, 1, _ACTION) for pos in callers)
            # A later write may only save preferences. Keep the last mutation
            # for helper-based reads and the closest direct readback if distinct.
            if first_pair and (not readback or first_pair[0] != readback[0]):
                write, read, radius = first_pair
                marks.extend((at, radius, _COMMIT) for at in (write, read))
            pos = first.pop("write")
            if readback and readback[0] != pos:
                marks.append((readback[0], readback[1], _COMMIT))
            radius = 1 if callers and not readback else 3
            marks.append((pos, radius, _COMMIT if readback and readback[0] == pos else _ACTION))
        marks.extend((pos, 3, _ACTION if kind == "sync" else _READ)
                     for kind, pos in first.items() if kind == "sync" or (parsed and storage))
        _ranges(rel, data, marks, anchors)
    return paired, observed, layout, parsed and storage


def scope(post: dict) -> list[str]:
    flags = {"reopen": post.get("dialog_reentry"), "sync": post.get("client_sync"),
             "scale": post.get("text_layout"), "history": post.get("stored_records")}
    flags["focus"] = flags["reopen"] is True and flags["sync"] is True
    return [k for k in _CUES if flags[k] is True]


def hint(targets: list[str]) -> str:
    return "\n".join(f"{key} {_CUES[key]}" for key in targets)


def note(targets: list[str]) -> str:
    if not targets:
        return "Provider finished. Codex has not reviewed, accepted or committed this work."
    note = "UI not reviewed. Run assertions before drafting."
    if "focus" in targets:
        note += " old confirmation, draft+Enter."
    if "sync" in targets and "history" in targets:
        note += " checkRace/checkWrites same tick saves ±lock, lost ack+edited retry."
    if "scale" in targets:
        note += " textIssues."
    return note
