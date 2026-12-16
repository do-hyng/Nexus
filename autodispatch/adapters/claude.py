"""Claude Code stream-json adapter.

Verified against Claude Code 2.1.339 (`claude --help` and recorded streams):
* input line:  {"type":"user","uuid":...,"message":{"role":"user","content":...},"parent_tool_use_id":null}
* with --replay-user-messages the CLI echoes that line back with the same
  uuid and "isReplay": true  -> delivery acknowledgement for the turn
* system/init: model, cwd, tools, permissionMode, apiKeySource, claude_code_version
* result: subtype, is_error, result, permission_denials, usage, modelUsage,
  model_usage_since_last_result, terminal_reason, api_error_status
* rate_limit_event: rate_limit_info{status, overageStatus, isUsingOverage, unifiedWindows{...}}
  (quota observation only - never a turn result)
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..usage import claude_quota_from_event, quota_blocked
from ..util import clip
from .base import AdapterError, LaunchSpec, ParsedEvent, TurnResult, check_forbidden

PROVIDER = "claude"
MCP_SERVER_NAME = "nexus"
MCP_TOOLS = ("request_support", "get_support_result", "report_progress", "submit_result")
# Claude CLI versions may report/invoke the native Agent subagent tool as Task.
TOOL_ALIASES = {"Agent": ("Task",), "Task": ("Agent",)}
_QUOTA_TEXT = re.compile(r"usage limit|rate[ _-]?limit|quota|too many requests", re.IGNORECASE)


def expand_tool_aliases(tools) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for tool in tools:
        if tool not in seen:
            out.append(tool)
            seen.add(tool)
        for alias in TOOL_ALIASES.get(tool, ()):
            if alias not in seen:
                out.append(alias)
                seen.add(alias)
    return out


def mcp_tool_names() -> list[str]:
    return [f"mcp__{MCP_SERVER_NAME}__{t}" for t in MCP_TOOLS]


def build_argv(spec: LaunchSpec) -> list[str]:
    if spec.resume_session_id and spec.new_session_id:
        raise AdapterError("resume and new session id are mutually exclusive")
    argv = list(spec.exe) + [
        "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--verbose",
        "--replay-user-messages",
        "--model", spec.model,
        "--effort", spec.effort,
        "--permission-mode", spec.permission_mode,
        "--permission-prompts", "none",
        "--prompt-suggestions", "false",
    ]
    if spec.restricted:
        argv.append("--restricted")
    if spec.settings_path:
        argv += ["--settings", spec.settings_path]
    argv.append("--strict-mcp-config")
    if spec.mcp_config_path:
        argv += ["--mcp-config", spec.mcp_config_path]
    argv += ["--tools", ",".join(spec.tools) if spec.tools else ""]
    if spec.allowed_tools:
        argv += ["--allowedTools", ",".join(expand_tool_aliases(spec.allowed_tools))]
    for d in spec.add_dirs:
        argv += ["--add-dir", d]
    if spec.append_system_prompt:
        argv += ["--append-system-prompt", spec.append_system_prompt]
    if spec.resume_session_id:
        argv += ["--resume", spec.resume_session_id]
    elif spec.new_session_id:
        argv += ["--session-id", spec.new_session_id]
    argv += list(spec.extra_args)
    check_forbidden(argv)
    return argv


def settings_payload(model: str, *, user_settings_path: str | None = None) -> dict:
    # Same keys root verified with this CLI.  Note: in -p mode invalid
    # settings are silently ignored, so model pinning is also enforced at
    # runtime from init/assistant/result events (see check_init / gate).
    payload = {"switchModelsOnFlag": False, "fallbackModel": [], "availableModels": [model]}
    if user_settings_path is not None:
        # --restricted ignores user settings. Explicitly forward only plugin
        # activation, letting Claude resolve its own installed plugin registry.
        # Never inherit user model routing, permissions, env or hook commands.
        if not isinstance(user_settings_path, str) or not user_settings_path.strip():
            raise AdapterError("Claude user_settings_path must be a nonempty path or null")
        try:
            settings = json.loads(Path(user_settings_path).expanduser().read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            settings = {}
        except (OSError, ValueError) as exc:
            raise AdapterError("Cannot read Claude user settings for native skills") from exc
        if not isinstance(settings, dict):
            raise AdapterError("Claude user settings must be a JSON object")
        plugins = settings.get("enabledPlugins", {})
        if not isinstance(plugins, dict) or any(
            not isinstance(name, str) or not name.strip() or not isinstance(enabled, bool)
            for name, enabled in plugins.items()
        ):
            raise AdapterError("Claude enabledPlugins must map nonempty plugin names to booleans")
        payload["enabledPlugins"] = plugins
        payload["disableAllHooks"] = True
    return payload


def encode_user_message(text: str, msg_uuid: str) -> bytes:
    envelope = {"type": "user", "uuid": msg_uuid,
                "message": {"role": "user", "content": text}, "parent_tool_use_id": None}
    return (json.dumps(envelope, ensure_ascii=True) + "\n").encode("utf-8")


# Inspect the producer and Select stage only. Ignore strings/comments and
# common file/history browsing; -Wait drains the producer instead of stopping it.
_PS_LITERAL = re.compile(r"""'(?:''|[^'\n])*'|"(?:\x60.|[^"\x60\n])*"|\x60.|#[^\n]*""")
_PS_HEAD = re.compile(
    r"(?<!\S)-(?:f|fi|fir|firs|first|head)(?:\s+|:)(?:\d+|\$[\w:]+)(?=\s|$|[)>])", re.I,
)
_PS_BROWSE = re.compile(
    r"^(?:\$\w+\s*=\s*)?(?:&\s*)?(?:get-childitem|gci|ls|dir|get-content|gc|cat"
    r"|git(?:\.exe)?\s+(?:-C\s+\S+\s+)*(?:log|status|branch|ls-files))\b", re.I,
)


