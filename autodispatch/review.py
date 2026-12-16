"""Advisory review scope from writer deltas and evidence already supplied to Nexus.

Never run project code, infer an assertion from a tool name, or promote a log
to an acceptance decision. Emit only known scope names and bounded file locations, never source text.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

from .policy import is_test_source

_CUES = {
    "reopen": "cancel, switch back, repeat/focus (checkKeys/checkReturn)",
    "sync": "reset/edit then revert, go back mid-save (checkStale/checkUpdates)",
    "focus": "peer refresh/dismiss (checkReturn)",
    "scale": "200% ±1 overlays (checkBreakpoints 'auto',{fit:true})",
    "history": "write vs readback, IDs (checkCommit/checkHistory/checkIsolation)",
}
_STYLE = (".css", ".scss", ".less", ".sass", ".html", ".htm", ".vue", ".svelte")
_SCRIPT = (".js", ".jsx", ".cjs", ".mjs", ".ts", ".tsx", ".html", ".htm", ".vue", ".svelte")
_LAYOUT = re.compile(rb"@(?:media|container)\b|(?:font-size|grid-template-columns)\s*:", re.I)
_SIZE_QUERY = re.compile(rb"\b(?:width|height|inline-size|block-size)\b", re.I)


# A review cue, not a JavaScript parser or proof of a defect. Skip ordinary
# comments and string literals. Pair only direct calls on the same receiver.
_SKIP = (
    rb"""//[^\n]*|/\*.*?(?:\*/|\Z)|<!--.*?(?:-->|\Z)"""
    rb"""|"[^"\\\n]*(?:\\.[^"\\\n]*)*"?|'[^'\\\n]*(?:\\.[^'\\\n]*)*'?"""
    rb"""|`[^`\\]*(?:\\.[^`\\]*)*`?"""
)
_EVENTS = re.compile(
    _SKIP +
    rb"""|(?<![\w$.])(?P<sync>(?:(?:window|globalThis|self)\s*\??\.\s*)?"""
    rb"""(?:addEventListener\s*\(\s*['"]storage['"]\s*,|onstorage\s*=(?!=|>))\s*(?!null\b|undefined\b|\s|[,;)])"""
    rb"""|new\s+(?:(?:window|globalThis|self)\s*\.\s*)?BroadcastChannel\s*\("""
    rb"""|navigator\s*\??\.\s*locks\s*\??\.\s*request\s*\()"""
    rb"""|(?<![\w$.])(?P<parse>JSON\s*\.\s*parse\s*\()"""
    rb"""|(?P<storage>\.\s*getItem\s*\(|\b(?:localStorage|sessionStorage)\b(?=\s*(?:\[|\??\.)))"""
    rb"""|(?P<write>\.\s*setItem\s*\()"""
    rb"""|(?<![\w$.])(?P<target>[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*){0,5})\s*\??\.\s*"""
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
    first = {}
    # Bound regex work even when an otherwise large file has all its cues up front.
    last_write = data.rfind(b"setItem") if locate and (history or writer) else -1
    read_end = max(last_write, data.rfind(b"getItem")) if last_write >= 0 else -1
    awaiting_read = readback = None
    last_handler = max(data.rfind(b"onclose"), data.rfind(b"addEventListener")) if locate and dialog else -1
    paired = observed = parsed = storage = False
    for event in _EVENTS.finditer(data):
        if locate and event.lastgroup in {"sync", "parse", "storage"}:
            first.setdefault(event.lastgroup, event.start())
        if event["sync"]:
            observed = True
        elif event["parse"]:
            parsed = True
        elif event["storage"]:
            storage = True
            if awaiting_read is not None and event["storage"].startswith(b"."):
                gap = data.count(b"\n", awaiting_read, event.start())
                if gap <= 3:
                    readback = awaiting_read, gap
                awaiting_read = None
        elif event["write"] and last_write >= 0:
            # Keep the final mutation even when initialization also writes.
            pos = event.start()
            owner = data[max(0, pos - 48):pos].rstrip().removesuffix(b"?").rstrip()
            if re.search(rb"(?<![\w$])sessionStorage$", owner):
                first["preference"] = pos
                awaiting_read = None
            else:
                first["write"] = awaiting_read = pos
        elif target := event["target"]:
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
            # A later write may only save preferences. Keep the last mutation
            # for helper-based reads and the closest direct readback if distinct.
            pos = first.pop("write")
            if readback and readback[0] != pos:
                marks.append((readback[0], readback[1], _COMMIT))
            marks.append((pos, 3, _COMMIT if readback and readback[0] == pos else _ACTION))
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
    return ". ".join(f"{key}: {_CUES[key]}" for key in targets)


def pending(store, task_id: str) -> list[str]:
    """Union separate author deltas since the last record. Joined turns add no work."""
    keys = set()
    rows = store.q(
        "SELECT payload_json FROM notices WHERE task_id=? AND kind='turn_finished' AND notice_id > "
        "COALESCE((SELECT MAX(n.notice_id) FROM notices n JOIN turns t ON t.turn_id=n.turn_id "
        "WHERE n.task_id=? AND n.kind='turn_finished' AND t.kind='record' AND t.status='COMPLETED' "
        "AND t.gate='PASS'), 0)", (task_id, task_id))
    for row in rows:
        try:
            payload = json.loads(row["payload_json"] or "{}")
        except (ValueError, TypeError):
            continue
        if (isinstance(payload, dict) and payload.get("turn_kind") == "code"
                and payload.get("status") == "COMPLETED" and payload.get("gate") in ("PASS", "PASS_WITH_DENIALS")
                and isinstance(payload.get("review_targets"), list)):
            keys.update(k for k in _CUES if k in payload["review_targets"])
    if "reopen" in keys and "sync" in keys:
        keys.add("focus")
    return [k for k in _CUES if k in keys]


LOG_EXTENSIONS = {".log", ".txt", ".tap", ".out"}
_EXAMPLE_HEADER = re.compile(
    r"^\s*(?:[#>*-]+\s*)?(?:(?:예상|기대|예시|목표)\s*(?:출력|결과|로그)?"
    r"|(?:expected|example|sample|mock)(?:\s+(?:results?|output|logs?))?)\s*[:：]\s*$", re.I,
)
_ACTUAL = re.compile(r"^\s*(?:[#>*-]+\s*)?(?:실제|actual\b)", re.I)
_ANSI = re.compile(r"\x1b\[[\d;]*m")


_RESULT = re.compile(r"nexus-check ([a-z]+) [1-9][0-9]{0,8} (passed|failed)(?: \(([^()\x00-\x1f]{1,256})\))?")
# An explicit test label binds a native runner verdict to one scope.
_NATIVE = re.compile(r"(PASS|FAIL|(?:not )?ok [1-9][0-9]{0,8} -) \[nexus:([a-z]+)\] ([^\x00-\x1f]{1,256})")
_AMBIGUOUS = re.compile(
    r"nexus-check|[?？]|\b(?:fail(?:ed|ures?)?|skip(?:ped)?|pending|unverified|not|n/a|no tests?|required|todo)\b"
    r"|(?<!\d)0% (?:pass|success)|실패|미검증|미실행|미확인|건너뜀|예정|예시", re.I,
)


def log_lines(text: str) -> Iterator[str | None]:
    """Yield observable lines, resetting command context at example boundaries."""
    fence = ""
    example = seen = tap = False
    for line in _ANSI.sub("", text).replace("\r\n", "\n").split("\n"):
        head = line[:2000]
        marker = head.lstrip()[:3]
        if fence:
            if marker == fence and not head.lstrip()[3:].strip(fence[0]).strip():
                fence = ""
            continue
        if marker in ("```", "~~~"):
            fence = marker
            tap = False
            yield None
            continue
        if _EXAMPLE_HEADER.fullmatch(head):
            example, seen, tap = True, False, False
            yield None
            continue
        if example:
            if _ACTUAL.match(head) or (seen and not line.strip()):
                example = False
            else:
                seen = seen or bool(line.strip())
                continue
        if line in {"TAP version 13", "TAP version 14"}:
            tap = True
        elif tap and line.startswith("# nexus-check "):
            line = line[2:]
        elif tap and line.startswith("1.."):
            tap = False
        yield line


def counted_result(line: str) -> tuple[str, str] | None:
    if line.startswith(("PASS ", "FAIL ", "ok ", "not ok ")):
        native = _NATIVE.fullmatch(line)
        if not native or native[2] not in _CUES:
            return None
        title = native[3]
        if (not title.strip() or not title.isprintable() or "[nexus:" in title or "nexus-check" in title
                or re.search(r"#\s*(?:skip|todo)\b", title, re.I)):
            return None
        if native[1].startswith(("FAIL", "not ok")):
            return native[2], "failed"
        return None if _AMBIGUOUS.search(title) else (native[2], "passed")
    match = _RESULT.fullmatch(line)
    if match and match[1] in _CUES:
        note = match[3]
        if note is not None and (not note.strip() or not note.isprintable()
                                or (match[2] == "passed" and _AMBIGUOUS.search(note))):
            return None
        return match[1], match[2]
    return None


def evidence(targets: list[str], sources: list[dict]) -> dict:
    """Only identify gaps in attached logs. A conflicting failure always wins."""
    if not targets:
        return {}
    found, failed = set(), set()
    for source in sources:
        if source.get("kind") or Path(source["source_path"]).suffix.lower() not in LOG_EXTENSIONS:
            continue
        data = source["data"]
        if b"nexus-check " not in data and b"[nexus:" not in data:
            continue
        for line in log_lines(data.decode("utf-8-sig")):
            if line and (result := counted_result(line)) and result[0] in targets:
                found.add(result[0])
                if result[1] == "failed":
                    failed.add(result[0])
    gaps = {"missing": [k for k in targets if k not in found], "failed": [k for k in targets if k in failed]}
    return {k: v for k, v in gaps.items() if v}
