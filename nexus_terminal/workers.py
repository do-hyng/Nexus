"""One owned worker per service. Never guess a remote session or replay a failed turn."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time
import uuid

from . import agy_acp, approvals, codex_rpc, compatibility, images, leftovers, outbox, planner, process, providers, team
from .bridge import Bridge
from .config import ConfigError
from .sessions import Journal, Superseded, digest, valid_id
from .textutil import one_line, redact
from .transport import CannotResume, Clock, Interrupted, Pipe, prompt_queued


# Seconds Claude may take to go on after a subagent in the background is done, and after it answered for each of them.
WAKING, SETTLED = 5, 1


def _codex_login():
    """A running app-server keeps its original login. Check only whether the file changed."""
    try:
        home = os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        info = (Path(home) / "auth.json").stat()
        return info.st_mtime_ns, info.st_size, info.st_ino
    except (OSError, RuntimeError):
        return None


def _can_ask(stage):
    # A read-only chat with Antigravity needs the same interface, because only there it takes tools.
    return approvals.can_prompt(stage) or stage.provider == "agy" and stage.kind == "chat"


def key_for(stage, full=False, native=False):
    if stage.provider == "agy" and stage.kind == "chat":
        # One conversation, as ``lead.key_for`` has it for the other AIs. Before 0.4.3 each model and permission
        # had its own, in a folder shared with other chats. Such a chat goes on once in a new conversation, with a summary.
        return digest(json.dumps(["main", "agy"]))
    # Isolate both role and execution rights, including on a single service.
    spec = [stage.provider, stage.kind, stage.model, stage.effort, stage.write, stage.web]
    if planner.uses_full(stage, full):
        spec.append("full-access")
    elif native and stage.write:
        spec.append("native-review")
    if stage.provider == "agy" and "full-access" not in spec and _can_ask(stage):
        spec.append("own-folder")  # conversations from before 0.2.0 live in the user's client folder
    return digest(json.dumps(spec))


def _sum(usage, added):
    for key, value in added.items():
        usage[key] = 1 if key == "unmeasured" else usage.get(key, 0) + value


class _ClaudeTokens:
    """Claude repeats one message's counters in stream events and several assistant blocks.

    Show their running sum until the definitive result (including subagents) replaces it.
    These provisional counts never enter the saved totals or the next session's baseline.
    """
    def __init__(self):
        self.stream = None
        self.counts = {}
        self.total = {}

    def observe(self, ev, settled, col):
        if ev.get("isReplay") or ev.get("isSidechain") or ev.get("error") or ev.get("parent_tool_use_id"):
            return
        if ev.get("type") == "assistant":
            message = ev.get("message")
            if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
                return
            key = message.get("id") or self.stream or ""
        else:
            part = ev.get("event")
            if not isinstance(part, dict):
                return
            if part.get("type") == "message_start" and isinstance(part.get("message"), dict):
                message = part["message"]
                key = self.stream = message.get("id")
            elif part.get("type") == "message_stop":
                self.stream = None
                return
            elif part.get("type") == "content_block_delta":
                # Some streams start directly with a block. Never count its assistant echo again.
                delta = part.get("delta")
                if isinstance(delta, dict):
                    for kind, field in (("thinking_delta", "thinking"), ("text_delta", "text"),
                                        ("input_json_delta", "partial_json")):
                        if delta.get("type") == kind and isinstance(piece := delta.get(field), str) and piece:
                            col.output_chunk(piece)
                            break
                return
            elif part.get("type") == "message_delta":
                key, message = self.stream, part
            else:
                return
        if not isinstance(key, str):
            return
        counts = self.counts.setdefault(key, {})
        changed = False
        for name, count in providers.token_counts("claude", message).items():
            if count > counts.get(name, -1):
                self.total[name] = self.total.get(name, 0) + count - counts.get(name, 0)
                counts[name] = count
                changed = True
        if changed:
            snapshot = settled.copy()
            _sum(snapshot, self.total)
            col.tokens(snapshot)


def _host_approval(stage, interactive, full):
    if full:
        # Claude can request explicit approval even in bypassPermissions. Antigravity as the main AI needs its
        # interface for helpers. Leave other full-access protocols and read-only stages unchanged.
        return bool(interactive and (stage.provider == "claude" or stage.provider == "agy" and stage.kind == "chat")
                    and planner.uses_full(stage, full))
    return bool(interactive and _can_ask(stage))


# From the least to the most a Claude Code mode allows without asking.
CLAUDE_RANK = {"plan": 0, "dontAsk": 0, "default": 1, "manual": 1, "acceptEdits": 2, "auto": 3}
INHERITED_FULL = "Claude Code가 선택한 권한보다 넓은 권한으로 시작되어 중단했습니다. Claude Code의 권한 설정을 확인하세요."


def check_claude(mode, chosen):
    """A client that starts with more than it was given is stopped before its first tool."""
    if mode and CLAUDE_RANK.get(mode, 9) > CLAUDE_RANK[chosen]:
        raise Interrupted("permission", INHERITED_FULL)


def _text(content):
    parts = content if isinstance(content, list) else [{"text": content}]
    return "\n".join(part["text"] for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str))


def _results(ev):
    """The calls whose result Claude has by now, in its conversation or in the notice about one that it let run on.

    (call, None), or for one that ended with an error (call, what the error says)."""
    if ev.get("type") == "system" and ev.get("subtype") == "task_notification" and ev.get("tool_use_id"):
        return [(ev["tool_use_id"], None if ev.get("status") in (None, "completed") else "")]
    message = ev.get("message") if ev.get("type") == "user" and isinstance(ev.get("message"), dict) else {}
    content = message.get("content") if isinstance(message.get("content"), list) else ()
    return [(part["tool_use_id"], _text(part.get("content")) if part.get("is_error") is True else None) for part in content
            if isinstance(part, dict) and part.get("type") == "tool_result" and isinstance(part.get("tool_use_id"), str)]


class Worker:
    fingerprint: tuple = ()  # files this process was started from, never part of the saved conversation
    early = False  # connected while typing, before the first real request
    identity = None  # verified account, also for helpers that have no journal of their own
    login = None  # identity at launch, or Codex's login file stamp
    client_version = ""  # the payload can change without the launcher changing
    launch = claude_mode = calls = None
    open_tools = bound = brief = False
    context_epoch = 0  # only valid for this live process
    told_rules = ""
    began = None  # the rules an Antigravity conversation started with; unknown before 0.4.3
    bridge = lead = None  # Antigravity as the main agent takes Nexus's tools from a server
    profile = None
    asks_edits = False
    reads = False  # set where the client has no mode of its own that settles it
    kept = None  # while the client shortens its conversation: its link from before, see ``link``
    untitled = False  # the main agent has not written its first message, which may name the chat

    def __init__(self, stage, cwd, exe, link, interactive=False, full=False, journal=None, *, native=False, questions=False,
                 lead=None, reads=False):
        self.full = planner.uses_full(stage, full)
        self.interactive = _host_approval(stage, interactive, full)
        self.native_review = bool(native and self.interactive and stage.write)
        self.can_write, self.reviewed = stage.write, self.native_review  # what a helper may have as well
        self.reads = reads
        self.stage, self.cwd, self.exe = stage, cwd, exe
        self.key = key_for(stage, self.full, self.native_review)
        self.name = stage.provider
        self.initialized = self.started = False
        self.brief = bool(journal and journal.brief and self.name != "agy")
        if self.brief:
            link = {}  # the client that knew it is gone, and a helper's request always stands on its own
        self.remote = link.get("id")
        self.resumed = bool(self.remote)
        self.total, self.loose = link.get("total", {}), link.get("loose", {})
        self.model = link.get("model")
        self.told_rules, self.began = link.get("rules", ""), link.get("began")  # Antigravity keeps them with the conversation
        self.noted, self.last_used = link.get("noted"), link.get("used", 0)
        self.rpc = None
        try:
            self._start(exe, journal, questions, lead)
        except BaseException:
            if self.profile:
                self.profile.close()
            if self.bridge:
                self.bridge.close()
            raise

    def _start(self, exe, journal, questions, lead):
        stage, cwd = self.stage, self.cwd
        if self.name == "codex":
            argv = codex_rpc.arguments(exe, stage, self.interactive, self.full)
            self.rpc = codex_rpc.Codex(self)
        elif self.name == "agy" and self.interactive:
            self.denied = set()
            tools = lead.tools if lead and stage.kind == "chat" else ()
            folder = agy_acp.home(stage, cwd, self.full, tools, getattr(journal, "sid", None), denied=self.denied)
            if stage.kind == "chat":
                self.lead = lead
                if tools:
                    self.bridge = Bridge(tools)
                self.profile = ExitStack()
                self.profile.enter_context(agy_acp.using_home(folder))
            argv = agy_acp.arguments(exe, stage, cwd, native=self.native_review, full=self.full, folder=folder)
            self.rpc = agy_acp.Antigravity(self)
        else:
            argv, _, _ = providers.build(self.name, exe, model=stage.model, effort=stage.effort, cwd=cwd,
                                          write=stage.write or self.full, web=stage.web, prompt="", reads=self.reads)
            if self.name == "claude":
                if not self.brief:
                    argv.remove("--no-session-persistence")
                if self.full:
                    argv[argv.index("--permission-mode")+1] = "bypassPermissions"
                elif self.native_review:
                    argv[argv.index("--permission-mode")+1] = "auto"
                self.claude_mode = argv[argv.index("--permission-mode")+1]
                if self.interactive:
                    argv[argv.index("--permission-prompts")+1] = "host"
                    argv += ["--permission-prompt-tool", "stdio"]
                    if questions:
                        argv[argv.index("--tools") + 1] += ",AskUserQuestion"
                argv += ["--input-format", "stream-json", "--replay-user-messages", "--prompt-suggestions", "false",
                         "--include-partial-messages"]
                if self.remote:
                    argv += ["--resume", self.remote]
                else:
                    self.remote = str(uuid.uuid4())
                    if not self.brief:
                        leftovers.note("claude", self.remote)
                    argv += ["--session-id", self.remote]
            else:
                idx = argv.index("--settings") + 1
                data = json.loads(argv[idx])
                if self.full:
                    data["allowNonWorkspaceAccess"]=True
                    data["permissions"]["deny"]=[r for r in data["permissions"]["deny"] if r!="command(*)"]
                    argv[idx]=json.dumps(data,ensure_ascii=False)
                    if "--mode" in argv:
                        idx=argv.index("--mode")
                        del argv[idx:idx+2]
                    argv.append("--dangerously-skip-permissions")
                self.denied = set(data["permissions"]["deny"])
                if self.remote:
                    argv += ["--conversation", self.remote]
        self.pipe = Pipe(argv, cwd, self.name, journal=journal, write=stage.write or self.full)

    def close(self, force=False):
        kept = self.brief and self.name == "codex" and self.remote
        if kept and not force and self.pipe.proc.poll() is None:
            with suppress(Interrupted, OSError, KeyError, TypeError):
                self.rpc.discard()
                kept = None
        try:
            self.pipe.close(force)
        finally:
            if self.profile:
                self.profile.close()
            if self.bridge:
                self.bridge.close()
            if kept:
                leftovers.spent("codex", self.remote)

    def bind(self, remote):
        if not valid_id(remote) or self.remote and remote != self.remote:
            raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
        if not self.remote and self.name == "agy" and not self.rpc:
            leftovers.note("agy", remote)  # with full access it works in the user's own client folder
        self.remote = remote

    def check_account(self, journal, identity):
        if not identity:
            raise Interrupted("session", "로그인 계정을 확인할 수 없습니다.")
        self.identity = identity
        if not getattr(journal, "brief", False):  # helpers share storage but never own the main login
            journal.accounts[self.name] = identity

    def replace_link(self, journal):
        """Forget the old receipts only once a distinct conversation has actually opened."""
        if not valid_id(self.remote) or any(v["id"] == self.remote for v in journal.links.values()):
            raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
        # What only the old conversation missed belongs in the new one's summary, in order.
        self.stage.owed[:] = outbox.still_unread(self.stage.owed, journal.links)
        journal.links.pop(self.key)
        self.total, self.loose, self.resumed = {}, {}, False

    def delta(self, total):
        if not total:
            return {}
        # Codex and Antigravity report session totals. Never subtract across a reset.
        prev = self.total
        self.total = total
        if any(v < prev.get(k, 0) for k, v in total.items()):
            return total
        return {k: v - prev.get(k, 0) for k, v in total.items()}

    def link(self, journal):
        """What the next turn needs to continue this conversation. A shorter one knows of the same turns as before."""
        tools = team.offered(self.lead.tools) if self.lead else ()
        kept = self.kept or {}
        return {"id": self.remote, "round": kept.get("round", journal.rounds + 1), "model": self.model, "total": self.total,
                **({"missed": kept["missed"]} if kept.get("missed") else {}),
                **({"tools": tools} if tools else {}),
                **({"rules": self.told_rules} if self.told_rules else {}),
                **({"began": self.began} if self.began is not None else {}),
                **({"noted": self.noted} if self.name == "agy" and self.noted else {}),
                **({"used": self.last_used} if self.name == "agy" and self.last_used else {}),
                **({"loose": self.loose} if self.loose else {}), **({"untitled": True} if self.untitled else {})}

    def follow(self, rows):
        return outbox.words(rows, lambda text: "[Request added during the task]\n" + text)

    def control(self, ev, clock):
        return approvals.claude_reply(ev, self, clock)

    def observed(self, ev):
        """The client reported the settings it started this turn with."""
        if not self.full:
            check_claude(ev.get("permissionMode"), self.claude_mode)

    def withdrawn(self, ev):
        """The client no longer waits for one of its own requests."""

    def shortened(self):
        """No excerpt sent before a context reduction is certain to remain in the conversation."""
        self.context_epoch += 1

    def stray(self, col):
        return False

    def _whole(self, ev, col):
        """Tokens since the last result, with those of Claude's own subagents."""
        known, total = self.total or not self.resumed, providers.model_counts(ev)
        unknown = {"unmeasured": 1} if col.delegated else {}  # they worked, and nobody says for how much
        if not total:
            self.loose = {k: self.loose.get(k, 0) + v for k, v in col.usage.items()}  # the next total covers this as well
            return {**col.usage, **unknown}
        more, loose = self.delta(total), self.loose
        self.loose = {}
        if not known:
            return {**col.usage, **unknown}  # the total covers earlier turns that were counted already
        more = {k: max(0, v - loose.get(k, 0)) for k, v in more.items()}
        own = providers.all_tokens("claude", more) - providers.all_tokens("claude", col.usage)
        return {**more, **({"own": own} if col.delegated and own > 0 else {})}

    def _notice_agents(self, ev):
        """Claude may answer first while subagents go on in the background. It wakes up again when one is done."""
        if ev.get("subtype") == "init":
            self.awake = True
        elif ev.get("subtype") == "background_tasks_changed":
            # A command in the background, such as a server, may never end. Only subagents belong to the answer.
            self.agents = {t.get("task_id") for t in ev.get("tasks") or [] if t.get("task_type") == "local_agent"}
            self.seen |= self.agents
        elif ev.get("subtype") == "task_notification" and ev.get("task_id") in self.seen:
            self.agents.discard(ev["task_id"])
            self.owed += 1

    def _claude(self, prompt, clock, col):
        self.agents, self.seen, self.awake, self.owed = set(), set(), False, 0
        self.calls = self.calls or {}  # Claude's id of a tool call -> the request it reached Nexus with. It may show it a turn later
        resting = None  # the answer so far, while subagents are still at work
        outstanding, echoed = set(), set()
        previous = []
        usage = {}
        preview = _ClaudeTokens() if col.on_tokens else None
        ack_deadline = None

        def send(content, batch=()):
            """``batch``: the entries it carries."""
            uid = str(uuid.uuid4())
            outstanding.add(uid)
            clock.replied[uid] = batch
            if images.marks(content):
                content = images.blocks(content, lambda kind, data: {
                    "type": "image", "source": {"type": "base64", "media_type": kind, "data": data}})
            sent = self.pipe.send({"type": "user", "uuid": uid, "parent_tool_use_id": None,
                                   "message": {"role": "user", "content": content}})
            prompt_queued(self, sent)
            return uid

        def taken(uid):
            """Claude repeats the number of a message once it has it, and names it again with the result."""
            self.bound = self.bound or uid == first
            clock.arrived(uid)

        def rest():
            nonlocal resting
            # The answer is complete, even if Stop arrives before the next notification.
            if col.text and col.on_answer:
                answer = _Answer(col)
                answer.keep(col.on_answer)
                if answer.shown:
                    col.earlier.append(answer.result.text)
            resting = col.text or resting and resting[0] or "", time.monotonic()
            col.text, col.done, col.success = "", False, False

        first = send(prompt)
        while True:
            if ack_deadline and time.monotonic() > ack_deadline:
                raise Interrupted("unfinished", "Claude 추가 요청의 수신을 확인하지 못했습니다.")
            if resting and not outstanding and not self.agents and not self.awake and (
                    time.monotonic() - resting[1] > (WAKING if self.owed else SETTLED)):
                col.text, col.done, col.success = resting[0], True, True
                if col.earlier:
                    col.earlier.pop()  # this one is the final answer, also when a subagent stayed silent
                    col.kept = True
                return
            additions = clock.additions()
            if additions:
                send(self.follow(additions), additions)
                clock.progress(f"Claude 입력 대기열에 추가 요청 {len(additions)}건을 전달했습니다.")
            ev = clock.receive(self.pipe)
            if not ev:
                continue
            kind = ev.get("type")
            if kind == "control_request":
                answer = self.control(ev, clock)
                if answer:  # a hand-off is answered when the helper is done
                    self.pipe.send(answer)
                continue
            if kind == "control_cancel_request":
                self.withdrawn(ev)
                continue
            if kind == "user" and ev.get("isReplay"):
                if self.remote and ev.get("session_id") not in (None, self.remote):
                    raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
                taken(ev.get("uuid"))
                if ev.get("uuid") in outstanding:
                    echoed.add(ev["uuid"])
                    ack_deadline = None
            if kind == "system" and ev.get("subtype") == "init" or kind == "result" and not ev.get("is_error"):
                self.bind(ev.get("session_id"))
                if kind == "system":
                    self.observed(ev)
            # A tool or task id only belongs to the session that issued it, including its subagents.
            if kind in ("user", "system", "stream_event") and ev.get("session_id") not in (None, self.remote):
                continue
            for call, error in _results(ev):
                clock.ended(self.calls.get(call, call), error)
            if kind == "system":
                if ev.get("subtype") == "compact_boundary":
                    self.shortened()
                self._notice_agents(ev)
                if self.agents:
                    col.delegated = True  # background agents need not emit a parent_tool_use_id
                if resting:
                    resting = resting[0], time.monotonic()
            if kind == "assistant" and ev.get("session_id") and ev["session_id"] != self.remote:
                raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
            col._claude(ev)
            if col.fatal:
                return
            if kind != "result":
                if preview and kind in ("assistant", "stream_event"):
                    preview.observe(ev, usage, col)
                continue
            self.awake = False
            own = bool(ev.get("user_message_uuids") or ev.get("user_message_uuid"))
            # The report of a subagent comes as a notice or as a message from it. Neither is an answer to our message.
            woken = not own and bool(self.seen) and (bool(ev.get("origin")) or not echoed)
            # A model refused on this account can fail before Claude echoes the user or names the message.
            refused = col.kind == "model" and not col.success
            if not own and not echoed and not woken and not refused and self.stray(col):
                continue
            _sum(usage, self._whole(ev, col))
            col.usage = usage
            if preview:
                col.tokens()
                preview = _ClaudeTokens()
            if not col.success:
                return
            if resting and self.stage.kind != "chat":  # a helper's report is only this text
                col.text = "\n\n".join(filter(None, (resting[0], col.text)))
            if woken:
                self.owed = max(0, self.owed - 1)
                rest()
                continue
            ids = ev.get("user_message_uuids") or []
            ids = [item for item in ids if isinstance(item, str)] if isinstance(ids, list) else []
            if isinstance(ev.get("user_message_uuid"), str):
                ids.append(ev["user_message_uuid"])
            matched = outstanding.intersection(ids if own else echoed)
            if not matched:
                # Claude can send the text twice, first as an assistant block and then with its request ids.
                # Neither copy is ours. An interrupted run must not rescue this as a finished answer.
                col.success = False
                if col.shown:
                    col.retract = col.named(col.text, draft=True)
                raise Interrupted("unfinished", "Claude 결과가 보낸 요청과 일치하지 않습니다.")
            for uid in matched:
                taken(uid)
            outstanding.difference_update(matched)
            echoed.difference_update(matched)
            if not outstanding:
                end = clock.direct
                if (end and end.stopped and ev.get("terminal_reason") == "hook_stopped"
                        and ev.get("session_id") == end.thread and ev.get("is_error") is False
                        and not ev.get("result") and not self.agents and not self.owed and not col.denials):
                    end.complete(col)
                if previous and self.stage.kind != "review":
                    col.text = "\n\n".join([*previous, col.text])
                if self.agents or self.owed:
                    rest()
                    previous.clear()
                    clock.progress("자체 하위 에이전트가 끝나기를 기다립니다.")
                    continue
                return
            if col.on_answer:
                rest()
                resting = None  # the next request has its own answer, even if the words are identical
                col.shown = ""
                if col.on_followup:
                    col.on_followup()
            else:
                previous.append(col.text)
                col.text, col.done, col.success = "", False, False
            if not echoed:
                ack_deadline = time.monotonic() + 20
            clock.progress("Claude가 먼저 보낸 요청을 끝냈습니다. 남은 입력의 결과를 기다립니다.")

    def _agy(self, prompt, clock, col):
        seen = False
        # This interface takes words only. Antigravity opens a picture itself once it knows the file.
        sent = self.pipe.send({"event": "user", "message": {"content": images.named(prompt)}})
        prompt_queued(self, sent)
        while not col.done and not col.fatal:
            clock.poll()
            if clock.nudged:
                clock.nudged = False
                clock.progress(f"추가 요청 {len(clock.waiting())}건을 Antigravity의 같은 대화에서 다음 차례에 처리합니다.")
            ev = clock.receive(self.pipe)
            if not ev:
                continue
            kind = ev.get("event") or ev.get("type")
            if kind == "step_update":
                sid = (ev.get(kind) or {}).get("conversation_id") or ev.get("conversation_id")
                if not seen or sid and sid != self.remote:
                    continue
            if kind in ("init", "result"):
                body = ev.get(kind) or {}
                rid = ev.get("conversation_id") or body.get("conversation_id")
                if rid:
                    self.bind(rid)
                    seen = self.bound = True
            col._agy(ev)
        if col.success and not seen:
            raise Interrupted("session", "Antigravity 대화 번호가 없습니다.")
        col.usage = {**self.delta(col.usage), **({"unmeasured": 1} if col.delegated else {})}
        col.tokens()

    def turn(self, prompt, clock, col):
        try:
            if self.rpc:
                return self.rpc.turn(prompt, clock, col)
            if self.name == "claude":
                return self._claude(prompt, clock, col)
            return self._agy(prompt, clock, col)
        except KeyboardInterrupt:
            if self.name == "codex":
                self.rpc.interrupt()
            elif self.name == "claude" and self.started:
                rid = str(uuid.uuid4())
                self.pipe.interrupt({"type": "control_request", "request_id": rid,
                                     "request": {"subtype": "interrupt"}},
                                    lambda e: (e.get("response") or {}).get("request_id") == rid)
            raise


