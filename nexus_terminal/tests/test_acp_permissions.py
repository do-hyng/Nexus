"""No credentials, browser, paid turns or client configuration in these transport tests."""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from nexus_terminal import agy_acp as acp, approvals, providers
from nexus_terminal.transport import Interrupted


def options(model="gemini-9-pro", level="Extra", mode="default"):
    return {"configOptions": [
        {"id": "model", "currentValue": model, "options": [{"options": [{"value": "gemini-9-pro"}]}]},
        {"id": "mode", "currentValue": mode},
        {"id": "thought_level", "currentValue": level, "options": [{"value": "Extra"}, {"value": "High"}]}
    ]}


class Protocol(TestCase):
    def setUp(self):
        self.stage = SimpleNamespace(write=True, web=False, kind="code",
                                     model="gemini-9-pro-xhigh", effort="xhigh")
        self.w = SimpleNamespace(stage=self.stage, remote="a", cwd=".", interactive=True, pipe=Mock())
        self.clock = Mock()
        self.clock.ask.return_value = True
        self.adapter = acp.Antigravity(self.w)
        self.choices = [{"optionId": "never", "kind": "reject_always"},
                        {"optionId": "always", "kind": "allow_always"},
                        {"optionId": "no", "kind": "reject_once"},
                        {"optionId": "yes", "kind": "allow_once"}]
        self.body = {"sessionId": "a", "toolCall": {"toolCallId": "b"}, "options": self.choices}
        self.pending = {"b": {"kind": "execute", "rawInput": {"CommandLine": "Get-Date"}}}

    def decision(self, body=None, pending=None):
        outcome = acp._permission(self.w, self.clock, self.body if body is None else body,
                                  self.pending if pending is None else pending)["outcome"]
        return outcome.get("optionId", outcome["outcome"])

    def test_explicit_command_questions_only_and_no_saved_client_permissions(self):
        for write in (True, False):
            self.stage.write = write
            argv = acp.arguments(["agy"], self.stage, ".")
            self.assertEqual(argv[-2:], ["acp", "--disable-telemetry"])
            settings = json.loads(argv[argv.index("--settings")+1])
            self.assertFalse(settings["allowNonWorkspaceAccess"])
            self.assertFalse(settings["useG1Credits"])
            rules = settings["permissions"]
            self.assertIn("command(*)", rules["ask" if write else "deny"])
            self.assertIn("mcp(*)", rules["deny"])
            self.assertIn("read_url(*)", rules["deny"])
            self.assertNotIn("--dangerously-skip-permissions", argv)
            self.assertEqual("--mode" in argv, write)
            if not write:
                self.assertIn("write_file(*)", rules["deny"])

    def test_single_use_only_and_hash_changes_with_folder_or_input(self):
        self.assertEqual(self.decision(), "yes")
        first = self.clock.ask.call_args[0][0]
        self.assertTrue(first.repeat_id)
        self.assertEqual(first.categories, ("command",))
        self.assertEqual(self.decision(), "yes")
        self.assertEqual(first.repeat_id, self.clock.ask.call_args[0][0].repeat_id)
        self.w.cwd = "other"
        self.decision()
        self.assertNotEqual(first.repeat_id, self.clock.ask.call_args[0][0].repeat_id)
        self.w.cwd = "."
        self.pending["b"]["rawInput"]["CommandLine"] += " -Format d"
        self.decision()
        self.assertNotEqual(first.repeat_id, self.clock.ask.call_args[0][0].repeat_id)
        self.clock.ask.return_value = False
        self.assertEqual(self.decision(), "no")

    def test_auto_mode_requires_a_writer_and_an_enabled_native_reviewer(self):
        self.w.native_review = True
        argv = acp.arguments(["agy"], self.stage, ".", native=True)
        policy = json.loads(argv[argv.index("--settings") + 1])
        self.assertEqual(argv[argv.index("--mode") + 1], "auto")
        self.assertIn("--sandbox", argv)
        self.assertFalse(policy["allowNonWorkspaceAccess"] or policy["useG1Credits"])
        self.assertIn("mcp(*)", policy["permissions"]["deny"])
        self.assertIn("read_url(*)", policy["permissions"]["deny"])
        self.assertTrue(all("command(*)" not in rules for rules in policy["permissions"].values()))
        self.adapter.configure(self.clock, options(mode="auto"))
        for mode in ("auto", "default", "accept-edits"):
            self.adapter.update({"sessionUpdate": "current_mode_update", "currentModeId": mode}, None, {})
        with self.assertRaises(Interrupted):
            self.adapter.update({"sessionUpdate": "current_mode_update", "currentModeId": "turbo"}, None, {})
        self.stage.write = False
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, options(mode="auto"))
        self.assertNotIn("--mode", acp.arguments(["agy"], self.stage, ".", native=True))

    def test_reject_bad_options_wrong_chat_stale_call_and_unknown_tool(self):
        for changes in ({"sessionId": "other"}, {"options": 1}, {"options": self.choices[:3]},
                        {"options": self.choices + [{"kind": "allow_once", "optionId": "other"}]},
                        {"options": self.choices + [{"kind": "unknown", "optionId": "yes"}]},
                        {"toolCall": {"toolCallId": "other"}}, {"toolCall": {"toolCallId": "b", "kind": "read"}},
                        {"toolCall": {"toolCallId": "b", "status": "completed"}}):
            self.assertIn(self.decision({**self.body, **changes}), ("no", "cancelled"))
        for change in ({"rawInput": None}, {"status": "completed"}, {"kind": "other"},
                       {"rawInput": {"command": "a", "CommandLine": "b"}}, {"kind": "read"},
                       {"kind": "fetch", "rawInput": {"url": "https://example.test"}}):
            self.assertEqual(self.decision(pending={"b": {**self.pending["b"], **change}}), "no")
        self.clock.ask.assert_not_called()

    def test_read_only_and_review_restrictions(self):
        self.stage.write = False
        self.stage.kind = "question"
        self.assertEqual(self.decision(), "no")
        write = {"b": {"kind": "edit", "rawInput": {"TargetFile": "x"}}}
        read = {"b": {"kind": "read", "rawInput": {"AbsolutePath": "x"}}}
        self.assertEqual(self.decision(pending=write), "no")
        self.assertEqual(self.decision(pending=read), "yes")
        self.stage.kind = "review"
        self.assertEqual(self.decision(pending=read), "no")
        self.clock.ask.assert_called_once()

    def test_duplicate_id_and_cancelled_prompt_cannot_approve_a_second_time(self):
        col = providers.Collector("agy")
        seen = set()
        args = ("req", "session/request_permission", self.body, col, self.pending, seen, self.clock)
        self.adapter.reply(*args)
        self.assertEqual(self.w.pipe.send.call_args.args[0]["result"]["outcome"]["optionId"], "yes")
        self.adapter.reply(*args)
        self.assertEqual(self.w.pipe.send.call_args.args[0]["result"], acp._outcome())
        self.clock.ask.assert_called_once()
        self.clock.ask.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.adapter.reply("another", *args[1:])
        self.assertEqual(self.w.pipe.send.call_args.args[0]["result"], acp._outcome())
        self.adapter.reply("unexpected", "fs/write_text_file", {}, col, {}, seen, self.clock)
        self.assertEqual(self.w.pipe.send.call_args.args[0]["error"]["code"], -32601)

    def test_effort_and_model_change_require_verification(self):
        self.adapter.call = Mock(side_effect=[options(level="High"), options()])
        self.adapter.configure(self.clock, options(model="different", level="High"))
        self.assertEqual(self.w.model, self.stage.model)
        self.assertEqual([c.args[2]["configId"] for c in self.adapter.call.call_args_list],
                         ["model", "thought_level"])
        self.adapter.call = Mock(return_value=options(level="High"))
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, options(level="High"))
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, options(mode="auto"))
        duplicate = options()
        duplicate["configOptions"].append(deepcopy(duplicate["configOptions"][0]))
        with self.assertRaises(Interrupted):
            self.adapter.configure(self.clock, duplicate)
        self.stage.write = False
        with self.assertRaises(Interrupted):
            self.adapter.update({"sessionUpdate": "current_mode_update", "currentModeId": "accept-edits"}, None, {})

    def test_usage_prefers_the_turn_and_rejects_bad_values(self):
        self.assertEqual(acp._usage({"_meta": {"antigravity": {"turnUsage": {
            "inputTokens": 30, "outputTokens": 5, "cachedReadTokens": 90}}},
            "usage": {"inputTokens": 1000}}), {"input": 30, "output": 5, "cached": 90})
        self.assertEqual(acp._usage({"usage": {"input_tokens": -1, "outputTokens": True}}), {})

    def test_codex_turn_wide_and_one_shot_only_cannot_be_remembered(self):
        params = {"threadId": "a", "turnId": "t", "itemId": "i", "command": "Get-Date",
                  "availableDecisions": ["accept", "decline"]}
        worker = self.w
        cmd = {"id": "r", "method": approvals.COMMAND, "params": params}
        self.assertEqual(approvals.codex_reply(cmd, worker, "t", {}, self.clock)["result"], {"decision":"accept"})
        self.assertFalse(self.clock.ask.call_args.args[0].repeat_id)
        rights = {"fileSystem": {"read": ["mydir"]}}
        response = approvals.codex_reply({"id":"r2", "method":approvals.RIGHTS,
                                         "params": {**params, "permissions":rights}}, worker, "t", {}, self.clock)
        self.assertEqual(response["result"], {"permissions":rights, "scope":"turn"})
        self.assertFalse(self.clock.ask.call_args.args[0].repeat_id)
