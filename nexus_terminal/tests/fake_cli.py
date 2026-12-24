"""Offline stand-in for codex / claude / agy. Copied as <provider>.py by the tests.

``state.json`` beside it selects behavior; every call writes its own file in ``calls`` (probes run in parallel).
"""
import json
import os
import subprocess
import sys
import time
import queue
import threading
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = os.path.splitext(os.path.basename(__file__))[0]
ARGS = sys.argv[1:]
sys.stdout.reconfigure(encoding="utf-8")


def log(**extra):
    folder = os.path.join(HERE, "calls")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{time.time_ns()}-{os.getpid()}.json")
    with open(path + ".tmp", "x", encoding="utf-8") as fh:
        fh.write(json.dumps({"name": NAME, "args": ARGS, "cwd": os.getcwd(), "env": sorted(os.environ), **extra}) + "\n")
    os.replace(path + ".tmp", path)


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


try:
    with open(os.path.join(HERE, "state.json"), encoding="utf-8") as fh:
        STATE = json.load(fh).get(NAME, {})
except FileNotFoundError:
    STATE = {}
AUTH = STATE.get("auth", "ok")
MODE = STATE.get("mode", "ok")

VERSION_FILE = os.path.join(HERE, NAME + ".version")
VERSION = open(VERSION_FILE).read() if os.path.exists(VERSION_FILE) else "1.9.0"
LATEST = STATE.get("latest", "1.10.0")
if ARGS == ["--version"]:
    print(f"{VERSION} (Claude Code)" if NAME == "claude" else f"{NAME}-cli {VERSION}")
    sys.exit(0)
if ARGS == ["doctor", "--json"]:
    log()
    emit({"checks": {"updates.status": {"details": {"latest version": LATEST} if LATEST else {}}}})
    sys.exit(1)  # an unrelated failed check must not matter
if ARGS == ["update"]:
    log()
    if MODE == "badupdate":
        sys.exit(1)
    with open(VERSION_FILE, "w") as fh:
        fh.write(LATEST)
    print("OFFICIAL UPDATER", flush=True)
    sys.exit(0)
if ARGS[:2] == ["login", "status"] or ARGS[:2] == ["login", "--status"]:
    log()
    if NAME == "codex":
        print({"ok": "Logged in using ChatGPT", "api": "Logged in using an API key - sk-abcdefghijk",
               "none": "Not logged in"}[AUTH])
    else:
        print({"ok": "Signed in as " + STATE.get("user", "someone") + "@example.com (Google OAuth).", "api": "Signed in with API key",
               "none": "Not signed in"}[AUTH])
    sys.exit(1 if AUTH == "none" else 0)
if ARGS[:2] == ["auth", "status"]:
    log()
    emit({"loggedIn": AUTH != "none", "authMethod": {"ok": "claude.ai", "api": "api_key", "none": "none"}[AUTH],
          "apiProvider": "firstParty", "email": STATE.get("user", "someone") + "@example.com", "orgName": "Secret Org"})
    sys.exit(1 if AUTH == "none" else 0)
if ARGS[:1] == ["login"] or ARGS[:2] == ["auth", "login"]:
    log()
    print("OFFICIAL LOGIN UI", flush=True)
    sys.exit(0)
if NAME == "claude" and ARGS[:2] == ["-p", "/usage"]:
    assert ARGS[ARGS.index("--max-turns")+1] == "0" and ARGS[ARGS.index("--tools")+1] == ""
    assert ARGS[ARGS.index("--permission-prompts")+1] == "none" and ARGS[ARGS.index("--setting-sources")+1] == ""
    assert all(k in ARGS for k in ("--safe-mode", "--strict-mcp-config", "--no-session-persistence", "--no-chrome"))
    log(metadata="usage")
    emit({"type": "result", "subtype": "success", "local_command": "usage", "is_error": False,
          "num_turns": 0, "duration_api_ms": 0, "total_cost_usd": 0, "modelUsage": {},
          "usage": dict.fromkeys(("input_tokens", "output_tokens", "cache_read_input_tokens",
                                  "cache_creation_input_tokens"), 0),
          "result": STATE.get("quota", "Current session: 15% used\nCurrent week (all models): 83% used")})
    sys.exit(0)