def _mask_literal(match: re.Match) -> str:
    value = match[0]
    if value.startswith("#"):
        return ""
    if value[0] in {"'", '"'} and value[1:-1].isdigit():
        return value[1:-1]
    return "_"


def _limits_producer(command: str) -> bool:
    if "|" not in command:
        return False
    # PowerShell allows the next stage to begin on the following line.
    text = _PS_LITERAL.sub(_mask_literal, re.sub(r"\x60\r?\n", "", command))
    for pipeline in re.split(r";|\n", re.sub(r"\|[ \t\r]*\n", "|", text)):
        stages = pipeline.split("|")
        first = stages[0].strip()
        if len(stages) < 2 or _PS_BROWSE.match(first):
            continue
        # An earlier assignment or grouped command is already materialized.
        if re.fullmatch(r"\$[\w:]+|\(.*\)", first):
            continue
        for stage in stages[1:]:
            if (re.match(r"\s*select(?:-object)?\b", stage, re.I) and _PS_HEAD.search(stage)
                    and not re.search(r"(?<!\S)-wait\b(?!:\$false)", stage, re.I)):
                return True
    return False


# Correlate only explicitly printed shell statuses with their own live
# tool result. Never treat model prose, exit examples or a file read as one.
_STATUS_PRINT = re.compile(
    r"""(?:^|[;&\n])[ \t]*(?:echo|write-(?:host|output))[ \t]+"?(?:(?P<label>[\w.-]+)[ \t]+)?"""
    r"""exit(?:[ _-]?code)?[ =:]+(?P<status>\$\?|\$LASTEXITCODE|\$\{PIPESTATUS\[0\]\})"?[ \t]*(?=[;&\r\n]|$)""", re.I,
)
_NONZERO = re.compile(r"^[ \t]*(?:([\w.-]+)[ \t]+)?exit(?:[ _-]?code)?[ =:]+-?[1-9][0-9]*[ \t]*\r?$", re.I | re.M)


