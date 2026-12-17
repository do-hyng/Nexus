"""Check Markdown links, runnable paths and Nexus capture IDs without extraction.

Before drafting: python delivery.py ROOT --files FILE ...
Final: python delivery.py ROOT_OR_ZIP README.md [DOC ...] [--files FILE ...]
Scans ZIP members or only named docs, their scripts and extra files in a folder.
Limits: 2 MiB per document, 32 MiB total. Positions start at 1. File numbers use
archive order or first script mention then extra files. Line 0 means a name.
Check the exit code: 0 clean, 1 issues found, 2 invalid or oversized input.
"""
from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import posixpath
import re
import stat
import sys
from urllib.parse import unquote
import zipfile

_LIMIT = 2 * 1024 * 1024
_ISSUE_LIMIT = 20
_SCAN_LIMIT = 32 * 1024 * 1024
_CAPTURE = re.compile(rb"\.nexus-captures-(?:[a-f0-9]{32}|[a-f0-9]{8})(?![\w-])", re.I)
_LINK = re.compile(r'\]\(\s*(<[^>]+>|(?:[^\s()<>]|\([^()]*\))+)(?:\s+["\'][^"\']*["\'])?\s*\)')
_CODE = re.compile(r"`([^`]+)`")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*(\S*)")
_ARG = re.compile(r"""\s+(?:"([^"]+)"|'([^']+)'|([^\s;&|<>]+))""")
_SCRIPT = re.compile(
    r"""(?:^|;|&&)\s*(?:\$\s+)?(?:"""
    r"""(?:python(?:3(?:\.\d+)?)?|py)(?:\.exe)?(?:\s+(?-i:-[IBbu])(?=\s))*"""
    r"""|(?:(?P<node>node)|bash|sh|pwsh|powershell)(?:\.exe)?"""
    r"""(?:\s+(?:-B|-u|-File|--check|(?P<suite>--test)|--test-name-pattern(?:=|\s+)(?:'[^']*'|"[^"]*"|\S+))(?=\s))*"""
    r""")""",
    re.I)


def _scripts(command):
    for call in _SCRIPT.finditer(command):
        pos = call.end()
        while arg := _ARG.match(command, pos):
            name = next(v for v in arg.groups() if v)
            if name.startswith(("-", "#")):
                break
            if not re.search(r"[$%*?<>|{}\[\]]", name) and re.search(r"(?i)\.(?:[cm]?js|ts|py|ps1|sh)$", name):
                yield name
            # Only node --test consumes a list of paths. Ordinary script
            # arguments may be input/output names or even intentionally absent.
            if not (call["node"] and call["suite"]):
                break
            pos = arg.end()


def references(text):
    """Links are relative to the document. Example commands run at the root."""
    fence, shell = "", False
    for line_no, line in enumerate(text.splitlines(), 1):
        if match := _FENCE.match(line):
            marker, lang = match.groups()
            if not fence:
                fence = marker
                shell = lang.lower() in {"", "sh", "bash", "shell", "console", "powershell", "pwsh", "cmd", "text"}
            elif marker.startswith(fence) and not line.strip()[len(marker):]:
                fence, shell = "", False
            continue
        if not fence:
            for link in _LINK.finditer(_CODE.sub("", line)):
                url = link[1].strip("<>")
                if not re.match(r"(?i)(?:[a-z][\w+.-]*:|[/#?])", url) or re.match(r"(?i)(?:file:|[a-z]:[\\/])", url):
                    yield line_no, "link", unquote(re.split(r"[?#]", url, maxsplit=1)[0])
        if fence and not shell:
            continue
        for command in ([line] if shell else _CODE.findall(line)):
            for name in _scripts(command):
                yield line_no, "script", name


def relative(base, raw):
    name = raw.replace("\\", "/")
    path = posixpath.normpath(posixpath.join(base, name))
    if (not name or ":" in name or "\0" in name or path.startswith(("/", "../")) or path == ".."
            or any(part.endswith((" ", ".")) for part in path.split("/") if part != ".")):
        return None
    return path


