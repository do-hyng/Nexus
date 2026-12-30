"""Local, non-authoritative descriptions of provider requests. Never evaluate a command."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import unicodedata
from urllib.parse import urlsplit

from nexus_terminal.providers import LABELS


@dataclass(frozen=True)
class Explanation:
    scope: str
    question: str
    purpose: str
    targets: tuple
    caution: str
    description: str


def _plain(value, limit=105):
    if not isinstance(value, str):
        return ""
    # Escaped control characters in a JSON value must not become layout instructions.
    value = "".join(" " if unicodedata.category(c).startswith("C") else c for c in value)
    value = " ".join(value.split())
    if len(value) > limit:
        n = limit // 2
        return value[:n] + "…" + value[-n:]
    return value


def _targets(values, t):
    names = list(dict.fromkeys(x for value in values if (x := _plain(value, 82))))
    return " · ".join(names[:3] + ([t("extra", count=len(names)-3)] if len(names) > 3 else []))


def _entries(rights):
    if not isinstance(rights, dict):
        return []
    fs = rights.get("fileSystem") or {}
    if not isinstance(fs, dict):
        return []
    pairs = [(key, path) for key in ("read", "write") for path in fs.get(key) or ()]
    for item in fs.get("entries") or ():
        if not isinstance(item, dict):
            continue
        key, path = item.get("access"), item.get("path")
        if key in ("read", "write"):
            if isinstance(path, dict):
                path = path.get("path")
            pairs.append((key, path))
    return pairs


def _command(command):
    """Hints only. A familiar fragment never changes what the user is approving."""
    if re.search(r"(?im)(?:^|[;&|\s])(?:rm|rmdir|del|erase|remove-item|clear-content)\s|"
                 r"\b(?:unlink|rmdir|rmSync|unlinkSync|removeSync|shutil\.rmtree)\s*\(", command):
        return "commandDanger"
    if re.search(r"(?i)(?:https?://|\b(?:curl|wget|invoke-webrequest|invoke-restmethod)\s|\bfetch\s*\()", command):
        return "fileAndNetwork"
    if re.search(r"(?im)(?:>|out-file\s+|set-content\s+)[ \t]*[^\n]{0,80}NEXUS_WORKER_TEMP", command):
        run = re.search(r"(?im)(?:^|[;&|])\s*(?:node|python[3]?|pwsh|bash|sh)\s+", command)
        return "scriptRun" if run else "scriptCreate"
    stripped = command.strip().lower()
    if stripped in ("get-date", "date", "date /t"):
        return "time"
    if re.search(r"[\r\n;&|<>]|&&", stripped):
        return "commandUnknown"
    for pattern, key in (
        (r"(?:npm|yarn|pnpm) (?:run )?test\b|(?:python -m )?pytest\b|python -m unittest\b", "tests"),
        (r"(?:npm|yarn|pnpm) (?:run )?build\b|cargo build\b|dotnet build\b", "build"),
        (r"(?:npm|yarn|pnpm|pip|python -m pip) (?:add|install|ci)\b", "install"),
        (r"git (?:status|diff|log|show)\b", "git"),
        (r"(?:ls|dir|get-childitem)\b", "list"),
        (r"(?:cp|mv|copy|move|copy-item|move-item)\b", "copy"),
        (r"(?:node|python[3]?|bash|sh|pwsh|powershell)\s", "script"),
    ):
        if re.match(pattern, stripped):
            return key
    return "commandUnknown"


def _command_files(command):
    # Only show literal arguments. Strings extracted from scripts are never permissions.
    for verb, label in (("readFile", "readFiles"), ("writeFile|appendFile", "writeFiles"),
                        ("unlink|rm", "deleteFiles")):
        pattern = r"\b(?:" + verb + r""")(?:Sync)?\s*\(\s*(['"])([^'"\r\n]{1,256})\1"""
        for match in re.finditer(pattern, command):
            yield label, match[2]


def _network(args):
    network = args.get("networkApprovalContext")
    if isinstance(network, dict):
        host, port = _plain(network.get("host")), network.get("port")
        if host:
            return f"{host}:{port}" if type(port) is int else host
    try:
        return urlsplit(_plain(args.get("url"), 4000)).hostname or ""
    except ValueError:
        return ""


def explain(request, t):
    try:
        args = json.loads(request.detail)
    except (ValueError, TypeError, RecursionError):
        args = {}
    args = args if isinstance(args, dict) else {}
    if request.provider == "agy" and isinstance(args.get("rawInput"), dict):
        # ACP tool titles and positions are hints only. The full input stays in Details.
        raw = args["rawInput"]
        for field, aliases in {
            "command": ("command", "CommandLine", "commandLine"),
            "file_path": ("file_path", "TargetFile", "AbsolutePath", "SearchPath", "Path", "path", "target_file"),
            "url": ("url", "Url", "URL"),
            "pattern": ("pattern", "Query", "query"),
            "description": ("toolSummary", "description", "Description"),
        }.items():
            args[field] = next((raw[k] for k in aliases if isinstance(raw.get(k), str)), "")
    categories = tuple(dict.fromkeys(request.categories))
    scope = " · ".join(t(k) for k in categories if k in ("command", "read", "write", "network", "tool"))
    question, purpose, caution = "cmdQuestion", "commandUnknown", ""
    pairs = []
    description = args.get("description") or request.reason
    # Provider-authored text is supplementary and never presented as an app guarantee.
    if (not isinstance(description, str) or len(description) > 145
            or re.search(r"[\r\n{}<>$\\\x00-\x1f|;&]|(?:https?|file)://", description)
            or description.strip() == str(args.get("command", "")).strip()
            or re.match(r"(?i)^\s*(?:(?:rm|cat|del|powershell|cmd|bash|node|python3?|npm|git|curl|wget)\b"
                        r"|[a-z]+-[a-z]+\b)", description)):
        description = ""
    if request.for_turn:
        question, purpose = "rightsQuestion", "rights"
    elif "command" in categories:
        cmd = args.get("command")
        cmd = cmd if isinstance(cmd, str) else ""
        purpose = _command(cmd)
        caution = "commandRisk" if purpose != "commandUnknown" else ""
        pairs.extend(_command_files(cmd))
        if purpose == "scriptRun" and {"readFiles", "writeFiles"} <= {label for label, _ in pairs}:
            purpose = "scriptFiles"
    elif request.title == "delegate" and categories == ("tool",):
        question, purpose = "delegateQuestion", "delegateNote"
        pairs.extend(("files", path) for path in request.files)
    elif "tool" in categories:
        question, purpose = "toolQuestion", "toolNote"
        pairs.append(("toolName", request.title))
    elif request.title == "WebSearch":
        question, purpose = "webQuestion", "searchNote"
        pairs.append(("query", args.get("query")))
    elif request.title in ("Glob", "Grep", "search"):
        question, purpose = "searchQuestion", "listNote"
        pairs.extend((("target", args.get("path")), ("query", args.get("pattern"))))
    elif request.title == "delete":
        question, purpose = "deleteQuestion", "deleteNote"
    elif request.title == "move":
        question, purpose = "moveQuestion", "copy"
    elif request.title == "Edit":
        question, purpose = "editQuestion", "editNote"
    elif isinstance(args.get("changes"), list):
        items = [item for item in args["changes"] if isinstance(item, dict)]
        pairs.extend(("target", item.get("path")) for item in items)
        def removed(item):
            kind = item.get("kind")
            return (kind.get("type") if isinstance(kind, dict) else kind) in ("delete", "remove")
        if any(removed(item) for item in items):
            question, purpose = "deleteQuestion", "deleteNote"
        else:
            question, purpose = "patchQuestion", "patchNote"
        pairs.append(("scope", args.get("grantRoot")))
    elif "write" in categories:
        question, purpose = "writeQuestion", "writeNote"
    elif "read" in categories:
        question, purpose = "readQuestion", "readNote"
    if "network" in categories and request.title != "WebSearch":
        host = _network(args)
        if host:
            pairs.insert(0, ("website", host))
        if "command" in categories:
            if not host:
                pairs.append(("network", t("wideNetwork")))
        else:
            if not request.for_turn:
                question, purpose = "netQuestion", "netNote"
            if not host:
                caution = "wideNetwork" if request.for_turn or args.get("additionalPermissions") else "fileAndNetwork"
    for key in ("permissions", "additionalPermissions"):
        pairs.extend(_entries(args.get(key)))
    pairs.append(("target", args.get("file_path")))
    if request.provider == "agy" and isinstance(args.get("locations"), list):
        pairs.extend(("target", x.get("path")) for x in args["locations"] if isinstance(x, dict))
    grouped = {}
    for key, value in pairs:
        if isinstance(value, str) and value.strip():
            grouped.setdefault(key, []).append(value)
    targets = tuple((t(k), _targets(values, t)) for k, values in grouped.items())
    return Explanation(scope or t("ask"), t(question, client=LABELS[request.provider]), t(purpose), targets,
                       t(caution) if caution else "", _plain(description, 145))