def masked_check_exit(event: ParsedEvent, pending: dict[str, set[str]]) -> bool:
    """Advisory on a successful shell tool with an earlier nonzero status."""
    msg = (event.raw or {}).get("message")
    blocks = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if event.kind == "assistant" and block.get("type") == "tool_use":
            name, uid = block.get("name"), block.get("id")
            if name not in ("Bash", "PowerShell") or not isinstance(uid, str) or not uid:
                continue
            args = block.get("input")
            command = args.get("command") if isinstance(args, dict) else None
            if isinstance(command, str) and "$" in command:
                labels = {m["label"] or "" for m in _STATUS_PRINT.finditer(command)
                          if (m["status"] in ("$?", "${PIPESTATUS[0]}") if name == "Bash"
                              else m["status"].lower() == "$lastexitcode")}
                if labels:
                    pending[uid] = labels
        elif event.kind == "user" and block.get("type") == "tool_result":
            uid = block.get("tool_use_id")
            if not isinstance(uid, str) or uid not in pending:
                continue
            labels = pending.pop(uid)
            if block.get("is_error", False) is not False:
                continue
            body = block.get("content")
            parts = (p.get("text") for p in body if isinstance(p, dict) and p.get("type") == "text") \
                if isinstance(body, list) else (body,)
            if any((m[1] or "") in labels for part in parts if isinstance(part, str)
                   for m in _NONZERO.finditer(part)):
                return True
    return False


def powershell_early_limit(event: ParsedEvent) -> bool:
    """Advisory only. A direct head limit can stop a native producer early.

    Inspect tool inputs, never model prose or test output. A matching pipeline
    may be unrelated to tests, so it cannot determine the provider gate.
    """
    msg = (event.raw or {}).get("message")
    blocks = msg.get("content") if isinstance(msg, dict) else None
    if not isinstance(blocks, list):
        return False
    for block in blocks:
        if (not isinstance(block, dict) or block.get("type") != "tool_use"
                or block.get("name") != "PowerShell"):
            continue
        args = block.get("input")
        cmd = args.get("command") if isinstance(args, dict) else None
        if isinstance(cmd, str) and _limits_producer(cmd):
            return True
    return False


def _activity(content) -> str | None:
    if not isinstance(content, list):
        return None
    last = None
    for block in content:
        if isinstance(block, dict) and block.get("type") in ("tool_use", "server_tool_use"):
            inp = block.get("input") if isinstance(block.get("input"), dict) else {}
            target = next((inp.get(k) for k in ("file_path", "path", "pattern", "command", "url")
                           if isinstance(inp.get(k), str)), "")
            last = f"tool:{block.get('name')} {clip(target, 160)}".strip()
    return last


def parse_line(line: str) -> ParsedEvent:
    try:
        obj = json.loads(line)
    except ValueError:
        return ParsedEvent(kind="malformed", malformed=True, error_text=clip(line, 300))
    if not isinstance(obj, dict):
        return ParsedEvent(kind="malformed", malformed=True, error_text=clip(line, 300))
    etype = obj.get("type") if isinstance(obj.get("type"), str) else "unknown"
    ev = ParsedEvent(kind=etype, subtype=obj.get("subtype") if isinstance(obj.get("subtype"), str) else None,
                     raw=obj, session_id=obj.get("session_id") if isinstance(obj.get("session_id"), str) else None,
                     uuid=obj.get("uuid") if isinstance(obj.get("uuid"), str) else None)
    if etype == "system" and ev.subtype == "init":
        ev.is_init = True
        ev.model = obj.get("model") if isinstance(obj.get("model"), str) else None
        ev.init_info = {k: obj.get(k) for k in ("cwd", "model", "permissionMode", "tools", "mcp_servers",
                                                "apiKeySource", "claude_code_version", "sandbox_enabled")
                        if k in obj}
    elif etype == "assistant":
        msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
        model = msg.get("model")
        if isinstance(model, str) and model and not model.startswith("<"):
            ev.model = model
        ev.activity = _activity(msg.get("content"))
    elif etype == "user":
        if obj.get("isReplay") is True:
            ev.is_ack = True
    elif etype == "rate_limit_event":
        ev.quota = claude_quota_from_event(obj)
        ev.quota_rejected = quota_blocked(obj.get("rate_limit_info"))
        info = obj.get("rate_limit_info") if isinstance(obj.get("rate_limit_info"), dict) else {}
        ev.overage = info.get("isUsingOverage") is True
    elif etype == "result":
        ev.is_result = True
        ev.result = _result(obj)
    return ev