if NAME == "claude" and "--print" in ARGS and "--safe-mode" in ARGS:
    frame = json.load(sys.stdin)
    assert frame["type"] == "control_request" and frame["request"]["subtype"] == "initialize"
    assert ARGS[ARGS.index("--tools")+1] == "" and "--no-session-persistence" in ARGS
    log()
    rows = [{"value": m, "resolvedModel": f"claude-{m}-9-9", "displayName": m.title() + " 9.9",
             "supportedEffortLevels": ["low", "medium", "high", "xhigh", "max"]}
            for m in ("opus", "sonnet", "haiku", "fable")]
    emit({"type": "control_response", "response": {"request_id": frame["request_id"], "subtype": "success",
          "response": {"models": rows}}})
    sys.exit(0)
if ARGS == ["debug", "models"]:
    log()
    levels = [{"effort": e} for e in ("low", "medium", "high", "xhigh")]
    emit({"models": [
        {"slug": "gpt-mini", "description": "Fast and affordable model for easier tasks.", "priority": 9,
         "visibility": "list", "supported_reasoning_levels": levels[:2]},
        {"slug": "gpt-top", "display_name": "GPT Top", "description": "Our most capable model.", "priority": 1,
         "visibility": "list", "supported_reasoning_levels": levels + [{"effort": e} for e in ("max", "ultra", "persistent")]},
        {"slug": "gpt-prev", "description": "Previous generation model for everyday work.", "priority": 2,
         "visibility": "list", "supported_reasoning_levels": levels},
        {"slug": "gpt-mid", "description": "Go-to model for everyday work.", "priority": 3, "visibility": "list",
         "supported_reasoning_levels": levels}]})
    sys.exit(0)
if NAME == "agy" and ARGS == ["usage", "--json"]:
    log(metadata="usage")
    emit(STATE.get("limits", {"command": {"data": {"groups": []}}}))
    sys.exit(0)
if ARGS == ["models"]:
    log()
    print("Fetching available models...")
    for level in ("high", "medium", "low"):
        print(f"gemini-9-pro-{level}\tGemini Pro ({level})")
    print("claude-opus-9-high\tClaude Opus 9 (High)")
    sys.exit(0)

# --- persistent protocols ---
def claude_id(model):
    return model if model.startswith("claude-") else f"claude-{model}-9-9"


def response(prompt):
    text = STATE.get("text", f"{NAME} 답변 \x1b[31m빨강\x1b[0m")
    if "NEXUS_VERDICT" in prompt.split("[앞 단계 결과")[0].split("[이전 대화")[0]:
        first = STATE.get("verdict", "PASS")
        text += "\nNEXUS_VERDICT: " + (STATE.get("final", first) if "[역할: 최종 확인" in prompt else first)
    return text


def reader(inbox):
    try:
        while data := os.read(sys.stdin.fileno(), 8192):
            reader.buf += data
            while b"\n" in reader.buf:
                line, reader.buf = reader.buf.split(b"\n", 1)
                inbox.put(json.loads(line))
    except OSError:
        pass
    finally:
        inbox.put(None)


reader.buf = b""
QUOTA = "You've hit your usage limit for someone@example.com"


