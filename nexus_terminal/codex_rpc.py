"""Codex app-server over private stdio. Match every reply to its turn and thread."""
from __future__ import annotations

import re
import uuid
from collections import deque

from . import __version__, approvals, images, inquiries, leftovers, outbox, planner, providers, team
from .codex_children import Child, ChildFact, tag
from .process import WINDOWS
from .sessions import digest, path_key
from .transport import CannotResume, Clock, Interrupted, Refused, prompt_queued

BASE = "https://chatgpt.com/backend-api"
SERVER = "nexus"  # what the AIs know our tools by
# In a conversation that hangs on another one, Codex repeats the effort after the first message, after every resume and after
# each change. A small model then answers at once and only claims the work. This goes into the settings of the conversation:
# a Codex that doesn't know the name ignores it there, but wouldn't start with it on the command line.
PLAIN_EFFORT = {"features.reasoning_effort_override": False}


def offer(tools, later=False) -> dict:
    """The tools a new conversation gets. ``later``: its model opens them when it needs them.

    Codex puts the definitions of its tools in front of everything else. With ours among them, nothing that other
    conversations begin with fits any more, and the first call pays the full price for all of it. A namespace is only
    named, further back."""
    rows = [{"type": "function", **tool, **({"deferLoading": True} if later else {})} for tool in tools]
    if rows and later:
        rows = [{"type": "namespace", "name": SERVER, "description": team.summary(tools), "tools": rows}]
    return {"dynamicTools": rows} if rows else {}


def arguments(exe, stage, interactive=False, full=False):
    policy = "on-request" if interactive and approvals.can_prompt(stage) and not full else "never"
    sandbox = "danger-full-access" if planner.uses_full(stage, full) else "read-only"
    flags = ['model_provider="openai"', 'chatgpt_base_url="https://chatgpt.com/backend-api/"',
             f'approval_policy="{policy}"', f'sandbox_mode="{sandbox}"', 'sandbox_workspace_write.network_access=false',
             'web_search="live"' if stage.web else 'web_search="disabled"', 'mcp_servers={}',
             'features.apps=false', 'features.plugins=false', 'features.hooks=false', 'features.memories=false',
             'features.skill_mcp_dependency_install=false']
    if WINDOWS:
        flags.append('windows.sandbox="unelevated"')
    return exe + ["app-server", "--stdio", "--forced-login-method", "chatgpt"] + [
        arg for flag in flags for arg in ("-c", flag)]


def _rpc_error(error):
    text = str((error or {}).get("message") or "app-server 오류")
    raise Refused(providers.classify_error(text), text)


def _inputs(prompt):
    """Codex reads the pictures itself and labels them [Image #1] and so on, in this order."""
    words, files = images.split(prompt, counted=True)
    return [*({"type": "localImage", "path": path} for path in files.values()), {"type": "text", "text": words}]


def _messages(event, col, *, child=False):
    """App-server reuses exec events with camelCase fields."""
    method = event.get("method", "")
    p = event.get("params") or {}
    col.steps.codex(method, p)
    if method == "item/agentMessage/delta":
        if p.get("itemId") != col.writing:
            col.discard_draft()
            col.writing = p.get("itemId")
        col.draft(str(p.get("delta") or ""))
    elif method in ("item/started", "item/completed"):
        item = dict(p.get("item") or {})
        kind = item.get("type")
        item["type"] = {"agentMessage": "agent_message", "commandExecution": "command_execution",
                        "fileChange": "file_change", "webSearch": "web_search"}.get(kind, kind)
        item["exit_code"] = item.get("exitCode")
        item["aggregated_output"] = item.get("aggregatedOutput")
        col._codex({"type": method.replace("/", "."), "item": item}, child=child)
    elif method == "error":
        col._codex({"type": "error", "message": (p.get("error") or {}).get("message")})
    elif method == "model/rerouted":
        raise Interrupted("switched", "Codex가 모델 전환을 알렸습니다.")


def _add(usage, more):
    for key, value in more.items():
        usage[key] = usage.get(key, 0) + value


def _counts(total):
    return {label: total[k] for k, label in (("inputTokens", "input"), ("outputTokens", "output"),
                                             ("cachedInputTokens", "cached"))
            if type(total.get(k)) is int and total[k] >= 0}