def _result(obj: dict) -> TurnResult:
    subtype = obj.get("subtype") if isinstance(obj.get("subtype"), str) else None
    is_error = obj.get("is_error") is True
    success = subtype == "success" and not is_error
    text = obj.get("result") if isinstance(obj.get("result"), str) else None
    models = set()
    providers = set()
    for key in ("modelUsage", "model_usage_since_last_result"):
        if isinstance(obj.get(key), dict):
            models.update(obj[key].keys())
            for v in obj[key].values():
                if isinstance(v, dict) and isinstance(v.get("provider"), str):
                    providers.add(v["provider"])
    denials = []
    for d in obj.get("permission_denials") or []:
        if isinstance(d, dict):
            inp = d.get("tool_input") if isinstance(d.get("tool_input"), dict) else {}
            denials.append({"tool_name": d.get("tool_name"), "tool_use_id": d.get("tool_use_id"),
                            "target": next((clip(inp.get(k), 200) for k in ("file_path", "path", "command", "url")
                                            if isinstance(inp.get(k), str)), None)})
    error_kind = None
    if not success:
        errors_text = " ".join(str(e) for e in obj.get("errors") or []) + " " + (text or "")
        if obj.get("api_error_status") == 429 or _QUOTA_TEXT.search(errors_text):
            error_kind = "quota"
        elif subtype == "error_max_turns":
            error_kind = "max_turns"
        elif subtype == "error_during_execution":
            error_kind = "execution"
        else:
            error_kind = "result_error"
    if providers - {"firstParty"}:
        success = False
        error_kind = "auth"
    meta = {k: obj.get(k) for k in ("num_turns", "duration_ms", "duration_api_ms", "stop_reason",
                                    "terminal_reason", "api_error_status", "result_index",
                                    "total_cost_usd", "user_message_uuid", "user_message_uuids") if k in obj}
    meta["providers"] = sorted(providers)
    return TurnResult(success=success, detail=subtype, is_error=is_error or not success, text=text,
                      permission_denials=denials, error_kind=error_kind, models_seen=sorted(models),
                      raw_usage=None, meta=meta)


_COUNTERS = ("webSearchRequests", "inputTokens", "outputTokens",
             "cacheReadInputTokens", "cacheCreationInputTokens", "thinkingTokens")
_NO_USAGE = (0,) * len(_COUNTERS)


def _search_counters(model: str, usage: dict | None) -> tuple | None:
    """Comparable counters of a non-pinned model's entry; ValueError when it cannot be a search."""
    if usage is None or model not in usage:
        return None
    entry = usage[model]
    if not isinstance(entry, dict):
        raise ValueError(f"malformed usage entry for {model!r}")
    name = entry.get("canonicalModel", model)
    if (not isinstance(name, str) or not re.fullmatch(r"claude-[a-z0-9]+(?:[.-][a-z0-9]+)*", name)
            or not (model == name or re.fullmatch(re.escape(name) + r"-[0-9]{8}", model))):
        raise ValueError(f"{model!r} is not an identifiable Claude model")
    if entry.get("provider") != "firstParty":
        raise ValueError(f"{model!r} usage is not confirmed first-party")
    values = tuple(entry.get(k, 0 if i >= 3 else None) for i, k in enumerate(_COUNTERS))
    if any(type(v) is not int or v < 0 for v in values) or values[0] < 1:
        raise ValueError(f"{model!r} usage is not a counted web search")
    return values


