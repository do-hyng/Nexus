"""Usage: python ranges.py FILE:START-END [FILE:START- ...]
Use project-relative UTF-8 files and 1-based inclusive lines. Leave END blank
for EOF. Resume with the arguments in [remaining].
  --outline FILE ...                 line counts and declarations
  --locate 'term|other' FILE ...     literal match positions
  --near 4 'term|other' FILE ...     matches with context
  --topic code,wait or code wait     packaged help (delegate = code, context = filters)
"""
from __future__ import annotations

from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
from typing import NamedTuple

_LIMIT = 24 * 1024  # UTF-8 bytes, including headers and continuation
_MAX_SPEC = 1024
_TOPICS = {"code": "delegate code", "research": "delegate research", "record": "delegate record",
           "edits": "Targeted prose corrections", "wait": "Waiting and continuation",
           "providers": "Provider setup", "filters": "Evidence options", "receipts": "Receipt and response size"}


def _launcher(root: Path) -> str:
    """Return just this installation's launcher. Never print or execute the manifest."""
    manifest = root / "scripts" / ".nexus-manifest.json"
    if manifest.resolve(strict=True) != manifest:
        raise ValueError("Expected the installed manifest.")
    info = json.loads(manifest.read_text(encoding="utf-8-sig"))
    if (not isinstance(info, dict) or info.get("product") != "nexus"
            or not all(isinstance(info.get(k), str) for k in ("skill_dir", "launcher_dir", "launcher_path"))):
        raise ValueError("Invalid Nexus manifest.")
    exe = Path(info["launcher_path"])
    if (not exe.is_absolute() or Path(info["skill_dir"]) != root
            or exe != Path(info["launcher_dir"]) / "nexus.cmd"
            or any(ord(c) < 32 for c in str(exe)) or not exe.is_file() or exe.resolve(strict=True) != exe):
        raise ValueError("Check the installed launcher path.")
    return str(exe) + "\n"


def _probe_help(root: Path) -> str:
    """Only the packaged usage comments are public, never arbitrary absolute paths."""
    path = root / "scripts/probes.cjs"
    if path.resolve(strict=True) != path:
        raise ValueError("Expected the packaged probes.")
    with path.open(encoding="utf-8-sig") as stream:
        header, mark, _ = stream.read(4096).partition("'use strict';")
    if not mark or not header or not all(line.startswith("//") for line in header.splitlines()):
        raise ValueError("Invalid probe header.")
    return header


def _command_help(root: Path) -> str:
    path = root / "references/commands.md"
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError("Expected the packaged command reference.")
    with path.open("rb") as stream:
        body = stream.read(_LIMIT + 1)
    if len(body) > _LIMIT or b"\0" in body:
        raise ValueError("Invalid command reference.")
    return body.decode("utf-8-sig").replace("\r\n", "\n")


def _topic(names: str) -> bytes:
    aliases = {"delegate": "code", "context": "filters"}
    wanted = dict.fromkeys(aliases.get(s, s) for s in names.split(",")) if len(names) <= _MAX_SPEC else {}
    if not wanted or not wanted.keys() <= _TOPICS.keys() | {"launcher", "probes"}:
        raise ValueError("Use --topic code or --topic code,wait. Choose launcher|probes|context|" + "|".join(_TOPICS))
    root = Path(__file__).resolve().parents[1]
    parts = []
    if "launcher" in wanted:
        parts.append(_launcher(root))
        del wanted["launcher"]
    if "probes" in wanted:
        parts.append(_probe_help(root))
        del wanted["probes"]
    if wanted:
        sections = re.split(r"(?m)(?=^## )", _command_help(root))
        for name in wanted:
            selected = [s for s in sections if s.startswith("## ") and _TOPICS[name] in s.partition("\n")[0]]
            if len(selected) != 1:
                raise ValueError("Command section missing or ambiguous.")
            parts.append(selected[0].rstrip() + "\n")
    data = "".join(parts).encode("utf-8")
    if len(data) > _LIMIT:
        raise ValueError("Sections exceed the budget. Request fewer topics.")
    return data


