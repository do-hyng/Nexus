"""Codex app-server over private stdio. Match every reply to its turn and thread."""
from __future__ import annotations

import re
import uuid

from . import __version__, approvals, inquiries, leftovers, outbox, planner, providers
from .process import WINDOWS
from .sessions import digest, path_key
from .transport import Clock, Interrupted, Refused

BASE = "https://chatgpt.com/backend-api"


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
    return [{"type": "text", "text": prompt}]


def _messages(event, col):
    """App-server reuses exec events with camelCase fields."""
    method = event.get("method", "")
    p = event.get("params") or {}
    col.steps.codex(method, p)
    if method == "item/agentMessage/delta":
        if p.get("itemId") != col.writing:
            col.writing, col._drafts = p.get("itemId"), ""
        col.draft(str(p.get("delta") or ""))
    elif method in ("item/started", "item/completed"):
        item = dict(p.get("item") or {})
        kind = item.get("type")
        item["type"] = {"agentMessage": "agent_message", "commandExecution": "command_execution",
                        "fileChange": "file_change", "webSearch": "web_search"}.get(kind, kind)
        item["exit_code"] = item.get("exitCode")
        item["aggregated_output"] = item.get("aggregatedOutput")
        col._codex({"type": method.replace("/", "."), "item": item})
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


class Child:
    """A subagent that Codex itself started. It works in a thread of its own, but its work belongs to the main turn."""
    def __init__(self, new):
        self.turn, self.pending, self.busy = None, {}, new
        self.worked, self.told = new, False  # in this turn, and whether Codex said what that used
        self.total = {}
        self.resumed = not new  # an older one has used tokens that were counted before
        self.counts = {}  # turn -> the total it added to. That starts again when Codex begins to count from zero
        self.current = set()  # child turns that belong to this main prompt
        self.late_files = set()  # an open file change can finish after either thread reports the child done
        self.notices = set()  # both halves of a parent item can announce the same end

    def parent_finished(self, params, item):
        if item.get("id"):
            notice = params.get("threadId"), params.get("turnId"), item["id"]
            if notice in self.notices:
                return
            self.notices.add(notice)
        self.finish()

    def finish(self):
        self.busy = False
        self.late_files.update((self.turn, key) for key, item in self.pending.items() if item.get("type") == "fileChange")
        self.pending.clear()

    def usage(self, params, col):
        turn = params.get("turnId") or self.turn
        if not isinstance(turn, str) or turn not in self.counts:
            return
        usage = params.get("tokenUsage") or {}
        total, last = _counts(usage.get("total") or {}), _counts(usage.get("last") or {})
        if not total:
            return  # it says nothing, so what is known stays
        if self.resumed:
            self.total.update({k: max(0, v - last.get(k, v)) for k, v in total.items()})
            self.resumed = False
        known = self.counts[turn]
        if turn == self.turn:
            # The first report may arrive after completion. A finished turn cannot then reset its count again.
            if (self.busy or not self.told) and any(v < known.get(k, 0) for k, v in total.items()):
                known = self.counts[turn] = self.total = {}
            self.told = True
        # Keep the cumulative baseline up to date, but never charge a new prompt for an earlier one's work.
        more = {k: max(0, v - known.get(k, 0)) for k, v in total.items()}
        known.update({k: known.get(k, 0) + v for k, v in more.items()})
        if turn in self.current:
            _add(col.usage, {**more, "own": providers.all_tokens("codex", more)})


