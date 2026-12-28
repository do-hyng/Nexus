"""Antigravity's ACP interface for local, per-tool decisions in an interactive host."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext, suppress
import json
import os
from pathlib import Path
import re

from . import __version__, approvals, bridge, providers, steps, team
from .config import base_dir, file_lock
from .sessions import digest, path_key
from .transport import Interrupted


# On Windows the sandbox cannot start programs from the user's own folders, such as Python. Left alone,
# the client tries several other ways first. Outside the sandbox the usual approval still applies.
SANDBOX_HINT = ('If the sandbox refuses a command (for example "Access is denied"), request the same command outside the sandbox '
                "right away instead of trying other ways first.")


def client_folder(cwd, *, write, web, full, shared, chat_id=None):
    """Calculate the existing 0.4.1 location without creating it or rewriting its settings."""
    key = [path_key(cwd), write, web, *(["full"] if full else [])]
    if shared:
        key.append(team.RECALL)
        if chat_id:
            key.append(chat_id)
    return base_dir() / "agy" / digest(json.dumps(key))[:20]


@contextmanager
def using_home(folder):
    """An idle ACP worker is still using the directory. Other windows may also hold it."""
    marker = folder / (".nexus-active-" + os.urandom(12).hex())
    try:
        with file_lock(marker, 0):
            yield
    finally:
        with suppress(OSError):
            marker.unlink()


def home(stage, cwd, full=False, tools=(), chat_id=None):
    """A client folder that belongs to Nexus, scoped to the project, rights and shared chat.

    `agy acp` ignores --settings, --mode, --model and --effort. It reads the rules from the
    settings file of its own folder only. The user's folder keeps the user's own rules.
    """
    shared = stage.kind == "chat" and any(t["name"] == team.RECALL for t in tools)
    folder = client_folder(cwd, write=stage.write, web=stage.web, full=full, shared=shared, chat_id=chat_id)
    names = team.TOOLS if stage.kind == "chat" else ()
    if shared:
        names = [t["name"] for t in tools if t["name"] in (*team.TOOLS, team.RECALL)]
    serve = [f"{bridge.SERVER}/{name}" for name in names]
    settings = providers.agy_settings(cwd, write=stage.write, web=stage.web, serve=serve)
    if stage.write:
        # Commands follow the session mode: reviewed by the client in auto, asked otherwise.
        settings["permissions"]["deny"].remove("command(*)")
    settings["allowNonWorkspaceAccess"] = full  # secrets stay denied all the same
    if full:
        # Otherwise the client asks before it uses these. Now it would not.
        settings["permissions"]["deny"] += [f"mcp({name}/*)" for name in _project_servers(cwd)]
    client = folder / "antigravity-cli"
    client.mkdir(parents=True, exist_ok=True, mode=0o700)
    _save(client / "settings.json", json.dumps(settings, ensure_ascii=False, indent=1).encode("utf-8"))
    with suppress(OSError):  # the user's standing instructions still apply
        notes = Path.home() / ".gemini" / "GEMINI.md"
        text = notes.read_bytes() if notes.is_file() else b""
        if stage.write and not full:
            text = b"\n\n".join(filter(None, (text, SANDBOX_HINT.encode())))
        _save(folder / "GEMINI.md", text)
    return folder


@contextmanager
def legacy_settings(stage, cwd, full, tools):
    """Keep 0.4.0 sessions in place. Windows readers can coexist but prevent replacement
    of the file while the turn is active. Serialize only the initial write and open."""
    try:
        guard = base_dir() / "agy" / (digest(path_key(cwd))[:20] + ".lock")
        with file_lock(guard, 5):
            folder = home(stage, cwd, full, tools)
            rules = (folder / "antigravity-cli" / "settings.json").open("rb")
    except (PermissionError, TimeoutError):
        raise Interrupted("session", "이 프로젝트나 대화가 사용 중입니다. 완료 후 다시 시도하세요.") from None
    with rules:
        yield folder


def _project_servers(cwd):
    """Tool servers that the project's own files bring along. The client starts them whatever Nexus passes on."""
    names = set()
    for folder in (Path(cwd), *Path(cwd).parents, Path.home()):
        for place in (".agents", ".agent"):
            with suppress(OSError, ValueError, KeyError, TypeError):
                found = json.loads((folder / place / "mcp_config.json").read_text(encoding="utf-8-sig"))
                names.update(name for name in found["mcpServers"] if name != bridge.SERVER)
    return sorted(names)


