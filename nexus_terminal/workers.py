"""One owned worker per service. Never guess a remote session or replay a failed turn."""
from __future__ import annotations

import json
import time
import uuid

from . import agy_acp, approvals, codex_rpc, leftovers, planner, process, providers
from .sessions import digest, valid_id
from .textutil import one_line, redact
from .transport import Clock, Interrupted, Pipe


def key_for(stage, full=False, native=False):
    # Isolate both role and execution rights, including on a single service.
    spec = [stage.provider, stage.kind, stage.model, stage.effort, stage.write, stage.web]
    if planner.uses_full(stage, full):
        spec.append("full-access")
    elif native and stage.write:
        spec.append("native-review")
    if stage.provider == "agy" and "full-access" not in spec and approvals.can_prompt(stage):
        spec.append("own-folder")  # conversations from before 0.2.0 live in the user's client folder
    return digest(json.dumps(spec))


def _sum(usage, added):
    for key, value in added.items():
        usage[key] = usage.get(key, 0) + value


def _host_approval(stage, interactive, full):
    if full:
        # Claude can request explicit approval even in bypassPermissions.
        # Leave other full-access protocols and read-only stages unchanged.
        return bool(interactive and stage.provider == "claude" and planner.uses_full(stage, full))
    return bool(interactive and approvals.can_prompt(stage))


# From the least to the most a Claude Code mode allows without asking.
CLAUDE_RANK = {"plan": 0, "dontAsk": 0, "default": 1, "manual": 1, "acceptEdits": 2, "auto": 3}
INHERITED_FULL = "Claude Code가 선택한 권한보다 넓은 권한으로 시작되어 중단했습니다. Claude Code의 권한 설정을 확인하세요."


def check_claude(mode, chosen):
    """A client that starts with more than it was given is stopped before its first tool."""
    if mode and CLAUDE_RANK.get(mode, 9) > CLAUDE_RANK[chosen]:
        raise Interrupted("permission", INHERITED_FULL)