def run_live():
    incoming = queue.Queue()
    claude_writes = ("--permission-mode" in ARGS and
                     ARGS[ARGS.index("--permission-mode") + 1] in ("acceptEdits", "auto"))
    threading.Thread(target=reader, args=(incoming,), daemon=True).start()
    sid = str(uuid.uuid4())
    model = ARGS[ARGS.index("--model") + 1] if "--model" in ARGS else "default"
    for switch in ("--conversation", "--resume", "--session-id"):
        if switch in ARGS:
            sid = ARGS[ARGS.index(switch) + 1]
    if MODE == "badid":
        sid = str(uuid.uuid4())
    count = 0
    while True:
        msg = incoming.get()
        if not msg:
            break
        if NAME == "codex":
            method, params = msg.get("method"), msg.get("params", {})
            if "id" not in msg:
                continue
            if method == "initialize":
                emit({"id": msg["id"], "result": {}})
                continue
            if method == "account/rateLimits/read":
                log(metadata="usage")
                emit({"id": msg["id"], "result": STATE.get("limits", {"rateLimits": {}})})
                continue
            if method == "account/read":
                emit({"id": msg["id"], "result": {"account": {"type": "chatgpt"},
                                                   "userId": STATE.get("user", "fake_account")}})
                continue
            if method == "config/read":
                emit({"id": msg["id"], "result": {"config": {"model_provider": "openai",
                      "chatgpt_base_url": "https://chatgpt.com/backend-api",
                      "web_search": "live" if 'web_search="live"' in ARGS else "disabled"}}})
                continue
            if method in ("thread/start", "thread/resume"):
                if method == "thread/resume" and MODE != "badid":
                    sid = params["threadId"]
                model = params.get("model", "gpt-top")
                reviewer = params.get("approvalsReviewer", "user")
                log(connect=method, sid=sid, scope=params["sandbox"], policy=params["approvalPolicy"], reviewer=reviewer,
                    effort=params["config"].get("model_reasoning_effort"))
                sandbox = ({"type":"dangerFullAccess"} if params["sandbox"]=="danger-full-access" else
                           {"type":"workspaceWrite" if params["sandbox"]=="workspace-write" else "readOnly",
                            "networkAccess":MODE=="network"})
                emit({"id": msg["id"], "result": {"model": "gpt-other" if MODE == "switch" else model,
                      "modelProvider": "openai", "approvalPolicy": params["approvalPolicy"], "thread": {"id": sid, "cwd": os.getcwd()},
                      "sandbox": sandbox, "approvalsReviewer": STATE.get("reviewer", reviewer),
                      "reasoningEffort": params["config"].get("model_reasoning_effort")}})
                continue
            if method != "turn/start":
                raise ValueError(method)
            prompt = params["input"][0]["text"]
            log(prompt=prompt, pid=os.getpid(), sid=sid)
            turn = str(uuid.uuid4())
            context = {"threadId": sid, "turnId": turn}
            emit({"id": msg["id"], "result": {"turn": {"id": turn}}})
            emit({"method": "turn/started", "params": {"threadId": sid, "turn": {"id": turn}}})
        else:
            prompt = msg["message"]["content"]
            log(prompt=prompt, pid=os.getpid(), sid=sid)
            if NAME == "claude":
                ids = [msg["uuid"]]
                emit({"type": "system", "subtype": "init", "session_id": sid,
                      "apiKeySource": "ANTHROPIC_API_KEY" if MODE == "paid" else "none",
                      "model": "claude-other-1" if MODE == "switch" else claude_id(model)})
                emit({"type": "user", "uuid": ids[0], "isReplay": True, "session_id": sid})
            else:
                emit({"event": "init", "conversation_id": sid, "init": {"model": model}})
        count += 1
        if note := STATE.get("update"):
            if NAME == "codex":
                for item in ({"type": "reasoning", "text": "hidden reasoning"},
                             {"type": "agentMessage", "phase": "commentary", "text": note}):
                    emit({"method": "item/completed", "params": {**context, "item": item}})
                emit({"method": "item/completed", "params": {**context, "turnId": "other", "item":
                      {"type": "agentMessage", "text": "foreign conversation"}}})
            elif NAME == "claude":
                emit({"type": "assistant", "session_id": sid, "parent_tool_use_id": "nested",
                      "message": {"content": [{"type": "text", "text": "child text"}]}})
                emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model),
                      "content": [{"type": "thinking", "thinking": "private thought"},
                                  {"type": "text", "text": note},
                                  {"type": "tool_use", "name": "Read", "input": {"file_path": "raw-command"}}]}})
            else:
                for kind, delta, state in (("thinking", "private thought", "DONE"),
                                           ("agent_response", note[:3], "ACTIVE"),
                                           ("agent_response", note[3:], "DONE")):
                    emit({"event": "step_update", "step_update": {"conversation_id": sid,
                          "step_type": kind, "step_index": 2, "text_delta": delta, "state": state}})
        if MODE=="ask" and NAME in {"claude","codex"}:
            if NAME=="claude":
                assert ARGS[ARGS.index("--permission-prompts")+1]=="host"
                emit({"type":"control_request","request_id":"approval-a","session_id":sid,
                      "request":{"subtype":"can_use_tool","tool_name":"PowerShell",
                                 "tool_use_id":"call-1","input":{"command":"Get-Date"}}})
                packet=incoming.get(timeout=10)
                assert packet["type"]=="control_response" and packet["response"]["request_id"]=="approval-a"
                answer=packet["response"]["response"]
                assert "updatedPermissions" not in answer
                if answer["behavior"]=="allow":
                    assert answer["updatedInput"]=={"command":"Get-Date"}
                log(permission=answer["behavior"])
            else:
                emit({"method":"item/commandExecution/requestApproval","id":"approval-b",
                      "params":{**context,"command":"Get-Date","cwd":os.getcwd(),"itemId":"item-1"}})
                packet=incoming.get(timeout=10)
                assert packet["id"]=="approval-b"
                log(permission=packet["result"]["decision"])
        if MODE == "workspace-test" and NAME == "claude" and claude_writes:
            from pathlib import Path
            output = Path.cwd() / "self-intro"
            tests = Path.cwd() / "self-intro-test"
            output.mkdir(exist_ok=True)
            tests.mkdir(exist_ok=True)
            source = output / "index.html"
            source.write_text("<!doctype html><title>Workspace example</title>", encoding="utf8")
            for device in ("mobile", "desktop"):
                for section in ("hero", "skills", "story", "about", "contact"):
                    (tests / f"{device}-{section}.png").write_bytes(b"simulated capture")
            # A browser subprocess writes these without reporting them to the CLI.
            temp = Path(os.environ["TEMP"])
            if not temp.name.startswith("claude-") or temp.parent.name != ".nexus-tmp":
                raise ValueError("Expected an isolated temporary area")
            browser = temp / "cdp-test" / "Default"
            browser.mkdir(parents=True, exist_ok=True)
            (browser / "Preferences").write_text("{}")
            (temp / "scratch.tmp").write_text("worker state")
            log(scratch=str(temp), native_temp=os.environ.get("CLAUDE_CODE_TMPDIR"))
            emit({"type":"assistant","message":{"model":claude_id(model),"content":[
                {"type":"tool_use","name":"Write","input":{"file_path":"self-intro/index.html"}}]}})
        if MODE == "desktop-repair" and NAME == "claude" and claude_writes:
            from pathlib import Path
            page = Path.cwd() / "자기소개.html"
            if not page.exists():
                page.write_bytes(b"<html>draft</html>".ljust(7868))
                emit({"type":"assistant","message":{"model":claude_id(model),"content":[
                    {"type":"tool_use","name":"Write","input":{"file_path":str(page)}}]}})
            else:
                # A shell edit, unlike Write/Edit, does not include a structured change list.
                emit({"type":"assistant","message":{"model":claude_id(model),"content":[
                    {"type":"tool_use","name":"Bash","input":{"command":"node repair.js"}}]}})
                page.write_bytes(b"<html>final</html>".ljust(8714))
        if MODE=="desktop-copy" and NAME=="claude" and (claude_writes or "bypassPermissions" in ARGS):
            dest=os.path.join(os.getcwd(),"자기소개.html")
            if STATE.get("separate_revisions"):
                revision = 1
                while os.path.exists(dest):
                    revision += 1
                    dest = os.path.join(os.getcwd(), f"자기소개-{revision}.html")
            with open(dest,"w",encoding="utf8") as h:
                h.write("<!doctype html><title>Nexus local fixture</title>")
                if STATE.get("separate_revisions"):
                    h.write(f"<h1>Revision {revision}</h1>")
            emit({"type":"assistant","message":{"model":claude_id(model),"content":[
                {"type":"tool_use","name":"Write","input":{"file_path":dest}}]}})
        if MODE == "noend":
            break
        if MODE == "tree":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            with open(os.path.join(HERE, "grandchild.pid"), "w") as fh:
                fh.write(str(child.pid))
        if MODE in ("hang", "tree"):
            time.sleep(60)
        # For live steering, synchronize with input instead of racing a fixed sleep on busy runners.
        await_addition = MODE == "await_addition" and count == 1
        until = time.monotonic() + (10 if await_addition else STATE.get("delay", 0))
        if NAME == "agy" or MODE == "queued":
            time.sleep(max(0, until - time.monotonic()))
        while time.monotonic() < until:
            try:
                extra = incoming.get(timeout=max(0, until - time.monotonic()))
            except queue.Empty:
                break
            if not extra:
                return
            if NAME == "codex":
                assert extra["method"] == "turn/steer" and extra["params"]["expectedTurnId"] == turn
                detail = extra["params"]["input"][0]["text"]
                emit({"id": extra["id"], "result": {"turnId": turn}})
            else:
                ids.append(extra["uuid"])
                emit({"type": "user", "uuid": ids[-1], "isReplay": True, "session_id": sid})
                detail = extra["message"]["content"]
            log(addition=detail, pid=os.getpid(), sid=sid)
            if await_addition:
                break
        text = response(prompt)
        if NAME == "codex":
            emit({"method": "item/completed", "params": {**context, "item": {"type": "agentMessage", "text": text}}})
            emit({"method": "thread/tokenUsage/updated", "params": {**context, "tokenUsage": {
                  "total": {"inputTokens": 120 * count, "cachedInputTokens": 90 * count, "outputTokens": 9 * count}}}})
            emit({"method": "turn/completed", "params": {"threadId": sid, "turn": {"id": turn,
                  "status": "failed" if MODE == "quota" else "completed",
                  "error": {"message": QUOTA} if MODE == "quota" else None}}})
        elif NAME == "claude":
            if STATE.get("update"):
                emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model),
                      "content": [{"type": "text", "text": text}]}})
            for info in STATE.get("limit_events", []):
                emit({"type": "rate_limit_event", "rate_limit_info": info})
            denied = [{"tool_name": "Bash", "tool_input": {"command": "npm test"}}] if MODE == "denied" else []
            if not denied and claude_writes and MODE not in ("desktop-copy", "workspace-test", "desktop-repair"):
                emit({"type": "assistant", "message": {"model": claude_id(model), "content": [
                    {"type": "tool_use", "name": "Write", "input": {"file_path": "app.py"}}]}})
            emit({"type": "result", "subtype": "success", "is_error": MODE == "quota", "session_id": sid,
                  "result": QUOTA if MODE == "quota" else text, "permission_denials": denied,
                  "user_message_uuids": ids if MODE != "mismatch" else ["foreign"], "usage": {
                  "input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 90, "output_tokens": 9}})
        else:
            emit({"event": "result", "result": {"status": "ERROR" if MODE == "quota" else "SUCCESS",
                  "error": {"message": QUOTA} if MODE == "quota" else None, "conversation_id": sid,
                  "response": text, "usage": {"input_tokens": 30 * count, "cache_read_tokens": 90 * count,
                                               "output_tokens": 9 * count}}})


def run_acp():
    """Offline ACP peer. Exercise the wire decisions, including provider-only options."""
    incoming = queue.Queue()
    threading.Thread(target=reader, args=(incoming,), daemon=True).start()
    sid = str(uuid.uuid4())
    model = ARGS[ARGS.index("--model")+1] if "--model" in ARGS else "default"
    policy = json.loads(ARGS[ARGS.index("--settings")+1])
    assert not policy["allowNonWorkspaceAccess"] and not policy["useG1Credits"]
    assert "--dangerously-skip-permissions" not in ARGS and "--input-format" not in ARGS
    writing = "--mode" in ARGS
    mode = ARGS[ARGS.index("--mode")+1] if writing else "default"
    if mode == "auto":
        assert "--sandbox" in ARGS
        assert all("command(*)" not in rules for rules in policy["permissions"].values())
    else:
        assert "command(*)" in policy["permissions"]["ask" if writing else "deny"]
    mode = STATE.get("actual_mode", mode)
    effort = ARGS[ARGS.index("--effort")+1] if "--effort" in ARGS else ""

    def update(event, **fields):
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid,
              "update": {"sessionUpdate": event, **fields}}})

    while msg := incoming.get():
        method, params = msg["method"], msg["params"]
        out = {"jsonrpc": "2.0", "id": msg.get("id")}
        if method == "initialize":
            assert params["protocolVersion"] == 1 and not params["clientCapabilities"]
            result = {"protocolVersion": 1, "agentCapabilities": {
                "loadSession": True, "sessionCapabilities": {"resume": {}}}}
        elif method in ("session/new", "session/resume", "session/load"):
            if MODE != "badid":
                sid = params.get("sessionId", sid)
            log(connect=method, sid=sid, scope=mode)
            options = [{"id": "mode", "type": "select", "currentValue": "auto" if MODE == "unsafe" else mode},
                       {"id": "model", "type": "select", "currentValue": "other" if MODE == "switch" else model}]
            if MODE == "split" and effort:
                options[1]["currentValue"] = model.removesuffix("-" + effort)
                options.append({"id": "thought_level", "type": "select", "currentValue": effort})
            result = {"sessionId": sid, "configOptions": options}
        elif method == "session/prompt":
            assert params["sessionId"] == sid
            prompt = params["prompt"][0]["text"]
            log(prompt=prompt, sid=sid, pid=os.getpid())
            note = STATE.get("update", "")
            if note:
                update("agent_thought_chunk", content={"type": "text", "text": "private thought"})
                emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "foreign",
                      "update": {"sessionUpdate": "agent_message_chunk", "content":
                                 {"type": "text", "text": "foreign conversation"}}}})
                for part in (note[:3], note[3:]):
                    update("agent_message_chunk", content={"type": "text", "text": part})
                update("tool_call", toolCallId="read-1", kind="read", rawInput={"path": "raw-command"})
            if MODE in ("ask", "foreign", "always"):
                ident = str(uuid.uuid4())
                update("tool_call", toolCallId=ident, kind="execute", rawInput={"CommandLine": "Get-Date"})
                choices = [{"kind": "allow_always", "optionId": "all", "name": "Remember"},
                           {"kind": "reject_once", "optionId": "no", "name": "Reject"}]
                if MODE != "always":
                    choices.append({"kind": "allow_once", "optionId": "ok", "name": "Allow once"})
                emit({"jsonrpc": "2.0", "id": ident, "method": "session/request_permission",
                      "params": {"sessionId": "other" if MODE == "foreign" else sid,
                                 "toolCall": {"toolCallId": ident}, "options": choices}})
                answer = incoming.get(timeout=10)
                assert answer["id"] == ident
                choice = answer["result"]["outcome"]
                log(permission=choice.get("optionId", choice["outcome"]))
            if MODE == "quota":
                emit({**out, "error": {"code": -32001, "message": QUOTA}})
                continue
            if MODE == "noend":
                return
            time.sleep(60 if MODE == "hang" else STATE.get("delay", 0))
            if writing:
                update("tool_call", toolCallId=str(uuid.uuid4()), kind="edit", status="completed",
                       locations=[{"path": "app.py"}])
            update("agent_message_chunk", content={"type": "text", "text": ("\n\n" if note else "") + response(prompt)})
            result = {"stopReason": "end_turn", "usage": {
                      "inputTokens": 120, "cachedReadTokens": 90, "outputTokens": 9}}
        elif method == "session/cancel":
            return
        else:
            raise ValueError(method)
        emit({**out, "result": result})


