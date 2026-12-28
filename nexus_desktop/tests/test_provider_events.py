"""Only the client's own command failures and tool results can change its report."""

from unittest import TestCase

from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import codex_rpc, providers, team


def read_file(output, code=1):
    item = {"type": "commandExecution", "id": "read", "command": "Get-Content sample.txt"}
    return [{"method": "item/started", "params": {"item": {**item, "status": "inProgress"}}},
            {"method": "item/completed", "params": {"item": {**item, "status": "completed" if code == 0 else "failed",
                                                            "exitCode": code, "aggregatedOutput": output}}}]


class CommandErrors(TestCase):
    def test_only_a_failed_command_can_report_an_access_error(self):
        denied = ["Get-Content : Access to the path 'my folder/sample.txt' is denied.",
                  "    + CategoryInfo : PermissionDenied: (sample.txt:String) [Get-Content]",
                  "System.UnauthorizedAccessException: Cannot open file",
                  "Get-Content : Access is denied.", "액세스가 거부되었습니다.", "Permission denied (os error 5)"]
        for output in [*denied, "Cannot find path 'PermissionDenied.txt' because it does not exist.",
                       "Cannot find path 'UnauthorizedAccessException.cs' because it does not exist.", "os error 50"]:
            for code in (1, None, 0):
                with self.subTest(output=output, code=code):
                    col = providers.Collector("codex")
                    for event in read_file(output, code):
                        codex_rpc._messages(event, col)
                    codex_rpc._messages({"method": "item/completed", "params": {"item": {
                        "type": "agentMessage", "phase": "final_answer", "text": denied[0]}}}, col)
                    self.assertEqual(col.denials, ["Get-Content sample.txt"] if code != 0 and output in denied else [])


class ProviderEvents(DesktopFixture):
    def test_blocked_read_limits_a_helper_that_still_sends_a_report(self):
        call = {"role": "research", "task": "Read sample.txt", "files": ["sample.txt"]}
        error = "CategoryInfo : PermissionDenied: (sample.txt:String) [Get-Content], UnauthorizedAccessException"
        self.state(claude={"handoffs": [call]}, codex={"events": read_file(error), "text": "Partial report"})
        w = self.launch("claude", "codex")
        w.save(lambda cfg: team.set_helper(cfg, "research", provider="codex", policy="always"))
        w.session.access.select("read", w.session.cwd)
        w.refresh_access()
        self.send("Research", provider="claude")
        self.idle()
        events = Archive.read(w.session)[0][-1]["events"]
        self.assertEqual([v["state"] for _, kind, v in events if kind == "helper"], ["limited"])
        report, = [c["report"] for c in self.calls("claude") if "report" in c]
        self.assertIn("Partial report", report)

    def test_other_session_cannot_confirm_or_reject_a_subagents_write(self):
        def message(kind, *blocks, **fields):
            return {"type": kind, "parent_tool_use_id": "agent", "message": {"content": blocks}, **fields}

        def write(name):
            return {"type": "tool_use", "id": name, "name": "Write", "input": {"file_path": name + ".py"}}

        def result(name, failed):
            return {"type": "tool_result", "tool_use_id": name, "is_error": failed, "content": "failed" if failed else "ok"}

        events = [message("assistant", write("one"), write("two")),
                  message("user", result("one", False), result("two", True), session_id="other"),
                  message("user", result("one", True), result("two", False))]
        self.state(claude={"events": events})
        w = self.launch("claude")
        self.send("Delegate two writes", provider="claude")
        self.idle()
        files = w.session.capture[-1]["files"]
        self.assertNotIn("one.py", files)
        self.assertIn("two.py", files)
        events = Archive.read(w.session)[0][-1]["events"]
        edits = [v["step"] for _, kind, v in events if kind == "step" and v["step"]["kind"] == "edit"]
        self.assertEqual([(s["title"], s["state"]) for s in edits if s["title"] in ("one.py", "two.py")],
                         [("one.py", "failed"), ("two.py", "ok")])

    def test_other_session_cannot_add_background_usage(self):
        notice = {"type": "system", "subtype": "background_tasks_changed", "session_id": "other"}
        draft = {"type": "stream_event", "session_id": "other", "parent_tool_use_id": "agent",
                 "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "foreign text"}}}
        self.state(claude={"events": [{**notice, "tasks": [{"task_id": "foreign", "task_type": "local_agent"}]},
                                      draft, {**notice, "tasks": []}]})
        w = self.launch("claude")
        self.send("Just answer", provider="claude")
        self.idle()
        self.assertFalse(w.session.pool.hot["claude"].seen)
        self.assertNotIn("unmeasured", w.session.capture[-1]["usage"])
