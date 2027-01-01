"""Run the main agent the way its own client would: same settings, tools and approval questions.

Nexus adds three things only: the subscription guard, the saved conversation link
and host-served tools for handing work to a configured helper and collecting it.
"""
from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
import json
import time
import uuid

from . import __version__, approvals, codex_rpc, leftovers, outbox, planner, providers, team
from .sessions import digest
from .transport import CannotResume, Interrupted, Pipe, Refused
from .workers import Worker, check_claude

SERVER = codex_rpc.SERVER
# The same words in every turn, so the client's prompt cache stays valid.
_TITLE = ("Nexus shows this conversation in a list. Begin your very first message of the conversation with one line "
          "<{0}>…</{0}>: what it is about, {1}at most 6 words. Nexus takes that line out. "
          "Do this once, never again and never in a file.")
TITLE = _TITLE.format("nexus-title", "")
AGY_TITLE = _TITLE.format("title", "in the user's language, ")
# Claude's read-only mode is made for planning. Without this it may write a plan file and ask for approval instead of answering.
READ_ONLY = ("This chat is read-only. Answer in the chat itself, also when you are asked for a plan. "
             "Do not write a plan file or ask for a plan to be approved.")
OURS = {"matcher": f"mcp__{SERVER}__.*", "hookCallbackIds": ["nexus-tools"]}
WRITABLE = "This chat is not read-only any more. Anything said about answering only in the chat no longer applies."
RULES = {"hookCallbackIds": ["nexus-rules"]}
POST = {"matcher": f"mcp__{SERVER}__{team.TOOL}", "hookCallbackIds": ["nexus-whole"]}
MAYBE = "Any of these may apply:\n\n"  # in front of rules that Claude may have been told or not
EDITS = {"matcher": "Edit|MultiEdit|Write|NotebookEdit", "hookCallbackIds": ["nexus-files"]}
ACCESS = ("auto", "manual", "read", "full")
CODEX_ACCESS = {
    "auto": ("workspace-write", "on-request", "auto_review"),
    "manual": ("workspace-write", "on-request", "user"),
    "full": ("danger-full-access", "never", "user"),
    "read": ("read-only", "never", "user"),
}
REVIEWERS = ("auto_review", "guardian_subagent")
CLAUDE_ACCESS = {"auto": "auto", "manual": "manual", "read": "plan", "full": "bypassPermissions"}
_SANDBOX = {"workspace-write": "workspaceWrite", "read-only": "readOnly", "danger-full-access": "dangerFullAccess"}


@dataclass(frozen=True)
class Lead:
    """What one user turn grants the main agent. ``crew`` answers its tool calls."""
    access: str
    tools: tuple = ()
    rules: str = ""
    crew: object = None
    always: tuple = ()  # roles the user never leaves to the main agent
    later: bool = False  # every model of this client can open tools that a new conversation only names
    instructions: str = ""  # custom instructions also belong to the client's durable startup prompt

    def changed_rules(self, before):
        return team.changed_rules(self.rules, before, delegate=any(t["name"] == team.TOOL for t in self.tools))


def key_for(provider):
    """One conversation per client. Whatever the user changes, it goes on."""
    return digest(json.dumps(["main", provider]))


def join(links, spent=()):
    """0.4.0 to 0.4.2 had a second Codex conversation for a shared chat. The one that was used last goes on."""
    old, key = digest(json.dumps(["main", "codex", team.RECALL])), key_for("codex")
    shared = links.pop(old, None)
    if shared and shared["round"] >= links.get(key, shared)["round"]:
        tools = shared.get("tools")
        links[key] = {**shared, "tools": [*(tools if isinstance(tools, list) else ()), team.RECALL]}
        for row in spent:
            if row.get("source") == old:
                row["source"] = key


def launch_key(lead, provider=None):
    # Codex takes model and effort with every turn. Claude can change them before it.
    if provider == "codex":
        # The thread keeps its original tool descriptions even on resume. A change of
        # assignment only needs the new rules, not another copy of the startup context.
        schemas = [{k: v for k, v in t.items() if k != "description"} for t in lead.tools]
        # A draft may not have the catalogue yet. Whether a new thread can defer a
        # tool is decided at thread/start, never at process creation or on a hot turn.
        return digest(json.dumps([lead.access, schemas, team.ONE_BY_ONE in lead.rules, lead.instructions], sort_keys=True))
    return digest(json.dumps([lead.access, lead.tools, lead.rules], sort_keys=True))


