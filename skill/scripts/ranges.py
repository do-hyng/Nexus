"""Read FILE:START-END or FILE:START- through EOF. Use --locate for literal line maps or --topic for sections."""
from __future__ import annotations

import json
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


def _topic(names: str) -> bytes:
    wanted = dict.fromkeys(names.split(","))
    if len(names) > _MAX_SPEC or not wanted.keys() <= _TOPICS.keys() | {"launcher"}:
        raise ValueError("Choose --topic launcher|" + "|".join(_TOPICS))
    root = Path(__file__).resolve().parents[1]
    parts = []
    if "launcher" in wanted:
        parts.append(_launcher(root))
        del wanted["launcher"]
    if wanted:
        reference = root / "references" / "commands.md"
        if reference.resolve(strict=True) != reference:
            raise ValueError("Expected the packaged command reference.")
        sections = re.split(r"(?m)(?=^## )", reference.read_text(encoding="utf-8-sig"))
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
            raise ValueError("Expected relative UTF-8 FILE:START-END or FILE:START- with 1-based lines.")
        path = Path(name)
        if path.anchor or ".." in path.parts or _private(path):
            raise ValueError("Only project files are supported.")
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


def _locate(args: list[str]) -> bytes:
    """Map literal terms to lines without returning source text or guessing EOF."""
    if len(args) < 2 or len(args[0].encode("utf-8")) > _MAX_SPEC:
        raise ValueError("Use --locate 'word|other' FILE ...")
    terms = dict.fromkeys(args[0].split("|"))
    if len(terms) > 16 or "" in terms or any(ord(c) < 32 for c in args[0]):
        raise ValueError("Provide 1–16 nonempty literal terms.")
    result = {}
    runs = 0
    for path, *_ in _plan([name + ":1-" for name in args[1:]]):
        hits = {term: [] for term in terms}
        number = 0
        with path.open("rb") as stream:
            for number, raw in enumerate(iter(lambda: stream.readline(_LIMIT + 1), b""), 1):
                if len(raw) > _LIMIT or b"\0" in raw:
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
        result[path.as_posix()] = {"lines": number, "hits": {
            term: ",".join(str(a) if a == b else f"{a}-{b}" for a, b in spans)
            for term, spans in hits.items()}}
    data = (json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    if len(data) > _LIMIT:
        raise ValueError("Too many terms or paths. Narrow the search.")
    return data


def render(specs: list[str]) -> bytes:
    if specs and specs[0] == "--locate":
        return _locate(specs[1:])
    if specs and specs[0] == "--topic":
        return _topic(specs[1] if len(specs) == 2 else "")
    plan = _plan(specs)
    output = bytearray()
    pos = 0
    while pos < len(plan):
        path = plan[pos].path
        number = 0
        with path.open("rb") as stream:
            for number, raw in enumerate(iter(lambda: stream.readline(_LIMIT + 1), b""), 1):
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
                if len(output) + len(line) > _LIMIT - 2048:
                    if not output:
                        raise ValueError("One line exceeds the budget. Use a narrower native view.")
                    plan[pos] = Span(path, number, max(number, end), to_eof)
                    todo = []
                    for p, a, b, through in plan[pos:]:
                        if not through or b > a:
                            todo.append(f"{p.as_posix()}:{a}-{b}")
                        if through:
                            todo.append(f"{p.as_posix()}:{b}-")
                    tail = ("[remaining] " + json.dumps(todo, ensure_ascii=False) + "\n").encode("utf-8")
                    if (len(output) + len(tail) > _LIMIT
                            or sum(len(t.encode("utf-8")) + 1 for t in todo) > _MAX_SPEC):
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
                    raise ValueError(f"{path} ends at line {number}. Use FILE:START- for the tail.")
                pos += 1
    return bytes(output)


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(render(sys.argv[1:]))
    except (ValueError, OSError) as error:
        sys.exit(f"ranges: {error}")