def member(root, name, directory=False):
    """Resolve only regular, in-package members. Never follow links or junctions."""
    if not name:
        return None
    if isinstance(root, zipfile.ZipFile):
        if name in root.NameToInfo:
            info = root.getinfo(name)
            if not info.is_dir() and not stat.S_ISLNK(info.external_attr >> 16):
                return info
        if directory and (name == "." or any(f.startswith(name + "/") for f in root.NameToInfo)):
            return True
        return None
    current = root
    for part in name.split("/"):
        current = current / part
        try:
            meta = current.lstat()
        except OSError:
            return None
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return None
    if stat.S_ISREG(meta.st_mode) or (directory and stat.S_ISDIR(meta.st_mode)):
        return current
    return None


def capture_lines(name, data):
    """One location per affected line. Never return a matched value."""
    if _CAPTURE.search(name.encode("utf-8")):
        yield 0
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        data = data.decode("utf-16", errors="replace").encode("utf-8")
    pos = line = 0
    for match in _CAPTURE.finditer(data):
        breaks = data.count(b"\n", pos, match.start())
        if not line or breaks:
            line = (line or 1) + breaks
            yield line
        pos = match.end()


def check(source, docs, files=()):
    if not docs and not (files and source.is_dir()):
        raise ValueError("No documents or explicit project files")
    checked, missing, issues = 0, 0, []
    remaining = _SCAN_LIMIT

    def issue(kind, line, **position):
        nonlocal missing
        missing += 1
        if len(issues) < _ISSUE_LIMIT:
            issues.append({**position, "line": line, "kind": kind})

    def inspect(name, item, **position):
        nonlocal remaining
        limit = min(remaining, _LIMIT) if "doc" in position else remaining
        archive = isinstance(item, zipfile.ZipInfo)
        if archive and item.file_size > limit:
            raise ValueError("Oversize member")
        with (root.open(item) if archive else item.open("rb")) as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Scan limit exceeded")
        remaining -= len(data)
        for line in capture_lines(name, data):
            issue("capture", line, **position)
        return data

    with (nullcontext(source) if source.is_dir() else zipfile.ZipFile(source)) as root:
        archive = isinstance(root, zipfile.ZipFile)
        if archive and (files or len(root.infolist()) != len(root.NameToInfo) or len(root.NameToInfo) > 4096):
            raise ValueError("Ambiguous or oversized package")
        selected, seen = {}, set()
        for i, doc in enumerate(docs, 1):
            name = relative("", doc)
            item = member(root, name)
            if not item or not name.lower().endswith((".md", ".markdown")):
                raise ValueError("Missing document")
            seen.add(name)
            data = inspect(name, item, doc=i)
            for line, kind, raw in references(data.decode("utf-8-sig")):
                checked += 1
                target = relative(posixpath.dirname(name) if kind == "link" else "", raw)
                linked = member(root, target, directory=kind == "link")
                if not linked:
                    issue(kind, line, doc=i)
                elif not archive and kind == "script":
                    selected[target] = linked
        for raw in files:
            name = relative("", raw)
            if not (item := member(root, name)):
                raise ValueError("Invalid file")
            selected[name] = item
        # A ZIP is a closed delivery set. Never walk an open workspace.
        entries = root.NameToInfo if archive else selected
        for i, (name, item) in enumerate(entries.items(), 1):
            if name in seen:
                continue
            if archive and (item.is_dir() or stat.S_ISLNK(item.external_attr >> 16)):
                if _CAPTURE.search(name.encode("utf-8")):
                    issue("capture", 0, file=i)
                continue
            inspect(name, item, file=i)
    result = {"docs": len(docs), "checked": checked, "issues": issues}
    if missing > len(issues):
        result["omitted"] = missing - len(issues)
    return result


def main(args):
    if args in (["-h"], ["--help"]):
        print(__doc__.strip())
        return 0
    try:
        cut = args.index("--files") if "--files" in args else len(args)
        if cut == len(args) - 1:
            raise ValueError("Missing files")
        result = check(Path(args[0]), args[1:cut], args[cut + 1:])
    except (IndexError, OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        print('{"error":"Check paths, UTF-8 docs (2 MiB), 32 MiB total and 4096 entries. --files is folder only."}')
        return 2
    print(json.dumps(result))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
