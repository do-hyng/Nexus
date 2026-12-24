"""Codex app-server over private stdio. Match every reply to its turn and thread."""
from __future__ import annotations

import re

from . import __version__, approvals, providers
from .process import WINDOWS
from .sessions import digest, path_key
from .transport import Interrupted


def arguments(exe, stage, interactive=False, full=False):
    policy = "on-request" if interactive and approvals.can_prompt(stage) and not full else "never"
    sandbox = "danger-full-access" if full and stage.write else "read-only"
    flags = ['model_provider="openai"', 'chatgpt_base_url="https://chatgpt.com/backend-api/"',
             f'approval_policy="{policy}"', f'sandbox_mode="{sandbox}"', 'sandbox_workspace_write.network_access=false',
             'web_search="live"' if stage.web else 'web_search="disabled"', 'mcp_servers={}',
             'features.apps=false', 'features.plugins=false', 'features.hooks=false', 'features.memories=false',
             'features.multi_agent=false', 'features.skill_mcp_dependency_install=false']
    if WINDOWS:
        flags.append('windows.sandbox="unelevated"')
    return exe + ["app-server", "--stdio", "--forced-login-method", "chatgpt"] + [
        arg for flag in flags for arg in ("-c", flag)]


def _rpc_error(error):
    text = str((error or {}).get("message") or "app-server 오류")
    raise Interrupted(providers.classify_error(text), text)


def _inputs(prompt):
    return [{"type": "text", "text": prompt}]


def _messages(event, col):
    """App-server reuses exec events with camelCase fields."""
    method = event.get("method", "")
    p = event.get("params") or {}
    if method in ("item/started", "item/completed"):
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


def _counts(total):
    return {label: total[k] for k, label in (("inputTokens", "input"), ("outputTokens", "output"),
                                             ("cachedInputTokens", "cached"))
            if type(total.get(k)) is int and total[k] >= 0}


class Codex:
    def __init__(self, worker):
        self.worker = worker
        self.counter = 0

    def send(self, method, params):
        self.counter += 1
        self.worker.pipe.send({"method": method, "id": self.counter, "params": params})
        return self.counter

    def _received(self, clock, turn=None, pending=None):
        msg = clock.receive(self.worker.pipe)
        if "method" in msg and "id" in msg:
            answer = approvals.codex_reply(msg, self.worker, turn, pending or {}, clock)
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

    def connect(self, clock, journal):
        w, st = self.worker, self.worker.stage
        if not w.initialized:
            self.call(clock, "initialize", {"clientInfo": {"name": "nexus_terminal", "version": __version__}})
            w.pipe.send({"method": "initialized", "params": {}})
        account = self.call(clock, "account/read", {"refreshToken": False})
        info = account.get("account") or {}
        user = account.get("userId") or info.get("email")
        if not user or info.get("type") != "chatgpt":
            raise Interrupted("auth", "ChatGPT 구독 계정을 확인할 수 없습니다.")
        w.check_account(journal, digest(str(user) + "\0" + str(info.get("workspaceName") or "")))
        if w.initialized:
            return
        cfg = self.call(clock, "config/read", {"includeLayers": False, "cwd": w.cwd})["config"]
        if (cfg.get("model_provider") != "openai" or cfg.get("openai_base_url")
                or (cfg.get("chatgpt_base_url") or "").rstrip("/") != "https://chatgpt.com/backend-api"
                or "openai" in (cfg.get("model_providers") or {})
                or cfg.get("web_search") != ("live" if st.web else "disabled")):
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
        if w.remote:
            result = self.call(clock, "thread/resume", {**opts, "threadId": w.remote, "excludeTurns": True})
        else:
            result = self.call(clock, "thread/start", {**opts, "ephemeral": False})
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
        w.initialized = True

    def turn(self, prompt, clock, col):
        w = self.worker
        params = {"threadId": w.remote, "input": _inputs(prompt), "model": w.model}
        if w.stage.effort:
            params["effort"] = w.stage.effort
        w.started = True
        request = self.send("turn/start", params)
        turn = None
        pending = {}
        awaiting = {}
        late = []
        total = {}
        ended = False
        col.check_model(w.model)
        while not ended or awaiting:
            if turn and not ended and not col.fatal:
                additions = clock.additions()
                if additions:
                    text = w.follow(additions)
                    steer = self.send("turn/steer", {"threadId": w.remote, "expectedTurnId": turn,
                                                      "input": _inputs(text)})
                    awaiting[steer] = additions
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
                turn = incoming
                continue
            if mid in awaiting:
                batch = awaiting.pop(mid)
                if "error" in ev:
                    # Only a definitive rejection permits sending as a subsequent turn.
                    if re.search(r"no active turn|turn (?:is )?(?:already )?(?:finished|completed)",
                                 str(ev["error"].get("message", "")), re.I):
                        late.extend(batch)
                        continue
                    _rpc_error(ev["error"])
                if ev["result"]["turnId"] != turn:
                    raise Interrupted("session", "Codex 추가 요청의 대상이 달라졌습니다.")
                clock.progress(f"Codex가 현재 작업 중 추가 요청 {len(batch)}건을 접수했습니다.")
                continue
            p = ev.get("params") or {}
            if p.get("threadId") not in (None, w.remote):
                continue
            if ev.get("method") == "turn/started":
                incoming = p["turn"]["id"]
                if turn and turn != incoming:
                    raise Interrupted("session", "다른 Codex 작업이 시작됐습니다.")
                turn = incoming
            if p.get("turnId") and turn and p["turnId"] != turn:
                continue
            if ev.get("method") in ("item/started", "item/completed") and p.get("turnId") == turn:
                item = p.get("item") or {}
                if item.get("id") and item.get("type") in ("commandExecution", "fileChange"):
                    if ev["method"] == "item/started":
                        pending[item["id"]] = item
                    else:
                        pending.pop(item["id"], None)
            if ev.get("method") == "thread/tokenUsage/updated":
                total = _counts((p.get("tokenUsage") or {}).get("total") or {})
            elif ev.get("method") == "turn/completed":
                finished = p["turn"]
                if not turn or finished["id"] != turn:
                    continue
                ended = col.done = True
                col.success = finished["status"] == "completed" and not finished.get("error")
                if not col.success:
                    col.error = str((finished.get("error") or {}).get("message") or finished["status"])
                    break
            else:
                _messages(ev, col)
            if col.fatal:
                break
        col.usage = w.delta(total)
        return late