def _save(path, data):
    old = path.read_bytes() if path.is_file() else b""
    if old != data:
        fresh = path.with_name(f"{path.name}.{os.getpid()}-{os.urandom(4).hex()}")
        try:
            fresh.write_bytes(data)
            os.replace(fresh, path)
        finally:
            fresh.unlink(missing_ok=True)


def arguments(exe, stage, cwd, *, native=False, full=False, tools=(), chat_id=None, prepared_home=None):
    folder = prepared_home or home(stage, cwd, full, tools, chat_id)
    return [*exe, "acp", "--gemini-dir", str(folder),
            *(["--sandbox"] if native and stage.write else []),
            *(["--dangerously-skip-permissions"] if full else []),
            "--disable-telemetry"]


def _local(path):
    """ACP names a finished file as /C:/folder/file."""
    return path[1:] if isinstance(path, str) and re.match(r"/[A-Za-z]:/", path) else path


# The client ends its turn without a word once a request is declined. The other AIs read the first line,
# the user the second one in the language of the window.
DECLINED = "Antigravity stopped here without an answer because the user did not approve a request."
DECLINED_SHOWN = "승인하지 않은 요청이 있어 여기서 멈췄습니다. 이어서 할 일을 알려 주세요."
BLOCKED = "Antigravity ended here without an answer. One of its rules had blocked an action."
BLOCKED_SHOWN = "답변 없이 끝났습니다. 규칙에 막힌 작업이 있었습니다. 이어서 할 일을 알려 주세요."
NOTICES = {DECLINED: DECLINED_SHOWN, BLOCKED: BLOCKED_SHOWN}


def _outcome(option=None):
    if option is None:
        return {"outcome": {"outcome": "cancelled"}}
    return {"outcome": {"outcome": "selected", "optionId": option}}


def _permission(worker, clock, params, pending) -> tuple[dict, bool | None]:
    """Return the one-shot wire response and the user's decision, if anyone was asked."""
    if not worker.interactive or not worker.remote or params.get("sessionId") != worker.remote:
        return _outcome(), None
    call = params.get("toolCall")
    options = params.get("options")
    if not isinstance(call, dict) or not isinstance(options, list):
        return _outcome(), None
    ident = call.get("toolCallId")
    if not isinstance(ident, str) or not approvals._valid_id(ident):
        return _outcome(), None
    ids, choices = set(), {}
    for opt in options:
        if not isinstance(opt, dict):
            return _outcome(), None
        oid, kind = opt.get("optionId"), opt.get("kind")
        if not isinstance(oid, str) or not approvals._valid_id(oid) or oid in ids or not isinstance(kind, str):
            return _outcome(), None
        ids.add(oid)
        if kind in ("allow_once", "reject_once"):
            if kind in choices:
                return _outcome(), None
            choices[kind] = oid
    denied = _outcome(choices.get("reject_once"))
    old = pending.get(ident, {})
    if ("allow_once" not in choices or old.get("status") in ("completed", "failed")
            or call.get("status") in ("completed", "failed")
            or old.get("kind") and call.get("kind") and old["kind"] != call["kind"]):
        return denied, None
    current = {**old, **{k: v for k, v in call.items() if v is not None}}
    kind, raw = current.get("kind"), current.get("rawInput")
    if not isinstance(raw, dict) or not raw or not isinstance(kind, str):
        return denied, None
    category = {"execute": "command", "read": "read", "search": "read", "edit": "write",
                "delete": "write", "move": "write", "fetch": "network"}.get(kind)
    if not category or not approvals.can_prompt(worker.stage):
        return denied, None
    if category != "read" and not worker.stage.write or category == "network" and not worker.stage.web:
        return denied, None
    commands = [raw[k] for k in ("command", "CommandLine", "commandLine") if k in raw]
    if category == "command":
        if len(commands) != 1 or not isinstance(commands[0], str) or not commands[0].strip():
            return denied, None
    elif commands:
        return denied, None
    # Tool IDs change on every call. Scope repeat grants to all action parameters instead.
    payload = {k: current[k] for k in ("kind", "rawInput", "locations", "content") if k in current}
    accepted = approvals._present(clock, "agy", kind, worker.cwd, payload,
                                  current.get("title"), (category,), repeatable=not getattr(worker, "full", False))
    if accepted is True:
        return _outcome(choices["allow_once"]), True
    return denied, False if accepted is False else None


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


# ACP can send this client notice as its only message, then report end_turn.
# Match the entire notice, never a reference to quota in an ordinary answer.
_QUOTA_PREFIX = "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in "
_QUOTA_NOTICE = re.compile(re.escape(_QUOTA_PREFIX) + r"(?:<1m|(?=\d)(?:\d+d)?(?: ?\d+h)?(?: ?\d+m)?(?: ?\d+s)?)\.")