class Worker:
    launch = claude_mode = None
    open_tools = bound = brief = False
    untitled = False  # the main agent has not written its first message, which may name the chat

    def __init__(self, stage, cwd, exe, link, interactive=False, full=False, journal=None, *, native=False, questions=False):
        self.full = planner.uses_full(stage, full)
        self.interactive = _host_approval(stage, interactive, full)
        self.native_review = bool(native and self.interactive and stage.write)
        self.stage, self.cwd, self.exe = stage, cwd, exe
        self.key = key_for(stage, self.full, self.native_review)
        self.name = stage.provider
        self.initialized = self.started = False
        self.brief = bool(journal and journal.brief and self.name != "agy")
        if self.brief:
            link = {}  # the client that knew it is gone, and a helper's request always stands on its own
        self.remote = link.get("id")
        self.total = link.get("total", {})
        self.model = link.get("model")
        self.rpc = None
        if self.name == "codex":
            argv = codex_rpc.arguments(exe, stage, self.interactive, self.full)
            self.rpc = codex_rpc.Codex(self)
        elif self.name == "agy" and self.interactive:
            argv = agy_acp.arguments(exe, stage, cwd, native=self.native_review)
            self.rpc = agy_acp.Antigravity(self)
        else:
            argv, _, _ = providers.build(self.name, exe, model=stage.model, effort=stage.effort, cwd=cwd,
                                          write=stage.write or self.full, web=stage.web, prompt="")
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
                if self.full:
                    idx=argv.index("--settings")+1
                    data=json.loads(argv[idx])
                    data["allowNonWorkspaceAccess"]=True
                    data["permissions"]["deny"]=[r for r in data["permissions"]["deny"] if r!="command(*)"]
                    argv[idx]=json.dumps(data,ensure_ascii=False)
                    if "--mode" in argv:
                        idx=argv.index("--mode")
                        del argv[idx:idx+2]
                    argv.append("--dangerously-skip-permissions")
                if self.remote:
                    argv += ["--conversation", self.remote]
        self.pipe = Pipe(argv, cwd, self.name, journal=journal, write=stage.write or self.full)

    def bind(self, remote):
        if not valid_id(remote) or self.remote and remote != self.remote:
            raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
        if not self.remote and self.name == "agy" and not self.rpc:
            leftovers.note("agy", remote)  # with full access it works in the user's own client folder
        self.remote = remote

    def check_account(self, journal, identity):
        if not identity or journal.accounts.get(self.name, identity) != identity:
            raise Interrupted("session", "로그인 계정이 바뀌었거나 확인할 수 없습니다.")
        journal.accounts[self.name] = identity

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
        """What the next turn needs to continue this conversation."""
        return {"id": self.remote, "round": journal.rounds + 1, "model": self.model, "total": self.total,
                **({"untitled": True} if self.untitled else {})}

    def follow(self, texts):
        return ("[Request added during the task]\nKeep your role and permissions. Do not repeat earlier work. "
                "Apply the following and report the result.\n" + "\n\n".join(texts))

    def control(self, ev, clock):
        return approvals.claude_reply(ev, self, clock)

    def observed(self, ev):
        """The client reported the settings it started this turn with."""
        if not self.full:
            check_claude(ev.get("permissionMode"), self.claude_mode)

    def withdrawn(self, ev):
        """The client no longer waits for one of its own requests."""

    def stray(self, col):
        return False

    def _claude(self, prompt, clock, col):
        outstanding, echoed = set(), set()
        batches = {}
        previous = []
        usage = {}
        ack_deadline = None

        def send(content, batch=()):
            uid = str(uuid.uuid4())
            outstanding.add(uid)
            batches[uid] = batch
            self.started = True
            self.pipe.send({"type": "user", "uuid": uid, "parent_tool_use_id": None,
                            "message": {"role": "user", "content": content}})

        send(prompt)
        while True:
            if ack_deadline and time.monotonic() > ack_deadline:
                raise Interrupted("unfinished", "Claude 추가 요청의 수신을 확인하지 못했습니다.")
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
            if kind == "user" and ev.get("isReplay") and ev.get("uuid") in outstanding:
                echoed.add(ev["uuid"])
                clock.received(batches.pop(ev["uuid"], ()))
                ack_deadline = None
            if kind == "system" and ev.get("subtype") == "init" or kind == "result" and not ev.get("is_error"):
                self.bind(ev.get("session_id"))
                if kind == "system":
                    self.observed(ev)
            if kind == "assistant" and ev.get("session_id") and ev["session_id"] != self.remote:
                raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
            col._claude(ev)
            if col.fatal:
                return []
            if kind != "result":
                continue
            if not (ev.get("user_message_uuids") or ev.get("user_message_uuid") or echoed) and self.stray(col):
                continue
            _sum(usage, col.usage)
            col.usage = usage
            if not col.success:
                return []
            ids = set(ev.get("user_message_uuids") or [])
            if ev.get("user_message_uuid"):
                ids.add(ev["user_message_uuid"])
            matched = outstanding.intersection(ids or echoed)
            if not matched:
                raise Interrupted("unfinished", "Claude 결과가 보낸 요청과 일치하지 않습니다.")
            outstanding.difference_update(matched)
            echoed.difference_update(matched)
            if not outstanding:
                if previous and self.stage.kind != "review":
                    col.text = "\n\n".join([*previous, col.text])
                return []
            previous.append(col.text)
            col.text, col.done, col.success = "", False, False
            if not echoed:
                ack_deadline = time.monotonic() + 20
            clock.progress("Claude가 먼저 보낸 요청을 끝냈습니다. 남은 입력의 결과를 기다립니다.")

    def _agy(self, prompt, clock, col):
        waiting = []
        seen = False
        self.started = True
        self.pipe.send({"event": "user", "message": {"content": prompt}})
        while not col.done and not col.fatal:
            additions = clock.additions()
            if additions:
                waiting.extend(additions)
                clock.progress(f"추가 요청 {len(additions)}건을 Antigravity의 같은 대화에서 다음 차례에 처리합니다.")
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
        col.usage = self.delta(col.usage)
        return waiting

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