def _minus(a: tuple, b: tuple) -> tuple:
    return tuple(x - y for x, y in zip(a, b))


def _search_count(detail: object) -> int:
    """Use searchCount when present. Older streams list server IDs or just a tool result."""
    if detail is None:
        return 1
    if not isinstance(detail, dict):
        return 0
    listed = detail.get("results")
    if listed is not None and not isinstance(listed, list):
        return 0
    ids = {r["tool_use_id"] for r in listed or [] if isinstance(r, dict)
           and isinstance(r.get("tool_use_id"), str) and r["tool_use_id"].strip()}
    count = detail.get("searchCount", len(ids) if listed is not None else 1)
    if type(count) is not int or count < 1 or (ids and count != len(ids)):
        return 0
    return count


class SearchLedger:
    """Match non-pinned usage to WebSearch calls the pinned model really made.

    Claude Code picks the model behind WebSearch itself and shows it only in result
    usage, so no search model name is fixed here. ``observe`` collects finished
    calls and ``settle`` accepts one first-party Claude model whose request count
    fits them. Any other non-pinned usage stays a model violation.
    """

    def __init__(self, spec: LaunchSpec):
        self.pinned = spec.model
        self.enabled = "WebSearch" in spec.tools
        self._open: set[str] = set()
        self._seen: set[str] = set()
        self._finished: list[int] = []
        # modelUsage accumulates per model; a resumed conversation may start above zero.
        self._totals: dict[str, tuple] | None = None if spec.resume_session_id else {}

    def observe(self, ev: ParsedEvent) -> None:
        if ev.is_init:
            tools = ev.init_info.get("tools")
            self.enabled = self.enabled and isinstance(tools, list) and "WebSearch" in tools
            return
        if not self.enabled or ev.kind not in ("assistant", "user") or (ev.raw or {}).get("isReplay"):
            return
        message = (ev.raw or {}).get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, list):
            return
        blocks = [b for b in content if isinstance(b, dict)]
        if ev.kind == "assistant" and ev.model == self.pinned:
            for b in blocks:
                call = b.get("id")
                if (b.get("type") == "tool_use" and b.get("name") == "WebSearch"
                        and isinstance(call, str) and call.strip() and call not in self._seen):
                    self._seen.add(call)
                    self._open.add(call)
        elif ev.kind == "user":
            results = [b for b in blocks if b.get("type") == "tool_result"]
            for b in results:
                call = b.get("tool_use_id")
                if not isinstance(call, str) or call not in self._open:
                    continue
                self._open.remove(call)
                if b.get("is_error", False) is not False:
                    continue
                detail = ev.raw.get("tool_use_result") if len(results) == 1 else None
                count = _search_count(detail)
                if count:
                    self._finished.append(count)

    def settle(self, result: dict) -> tuple[str | None, dict | None]:
        """Check one result's usage: (problem, None), (None, report) or (None, None)."""
        calls, self._finished = self._finished, []
        self._open.clear()
        before, self._totals = self._totals, dict(self._totals or {})
        total, recent = (v if isinstance(v, dict) else None
                         for v in (result.get("modelUsage"), result.get("model_usage_since_last_result")))
        foreign = sorted({*(total or ()), *(recent or ())} - {self.pinned})
        if not foreign and not calls:
            return None, None
        if foreign and (recent is None or total is None):
            return "this turn's own model usage is not reported", None
        if foreign:
            for data in (recent, total):
                primary = data.get(self.pinned)
                if (not isinstance(primary, dict) or primary.get("provider") != "firstParty"
                        or primary.get("canonicalModel", self.pinned) != self.pinned
                        or any(type(primary.get(k)) is not int or primary[k] < 0
                               for k in ("inputTokens", "outputTokens"))):
                    return "missing or invalid pinned model usage alongside search", None
        used: dict[str, tuple] = {}
        try:
            for model in foreign:
                in_total, in_recent = _search_counters(model, total), _search_counters(model, recent)
                past = None if before is None else before.get(model, _NO_USAGE)
                if in_recent is None:
                    # Earlier usage stays in modelUsage. After a resume it was settled by
                    # a previous process, and the per-turn map proves it is not new.
                    if past is not None and in_total != past:
                        raise ValueError(f"{model!r} usage changed outside this turn's report")
                else:
                    if not (in_total and (
                            in_total == in_recent
                            or (min(_minus(in_total, in_recent)) >= 0 if past is None
                                else _minus(in_total, past) == in_recent))):
                        raise ValueError(f"per-turn and cumulative usage of {model!r} disagree")
                    used[model] = in_recent
                if in_total:
                    self._totals[model] = in_total
            on_pinned = ((recent or {}).get(self.pinned) or {}).get("webSearchRequests", 0)
            if type(on_pinned) is not int or on_pinned < 0:
                raise ValueError("malformed search count on the pinned model")
        except (ValueError, AttributeError) as exc:
            return str(exc), None
        if not used:
            if calls and on_pinned == sum(calls):
                return None, {"model": self.pinned, "requests": on_pinned, "tool_calls": len(calls)}
            return None, None
        if len(used) > 1 or on_pinned:
            return "more than one search model in one turn", None
        (model, counters), = used.items()
        if counters[0] != sum(calls):
            return (f"{counters[0]} web search request(s) reported for "
                    f"{len(calls)} finished WebSearch call(s)"), None
        return None, {"model": model, "requests": counters[0], "tool_calls": len(calls)}


