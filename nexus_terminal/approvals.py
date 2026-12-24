"""Translate only documented per-request decisions. No saved shell policies."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
import json

from .transport import Interrupted


@dataclass(frozen=True)
class ToolRequest:
    provider: str
    title: str
    folder: str
    detail: str
    reason: str
    categories: tuple = ()
    for_turn: bool = False
    repeat_id: bytes = field(default=b"", repr=False, compare=False)


def _valid_id(value):
    return type(value) is int or isinstance(value, str) and 0 < len(value) <= 512


def can_prompt(stage):
    return stage.write or getattr(stage, "kind", "") in {"question", "research"}


def _present(clock, provider, title, cwd, params, reason, categories, *, for_turn=False, repeatable=True):
    # Only display complete, immutable details. Invisible direction controls must
    # never reorder a command preview. Keep tool inputs out of the event log.
    def safe(text):
        return "".join(
            f"\\u{ord(c):04X}"
            if (
                ord(c) < 32
                and c != "\n"
                or c in "\u200b\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
            )
            else c
            for c in str(text)
        )

    detail = json.dumps(params, ensure_ascii=False, indent=2)
    if len(detail) > 160000:
        return False
    # Match every input byte before applying any display escaping or truncation.
    # Never reuse a turn-wide permission or upgrade a provider's one-off decision.
    repeat_id = b""
    if repeatable and not for_turn:
        exact = json.dumps([provider, title, str(cwd), categories, params], ensure_ascii=True)
        repeat_id = sha256(exact.encode("ascii")).digest()
    return clock.ask(
        ToolRequest(
            provider, title, safe(cwd), safe(detail), safe(reason or "")[:1600], tuple(categories), for_turn,
            repeat_id
        )
    )


def claude_reply(ev, worker, clock):
    data = ev.get("request")
    rid = ev.get("request_id")
    if not isinstance(data, dict) or not _valid_id(rid):
        raise Interrupted("permission", "Claude의 승인 요청 번호를 확인할 수 없습니다.")
    reply = {"request_id": rid, "subtype": "success"}
    if data.get("subtype") != "can_use_tool":
        reply.update(subtype="error", error="Unsupported control request")
    else:
        tool, args = data.get("tool_name"), data.get("input")
        allowed = {"Read", "Glob", "Grep", "Edit", "Write", "Bash", "PowerShell"}
        if worker.stage.web:
            allowed.update(("WebSearch", "WebFetch"))
        category = (
            "read"
            if tool in ("Read", "Glob", "Grep")
            else "command"
            if tool in ("Bash", "PowerShell")
            else "network"
            if tool in ("WebSearch", "WebFetch")
            else "write"
        )
        permitted = (
            worker.interactive
            and can_prompt(worker.stage)
            and (worker.stage.write or category == "read")
            and isinstance(tool, str)
            and tool in allowed
            and isinstance(args, dict)
            and bool(args)
            and ev.get("session_id") in (None, worker.remote)
            and _present(
                clock,
                "claude",
                tool,
                worker.cwd,
                args,
                data.get("decision_reason") or data.get("blocked_path"),
                (category,),
            )
        )
        if permitted:
            response = {"behavior": "allow", "updatedInput": args}
        else:
            response = {
                "behavior": "deny",
                "message": "사용자가 이 작업을 승인하지 않았습니다. 같은 요청을 반복하지 마세요.",
            }
        if _valid_id(data.get("tool_use_id")):
            response["toolUseID"] = data["tool_use_id"]
        reply["response"] = response
    return {"type": "control_response", "response": reply}


COMMAND = "item/commandExecution/requestApproval"
PATCH = "item/fileChange/requestApproval"
RIGHTS = "item/permissions/requestApproval"


def _rights_categories(permissions):
    """Interpret only recognized app-server permissions, including legacy path arrays."""
    if not isinstance(permissions, dict) or not permissions or set(permissions) - {"fileSystem", "network"}:
        return ()
    cats = set()
    network = permissions.get("network")
    if network is not None:
        if not isinstance(network, dict) or set(network) - {"enabled"}:
            return ()
        if network.get("enabled") is True:
            cats.add("network")
    fs = permissions.get("fileSystem")
    if fs is not None:
        if not isinstance(fs, dict) or set(fs) - {"read", "write", "entries", "globScanMaxDepth"}:
            return ()
        for key in ("read", "write"):
            paths = fs.get(key)
            if paths is not None:
                if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
                    return ()
                if paths:
                    cats.add(key)
        entries = fs.get("entries")
        if entries is not None:
            if not isinstance(entries, list):
                return ()
            for item in entries:
                if (
                    not isinstance(item, dict)
                    or not item.get("path")
                    or item.get("access") not in ("read", "write", "deny")
                ):
                    return ()
                if item["access"] != "deny":
                    cats.add(item["access"])
    if "write" in cats:
        cats.add("read")
    return tuple(sorted(cats))


def codex_reply(ev, worker, turn, pending, clock):
    method, rid = ev.get("method"), ev.get("id")
    if method not in (COMMAND, PATCH, RIGHTS) or not _valid_id(rid):
        return None
    p = ev.get("params") or {}
    result = {"permissions": {}, "scope": "turn"} if method == RIGHTS else {"decision": "decline"}
    rejection = {"id": rid, "result": result}
    if (
        not worker.interactive
        or not can_prompt(worker.stage)
        or not isinstance(p, dict)
        or not worker.stage.write
        and method != RIGHTS
        or not turn
        or p.get("threadId") != worker.remote
        or p.get("turnId") != turn
        or not _valid_id(p.get("itemId"))
    ):
        return rejection
    item = pending.get(p["itemId"], {})
    cwd = p.get("cwd") or worker.cwd
    categories = []
    if method == COMMAND:
        choices = p.get("availableDecisions")
        if choices is not None and (not isinstance(choices, list) or "accept" not in choices):
            return rejection
        network = p.get("networkApprovalContext")
        command = p.get("command") or item.get("command")
        if network:
            categories.append("network")
            title = "네트워크 연결 요청"
            details = {"networkApprovalContext": network}
            if command:
                details["command"] = command
                categories.append("command")
        elif isinstance(command, str) and command.strip():
            categories.append("command")
            title = "명령 실행"
            details = {"command": command}
        else:
            return rejection
        if p.get("additionalPermissions"):
            details["additionalPermissions"] = p["additionalPermissions"]
            extra = _rights_categories(p["additionalPermissions"])
            if not extra:
                return rejection
            categories.extend(extra)
    elif method == PATCH:
        categories.append("write")
        if item.get("type") != "fileChange" or not item.get("changes"):
            return rejection
        title = "파일 변경"
        details = {"changes": item["changes"]}
        if p.get("grantRoot"):
            details["grantRoot"] = p["grantRoot"]
    else:
        permissions = p.get("permissions")
        categories = _rights_categories(permissions)
        if not categories or not worker.stage.write and categories != ("read",):
            return rejection
        title = "현재 턴의 추가 접근 권한"
        details = {"permissions": permissions}
    decisions = p.get("availableDecisions")
    repeatable = decisions is None or isinstance(decisions, list) and "acceptForSession" in decisions
    if categories and _present(
        clock, "codex", title, cwd, details, p.get("reason"), categories, for_turn=method == RIGHTS,
        repeatable=repeatable and not p.get("additionalPermissions") and not p.get("grantRoot")
    ):
        if method == RIGHTS:
            result["permissions"] = permissions
        else:
            result["decision"] = "accept"
    return {"id": rid, "result": result}