def _notice_text(text):
    return text.strip().replace("⚠\ufe0f", "⚠", 1)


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
        self.declined = False
        # ACP usage_update is a context size, which can include earlier prompts.
        self.context_used = None if getattr(worker, "resumed", False) else 0

    def modes(self):
        """Session modes this run may use, the wanted one first. Some accounts are not offered auto."""
        w = self.worker
        if not w.stage.write:
            return ("default",)
        auto = w.interactive and getattr(w, "native_review", False) is True
        return (("auto",) if auto else ()) + ("accept-edits", "default")

    def accepts_mode(self, mode):
        return mode in self.modes()

    def call(self, clock, method, params, *, collector=None):
        self.counter += 1
        w = self.worker
        w.pipe.send({"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params})
        pending, answered = {}, set()
        def publish():
            # A tool or permission request is an actual boundary in the ACP
            # stream. A period or a pause in the network is not.
            if collector and collector.published < len(collector.text):
                if collector.message(collector.text[collector.published:]):
                    collector.published = len(collector.text)

        while True:
            if collector is not None and w.bridge:
                w.bridge.pump(lambda call: w.lead.crew.call(call.name, call.args, clock, w, call.reply, call, bridge.PATIENCE),
                              w.lead.crew.drop)
            if collector is not None:
                clock.poll()
                if clock.nudged:
                    clock.nudged = False  # it cannot read them before its turn ends, so its helpers go on
                    clock.progress(f"Antigravity가 추가 요청 {len(clock.waiting())}건을 다음 차례에 처리합니다.")
            msg = clock.receive(w.pipe)
            if not msg:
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
                    kind = update.get("sessionUpdate")
                    if kind in ("tool_call", "agent_thought_chunk"):
                        w.bound = True
                    if kind in ("tool_call", "tool_call_update", "agent_thought_chunk"):
                        publish()
                    self.update(update, collector, pending)
                    # Clock.watch can persist delivery before the next read. A split
                    # client warning is not evidence that the model saw the prompt.
                    if kind == "agent_message_chunk" and not w.bound:
                        text = _notice_text(collector.text)
                        if not (_QUOTA_PREFIX.startswith(text) or text.startswith(_QUOTA_PREFIX)):
                            w.bound = True
                    elif kind == "usage_update":
                        used = update.get("used")
                        if type(used) is int and used >= 0:
                            if collector.text and self.context_used is not None and used > self.context_used:
                                w.bound = True
                            self.context_used = used
                    self.confirm(pending.get(str(update.get("toolCallId"))), clock)
                continue
            if type(rid) is not int or rid != self.counter:
                continue
            if "error" in msg:
                error = msg.get("error") or {}
                kind = providers.classify_error(str(error.get("message", "")))
                raise Interrupted(kind if kind != "error" else "unfinished",
                                  f"Antigravity ACP {method} 요청에 실패했습니다. ({error.get('code') or 'error'})")
            if not isinstance(msg.get("result"), dict):
                raise Interrupted("unfinished", "Antigravity ACP 응답을 확인하지 못했습니다.")
            if collector is not None and w.bridge:
                w.bridge.lost(w.lead.crew.drop)  # also what went wrong with the last reply
            return msg["result"]

    @staticmethod
    def confirm(tool, clock):
        """A report counts once the client shows its number. Which call that was, and how it ended, says nothing:
        of a long reply the client first gets no more than the name of a file, and reads that with another tool."""
        if not tool or not clock.crew or tool.get("status") not in ("completed", "failed"):
            return
        args = tool.get("rawInput")
        if isinstance(args, dict) and args.get("ServerName") == bridge.SERVER and args.get("ToolName") == team.RECALL:
            return  # quoted history is never a delivery receipt for another tool
        for said in steps.outputs(tool):
            for call in list(clock.crew.handed):
                clock.arrived(call, call.came_back(said))

    def reply(self, rid, name, body, collector, pending, answered, clock):
        w = self.worker
        reply = {"jsonrpc": "2.0", "id": rid}
        if name != "session/request_permission":
            # No host file IO, terminal, external auth or arbitrary client-side tools.
            reply["error"] = {"code": -32601, "message": "Unsupported client request"}
        elif collector is None or body.get("sessionId") != w.remote or not approvals._valid_id(rid) or rid in answered:
            reply["result"] = _outcome()
        else:
            answered.add(rid)
            try:
                reply["result"], decision = _permission(w, clock, body, pending)
            except KeyboardInterrupt:
                w.pipe.send({**reply, "result": _outcome()})
                raise
            if decision is not True:
                call = body.get("toolCall") if isinstance(body.get("toolCall"), dict) else {}
                title = call.get("title") or pending.get(str(call.get("toolCallId")), {}).get("title")
                if approvals._valid_id(call.get("toolCallId")):
                    tool = pending.setdefault(call["toolCallId"], {})
                    tool.update({k: v for k, v in call.items() if v is not None}, _refused=True)
                    collector.steps.agy(tool)
                collector.deny(title if isinstance(title, str) and title.strip() else "Antigravity")
                self.declined = decision is False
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

        # Every session opens in "default", which asks before each edit.
        mode = options.get("mode", {}).get("currentValue", modes.get("currentModeId"))
        offered = set(_values(options.get("mode", {})))
        pick = next((m for m in self.modes() if m == mode or m in offered), None)
        if pick and pick != mode:
            options = set_option("mode", pick)
        elif not pick and not self.accepts_mode(mode):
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
        opts = {"cwd": w.cwd, "mcpServers": [w.bridge.entry()] if w.bridge else []}
        # A conversation holds on to the last rules it was given, so it has to hear, each time, that they are gone.
        rules = w.lead.rules or w.told_rules and team.changed_rules("") if w.lead else ""
        if rules:
            opts["_meta"] = {"antigravity": {"systemPrompt": {"append": rules}}}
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
        w.told_rules = w.lead and w.lead.rules or w.told_rules
        w.initialized = True

    def update(self, update, col, pending):
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                col.text += content["text"]
                col.steps.rest()
                col.draft(col.text[col.published:].lstrip(), fresh=True)
        elif kind == "agent_thought_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                col.steps.think(content["text"])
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
            col.steps.agy(tool)
            if not tool.get("_refused") and steps.blocked(tool):
                self.declined = False
                col.deny(tool.get("title") or tool.get("kind"))
            col.delegated = col.delegated or "invoke_subagent" in str(tool.get("title"))
            if tool.get("status") in (None, "pending", "in_progress") or tool.get("kind") == "execute":
                col.activity(tool.get("kind"))
            if tool.get("status") != "completed" or tool.get("kind") not in ("edit", "move", "delete"):
                return
            for loc in tool.get("locations") or []:
                if isinstance(loc, dict):
                    col.touch(_local(loc.get("path")))
            for part in tool.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "diff":
                    col.touch(_local(part.get("path")))
            args = tool.get("rawInput") or {}
            if isinstance(args, dict):
                for key in ("TargetFile", "file_path", "target_file"):
                    col.touch(_local(args.get(key)))

    def turn(self, prompt, clock, col):
        w = self.worker
        w.bound = False
        col.check_model(w.model)
        if col.fatal:
            return
        w.started, self.declined = True, False
        try:
            with w.bridge.prompt(w.remote) if getattr(w, "bridge", None) else nullcontext():
                result = self.call(clock, "session/prompt", {"sessionId": w.remote,
                                   "prompt": [{"type": "text", "text": prompt}]}, collector=col)
        except KeyboardInterrupt:
            w.pipe.interrupt({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": w.remote}},
                             lambda e: (e.get("result") or {}).get("stopReason") == "cancelled")
            raise
        if result.get("sessionId", w.remote) != w.remote:
            raise Interrupted("session", "Antigravity 대화가 일치하지 않습니다.")
        if result.get("modelId") and not (w.stage.effort and w.model == str(result["modelId"]) + "-" + w.stage.effort):
            col.check_model(result["modelId"])
        col.done = True
        col.success = result.get("stopReason") == "end_turn"
        usage = _usage(result)
        if (col.success and not w.bound and not any(usage.values()) and not col.denials
                and not col.delegated and _QUOTA_NOTICE.fullmatch(_notice_text(col.text))):
            col.success = False
            col.error = "Individual quota reached"
            return
        # Progress it wrote before somebody or a rule said no is not an answer.
        col.declined = bool(col.success and col.denials and not col.text[col.denied_at:].strip())
        seen = col.published
        if col.success and col.published and col.text[col.published:].strip():
            # Do not send the same progress text back in a subsequent handoff.
            col.text, seen = col.text[col.published:], 0
        col.usage = {**usage, **({"unmeasured": 1} if col.delegated else {})}  # it does not say what they used
        if col.declined:
            col.text = "\n\n".join(filter(None, (col.text[seen:].strip(), DECLINED if self.declined else BLOCKED)))
        if not col.success:
            col.error = str(result.get("stopReason") or "Antigravity ACP 작업이 끝나지 않았습니다.")