@dataclass
class _Answer:
    """One prompt, even when its text is identical to the previous one."""
    col: providers.Collector
    ended: bool = False  # the client returned or was interrupted, not necessarily successfully
    result: providers.Result | None = None
    kept: bool = False
    shown: bool = False

    @property
    def complete(self) -> bool:
        return self.col.done and self.col.success

    def assess(self, require_write: bool) -> providers.Result:
        if self.result is None:
            out = process.Outcome()
            out.returncode = 0
            self.result = providers.assessed(self.col, out, require_write)
            self.shown = self.col.kept or self.col.shown == self.result.text.strip()
        return self.result

    def keep(self, on_answer: Callable[[str, str], bool | None] | None) -> None:
        """The answer belongs in the conversation even if waiting for the next one fails."""
        if self.kept or self.col.kept or not on_answer or not self.complete:
            return
        result = self.assess(False)
        if result.ok:
            self.kept = True  # the callback can itself be interrupted after adding the answer
            self.shown = bool(on_answer(self.col.writer or self.col.provider, result.text))


@dataclass
class _Run:
    """One use of a worker. Only the worker and its conversation can outlive this run."""
    stage: planner.Stage
    journal: Journal
    key: str
    clock: Clock
    checkpoint: Callable[[], None]
    worker: Worker | None = None
    answer: _Answer | None = None
    travelling: list[dict] = field(default_factory=list)
    joined: bool = False
    parts: list[str] = field(default_factory=list)
    earlier: list[str] = field(default_factory=list)
    denials: list[str] = field(default_factory=list)
    limits: dict = field(default_factory=dict)
    files: list[str] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    native: dict = field(default_factory=dict)
    result: providers.Result | None = None
    finished: bool = False

    def noted(self) -> None:
        """After a reply or during cleanup, the final save still follows. Never ignore a newer record."""
        try:
            self.checkpoint()
        except Superseded:
            raise
        except ConfigError:
            if not self.finished and not (self.answer and (self.answer.ended or self.answer.col.done)):
                raise

    def accepted(self) -> None:
        """The client took this prompt. A retry must not send its entries again."""
        worker = self.worker
        if not worker or not worker.bound:
            return
        first, self.joined = not self.joined, True
        if first and self.stage.kind == "chat" and valid_id(worker.remote):
            self.journal.links[self.key] = worker.link(self.journal)
        sent, self.travelling = self.travelling, []
        if sent:
            self.clock.received(sent)
        elif first:
            self.noted()

    def named(self, col) -> None:
        """Only the first message of this client conversation can use the old HTML tag to name the chat."""
        if self.worker.untitled and col.opening is not None:
            self.worker.untitled = False
            if self.journal.links.get(self.key, {}).get("id") == self.worker.remote:
                self.journal.links[self.key].pop("untitled", None)

    def account(self) -> None:
        """Take each prompt's usage and changed files once, also for a partial answer."""
        answer, self.answer = self.answer, None
        if answer:
            col = answer.col
            _sum(self.usage, col.usage)
            self.files.extend(p for p in col.files if p not in self.files)
            for key, value in col.native.items():
                if key == "files":
                    self.native[key] = list(dict.fromkeys(self.native.get(key, []) + value))[:10]
                else:
                    self.native[key] = self.native.get(key, 0) + value
            if not answer.result and col.delegated:
                self.usage["unmeasured"] = 1

    def interrupted(self, kind: str, detail: str = "", error: Exception | None = None) -> providers.Result:
        return providers.Result(False, kind, detail=detail, started=bool(self.worker and self.worker.started),
                                error=error, retract=self.answer.col.retract if self.answer else "")

    def finish(self, pool: Pool) -> None:
        """Finish once. Only a successful last prompt leaves a reusable client."""
        if self.finished:
            return
        self.finished = True
        result, answer = self.result, self.answer
        try:
            if result:
                self.account()
                result.files, result.usage, result.native = self.files, self.usage, self.native
                if not result.ok and answer and self.stage.kind == "chat":
                    answer.keep(pool.on_answer)
                    end = self.clock.direct
                    if end and end.confirmed and answer.shown:
                        outbox.drop(self.clock.owed, self.clock.crew.arrived(end.ref))
                    if not answer.complete and result.kind not in ("session", "switched", "paid"):
                        answer.col.keep_draft()
                        self.named(answer.col)
        finally:
            self.release(pool, keep=bool(result and result.ok))
        # A queued prompt can still have been withheld by the writer. On interruption,
        # consult its receipt only after the writer has finished, including any interrupt.
        if result and not result.ok and self.worker and self.worker.written is not None:
            result.started = self.worker.written.is_set()

    def release(self, pool: Pool, *, keep: bool) -> None:
        """A failed helper checkpoint must not strand the client or leave a stale inbox callback."""
        worker = self.worker
        try:
            if self.clock.crew:
                self.clock.crew.finish(force=not keep)
            if not keep and self.stage.kind == "chat" and self.joined and valid_id(worker.remote):
                self.journal.links[self.key] = worker.link(self.journal)
        finally:
            self.clock.watch = self.clock.confirmed = None
            if pool.fetch == self.clock.fetch:
                pool.fetch = lambda: None
            if not keep:
                pool.close(self.stage.provider, force=True)
            elif worker.pipe.child.alone():
                worker.pipe.scratch.idle()