class Pool:
    def __init__(self):
        self.hot = {}
        self.approval = None
        self.full_access = False
        self.native_review = False
        self.validate_access = None
        self.on_message = None
        self.on_step = None
        self.on_draft = None
        self.on_activity = None
        self.on_input = None
        self.on_title = None
        self.lead = None

    def close(self, provider=None, force=False):
        for name in list(self.hot):
            if provider is None or provider == name:
                self.hot.pop(name).pipe.close(force)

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

    def run(self, stage, cwd, journal, status, prompt, progress, timeout, take, checkpoint, cancelled=None):
        clock = Clock(timeout, progress, take, cancelled)
        col, spent, files = None, {}, []
        waiting = []  # added messages that travel with the next prompt
        clock.on_input = self.on_input
        full = planner.uses_full(stage, self.full_access)
        native = self.uses_native_review(stage)
        name, key = stage.provider, key_for(stage, full, native)
        interactive = _host_approval(stage, self.approval, self.full_access)
        lead = self.lead_for(stage)
        launch = None
        if lead:
            from . import lead as main
            key, launch = main.key_for(name), main.launch_key(stage, lead)
            interactive = True
            clock.crew = lead.crew
        if interactive:
            clock.approval = self.approval
        worker = self.hot.get(name)
        if worker:
            worker.started = worker.bound = False  # an earlier turn proves nothing about this one
        link = journal.links.get(key, {})
        keep = joined = False
        earlier = stage.addition  # what a previous attempt could not deliver. The first prompt brings it.

        def owed():
            """Keep the saved record in step with what the client still has to receive."""
            stage.addition = "\n\n".join(filter(None, (earlier, *clock.unread)))

        def confirmed():
            owed()
            checkpoint()

        def accepted():
            """The client took the last prompt, so a retry must not send that text again."""
            nonlocal joined, earlier
            if worker and worker.bound:
                first, joined = not joined, True
                if first and stage.kind == "chat" and valid_id(worker.remote):
                    # If Nexus itself is cut off now, the user continues this conversation instead of asking again.
                    journal.links[key] = worker.link(journal)
                sent, had = list(waiting), bool(earlier or waiting)
                if had:
                    earlier, waiting[:] = "", []
                    owed()
                    clock.received(sent)
                if first or had and not sent:
                    checkpoint()

        def named():
            """The first message is there. A later one that starts with a title means it."""
            if col.opening is not None:
                worker.untitled = False
                if journal.links.get(key, {}).get("id") == worker.remote:
                    journal.links[key].pop("untitled", None)

        clock.watch, clock.confirmed = accepted, confirmed

        def broken(kind, detail=""):
            """A turn that ended early still used tokens and may have changed files."""
            if col:
                _sum(spent, col.usage)
            return providers.Result(False, kind, detail=detail, usage=spent,
                                    files=list(dict.fromkeys((*files, *(col.files if col else ())))),
                                    started=bool(worker and worker.started))

        try:
            clock.check_cancel()
            if (stage.write or full) and self.validate_access and not self.validate_access():
                raise Interrupted("permission","작업 권한이 변경됐습니다. 실행 계획을 다시 확인하세요.")
            exe = providers.command(name)
            if worker and (worker.pipe.proc.poll() is not None or worker.key != key or worker.exe != exe
                           or worker.cwd != cwd or worker.remote != link.get("id")
                           or worker.interactive != interactive or worker.launch != launch):
                self.close(name)
                worker = None
            if worker:
                if lead:
                    worker.adopt(stage, lead)
                progress("실행 중인 CLI와 대화를 재사용합니다.")
            else:
                if link:
                    progress("저장된 공식 CLI 대화로 이어갑니다.")
                worker = (main.LeadWorker(stage, cwd, exe, link, lead, journal) if lead else
                          Worker(stage, cwd, exe, link, interactive, full, journal, native=native,
                                 questions=self.on_input is not None))
                # Antigravity is asked for a title only with the first request of a chat.
                worker.untitled = (stage.kind == "chat" and (not link or link.get("untitled") is True)
                                   and (name != "agy" or not journal.rounds))
                self.hot[name] = worker
            if name != "codex":
                worker.check_account(journal, status.identity)
            if worker.rpc:
                worker.rpc.connect(clock, journal)
            if lead:
                worker.open(clock)
            # A rejected archived link may have changed the context required.
            if callable(prompt):
                prompt = prompt()
            # Save the identity before work starts. A crash is never an instruction to replay.
            checkpoint()
            denials, usage, parts, limits = [], spent, [], {}
            while True:
                clock.check_cancel()
                col = providers.Collector(name, stage.model, progress, on_message=self.on_message,
                                          on_activity=self.on_activity, on_step=self.on_step, on_draft=self.on_draft,
                                          on_touch=lead.crew.touched if lead and lead.crew else None,
                                          on_title=self.on_title if worker.untitled else None)
                worker.bound = False
                try:
                    late = worker.turn(prompt, clock, col)
                finally:
                    col.steps.close(col.success)
                    named()
                    accepted()
                clock.received(waiting)
                clock.check_cancel()
                out = process.Outcome()
                out.returncode = 0
                # A blocked action fails a helper that could not ask. In a chat, or where the user
                # was asked, the client's own answer says what was left out.
                asked = (stage.kind == "chat" and self.approval is not None
                         or isinstance(worker.rpc, agy_acp.Antigravity))
                result = providers.assessed(col, out, stage.write and not lead and not asked)
                named()  # without an earlier message, the answer itself carried the title
                if (lead or stage.kind == "chat") and col.success and result.kind == "unfinished" and not col.fatal:
                    # The client may finish its work without a closing remark.
                    result.ok, result.kind, result.detail = True, "ok", ""
                limits.update(result.limits)
                result.limits = limits
                if not result.ok:
                    _sum(spent, result.usage)
                    result.usage, col = spent, None
                    result.files = list(dict.fromkeys((*files, *result.files)))
                    return result
                if not valid_id(worker.remote):
                    raise Interrupted("session", "공식 CLI 응답에 대화 번호가 없습니다.")
                worker.model = result.model or worker.model
                journal.links[key] = worker.link(journal)
                files.extend(p for p in result.files if p not in files)
                denials.extend(p for p in result.denials if p not in denials)
                _sum(usage, result.usage)
                echoed = col.shown == result.text.strip()
                col = None
                parts.append(result.text)
                late = list(late)
                reports = lead.crew.settle(clock) if lead and lead.crew and not late else []
                late.extend(reports)
                final = take(True)
                clock.unread.extend(final)
                late.extend(final)
                if late:
                    if lead and echoed:
                        parts.pop()  # already in the conversation as its own message
                    checkpoint()
                    if not reports:
                        progress("이전 응답이 끝나 같은 대화에 남은 추가 요청만 전달합니다.")
                    waiting = [text for text in late if text in clock.unread]
                    prompt = worker.follow(late)
                    continue
                keep = True
                result.files, result.denials, result.usage = files, denials, usage
                result.model = worker.model
                if stage.kind != "review":
                    result.text = "\n\n".join(parts)
                return result
        except KeyboardInterrupt:
            return broken("cancel")
        except Interrupted as exc:
            return broken(exc.kind, one_line(redact(str(exc)), 400))
        except (providers.CliMissing, OSError) as exc:
            return broken("missing", one_line(redact(str(exc))))
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            return broken("unfinished", "CLI의 세션 응답 형식을 확인할 수 없습니다.")
        finally:
            if lead and lead.crew:
                lead.crew.finish(force=not keep)
            if not keep:
                if stage.kind == "chat" and joined and valid_id(worker.remote):
                    # Like the client itself, a stopped turn stays part of the conversation.
                    journal.links[key] = worker.link(journal)
                # What the client never confirmed goes out first when the user continues.
                owed()
                self.close(name, force=True)
            elif worker.pipe.child.alone():
                worker.pipe.scratch.idle()
