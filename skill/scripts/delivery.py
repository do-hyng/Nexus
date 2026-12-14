"""Check local inline Markdown links and literal script paths in a delivered tree or ZIP.

Usage: python delivery.py ROOT_OR_ZIP README.md docs/CHECKS.md
No extraction, network access or command execution. Documents are numbered from 1
in argument order. Issues give line numbers without echoing paths or content.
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
_LINK = re.compile(r'\]\(\s*(<[^>]+>|(?:[^\s()<>]|\([^()]*\))+)(?:\s+["\'][^"\']*["\'])?\s*\)')
_CODE = re.compile(r"`([^`]+)`")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})\s*(\S*)")
_SCRIPT = re.compile(
    r"""(?:^|;|&&)\s*(?:\$\s+)?(?:python(?:3(?:\.\d+)?)?|py|node|bash|sh|pwsh|powershell)(?:\.exe)?\s+"""
    r"""(?:(?:-B|-u|-File|--check|--test|--test-name-pattern(?:=|\s+)(?:'[^']*'|"[^"]*"|\S+))\s+)*"""
    r"""(?:"([^"]+)"|'([^']+)'|([^\s;&|]+))""", re.I)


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
            for call in _SCRIPT.finditer(command):
                name = next(v for v in call.groups() if v)
                if not re.search(r"[$%*?<>|{}\[\]]", name) and re.search(r"(?i)\.(?:[cm]?js|ts|py|ps1|sh)$", name):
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


def check(source, docs):
    if not docs:
        raise ValueError("No documents")
    checked, missing, issues = 0, 0, []
    with (nullcontext(source) if source.is_dir() else zipfile.ZipFile(source)) as root:
        if isinstance(root, zipfile.ZipFile) and len(root.infolist()) != len(root.NameToInfo):
            raise ValueError("Ambiguous package")
        for i, doc in enumerate(docs, 1):
            name = relative("", doc)
            item = member(root, name)
            if not item or not name.lower().endswith((".md", ".markdown")):
                raise ValueError("Missing document")
            with (root.open(item) if isinstance(item, zipfile.ZipInfo) else item.open("rb")) as stream:
                data = stream.read(_LIMIT + 1)
            if len(data) > _LIMIT:
                raise ValueError("Oversize document")
            for line, kind, raw in references(data.decode("utf-8-sig")):
                checked += 1
                target = relative(posixpath.dirname(name) if kind == "link" else "", raw)
                if not member(root, target, directory=kind == "link"):
                    missing += 1
                    if len(issues) < _ISSUE_LIMIT:
                        issues.append({"doc": i, "line": line, "kind": kind})
    result = {"docs": len(docs), "checked": checked, "issues": issues}
    if missing > len(issues):
        result["omitted"] = missing - len(issues)
    return result


def main(args):
    try:
        result = check(Path(args[0]), args[1:])
    except (IndexError, OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        print('{"error":"Provide a readable folder or ZIP and relative UTF-8 Markdown documents up to 2 MiB each."}')
        return 2
    print(json.dumps(result))
    return int(bool(result["issues"]))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
