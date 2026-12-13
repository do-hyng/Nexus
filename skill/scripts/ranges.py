"""Optional local reader: python ranges.py FILE:START-END ... . One bounded response per call."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

_LIMIT = 24 * 1024  # UTF-8 bytes, including headers and continuation
_MAX_SPEC = 1024


def _private(path: Path) -> bool:
    return (any(part.lower() in {".git", ".ssh", ".aws"} for part in path.parts)
            or path.name.lower().startswith((".env", "id_rsa", "id_ed25519"))
            or path.name.lower() in {"credentials.json", "secrets.json", ".npmrc", ".pypirc", ".netrc"}
            or path.suffix.lower() in {".pem", ".key", ".pfx"})


def _plan(specs: list[str]) -> list[tuple[Path, int, int]]:
    if not specs or sum(len(s.encode("utf-8")) + 1 for s in specs) > _MAX_SPEC:
        raise ValueError("Provide up to 1024 bytes of project-relative FILE:START-END arguments.")
    grouped: dict[Path, list[tuple[int, int]]] = {}
    root = Path.cwd()
    for arg in specs:
        name, _, lines = arg.rpartition(":")
        match = re.fullmatch(r"([1-9][0-9]{0,8})-([1-9][0-9]{0,8})", lines)
        if not match or not name or ":" in name or any(ord(c) < 32 for c in name):
            raise ValueError("Expected relative UTF-8 FILE:START-END with 1-based inclusive lines.")
        path = Path(name)
        if path.anchor or ".." in path.parts or _private(path):
            raise ValueError("Only project files are supported.")
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            raise ValueError("Expected a regular file inside the project.")
        rel = resolved.relative_to(root)
        if _private(rel):
            raise ValueError("Private metadata is excluded.")
        start, end = map(int, match.groups())
        if end < start:
            raise ValueError("Range ends before it starts.")
        grouped.setdefault(rel, []).append((start, end))
    plan: list[tuple[Path, int, int]] = []
    for rel, runs in grouped.items():
        for start, end in sorted(runs):
            if plan and rel == plan[-1][0] and start <= plan[-1][2] + 1:
                _, start, last = plan.pop()
                end = max(end, last)
            plan.append((rel, start, end))
    return plan


def render(specs: list[str]) -> bytes:
    plan = _plan(specs)
    output = bytearray()
    pos = 0
    while pos < len(plan):
        path = plan[pos][0]
        with path.open("rb") as stream:
            for number, raw in enumerate(iter(lambda: stream.readline(_LIMIT + 1), b""), 1):
                if len(raw) > _LIMIT:
                    raise ValueError("Long line encountered. Use a narrower native view.")
                _, start, end = plan[pos]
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
                    plan[pos] = (path, number, end)
                    todo = [f"{p.as_posix()}:{a}-{b}" for p, a, b in plan[pos:]]
                    tail = ("[remaining] " + json.dumps(todo, ensure_ascii=False) + "\n").encode("utf-8")
                    if (len(output) + len(tail) > _LIMIT
                            or sum(len(t.encode("utf-8")) + 1 for t in todo) > _MAX_SPEC):
                        raise ValueError("Too many remaining paths. Request fewer ranges.")
                    return bytes(output + tail)
                output.extend(line)
                if number == end:
                    pos += 1
                    if pos == len(plan) or plan[pos][0] != path:
                        break
            else:
                raise ValueError(f"Requested range extends past end of {path}.")
    return bytes(output)


if __name__ == "__main__":
    try:
        sys.stdout.buffer.write(render(sys.argv[1:]))
    except (ValueError, OSError) as error:
        sys.exit(f"ranges: {error}")