class Codex:
    def __init__(self, worker):
        self.worker = worker
        self.counter = 0
        self.active_turn = None
        self.children = {}
        self.base = ""  # the empty conversation a hidden one hangs on

    def scope(self, params, turn, pending):
        """(thread, turn, open items) that a request belongs to: the main turn or one of its subagents."""
        child = self.children.get(params.get("threadId")) if isinstance(params, dict) else None
        if child:
            return params["threadId"], child.turn if child.busy else None, child.pending
        return self.worker.remote, turn, pending or {}

    def children_busy(self):
        return any(child.busy for child in self.children.values())

    def adopt(self, event):
        """Notice a subagent of a thread that is already known here."""
        p = event.get("params") or {}
        if p.get("threadId") != self.worker.remote and p.get("threadId") not in self.children:
            return
        item = p.get("item") if isinstance(p.get("item"), dict) else {}
        ident, kind = item.get("agentThreadId"), item.get("kind")
        if item.get("type") == "subAgentActivity" and isinstance(ident, str) and ident and ident != self.worker.remote:
            child = self.children.setdefault(ident, Child(kind == "started"))
            if kind in ("completed", "interrupted"):
                child.parent_finished(p, item)
        states = item.get("agentsStates")
        for ident, state in states.items() if isinstance(states, dict) else ():
            if ident in self.children and isinstance(state, dict) and state.get("status") in ENDED:
                self.children[ident].parent_finished(p, item)

    def child_event(self, event, col):
        """Count what a subagent changes and uses. What it says is meant for the main agent, not for the user."""
        p = event.get("params") or {}
        child, method = self.children[p["threadId"]], event.get("method")
        if method == "turn/started":
            turn = (p.get("turn") or {}).get("id")
            if not isinstance(turn, str) or not turn or turn in child.counts:
                return
            child.finish()
            child.counts[turn] = child.total
            child.current.add(turn)
            child.turn, child.busy, child.worked = turn, True, True
            child.told = False  # what it used before says nothing about this turn
        elif method in ("turn/completed", "thread/closed"):
            ended = (p.get("turn") or {}).get("id") or p.get("turnId")
            if isinstance(ended, str) and ended and ended not in child.counts:
                # A completion can arrive first. Its delayed start must never grant permission.
                child.counts[ended] = child.total
                if child.worked and not child.turn:
                    child.current.add(ended)
                    child.turn = ended
            if not ended or not child.turn or ended == child.turn:
                child.finish()
        elif method == "thread/status/changed":
            # A subagent that failed may never report the end of its turn.
            if p.get("turnId") in (None, child.turn) and (p.get("status") or {}).get("type") in ("idle", "systemError", "notLoaded"):
                child.finish()
        elif method == "thread/tokenUsage/updated":
            child.usage(p, col)
        elif method in ("item/started", "item/completed"):
            item = p.get("item") or {}
            turn, key = p.get("turnId"), item.get("id")
            if child.busy and child.turn and turn == child.turn:
                self.adopt(event)
                if not key or item.get("type") not in ("commandExecution", "fileChange"):
                    return
                if method == "item/started":
                    child.pending[key] = item
                else:
                    child.pending.pop(key, None)
            else:
                if method != "item/completed" or item.get("type") != "fileChange" or (turn, key) not in child.late_files:
                    return
                child.late_files.remove((turn, key))
            # A reused client ID must not close a different turn's visible step. Keep wire IDs for approvals.
            display = "child-" + digest(repr((p["threadId"], turn, key)))
            _messages({**event, "params": {**p, "item": {**item, "id": display}}}, col)

    def interrupt(self):
        if not self.active_turn:
            return
        self.counter += 1
        self.worker.pipe.interrupt({"method": "turn/interrupt", "id": self.counter,
                                    "params": {"threadId": self.worker.remote, "turnId": self.active_turn}},
                                   lambda event: event.get("id") == self.counter)

    def send(self, method, params):
        self.counter += 1
        self.worker.pipe.send({"method": method, "id": self.counter, "params": params})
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

    def begin(self, clock, opts, tools, brief=False):
        """A new conversation that the lists of Codex and ChatGPT leave out, or a plain one if this Codex can't.

        Codex hides a conversation that is attached to another one, so each gets an empty one to hang on.
        That one starts with the same settings, so the model reads what it would read in a plain conversation.
        """
        opts = {**opts, "ephemeral": False}
        own = {"dynamicTools": tools} if tools else {}
        try:
            base = self.call(clock, "thread/start", {**opts, **own, "historyMode": "paginated"})["thread"]["id"]
            leftovers.note("codex", base, brief=brief)
            # Codex saves a conversation once it has content.
            self.call(clock, "thread/inject_items", {"threadId": base, "items": [
                {"type": "message", "role": "developer", "content": [{"type": "input_text", "text": "Nexus"}]}]})
            opts.pop("ephemeral")
            result = self.call(clock, "thread/fork", {**opts, "threadId": base, "attachToSource": True, "excludeTurns": True})
        except Refused:
            base = ""
            result = self.call(clock, "thread/start", {**opts, "ephemeral": False, **own})
        leftovers.note("codex", result["thread"]["id"], base, brief=brief)
        self.base = base
        return result

    def discard(self):
        """Remove a helper's record while its client still runs. True when nothing of it is left."""
        clock = Clock(DISCARD, lambda text: None, lambda close: [])
        for ident in filter(None, (self.worker.remote, self.base)):  # with what its subagents saved
            self.call(clock, "thread/delete", {"threadId": ident})
        leftovers.done("codex", self.worker.remote)

    def resume(self, clock, journal, opts):
        """Continue the linked conversation, or None when the user archived it."""
        w = self.worker
        try:
            return self.call(clock, "thread/resume", {**opts, "threadId": w.remote, "excludeTurns": True})
        except Interrupted as exc:
            # An archive is a deliberate choice. Leave it untouched. Only a
            # refusal for this exact link before turn/start is safe to replace.
            key = re.escape(w.remote)
            if (w.started or journal.links.get(w.key, {}).get("id") != w.remote
                    or not re.fullmatch(rf"(?:session|thread) {key} is archived\.?"
                                        rf"(?: Run `codex unarchive {key}` to unarchive it first\.?)?",
                                        exc.detail.strip(), re.IGNORECASE)):
                raise
            clock.check_cancel()
            return None

    def replace(self, previous, incoming, journal):
        """Drop an archived link only after the server opened a genuinely new conversation."""
        w = self.worker
        if previous:
            if any(v["id"] == incoming for v in journal.links.values()):
                raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
            journal.links.pop(w.key)
            w.total = {}
        w.remote = None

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
        overrides = {"mcp_servers": {name: {"enabled": False} for name in cfg.get("mcp_servers") or {}}}
        if st.effort:
            overrides["model_reasoning_effort"] = st.effort
        policy = "on-request" if w.interactive else "never"
        sandbox_mode = "danger-full-access" if w.full else "workspace-write" if st.write else "read-only"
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
        if result is None:
            # A helper's conversation ends with the turn it helped in. Codex has to save it all the same: it finds no
            # record to start a subagent from otherwise. It is hidden and removed again, see ``discard``.
            result = (self.begin(clock, opts, (), brief=True) if w.brief else
                      self.call(clock, "thread/start", {**opts, "ephemeral": False}))
            self.replace(previous, result["thread"]["id"], journal)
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
        if previous and previous != w.remote:
            clock.progress("보관된 Codex 대화는 그대로 두고 새 세션에서 이어갑니다.")
        w.initialized = True

    def turn(self, prompt, clock, col):
        try:
            self._turn(prompt, clock, col)
        finally:
            if any(child.worked and (child.busy or not child.told) for child in self.children.values()):
                col.usage["unmeasured"] = 1  # also when the user stopped it before Codex could say

    def _turn(self, prompt, clock, col):
        w = self.worker
        # Codex shows each message with this number once it has put it into its conversation.
        first = str(uuid.uuid4())
        params = {"threadId": w.remote, "input": _inputs(prompt), "model": w.model, "clientUserMessageId": first}
        if w.stage.effort:
            params["effort"] = w.stage.effort
        w.started = True
        self.active_turn = None
        for child in self.children.values():
            child.finish()
            child.turn = None
            child.current.clear()
            child.late_files.clear()
            child.notices.clear()
            child.worked = child.told = False
        request = self.send("turn/start", params)
        turn = None
        pending = {}
        awaiting = {}
        ended = False
        col.check_model(w.model)
        # Subagents of Codex may outlast its answer. Their files and approvals still belong to this turn.
        while not ended or awaiting or self.children_busy():
            if turn and not ended and not col.fatal:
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
                    _rpc_error(ev["error"])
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
            elif item.get("type") == "dynamicToolCall" and item.get("contentItems") is not None:
                said = "\n".join(str(part.get("text") or "") for part in item["contentItems"])
                clock.ended(item.get("id"), None if item.get("success") is True and said else said)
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
                _add(col.usage, w.delta(_counts((p.get("tokenUsage") or {}).get("total") or {})))
            elif ev.get("method") == "turn/completed":
                finished = p["turn"]
                if not turn or finished["id"] != turn:
                    continue
                ended = col.done = True
                self.active_turn = None
                col.success = finished["status"] == "completed" and not finished.get("error")
                if not col.success:
                    col.error = str((finished.get("error") or {}).get("message") or finished["status"])
                    break
            else:
                _messages(ev, col)
            if col.fatal:
                break
