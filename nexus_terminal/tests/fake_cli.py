"""Offline stand-in for codex / claude / agy. Copied as <provider>.py by the tests.

``state.json`` beside it selects behavior; every call writes its own file in ``calls`` (probes run in parallel).
"""
import base64
import json
import os
import subprocess
import sys
import time
import queue
import re
import threading
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = os.path.splitext(os.path.basename(__file__))[0]
ARGS = sys.argv[1:]
HOLD = 60  # Safety limit while the test acts on a running client.
sys.stdout.reconfigure(encoding="utf-8")


def log(**extra):
    folder = os.path.join(HERE, "calls")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{time.time_ns()}-{os.getpid()}.json")
    with open(path + ".tmp", "x", encoding="utf-8") as fh:
        fh.write(json.dumps({"name": NAME, "at": time.time(), "args": ARGS, "cwd": os.getcwd(), "env": sorted(os.environ), **extra}) + "\n")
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
if ARGS in (["--help"], ["app-server", "--help"], ["acp", "--help"]):
    switches = {
        "codex": "--stdio --forced-login-method",
        "claude": ("--input-format --output-format --permission-mode --permission-prompts --settings --model --effort "
                   "--permission-prompt-tool --mcp-config --strict-mcp-config --tools --append-system-prompt "
                   "--replay-user-messages --include-partial-messages --prompt-suggestions"),
        "agy": ("--gemini-dir --disable-telemetry --sandbox --dangerously-skip-permissions" if ARGS[0] == "acp"
                else "--input-format --output-format --settings --mode --model --effort --dangerously-skip-permissions"),
    }[NAME]
    print("Usage:", NAME, *ARGS[:-1])
    for flag in switches.split():
        if flag not in STATE.get("omit", []):
            print("  " + flag)
    sys.exit(0)
if ARGS == ["--version"]:
    print(f"{VERSION} (Claude Code)" if NAME == "claude" else f"{NAME}-cli {VERSION}")
    sys.exit(0)
if NAME == "agy" and ARGS[:2] == ["conversations", "clean"]:
    log(tidy="clean", sid=ARGS[-1])
    os.remove(os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli", "conversations", ARGS[-1] + ".db"))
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
          "response": {"models": STATE.get("catalog", rows)}}})
    sys.exit(0)
if ARGS == ["debug", "models"]:
    log()
    if STATE.get("lists_fail"):
        sys.exit(1)
    if "catalog" in STATE:
        emit({"models": STATE["catalog"]})
        sys.exit(0)
    levels = [{"effort": e} for e in ("low", "medium", "high", "xhigh")]
    opens = {"supports_search_tool": True, "tool_mode": "code_mode_only"}
    emit({"models": [{**opens, **row, **STATE.get("listed", {}).get(row["slug"], {})} for row in (
        {"slug": "gpt-mini", "description": "Fast and affordable model for easier tasks.", "priority": 9,
         "visibility": "list", "supported_reasoning_levels": levels[:2]},
        {"slug": "gpt-top", "display_name": "GPT Top", "description": "Our most capable model.", "priority": 1,
         "visibility": "list", "supported_reasoning_levels": levels + [{"effort": e} for e in ("max", "ultra", "persistent")]},
        {"slug": "gpt-prev", "description": "Previous generation model for everyday work.", "priority": 2,
         "visibility": "list", "supported_reasoning_levels": levels},
        {"slug": "gpt-mid", "description": "Go-to model for everyday work.", "priority": 3, "visibility": "list",
         "supported_reasoning_levels": levels})]})
    sys.exit(0)
if NAME == "agy" and ARGS == ["usage", "--json"]:
    log(metadata="usage")
    emit(STATE.get("limits", {"command": {"data": {"groups": []}}}))
    sys.exit(0)
if ARGS == ["models"]:
    log()
    print("Fetching available models...")
    if "catalog" in STATE:
        print(*STATE["catalog"], sep="\n")
        sys.exit(0)
    for level in ("high", "medium", "low"):
        print(f"gemini-9-pro-{level}\tGemini Pro ({level})")
    print("claude-opus-9-high\tClaude Opus 9 (High)")
    sys.exit(0)

# --- persistent protocols ---
def claude_id(model):
    return model if model.startswith("claude-") else f"claude-{model}-9-9"


def next_turn(count):
    """Each nested then changes the response for the next prompt and stays in effect until changed."""
    global MODE
    if count >= 2 and "then" in STATE:
        STATE.update(STATE.pop("then"))
        MODE = STATE.get("mode", "ok")


def response(prompt):
    if STATE.get("helper_answer") and "[Your part]" in prompt:
        return STATE["helper_answer"]
    if NAME == "claude" and (name := STATE.get("command_file")):
        command, _, args = prompt.partition(" ")
        if command == "/" + name:
            with open(os.path.join(".claude", "commands", name + ".md"), encoding="utf-8") as file:
                text = file.read().replace("$ARGUMENTS", args)
            log(expanded=text)
            return text
    if STATE.get("question") and "[The user's answers]" not in prompt:
        return STATE["question"]
    if STATE.get("second") and "[The user's answers]\nstep one" in prompt:
        return STATE["second"]
    return STATE.get("text", f"{NAME} 답변 \x1b[31m빨강\x1b[0m")


def codex_writing(context, text):
    ident = str(uuid.uuid4())
    emit({"method": "item/started", "params": {**context, "item": {
        "type": "agentMessage", "id": ident, "phase": "commentary" if STATE.get("update") else "final_answer", "text": ""}}})
    for part in (text[:3], text[3:]):
        emit({"method": "item/agentMessage/delta", "params": {**context, "itemId": ident, "delta": part}})
    return ident


def taken(context, text, item="userMessage", **more):
    """The real Codex shows what it has put into its conversation: a message, or a tool call with its result."""
    content = {"content": [{"type": "text", "text": text}]} if item == "userMessage" else {
        "contentItems": [{"type": "inputText", "text": text}]}
    if not STATE.get("silent_receipts"):
        emit({"method": "item/completed", "params": {**context, "item": {"id": str(uuid.uuid4()), "type": item, **content, **more}}})


def codex_ends(context, compact=None):
    """The end of a Codex turn. ``compact``: the item of a compaction. A limit is reported three times, and with a code."""
    sid, turn = context["threadId"], context["turnId"]
    error = None
    if MODE == "quota":
        error = {"message": STATE.get("refusal", QUOTA), "codexErrorInfo": STATE.get("code", "usageLimitExceeded")}
        emit({"method": "thread/status/changed", "params": {"threadId": sid, "status": {"type": "systemError"}}})
        emit({"method": "error", "params": {**context, "error": error, "willRetry": False}})
    else:
        if compact:
            emit({"method": "item/completed", "params": {**context, "item": compact}})
        emit({"method": "thread/status/changed", "params": {"threadId": sid, "status": {"type": "idle"}}})
    emit({"method": "turn/completed", "params": {"threadId": sid, "turn": {
          "id": turn, "status": "failed" if error else "completed", "error": error}}})


def codex_tokens(context, spent):
    window = {"modelContextWindow": STATE["window"], "last": {"totalTokens": 129}} if "window" in STATE else {}
    emit({"method": "thread/tokenUsage/updated", "params": {**context, "tokenUsage": {
          **window, "total": {"inputTokens": 120 * spent, "cachedInputTokens": 90 * spent, "outputTokens": 9 * spent}}}})


def number(params):
    """Codex repeats the number a message was sent with. Older versions know nothing of it."""
    return {} if STATE.get("no_numbers") else {"clientId": params["clientUserMessageId"]}


def offered(specs):
    """The real Codex takes functions, or a namespace of them that its model opens later."""
    for spec in specs:
        if spec["type"] == "namespace":
            yield from ({**tool, "namespace": spec["name"], "summary": spec["description"]} for tool in spec["tools"])
        else:
            yield spec


def kept_tools(sid, given=None):
    """The real Codex keeps the tools a conversation started with, also for the process that resumes it."""
    path = os.path.join(HERE, "threads", sid + ".json")
    if given is not None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(given, fh)
        return given
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def wrote(path, model, sid):
    """A file tool: first the attempt, then what the client says about it."""
    call = str(uuid.uuid4())
    emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model), "content": [
        {"type": "tool_use", "id": call, "name": "Write", "input": {"file_path": path, "content": "one\ntwo\n"}}]}})
    failed = bool(STATE.get("write_fails"))
    emit({"type": "user", "session_id": sid, "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call, "is_error": failed,
         "content": "File has not been read yet" if failed else "File created successfully"}]}})


