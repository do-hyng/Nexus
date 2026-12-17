"""Advisory review scope from writer deltas and evidence already supplied to Nexus.

Never run project code, infer an assertion from a tool name, or promote a log
to an acceptance decision. Emit only known scope names and bounded file locations, never source text.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from pathlib import Path

from .delegation import turn_context
from .review_web import ReviewRanges, _CUES, hint, note, scope, signals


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
    r"nexus-check|[?？]|\b(?:fail(?:ed|ures?)?|skip(?:ped)?|pending|unverified|not|n/a|required|todo"
    r"|no (?:tests?|execution|results?)|never (?:run|ran|executed|tested))\b"
    r"|(?<!\d)0% (?:pass|success)|실패|미검증|미실행|미확인|미수행|실행\s*안\s*함|건너뜀|예정|예시", re.I,
)


def ambiguous_pass(text: str) -> bool:
    return bool(_AMBIGUOUS.search(text))


def log_lines(text: str) -> Iterator[str | None]:
    for _, line in _numbered_lines(text):
        yield line


def _numbered_lines(text: str) -> Iterator[tuple[int, str | None]]:
    """Yield observable lines, resetting command context at example boundaries."""
    fence = ""
    example = seen = tap = False
    for number, line in enumerate(_ANSI.sub("", text).replace("\r\n", "\n").split("\n"), 1):
        head = line[:2000]
        marker = head.lstrip()[:3]
        if fence:
            if marker == fence and not head.lstrip()[3:].strip(fence[0]).strip():
                fence = ""
            continue
        if marker in ("```", "~~~"):
            fence = marker
            tap = False
            yield number, None
            continue
        if _EXAMPLE_HEADER.fullmatch(head):
            example, seen, tap = True, False, False
            yield number, None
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
        yield number, line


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
        return None if ambiguous_pass(title) else (native[2], "passed")
    match = _RESULT.fullmatch(line)
    if match and match[1] in _CUES:
        note = match[3]
        if note is not None and (not note.strip() or not note.isprintable()
                                or (match[2] == "passed" and ambiguous_pass(note))):
            return None
        return match[1], match[2]
    return None


def _observations(targets: list[str], sources: list[dict]):
    for file, source in enumerate(sources, 1):
        if source.get("kind") or Path(source["source_path"]).suffix.lower() not in LOG_EXTENSIONS:
            continue
        data = source["data"]
        if b"nexus-check " not in data and b"[nexus:" not in data:
            continue
        for number, line in _numbered_lines(data.decode("utf-8-sig")):
            if line and (result := counted_result(line)) and result[0] in targets:
                # Native test labels are stable across TAP reordering. Keep no title or log text.
                match = _NATIVE.fullmatch(line)
                name = hashlib.sha256(match[3].encode()).hexdigest() if match else None
                yield result[0], result[1], name, file, number


def _batch(names: set[str]) -> str:
    # A very large batch must be rechecked as a unit. Reordering is harmless.
    return "batch-" + hashlib.sha256("".join(sorted(names)).encode()).hexdigest()


def evidence(targets: list[str], sources: list[dict], *, conditions=None, observed=None) -> dict:
    """Identify gaps only. Any failure wins, including an unresolved named failure."""
    if not targets:
        return {}
    found, failed = set(), set()
    passed_names = {k: set() for k in targets}
    failed_names = {k: set() for k in targets}
    for key, verdict, name, file, number in _observations(targets, sources):
        found.add(key)
        if observed is not None and (key not in observed or verdict == "failed" and key not in failed):
            observed[key] = {"file": file, "line": number, "result": verdict}
        if verdict == "failed":
            failed.add(key)
        if name and conditions is not None:
            (failed_names if verdict == "failed" else passed_names)[key].add(name)
    if conditions is not None:
        for key in targets:
            keep = conditions.get(key, [])
            prior = {value for value in keep if isinstance(value, str)} if isinstance(keep, list) else set()
            passed = passed_names[key]
            groups = {value for value in prior if value.startswith("batch-")}
            remaining = (prior - groups - passed) | failed_names[key]
            if groups:
                groups.discard(_batch(passed - failed_names[key]))
            if len(remaining) > 64:
                groups.add(_batch(remaining))
                remaining.clear()
            if remaining or groups:
                failed.add(key)
                conditions[key] = sorted(remaining | groups)
            else:
                conditions.pop(key, None)
    gaps = {"missing": [k for k in targets if k not in found and k not in failed],
            "failed": [k for k in targets if k in failed]}
    return {k: v for k, v in gaps.items() if v}


def status(store, task_id: str, sources: list[dict], *, context=None, observed=None) -> dict:
    """A successful draft closes the code batch, never an unresolved failure."""
    row = store.q1(
        "SELECT t.context_json FROM notices n JOIN turns t ON t.turn_id=n.turn_id AND t.task_id=n.task_id "
        "WHERE n.task_id=? AND n.kind='turn_finished' AND t.kind='record' AND t.status='COMPLETED' "
        "AND t.gate='PASS' ORDER BY n.notice_id DESC LIMIT 1", (task_id,))
    metadata = turn_context(row)
    prior = metadata.get("review_gaps")
    prior = prior if isinstance(prior, dict) else {}

    def known(key):
        items = prior.get(key)
        return {k for k in _CUES if isinstance(items, list) and k in items}

    failed = known("failed")
    targets = set(pending(store, task_id)) | failed | known("missing")
    if {"reopen", "sync"} <= targets:
        targets.add("focus")
    checks = metadata.get("review_conditions")
    checks = {k: checks[k] for k in failed if k in checks} if isinstance(checks, dict) else {}
    gaps = evidence([k for k in _CUES if k in targets], sources, conditions=checks, observed=observed)
    if context is not None and checks:
        context["review_conditions"] = checks
    missing = set(gaps.get("missing", []))
    unresolved = set(gaps.get("failed", [])) | (failed & missing)
    return {key: [k for k in _CUES if k in values] for key, values in
            (("missing", missing - failed), ("failed", unresolved)) if values}