@dataclass
class Whole:
    """Own a single reply until both the tool and the caller's turn have ended."""
    job: object
    ref: str
    thread: str
    turn: str
    received: bool = False
    stopped: bool = False
    confirmed: bool = False

    def complete(self, col):
        self.confirmed = True
        self.job.crew.author = self.job
        col.writer = self.job.stage.provider
        col.success, col.error, col.kind, col.text = True, "", "", self.job.reply_text


def _offer(worker, clock, ref, use):
    crew = clock.crew
    if not ref or clock.direct or len(crew.jobs) != 1 or crew.waiters:
        return False
    if clock.collector is None or clock.collector.fatal or clock.collector.denials:
        return False
    job, = crew.jobs.values()
    if not (job.ok and job.reply_text and job.state == "done" and not job.background
            and job.call["answer"]["state"] == "done" and crew.whole() and not crew.concurrent_files(job)):
        return False
    if worker.name == "codex":
        if not worker.rpc.active_turn or worker.rpc.children_busy():
            return False
        turn = worker.rpc.active_turn
    elif worker.name == "claude" and use and not worker.agents and not worker.owed:
        turn = use
    elif worker.name == "agy" and worker.bridge and not ref.done.is_set():
        turn = worker.rpc.counter
    else:
        return False
    clock.fetch()
    clock.check_cancel()
    if clock.added or not crew.whole() or len(clock.owed) != 1 or clock.owed[0]["id"] != job.report_id:
        return False
    # _keep has saved the report. Also checkpoint the intent before the first irreversible
    # step. A crash after sending but before acknowledgement must never replay the task.
    row = clock.owed[0]
    row["state"] = outbox.SENT
    row["text"] = outbox.FINISHED + row["text"]
    clock.store()
    clock.check_cancel()
    clock.direct = Whole(job, ref, worker.remote, turn)
    if worker.name == "codex":
        worker.rpc.send("turn/interrupt", {"threadId": worker.remote, "turnId": turn})
        return True
    return False  # Claude and ACP both need the actual tool result first.


def _serve(worker, name, args, clock, reply, ref, use=None, patience=0):
    """Pass a tool call to the crew. The answer may follow while the main agent keeps working."""
    lead = worker.lead
    if not lead.crew or not any(t["name"] == name for t in lead.tools):
        reply(False, "Chat history is unavailable for this request." if name == team.RECALL else
              "No helper is available. " + team.unaided(lead.always))
    else:
        def respond(ok, text):
            if ok and name == team.TOOL and isinstance(args, dict) and args.get("final") is True:
                if _offer(worker, clock, ref, use):
                    return True
            return reply(ok, text)
        lead.crew.call(name, args, clock, worker, respond, ref, patience)