def codex_child(sid, turn, count, incoming, late):
    """A subagent of Codex: a thread of its own beside the main one. ``late`` parts come after the main answer."""
    child, own = "child-1", f"child-turn-{count}"
    at = {"threadId": child, "turnId": own}
    if not late:
        emit({"method": "item/completed", "params": {"threadId": sid, "turnId": turn, "item": {
            "type": "subAgentActivity", "id": f"sub-{count}", "kind": "started" if count == 1 else "interacted",
            "agentPath": "/root/one", "agentThreadId": child}}})
        emit({"method": "turn/started", "params": {"threadId": child, "turn": {"id": own}}})
        emit({"method": "item/tool/call", "id": "child-tool", "params": {**at, "callId": "c", "tool": "delegate", "arguments": {}}})
        log(child_handoff=incoming.get(timeout=10)["result"]["success"])
        emit({"method": "item/started", "params": {**at, "item": {"type": "commandExecution", "id": "child-cmd", "command": "Get-Date"}}})
        emit({"method": "item/commandExecution/requestApproval", "id": "child-ask", "params": {
            **at, "command": "Get-Date", "cwd": os.getcwd(), "itemId": "child-cmd"}})
        log(child_permission=incoming.get(timeout=HOLD)["result"]["decision"])
        return
    emit({"method": "item/completed", "params": {**at, "item": {"type": "agentMessage", "text": "only for the main agent"}}})
    emit({"method": "item/completed", "params": {**at, "item": {
        "type": "fileChange", "id": "child-edit", "status": "completed", "changes": [{"path": "child.py"}]}}})
    emit({"method": "thread/tokenUsage/updated", "params": {**at, "tokenUsage": {
        "total": {"inputTokens": 1000 * count, "cachedInputTokens": 800 * count, "outputTokens": 50 * count},
        "last": {"inputTokens": 1000, "cachedInputTokens": 800, "outputTokens": 50}}}})
    time.sleep(.2)
    emit({"method": "turn/completed", "params": {"threadId": child, "turn": {"id": own, "status": "completed"}}})


def shell_outputs(prompt, can_write):
    # Simulate a shell redirect that doesn't report a fileChange event.
    if MODE == "model-action":
        # The test selects the fake model's action independently of routing.
        # It can choose to answer or use a real file tool in the same session.
        if can_write and STATE["act_on"] in prompt:
            marker = "fixture"
            if ref := STATE.get("reference"):
                assert ref in prompt
                with open(ref, encoding="utf-8") as f:
                    marker = f.read()
                assert marker == "fixture"
            with open("result.html", "x", encoding="utf-8") as f:
                f.write("<title>" + marker + "</title>")
        return True
    return False


def words_only(frame):
    """Note the pictures of a message apart, with the label and the file each AI sees beside them. The rest only deals with words."""
    params = frame.get("params") or {}
    for holder, key in ((params, "input"), (params, "prompt"), (frame.get("message") or {}, "content")):
        parts = holder.get(key)
        if not isinstance(parts, list) or not all(part["type"] in ("text", "image", "localImage") for part in parts):
            continue
        pictures, left = [], []
        for n, part in enumerate(parts):
            if part["type"] == "localImage":  # Codex opens the file and writes the label itself
                with open(part["path"], "rb") as source:
                    pictures.append([f"[Image #{len(pictures) + 1}]", part["path"], len(source.read())])
            elif part["type"] == "image":
                tag = re.fullmatch(r'<image name=(\[Image #\d+\]) path="(.+)">', left.pop()["text"])
                assert parts[n + 1] == {"type": "text", "text": "</image>"}
                source = part.get("source") or {"media_type": part.get("mimeType"), "data": part.get("data")}
                pictures.append([*tag.groups(), len(base64.b64decode(source["data"], validate=True)), source["media_type"]])
            elif part["text"] != "</image>":
                left.append(part)
        if pictures:
            log(pictures=pictures)
        holder[key] = left[0]["text"] if NAME == "claude" and len(left) == 1 else left
    return frame


def reader(inbox):
    try:
        while data := os.read(sys.stdin.fileno(), 8192):
            reader.buf += data
            while b"\n" in reader.buf:
                line, reader.buf = reader.buf.split(b"\n", 1)
                inbox.put(words_only(json.loads(line)))
    except OSError:
        pass
    finally:
        inbox.put(None)


reader.buf = b""
# The main agent starts without any of the restrictions a helper carries.
LEAD = NAME == "claude" and "--input-format" in ARGS and "--tools" not in ARGS
QUOTA = "You've hit your usage limit for someone@example.com"


def saved_prompt(sid, text=None):
    """The rules a client saved with a conversation, or ``text`` if it has none. All three keep them, whatever a later start says."""
    try:
        with open(os.path.join(HERE, f"prompt-{sid}.txt"), encoding="utf-8", newline="") as fh:
            return fh.read()
    except FileNotFoundError:
        return text


def save_prompt(sid, text):
    with open(os.path.join(HERE, f"prompt-{sid}.txt"), "w", encoding="utf-8", newline="") as fh:
        fh.write(text or "")


def snapshot(sid):
    """Claude does so when a conversation begins and whenever it was compacted."""
    save_prompt(sid, ARGS[ARGS.index("--append-system-prompt") + 1])
    log(snapshot=saved_prompt(sid), sid=sid)


def compaction(incoming):
    """Wait like a client that shortens its conversation. True if it was stopped meanwhile."""
    try:
        incoming.get(timeout=STATE.get("compact_delay", .01))
        return True
    except queue.Empty:
        return False


