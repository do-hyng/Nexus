"""Only the client's own command failures and tool results can change its report."""

from unittest import TestCase

from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import codex_rpc, process, providers, team

CODE = {"role": "code", "task": "Add a parser.", "files": ["app.py"], "level": "normal"}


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


class Reasons(TestCase):
    def test_claude_calls_a_refused_request_a_success(self):
        for event, reason in (({"subtype": "success", "result": "API Error: Connection error."}, "API Error: Connection error."),
                              ({"subtype": "error_during_execution", "errors": ["No such tool"]}, "error_during_execution No such tool")):
            with self.subTest(reason):
                col = providers.Collector("claude")
                col._claude({"type": "result", "is_error": True, **event})
                result = providers.assessed(col, process.Outcome(), False)
                self.assertEqual((result.ok, result.detail), (False, reason))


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

    def test_every_limit_of_codex_counts_as_one_for_the_main_ai_and_for_a_helper(self):
        """Credits, a spend cap and a smaller plan are limits as well. Codex marks them all alike, whatever its words are."""
        limit, other = "사용 한도에 도달했습니다", "공식 CLI가 오류를 보고했습니다"
        words = {"You’ve hit your usage limit. Upgrade to Pro, visit the usage page to purchase more credits or try again later.": limit,
                 "Your workspace is out of credits. Add credits to continue.": limit,
                 "Your workspace is out of credits. Ask your workspace owner to refill in order to continue.": limit,
                 "You hit your spend cap set in your workspace. Increase your spend cap to continue.": limit,
                 "You hit your spend cap set by the owner of your workspace. Ask an owner to increase your spend cap to continue.": limit,
                 "To use Codex with your ChatGPT plan, upgrade to Plus.": limit,
                 "Quota exceeded. Check your plan and billing details.": limit,
                 "The stream was closed before the answer was complete.": other}
        w = self.launch("claude", "codex")
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="codex"))
        for n, (text, reason) in enumerate(words.items()):
            for helper in (False, True):
                with self.subTest(text, helper=helper):
                    w.new()
                    self.idle()
                    self.state(codex={"mode": "quota", "refusal": text, "code": "usageLimitExceeded" if reason == limit else "other"},
                               claude={"handoffs": [CODE]})
                    self.send("Build it", provider="claude" if helper else "codex")
                    self.idle()
                    if helper:
                        event, = (e[2] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "helper")
                        self.assertEqual(event["state"], "failed")
                        self.assertIn(reason, event["reason"])
                        report = [c["report"] for c in self.calls("claude") if "report" in c][-1]
                        self.assertIn(text, report)
                        self.assertEqual("reached your usage limit" in report, reason == limit)
                    else:
                        self.assertIn(reason, w.chat.stopped_reason)
                        self.assertTrue(w.session.retryable)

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
