"""One owned worker per service. Never guess a remote session or replay a failed turn."""
from __future__ import annotations

import json
import time
import uuid

from . import agy_acp, approvals, codex_rpc, process, providers
from .sessions import digest, valid_id
from .textutil import one_line, redact
from .transport import Clock, Interrupted, Pipe


def key_for(stage, full=False, native=False):
    # A review must never inherit an author's native tools, even on one service.
    spec = [stage.provider, stage.kind, stage.model, stage.effort, stage.write, stage.web]
    if full and stage.write:
        spec.append("full-access")
    elif native and stage.write:
        spec.append("native-review")
    return digest(json.dumps(spec))


def _sum(usage, added):
    for key, value in added.items():
        usage[key] = usage.get(key, 0) + value


class Redirect(Exception):
    """The approved author must handle a new instruction before a fresh review."""


class Worker:
    def __init__(self, stage, cwd, exe, link, interactive=False, full=False, journal=None, *, native=False):
        self.full = bool(full and stage.write)
        self.interactive = bool(interactive and approvals.can_prompt(stage) and not self.full)
        self.native_review = bool(native and self.interactive and stage.write)
        self.stage, self.cwd, self.exe = stage, cwd, exe
        self.key = key_for(stage, self.full, self.native_review)
        self.name = stage.provider
        self.initialized = self.started = False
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
                                          write=stage.write, web=stage.web, prompt="")
            if self.name == "claude":
                argv.remove("--no-session-persistence")
                if self.full:
                    argv[argv.index("--permission-mode")+1] = "bypassPermissions"
                elif self.native_review:
                    argv[argv.index("--permission-mode")+1] = "auto"
                if self.interactive:
                    argv[argv.index("--permission-prompts")+1] = "host"
                    argv += ["--permission-prompt-tool", "stdio"]
                argv += ["--input-format", "stream-json", "--replay-user-messages", "--prompt-suggestions", "false"]
                if self.remote:
                    argv += ["--resume", self.remote]
                else:
                    self.remote = str(uuid.uuid4())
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
        self.pipe = Pipe(argv, cwd, self.name, journal=journal, write=stage.write)

    def bind(self, remote):
        if not valid_id(remote) or self.remote and remote != self.remote:
            raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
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

    def follow(self, texts):
        return ("[작업 중 받은 추가 요청]\n기존 역할과 권한을 유지한다. 이전 작업을 반복하지 말고 "
                "다음 변경 사항을 반영하고 결과를 알려 준다.\n" + "\n\n".join(texts))

    def _claude(self, prompt, clock, col):
        outstanding, echoed = set(), set()
        previous = []
        usage = {}
        ack_deadline = None

        def send(content):
            uid = str(uuid.uuid4())
            outstanding.add(uid)
            self.started = True
            self.pipe.send({"type": "user", "uuid": uid, "parent_tool_use_id": None,
                            "message": {"role": "user", "content": content}})

        send(prompt)
        while True:
            if ack_deadline and time.monotonic() > ack_deadline:
                raise Interrupted("unfinished", "Claude 추가 요청의 수신을 확인하지 못했습니다.")
            additions = clock.additions()
            if additions:
                send(self.follow(additions))
                clock.progress(f"Claude 입력 대기열에 추가 요청 {len(additions)}건을 전달했습니다.")
            ev = clock.receive(self.pipe)
            if not ev:
                continue
            kind = ev.get("type")
            if kind == "control_request":
                self.pipe.send(approvals.claude_reply(ev, self, clock))
                continue
            if kind == "user" and ev.get("isReplay") and ev.get("uuid") in outstanding:
                echoed.add(ev["uuid"])
                ack_deadline = None
            if kind == "system" and ev.get("subtype") == "init" or kind == "result" and not ev.get("is_error"):
                self.bind(ev.get("session_id"))
            if kind == "assistant" and ev.get("session_id") and ev["session_id"] != self.remote:
                raise Interrupted("session", "공식 CLI가 다른 대화 번호를 보냈습니다.")
            col._claude(ev)
            if col.fatal:
                return []
            if kind != "result":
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
                    seen = True
            col._agy(ev)
        if col.success and not seen:
            raise Interrupted("session", "Antigravity 대화 번호가 없습니다.")
        col.usage = self.delta(col.usage)
        return waiting

    def turn(self, prompt, clock, col):
        if self.rpc:
            return self.rpc.turn(prompt, clock, col)
        if self.name == "claude":
            return self._claude(prompt, clock, col)
        return self._agy(prompt, clock, col)


