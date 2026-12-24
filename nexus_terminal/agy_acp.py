"""Antigravity's ACP interface for local, per-tool decisions in an interactive host."""
from __future__ import annotations

import json
from pathlib import Path

from . import __version__, approvals, providers
from .transport import Interrupted


def arguments(exe, stage, cwd, *, native=False):
    # Retain the same per-process settings as print mode. No edits to the user's CLI config.
    base, _, _ = providers.build("agy", exe, model=stage.model, effort=stage.effort, cwd=cwd,
                                 write=stage.write, web=stage.web, prompt="")
    args = base[base.index("--settings"):]
    settings = json.loads(args[1])
    if stage.write:
        rules = settings["permissions"]
        rules["deny"].remove("command(*)")
        if native:
            # Auto evaluates commands itself. A blanket ask rule overrides
            # the evaluator, while a blanket allow would skip it altogether.
            args[args.index("--mode") + 1] = "auto"
            args.append("--sandbox")
        else:
            rules["ask"] = ["command(*)"]
    args[1] = json.dumps(settings, ensure_ascii=False)
    return [*exe, *args, "acp", "--disable-telemetry"]


def _outcome(option=None):
    if option is None:
        return {"outcome": {"outcome": "cancelled"}}
    return {"outcome": {"outcome": "selected", "optionId": option}}


def _permission(worker, clock, params, pending):
    """Only answer a complete, current tool call with a provider-offered one-shot option."""
    if not worker.interactive or not worker.remote or params.get("sessionId") != worker.remote:
        return _outcome()
    call = params.get("toolCall")
    options = params.get("options")
    if not isinstance(call, dict) or not isinstance(options, list):
        return _outcome()
    ident = call.get("toolCallId")
    if not isinstance(ident, str) or not approvals._valid_id(ident):
        return _outcome()
    ids, choices = set(), {}
    for opt in options:
        if not isinstance(opt, dict):
            return _outcome()
        oid, kind = opt.get("optionId"), opt.get("kind")
        if not isinstance(oid, str) or not approvals._valid_id(oid) or oid in ids or not isinstance(kind, str):
            return _outcome()
        ids.add(oid)
        if kind in ("allow_once", "reject_once"):
            if kind in choices:
                return _outcome()
            choices[kind] = oid
    denied = _outcome(choices.get("reject_once"))
    old = pending.get(ident, {})
    if ("allow_once" not in choices or old.get("status") in ("completed", "failed")
            or call.get("status") in ("completed", "failed")
            or old.get("kind") and call.get("kind") and old["kind"] != call["kind"]):
        return denied
    current = {**old, **{k: v for k, v in call.items() if v is not None}}
    kind, raw = current.get("kind"), current.get("rawInput")
    if not isinstance(raw, dict) or not raw or not isinstance(kind, str):
        return denied
    category = {"execute": "command", "read": "read", "search": "read", "edit": "write",
                "delete": "write", "move": "write", "fetch": "network"}.get(kind)
    if not category or not approvals.can_prompt(worker.stage):
        return denied
    if category != "read" and not worker.stage.write or category == "network" and not worker.stage.web:
        return denied
    commands = [raw[k] for k in ("command", "CommandLine", "commandLine") if k in raw]
    if category == "command":
        if len(commands) != 1 or not isinstance(commands[0], str) or not commands[0].strip():
            return denied
    elif commands:
        return denied
    # Tool IDs change on every call. Scope repeat grants to all action parameters instead.
    payload = {k: current[k] for k in ("kind", "rawInput", "locations", "content") if k in current}
    accepted = approvals._present(clock, "agy", kind, worker.cwd, payload,
                                  current.get("title"), (category,))
    return _outcome(choices["allow_once"]) if accepted else denied


def _model_options(result):
    values = {}
    for option in result.get("configOptions") or ():
        if not isinstance(option, dict) or not isinstance(option.get("id"), str) or option["id"] in values:
            raise Interrupted("unfinished", "Antigravity 설정을 확인하지 못했습니다.")
        values[option["id"]] = option
    return values


def _values(option):
    for item in option.get("options") or []:
        if isinstance(item, dict):
            if isinstance(item.get("value"), str):
                yield item["value"]
            elif "options" in item:
                yield from _values(item)


def _level(value):
    value = str(value or "").lower().replace("_", "").replace("-", "").replace(" ", "")
    return "xhigh" if value in ("extra", "extrahigh") else value


def _usage(result):
    meta = result.get("_meta")
    agy = meta.get("antigravity") if isinstance(meta, dict) else None
    agy = agy if isinstance(agy, dict) else {}
    report = agy.get("turnUsage") or result.get("usage") or agy.get("usage") or {}
    if not isinstance(report, dict):
        return {}
    counters = providers.token_counts("agy", {"usage": report})
    for name, keys in {"input": ("inputTokens", "input"), "output": ("outputTokens", "output"),
                       "cached": ("cacheReadTokens", "cachedReadTokens", "cachedRead"),
                       "write": ("cacheWriteTokens", "cachedWriteTokens", "cachedWrite")}.items():
        for key in keys:
            if type(report.get(key)) is int and report[key] >= 0:
                counters.setdefault(name, report[key])
    return counters