def _norm_path(p: str) -> str:
    return os.path.normcase(os.path.normpath(p)) if p else p


def check_init(info: dict, spec: LaunchSpec, expected_session: str | None, session_seen: str | None) -> list[str]:
    """Hard gates on the init event. Absent fields are reported as UNVERIFIED, not passed."""
    problems: list[str] = []
    model = info.get("model")
    if model != spec.model:
        problems.append(f"MODEL_MISMATCH: init model {model!r} != pinned {spec.model!r}")
    src = info.get("apiKeySource")
    if src is None:
        problems.append("AUTH_UNVERIFIED: init has no apiKeySource field (subscription not proven)")
    elif src != "none":
        problems.append(f"API_KEY_AUTH: apiKeySource={src!r} (subscription-only policy)")
    pm = info.get("permissionMode")
    if pm is not None and pm != spec.permission_mode:
        problems.append(f"PERMISSION_MODE: {pm!r} != {spec.permission_mode!r}")
    tools = info.get("tools")
    if isinstance(tools, list):
        allowed = set(expand_tool_aliases(spec.tools)) | set(mcp_tool_names())
        allowed_mcp_prefixes = tuple(f"mcp__{name}__" for name in spec.allowed_mcp_servers)
        extra = sorted(
            t for t in tools
            if isinstance(t, str)
            and t not in allowed
            and not (allowed_mcp_prefixes and t.startswith(allowed_mcp_prefixes))
        )
        if extra:
            problems.append("UNEXPECTED_TOOLS: " + ",".join(extra))
    cwd = info.get("cwd")
    if isinstance(cwd, str) and _norm_path(cwd) != _norm_path(spec.cwd):
        problems.append(f"CWD_MISMATCH: {cwd!r} != {spec.cwd!r}")
    if expected_session and session_seen and session_seen != expected_session:
        problems.append(f"SESSION_MISMATCH: {session_seen!r} != {expected_session!r}")
    return problems


def is_fatal_init_problem(problem: str) -> bool:
    return not problem.startswith("UNVERIFIED_")
