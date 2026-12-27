"""Every client's own reports become the same steps. Shapes follow recorded sessions."""
from __future__ import annotations

from types import SimpleNamespace
import unittest

from nexus_terminal import agy_acp, codex_rpc, providers, steps

KEY = "sk-" + "a" * 24


class Recorder(unittest.TestCase):
    def collect(self, name):
        self.seen, self.drafts = [], []
        return providers.Collector(name, on_step=lambda p, s: self.seen.append(s), on_draft=lambda p, t: self.drafts.append(t))

    def last(self):
        return {s["id"]: s for s in self.seen}

    def one(self, kind):
        found = [s for s in self.last().values() if s["kind"] == kind]
        self.assertEqual(len(found), 1, found)
        return found[0]


class Codex(Recorder):
    def item(self, col, done=True, **item):
        for method in ("item/started", "item/completed")[:1 + done]:
            codex_rpc._messages({"method": method, "params": {"item": item}}, col)

    def test_a_private_path_is_hidden_inside_a_combined_change_as_well(self):
        name = "docs/someone@example.com/notes.md"
        col = self.collect("codex")
        self.item(col, id="a", type="fileChange", status="completed",
                  changes=[{"path": p, "kind": {"type": "add"}, "diff": "x"} for p in (name, "b.md")])
        self.assertNotIn("someone@example.com", str(self.one("edit")))
        col = self.collect("agy")
        agy_acp.Antigravity.update(None, {"sessionUpdate": "tool_call_update", "toolCallId": "call-1", "kind": "edit",
                                          "status": "completed", "content": [
            {"type": "diff", "path": p, "oldText": "", "newText": "x"} for p in (name, "b.md")]}, col, {})
        self.assertNotIn("someone@example.com", str(self.one("edit")))

    def test_an_exit_code_that_only_the_text_tells_counts(self):
        for code, state in ((2, "failed"), (0, "ok")):
            col = self.collect("agy")
            agy_acp.Antigravity.update(None, {"sessionUpdate": "tool_call_update", "toolCallId": "call-1", "kind": "execute",
                                              "status": "completed", "rawInput": {"CommandLine": "npm test"},
                                              "rawOutput": {"output": f"Command exited with code {code}.\nCommand output:\ndone"}},
                                       col, {})
            step = self.one("command")
            self.assertEqual((step["state"], step["code"], step["output"]), (state, code, "done"))

    def test_a_command_shows_its_own_text_output_and_code(self):
        col = self.collect("codex")
        run = '"C:\\\\Program Files\\\\PowerShell\\\\7\\\\pwsh.exe" -Command \'python app.py\''
        self.item(col, id="a", type="commandExecution", command=run, status="failed", exitCode=3,
                  commandActions=[{"type": "unknown", "command": "python app.py"}], aggregatedOutput="line\r\nTraceback\n")
        self.item(col, id="b", type="commandExecution", command=run, status="declined", commandActions=[])
        first, second = self.last().values()
        self.assertEqual((first["kind"], first["title"], first["state"], first["code"]), ("command", "python app.py", "failed", 3))
        self.assertIn("Traceback", first["output"])
        self.assertEqual((second["title"], second["state"]), ("python app.py", "denied"))

    def test_live_output_arrives_before_the_command_ends(self):
        col = self.collect("codex")
        self.item(col, False, id="a", type="commandExecution", command="pytest", commandActions=[])
        codex_rpc._messages({"method": "item/commandExecution/outputDelta", "params": {"itemId": "a", "delta": "3 passed"}}, col)
        self.assertEqual((self.seen[-1]["output"], self.seen[-1]["state"]), ("3 passed", "running"))

    def test_live_output_keeps_its_lines_and_says_what_is_missing(self):
        col = self.collect("codex")
        self.item(col, False, id="a", type="commandExecution", command="pytest", commandActions=[])
        def more(text):
            col.steps.shown_at = 0
            codex_rpc._messages({"method": "item/commandExecution/outputDelta", "params": {"itemId": "a", "delta": text}}, col)
        for text in ("line1\n", "line2", "\n", "line3"):
            more(text)
        self.assertEqual(self.seen[-1]["output"], "line1\nline2\nline3")
        for _ in range(40):
            more("x" * 999 + "\n")
        self.assertTrue(self.seen[-1]["output"].startswith("… 28,0"), self.seen[-1]["output"][:20])

    def test_a_command_shows_no_shell_around_it_and_its_code_decides(self):
        col = self.collect("codex")
        run = '"C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -Command \'npm test\''
        self.item(col, id="a", type="commandExecution", command=run, status="completed", exitCode=2, aggregatedOutput="1 failed",
                  commandActions=[{"type": "unknown", "command": run}])
        self.assertEqual((self.one("command")["title"], self.one("command")["state"]), ("npm test", "failed"))

    def test_private_text_split_over_pieces_stays_hidden_in_a_thought(self):
        col = self.collect("codex")
        for piece in ("Ask some", "one@exam", "ple.com and use ", KEY[:9], KEY[9:], " now"):
            col.steps.shown_at = 0
            codex_rpc._messages({"method": "item/reasoning/summaryTextDelta", "params": {"delta": piece}}, col)
        col.steps.rest()
        for step in self.seen:
            self.assertNotIn("one@exam", step["output"])
            self.assertNotIn(KEY[:9], step["output"])
        self.assertEqual(self.one("think")["output"], "Ask <account> and use <secret> now")

    def test_a_helper_of_its_own_is_named(self):
        col = self.collect("codex")
        for kind in ("started", "interacted", "completed"):
            self.item(col, id=kind, type="subAgentActivity", kind=kind, agentPath="/root/code_writer", agentThreadId="t")
        self.assertEqual(self.one("tool")["title"], "Codex · code_writer")

    def test_reads_searches_and_changes(self):
        col = self.collect("codex")
        self.item(col, id="r", type="commandExecution", command="x", status="completed", aggregatedOutput="PASSWORD=hunter2\nb",
                  commandActions=[{"type": "read", "command": "Get-Content app.py", "name": "app.py", "path": "app.py"}])
        self.item(col, id="s", type="commandExecution", command="x", status="completed", aggregatedOutput="app.py:1",
                  commandActions=[{"type": "search", "command": "rg main", "query": "main", "path": None}])
        self.item(col, id="e", type="fileChange", status="completed", changes=[
            {"path": "app.py", "kind": {"type": "update"}, "diff": "@@ -4,3 +4,3 @@\n a\n-b\n+c\n d\n"},
            {"path": "new.py", "kind": {"type": "add"}, "diff": "one\ntwo\n"}])
        read, change = self.one("read"), self.one("edit")
        self.assertEqual((read["title"], read["count"], read["output"]), ("app.py", 2, ""))
        self.assertNotIn("hunter2", str(self.seen))
        self.assertEqual(self.one("search")["title"], "main")
        self.assertEqual((change["added"], change["removed"], change["title"]), (3, 1, "app.py, new.py"))
        self.assertIn(["-", 5, "b"], change["diff"])
        self.assertIn(["+", 5, "c"], change["diff"])
        self.assertIn(["+", 2, "two"], change["diff"])

    def test_a_search_without_a_match_is_not_a_failure(self):
        for code, state in ((1, "ok"), (2, "failed")):
            col = self.collect("codex")
            self.item(col, id="s", type="commandExecution", command="rg x", status="failed", exitCode=code, aggregatedOutput="",
                      commandActions=[{"type": "search", "command": "rg x", "query": "x"}])
            self.assertEqual(self.one("search")["state"], state)

    def test_plan_thought_and_words_in_progress(self):
        col = self.collect("codex")
        send = lambda method, **params: codex_rpc._messages({"method": method, "params": params}, col)  # noqa: E731
        send("turn/plan/updated", plan=[{"step": "Read", "status": "completed"}, {"step": "Edit", "status": "inProgress"}])
        self.assertEqual(self.one("plan")["items"], [["done", "Read"], ["active", "Edit"]])
        send("item/reasoning/summaryTextDelta", delta="Compare both ")
        self.assertEqual(self.one("think")["output"], "Compare both")
        send("item/agentMessage/delta", itemId="m", delta=f"The key {KEY[:9]}")
        self.assertEqual(self.one("think")["state"], "running")
        self.assertEqual(self.drafts, ["The key "])  # half a key stays back
        col._drafted = 0
        send("item/agentMessage/delta", itemId="m", delta=KEY[9:] + " works.\n")
        self.assertEqual(self.drafts[-1], "The key <secret> works.\n")
        col._drafted = 0
        send("item/agentMessage/delta", itemId="n", delta="Next one ")
        self.assertEqual(self.drafts[-1], "Next one ")