class Antigravity:
    def __init__(self, worker):
        self.worker = worker
        self.counter = 0

    def accepts_mode(self, mode):
        w = self.worker
        return (mode == "default" or w.stage.write and (
            mode == "accept-edits" or mode == "auto" and w.interactive
            and getattr(w, "native_review", False) is True))

    def call(self, clock, method, params, *, collector=None, additions=None):
        self.counter += 1
        w = self.worker
        w.pipe.send({"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params})
        pending, answered = {}, set()
        published = 0

        def publish():
            # Chunks have no message ID. Join them before presenting a public
            # update, without touching the aggregate used for the final answer.
            nonlocal published
            if collector and published < len(collector.text):
                collector.message(collector.text[published:])
                published = len(collector.text)

        while True:
            if additions is not None:
                extra = clock.additions()
                if extra:
                    additions.extend(extra)
                    clock.progress(f"Antigravity가 추가 요청 {len(extra)}건을 다음 차례에 처리합니다.")
            msg = clock.receive(w.pipe)
            if not msg:
                if collector and collector.text.endswith((".", "!", "?", "。", "！", "？", "\n")):
                    publish()
                continue
            name, rid = msg.get("method"), msg.get("id")
            if name:
                body = msg.get("params") or {}
                if not isinstance(body, dict):
                    raise Interrupted("unfinished", "Antigravity ACP 메시지를 확인하지 못했습니다.")
                if rid is not None:
                    if name == "session/request_permission" and body.get("sessionId") == w.remote:
                        publish()
                    self.reply(rid, name, body, collector, pending, answered, clock)
                elif name == "session/update" and collector is not None and body.get("sessionId") == w.remote:
                    update = body.get("update") or {}
                    if update.get("sessionUpdate") in ("tool_call", "tool_call_update", "agent_thought_chunk"):
                        publish()
                    self.update(update, collector, pending)
                continue
            if type(rid) is not int or rid != self.counter:
                continue
            if "error" in msg:
                error = msg.get("error") or {}
                kind = providers.classify_error(str(error.get("message", "")))
                raise Interrupted(kind if kind != "error" else "unfinished",
                                  f"Antigravity ACP {method} 요청에 실패했습니다. ({error.get('code', '')})")
            if not isinstance(msg.get("result"), dict):
                raise Interrupted("unfinished", "Antigravity ACP 응답을 확인하지 못했습니다.")
            return msg["result"]

    def reply(self, rid, name, body, collector, pending, answered, clock):
        w = self.worker
        reply = {"jsonrpc": "2.0", "id": rid}
        if name != "session/request_permission":
            # No host file IO, terminal, external auth or arbitrary client-side tools.
            reply["error"] = {"code": -32601, "message": "Unsupported client request"}
        elif collector is None or not approvals._valid_id(rid) or rid in answered:
            reply["result"] = _outcome()
        else:
            answered.add(rid)
            try:
                reply["result"] = _permission(w, clock, body, pending)
            except KeyboardInterrupt:
                w.pipe.send({**reply, "result": _outcome()})
                raise
            outcome = reply["result"]["outcome"]
            choices = body.get("options")
            granted = "optionId" in outcome and isinstance(choices, list) and any(
                isinstance(item, dict) and item.get("kind") == "allow_once"
                and item.get("optionId") == outcome["optionId"] for item in choices)
            if not granted:
                collector.deny("Antigravity")
        w.pipe.send(reply)

    def configure(self, clock, result):
        w = self.worker
        wanted, effort = w.stage.model, w.stage.effort
        family = wanted.removesuffix("-" + effort) if wanted and effort else wanted
        options = _model_options(result)
        legacy = result.get("models") or {}
        modes = result.get("modes") or {}
        def set_option(key, value):
            response = self.call(clock, "session/set_config_option",
                                 {"sessionId": w.remote, "configId": key, "value": value})
            return _model_options(response)

        mode = options.get("mode", {}).get("currentValue", modes.get("currentModeId"))
        if not self.accepts_mode(mode):
            if "default" in _values(options.get("mode", {})):
                options = set_option("mode", "default")
            else:
                raise Interrupted("permission", "Antigravity의 권한 모드를 확인할 수 없습니다.")
        current = options.get("model", {}).get("currentValue", legacy.get("currentModelId"))
        if wanted and current not in (wanted, family):
            candidates = set(_values(options.get("model", {})))
            pick = next((value for value in (wanted, family) if value in candidates), None)
            if not pick:
                raise Interrupted("switched", "선택한 Antigravity 모델을 사용할 수 없습니다.")
            options = set_option("model", pick)
        if effort and "thought_level" in options:
            setting = options["thought_level"]
            if _level(setting.get("currentValue")) != _level(effort):
                level = next((v for v in _values(setting) if _level(v) == _level(effort)), None)
                if level is None:
                    raise Interrupted("switched", "Antigravity 추론 강도를 사용할 수 없습니다.")
                options = set_option("thought_level", level)

        self.validate(options, legacy, modes)

    def validate(self, options, legacy=None, modes=None):
        w = self.worker
        mode = options.get("mode", {}).get("currentValue", (modes or {}).get("currentModeId"))
        if not self.accepts_mode(mode):
            raise Interrupted("permission", "Antigravity 권한 모드가 일치하지 않습니다.")
        current = options.get("model", {}).get("currentValue", (legacy or {}).get("currentModelId"))
        actual = current
        effort = w.stage.effort
        if effort and "thought_level" in options:
            if _level(options["thought_level"].get("currentValue")) != _level(effort):
                raise Interrupted("switched", "Antigravity 추론 강도가 일치하지 않습니다.")
            if current and current != w.stage.model:
                actual = current + "-" + effort
        if not actual or w.stage.model and actual != w.stage.model:
            raise Interrupted("switched", "Antigravity 실행 모델이 지정한 모델과 다릅니다.")
        w.model = actual

    def connect(self, clock, journal):
        w = self.worker
        if w.initialized:
            return
        result = self.call(clock, "initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                                 "clientInfo": {"name": "Nexus", "version": __version__}})
        if type(result.get("protocolVersion")) is not int or result.get("protocolVersion") != 1:
            raise Interrupted("unfinished", "지원하지 않는 Antigravity ACP 버전입니다.")
        caps = result.get("agentCapabilities") or {}
        opts = {"cwd": w.cwd, "mcpServers": []}
        method = "session/new"
        if w.remote:
            opts["sessionId"] = w.remote
            if "resume" in (caps.get("sessionCapabilities") or {}):
                method = "session/resume"
            elif caps.get("loadSession") is True:
                method = "session/load"
            else:
                raise Interrupted("session", "Antigravity가 기존 대화를 이어갈 수 없습니다.")
        result = self.call(clock, method, opts)
        w.bind(result.get("sessionId", w.remote))
        if result.get("cwd") and Path(result["cwd"]) != Path(w.cwd):
            raise Interrupted("permission", "Antigravity 작업 폴더가 일치하지 않습니다.")
        self.configure(clock, result)
        w.initialized = True

    def update(self, update, col, pending):
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                col.text += content["text"]
        elif kind == "config_option_update":
            self.validate(_model_options(update))
        elif kind == "current_mode_update":
            mode = update.get("currentModeId")
            if not self.accepts_mode(mode):
                raise Interrupted("permission", "Antigravity 권한 모드가 변경됐습니다.")
        elif kind in ("tool_call", "tool_call_update"):
            ident = update.get("toolCallId")
            if not isinstance(ident, str) or not approvals._valid_id(ident):
                return
            tool = pending.setdefault(ident, {})
            tool.update({k: v for k, v in update.items() if v is not None})
            if tool.get("status") in (None, "pending", "in_progress"):
                col.activity(tool.get("kind"))
            if tool.get("status") != "completed" or tool.get("kind") not in ("edit", "move"):
                return
            for loc in tool.get("locations") or []:
                if isinstance(loc, dict):
                    col.touch(loc.get("path"))
            for part in tool.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "diff":
                    col.touch(part.get("path"))
            args = tool.get("rawInput") or {}
            if isinstance(args, dict):
                for key in ("TargetFile", "file_path", "target_file"):
                    col.touch(args.get(key))

    def turn(self, prompt, clock, col):
        w = self.worker
        col.check_model(w.model)
        later = []
        if col.fatal:
            return later
        w.started = True
        try:
            result = self.call(clock, "session/prompt", {"sessionId": w.remote,
                               "prompt": [{"type": "text", "text": prompt}]}, collector=col, additions=later)
        except KeyboardInterrupt:
            w.pipe.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": w.remote}})
            raise
        if result.get("sessionId", w.remote) != w.remote:
            raise Interrupted("session", "Antigravity 대화가 일치하지 않습니다.")
        if result.get("modelId") and not (w.stage.effort and w.model == str(result["modelId"]) + "-" + w.stage.effort):
            col.check_model(result["modelId"])
        col.done = True
        col.success = result.get("stopReason") == "end_turn"
        col.usage = _usage(result)
        if not col.success:
            col.error = str(result.get("stopReason") or "Antigravity ACP 작업이 끝나지 않았습니다.")
        return later