if NAME == "agy" and "acp" in ARGS:
    run_acp()
    sys.exit(0)
if ARGS[:1] == ["app-server"] or "--input-format" in ARGS:
    run_live()
    sys.exit(0)

# --- one turn ---
KEEP_OPEN = NAME == "agy"
raw = sys.stdin.buffer.readline() if KEEP_OPEN else sys.stdin.buffer.read()
prompt = json.loads(raw)["message"]["content"] if KEEP_OPEN else raw.decode("utf-8")
log(prompt=prompt)
model = ARGS[ARGS.index("-m" if NAME == "codex" else "--model") + 1] if (
    "-m" in ARGS or "--model" in ARGS) else "default"
if NAME == "claude":
    emit({"type": "system", "subtype": "init", "apiKeySource": "ANTHROPIC_API_KEY" if MODE == "paid" else "none",
          "model": "claude-other-1" if MODE == "switch" else claude_id(model)})
elif NAME == "agy":
    emit({"event": "init", "init": {"model": model}})
else:
    emit({"type": "thread.started"})

if MODE in ("hang", "tree"):
    if MODE == "tree":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        with open(os.path.join(HERE, "grandchild.pid"), "w") as fh:
            fh.write(str(child.pid))
    if NAME == "codex":
        emit({"type": "item.started", "item": {"type": "command_execution", "command": "started"}})
    time.sleep(60)