class Span(NamedTuple):
    path: Path
    start: int
    required: int  # largest explicitly requested line, even when merged with an open end
    to_eof: bool


def _private(path: Path) -> bool:
    return (any(part.lower() in {".git", ".ssh", ".aws"} for part in path.parts)
            or path.name.lower().startswith((".env", "id_rsa", "id_ed25519"))
            or path.name.lower() in {"credentials.json", "secrets.json", ".npmrc", ".pypirc", ".netrc"}
            or path.suffix.lower() in {".pem", ".key", ".pfx"})


def _plan(specs: list[str]) -> list[Span]:
    if not specs or sum(len(s.encode("utf-8")) + 1 for s in specs) > _MAX_SPEC:
        raise ValueError("Provide up to 1024 bytes of project-relative FILE:START-END arguments.")
    grouped: dict[Path, list[tuple[int, int, bool]]] = {}
    root = Path.cwd()
    for arg in specs:
        name, _, lines = arg.rpartition(":")
        match = re.fullmatch(r"([1-9][0-9]{0,8})-([1-9][0-9]{0,8})?", lines)
        if not match or not name or ":" in name or any(ord(c) < 32 for c in name):
            raise ValueError("Expected relative UTF-8 FILE:START-END or FILE:START- with 1-based lines. "
                             "For helper usage run the helper with --help.")
        path = Path(name)
        if path.anchor or ".." in path.parts or _private(path):
            raise ValueError("Only project files are supported. For helper usage run the helper with --help.")
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            raise ValueError("Expected a regular file inside the project.")
        rel = resolved.relative_to(root)
        if _private(rel):
            raise ValueError("Private metadata is excluded.")
        start = int(match[1])
        end = int(match[2]) if match[2] else start
        if end < start:
            raise ValueError("Range ends before it starts.")
        grouped.setdefault(rel, []).append((start, end, not match[2]))
    plan: list[Span] = []
    for rel, runs in grouped.items():
        for start, end, to_eof in sorted(runs):
            if plan and rel == plan[-1].path and (plan[-1].to_eof or start <= plan[-1].required + 1):
                prior = plan.pop()
                start = prior.start
                end = max(end, prior.required)
                to_eof |= prior.to_eof
            plan.append(Span(rel, start, end, to_eof))
    return plan


def _lines(stream):
    # BytesIO is already bounded. Limit each disk read even for one very long line.
    if isinstance(stream, BytesIO):
        return stream
    return iter(lambda: stream.readline(_LIMIT + 1), b"")


def _locations(args: list[str], buffers: dict[Path, bytes] | None = None):
    """Map literal terms to lines without returning source text or guessing EOF."""
    if len(args) < 2 or len(args[0].encode("utf-8")) > _MAX_SPEC:
        raise ValueError("Use --locate 'word|other' FILE ...")
    terms = dict.fromkeys(args[0].split("|"))
    if len(terms) > 16 or "" in terms or any(ord(c) < 32 for c in args[0]):
        raise ValueError("Provide 1–16 nonempty literal terms.")
    runs = 0
    budget = 256 * 1024 if buffers is not None else 0
    for path, *_ in _plan([name + ":1-" for name in args[1:]]):
        hits = {term: [] for term in terms}
        captured = None
        number = 0
        with path.open("rb") as stream:
            if budget and os.fstat(stream.fileno()).st_size <= budget:
                data = stream.read(budget + 1)
                if len(data) <= budget:
                    captured = data
                else:  # Grew after fstat. Keep the memory limit and scan as a stream.
                    stream.seek(0)
            source = BytesIO(captured) if captured is not None else stream
            for number, raw in enumerate(_lines(source), 1):
                if len(raw) > _LIMIT or 0 in raw:  # NUL byte
                    raise ValueError("Binary data or long line. Use a narrower native view.")
                line = raw.decode("utf-8-sig" if number == 1 else "utf-8")
                for term, spans in hits.items():
                    if term in line:
                        if spans and spans[-1][1] == number - 1:
                            spans[-1][1] = number
                        else:
                            runs += 1
                            if runs > 1024:
                                raise ValueError("Too many matches. Narrow the terms or files.")
                            spans.append([number, number])
        if captured is not None and buffers is not None and any(hits.values()):
            buffers[path] = captured
            budget -= len(captured)
        yield path.as_posix(), number, hits