class Claude(Recorder):
    def call(self, col, name, ident="t1", **args):
        col._claude({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": ident, "name": name, "input": args}]}})

    def reply(self, col, content, ident="t1", error=False, detail=None):
        col._claude({"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": ident, "content": content, "is_error": error}]}, "tool_use_result": detail})

    def test_edit_uses_the_real_line_numbers_once_they_are_known(self):
        col = self.collect("claude")
        self.call(col, "Edit", file_path="app.py", old_string="a\nb", new_string="a\nc")
        self.assertEqual(self.seen[-1]["state"], "running")
        self.assertIn(["+", None, "c"], self.seen[-1]["diff"])
        self.reply(col, "ok", detail={"structuredPatch": [{"oldStart": 40, "newStart": 41, "lines": [" a", "-b", "+c"]}]})
        done = self.one("edit")
        self.assertEqual((done["state"], done["added"], done["removed"]), ("ok", 1, 1))
        self.assertIn(["-", 41, "b"], done["diff"])
        self.assertIn(["+", 42, "c"], done["diff"])

    def test_failures_keep_their_reason_and_new_files_are_named_so(self):
        col = self.collect("claude")
        self.call(col, "Write", "w", file_path="new.py", content="x\n")
        self.reply(col, "File created", "w", detail={"type": "create", "structuredPatch": []})
        self.assertEqual((self.one("edit")["change"], self.one("edit")["added"]), ("add", 1))
        self.call(col, "PowerShell", "p", command="nosuch")
        self.reply(col, "Exit code 1\nnosuch: not found", "p", error=True)
        failed = self.one("command")
        self.assertEqual((failed["state"], failed["code"], failed["output"]), ("failed", 1, "nosuch: not found"))

    def test_a_refused_tool_is_not_a_failed_one(self):
        for text, state in (("Permission to use Bash has been denied.", "denied"), ("The user doesn't want to proceed", "denied"),
                            ("Exit code 1\nls: Permission denied", "failed")):
            col = self.collect("claude")
            self.call(col, "Bash", command="x")
            self.reply(col, text, error=True)
            self.assertEqual(self.one("command")["state"], state, text)

    def test_todo_and_internal_tools(self):
        col = self.collect("claude")
        self.call(col, "TodoWrite", todos=[{"content": "Read", "status": "completed"}, {"content": "Write", "status": "pending"}])
        self.assertEqual(self.one("plan")["items"], [["done", "Read"], ["todo", "Write"]])
        for name in ("ToolSearch", "AskUserQuestion", "mcp__nexus__delegate"):
            self.call(col, name, name, query="x")
        self.assertEqual([s["kind"] for s in self.seen], ["plan"])

    def test_streamed_words_restart_with_every_block(self):
        col = self.collect("claude")
        def stream(**event):
            col._drafted = 0
            col._claude({"type": "stream_event", "event": event})
        stream(type="content_block_start")
        stream(type="content_block_delta", delta={"type": "text_delta", "text": "First part "})
        stream(type="content_block_start")
        stream(type="content_block_delta", delta={"type": "text_delta", "text": "Second "})
        col._claude({"type": "stream_event", "parent_tool_use_id": "x", "event": {
            "type": "content_block_delta", "delta": {"type": "text_delta", "text": "nested "}}})
        self.assertEqual(self.drafts, ["First part ", "Second "])
        self.assertFalse(col.text)

    def test_a_thought_ends_when_the_answer_starts(self):
        col = self.collect("claude")
        for delta in ({"type": "thinking_delta", "thinking": "Look first"}, {"type": "text_delta", "text": "Here "}):
            col._claude({"type": "stream_event", "event": {"type": "content_block_delta", "delta": delta}})
        self.assertEqual((self.one("think")["state"], self.one("think")["output"]), ("ok", "Look first"))

    def test_a_call_that_is_still_being_written_is_reported(self):
        told = []
        col = providers.Collector("claude", on_activity=lambda p, a: told.append(a))
        for name in ("Bash", "Write", "Read"):
            col._claude({"type": "stream_event", "event": {"type": "content_block_start", "content_block": {"type": "tool_use", "name": name}}})
        self.assertEqual(told, ["compose_command", "compose_file"])