if MODE == "noend":
    sys.exit(0)
if MODE == "quota":
    message = "You've hit your usage limit for someone@example.com"
    if NAME == "codex":
        emit({"type": "turn.failed", "error": {"message": message}})
    elif NAME == "claude":
        emit({"type": "result", "subtype": "success", "is_error": True, "result": message})
    else:
        emit({"event": "result", "result": {"status": "ERROR", "error": {"message": message}}})
    sys.exit(1)

text = STATE.get("text", f"{NAME} 답변 \x1b[31m빨강\x1b[0m")
if "NEXUS_VERDICT" in prompt.split("[앞 단계 결과")[0].split("[이전 대화")[0]:
    first = STATE.get("verdict", "PASS")
    text += "\nNEXUS_VERDICT: " + (STATE.get("final", first) if "[역할: 최종 확인" in prompt else first)
if NAME == "codex":
    emit({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
    emit({"type": "turn.completed", "usage": {}})
elif NAME == "claude":
    denials = [{"tool_name": "Bash", "tool_input": {"command": "npm test"}}] if MODE == "denied" else []
    if not denials and "acceptEdits" in ARGS:
        emit({"type": "assistant", "message": {"model": claude_id(model), "content": [
            {"type": "tool_use", "name": "Write", "input": {"file_path": "app.py"}}]}})
    emit({"type": "result", "subtype": "success", "is_error": False, "result": text, "permission_denials": denials})
else:
    emit({"event": "result", "result": {"status": "SUCCESS", "response": text}})
    sys.stdin.buffer.read()  # like the real CLI: exits once stdin closes