def claude_compacts(sid, ids, mode, model, incoming):
    """Its own command, step by step like 2.1.358. It asks no hook, uses no tokens on record and never ends as an error:
    if it can't, it says why, and nothing about the conversation has changed. ``too_short`` are such words."""
    def tell(kind, **fields):
        emit({"type": kind, "session_id": sid, **fields})

    limit, said = MODE == "quota", STATE.get("too_short", "")
    if limit:
        said = "Error during compaction: " + QUOTA
    if said != "Error: No messages to compact":  # an empty conversation is not even tried
        tell("system", subtype="status", status="compacting")
        if compaction(incoming):
            log(cancelled=NAME)
            return
        if limit and not STATE.get("silent_limit"):
            tell("rate_limit_event", rate_limit_info={"status": "rejected", "rateLimitType": "five_hour", "resetsAt": 1893456000})
        tell("system", subtype="status", status=None, **(
            {"compact_result": "failed", "compact_error": said} if said else {"compact_result": "success"}))
    tell("system", subtype="init", apiKeySource="none", permissionMode=mode, model=claude_id(model), user_message_uuids=ids)
    if said:
        tell("assistant", message={"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": said}]})
    else:
        if LEAD:
            snapshot(sid)
        tell("system", subtype="compact_boundary",
             compact_metadata={"trigger": "manual", "pre_tokens": 30863, "post_tokens": 7604})
        for replay, text in ((False, "This session is being continued from a previous conversation that ran out of context."),
                             (True, "<local-command-stdout>Compacted </local-command-stdout>")):
            tell("user", isReplay=replay, isSynthetic=not replay, message={"role": "user", "content": text})
    tell("user", uuid=ids[0], isReplay=True, message={"role": "user", "content": "<command-name>/compact</command-name>"})
    tell("result", subtype="success", is_error=False, result=said, num_turns=0, local_command="compact", permission_denials=[],
         user_message_uuid=ids[0], user_message_uuids=ids, usage=dict.fromkeys(
             ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"), 0))


def opening():
    """The process has received initialize but has not replied to it yet."""
    action = STATE.get("opening")
    if not action:
        return
    log(opening=action, pid=os.getpid())
    if action == "fail":
        sys.exit(1)
    if action == "wait":
        wait_for_release()


def wait_for_release(name="release"):
    deadline = time.monotonic() + HOLD
    while not os.path.exists(os.path.join(HERE, name)):
        if time.monotonic() > deadline:
            sys.exit(1)
        time.sleep(.02)


def run_live():
    incoming = queue.Queue()
    claude_writes = ("--permission-mode" in ARGS and
                     ARGS[ARGS.index("--permission-mode") + 1] in ("acceptEdits", "auto"))
    claude_mode = ARGS[ARGS.index("--permission-mode") + 1] if "--permission-mode" in ARGS else STATE.get("native", "default")
    claude_writes = claude_writes or LEAD and claude_mode in ("default", "manual", "auto", "acceptEdits")
    tools = []
    can_write = claude_writes or "bypassPermissions" in ARGS or "--dangerously-skip-permissions" in ARGS
    threading.Thread(target=reader, args=(incoming,), daemon=True).start()
    sid = str(uuid.uuid4())
    model = ARGS[ARGS.index("--model") + 1] if "--model" in ARGS else "default"
    effort = ARGS[ARGS.index("--effort") + 1] if "--effort" in ARGS else None
    for switch in ("--conversation", "--resume", "--session-id"):
        if switch in ARGS:
            sid = ARGS[ARGS.index(switch) + 1]
    if MODE == "badid":
        sid = str(uuid.uuid4())
    count = compactions = 0
    gone = STATE.get("gone")
    if NAME == "claude" and "--resume" in ARGS and STATE.get("account_stop"):
        # Synthetic startup refusal from a client that still requires its account-switch option.
        incoming.get(timeout=10)
        print("This conversation belongs to another account. Use --allow-account-switch.", file=sys.stderr, flush=True)
        sys.exit(1)
    if NAME == "claude" and "--resume" in ARGS and gone:
        opening()
        # A missing transcript ends stream-json at startup, before the first user message.
        old = sid if gone is True else str(uuid.uuid4())
        error = "No conversation found with session ID: " + old
        log(lost=old)
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True,
              "session_id": old, "startup_failure_reason": "resume_target_not_found", "errors": [error],
              "num_turns": 0, "duration_api_ms": 0, "total_cost_usd": 0, "modelUsage": {},
              "usage": {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}})
        print(error, file=sys.stderr, flush=True)
        sys.exit(1)
    while True:
        msg = incoming.get()
        if not msg:
            break
        if NAME == "claude" and msg.get("type") == "control_request" and msg["request"]["subtype"] == "initialize":
            opening()
            servers, hooks = msg["request"]["sdkMcpServers"], msg["request"]["hooks"]
            emit({"type": "control_response", "response": {"subtype": "success", "request_id": msg["request_id"], "response": {}}})
            for n, (method, params) in enumerate((("initialize", {"protocolVersion": "2025-06-18"}),
                                                  ("tools/list", {}))) if servers else ():
                emit({"type": "control_request", "request_id": f"mcp-{n}", "request": {
                    "subtype": "mcp_message", "server_name": servers[0],
                    "message": {"jsonrpc": "2.0", "id": n, "method": method, "params": params}}})
                packet = incoming.get(timeout=10)["response"]
                assert packet["request_id"] == f"mcp-{n}"
                reply = packet["response"]["mcp_response"]
                assert reply["id"] == n
                tools = reply["result"].get("tools", tools)
            log(connect="initialize", sid=sid, pid=os.getpid(), tools=tools, rules=saved_prompt(sid, ARGS[ARGS.index("--append-system-prompt") + 1]),
                startup=[os.environ.get(k) for k in ("MCP_CONNECTION_NONBLOCKING", "MCP_CONNECT_TIMEOUT_MS",
                                                    "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG")])
            continue
        if NAME == "claude" and msg.get("type") == "control_request":
            request = msg["request"]
            kind = request["subtype"]
            assert LEAD and kind in ("set_model", "apply_flag_settings")
            log(setting=request, sid=sid, pid=os.getpid())
            if STATE.get("ignore") == kind:
                continue
            reply = {"request_id": msg["request_id"], "subtype": "success", "response": {}}
            if MODE == "older" or STATE.get("refuse") == kind:
                reply.update(subtype="error", error="Unknown control request")
            elif kind == "set_model":
                reply["response"] = {"model": request["model"]}
                if not STATE.get("ignore_model_change"):
                    model = request["model"]
            else:
                effort = request["settings"]["effortLevel"]
            emit({"type": "control_response", "response": reply})
            continue
        if NAME == "codex":
            method, params = msg.get("method"), msg.get("params", {})
            if "id" not in msg:
                continue
            if method == "initialize":
                client = params["clientInfo"]["name"]
                if client == "nexus_desktop":
                    opening()
                emit({"id": msg["id"], "result": {"userAgent": f"nexus/{STATE.get('codex_version', '0.180.0')} (Windows)"}})
                continue
            if method == "account/rateLimits/read":
                log(metadata="usage")
                emit({"id": msg["id"], "result": STATE.get("limits", {"rateLimits": {}})})
                continue
            if method == "account/read":
                if STATE.get("late_account") and client == "nexus_desktop" and not count:
                    time.sleep(.3)  # the reader still takes requests while Codex loads plugin skills
                    log(overlap=not incoming.empty())
                emit({"id": msg["id"], "result": {"account": {"type": "chatgpt"},
                                                   "userId": STATE.get("user", "fake_account")}})
                continue
            if method == "config/read":
                if STATE.get("opening"):
                    log(config_read=True)
                emit({"id": msg["id"], "result": {"config": {"model_provider": "openai",
                      "chatgpt_base_url": "https://chatgpt.com/backend-api",
                      "web_search": "live" if 'web_search="live"' in ARGS else "disabled"}}})
                continue
            loose = [t["name"] for t in params.get("dynamicTools", []) if t["type"] == "function" and t.get("deferLoading")]
            if loose:
                emit({"id": msg["id"], "error": {"code": -32600,
                      "message": "deferred dynamic tool must include a namespace: " + loose[0]}})
                continue
            if MODE in ("older", "no-namespace") and any(t["type"] == "namespace" for t in params.get("dynamicTools", [])):
                log(refused_namespace=True)
                emit({"id": msg["id"], "error": {"code": -32600, "message": "Invalid request: unknown variant `namespace`"}})
                continue
            if "dynamicTools" in params:
                params["dynamicTools"] = list(offered(params["dynamicTools"]))
            if method == "thread/start" and params.get("historyMode") and MODE == "older":
                emit({"id": msg["id"], "error": {"code": -32600, "message": "unknown history mode"}})
                continue
            if method == "thread/inject_items":
                if STATE.get("refuse_answer") and any(i["role"] == "assistant" for i in params["items"]):
                    emit({"id": msg["id"], "error": {"code": -32601, "message": "unsupported injection"}})
                    continue
                if params["threadId"] == sid:
                    log(injected=[(i["role"], i["content"][0]["text"]) for i in params["items"]], sid=sid)
                emit({"id": msg["id"], "result": {}})
                continue
            if method in ("thread/start", "thread/resume", "thread/fork") and STATE.get("network_default"):
                log(opening=method, network=params["config"].get("sandbox_workspace_write.network_access"))
            if method == "thread/start" and params.get("historyMode"):
                if STATE.get("opening"):
                    log(base=True)
                base = {"id": str(uuid.uuid4()), "tools": params.get("dynamicTools", [])}
                emit({"id": msg["id"], "result": {"thread": {"id": base["id"]}}})
                continue
            if method == "thread/fork":
                assert params["attachToSource"] and params["threadId"] == base["id"] and "ephemeral" not in params
                params["dynamicTools"] = base["tools"]
            if method in ("thread/start", "thread/resume", "thread/fork"):
                native = "sandbox" not in params
                for key, value in zip(("sandbox", "approvalPolicy", "approvalsReviewer"),
                                      STATE.get("native", ["workspace-write", "on-request", "auto_review"])):
                    if native:
                        params[key] = value
                if method == "thread/resume":
                    assert "dynamicTools" not in params
                    sid = params["threadId"] if MODE != "badid" else sid
                    tools = kept_tools(params["threadId"])
                else:
                    tools = kept_tools(sid, params.get("dynamicTools", []))
                    save_prompt(sid, params.get("developerInstructions"))
                can_write = params["sandbox"] in ("workspace-write", "danger-full-access")
                model = params.get("model", "gpt-top")
                effort = params["config"].get("model_reasoning_effort")
                reviewer = params.get("approvalsReviewer", "user")
                ephemeral = bool(params.get("ephemeral"))
                log(connect="thread/start" if method == "thread/fork" else method, hidden=method == "thread/fork",
                    brief=bool(params.get("ephemeral")), sid=sid, scope=params["sandbox"], policy=params["approvalPolicy"], reviewer=reviewer,
                    native=native, tools=tools, rules=saved_prompt(sid, params.get("developerInstructions")),
                    effort=params["config"].get("model_reasoning_effort"),
                    repeats=params["config"].get("features.reasoning_effort_override") is not False,
                    own_helpers=[params["config"].get(k) for k in ("features.multi_agent", "agents.enabled")])
                if method == "thread/resume" and gone:
                    old = sid if gone is True else str(uuid.uuid4())
                    emit({"id": msg["id"], "error": {"code": -32600, "message": f"no rollout found for thread id {old}"}})
                    sid = str(uuid.uuid4())
                    continue
                if method == "thread/resume" and STATE.get("archived"):
                    old = sid if STATE["archived"] is True else str(uuid.uuid4())
                    emit({"id": msg["id"], "error": {"code": -32600,
                          "message": f"session {old} is archived. Run `codex unarchive {old}` to unarchive it first."}})
                    sid = str(uuid.uuid4())
                    continue
                sandbox = ({"type":"dangerFullAccess"} if params["sandbox"]=="danger-full-access" else
                           {"type":"workspaceWrite" if params["sandbox"]=="workspace-write" else "readOnly",
                            "networkAccess": MODE == "network" or params["config"].get(
                                "sandbox_workspace_write.network_access", STATE.get("network_default", False))})
                emit({"id": msg["id"], "result": {"model": "gpt-other" if MODE == "switch" else model,
                      "modelProvider": "openai", "approvalPolicy": params["approvalPolicy"], "thread": {"id": sid, "cwd": os.getcwd()},
                      "sandbox": sandbox, "approvalsReviewer": STATE.get("reviewer", reviewer),
                      "reasoningEffort": params["config"].get("model_reasoning_effort")}})
                continue
            saved = STATE.get("saved", [])
            if method == "thread/list":
                emit({"id": msg["id"], "result": {"data": [{"id": r["id"], "name": None, "preview": r["title"], "updatedAt": r["at"],
                      "originator": r.get("by", "codex-tui")} for r in saved]}})
                continue
            if method in ("thread/archive", "thread/delete"):
                log(tidy=method, sid=params["threadId"])
                emit({"id": msg["id"], "error": {"code": 1, "message": "busy"}} if MODE == "busy" else {"id": msg["id"], "result": {}})
                continue
            if method == "turn/steer":
                emit({"id": msg["id"], "error": {"code": -32600, "message": "no active turn to steer"}})
                continue
            if method == "thread/settings/update":
                assert params["threadId"] == sid
                log(settings=params)
                if MODE == "older":
                    emit({"id": msg["id"], "error": {"code": -32601, "message": "Method not found"}})
                else:
                    model, effort = params.get("model", model), params.get("effort", effort)
                    emit({"id": msg["id"], "result": {}})
                continue
            if method == "thread/compact/start":
                assert params == {"threadId": sid}
                log(compact=True, sid=sid, pid=os.getpid(), model=model, effort=effort)
                turn = str(uuid.uuid4())
                context = {"threadId": sid, "turnId": turn}
                emit({"id": msg["id"], "result": {}})
                emit({"method": "turn/started", "params": {"threadId": sid, "turn": {"id": turn}}})
                item = {"id": f"compact-{turn}", "type": "contextCompaction"}
                emit({"method": "item/started", "params": {**context, "item": item}})
                if compaction(incoming):
                    log(cancelled=NAME)
                    continue
                if MODE != "quota":
                    compactions += 1
                    codex_tokens(context, count + compactions)
                codex_ends(context, item)
                continue
            if method != "turn/start":
                raise ValueError(method)
            prompt = params["input"][0]["text"]
            log(prompt=prompt, pid=os.getpid(), sid=sid, model=params.get("model"), effort=params.get("effort"))
            if STATE.get("turn_archived"):
                emit({"id": msg["id"], "error": {"code": -32600, "message": f"session {sid} is archived."}})
                continue
            turn = str(uuid.uuid4())
            context = {"threadId": sid, "turnId": turn}
            emit({"id": msg["id"], "result": {"turn": {"id": turn}}})
            emit({"method": "turn/started", "params": {"threadId": sid, "turn": {"id": turn}}})
            if MODE != "never_started":
                taken(context, prompt, **number(params))
            if sid == STATE.get("encrypted"):
                if STATE.get("acted"):
                    emit({"method": "item/started", "params": {**context, "item": {
                        "id": "tool", "type": "commandExecution", "command": "npm test"}}})
                error = {"message": '400 Bad Request: {"error":{"code":"invalid_encrypted_content"}}'}
                emit({"method": "error", "params": {**context, "error": error, "willRetry": False}})
                emit({"method": "turn/completed", "params": {"threadId": sid, "turn": {
                    "id": turn, "status": "failed", "error": error}}})
                continue
            model, effort = params.get("model", model), params.get("effort", effort)
        else:
            prompt = msg["message"]["content"]
            if LEAD and not count and "--session-id" in ARGS:
                snapshot(sid)  # Starting without a first message creates no transcript.
            log(prompt=prompt, pid=os.getpid(), sid=sid, model=model, effort=effort)
            if NAME == "claude":
                ids = [msg["uuid"]]
                if prompt == "/compact" or prompt.startswith("/compact "):
                    claude_compacts(sid, ids, claude_mode, model, incoming)
                    continue
                if prompt in ("/clear", "/model sonnet", "/effort high"):
                    # A local command uses no model. A settings change shows up on the next prompt.
                    previous, said = model, ""
                    if prompt == "/clear":
                        emit({"type": "conversation_reset", "session_id": sid})
                        sid = str(uuid.uuid4())
                    elif prompt == "/model sonnet":
                        model, said = "sonnet", "Set model to `Sonnet 5.6` for this session only"
                    else:
                        effort, said = "high", "Set effort to high"
                    emit({"type": "system", "subtype": "init", "session_id": sid, "apiKeySource": "none",
                          "permissionMode": claude_mode, "model": claude_id(previous), "user_message_uuids": ids})
                    if said:
                        emit({"type": "assistant", "session_id": sid, "message": {"model": "<synthetic>",
                              "content": [{"type": "text", "text": said}]}})
                    command = prompt.split()[0]
                    emit({"type": "user", "isReplay": True, "uuid": ids[0], "session_id": sid,
                          "message": {"role": "user", "content": f"<command-name>{command}</command-name>"}})
                    emit({"type": "result", "subtype": "success", "is_error": False, "result": said, "session_id": sid,
                          "user_message_uuids": ids, "local_command": command[1:], "num_turns": 0})
                    continue
                if LEAD and "UserPromptSubmit" in hooks:
                    emit({"type": "control_request", "request_id": f"prompt-{ids[0]}", "request": {
                        "subtype": "hook_callback", "callback_id": hooks["UserPromptSubmit"][0]["hookCallbackIds"][0],
                        "input": {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "session_id": sid}}})
                    answer = incoming.get(timeout=10)["response"]["response"]
                    if answer:
                        log(injected=[("hook", answer["hookSpecificOutput"]["additionalContext"])], sid=sid)
                emit({"type": "system", "subtype": "init", "session_id": sid,
                      "apiKeySource": "ANTHROPIC_API_KEY" if MODE == "paid" else "none",
                      "permissionMode": claude_mode,
                      "model": "claude-other-1" if MODE == "switch" else claude_id(model)})
                if STATE.get("reject_model") == claude_id(model):
                    for event in STATE["refusal"]:
                        emit({"session_id": sid, **event})
                    continue
                emit({"type": "user", "uuid": ids[0], "isReplay": True, "session_id": sid})
            else:
                emit({"event": "init", "conversation_id": sid, "init": {"model": model}})
        count += 1
        next_turn(count)
        for index, text in enumerate(STATE.get("thoughts", [])):
            if NAME == "codex":
                emit({"method": "item/reasoning/summaryTextDelta", "params": {
                    **context, "itemId": "summary", "summaryIndex": 0, "delta": text}})
            elif NAME == "claude":
                emit({"type": "stream_event", "session_id": sid, "event": {"type": "content_block_delta",
                      "index": 0, "delta": {"type": "thinking_delta", "thinking": text}}})
            else:
                emit({"event": "step_update", "step_update": {"conversation_id": sid, "step_type": "thinking",
                      "step_index": 0, "state": "ACTIVE", "text_delta": text}})
            wait_for_release(f"continue-{NAME}-{index}")
        partial = STATE.get("partial")
        if partial and NAME == "codex":
            writing = codex_writing(context, partial)
        elif partial and NAME == "claude":
            emit({"type": "stream_event", "session_id": sid, "event": {"type": "content_block_start",
                  "index": 0, "content_block": {"type": "text", "text": ""}}})
            for part in (partial[:3], partial[3:]):
                emit({"type": "stream_event", "session_id": sid, "event": {"type": "content_block_delta",
                      "index": 0, "delta": {"type": "text_delta", "text": part}}})
        if STATE.get("wait_for_release"):
            wait_for_release()
        early = []  # messages that arrive behind an open question. The real client reads them after the answer
        if MODE in ("native_question", "foreign_question", "secret_question") and count == 1:
            questions = [{"question": "Which style?", "header": "Style",
                          "options": [{"label":"Minimal", "description":"Keep it simple"},
                                      {"label":"Bold", "description":"Use strong colors"}]},
                         {"question": "Which pages?", "header": "Pages",
                          "options":[{"label":"About","description":"About this project"},
                                     {"label":"Home","description":"Start page"}]}]
            target = sid if MODE != "foreign_question" else "foreign"
            if NAME == "codex":
                for n, q in enumerate(questions):
                    q.update(id=f"q{n}", isOther=n==1, isSecret=MODE=="secret_question")
                emit({"method":"item/tool/requestUserInput", "id":"input-1",
                      "params":{"threadId":target,"turnId":turn,"itemId":"question-a","questions":questions}})
                while (packet := incoming.get(timeout=HOLD)).get("method") == "turn/steer":
                    emit({"id": packet["id"], "result": {"turnId": turn}})
                    early.append({**packet, "id": None})
                if packet.get("method") == "turn/interrupt":
                    log(cancelled=NAME)
                    emit({"id":packet["id"], "result":{}})
                    continue
                assert packet["id"] == "input-1"
                log(input_replies=packet.get("result",{}).get("answers"))
                emit({"method": "serverRequest/resolved", "params": {"threadId": target, "requestId": "input-1"}})
            elif NAME == "claude":
                assert LEAD or "AskUserQuestion" in ARGS[ARGS.index("--tools")+1].split(",")
                for n, q in enumerate(questions):
                    q.update(multiSelect=n==1)
                emit({"type":"control_request","request_id":"input-2","session_id":target,
                      "request":{"subtype":"can_use_tool","tool_name":"AskUserQuestion","tool_use_id":"question-b",
                                 "input":{"questions":questions}}})
                while (packet := incoming.get(timeout=HOLD)).get("type") == "user":
                    early.append(packet)
                assert packet["response"]["request_id"] == "input-2"
                response_body = packet["response"]["response"]
                assert "updatedPermissions" not in response_body
                log(input_replies=response_body.get("updatedInput",{}).get("answers"))
                emit({"type": "user", "session_id": sid, "message": {"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": "question-b", "content": "answered"}]}})
        if MODE in ("async_question", "async_question_ends") and count == 1:
            # Codex asks inside a message and reads the answer as the user's next message.
            emit({"method": "item/completed", "params": {**context, "item": {
                "id": "ask-1", "type": "agentMessage", "text": "Which style?\n- Clean\n- Bold", "phase": "final_answer",
                "delivery": "async", "questions": [{"title": "Which style?", "options": ["Clean", "Bold"]}, {"title": "Name?"}]}}})
            if MODE == "async_question_ends":
                emit({"method": "turn/completed", "params": {**context, "turn": {"id": turn, "status": "completed"}}})
                continue
            packet = incoming.get(timeout=HOLD)
            assert packet["method"] == "turn/steer" and packet["params"]["expectedTurnId"] == turn
            log(addition=packet["params"]["input"][0]["text"])
            emit({"id": packet["id"], "result": {"turnId": turn}})
            taken(context, packet["params"]["input"][0]["text"], **number(packet["params"]))
        if MODE == "slow_steer":
            packet = incoming.get(timeout=HOLD)
            emit({"id": packet["id"], "result": {"turnId": turn}})
            if partial:  # The old item keeps streaming after Codex accepts the addition.
                emit({"method": "item/agentMessage/delta", "params": {**context, "itemId": writing, "delta": " and more "}})
            if STATE["taken"]:
                taken(context, packet["params"]["input"][0]["text"], **number(packet["params"]))
            if STATE.get("replacement"):
                writing = codex_writing(context, STATE["replacement"])
        if MODE in ("await_interrupt", "never_started", "slow_steer"):
            log(waiting_for_stop=True)
            stop = incoming.get(timeout=HOLD)
            if NAME == "codex":
                assert stop["method"] == "turn/interrupt" and stop["params"] == context
                log(cancelled=NAME)
                if partial:
                    emit({"method": "turn/completed", "params": {**context, "turn": {"id": turn, "status": "interrupted"}}})
                emit({"id":stop["id"],"result":{}})
            elif NAME == "claude":
                assert stop["type"] == "control_request" and stop["request"] == {"subtype":"interrupt"}
                log(cancelled=NAME)
                if partial:
                    emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model),
                          "content": [{"type": "text", "text": partial}]}})
                    emit({"type": "result", "subtype": "error_during_execution", "is_error": True,
                          "session_id": sid, "user_message_uuids": ids, "result": partial})
                emit({"type":"control_response","response":{"subtype":"success","request_id":stop["request_id"]}})
            continue
        if NAME == "codex" and STATE.get("query"):
            emit({"method":"item/started","params":{**context,"item":{"id":"search-1","type":"webSearch","query":STATE["query"]}}})
        for event in STATE.get("events", []):
            # Anything a client can report while it works, as recorded from the real ones.
            if "pause" in event:
                time.sleep(event["pause"])
            elif event.get("wait_for_release"):
                wait_for_release()
            elif NAME == "codex":
                emit({**event, "params": {**context, **event["params"]}})
                if event["method"] in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval") and "id" in event:
                    log(approval=incoming.get(timeout=HOLD)["result"]["decision"])
            else:
                if LEAD and event.get("subtype") == "compact_boundary":  # it was full, in the middle of its work
                    snapshot(sid)
                emit({"session_id": sid, **event})
        if note := STATE.get("update"):
            if NAME == "codex":
                for item in ({"type": "reasoning", "text": "hidden reasoning"},
                             {"type": "agentMessage", "phase": "commentary", "text": note, **({"id": writing} if partial else {})}):
                    emit({"method": "item/completed", "params": {**context, "item": item}})
                emit({"method": "item/completed", "params": {**context, "turnId": "other", "item":
                      {"type": "agentMessage", "text": "foreign conversation"}}})
            elif NAME == "claude":
                emit({"type": "assistant", "session_id": sid, "parent_tool_use_id": "nested",
                      "message": {"content": [{"type": "text", "text": "child text"}]}})
                emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model),
                      "content": [{"type": "thinking", "thinking": "private thought"},
                                  {"type": "text", "text": note},
                                  {"type": "tool_use", "id": "read-1", "name": "Read", "input": {"file_path": "raw-command"}}]}})
            else:
                for kind, delta, state in (("thinking", "private thought", "DONE"),
                                           ("agent_response", note[:3], "ACTIVE"),
                                           ("agent_response", note[3:], "DONE")):
                    emit({"event": "step_update", "step_update": {"conversation_id": sid,
                          "step_type": kind, "step_index": 2, "text_delta": delta, "state": state}})
        stopped = False
        for step, call in enumerate(STATE.get("handoffs", []) if tools and count == 1 else []):
            # One entry is one model step. A list inside it is several tool calls sent together.
            if "pause" in call:
                time.sleep(call["pause"])
                continue
            if "child" in call:  # a subagent of Claude's own calls our tool, so the client asks the hook for that tool
                ours = next(h for h in hooks["PreToolUse"] if re.fullmatch(h["matcher"], "mcp__nexus__delegate"))
                emit({"type": "control_request", "request_id": f"child-{step}", "request": {
                    "subtype": "hook_callback", "callback_id": ours["hookCallbackIds"][0], "input": {
                        "hook_event_name": "PreToolUse", "tool_name": "mcp__nexus__delegate", "tool_input": {"parts": [call["child"]]},
                        **({"agent_id": "a1", "agent_type": "general-purpose"} if call.get("own", True) else {})}}})
                log(child=incoming.get(timeout=10)["response"]["response"])
                continue
            if "edit" in call:
                if NAME == "codex":
                    emit({"method": "item/completed", "params": {**context, "item": {
                        "type": "fileChange", "id": f"edit-{step}", "changes": [{"path": call["edit"]}]}}})
                    continue
                emit({"type": "control_request", "request_id": f"hook-{step}", "request": {
                    "subtype": "hook_callback", "callback_id": hooks["PreToolUse"][0]["hookCallbackIds"][0],
                    "input": {"hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": call["edit"]}}}})
            open_calls = {}
            for n, part in enumerate(call.get("together", [call])):
                if "edit" in part:
                    open_calls[f"hook-{step}"] = part
                    continue
                rid = f"tool-{step}-{n}"
                open_calls[rid] = part
                name, given = ("collect", part["collect"]) if "collect" in part else ("delegate", part if "parts" in part else {
                    "parts": [{k: v for k, v in part.items() if k != "background"}],
                    **({"background": part["background"]} if "background" in part else {})})
                if "recall" in part:
                    name, given = "recall", part["recall"]
                assert name in [tool["name"] for tool in tools]
                if NAME == "claude" and claude_mode == "plan":  # like the real client, although the tool was allowed at the start
                    emit({"type": "control_request", "request_id": f"may-{rid}", "session_id": sid, "request": {
                        "subtype": "can_use_tool", "tool_name": f"mcp__nexus__{name}", "tool_use_id": f"use-{rid}", "input": given,
                        "decision_reason_type": "mode"}})
                    allowed = incoming.get(timeout=10)["response"]["response"]
                    log(asked=name, answer=allowed)
                    if allowed["behavior"] != "allow":
                        del open_calls[rid]
                        continue
                space = next(({"namespace": STATE.get("space", tool["namespace"])} for tool in tools
                              if tool["name"] == name and "namespace" in tool), {})
                emit({"method": "item/tool/call", "id": rid, "params": {
                    **context, "callId": rid, **space, "tool": name, "arguments": given}} if NAME == "codex" else
                     {"type": "control_request", "request_id": rid, "request": {
                         "subtype": "mcp_message", "server_name": "nexus", "message": {
                             "jsonrpc": "2.0", "id": 9, "method": "tools/call",
                             "params": {"name": name, "arguments": given, "_meta": {"claudecode/toolUseId": f"use-{rid}"}}}}})
            while open_calls:
                packet = incoming.get(timeout=60)
                if packet.get("method") == "turn/interrupt" or packet.get("type") == "control_request":
                    log(cancelled=NAME)
                    emit({"id": packet["id"], "result": {}} if NAME == "codex" else
                         {"type": "control_response", "response": {"subtype": "success", "request_id": packet["request_id"]}})
                    stopped = True
                    if NAME == "codex" and packet["params"] == context:
                        emit({"method": "turn/completed", "params": {**context, "turn": {
                            "id": turn, "status": STATE.get("interrupt_status", "interrupted")}}})
                    break
                if packet.get("method") == "turn/steer":
                    log(addition=packet["params"]["input"][0]["text"])
                    emit({"id": packet["id"], "result": {"turnId": turn}})
                    taken(context, packet["params"]["input"][0]["text"], **number(packet["params"]))
                    continue
                if packet.get("type") == "user":
                    ids.append(packet["uuid"])
                    log(addition=packet["message"]["content"])
                    emit({"type": "user", "uuid": ids[-1], "isReplay": True, "session_id": sid})
                    continue
                rid = packet["id"] if NAME == "codex" else packet["response"]["request_id"]
                part = open_calls.pop(rid)
                if NAME == "codex":
                    ok, text = packet["result"]["success"], packet["result"]["contentItems"][0]["text"]
                elif "edit" in part:
                    log(edit=part["edit"], answer=packet["response"]["response"])
                    continue
                else:
                    done = packet["response"]["response"]["mcp_response"]["result"]
                    ok, text = not done["isError"], done["content"][0]["text"]
                log(**{"recall" if "recall" in part else "handoff": ok}, report=text, call=part)
                if NAME == "codex":
                    taken(context, text, "dynamicToolCall", id=rid, success=ok)
                elif not STATE.get("silent_receipts"):
                    emit({"type": "user", "session_id": sid, "message": {"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": f"use-{rid}", "is_error": not ok, "content": text}]}})
                if NAME == "claude" and part.get("final") and hooks.get("PostToolUse"):
                    use = "other" if STATE.get("foreign_post") else f"use-{rid}"
                    emit({"type": "control_request", "request_id": "after", "session_id": sid, "request": {
                        "subtype": "hook_callback", "callback_id": hooks["PostToolUse"][0]["hookCallbackIds"][0],
                        "tool_use_id": use, "input": {"hook_event_name": "PostToolUse", "session_id": sid,
                        "tool_name": "mcp__nexus__delegate", "tool_use_id": use}}})
                    response_packet = incoming.get(timeout=10)["response"]["response"]
                    if response_packet.get("continue") is False:
                        emit({"type": "result", "session_id": sid, "is_error": False, "subtype": "success",
                              "result": "", "terminal_reason": "hook_stopped", "user_message_uuids": ids,
                              "usage": {"input_tokens": 10, "output_tokens": 6}})
                        stopped = True
                        break
            if stopped:
                break
        if stopped:
            continue
        if STATE.get("subagents") and NAME == "codex":
            assert not ephemeral, "no rollout found for thread id " + sid  # what the real client says
            codex_child(sid, turn, count, incoming, False)
        if STATE.get("subagents") and NAME == "claude":
            for kind, block in (("assistant", {"type": "tool_use", "id": f"sub-{count}", "name": "Write",
                                               "input": {"file_path": "child.py", "content": "one\n"}}),
                                ("user", {"type": "tool_result", "tool_use_id": f"sub-{count}", "content": "File created"})):
                emit({"type": kind, "session_id": sid, "parent_tool_use_id": "agent-1", "message": {"content": [block]}})
        if tool := STATE.get("claude_tool"):
            emit({"type": "control_request", "request_id": "approval-t", "session_id": sid, "request": {
                "subtype": "can_use_tool", "tool_name": tool, "tool_use_id": "call-t", "input": STATE.get("input", {})}})
            log(permission=incoming.get(timeout=HOLD)["response"]["response"]["behavior"])
        reading = ""
        if NAME == "claude" and STATE.get("outside"):  # a file beside the folder, as Claude Code 2.1.358 handles it
            given = lambda flag: ARGS[ARGS.index(flag) + 1] if flag in ARGS else ""
            reading = "allow" if claude_mode in ("auto", "plan", "bypassPermissions") or "Read" in given("--allowedTools").split(",") else "deny"
            asks = reading == "deny" and given("--permission-prompts") == "host"
            if asks:
                emit({"type": "control_request", "request_id": "outside-1", "session_id": sid, "request": {
                    "subtype": "can_use_tool", "tool_name": "Read", "tool_use_id": "read-1", "input": {"file_path": STATE["outside"]}}})
                reading = incoming.get(timeout=HOLD)["response"]["response"]["behavior"]
            log(reading=reading, asked=asks)
        if MODE == "elicit":
            emit({"method": "mcpServer/elicitation/request", "id": "elicit-1", "params": {
                **context, "serverName": "calendar", "mode": "form", "message": "Allow calendar to run create?",
                "requestedSchema": {"type": "object", "properties": STATE.get("fields", {})}}})
            log(permission=incoming.get(timeout=HOLD)["result"]["action"])
        if MODE=="ask" and NAME in {"claude","codex"}:
            if NAME=="claude":
                assert ARGS[ARGS.index("--permission-prompts")+1]=="host"
                if STATE.get("tells_refusal"):
                    emit({"type": "assistant", "session_id": sid, "message": {"content": [{
                        "type": "tool_use", "id": "call-1", "name": "PowerShell", "input": {"command": "Get-Date"}}]}})
                emit({"type":"control_request","request_id":"approval-a","session_id":sid,
                      "request":{"subtype":"can_use_tool","tool_name":"PowerShell",
                                 "tool_use_id":"call-1","input":{"command":"Get-Date"}}})
                packet=incoming.get(timeout=HOLD)
                if packet.get("type") == "control_request" and packet["request"] == {"subtype": "interrupt"}:
                    log(cancelled=NAME)
                    emit({"type": "control_response", "response": {"subtype": "success", "request_id": packet["request_id"]}})
                    continue
                assert packet["type"]=="control_response" and packet["response"]["request_id"]=="approval-a"
                answer=packet["response"]["response"]
                assert "updatedPermissions" not in answer
                if answer["behavior"]=="allow":
                    assert answer["updatedInput"]=={"command":"Get-Date"}
                log(permission=answer["behavior"])
                if answer["behavior"] == "deny" and STATE.get("tells_refusal"):
                    emit({"type": "user", "session_id": sid, "message": {"content": [{
                        "type": "tool_result", "tool_use_id": "call-1", "is_error": True,
                        "content": "Permission to use PowerShell denied."}]}})
            else:
                emit({"method":"item/commandExecution/requestApproval","id":"approval-b",
                      "params":{**context,"command":"Get-Date","cwd":os.getcwd(),"itemId":"item-1"}})
                packet=incoming.get(timeout=HOLD)
                if packet.get("method") == "turn/interrupt" and packet["params"] == context:
                    log(cancelled=NAME)
                    emit({"id": packet["id"], "result": {}})
                    continue
                assert packet["id"]=="approval-b"
                log(permission=packet["result"]["decision"])
                if packet["result"]["decision"] == "decline" and STATE.get("tells_refusal"):
                    emit({"method": "item/completed", "params": {**context, "item": {
                        "type": "commandExecution", "id": "item-1", "command": "Get-Date", "status": "declined"}}})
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
            if not temp.name.startswith("claude-") or str(temp) != os.environ.get("NEXUS_WORKER_TEMP"):
                raise ValueError("Expected an isolated temporary area")
            browser = temp / "cdp-test" / "Default"
            browser.mkdir(parents=True, exist_ok=True)
            (browser / "Preferences").write_text("{}")
            (temp / "scratch.tmp").write_text("worker state")
            log(scratch=str(temp), native_temp=os.environ.get("CLAUDE_CODE_TMPDIR"))
            wrote("self-intro/index.html", model, sid)
        shell_outputs(prompt, can_write)
        if MODE == "desktop-copy" and NAME == "claude" and (claude_writes or "bypassPermissions" in ARGS):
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
            wrote(dest, model, sid)
        if MODE == "noend":
            break
        if MODE == "tree":
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            with open(os.path.join(HERE, "grandchild.pid"), "w") as fh:
                fh.write(str(child.pid))
        if MODE in ("hang", "tree"):
            time.sleep(60)
        # For live steering, synchronize with input instead of racing a fixed sleep on busy runners.
        wait = (MODE == "await_addition" and count == 1) or count in STATE.get("await_addition_at", ())
        await_addition = STATE.get("additions", 1) if wait else 0
        until = time.monotonic() + (HOLD if await_addition or STATE.get("wait_at") == count else STATE.get("delay", 0))
        if NAME == "agy" or MODE == "queued":
            time.sleep(max(0, until - time.monotonic()))
        while time.monotonic() < until:
            try:
                extra = early.pop(0) if early else incoming.get(timeout=max(0, until - time.monotonic()))
            except queue.Empty:
                break
            if not extra:
                return
            if NAME == "codex":
                assert extra["method"] == "turn/steer" and extra["params"]["expectedTurnId"] == turn
                detail = extra["params"]["input"][0]["text"]
                if extra["id"] is not None:
                    emit({"id": extra["id"], "result": {"turnId": turn}})
                taken(context, detail, **number(extra["params"]))
            else:
                ids.append(extra["uuid"])
                emit({"type": "user", "uuid": ids[-1], "isReplay": True, "session_id": sid})
                detail = extra["message"]["content"]
            log(addition=detail, pid=os.getpid(), sid=sid)
            if await_addition:
                # A streaming worker can acknowledge steering and keep working.
                # Stay on the input queue until cancellation in the Stop test.
                if STATE.get("hold_after_addition"):
                    until = time.monotonic() + HOLD
                    continue
                await_addition -= STATE.get("last_addition", "") in detail  # several may come together or one by one
                if not await_addition:
                    break
                until = time.monotonic() + HOLD
        if STATE.get("delay") or STATE.get("wait_for_release"):
            log(finished=prompt)
        text = response(prompt)
        if NAME == "codex":
            # The real client marks its last words. ``plain_end`` is how a turn could end without such a sign.
            last = {} if STATE.get("plain_end") else {"phase": "commentary" if MODE == "quota" else "final_answer"}
            if not partial or MODE != "quota":
                emit({"method": "item/completed", "params": {**context, "item": {"type": "agentMessage", "text": text,
                      **({"id": writing} if partial else {}), **last}}})
            codex_tokens(context, count + compactions)
            codex_ends(context)
            if STATE.get("subagents"):
                codex_child(sid, turn, count, incoming, True)
        elif NAME == "claude":
            # The real client sends its last words as a message, and then once more with the result.
            if STATE.get("update") or text and MODE != "quota" and not STATE.get("plain_end"):
                usage = {"input_tokens": 10, "cache_creation_input_tokens": 20,
                         "cache_read_input_tokens": 90, "output_tokens": 9}
                emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model),
                      **({"usage": usage} if "window" in STATE else {}),
                      "content": [{"type": "text", "text": text}]}})
            for info in STATE.get("limit_events", []):
                emit({"type": "rate_limit_event", "rate_limit_info": info})
            refused = MODE == "ask" and answer["behavior"] == "deny"
            denied = [{"tool_name": "Bash", "tool_input": {"command": "npm test"}}] if MODE == "denied" or refused else []
            if reading == "deny":
                denied = [{"tool_name": "Read", "tool_input": {"file_path": STATE["outside"]}}]
            if not denied and claude_writes and MODE not in ("desktop-copy", "workspace-test", "model-action"):
                wrote("app.py", model, sid)
            # The real client reports a running total of the whole conversation here, with its subagents.
            told = STATE.get("told", 0) + count
            totals = {"modelUsage": {"main": {"inputTokens": 10 * told, "cacheCreationInputTokens": 20 * told,
                                              "cacheReadInputTokens": 90 * told, "outputTokens": 9 * told},
                                     "small": {"inputTokens": 5 * told, "cacheCreationInputTokens": 0,
                                               "cacheReadInputTokens": 200 * told, "outputTokens": 7 * told}}
                      } if STATE.get("subagents") else {}
            if "window" in STATE:
                totals["modelUsage"] = {claude_id(model): {"contextWindow": STATE["window"], "inputTokens": 10 * told,
                    "cacheCreationInputTokens": 20 * told, "cacheReadInputTokens": 90 * told, "outputTokens": 9 * told}}
            running = [{"task_id": f"task-{n}", "task_type": "local_agent"} for n in range(STATE.get("background", 0))]
            if running or STATE.get("server"):
                emit({"type": "system", "subtype": "background_tasks_changed", "session_id": sid,
                      "tasks": running + [{"task_id": "server", "task_type": "local_bash"}]})
            emit({"type": "result", "subtype": "success", "is_error": MODE == "quota", "session_id": sid, **totals,
                  "result": QUOTA if MODE == "quota" else text, "permission_denials": denied,
                  "user_message_uuids": ids if MODE != "mismatch" else ["foreign"], "usage": {
                  "input_tokens": 10, "cache_creation_input_tokens": 20, "cache_read_input_tokens": 90, "output_tokens": 9}})
            # The real client answers first and wakes up again each time a subagent in the background is done.
            while running and not STATE.get("endless"):
                time.sleep(.3)
                done = running.pop(0)
                emit({"type": "system", "subtype": "task_notification", "session_id": sid, "status": "completed", **done})
                emit({"type": "system", "subtype": "background_tasks_changed", "session_id": sid, "tasks": running})
                if STATE.get("silent"):
                    continue
                emit({"type": "system", "subtype": "init", "session_id": sid, "model": claude_id(model),
                      "permissionMode": claude_mode, "tools": []})
                late = f"{done['task_id']} 완료"
                emit({"type": "assistant", "session_id": sid, "message": {"model": claude_id(model),
                      "content": [{"type": "text", "text": late}]}})
                emit({"type": "result", "subtype": "success", "is_error": False, "session_id": sid, "result": late,
                      "permission_denials": [], "origin": {"kind": "task-notification" if len(running) else "peer"}, "usage": {
                          "input_tokens": 1, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 1}})
        else:
            if MODE == "denied":
                emit({"event": "step_update", "step_update": {"tool_name": "read_file", "state": "ERROR",
                                                              "error": "denied by policy"}})
            emit({"event": "result", "result": {"status": "ERROR" if MODE == "quota" else "SUCCESS",
                  "error": {"message": QUOTA} if MODE == "quota" else None, "conversation_id": sid,
                  "response": text, "usage": {"input_tokens": 30 * count, "cache_read_tokens": 90 * count,
                                               "output_tokens": 9 * count}}})


