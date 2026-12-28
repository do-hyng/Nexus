"""Synthetic JSONL peers. Exercise the real reader, handshake and turn loop without starting a client."""
from collections import deque
import json
from pathlib import Path
from queue import Empty
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

from nexus_terminal import agy_acp, lead, planner, providers, transport, workers

SESSION = "test-session"
PAUSE = object()


class Replay(transport.Pipe):
    def __init__(self, script, fault):
        self.script, self.fault = script, fault
        self.frames, self.errors = deque(), deque()
        self.closed = False
        self.lines = SimpleNamespace(get=self.read)
        self.proc = SimpleNamespace(poll=lambda: None)

    def send(self, packet):
        for event in self.script(packet):
            if event is PAUSE:
                self.frames.append(PAUSE)
                continue
            if self.fault == "missing" and event.get("subtype") == "init":
                event.pop("session_id")
            if self.fault == "missing" and packet.get("method") == "session/new":
                event["result"].pop("sessionId")
            line = json.dumps(event).encode() + b"\n"
            if self.fault == "cut" and (event.get("type") == "result" or "stopReason" in event.get("result", {})):
                self.frames.extend([line[:len(line) // 2], None])
                return
            self.frames.append(line)

    def read(self, timeout):
        line = self.frames.popleft()
        if line is PAUSE:
            raise Empty  # one quiet poll, without a wall-clock sleep
        return line


def claude(packet):
    if packet["type"] == "control_request":
        yield {"type": "control_response", "response": {"request_id": packet["request_id"], "subtype": "success"}}
        return
    uid, tool = packet["uuid"], "write-" + packet["uuid"]

    def event(kind, **fields):
        return {"type": kind, "session_id": SESSION, **fields}

    yield event("command_lifecycle")
    yield event("system", subtype="init", permissionMode="manual", model="claude-sonnet-test")
    yield event("system", subtype="status")
    yield event("user", uuid=uid, isReplay=True, message=packet["message"])
    yield event("assistant", message={"content": [{"type": "tool_use", "name": "Write", "id": tool,
                                                 "input": {"file_path": "note.txt", "content": "sample"}}]})
    result = {"type": "tool_result", "tool_use_id": tool, "content": "saved"}
    yield event("user", session_id="another", message={"content": [{**result, "is_error": True}]})
    yield PAUSE
    for _ in range(2):
        yield event("user", message={"content": [result]})
    yield event("stream_event", event={"type": "content_block_start", "content_block": {"type": "text"}})
    yield event("system", subtype="thinking_tokens")
    yield event("stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Done."}})
    yield event("assistant", message={"content": [{"type": "text", "text": "Done."}]})
    yield event("rate_limit_event", rate_limit_info={"rateLimitType": "five_hour", "utilization": .2})
    yield PAUSE
    yield event("result", subtype="success", result="Done.", user_message_uuids=[uid],
                usage={"input_tokens": 10, "output_tokens": 2})


def antigravity(packet):
    method = packet["method"]

    def reply(**result):
        return {"jsonrpc": "2.0", "id": packet["id"], "result": result}

    def update(event, session=SESSION, **fields):
        return {"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": session, "update": {"sessionUpdate": event, **fields}}}

    options = [{"id": "mode", "currentValue": "default", "options": [{"value": "accept-edits"}]},
               {"id": "model", "currentValue": "gemini-test"}]
    if method == "initialize":
        yield reply(protocolVersion=1)
        return
    if method == "session/new":
        yield reply(sessionId=SESSION, configOptions=options)
        return
    options[0]["currentValue"] = "accept-edits"
    if method == "session/set_config_option":
        yield reply(configOptions=options)
        return
    yield update("config_option_update", configOptions=options)
    yield update("available_commands_update", availableCommands=[])
    yield update("usage_update", used=40, size=100)
    yield update("session_info_update")
    yield update("agent_thought_chunk", content={"type": "text", "text": "Checking"})
    yield update("tool_call", toolCallId="edit", kind="edit", status="in_progress", locations=[{"path": "note.txt"}])
    yield update("tool_call_update", "another", toolCallId="edit", status="failed")
    yield PAUSE
    for _ in range(2):
        yield update("tool_call_update", toolCallId="edit", status="completed")
    yield update("agent_message_chunk", content={"type": "text", "text": "Do"})
    yield update("agent_message_chunk", None, content={"type": "text", "text": "unrelated"})
    yield PAUSE
    yield update("agent_message_chunk", content={"type": "text", "text": "ne."})
    yield update("usage_update", used=52, size=100)
    yield {**reply(stopReason="cancelled"), "id": packet["id"] - 1}
    yield reply(stopReason="end_turn", usage={"inputTokens": 10, "outputTokens": 2})


class ClientReplay(TestCase):
    def run_script(self, name, fault):
        clock = transport.Clock(20, lambda _: None, lambda close: [])
        if name == "claude":
            stage = planner.Stage("Main", "chat", name, "sonnet", None, write=True)
            with mock.patch.object(lead, "Pipe", return_value=Replay(claude, fault)):
                worker = lead.LeadWorker(stage, ".", ["fake"], {"id": SESSION}, lead.Lead("manual"), None)
            worker.open(clock)
        else:
            stage = planner.Stage("Main", "chat", name, "gemini-test", None, write=True)
            folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
            with mock.patch.object(agy_acp, "home", return_value=folder), mock.patch.object(
                    workers, "Pipe", return_value=Replay(antigravity, fault)):
                worker = workers.Worker(stage, ".", ["fake"], {}, interactive=True)
            self.addCleanup(worker.profile.close)
            worker.rpc.connect(clock, None)
        for _ in range(2):
            worker.bound = False
            steps = []
            col = providers.Collector(name, stage.model, on_step=lambda _, s: steps.append(s))
            worker.turn("Save the sample.", clock, col)
            self.assertTrue(col.done and col.success and worker.bound and not col.fatal)
            self.assertEqual((col.text, col.files), ("Done.", ["note.txt"]))
            self.assertEqual([s["state"] for s in steps if s["kind"] == "edit"], ["running", "ok"])
            self.assertEqual(col.usage, {"input": 10, "output": 2})

    def test_delayed_duplicate_and_unrelated_events_across_two_prompts(self):
        for name in ("claude", "agy"):
            with self.subTest(name):
                self.run_script(name, None)

    def test_no_completion_without_a_session_or_a_whole_result(self):
        for name in ("claude", "agy"):
            for fault, expected in (("missing", "session"), ("cut", "unfinished")):
                with self.subTest(name, fault=fault):
                    with self.assertRaises(transport.Interrupted) as caught:
                        self.run_script(name, fault)
                    self.assertEqual(caught.exception.kind, expected)