class Antigravity(Recorder):
    def setUp(self):
        self.pending = {}
        stage = SimpleNamespace(write=True, effort=None, model=None)
        self.client = agy_acp.Antigravity(SimpleNamespace(stage=stage, interactive=True, native_review=True))

    def update(self, col, **update):
        self.client.update({"sessionUpdate": "tool_call_update", **update}, col, self.pending)

    def test_tool_calls(self):
        col = self.collect("agy")
        self.update(col, sessionUpdate="tool_call", toolCallId="p", name="update_steps", kind="other", status="in_progress",
                    rawInput={"steps": [{"title": "Read", "status": "done"}, {"title": "Run", "status": "in_progress"}]})
        self.update(col, sessionUpdate="agent_thought_chunk", content={"type": "text", "text": "Short summary"})
        self.update(col, sessionUpdate="tool_call", toolCallId="c", name="run_command", kind="execute", status="in_progress",
                    title="Run", rawInput={"CommandLine": "pytest"})
        self.update(col, toolCallId="c", status="completed",
                    rawOutput={"output": "Command exited with code 2.\n\nCommand output:\n1 failed", "exit_code": 2})
        self.update(col, sessionUpdate="tool_call", toolCallId="e", name="edit_file", kind="edit", status="in_progress",
                    title="Edit", rawInput={"Path": "app.py"})
        self.update(col, toolCallId="e", status="completed", content=[
            {"type": "diff", "path": "app.py", "oldText": "a\n", "newText": "a\nb\n"}])
        self.assertEqual(self.one("plan")["items"], [["done", "Read"], ["active", "Run"]])
        self.assertEqual((self.one("think")["output"], self.one("think")["state"]), ("Short summary", "ok"))
        run = self.one("command")
        self.assertEqual((run["title"], run["state"], run["code"], run["output"]), ("pytest", "failed", 2, "1 failed"))
        self.assertEqual((self.one("edit")["added"], self.one("edit")["removed"]), (1, 0))

    def test_one_call_can_change_two_files(self):
        col = self.collect("agy")
        self.update(col, sessionUpdate="tool_call", toolCallId="e", kind="edit", status="in_progress", title="Edit")
        self.update(col, toolCallId="e", status="completed", content=[
            {"type": "diff", "path": "a.py", "oldText": "1\n", "newText": "2\n"},
            {"type": "diff", "path": "b.py", "oldText": "", "newText": "x\ny\n"}])
        change = self.one("edit")
        self.assertEqual((change["title"], change["added"], change["removed"]), ("a.py, b.py", 3, 1))
        self.assertIn(["@", None, "b.py"], change["diff"])
        self.assertIn(["-", 1, "1"], change["diff"])

    def test_arguments_that_arrive_late_name_the_step(self):
        col = self.collect("agy")
        self.update(col, sessionUpdate="tool_call", toolCallId="c", kind="execute", status="in_progress", title="Run")
        self.update(col, toolCallId="c", status="in_progress", rawInput={"CommandLine": "pytest"})
        self.assertEqual(self.seen[-1]["title"], "pytest")

    def test_print_mode_of_a_research_helper(self):
        col = self.collect("agy")
        def tool(index, name, parameters, state="DONE", **result):
            for now, more in (("ACTIVE", {}), (state, result)):
                col._agy({"event": "step_update", "step_update": {"step_index": index, "state": now, "step_type": "tool",
                          "tool_name": name, "tool_info": {"name": name, "parameters": parameters, **more}}})
        tool(3, "read_file", {"Path": "app.py"}, output="12 lines, 130 bytes")
        tool(4, "grep_search", {"Query": "load_config"}, output="app.py:3")
        tool(5, "search_web", {"query": "Qt 6 notes"}, output="found")
        tool(6, "run_command", {"CommandLine": "ls"}, "ERROR", error={
            "type": "TOOL_ERROR", "message": 'permission check failed for command "ls": Permission denied'})
        tool(7, "update_steps", {"steps": [{"title": "Read", "status": "done"}, {"title": "Run", "status": "failed"}]})
        self.assertEqual((self.one("read")["title"], self.one("read")["count"]), ("app.py", 12))
        self.assertEqual((self.one("search")["title"], self.one("search")["state"]), ("load_config", "ok"))
        self.assertEqual(self.one("web")["title"], "Qt 6 notes")
        self.assertEqual((self.one("command")["title"], self.one("command")["state"]), ("ls", "denied"))
        self.assertEqual(self.one("plan")["items"], [["done", "Read"], ["failed", "Run"]])