class Pool:
    def __init__(self):
        self.hot = {}
        self.approval = None
        self.full_access = False
        self.native_review = False
        self.free_reading = False  # files outside the folder too, without asking
        self.validate_access = None
        self.on_message = None
        self.on_answer = None  # a complete answer that the turn does not end with, see ``run``
        self.on_complete = None  # a message that the client has already declared final
        self.on_followup = None  # a new prompt within this same turn
        self.on_step = None
        self.on_draft = None
        self.on_tokens = None  # replaces the previous snapshot in this run, including follow-up prompts
        self.on_activity = None
        self.on_input = None
        self.on_title = None
        self.on_account = None
        self.lead = None
        self.fetch = lambda: None  # takes the messages the user has sent by now

    def close(self, provider=None, force=False):
        for name in list(self.hot):
            if provider is None or provider == name:
                worker = self.hot.pop(name)
                worker.close(force or worker.early)

    def lead_for(self, stage):
        return self.lead if self.lead and stage.kind == "chat" and stage.provider in ("codex", "claude") else None

    def link_key(self, stage):
        if self.lead_for(stage):
            from .lead import key_for as main_key
            return main_key(stage.provider)
        return key_for(stage, self.full_access, self.uses_native_review(stage))

    def uses_native_review(self, stage):
        # Child processes may make decisions without consulting the host. Never
        # reuse their sessions for a stricter run, a review or the terminal.
        return bool(self.native_review and self.approval and stage.write and not self.full_access)

    def reads(self, stage):
        """Codex reads everywhere and a main AI follows its own mode. This is for everyone else who only reads, and for
        Antigravity as the main AI: in every mode it can ask Nexus about a file outside the folder."""
        main = stage.provider == "agy" and stage.kind == "chat"
        return bool(self.free_reading and (main or not stage.write) and not self.lead_for(stage))

    def interactive(self, stage):
        # A read-only Antigravity main still needs ACP to receive tools and rules.
        return bool(self.lead_for(stage) or _host_approval(stage, self.approval, self.full_access)
                    or self.lead and stage.provider == "agy" and stage.kind == "chat" and not stage.write)

    def incompatibility(self, status, stage):
        lead = self.lead_for(stage)
        return providers.compatibility_error(
            status, stage, full=planner.uses_full(stage, self.full_access), native=self.uses_native_review(stage),
            interactive=self.interactive(stage), lead=bool(lead), tools=bool(lead and lead.tools))

    def run(self, stage, cwd, journal, status, prompt, progress, timeout, take, checkpoint, cancelled=None,
            context=lambda rows: rows, *, compact_focus="", early=False):
        """``context`` adds what the user said after an entry that goes out late.

        With ``planner.COMPACT`` as the prompt the client only shortens its conversation. That is no turn: the chat hears
        nothing of it, and the client still counts as knowing exactly what it knew before.
        With early=True only prepare the connection. No turn, callbacks or receipts belong to a draft."""
        compact = prompt == planner.COMPACT
        if compact and compact_focus and stage.provider == "claude":
            prompt += " " + compact_focus
        clock = Clock(timeout, progress, take, cancelled, stage.owed)
        self.fetch = clock.fetch
        full = planner.uses_full(stage, self.full_access)
        native = self.uses_native_review(stage)
        name, key = stage.provider, self.link_key(stage)
        interactive = self.interactive(stage)
        lead = self.lead_for(stage)
        launch = served = None
        if lead:
            from . import lead as main
            launch = main.launch_key(lead, name)
        elif name == "agy" and stage.kind == "chat":
            served = self.lead if interactive else None
            # The main AI takes model and effort through ACP. Permissions and tools belong to the process.
            settings = (served.access, served.tools) if served else (stage.model, stage.effort)
            launch = digest(json.dumps([settings, stage.write, stage.web, full, native], sort_keys=True))
        main_agent = lead or served
        clock.crew = crew = main_agent.crew if main_agent else None
        if crew:
            crew.record(stage.owed, clock.store)
        if interactive and not early:
            clock.approval = self.approval

        def attach(worker):
            worker.started = worker.bound = False  # an earlier turn proves nothing about this one
            worker.written = None  # receipt for the first prompt, independent of any later additions
            worker.pipe.cancelled = cancelled or (lambda: False)

        worker = self.hot.get(name)
        if worker:
            attach(worker)
        link = journal.links.get(key, {})
        run = _Run(stage, journal, key, clock, checkpoint, worker)
        clock.confirmed, clock.watch = run.noted, run.accepted
        report, previous = self.on_tokens, {}

        def tokens(provider, current):
            nonlocal previous
            total = run.usage.copy()
            if "estimate" in current:
                # Only this prompt's outstanding preview. Completed prompts have measured usage.
                current = current.copy()
                total["estimate"] = current.pop("estimate")
            _sum(total, current)
            if total != previous:
                previous = total.copy()
                report(provider, total)

        def ask(*args):
            if run.answer:
                run.answer.col.discard_draft()
            return self.on_input(*args)

        clock.on_input = ask if self.on_input and not early else None

        try:
            clock.check_cancel()
            if (stage.write or full) and self.validate_access and not self.validate_access():
                raise Interrupted("permission","작업 권한이 변경됐습니다. 실행 계획을 다시 확인하세요.")
            exe = providers.command(name)
            # Check only at a run boundary. An update must not interrupt a prompt or its follow-ups.
            checked = getattr(status, "fingerprint", ())
            current = providers.fingerprint(exe)
            version = getattr(status, "version", "")

            def changed(stamp):
                # A manual refresh can discover a new payload during approval or process shutdown.
                latest = compatibility.checked_version(name, stamp)
                return checked != stamp or (version and latest and version != latest)

            if checked and changed(current):
                raise Interrupted("session", compatibility.CHANGED)
            reason = self.incompatibility(status, stage)
            if reason:
                raise Interrupted("permission", reason)
            borrowed = getattr(journal, "borrowed", None)
            previous_identity = borrowed.identity if borrowed else None
            login = _codex_login() if name == "codex" else status.identity
            if getattr(journal, "brief", False) and journal.login != login:
                # Another account must not resume what this helper saved, also once the client that knew it is gone.
                journal.links.clear()
                journal.login, link = login, {}
            if worker and (worker.login != login or worker.pipe.proc.poll() is not None or worker.key != key or worker.exe != exe
                           or worker.client_version != version
                           or worker.fingerprint != current or worker.cwd != cwd or worker.remote != link.get("id")
                           or worker.interactive != interactive or worker.launch != launch or worker.reads != self.reads(stage)
                           or name == "agy" and not early and any(
                               f"read_file({path})" not in worker.denied for path in providers.secret_paths(cwd, seconds=.2))
                           or lead and name == "claude" and not worker.switch(stage, clock)
                           or served and not worker.rpc.switch(stage, clock)):
                self.close(name)
                run.worker = worker = None
            if borrowed and worker is not borrowed:
                # This helper has no durable resume contract. In particular ACP must not
                # recover a borrowed conversation after an account or executable change.
                journal.links.clear()
                link = {}
            if worker and name == "codex" and getattr(journal, "brief", False):
                # ``borrowed`` can be missing or name a client replaced since. A Codex helper that still runs must have
                # kept its account in any case. ``connect`` asks it again before any prompt.
                borrowed, previous_identity = worker, worker.identity

            def connect(worker, saved):
                if worker:
                    if lead:
                        worker.adopt(stage, lead)
                    elif served:
                        worker.lead = served
                    progress("실행 중인 CLI와 대화를 재사용합니다.")
                else:
                    if saved:
                        progress("저장된 공식 CLI 대화로 이어갑니다.")
                    if checked and changed(providers.fingerprint(exe)):
                        raise Interrupted("session", compatibility.CHANGED)
                    clock.check_cancel()  # replacing a client can take longer than stopping the turn
                    worker = (main.LeadWorker(stage, cwd, exe, saved, lead, journal) if lead else
                              Worker(stage, cwd, exe, saved, interactive, full, journal, native=native,
                                     questions=self.on_input is not None, lead=served, reads=self.reads(stage)))
                    worker.login, worker.fingerprint = login, current
                    worker.client_version, worker.launch = version, launch
                    worker.untitled = stage.kind == "chat" and (
                        saved.get("untitled") is True if saved else name != "agy" or not journal.rounds)
                    run.worker = self.hot[name] = worker
                    attach(worker)
                worker.early = early
                if crew:
                    # A finished helper and a tool call beside the pipe need not wait for the client's next line.
                    crew.wake = getattr(worker.pipe, "wake", crew.wake)
                    if worker.bridge:
                        worker.bridge.wake = crew.wake
                # Both a compact and an early connection must leave a missing session for the next message.
                worker.kept = dict(saved) if compact or early else None
                before = journal.accounts.get(name)
                if name != "codex":
                    worker.check_account(journal, status.identity)
                try:
                    if worker.rpc:
                        worker.rpc.connect(clock, journal)
                    if lead:
                        worker.open(clock)
                finally:
                    if self.on_account and not early and worker.identity:
                        self.on_account(name, worker.identity, bool(before and before != journal.accounts.get(name)))
                return worker

            def replace():
                clock.check_cancel()
                self.close(name, force=True)
                fresh = connect(None, {})
                fresh.replace_link(journal)
                return fresh

            if compact and not link:
                raise CannotResume()
            try:
                worker = connect(worker, link)
                if borrowed is worker and previous_identity != worker.identity:
                    # Codex confirms its account over RPC before accepting any work.
                    self.close(name, force=True)
                    journal.links.clear()
                    worker = connect(None, {})
            except CannotResume:
                if early or compact or not lead or not link or name != "claude" or run.worker.remote != link["id"]:
                    raise
                worker = replace()
            if early:
                clock.check_cancel()
                run.result = providers.Result(True, "ok")
                return
            if served:
                worker.rpc.prepare_rules(journal.links.get(key, {}), compact)

            def prepare():
                # Rebuild after a replacement: this conversation has never heard the request or its history.
                words = prompt() if callable(prompt) else prompt
                for row in stage.owed:
                    row["state"] = outbox.SENT
                run.travelling = list(stage.owed)
                checkpoint()
                return words

            # A client can echo a prompt before refusing its encrypted history. Preserve its pending deliveries.
            recover = bool(lead and name == "codex" and callable(prompt) and worker.remote == link.get("id"))
            saved = list(stage.owed) if recover else []
            words = prepare()
            while True:
                clock.check_cancel()
                col = providers.Collector(name, stage.model, progress, **({} if compact else dict(
                    on_message=self.on_message, on_activity=self.on_activity, on_step=self.on_step, on_draft=self.on_draft,
                    on_tokens=tokens if report else None,
                    on_answer=self.on_answer if stage.kind == "chat" else None, on_followup=self.on_followup,
                    on_complete=self.on_complete if stage.kind == "chat" else None,
                    on_touch=crew.touched if crew else None, on_title=self.on_title if stage.kind == "chat" else None,
                    opening=None if worker.untitled else "")))
                run.answer = answer = _Answer(col, kept=compact)  # why a client could not do it is no answer in the chat
                clock.collector = col
                worker.bound = False
                if name == "codex":
                    worker.rpc.recoverable = recover
                try:
                    worker.turn(words, clock, col)
                except CannotResume:
                    if not recover:
                        raise
                    recover = run.joined = worker.bound = worker.started = False
                    journal.links[key] = link
                    outbox.drop(stage.owed, saved)
                    stage.owed[:0] = saved
                    clock.replied.clear()
                    worker = replace()
                    words = prepare()
                    continue
                except KeyboardInterrupt:
                    if stage.kind == "chat" or not answer.complete:
                        raise
                    if isinstance(worker.rpc, codex_rpc.Codex) and worker.rpc.children_busy():
                        # Codex answered, but the work it started was still running. Preserve both facts.
                        run.result = answer.assess(False)
                        run.result.ok, run.result.kind = False, "cancel"
                        col.success = False  # close any still-open steps as stopped
                        break
                finally:
                    answer.ended = True
                    col.steps.close(col.success)
                    run.named(col)
                    run.accepted()
                # Whoever answered a prompt had it. A turn that failed, or a result that is not for this prompt, proves nothing.
                worker.bound = worker.bound or col.success
                run.accepted()
                if stage.kind == "chat" or not answer.complete:
                    clock.check_cancel()
                # A blocked action fails a helper that could not ask. In a chat, or where the user
                # was asked, the client's own answer says what was left out.
                asked = worker.interactive or stage.kind == "chat" and self.approval is not None
                result = answer.assess(stage.write and not lead and not asked)
                if result.ok and stage.kind != "chat" and col.declined:
                    # It ended there. What it said before is no report.
                    result.ok, result.kind, result.detail = False, "permission", ", ".join(result.denials[:3])
                run.named(col)  # without an earlier message, the answer itself carried the title
                if (lead or stage.kind == "chat") and col.success and result.kind == "unfinished" and not col.fatal:
                    # The client may finish its work without a closing remark.
                    result.ok, result.kind, result.detail = True, "ok", ""
                run.limits.update(result.limits)
                result.limits = run.limits
                if not result.ok:
                    if stage.kind != "chat" and answer.complete:
                        clock.check_cancel()  # nothing to keep, so the stop is what ended it
                    run.result = result
                    break
                if not valid_id(worker.remote):
                    raise Interrupted("session", "공식 CLI 응답에 대화 번호가 없습니다.")
                worker.model = result.model or worker.model
                journal.links[key] = worker.link(journal)
                if stage.kind == "chat" and col.window and not compact and not clock.direct:
                    # Only a completed prompt can supply the next turn's estimate. Replacing
                    # the link without a measurement (including /compact) expires it.
                    journal.links[key]["window"] = list(col.window)
                run.denials.extend(p for p in result.denials if p not in run.denials)
                run.earlier.extend(col.earlier)
                run.parts.append(result.text)
                end, clock.direct = clock.direct, None
                if end and (end.confirmed or end.received and not end.stopped):
                    # The durable row goes away with the completed answer, never in
                    # an earlier receipt-only checkpoint. A failed run keeps its copy.
                    outbox.drop(clock.owed, crew.arrived(end.ref))
                clock.doubt()
                if crew and crew.undelivered():
                    answer.keep(self.on_answer)  # the wait for the helpers may take long
                if crew and not clock.waiting():
                    crew.settle(clock)
                clock.fetch(True)
                run.travelling = travelling = clock.outgoing()
                if travelling:
                    answer.keep(self.on_answer)
                    if served and not worker.noted:  # ACP shortened the conversation during the preceding prompt
                        worker.rpc.prepare_rules(journal.links[key], compact)
                        run.joined = False  # the previous receipt cannot confirm this note
                    checkpoint()
                    if answer.shown and (lead or self.on_answer):
                        run.earlier.append(run.parts.pop())  # already in the conversation as its own message
                    run.account()
                    if not outbox.reports(travelling):
                        progress("이전 응답이 끝나 같은 대화에 남은 추가 요청만 전달합니다.")
                    # Of a message sent during a question, a note says already that the answer is newer.
                    rows = travelling if any(row["kind"] == outbox.NOTE for row in travelling) else context(travelling)
                    words = worker.follow(rows)
                    recover = False
                    if len(rows) > len(travelling) or any(row["id"] in clock.unsure for row in travelling):
                        words = f"{outbox.UNSURE}\n\n{words}"
                    if self.on_followup:
                        self.on_followup()
                    continue
                result.denials, result.model = run.denials, worker.model
                if stage.kind != "review":
                    result.text = "\n\n".join(run.parts)
                result.earlier = run.earlier
                run.result = result
                break
        except KeyboardInterrupt:
            run.result = run.interrupted("cancel")
        except Superseded:
            raise
        except ConfigError as exc:
            run.result = run.interrupted("unfinished", one_line(redact(str(exc)), 400), exc)
        except Interrupted as exc:
            run.result = run.interrupted(exc.kind, one_line(redact(str(exc)), 400))
        except (providers.CliMissing, OSError) as exc:
            run.result = run.interrupted("missing", one_line(redact(str(exc))))
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            run.result = run.interrupted("unfinished", "CLI의 세션 응답 형식을 확인할 수 없습니다.")
        finally:
            run.finish(self)
        return run.result