class NativeCodex(codex_rpc.Codex):
    prepared = None
    refresh_due = False

    def _refresh_rules(self, clock):
        w = self.worker
        if not w.early:
            self.refresh_due = False
        if not w.early and w.lead.rules != w.told_rules:
            # Keep the last confirmed revision on refusal, so a later send can try again.
            with suppress(Refused):
                self.call(clock, "thread/inject_items", {"threadId": w.remote, "items": [{"type": "message", "role": "developer",
                          "content": [{"type": "input_text", "text": w.lead.changed_rules(w.told_rules)}]}]})
                w.told_rules = w.lead.rules

    def _received(self, clock, turn=None, pending=None):
        msg = clock.receive(self.worker.pipe)
        if "method" in msg and "id" in msg:
            self.recoverable = False  # even a tool request before its item/started rules out a replay
            p = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            thread, own_turn, items = self.scope(p, turn, pending)
            here = own_turn and p.get("threadId") == thread and p.get("turnId") in (None, own_turn)
            if msg["method"] == "item/tool/call":
                def reply(ok, text, rid=msg["id"]):
                    self.worker.pipe.send({"id": rid, "result": {
                        "contentItems": [{"type": "inputText", "text": text}], "success": ok}})
                if here and thread != self.worker.remote:
                    reply(False, team.not_yours(self.worker.lead.always))
                elif here and p.get("namespace") in (None, SERVER) and (p.get("tool") in team.TOOLS or (
                        p.get("tool") == team.RECALL and p.get("turnId") == own_turn)):
                    _serve(self.worker, p["tool"], p.get("arguments", {}), clock, reply, p.get("callId"))
                else:
                    reply(False, "Unsupported tool")
                return {}
            if msg["method"] == "mcpServer/elicitation/request":
                self.worker.pipe.send(approvals.elicitation_reply(msg, self.worker, clock, here))
                return {}
            answer = approvals.codex_reply(msg, self.worker, own_turn, items, clock, thread)
            self.worker.pipe.send(answer if answer is not None else {
                "id": msg["id"], "error": {"code": -32601, "message": "Unsupported server request"}})
            return {}
        return msg

    def connect(self, clock, journal):
        w, st, lead = self.worker, self.worker.stage, self.worker.lead
        if self.prepared:
            (identity, cfg), self.prepared = self.prepared, None
            w.check_account(journal, identity)
            if w.initialized:
                return self._refresh_rules(clock)
        else:
            if not w.initialized:
                self.call(clock, "initialize", {"clientInfo": {"name": "nexus_desktop", "version": __version__},
                                                "capabilities": {"experimentalApi": True}})
                w.pipe.send({"method": "initialized", "params": {}})
            # Wait for account/read before opening a thread. Otherwise inject_items can freeze the
            # thread's skill list before Codex loads remote plugins, losing them for the whole chat.
            self.identify(clock, journal)
            if w.initialized:
                return self._refresh_rules(clock)
            cfg = self.call(clock, "config/read", {"includeLayers": False, "cwd": w.cwd})["config"]
            self.check_endpoint(cfg)
            if w.early:
                self.prepared = journal.accounts[w.name], cfg
                if not w.remote or lead.rules != w.told_rules:
                    return  # Creating a thread or injecting changed rules must wait for Send.
        overrides = {**codex_rpc.PLAIN_EFFORT, **({"model_reasoning_effort": st.effort} if st.effort else {})}
        opts = {"modelProvider": "openai", "cwd": w.cwd, "config": overrides}
        if st.model:
            opts["model"] = st.model
        self.start_rules = lead.rules
        opts["developerInstructions"] = "\n\n".join(filter(None, (TITLE, lead.rules)))
        chosen = CODEX_ACCESS[lead.access]
        opts.update(zip(("sandbox", "approvalPolicy", "approvalsReviewer"), chosen))
        if chosen[0] == "workspace-write":
            overrides["sandbox_workspace_write.network_access"] = False
        if codex_rpc.WINDOWS and not (cfg.get("windows") or {}).get("sandbox"):
            # Without a configured sandbox the Windows client falls back to read-only.
            overrides["windows.sandbox"] = "unelevated"
        previous, result = w.remote, None
        if previous:
            result = self.resume(clock, journal, opts)
        opening = result is None
        if opening:
            result = self.begin(clock, opts, lead.tools, later=lead.later)
            w.remote = None
        thread = result["thread"]
        w.bind(thread["id"])
        sandbox = result.get("sandbox") or {}
        if (thread.get("ephemeral") or codex_rpc.path_key(thread["cwd"]) != codex_rpc.path_key(w.cwd)
                or result["modelProvider"] != "openai"
                or sandbox.get("type") != _SANDBOX[chosen[0]] or result["approvalPolicy"] != chosen[1]
                or chosen[0] == "workspace-write" and sandbox.get("networkAccess") is not False):
            raise Interrupted("permission", "Codex 작업 폴더나 샌드박스가 선택한 권한과 다릅니다.")
        reviewer = result.get("approvalsReviewer") or "user"
        reviewed = reviewer in REVIEWERS
        if reviewer != "user" and not (reviewed and lead.access == "auto"):
            raise Interrupted("permission", "Codex가 직접 승인 대신 자동 승인으로 시작되어 중단했습니다. Codex의 권한 설정을 확인하세요.")
        if st.model and result["model"] != st.model:
            raise Interrupted("switched", "Codex 모델 또는 추론 강도가 승인한 계획과 다릅니다.")
        w.model = result["model"]
        self.effort = result.get("reasoningEffort", st.effort)
        w.can_write = sandbox["type"] != "readOnly"
        w.reviewed = reviewed
        if opening:
            if previous:
                w.replace_link(journal)
            w.has_tools = team.offered(lead.tools)
            w.untitled = True
            w.told_rules = lead.rules
        else:
            self._refresh_rules(clock)
        w.initialized = True

    def turn(self, prompt, clock, col):
        w = self.worker
        if self.refresh_due:  # a follow-up in this same run skips connect()
            self._refresh_rules(clock)
        model = w.stage.model or w.model
        if prompt == planner.COMPACT:
            # Unlike turn/start, thread/compact/start only takes a thread id.
            try:
                self.call(clock, "thread/settings/update",
                          {"threadId": w.remote, "model": model, "effort": w.stage.effort})
            except Refused:
                # An older server compacts with the last settings it accepted.
                model = w.stage.model = col.model = w.model
                w.stage.effort = self.effort
        w.model, self.effort = model, w.stage.effort
        super().turn(prompt, clock, col)
        end = clock.direct
        if end and end.stopped and end.thread == w.remote and not col.fatal and not self.children_busy():
            clock.check_cancel()
            # No tool reply on this path. Record the result as the helper's, with a stable receipt.
            note = (f"Nexus ended this turn after {end.job.stage.provider} finished the entire request "
                    f"({end.job.report_id}). The following answer is that helper's report. Do not repeat its work.")
            self.call(clock, "thread/inject_items", {"threadId": w.remote, "items": [
                {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": note}]},
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": end.job.reply_text}]}]})
            end.complete(col)


class LeadWorker(Worker):
    """A Worker whose restrictions come from the user's client, not from a Nexus role."""

    news = None  # rules given to Claude during this turn

    def __init__(self, stage, cwd, exe, link, lead, journal):
        self.lead = lead
        self.stage, self.cwd, self.exe = stage, cwd, exe
        self.key = key_for(stage.provider)
        self.launch = launch_key(lead, stage.provider)
        self.name = stage.provider
        self.full = lead.access == "full"
        self.interactive = True
        self.native_review = lead.access == "auto"
        self.open_tools = True
        self.initialized = self.started = self.bound = False
        self.can_write = lead.access != "read"
        self.reviewed = lead.access == "auto"
        self.asks_edits = self.name == "claude" and lead.access == "manual"
        self.remote = link.get("id")
        self.resumed = bool(self.remote)
        self.total, self.loose = link.get("total", {}), link.get("loose", {})
        self.model = link.get("model")
        self.has_tools = link.get("tools", True)
        self.told_rules = link.get("rules")  # missing in conversations from before 0.2.3
        self.rpc = None
        if self.name == "codex":
            argv = exe + ["app-server", "--stdio", "--forced-login-method", "chatgpt",
                          "-c", 'model_provider="openai"', "-c", f'chatgpt_base_url="{codex_rpc.BASE}/"']
            self.rpc = NativeCodex(self)
            self.rpc.deferred = link.get("deferred", False)
        else:
            argv = self._claude_arguments()
        self.pipe = Pipe(argv, cwd, self.name, journal=journal, write=False, main=True)

    def _claude_arguments(self):
        st, lead = self.stage, self.lead
        argv = self.exe + ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                           "--replay-user-messages", "--prompt-suggestions", "false",
                           "--include-partial-messages",
                           "--settings", json.dumps(providers.claude_settings())]
        argv += ["--permission-mode", CLAUDE_ACCESS[lead.access],
                 "--permission-prompts", "host", "--permission-prompt-tool", "stdio"]
        if lead.tools:
            argv += ["--mcp-config", json.dumps({"mcpServers": {SERVER: {"type": "sdk", "name": SERVER}}}),
                     "--allowedTools", ",".join(f"mcp__{SERVER}__{tool['name']}" for tool in lead.tools)]
        if lead.access == "read":
            argv += ["--disallowedTools", "ExitPlanMode"]
        argv += ["--append-system-prompt", "\n\n".join(filter(None, (TITLE, self.standing)))]
        if st.model:
            argv += ["--model", st.model]
        if st.effort:
            argv += ["--effort", st.effort]
        if self.remote:
            return argv + ["--resume", self.remote]
        self.told_rules = self.standing
        self.new_id = str(uuid.uuid4())
        return argv + ["--session-id", self.new_id]

    @property
    def standing(self):
        """What Claude always has to know, besides the title."""
        return "\n\n".join(filter(None, (READ_ONLY if self.lead.access == "read" else "", self.lead.rules)))

    def adopt(self, stage, lead):
        """Reuse a running client for a new turn. The launch digest already matched."""
        self.stage, self.lead = stage, lead
        self.started = self.bound = False

    def link(self, journal):
        # A Codex conversation keeps the tools it started with. Both have to be told about new rules.
        extra = {"tools": self.has_tools, "rules": self.told_rules} if self.name == "codex" else {"rules": self.told_rules}
        if self.name == "codex" and self.rpc.deferred:
            extra["deferred"] = True
        return {**super().link(journal), **extra}

    def follow(self, rows):
        return outbox.words(rows)

    # Claude only -----------------------------------------------------------
    def switch(self, stage, clock):
        """Before sending anything from the user, fall back to a resume if either change is uncertain."""
        model = stage.model != self.stage.model
        effort = stage.effort != self.stage.effort
        if (model and not stage.model) or (effort and not stage.effort):
            return False  # only a fresh start can reliably restore the client's default
        if model and not self._setting(clock, {"subtype": "set_model", "model": stage.model}):
            return False
        if stage.effort and (effort or model):
            return self._setting(clock, {"subtype": "apply_flag_settings", "settings": {"effortLevel": stage.effort}})
        return True

    def _setting(self, clock, request):
        rid = str(uuid.uuid4())
        try:
            self.pipe.send({"type": "control_request", "request_id": rid, "request": request})
            until = time.monotonic() + 3
            while time.monotonic() < until:
                event = clock.receive(self.pipe)
                if event.get("type") == "control_request":
                    answer = self.control(event, clock)
                    if answer:
                        self.pipe.send(answer)
                elif event.get("type") == "control_response":
                    reply = event.get("response")
                    if isinstance(reply, dict) and reply.get("request_id") == rid:
                        data = reply.get("response")
                        return reply.get("subtype") == "success" and (
                            "model" not in request or isinstance(data, dict) and data.get("model") == request["model"])
        except Interrupted:
            if self.pipe.proc.poll() is None:
                raise
        return False

    def open(self, clock):
        """Register the host tool before the first message, so the first turn can use it."""
        if self.name != "claude":
            return
        if not self.remote and not self.early:
            self.remote = self.new_id
            leftovers.note("claude", self.remote)
        if self.initialized:
            return
        try:
            self._initialize(clock)
        except Interrupted as exc:
            # Some starts end on stderr alone. Only the client, before the prompt, can refuse a resume.
            if self.resumed and (exc.detail.strip() == f"No conversation found with session ID: {self.remote}"
                                 or "--allow-account-switch" in exc.detail):
                raise CannotResume() from exc
            raise

    def _initialize(self, clock):
        self.listed = not self.lead.tools
        rid = str(uuid.uuid4())
        self.pipe.send({"type": "control_request", "request_id": rid, "request": {
            "subtype": "initialize", "hooks": {"UserPromptSubmit": [RULES],
                                               **({"PreToolUse": [EDITS, OURS]} if self.lead.tools else {}),
                                               **({"PostToolUse": [POST]} if any(t["name"] == team.TOOL for t in self.lead.tools) else {})},
            "sdkMcpServers": [SERVER] if self.lead.tools else []}})
        ready, limit = False, time.monotonic() + 45
        while not (ready and self.listed):
            if time.monotonic() > limit:
                if not ready:
                    raise Interrupted("unfinished", "Claude가 시작 확인에 응답하지 않았습니다.")
                break  # the conversation works without a helper
            ev = clock.receive(self.pipe)
            if (self.resumed and ev.get("type") == "result" and ev.get("is_error") is True
                    and ev.get("subtype") == "error_during_execution" and ev.get("session_id") == self.remote
                    and ev.get("num_turns") == 0 and not ev.get("duration_api_ms")):
                errors = ev.get("errors") or []
                missing = (ev.get("startup_failure_reason") == "resume_target_not_found"
                           and f"No conversation found with session ID: {self.remote}" in errors)
                if missing or any("--allow-account-switch" in str(error) for error in errors):
                    raise CannotResume()
            if ev.get("type") == "control_request":
                answer = self.control(ev, clock)
                if answer:
                    self.pipe.send(answer)
            elif ev.get("type") == "control_response" and (ev.get("response") or {}).get("request_id") == rid:
                if ev["response"].get("subtype") != "success":
                    raise Interrupted("unfinished", str(ev["response"].get("error") or ""))
                ready = True
        self.initialized = True

    def control(self, ev, clock):
        data = ev.get("request")
        if isinstance(data, dict) and data.get("subtype") == "hook_callback":
            if data.get("callback_id") in RULES["hookCallbackIds"]:
                return self._success(ev, self._news())
            if data.get("callback_id") in POST["hookCallbackIds"]:
                info, end = data.get("input") or {}, clock.direct
                if (end and isinstance(info, dict) and not end.stopped and not self.agents and not self.owed
                        and info.get("hook_event_name") == "PostToolUse" and info.get("tool_name") == POST["matcher"]
                        and info.get("session_id", self.remote) == end.thread == self.remote
                        and ev.get("session_id", self.remote) == self.remote and not info.get("agent_id")
                        and (info.get("tool_use_id") or data.get("tool_use_id")) == end.turn):
                    clock.fetch()
                    clock.check_cancel()
                    if (not clock.added and clock.crew.whole() and not clock.collector.denials
                            and not clock.collector.fatal):
                        end.stopped = True
                        return self._success(ev, {"continue": False, "stopReason": "The helper answered this request."})
                return self._success(ev, {})
            return self._success(ev, self._tool_check(data, ev))
        if (isinstance(data, dict) and data.get("subtype") == "can_use_tool"
                and data.get("tool_name") == f"mcp__{SERVER}__{team.RECALL}"
                and (not self.started or not self._ours(ev, data) or not team.recall_sender(self.remote, ev, data))):
            return self._success(ev, {"behavior": "deny", "message": "Chat history is unavailable for this request.",
                                      "toolUseID": data.get("tool_use_id")})
        if self._ours(ev, data):
            return self._success(ev, {"behavior": "allow", "updatedInput": data["input"], "toolUseID": data.get("tool_use_id")})
        if not isinstance(data, dict) or data.get("subtype") != "mcp_message":
            return approvals.claude_reply(ev, self, clock)
        msg = data.get("message") if isinstance(data.get("message"), dict) else {}
        out = {"jsonrpc": "2.0", "result": {}}
        if "id" in msg:
            out["id"] = msg["id"]
        method, params = msg.get("method"), msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if data.get("server_name") != SERVER or not self.lead.tools:
            out.pop("result")
            out["error"] = {"code": -32601, "message": "Unknown server"}
        elif method == "initialize":
            out["result"] = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                             "capabilities": {"tools": {}}, "serverInfo": {"name": SERVER, "version": __version__}}
        elif method == "tools/list":
            out["result"] = {"tools": list(self.lead.tools)}
            self.listed = True
        elif method == "tools/call" and params.get("name") in (*team.TOOLS, team.RECALL) and self.started:
            def reply(ok, text):
                out["result"] = {"content": [{"type": "text", "text": text}], "isError": not ok}
                self.pipe.send(self._success(ev, {"mcp_response": out}))
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
            if params["name"] == team.RECALL:
                if not team.recall_sender(self.remote, ev, data, msg, params, meta):
                    reply(False, "Only the main agent may read this chat's history.")
                    return None
                # A history result cannot acknowledge a helper report with the same wire number.
                use = meta.get("claudecode/toolUseId")
                if isinstance(use, str):
                    self.calls[use] = (team.RECALL, use)
            else:
                self.calls[meta.get("claudecode/toolUseId")] = ev.get("request_id")
            _serve(self, params["name"], params.get("arguments", {}), clock, reply, ev.get("request_id"),
                   meta.get("claudecode/toolUseId"))
            return None
        elif "id" in msg and method != "ping":
            out.pop("result")
            out["error"] = {"code": -32601, "message": "Unsupported request"}
        return self._success(ev, {"mcp_response": out})

    def _ours(self, ev, data):
        """In a read-only chat Claude asks before it calls our tools, although they were allowed at the start.

        That call changes nothing yet. Which roles may run is checked when it arrives, as in every other mode."""
        return (isinstance(data, dict) and data.get("subtype") == "can_use_tool" and isinstance(data.get("input"), dict)
                and data.get("tool_name") in [f"mcp__{SERVER}__{tool['name']}" for tool in self.lead.tools]
                and ev.get("session_id") in (None, self.remote) and not data.get("agent_id"))

    @staticmethod
    def _success(ev, body):
        return {"type": "control_response", "response": {
            "subtype": "success", "request_id": ev.get("request_id"), "response": body}}

    def withdrawn(self, ev):
        if self.lead.crew:
            self.lead.crew.drop(ev.get("request_id"))

    def _tool_check(self, data, envelope=None):
        """Refuse our tools to a subagent, and an edit of a file that a helper is changing. Anything else is not our decision."""
        event = data.get("input") if isinstance(data.get("input"), dict) else {}
        if event.get("tool_name") == f"mcp__{SERVER}__{team.RECALL}" and not team.recall_sender(self.remote, envelope, data, event):
            return self._deny("Only the main agent may read this chat's history.")
        if str(event.get("tool_name")).startswith(f"mcp__{SERVER}__"):
            # Only the subagent hears this. The turn and the main agent's own calls go on.
            return self._deny(team.not_yours(self.lead.always)) if event.get("agent_id") else {}
        args = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
        path = args.get("file_path") or args.get("notebook_path")
        job = self.lead.crew.holder(path) if self.lead.crew and isinstance(path, str) and path else None
        return self._deny(f"{job.title} was given this file and is not done yet. Work on something else, "
                          f"or call {team.COLLECT} first.") if job else {}

    def _news(self):
        """Claude saves the system prompt of a conversation and sends it again until it is compacted, whatever a later start says.

        A changed rule therefore goes along with the next message, where it also leaves the cached part as it is.
        What a conversation from before 0.4.3 was told is unknown, so it hears the current rules once."""
        if self.news is not None or self.standing == self.told_rules:
            return {}
        self.news, before = self.standing, self.told_rules
        access = READ_ONLY if self.lead.access == "read" else WRITABLE if before is None or READ_ONLY in before else ""
        self._unsure()  # until this turn has ended: one that is cut short may have heard them or not
        return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext":
                                       "\n\n".join(filter(None, (self.lead.changed_rules(before), access)))}}

    def _unsure(self):
        """It may go by the present rules or by those from before, so it is told once more, also if the user takes the change back."""
        before = self.told_rules
        if before is not None and not (before.startswith(MAYBE) and self.standing in before):
            self.told_rules = MAYBE + before.removeprefix(MAYBE) + "\n\n" + self.standing

    def turn(self, prompt, clock, col):
        self.news = None
        super().turn(prompt, clock, col)
        if self.news is not None and col.success and not col.fatal:
            self.told_rules = self.news

    def shortened(self):
        """From now on it goes by the system prompt of this start. Its summary may still repeat rules from before."""
        if self.name == "codex":
            # The summary can include the most recent assignment even when the
            # client restores its startup prompt. Preserve the last known revision.
            if self.told_rules is not None and self.told_rules != self.rpc.start_rules:
                self.told_rules = MAYBE + self.told_rules.removeprefix(MAYBE)
                self.rpc.refresh_due = True
            return
        if self.told_rules != self.standing:
            self._unsure()

    @staticmethod
    def _deny(reason):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}

    def observed(self, ev):
        """The client reported how it started this turn."""
        mode = ev.get("permissionMode")
        if self.lead.access != "full":
            check_claude(mode, CLAUDE_ACCESS[self.lead.access])
        if mode:
            self.can_write = mode != "plan"
            self.reviewed = mode == "auto"
            # Whoever chose to be asked is asked about a helper as well, whatever the client reports.
            self.asks_edits = self.lead.access == "manual" or mode in ("default", "manual")

    def stray(self, col):
        """A background task may end its own turn. Only the result for our message counts."""
        col.text, col.done, col.success = "", False, False
        return True