class Limits(Recorder):
    def test_an_unfinished_step_is_closed_with_its_turn(self):
        for ok, state in ((True, "unknown"), (False, "stopped")):  # nobody said how it went
            col = self.collect("claude")
            col._claude({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "sleep 9"}}]}})
            col.steps.close(ok)
            self.assertEqual(self.one("command")["state"], state)

    def test_an_unconfirmed_change_and_an_open_plan_do_not_stay_running(self):
        for ok in (True, False):
            col = self.collect("claude")
            col._claude({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "w", "name": "Write", "input": {"file_path": "a.py", "content": "x"}},
                {"type": "tool_use", "id": "p", "name": "TodoWrite", "input": {"todos": [{"content": "A", "status": "in_progress"}]}}]}})
            col.steps.close(ok)
            self.assertEqual(self.one("edit")["state"], "unknown" if ok else "stopped")
            self.assertEqual(self.one("plan")["state"], "ok" if ok else "stopped")

    def test_secrets_and_sizes(self):
        step = steps.Step("a", "command", output=steps.tail("x" * 50_000 + "\n" + KEY))
        self.assertFalse(KEY in step.output)
        self.assertLess(len(step.output), steps.OUTPUT + 40)
        steps.compare(step, "", "\n".join(map(str, range(5_000))))
        self.assertEqual((step.added, len(step.diff)), (5_000, steps.LINES))
        kept = steps.compact(step.snapshot())
        self.assertLess(len(kept["output"]), steps.SAVED[0] + 40)
        self.assertEqual(len(kept["diff"]), steps.SAVED[1])
        self.assertEqual(steps.restored(kept)["added"], 5_000)

    def test_a_record_from_elsewhere_is_skipped(self):
        good = steps.Step("a", "command", "ls").snapshot()
        self.assertEqual(steps.restored(good), good)
        for bad in (None, [], {}, {**good, "kind": "magic"}, {**good, "state": 1}, {**good, "later": 1}, {**good, "title": 3},
                    {**good, "diff": [1]}, {**good, "items": [["done"]]}):
            self.assertIsNone(steps.restored(bad), bad)


if __name__ == "__main__":
    unittest.main()