ENDED = ("interrupted", "completed", "errored", "shutdown", "notFound")


DISCARD = 5  # seconds


class Codex:
    def __init__(self, worker):
        self.worker = worker
        self.counter = 0
        self.active_turn = None
        self.children = {}
        self.child_main = 0
        self.child_facts = deque(maxlen=256)
        self.base = ""  # the empty conversation a hidden one hangs on
        self.deferred = False
        self.recoverable = False

    def _fact(self, kind, thread, turn, item=None):
        """Keep only structural facts in arrival order. Each rule consumes the new fact immediately."""
        number = self.child_facts[-1].sequence + 1 if self.child_facts else 1
        fact = ChildFact(number, self.child_main, kind, tag(thread), tag(turn), tag(item))
        self.child_facts.append(fact)
        return fact

    def scope(self, params, turn, pending):
        """(thread, turn, open items) for this request. A late file result never restores permission."""
        child = self.children.get(params.get("threadId")) if isinstance(params, dict) else None
        if child:
            thread = params["threadId"]
            fact = self._fact("request", thread, params.get("turnId", child.turn), params.get("itemId"))
            if child.active(fact):
                return thread, child.turn, child.pending
            return thread, None, {}
        return self.worker.remote, turn, pending or {}

    def children_busy(self):
        return any(child.busy for child in self.children.values())

    def adopt(self, event):
        """Notice a subagent of a thread that is already known here."""
        p = event.get("params") or {}
        if p.get("threadId") != self.worker.remote and p.get("threadId") not in self.children:
            return
        item = p.get("item") if isinstance(p.get("item"), dict) else {}
        notice = (p.get("threadId"), p.get("turnId"), item["id"]) if item.get("id") else None
        ident, kind = item.get("agentThreadId"), item.get("kind")
        if item.get("type") == "subAgentActivity" and isinstance(ident, str) and ident and ident != self.worker.remote:
            if ident not in self.children:
                fact = self._fact("spawn" if kind == "started" else "observe", ident, None, notice)
                self.children[ident] = Child(fact.kind == "spawn")
            if kind in ("completed", "interrupted"):
                child = self.children[ident]
                child.lifecycle(self._fact("parent-end", ident, child.turn, notice), child.turn, completed=kind == "completed")
        states = item.get("agentsStates")
        for ident, state in states.items() if isinstance(states, dict) else ():
            if ident in self.children and isinstance(state, dict) and state.get("status") in ENDED:
                child = self.children[ident]
                child.lifecycle(self._fact("parent-end", ident, child.turn, notice), child.turn,
                                completed=state.get("status") == "completed")

    def child_event(self, event, col):
        """Child messages stay private. Only lifecycle, activity and usage affect the main answer."""
        p = event.get("params") or {}
        thread, method = p["threadId"], event.get("method")
        child = self.children[thread]
        turn = p.get("turnId")
        if method == "turn/started":
            turn = (p.get("turn") or {}).get("id")
            if isinstance(turn, str) and turn:
                child.lifecycle(self._fact("turn-start", thread, turn), turn)
        elif method in ("turn/completed", "thread/closed"):
            result = p.get("turn") or {}
            turn = result.get("id") or turn
            completed = result["status"] == "completed" and not result.get("error") if "status" in result else None
            child.lifecycle(self._fact("turn-end", thread, turn), turn, completed=completed)
        elif method == "thread/status/changed":
            # A subagent that failed may never report the end of its turn.
            status = (p.get("status") or {}).get("type")
            if status in ("active", "idle", "systemError", "notLoaded"):
                child.lifecycle(self._fact(status, thread, turn), turn)
        elif method == "thread/tokenUsage/updated":
            usage = p.get("tokenUsage") or {}
            fact = self._fact("usage", thread, turn or child.turn)
            more = child.usage(fact, _counts(usage.get("total") or {}), _counts(usage.get("last") or {}))
            if more:
                _add(col.usage, {**more, "own": providers.all_tokens("codex", more)})
                col.tokens(child=True)
        elif method in ("item/started", "item/completed"):
            item = p.get("item") or {}
            if child.busy and child.turn and turn == child.turn:
                self.adopt(event)
            key = item.get("id")
            kind = {"commandExecution": "command", "fileChange": "file"}.get(item.get("type"))
            if not kind or not key:
                return
            fact = self._fact(kind + ("-start" if method == "item/started" else "-end"), thread, turn, key)
            if child.item(fact, item):
                # Steps use a scoped ID. Keep wire IDs for approvals.
                display = "child-" + digest(repr((thread, turn, key)))
                _messages({**event, "params": {**p, "item": {**item, "id": display}}}, col, child=True)

    def interrupt(self):
        if not self.active_turn:
            return
        self.counter += 1
        self.worker.pipe.interrupt({"method": "turn/interrupt", "id": self.counter,
                                    "params": {"threadId": self.worker.remote, "turnId": self.active_turn}},
                                   lambda event: event.get("id") == self.counter)

    def send(self, method, params):
        self.counter += 1
        sent = self.worker.pipe.send({"method": method, "id": self.counter, "params": params})
        if method in ("turn/start", "thread/compact/start"):
            prompt_queued(self.worker, sent)
        return self.counter

    def _received(self, clock, turn=None, pending=None):
        msg = clock.receive(self.worker.pipe)
        if "method" in msg and "id" in msg:
            thread, turn, items = self.scope(msg.get("params"), turn, pending)
            answer = approvals.codex_reply(msg, self.worker, turn, items, clock, thread)
            if answer is not None:
                self.worker.pipe.send(answer)
                return {}
            # No account refresh, arbitrary tool or permission grant from the terminal.
            self.worker.pipe.send({"id": msg["id"], "error": {"code": -32601,
                                   "message": "Unsupported server request"}})
            if "Approval" in msg["method"] or "request" in msg["method"]:
                raise Interrupted("permission", "공식 CLI에서 승인이 필요한 작업입니다.")
            return {}
        return msg

    def call(self, clock, method, params):
        request = self.send(method, params)
        while True:
            msg = self._received(clock)
            if msg.get("id") == request:
                if "error" in msg:
                    _rpc_error(msg["error"])
                return msg["result"]

    def identify(self, clock, journal):
        account = self.call(clock, "account/read", {"refreshToken": False})
        info = account.get("account") or {}
        user = account.get("userId") or info.get("email")
        if not user or info.get("type") != "chatgpt":
            raise Interrupted("auth", "ChatGPT 구독 계정을 확인할 수 없습니다.")
        self.worker.check_account(journal, digest(str(user) + "\0" + str(info.get("workspaceName") or "")))

    @staticmethod
    def check_endpoint(cfg):
        if (cfg.get("model_provider") != "openai" or cfg.get("openai_base_url")
                or (cfg.get("chatgpt_base_url") or "").rstrip("/") != BASE
                or "openai" in (cfg.get("model_providers") or {})):
            raise Interrupted("permission", "Codex 서비스 주소 또는 검색 설정이 일치하지 않습니다.")

    def begin(self, clock, opts, tools, brief=False, later=False):
        """A new conversation that the lists of Codex and ChatGPT leave out, or a plain one if this Codex can't.

        Codex hides a conversation that is attached to another one, so each gets an empty one to hang on.
        That one starts with the same settings, so the model reads what it would read in a plain conversation.
        """
        opts = {**opts, "ephemeral": False}
        try:
            hidden = {**opts, "historyMode": "paginated"}
            try:
                base = self.call(clock, "thread/start", {**hidden, **offer(tools, later)})["thread"]["id"]
            except Refused:
                if not later:
                    raise
                later = False
                base = self.call(clock, "thread/start", {**hidden, **offer(tools)})["thread"]["id"]
            leftovers.note("codex", base, brief=brief)
            # Codex saves a conversation once it has content.
            self.call(clock, "thread/inject_items", {"threadId": base, "items": [
                {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Nexus"}]}]})
            opts.pop("ephemeral")
            result = self.call(clock, "thread/fork", {**opts, "threadId": base, "attachToSource": True, "excludeTurns": True})
        except Refused:
            base = ""
            result = self.call(clock, "thread/start", {**opts, "ephemeral": False, **offer(tools)})
        leftovers.note("codex", result["thread"]["id"], base, brief=brief)
        self.base = base
        self.deferred = bool(base and later and tools)
        return result

    def discard(self):
        """Remove a helper's record while its client still runs. True when nothing of it is left."""
        clock = Clock(DISCARD, lambda text: None, lambda close: [])
        for ident in filter(None, (self.worker.remote, self.base)):  # with what its subagents saved
            self.call(clock, "thread/delete", {"threadId": ident})
        leftovers.done("codex", self.worker.remote)

    def resume(self, clock, journal, opts):
        """Only an explicit refusal of this exact conversation permits a fresh start."""
        w = self.worker
        try:
            return self.call(clock, "thread/resume", {**opts, "threadId": w.remote, "excludeTurns": True})
        except Refused as exc:
            key = re.escape(w.remote)
            archived = re.fullmatch(rf"(?:session|thread) {key} is archived\.?"
                                    rf"(?: Run `codex unarchive {key}` to unarchive it first\.?)?",
                                    exc.detail.strip(), re.IGNORECASE)
            if (w.started or journal.links.get(w.key, {}).get("id") != w.remote
                    or not (archived or exc.detail.strip() == f"no rollout found for thread id {w.remote}")):
                raise
            clock.check_cancel()
            if w.kept is not None:
                raise CannotResume()
            if archived:
                clock.progress("보관된 Codex 대화는 그대로 두고 새 세션에서 이어갑니다.")
            return None

    def connect(self, clock, journal):
        w, st = self.worker, self.worker.stage
        if not w.initialized:
            self.call(clock, "initialize", {"clientInfo": {"name": "nexus_terminal", "version": __version__},
                                            **({"capabilities": {"experimentalApi": True}} if w.brief else {})})
            w.pipe.send({"method": "initialized", "params": {}})
        self.identify(clock, journal)
        if w.initialized:
            return
        cfg = self.call(clock, "config/read", {"includeLayers": False, "cwd": w.cwd})["config"]
        self.check_endpoint(cfg)
        if cfg.get("web_search") != ("live" if st.web else "disabled"):
            raise Interrupted("permission", "Codex 서비스 주소 또는 검색 설정이 일치하지 않습니다.")
        # Empty maps from -c can merge with existing entries. Disable each known server.
        overrides = {**PLAIN_EFFORT, "mcp_servers": {name: {"enabled": False} for name in cfg.get("mcp_servers") or {}}}
        if st.effort:
            overrides["model_reasoning_effort"] = st.effort
        policy = "on-request" if w.interactive else "never"
        sandbox_mode = "danger-full-access" if w.full else "workspace-write" if st.write else "read-only"
        if sandbox_mode == "workspace-write":
            overrides["sandbox_workspace_write.network_access"] = False
        opts = {"modelProvider": "openai", "approvalPolicy": policy, "cwd": w.cwd,
                "sandbox": sandbox_mode, "config": overrides}
        # Keep on-request and the sandbox. Let the app server review eligible
        # actions; requests it forwards to the host still require a decision.
        reviewer = "auto_review" if w.native_review else "user"
        opts["approvalsReviewer"] = reviewer
        if st.model:
            opts["model"] = st.model
        previous, result = w.remote, None
        if previous:
            result = self.resume(clock, journal, opts)
        opening = result is None
        if opening:
            # A helper's conversation ends with the turn it helped in. Codex has to save it all the same: it finds no
            # record to start a subagent from otherwise. It is hidden and removed again, see ``discard``.
            result = (self.begin(clock, opts, (), brief=True) if w.brief else
                      self.call(clock, "thread/start", {**opts, "ephemeral": False}))
            w.remote = None
        thread = result["thread"]
        w.bind(thread["id"])
        # Older servers predate reviewer selection. An account may also
        # downgrade automatic review to the normal user approval path.
        actual = result.get("approvalsReviewer", "user")
        if actual != "user" and not (w.native_review and actual in ("auto_review", "guardian_subagent")):
            raise Interrupted("permission", "Codex 권한 검토 설정이 일치하지 않습니다.")
        sandbox = result.get("sandbox") or {}
        if (thread.get("ephemeral") or path_key(thread["cwd"]) != path_key(w.cwd)
                or result["modelProvider"] != "openai" or result["approvalPolicy"] != policy
                or sandbox.get("type") != ("dangerFullAccess" if w.full else "workspaceWrite" if st.write else "readOnly")
                or not w.full and sandbox.get("networkAccess") is not False):
            raise Interrupted("permission", "Codex 작업 폴더나 샌드박스가 승인한 계획과 다릅니다.")
        if (st.model and result["model"] != st.model) or (
                st.effort and result.get("reasoningEffort") != st.effort):
            raise Interrupted("switched", "Codex 모델 또는 추론 강도가 승인한 계획과 다릅니다.")
        w.model = result["model"]
        if previous and opening:
            w.replace_link(journal)
        w.initialized = True

    def turn(self, prompt, clock, col):
        try:
            self._turn(prompt, clock, col)
        finally:
            for ident, child in self.children.items():
                if child.worked:
                    col.agent(ident, child.completed)
                    if child.busy or not child.told:
                        col.usage["unmeasured"] = 1  # also when the user stopped it before Codex could say

    def _check_history(self, error):
        # Only the server's final refusal counts, never a transient error or text in an answer.
        message = str(error.get("message") or "").strip()
        if self.recoverable and (error.get("code") == "invalid_encrypted_content" or message == "invalid_encrypted_content"
                                 or re.search(r'"code"\s*:\s*"invalid_encrypted_content"', message)):
            raise CannotResume()

    def _turn(self, prompt, clock, col):
        w = self.worker
        # Codex shows each message with this number once it has put it into its conversation.
        first = str(uuid.uuid4())
        params = {"threadId": w.remote, "input": _inputs(prompt), "model": w.model, "clientUserMessageId": first}
        if w.stage.effort:
            params["effort"] = w.stage.effort
        self.active_turn = None
        self.child_main += 1  # stays the same while subagents finish after the main answer
        self.child_facts.clear()
        for child in self.children.values():
            child.begin_main()
        compact = prompt == planner.COMPACT  # as text the model would only read the word
        request = self.send("thread/compact/start", {"threadId": w.remote}) if compact else self.send("turn/start", params)
        turn = None
        pending = {}
        awaiting = {}
        streams = {}
        ended = False
        col.check_model(w.model)
        # Subagents of Codex may outlast its answer. Their files and approvals still belong to this turn.
        while not ended or awaiting or self.children_busy():
            if turn and not ended and not col.fatal and not compact:
                additions = clock.additions()
                if additions:
                    number = str(uuid.uuid4())
                    steer = self.send("turn/steer", {"threadId": w.remote, "expectedTurnId": turn, "clientUserMessageId": number,
                                                      "input": _inputs(w.follow(additions))})
                    awaiting[steer] = number, additions
                    clock.replied[number] = additions  # accepted is not read
            ev = self._received(clock, turn if not ended else None, pending)
            if not ev:
                continue
            mid = ev.get("id")
            if mid == request:
                if "error" in ev:
                    self._check_history(ev["error"])
                    _rpc_error(ev["error"])
                if compact:
                    w.bound = True  # the number of the turn follows
                    continue
                incoming = ev["result"]["turn"]["id"]
                if turn and turn != incoming:
                    raise Interrupted("session", "Codex 작업 번호가 변경됐습니다.")
                self.active_turn = turn = incoming
                continue
            if mid in awaiting:
                number, batch = awaiting.pop(mid)
                if "error" in ev:
                    # Only a definitive rejection permits sending as a subsequent turn.
                    if re.search(r"no active turn|turn (?:is )?(?:already )?(?:finished|completed)",
                                 str(ev["error"].get("message", "")), re.I):
                        clock.replied.pop(number, None)
                        for row in batch:
                            row["state"] = outbox.WAITING
                        continue
                    _rpc_error(ev["error"])
                if ev["result"]["turnId"] != turn:
                    raise Interrupted("session", "Codex 추가 요청의 대상이 달라졌습니다.")
                clock.progress(f"Codex가 현재 작업 중 추가 요청 {len(batch)}건을 접수했습니다.")
                continue
            p = ev.get("params") or {}
            child = p.get("threadId") in self.children
            if not child and p.get("threadId") not in (None, w.remote):
                continue
            item = p.get("item") if isinstance(p.get("item"), dict) else {}
            # The number says what each of these is about, also when that turn is over. It counts in its own thread only.
            if ev.get("method") == "serverRequest/resolved":
                clock.arrived(("request", p.get("threadId") or w.remote, p.get("requestId")))
            elif child:
                pass
            elif item.get("type") == "userMessage" and item.get("clientId") in clock.replied:
                clock.arrived(item["clientId"])
            elif item.get("type") == "dynamicToolCall" and item.get("tool") != team.RECALL and item.get("contentItems") is not None:
                said = "\n".join(str(part.get("text") or "") for part in item["contentItems"])
                clock.ended(item.get("id"), None if item.get("success") is True and said else said)
            if child or (ev.get("method", "").startswith("item/") and item.get("type") != "userMessage"):
                self.recoverable = False
            if child:
                self.child_event(ev, col)
                continue
            if ev.get("method") == "turn/started":
                incoming = p["turn"]["id"]
                if turn and turn != incoming:
                    raise Interrupted("session", "다른 Codex 작업이 시작됐습니다.")
                self.active_turn = turn = incoming
            if p.get("turnId") and turn and p["turnId"] != turn:
                continue
            if ev.get("method") in ("item/started", "item/completed") and p.get("turnId") == turn:
                self.adopt(ev)
                if (ev["method"] == "item/completed" and item.get("type") == "contextCompaction"
                        and (w.stage.kind in ("code", "docs") or hasattr(self, "start_rules"))):
                    col.window = None
                    w.shortened()
                if (ev["method"] == "item/completed" and item.get("type") in ("agentMessage", "reasoning")
                        and isinstance(item.get("id"), str)):
                    streams[item["id"]] = None
                if item.get("type") == "userMessage":
                    # An older Codex gives no numbers. The first message of a turn is its request all the same, and what
                    # was added later then goes out once more with a note.
                    w.bound = w.bound or item.get("clientId") in (first, None)
                if item.get("id") and item.get("type") in ("commandExecution", "fileChange"):
                    if ev["method"] == "item/started":
                        pending[item["id"]] = item
                    else:
                        pending.pop(item["id"], None)
                if item.get("questions") and ev["method"] == "item/completed" and inquiries.codex_message(item, clock):
                    continue
            if ev.get("method") == "thread/tokenUsage/updated":
                # Kept as it arrives. A stopped turn has used its tokens as well.
                usage = p.get("tokenUsage") or {}
                last = usage.get("last")
                if p.get("threadId") == w.remote and turn and p.get("turnId") == turn and isinstance(last, dict):
                    col.context_size(usage.get("modelContextWindow"), last.get("totalTokens"))
                _add(col.usage, w.delta(_counts(usage.get("total") or {})))
                col.tokens()
            elif ev.get("method") == "turn/completed":
                finished = p["turn"]
                if not turn or finished["id"] != turn:
                    continue
                ended = col.done = True
                self.active_turn = None
                col.success = finished["status"] == "completed" and not finished.get("error")
                end = clock.direct if finished["status"] == "interrupted" else None
                if (end and finished["status"] == "interrupted" and not finished.get("error")
                        and end.turn == turn and p.get("threadId") == end.thread == w.remote):
                    end.stopped = True
                    continue
                if not col.success:
                    error = finished.get("error") or {}
                    if all(it.get("type") == "userMessage" for it in finished.get("items") or ()):
                        self._check_history(error)
                    col.error = str(error.get("message") or finished["status"])
                    if error.get("codexErrorInfo") == "usageLimitExceeded":  # its words may only name credits or a spend cap
                        col.kind = "quota"
                    break
            else:
                method = ev.get("method")
                if not ended and turn and p.get("turnId") == turn and method in (
                        "item/agentMessage/delta", "item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
                    # Prefer the first stream for each item. A summary and reasoning
                    # text can describe the same work. Never retain raw reasoning.
                    ident, delta = p.get("itemId"), p.get("delta")
                    if (isinstance(ident, str) and isinstance(delta, str) and delta
                            and streams.setdefault(ident, method) == method):
                        col.output_chunk(delta)
                _messages(ev, col)
            if col.fatal:
                break