# Navigation hints, not a parser. Never include signatures, arguments or bodies.
_DECLARATION = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:"
    r"(?:class|def|function\s*\*?|func|fn)\s+([^\W\d]\w{0,79})\b"
    r"|(?:const|let|var)\s+([a-zA-Z_$][\w$]{0,79})\s*=\s*(?:async\s+)?"
    r"(?:function\b|(?:\([^()]*\)|\w+)\s*=>)"
    r"|(?:await\s+)?(test|it|describe|step)\s*\("
    r"|(@media|@container)\b)"
)


def _outline(names: list[str]) -> bytes:
    """One bounded map, including EOF for files with no recognized declarations."""
    result = {}
    for path, *_ in _plan([name + ":1-" for name in names]):
        at = {}
        number = omitted = 0
        with path.open("rb") as stream:
            for number, raw in enumerate(_lines(stream), 1):
                if len(raw) > _LIMIT or 0 in raw:
                    raise ValueError("Binary data or long line. Use a narrower native view.")
                line = raw.decode("utf-8-sig" if number == 1 else "utf-8")
                match = _DECLARATION.match(line[:512])
                if match:
                    if len(at) < 96:
                        at[number] = match[match.lastindex]
                    else:
                        omitted += 1
        result[path.as_posix()] = {"lines": number, "at": at, **({"omitted": omitted} if omitted else {})}
    return _map_bytes(result)


def _locate(args: list[str]) -> bytes:
    result = {}
    for name, number, hits in _locations(args):
        result[name] = {"lines": number, "hits": {
            term: ",".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)
            for term, spans in hits.items()}}
    return _map_bytes(result)


