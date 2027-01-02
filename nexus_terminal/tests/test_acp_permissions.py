"""No credentials, browser, paid turns or client configuration in these transport tests."""
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_terminal import agy_acp as acp, approvals, providers
from nexus_terminal.transport import Clock, Interrupted


def options(model="gemini-9-pro", level="Extra", mode="default"):
    return {"configOptions": [
        {"id": "model", "currentValue": model, "options": [{"options": [{"value": "gemini-9-pro"}]}]},
        {"id": "mode", "currentValue": mode},
        {"id": "thought_level", "currentValue": level, "options": [{"value": "Extra"}, {"value": "High"}]}
    ]}


class Protocol(TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.data = Path(area.name) / "data"
        self.project = Path(area.name) / "project"
        self.project.mkdir()
        mocked = patch.object(acp, "base_dir", return_value=self.data)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.stage = SimpleNamespace(provider="agy", write=True, web=False, kind="code",
                                     model="gemini-9-pro-xhigh", effort="xhigh")
        self.w = SimpleNamespace(stage=self.stage, remote="a", cwd=".", interactive=True, pipe=Mock(), reads=False)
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
        reply, _ = acp._permission(self.w, self.clock, self.body if body is None else body,
                                   self.pending if pending is None else pending)
        outcome = reply["outcome"]
        return outcome.get("optionId", outcome["outcome"])

    def test_only_an_explicit_answer_is_a_decision(self):
        clock = Clock(10, None, None)
        self.assertIsNone(clock.ask(None))
        codex = {"id": "r", "method": approvals.COMMAND, "params": {
            "threadId": "a", "turnId": "t", "itemId": "i", "command": "Get-Date"}}
        claude = {"request_id": "r", "request": {
            "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "Get-Date"}}}
        for answer in (None, True, False, 1, 0, "true"):
            with self.subTest(answer=answer):
                clock.approval = Mock(return_value=answer)
                reply, decision = acp._permission(self.w, clock, self.body, self.pending)
                self.assertIs(decision, answer if isinstance(answer, bool) else None)
                self.assertEqual(reply, acp._outcome("yes" if answer is True else "no"))
                code = approvals.codex_reply(codex, self.w, "t", {}, clock)
                self.assertEqual(code["result"]["decision"], "accept" if answer is True else "decline")
                stream = approvals.claude_reply(claude, self.w, clock)
                self.assertEqual(stream["response"]["response"]["behavior"], "allow" if answer is True else "deny")
                self.assertEqual(clock.approval.call_count, 3)

    def rules_in(self, argv):
        folder = Path(argv[argv.index("--gemini-dir") + 1])
        self.assertTrue(folder.is_relative_to(self.data))  # never the user's own client folder
        return json.loads((folder / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))

    def test_the_sandbox_hint_joins_the_users_own_instructions(self):
        own = Path(self.project) / "own"
        (own / ".gemini").mkdir(parents=True)
        for text in ("", "답은 짧게"):
            (own / ".gemini" / "GEMINI.md").write_text(text, encoding="utf-8")
            for write in (True, False):
                self.stage.write = write
                with patch.object(Path, "home", return_value=own):
                    notes = acp.home(self.stage, self.project) / "GEMINI.md"
                self.assertEqual(notes.read_text(encoding="utf-8") if notes.is_file() else "", "\n\n".join(filter(None, (text, acp.SANDBOX_HINT if write else ""))))

    def test_explicit_command_questions_only_and_no_saved_client_permissions(self):
        for write in (True, False):
            self.stage.write = write
            argv = acp.arguments(["agy"], self.stage, self.project)
            self.assertEqual((argv[1], argv[-1]), ("acp", "--disable-telemetry"))
            # The server accepts these and does nothing with them.
            self.assertFalse({"--settings", "--mode", "--model", "--effort", "--sandbox"} & set(argv))
            settings = self.rules_in(argv)
            self.assertFalse(settings["allowNonWorkspaceAccess"])
            self.assertFalse(settings["useG1Credits"])
            rules = settings["permissions"]
            self.assertEqual("command(*)" in rules["deny"], not write)
            self.assertIn("mcp(*)", rules["deny"])
            self.assertIn("read_url(*)", rules["deny"])
            self.assertNotIn("--dangerously-skip-permissions", argv)
            if not write:
                self.assertIn("write_file(*)", rules["deny"])

    def test_secret_files_are_denied_by_their_exact_path(self):
        for name in (".env", "app/.env.local", "app/keys/site.pem", "app/.env.example", "app/main.py",
                     "lib/.git/config", "node_modules/pkg/.env"):
            file = self.project / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("x", encoding="utf-8")
        root = self.project.as_posix()
        rules = self.rules_in(acp.arguments(["agy"], self.stage, self.project))["permissions"]
        denied = {r[len("read_file("):-1].removeprefix(root + "/") for r in rules["deny"] if r.startswith("read_file(")}
        self.assertEqual(denied, {".git", ".env", "app/.env.local", "app/keys/site.pem", "lib/.git"})
        self.assertFalse([r for r in rules["deny"] if "**" in r])
        self.assertEqual(rules["allow"], [f"read_file({root})", f"write_file({root})"])
        printed = providers.build("agy", ["agy"], model=None, effort=None, write=False, web=True, cwd=str(self.project),
                                  prompt="")[0]
        policy = json.loads(printed[printed.index("--settings") + 1])["permissions"]
        self.assertTrue(set(rules["deny"]) - {"read_url(*)"} <= set(policy["deny"]))
        self.assertLess(sum(map(len, providers.secret_paths(self.project, room=200))), 400)

    def test_the_file_list_leaves_out_secrets_and_bulk(self):
        for name in ("b.py", ".env", ".env.example", "key.pem", "src/a.py", "node_modules/x.js", ".git/config"):
            path = self.project / "listing" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        self.assertEqual(providers.project_files(self.project / "listing"), ([".env.example", "b.py", "src/a.py"], False))
        self.assertEqual(providers.project_files(self.project / "listing", count=2), ([".env.example", "b.py"], True))
        self.assertEqual(providers.project_files(self.project / "listing" / "none"), ([], False))

    def test_a_new_secret_file_is_covered_the_next_time_the_client_starts(self):
        first = acp.arguments(["agy"], self.stage, self.project)
        (self.project / "late.key").write_text("x", encoding="utf-8")
        second = acp.arguments(["agy"], self.stage, self.project)
        self.assertEqual(first, second)
        self.assertIn(f"read_file({self.project.as_posix()}/late.key)", self.rules_in(second)["permissions"]["deny"])
        self.assertEqual(sorted(p.name for p in Path(second[3], "antigravity-cli").iterdir()), ["settings.json"])
        self.stage.web = True
        self.assertNotEqual(acp.arguments(["agy"], self.stage, self.project)[3], first[3])

    def test_the_session_mode_is_set_after_the_session_opens(self):
        def start(native, offered, mode="default"):
            self.w.native_review = native
            sent = []

            def call(clock, method, params):
                sent.append(params["value"])
                return options(mode=params["value"])
            self.adapter.call = call
            opened = options(mode=mode)
            opened["configOptions"][1]["options"] = [{"value": v} for v in offered]
            self.adapter.configure(self.clock, opened)
            return sent
        every = ("default", "accept-edits", "auto", "plan")
        self.assertEqual(start(True, every), ["auto"])
        self.assertEqual(start(False, every), ["accept-edits"])
        self.assertEqual(start(True, every[:2]), ["accept-edits"])  # some accounts have no auto
        self.assertEqual(start(True, ()), [])  # asks more often, never less
        self.assertEqual(start(False, every, mode="auto"), ["accept-edits"])
        self.stage.write = False
        self.assertEqual(start(True, every), [])
        self.assertEqual(start(True, every, mode="auto"), ["default"])

    def test_changed_files_have_usable_paths(self):
        self.assertEqual(acp._local("/C:/work/a.md"), "C:/work/a.md")
        for same in ("C:\\work\\a.md", "a.md", "/srv/a.md", None):
            self.assertEqual(acp._local(same), same)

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
        argv = acp.arguments(["agy"], self.stage, self.project, native=True)
        policy = self.rules_in(argv)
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
        self.assertNotIn("--sandbox", acp.arguments(["agy"], self.stage, self.project, native=True))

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

    def test_free_reading_allows_a_read_and_nothing_else(self):
        self.w.reads, self.stage.write = True, False
        for kind in ("question", "research", "review"):
            self.stage.kind = kind
            for change, expected in (
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:/other/note.txt"}}, "yes"),
                    ({"kind": "search", "rawInput": {"Query": "word", "SearchPath": "D:/other"}}, "yes"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:/other/.env.example"}}, "yes"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:/other/.env"}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "file:///D:/other/.git/config"}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "D:\\other\\.ENV::$DATA"}}, "no"),
                    ({"kind": "read", "rawInput": {"Paths": ["D:/other/note.txt", "D:/other/server.pem"]}}, "no"),
                    ({"kind": "read", "rawInput": {"Files": [{"Path": "D:/other/.env.local"}]}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "note.txt"}, "locations": [{"path": "D:/other/.env"}]}, "no"),
                    ({"kind": "read", "rawInput": {"CommandLine": "Get-Content D:/other/note.txt"}}, "no"),
                    ({"kind": "read", "rawInput": {"AbsolutePath": "note.txt", "command": "Get-Date"}}, "no"),
                    ({"kind": "edit", "rawInput": {"TargetFile": "D:/other/note.txt"}}, "no"),
                    ({"kind": "execute", "rawInput": {"CommandLine": "Get-Date"}}, "no"),
                    ({"kind": "fetch", "rawInput": {"url": "https://example.test"}}, "no")):
                with self.subTest(role=kind, change=change):
                    self.assertEqual(self.decision(pending={"b": change}), expected)
        self.clock.ask.assert_not_called()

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
