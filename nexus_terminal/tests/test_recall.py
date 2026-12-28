"""A local history lookup belongs only to the active main agent, independently of helper permissions."""
from pathlib import Path
import json
import os
import tempfile
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from nexus_terminal import agy_acp, bridge, crew, lead, planner, team, workers


class Recall(TestCase):
    def agent(self, provider):
        self.crew = crew.Crew(".", NS(links={}), Mock(), None, None, main=provider)
        self.crew.recall = Mock(return_value="An earlier message.")
        self.clock = Mock(crew=self.crew)
        stage = planner.Stage("Main", "chat", provider, "model", None, write=False)
        with patch.object(lead, "Pipe"):
            self.worker = lead.LeadWorker(stage, ".", ["fake"], {"id": "main"},
                                          lead.Lead("read", (team.recall_tool(),), crew=self.crew), None)
        self.worker.started, self.worker.calls = True, {}
        return self.worker

    def test_only_the_exact_main_turn_can_read_without_any_helper(self):
        w = self.agent("codex")
        self.assertEqual(w.key, lead.key_for("codex", True))
        self.assertNotEqual(w.key, lead.key_for("codex"))
        self.assertEqual(team.offered(w.lead.tools), [])

        def send(**params):
            self.clock.receive.return_value = {"id": "call", "method": "item/tool/call", "params": {
                "threadId": "main", "turnId": "current", "tool": "recall", "arguments": {}, **params}}
            w.rpc._received(self.clock, "current")
            return w.pipe.send.call_args.args[0]["result"]["success"]

        w.rpc.children["child"] = Mock(turn="current")
        for fields in ({"threadId": "child"}, {"threadId": "else"}, {"turnId": "old"}, {"turnId": None},
                       {"namespace": "else"}, {"tool": "delegate"}, {"tool": "collect"}, {"tool": "other"}):
            self.assertFalse(send(**fields))
        self.assertTrue(send(arguments={"turn": 1, "offset": 8}))
        w.lead = lead.Lead("read", ({"name": "delegate"},), crew=self.crew)
        self.assertFalse(send())
        self.crew.recall.assert_called_once_with({"turn": 1, "offset": 8})
        self.crew._begin.assert_not_called()
        self.assertFalse(self.crew.jobs or self.crew.owed or self.crew.handed)

    def test_bad_selectors_expired_crew_helpers_and_local_errors(self):
        w = self.agent("claude")

        def send(args):
            return self.crew.call("recall", args, self.clock, w, lambda ok, text: (ok, text))

        for args in (None, [], {"session": "other"}, {"query": " "}, {"query": "x" * 201},
                     {"turn": True}, {"turn": 0}, {"offset": -1}, {"offset": 0.0}):
            self.assertFalse(send(args)[0])
        w.stage.kind = "code"
        self.assertFalse(send({})[0])
        w.stage.kind = "chat"
        self.clock.crew = None
        self.assertFalse(send({})[0])
        self.clock.crew = self.crew
        self.crew.recall.assert_not_called()
        self.crew.recall.side_effect = OSError("private error")
        ok, message = send({})
        self.assertFalse(ok)
        self.assertNotIn("private", message)
        self.crew.finish()
        self.assertFalse(send({})[0])
        self.crew.recall.assert_called_once_with({})

    def test_claude_hook_and_tool_call_reject_foreign_and_child_requests(self):
        w = self.agent("claude")
        name = "mcp__nexus__recall"
        self.assertIn(name, w._claude_arguments())
        denied = w._tool_check({"input": {"tool_name": name, "agent_id": "child"}})
        self.assertEqual(denied["hookSpecificOutput"]["permissionDecision"], "deny")
        for envelope, error in (({"session_id": "other"}, True), ({"parent_tool_use_id": "child"}, True), ({}, False)):
            params = {"name": "recall", "arguments": {"query": "sample"}, "_meta": {"claudecode/toolUseId": "use"}}
            w.control({"type": "control_request", "request_id": "r", **envelope, "request": {
                "subtype": "mcp_message", "server_name": "nexus", "message": {
                    "id": 1, "method": "tools/call", "params": params}}}, self.clock)
            reply = w.pipe.send.call_args.args[0]["response"]["response"]["mcp_response"]
            self.assertEqual(reply["result"]["isError"], error)
        self.crew.recall.assert_called_once_with({"query": "sample"})
        self.assertNotEqual(w.calls["use"], "r")

    def test_concurrent_read_only_chats_keep_separate_antigravity_rules_across_resume(self):
        stage = planner.Stage("Main", "chat", "agy", "model", None, write=False)
        search = (team.recall_tool(),)
        helpers = ({"name": "delegate"}, {"name": "collect"}, *search)

        def launch(sid, tools, link=None):
            journal = NS(sid=sid, brief=False, rounds=1)
            worker = workers.Worker(stage, tmp, ["agy"], link or {}, interactive=True,
                                    journal=journal, lead=lead.Lead("read", tools))
            worker.bind((link or {}).get("id", "remote-" + sid))
            args = pipe.call_args.args[0]
            worker.close()  # release the profile before the fixture removes its temporary home
            return Path(args[args.index("--gemini-dir") + 1]), worker.link(journal)

        def allowed(folder):
            settings = json.loads((folder / "antigravity-cli" / "settings.json").read_text("utf-8"))
            return [p for p in settings["permissions"]["allow"] if p.startswith("mcp(")]

        with tempfile.TemporaryDirectory() as tmp, patch.object(agy_acp, "base_dir", return_value=Path(tmp)), \
                patch.object(Path, "home", return_value=Path(tmp)), patch.object(workers, "Bridge"), \
                patch.object(workers, "Pipe") as pipe:
            one, link = launch("first", helpers)
            two, second = launch("second", search)
            self.assertNotEqual(one, two)
            self.assertEqual(allowed(one), ["mcp(nexus/delegate)", "mcp(nexus/collect)", "mcp(nexus/recall)"])
            self.assertEqual(allowed(two), ["mcp(nexus/recall)"])
            stage.model = "another"
            resumed, again = launch("second", helpers, second)
            self.assertEqual((resumed, again["id"]), (two, second["id"]))
            self.assertEqual(allowed(two), allowed(one))
            self.assertEqual(launch("first", search, link)[0], one)
            self.assertEqual(allowed(one), ["mcp(nexus/recall)"])
            self.assertIn("mcp(nexus/delegate)", allowed(two))

            # A saved conversation from the first shared-chat release still belongs to its original directory.
            legacy = agy_acp.home(stage, tmp, tools=search)
            self.assertEqual(launch("older", search, {"id": "old-chat"})[0], legacy)
            self.assertNotIn(legacy, {one, two})

    @skipUnless(os.name == "nt", "Windows settings file sharing")
    def test_two_active_legacy_chats_can_share_only_matching_rules(self):
        stage = planner.Stage("Main", "chat", "agy", "model", None, write=False)
        search = (team.recall_tool(),)
        helpers = ({"name": "delegate"}, {"name": "collect"}, *search)
        with tempfile.TemporaryDirectory() as tmp, patch.object(agy_acp, "base_dir", return_value=Path(tmp)), \
                patch.object(Path, "home", return_value=Path(tmp)):
            folder = agy_acp.home(stage, tmp, tools=helpers)
            rules = folder / "antigravity-cli" / "settings.json"
            with agy_acp.legacy_settings(stage, tmp, False, helpers):
                with agy_acp.legacy_settings(stage, tmp, False, helpers):
                    with self.assertRaises(agy_acp.Interrupted):
                        with agy_acp.legacy_settings(stage, tmp, False, search):
                            self.fail("A live session lost its rules")
                self.assertIn("mcp(nexus/delegate)", rules.read_text(encoding="utf-8"))
            with patch.object(agy_acp.providers, "secret_paths", side_effect=[[".env"]]) as scan, \
                    patch.object(workers, "Bridge"), patch.object(workers, "Pipe") as pipe, \
                    agy_acp.legacy_settings(stage, tmp, False, search) as ready:
                workers.Worker(stage, tmp, ["agy"], {"id": "old-chat"}, interactive=True,
                               lead=lead.Lead("read", search), prepared_home=ready)
                scan.assert_called_once()
                pipe.assert_called_once()
                self.assertNotIn("mcp(nexus/delegate)", rules.read_text(encoding="utf-8"))

    def test_antigravity_scopes_the_server_and_does_not_confirm_quoted_reports(self):
        tools = (team.recall_tool(),)
        stage = NS(kind="chat", write=False, web=False)
        with tempfile.TemporaryDirectory() as tmp, patch.object(agy_acp, "base_dir", return_value=Path(tmp)), \
                patch.object(Path, "home", return_value=Path(tmp)):
            normal = agy_acp.home(stage, tmp)
            shared = agy_acp.home(stage, tmp, tools=tools)
            self.assertNotEqual(normal, shared)
            policy = json.loads((shared / "antigravity-cli" / "settings.json").read_text(encoding="utf-8"))
            self.assertEqual([p for p in policy["permissions"]["allow"] if p.startswith("mcp(")], ["mcp(nexus/recall)"])
            self.assertEqual(agy_acp.home(stage, tmp, tools=(*tools, {"name": "delegate"})), shared)
        server = bridge.Bridge(tools)
        self.addCleanup(server.close)
        read = bridge.Call("recall", {}, "read")
        self.assertFalse(server.ask(read)[0])
        with server.prompt("main"):
            self.assertFalse(server.ask(read, {"sessionId": "other"})[0])
            self.assertFalse(server.ask(read, {"agent_id": "child"})[0])
        report = bridge.Call("collect", {}, "collect")
        clock = Mock(crew=NS(handed={report: []}))
        agy_acp.Antigravity.confirm({"status": "completed", "rawOutput": report.wrap("r", "earlier words"),
                                    "rawInput": {"ServerName": "nexus", "ToolName": "recall"}}, clock)
        clock.arrived.assert_not_called()