def _map_bytes(result: dict) -> bytes:
    data = (json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > _LIMIT:
        raise ValueError("Too many terms or paths. Narrow the search.")
    return data


def _bounds_error(plan: list[Span], pos: int, number: int) -> ValueError:
    """On failure only, report other small files needing corrections in the same batch."""
    first = plan[pos].path
    errors = [f"{first} ends at line {number}"]
    # Runs are grouped by file in ascending order. Only the last bound matters.
    remaining = {s.path: s.required for s in plan[pos + 1:] if s.path != first}
    budget = 256 * 1024
    for path, required in remaining.items():
        if len(errors) >= 8 or not budget:
            break
        if path.resolve(strict=True) != Path.cwd() / path or not path.is_file():
            raise ValueError("Project path changed. Repeat the lookup.")
        if path.stat().st_size > budget:
            continue
        with path.open("rb") as stream:
            data = stream.read(budget + 1)
        if len(data) > budget:
            break
        budget -= len(data)
        count = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        if count < required:
            errors.append(f"{path} ends at line {count}")
    return ValueError(". ".join(errors) + ". Use FILE:START- for the tail or --outline FILE ... for all lengths.")


def render(specs: list[str]) -> bytes:
    if specs in (["-h"], ["--help"]):
        return __doc__.encode("utf-8")
    if specs and specs[0] == "--outline":
        return _outline(specs[1:])
    if specs and specs[0] == "--locate":
        return _locate(specs[1:])
    if specs and specs[0] == "--topic":
        return _topic(",".join(specs[1:]))
    if len(specs) == 1:
        # Also handle a direct link to the installed help from outside the project.
        name, _, lines = specs[0].rpartition(":")
        root = Path(__file__).resolve().parents[1]
        if Path(name) == root / "references/commands.md" and re.fullmatch(r"[1-9]\d{0,2}-[1-9]\d{0,2}", lines):
            start, stop = map(int, lines.split("-"))
            help_lines = _command_help(root).splitlines(True)
            if start <= stop <= len(help_lines):
                return "".join(help_lines[start - 1:stop]).encode("utf-8")
            raise ValueError(f"commands.md ends at line {len(help_lines)}. Use --topic record or --topic filters.")
        if Path(name) == root / "scripts/probes.cjs" and re.fullmatch(r"1-[1-9][0-9]{0,2}", lines):
            header = _probe_help(root).splitlines(True)
            stop = int(lines[2:])
            if stop <= len(header):
                return "".join(header[:stop]).encode("utf-8")
    # Reuse small files within this invocation only. Larger inputs still stream.
    buffers: dict[Path, bytes] = {}
    reserve = 2048
    if specs and specs[0] == "--near":
        cursor = re.fullmatch(r"([0-9]|[1-3][0-9]|40)(?:@([1-9][0-9]{0,8}))?", specs[1]) if len(specs) >= 4 else None
        if not cursor:
            raise ValueError("Use --near 0..40 'word|other' FILE ...")
        radius, resume = int(cursor[1]), int(cursor[2] or 1)
        # The search and the file list each have their own 1 KiB limit.
        reserve = max(reserve, len(json.dumps(specs, ensure_ascii=False).encode("utf-8")) + 64)
        plan = []
        for name, count, hits in _locations(specs[2:], buffers):
            first = last = 0
            for start, stop in sorted(r for spans in hits.values() for r in spans):
                lo, hi = max(resume, start - radius), min(count, stop + radius)
                if lo > hi:
                    continue
                if first and lo > last + 1:
                    plan.append(Span(Path(name), first, last, False))
                    first = 0
                first, last = first or lo, max(last, hi)
            if first:
                plan.append(Span(Path(name), first, last, False))
            resume = 1
        if not plan:
            return b"[no matches]\n"
    else:
        plan = _plan(specs)
    output = bytearray()
    pos = 0
    while pos < len(plan):
        path = plan[pos].path
        if path.resolve(strict=True) != Path.cwd() / path:
            raise ValueError("Project path changed. Repeat the lookup.")
        number = 0
        with (BytesIO(buffers.pop(path)) if path in buffers else path.open("rb")) as stream:
            for number, raw in enumerate(_lines(stream), 1):
                if len(raw) > _LIMIT:
                    raise ValueError("Long line encountered. Use a narrower native view.")
                _, start, end, to_eof = plan[pos]
                if number < start:
                    continue
                data = raw.decode("utf-8-sig" if number == 1 else "utf-8").rstrip("\r\n")
                if "\0" in data:
                    raise ValueError("Binary data is not supported.")
                head = f"[{path.as_posix()}:{start}]\n" if number == start else ""
                line = (head + data + "\n").encode("utf-8")
                if len(output) + len(line) > _LIMIT - reserve:
                    if not output:
                        raise ValueError("One line exceeds the budget. Use a narrower native view.")
                    plan[pos] = Span(path, number, max(number, end), to_eof)
                    todo = []
                    for p, a, b, through in plan[pos:]:
                        if not through or b > a:
                            todo.append(f"{p.as_posix()}:{a}-{b}")
                        if through:
                            todo.append(f"{p.as_posix()}:{b}-")
                    # Sparse matches can expand a short query into hundreds of
                    # path arguments. Resume the original query at the first
                    # unread line instead, without a cache or prior files.
                    if sum(len(t.encode("utf-8")) + 1 for t in todo) > _MAX_SPEC:
                        if specs[0] != "--near":
                            raise ValueError("Too many remaining paths. Request fewer ranges.")
                        names = dict.fromkeys(s.path.as_posix() for s in plan[pos:])
                        todo = ["--near", f"{radius}@{number}", specs[2], *names]
                    tail = ("[remaining] " + json.dumps(todo, ensure_ascii=False) + "\n").encode("utf-8")
                    if len(output) + len(tail) > _LIMIT:
                        raise ValueError("Too many remaining paths. Request fewer ranges.")
                    return bytes(output + tail)
                output.extend(line)
                if not to_eof and number == end:
                    pos += 1
                    if pos == len(plan) or plan[pos].path != path:
                        break
            else:
                span = plan[pos]
                if not span.to_eof or number < span.required:
                    raise _bounds_error(plan, pos, number)
                pos += 1
    return bytes(output)


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(render(sys.argv[1:]))
    except (ValueError, OSError) as error:
        sys.exit(f"ranges: {error}")