def acp_tool(server, method, params):
    """One request to the tool server that Nexus passed on, the way an MCP client sends it."""
    from urllib.request import ProxyHandler, Request, build_opener
    call = Request(server["url"], json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode(),
                   {"Content-Type": "application/json", **{h["name"]: h["value"] for h in server["headers"]}})
    with build_opener(ProxyHandler({})).open(call, timeout=60) as answer:
        return json.load(answer)["result"]


def run_acp():
    """Offline ACP peer. Exercise the wire decisions, including provider-only options."""
    incoming = queue.Queue()
    threading.Thread(target=reader, args=(incoming,), daemon=True).start()
    sid = str(uuid.uuid4())
    # Like the real client, this server ignores --settings, --mode, --model and --effort. It reads
    # the rules from its own folder and opens every session with the same model in "default" mode.
    assert ARGS[0] == "acp" and not {"--settings", "--mode", "--model", "--effort"} & set(ARGS)
    assert "--input-format" not in ARGS
    with open(os.path.join(ARGS[ARGS.index("--gemini-dir")+1], "antigravity-cli", "settings.json"), encoding="utf-8") as f:
        policy = json.load(f)
    # Rights beyond the project folder come with full access and never without it.
    assert policy["allowNonWorkspaceAccess"] == ("--dangerously-skip-permissions" in ARGS) and not policy["useG1Credits"]
    writing = "command(*)" not in policy["permissions"]["deny"]
    now = {"mode": "default", "model": "gemini-9-base", "thought_level": "high"}
    offers = {"mode": ["default", "accept-edits", *([] if MODE == "no-auto" else ["auto"]), "plan"],
              "model": ["gemini-9-base", "gemini-9-pro", "claude-opus-9"], "thought_level": ["low", "medium", "high"]}
    if "acp_models" in STATE:
        offers["model"] = STATE["acp_models"]
        now["model"] = offers["model"][0]

    def settings():
        return [{"id": key, "type": "select", "currentValue": "other" if key == "model" and MODE == "switch" else value,
                 "options": [{"value": v, "name": v} for v in offers[key]]} for key, value in now.items()]

    def update(event, **fields):
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid,
              "update": {"sessionUpdate": event, **fields}}})

    def counted(more):
        """It reports the size of its context after everything the model writes, and first of all when it was just started."""
        nonlocal used
        used += more
        update("usage_update", used=used, size=STATE.get("window", 1048576))
        with open(os.path.join(HERE, f"used-{sid}.txt"), "w") as fh:
            fh.write(str(used))

    servers, asked, used, fresh = [], 0, 0, True
    while msg := incoming.get():
        method, params = msg["method"], msg["params"]
        out = {"jsonrpc": "2.0", "id": msg.get("id")}
        if method == "initialize":
            opening()
            assert params["protocolVersion"] == 1 and params["clientCapabilities"] in ({}, {"elicitation": {"form": {}}})
            forms = bool(params["clientCapabilities"])
            result = {"protocolVersion": 1, "agentCapabilities": {
                "loadSession": True, "promptCapabilities": {"image": not STATE.get("no_pictures")},
                "sessionCapabilities": {"resume": {}}}}
        elif method in ("session/new", "session/resume", "session/load"):
            gone = STATE.get("gone")
            if method != "session/new" and gone and not (gone == "load" and method == "session/load"):
                old = str(uuid.uuid4()) if gone == "other" else params["sessionId"]
                log(connect=method, sid=params["sessionId"], pid=os.getpid())
                if method == "session/resume":
                    error = {"code": -32603, "message": f"Failed to read session {old}; retry, or load it with session/load"}
                else:
                    error = {"code": -32002, "message": f"Session not found: {old}"}
                emit({**out, "error": error})
                continue
            if MODE != "badid":
                sid = params.get("sessionId", sid)
            servers = params["mcpServers"]
            append = given = params.get("_meta", {}).get("antigravity", {}).get("systemPrompt", {}).get("append") or ""
            if method != "session/new" and os.path.exists(os.path.join(HERE, f"used-{sid}.txt")):
                with open(os.path.join(HERE, f"used-{sid}.txt")) as fh:
                    used = int(fh.read())
            if method == "session/new":
                save_prompt(sid, given)
            elif "This replaces what they said before" not in given:
                # What a conversation started with stays in front of everything that a later start appends.
                given = "\n".join(dict.fromkeys(filter(None, (saved_prompt(sid), given))))
            log(connect=method, sid=sid, pid=os.getpid(), servers=[s["name"] for s in servers],
                tools=[t["name"] for t in acp_tool(servers[0], "tools/list", {})["tools"]] if servers else [],
                rules=given or None, append=append)
            result = {"sessionId": sid, "configOptions": settings()}
        elif method == "session/set_config_option":
            assert params["sessionId"] == sid and params["value"] in offers[params["configId"]]
            if asked and STATE.get("switch_failure") and params["configId"] == "thought_level":
                log(failed_change=params, model=now["model"])
                if STATE["switch_failure"] == "silent":
                    continue
                if STATE["switch_failure"] == "refused":
                    emit({**out, "error": {"code": -32602, "message": "Level unavailable"}})
                    continue
                # A successful reply that still shows the previous level.
            else:
                now[params["configId"]] = params["value"]
            result = {"configOptions": settings()}
        elif method == "session/prompt":
            assert params["sessionId"] == sid
            blocks = [block["text"] for block in params["prompt"]]
            assert all(block["type"] == "text" for block in params["prompt"]) and len(blocks) in (1, 2)
            prompt = blocks[-1]
            if len(blocks) == 2:
                log(sid=sid, snapshot=blocks[0])
            log(prompt=prompt, blocks=blocks, sid=sid, pid=os.getpid(), scope=now["mode"], model=now["model"],
                effort=now["thought_level"], rules=policy["permissions"])
            if partial := STATE.get("partial"):
                for part in (partial[:3], partial[3:]):
                    update("agent_message_chunk", content={"type": "text", "text": part})
            if MODE == "await_interrupt":
                log(waiting_for_stop=True)
                stop = incoming.get(timeout=HOLD)
                assert stop["method"] == "session/cancel" and stop["params"]["sessionId"] == sid
                log(cancelled=NAME)
                emit({"jsonrpc":"2.0","id":msg["id"],"result":{"stopReason":"cancelled"}})
                continue
            if fresh:
                counted(0)
                fresh = False
            if prompt == "/compact" and MODE not in ("quota", "quota_notice"):
                if compaction(incoming):  # it is asked to stop
                    log(cancelled=NAME)
                    emit({"jsonrpc": "2.0", "id": msg["id"], "result": {"stopReason": "cancelled"}})
                    continue
                counted(1300)  # with the request to compact. What comes next is less than that
                used -= 1100
                emit({**out, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 120, "outputTokens": 9}}})
                continue
            asked = asked + 1
            next_turn(asked)
            for index, text in enumerate(STATE.get("thoughts", [])):
                update("agent_thought_chunk", content={"type": "text", "text": text})
                wait_for_release(f"continue-{NAME}-{index}")
            if STATE.get("wait_for_release"):
                wait_for_release()
            if STATE.get("shorten_at") == asked:
                used //= 3
                counted(0)
            if asked in STATE.get("shorten_during", ()):
                counted(600)
                update("tool_call", toolCallId=str(uuid.uuid4()), kind="read", status="completed",
                       locations=[{"path": "notes.txt"}])
                used //= 3
                counted(0)
            note = STATE.get("update", "")
            if note:
                update("agent_thought_chunk", content={"type": "text", "text": "private thought"})
                emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": "foreign",
                      "update": {"sessionUpdate": "agent_message_chunk", "content":
                                 {"type": "text", "text": "foreign conversation"}}}})
                for part in (note[:3], note[3:]):
                    update("agent_message_chunk", content={"type": "text", "text": part})
                update("tool_call", toolCallId="read-1", kind="read", rawInput={"path": "raw-command"})
            if servers and asked == 1 and STATE.get("handoffs"):  # the real client thinks before it calls a tool
                emit({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {
                    "sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "…"}}}})
            ended_helper = False
            for part in STATE.get("handoffs", []) if servers and asked == 1 else []:
                counted(150)
                name, given = ("collect", part["collect"]) if "collect" in part else ("delegate", part if "parts" in part else {
                    "parts": [{k: v for k, v in part.items() if k != "background"}], "background": part.get("background", False)})
                if "recall" in part:
                    name, given = "recall", part["recall"]
                while True:
                    ident = str(uuid.uuid4())
                    shown = {"toolCallId": ident, "kind": "execute", "title": f"MCP Tool {name}",
                             "rawInput": {"ServerName": "nexus", "ToolName": name, "Arguments": given}}
                    update("tool_call", status="in_progress", **shown)
                    done = acp_tool(servers[0], "tools/call", {"name": name, "arguments": given})
                    text = done["content"][0]["text"]
                    log(**{"recall" if name == "recall" else "handoff": not done["isError"]}, report=text, call=part)
                    if not STATE.get("silent_receipts"):
                        update("tool_call_update", status="failed" if done["isError"] else "completed", rawOutput=text, **shown)
                        if STATE.get("finish_after_tool") and given.get("final") and not done["isError"]:
                            stop = incoming.get(timeout=5)
                            assert stop["method"] == "session/cancel" and stop["params"]["sessionId"] == sid
                            emit({"jsonrpc": "2.0", "id": msg["id"], "result": {"stopReason": "cancelled",
                                  "sessionId": sid, "usage": {"inputTokens": 50, "outputTokens": 9}}})
                            ended_helper = True
                            break
                    if name == "recall" or "Call collect to go on" not in text:
                        break
                    name, given = "collect", {}
            if ended_helper:
                continue
            if asked == 1 and (MODE in ("native_question", "foreign_question") or "form" in STATE):
                questions = STATE.get("form") or [["Which style?", ["Minimal", "Bold"], False], ["Which pages?", ["About", "Home"], True]]
                shown = {"toolCallId": "call_" + uuid.uuid4().hex, "name": "ask_question", "kind": "other", "title": "Run ask_question",
                         "rawInput": {"questions": [{"question": text, "options": options, "is_multi_select": many}
                                                    for text, options, many in questions]}}
                counted(150)
                update("tool_call", status="pending", **shown)
                if not forms:  # it writes them down and ends its turn
                    for text, options, _ in questions:
                        update("agent_message_chunk", content={"type": "text", "text": "\n".join(
                            ["", text, *(f"- [{n}] {option}" for n, option in enumerate(options, 1)), ""])})
                    emit({**out, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 120, "outputTokens": 9}}})
                    continue
                fields = {}
                for n, (text, options, many) in enumerate(questions, 1):
                    rows = [{"const": str(i), "title": option} for i, option in enumerate(options, 1)]
                    fields[f"q{n}"] = {"title": text, **({"type": "array", "items": {"anyOf": rows}} if many else
                                                         {"type": "string", "oneOf": rows})}
                    fields[f"q{n}_other"] = {"type": "string", "title": "Other", "description": f"Optional free-form answer to: {text}"}
                emit({"jsonrpc": "2.0", "method": "elicitation/create", "id": "1", "params": {
                    "sessionId": "foreign" if MODE == "foreign_question" else sid, "toolCallId": shown["toolCallId"], "mode": "form",
                    "message": f"The agent has {len(questions)} questions.",
                    "requestedSchema": {"type": "object", "properties": STATE.get("fields", fields)}}})
                answer = incoming.get(timeout=HOLD)
                assert answer["id"] == "1"
                log(input_replies=answer["result"].get("content"), action=answer["result"]["action"])
                if answer["result"]["action"] == "cancel":  # the user stopped. Skipping a question is no reason to end the turn
                    stop = incoming.get(timeout=HOLD)
                    assert stop["method"] == "session/cancel" and stop["params"]["sessionId"] == sid
                    log(cancelled=NAME)
                    emit({**out, "result": {"stopReason": "cancelled"}})
                    continue
                update("tool_call_update", status="in_progress", **shown)
                update("tool_call_update", status="completed", **shown)
            if MODE in ("ask", "foreign", "always") or STATE.get("outside"):  # outside the folder it also asks to read
                ident = str(uuid.uuid4())
                counted(150)
                update("tool_call", toolCallId=ident, **(
                    {"kind": "search", "rawInput": {"SearchPath": STATE["outside"], "Query": STATE["query"]}} if STATE.get("query")
                    else {"kind": "read", "rawInput": {"Path": STATE["outside"]}} if STATE.get("outside")
                    else {"kind": "execute", "rawInput": {"CommandLine": "Get-Date"}}))
                choices = [{"kind": "allow_always", "optionId": "all", "name": "Remember"},
                           {"kind": "reject_once", "optionId": "no", "name": "Reject"}]
                if MODE != "always":
                    choices.append({"kind": "allow_once", "optionId": "ok", "name": "Allow once"})
                emit({"jsonrpc": "2.0", "id": ident, "method": "session/request_permission",
                      "params": {"sessionId": "other" if MODE == "foreign" else sid,
                                 "toolCall": {"toolCallId": ident}, "options": choices}})
                answer = incoming.get(timeout=HOLD)
                if answer.get("method") == "session/cancel" and answer["params"]["sessionId"] == sid:
                    log(cancelled=NAME)
                    emit({**out, "result": {"stopReason": "cancelled"}})
                    continue
                assert answer["id"] == ident
                choice = answer["result"]["outcome"]
                log(permission=choice.get("optionId", choice["outcome"]))
                if choice.get("optionId") != "ok" and STATE.get("silent", True):
                    # The real client ends the turn here without an answer.
                    emit({**out, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 120, "outputTokens": 1}}})
                    continue
            if MODE == "denied":  # by a rule in its settings, so nobody is asked
                update("tool_call", toolCallId="blocked-1", kind="read", title="Read .env", rawInput={"Path": ".env"})
                update("tool_call_update", toolCallId="blocked-1", status="failed", rawOutput={
                    "text": 'permission check failed for read_file ".env": Permission denied. Matches user-configured deny rule.'})
            if MODE == "quota_late":  # some steps of the work are done when the limit is reached
                counted(150)
                update("tool_call", toolCallId=str(uuid.uuid4()), kind="edit", status="completed",
                       locations=[{"path": "app.py"}])
            if MODE in ("quota_notice", "quota_late") or STATE.get("quota_at") == asked:
                update("agent_message_chunk", content={"type": "text", "text": "\n⚠ %s\n" % STATE.get("notice", (
                    "Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 28m55s."))})
                emit({**out, "result": {"stopReason": "end_turn", **(
                    {"usage": {"inputTokens": 9000, "outputTokens": 30}} if MODE == "quota_late" else {})}})
                continue
            if MODE == "quota":
                emit({**out, "error": {"code": -32001, "message": QUOTA}})
                continue
            if MODE == "noend":
                return
            time.sleep(60 if MODE == "hang" else STATE.get("delay", 0))
            if writing and not shell_outputs(prompt, writing):
                counted(150)
                update("tool_call", toolCallId=str(uuid.uuid4()), kind="edit", status="completed",
                       locations=[{"path": "app.py"}])
            update("agent_message_chunk", content={"type": "text", "text": ("\n\n" if note else "") + response(prompt)})
            counted(150)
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