class Pool:
    def __init__(self):
        self.hot = {}
        self.approval = None
        self.full_access = False
        self.native_review = False
        self.validate_access = None
        self.on_message = None
        self.on_activity = None

    def close(self, provider=None, force=False):
        for name in list(self.hot):
            if provider is None or provider == name:
                self.hot.pop(name).pipe.close(force)

    def uses_native_review(self, stage):
        # Child processes may make decisions without consulting the host. Never
        # reuse their sessions for a stricter run, a review or the terminal.
        return bool(self.native_review and self.approval and stage.write and not self.full_access)

    def run(self, stage, cwd, journal, status, prompt, progress, timeout, take, checkpoint, cancelled=None):
        clock = Clock(timeout, progress, take, cancelled)
        full = bool(self.full_access and stage.write)
        native = self.uses_native_review(stage)
        name, key = stage.provider, key_for(stage, full, native)
        interactive = bool(self.approval and approvals.can_prompt(stage) and not full)
        if interactive:
            clock.approval = self.approval
        worker = self.hot.get(name)
        link = journal.links.get(key, {})
        keep = False
        try:
            clock.check_cancel()
            if stage.write and self.validate_access and not self.validate_access():
                raise Interrupted("permission","작업 권한이 변경됐습니다. 실행 계획을 다시 확인하세요.")
            exe = providers.command(name)
            if worker and (worker.pipe.proc.poll() is not None or worker.key != key or worker.exe != exe
                           or worker.cwd != cwd or worker.remote != link.get("id")
                           or worker.interactive != interactive):
                self.close(name)
                worker = None
            if worker:
                worker.started = False
                progress("실행 중인 CLI와 대화를 재사용합니다.")
            else:
                if link:
                    progress("저장된 공식 CLI 대화로 이어갑니다.")
                worker = Worker(stage, cwd, exe, link, interactive, full, journal, native=native)
                self.hot[name] = worker
            if name != "codex":
                worker.check_account(journal, status.identity)
            if worker.rpc:
                worker.rpc.connect(clock, journal)
            # Save the identity before work starts. A crash is never an instruction to replay.
            checkpoint()
            files, denials, usage, parts, limits = [], [], {}, [], {}
            while True:
                clock.check_cancel()
                col = providers.Collector(name, stage.model, progress, on_message=self.on_message,
                                          on_activity=self.on_activity)
                late = worker.turn(prompt, clock, col)
                clock.check_cancel()
                out = process.Outcome()
                out.returncode = 0
                result = providers.assessed(col, out, stage.write)
                limits.update(result.limits)
                result.limits = limits
                if not result.ok:
                    return result
                if not valid_id(worker.remote):
                    raise Interrupted("session", "공식 CLI 응답에 대화 번호가 없습니다.")
                worker.model = result.model or worker.model
                journal.links[key] = {"id": worker.remote, "round": journal.rounds + 1,
                                      "model": worker.model, "total": worker.total}
                files.extend(p for p in result.files if p not in files)
                denials.extend(p for p in result.denials if p not in denials)
                _sum(usage, result.usage)
                parts.append(result.text)
                late.extend(take(True))
                if late:
                    checkpoint()
                    progress("이전 응답이 끝나 같은 대화에 남은 추가 요청만 전달합니다.")
                    prompt = worker.follow(late)
                    continue
                keep = True
                result.files, result.denials, result.usage = files, denials, usage
                result.model = worker.model
                if stage.kind != "review":
                    result.text = "\n\n".join(parts)
                return result
        except KeyboardInterrupt:
            return providers.Result(False, "cancel", started=bool(worker and worker.started))
        except Interrupted as exc:
            return providers.Result(False, exc.kind, detail=one_line(redact(str(exc)), 400),
                                    started=bool(worker and worker.started))
        except (providers.CliMissing, OSError) as exc:
            return providers.Result(False, "missing", detail=one_line(redact(str(exc))),
                                    started=bool(worker and worker.started))
        except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
            return providers.Result(False, "unfinished", detail="CLI의 세션 응답 형식을 확인할 수 없습니다.",
                                    started=bool(worker and worker.started))
        finally:
            if not keep:
                self.close(name, force=True)
            elif worker.pipe.child.alone():
                worker.pipe.scratch.idle()
