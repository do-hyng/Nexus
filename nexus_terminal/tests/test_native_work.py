"""What can follow a user to another client after native subagents worked."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nexus_terminal import agy_acp, providers
from nexus_terminal.tests import test_child_replay as replay, test_receipts as wire


def block(kind, parent=None, **data):
    return {"type": kind, "parent_tool_use_id": parent, "message": {"content": [data]}}


class NativeWork(TestCase):
    def test_codex_late_file_belongs_to_the_child_but_its_message_stays_private(self):
        stream = [replay.edit("one", False), replay.end("one"),
                  replay.event("item/completed", turnId="one", item={"type": "agentMessage", "text": "private"}),
                  replay.edit("one", True), replay.edit("one", True)]
        col, _, _ = replay.ChildReplay().play(stream)
        self.assertEqual(col.native, {"completed": 1, "files": ["one.py"]})
        self.assertNotIn("private", col.text)
        # A replay of that completion after a second turn has begun cannot certify the new work.
        stream.extend([replay.event("turn/started", turn={"id": "two"}), replay.end("one"), replay.edit("two", False)])
        col, _, _ = replay.ChildReplay().play(stream, cut=True)
        self.assertEqual(col.native, {"unconfirmed": 1, "files": ["one.py"]})

    def test_stopped_after_a_followup_preserves_work_from_both_prompts(self):
        def stop():
            raise KeyboardInterrupt

        def script(number, _):
            key = f"turn-{number}"
            started = replay.event("turn/started", turn={"id": key})
            if number == 1:
                return [wire.BORN, started, replay.edit(key, True), replay.end(key)]
            return [started, replay.edit(key, True), stop, wire.WAIT]

        with patch.object(wire.Client, "interrupt", create=True) as interrupt:
            result = wire.Turn().play("codex", script)
        interrupt.assert_called_once()
        self.assertEqual(result.kind, "cancel")
        self.assertEqual(result.native, {"completed": 1, "unconfirmed": 1, "files": ["turn-1.py", "turn-2.py"]})
        self.assertEqual(result.files, result.native["files"])

    def test_claude_links_calls_and_background_notices_once_for_this_prompt_only(self):
        task = {"task_id": "job", "task_type": "local_agent"}
        notice = {"type": "system", "subtype": "task_notification", "task_id": "job", "tool_use_id": "agent",
                  "status": "completed", "summary": "private"}

        events = [block("assistant", "agent", type="tool_use", id="file", name="Write", input={"file_path": "work.py"}),
                  block("user", "agent", type="tool_result", tool_use_id="file", content="private"),
                  {"type": "system", "subtype": "background_tasks_changed",
                   "tasks": [task, {"task_type": "local_bash", "task_id": "server"}]},
                  notice, notice,
                  block("assistant", "unfinished", type="tool_use", id="fail", name="Write", input={"file_path": "failed.py"}),
                  block("user", "unfinished", type="tool_result", tool_use_id="fail", is_error=True)]
        col = providers.Collector("claude")
        for ev in events:
            col._claude(ev)
        self.assertEqual(col.native, {"completed": 1, "unconfirmed": 1, "files": ["work.py"]})
        following = providers.Collector("claude")
        following._claude(notice)
        self.assertEqual(following.native, {})

    def test_async_tool_result_links_a_background_notice_without_a_tool_id(self):
        for reverse in (True, False):
            col = providers.Collector("claude")
            col._claude(block("assistant", type="tool_use", name="Agent", id="call", input={}))
            launch = {**block("user", type="tool_result", tool_use_id="call"),
                      "tool_use_result": {"status": "async_launched", "agentId": "job"}}
            changed = {"type": "system", "subtype": "background_tasks_changed",
                       "tasks": [{"task_id": "job", "task_type": "local_agent"}]}
            for event in ([launch, changed] if reverse else [changed, launch]):
                col._claude(event)
            self.assertEqual(col.native, {"unconfirmed": 1})
            col._claude({"type": "system", "subtype": "task_notification", "task_id": "job", "status": "completed"})
            self.assertEqual(col.native, {"completed": 1})

    def test_a_different_claude_session_cannot_certify_this_agents_work(self):
        def script(number, _):
            if number > 1:
                return []
            return [{"type": "system", "subtype": "task_started", "task_id": "job", "task_type": "local_agent"},
                    {"type": "system", "subtype": "task_notification", "task_id": "job", "session_id": wire.OTHER,
                     "status": "completed"}]

        result = wire.Turn().play("claude", script)
        self.assertTrue(result.ok)
        self.assertEqual(result.native, {"unconfirmed": 1})

    def test_foreground_result_and_public_filename_survive_an_interruption(self):
        col = providers.Collector("claude")
        col._claude(block("assistant", type="tool_use", name="Agent", id="agent", input={"prompt": "private"}))
        col._claude(block("assistant", "agent", type="tool_use", id="write", name="Edit",
                          input={"file_path": "/private/path/module.py"}))
        col._claude(block("user", "agent", type="tool_result", tool_use_id="write"))
        col._claude({**block("user", type="tool_result", tool_use_id="agent"),
                     "tool_use_result": {"status": "completed", "summary": "private"}})
        outcome = providers.process.Outcome()
        outcome.stopped = "cancel"
        result = providers.assessed(col, outcome, True)
        self.assertEqual(result.kind, "cancel")
        self.assertEqual(result.native, {"completed": 1, "files": ["module.py"]})

    def test_ordinary_work_and_the_text_of_a_reply_cannot_certify_an_agent(self):
        col = providers.Collector("claude")
        col._claude(block("assistant", type="tool_use", name="Write", id="write", input={"file_path": "app.py"}))
        col._claude(block("user", type="tool_result", tool_use_id="write", content="completed"))
        col._claude({**block("assistant", "old", type="text", text="Done"), "isReplay": True})
        self.assertEqual(col.files, ["app.py"])
        self.assertEqual(col.native, {})

    def test_antigravity_counts_a_call_once_without_reading_its_output(self):
        col = providers.Collector("agy")
        acp = agy_acp.Antigravity(SimpleNamespace())
        pending = {}
        acp.update({"sessionUpdate": "tool_call", "toolCallId": "agent", "kind": "other",
                    "title": "Run invoke_subagent", "status": "in_progress"}, col, pending)
        acp.update({"sessionUpdate": "tool_call_update", "toolCallId": "agent", "status": "completed",
                    "content": [{"type": "text", "text": "private"}]}, col, pending)
        # A finished launch is not proof that its subagent succeeded.
        self.assertEqual(col.native, {"unconfirmed": 1})
        self.assertFalse(col.text)

    def test_antigravity_per_step_completion_is_not_task_completion_and_paths_are_bounded(self):
        col = providers.Collector("agy")
        for n in range(12):
            col._agy({"event": "step_update", "subagent_info": {"id": "worker"}, "state": "DONE",
                      "tool_info": {"name": "write_to_file", "file_path": f"{n}.py"}})
        self.assertEqual(col.native, {"unconfirmed": 1, "files": [f"{n}.py" for n in range(10)]})
        self.assertEqual(len(col.files), 12)
