"""Events from a client, its own agents and the helper running it have different scopes."""

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import agy_acp, codex_rpc, outbox, providers, team


class ChildTurns(TestCase):
    def test_a_replayed_turn_cannot_reopen_or_end_the_new_one(self):
        rpc = codex_rpc.Codex(SimpleNamespace(remote="parent"))
        child = rpc.children["child"] = codex_rpc.Child(True)
        col = providers.Collector("codex")

        def event(method, **params):
            rpc.child_event({"method": method, "params": {"threadId": "child", **params}}, col)

        event("turn/started", turn={"id": "first"})
        event("item/started", turnId="first", item={"type": "commandExecution", "id": "one", "command": "Get-Date"})
        self.assertIn("one", child.pending)
        event("turn/completed", turn={"id": "first"})
        event("turn/started", turn={"id": "first"})
        self.assertFalse(child.busy)
        self.assertEqual(child.pending, {})
        event("turn/started", turn={"id": "second"})
        event("turn/completed", turn={"id": "first"})
        event("thread/status/changed", turnId="first", status={"type": "idle"})
        self.assertTrue(child.busy)
        for turn in ("first", "second"):
            event("item/completed", turnId=turn, item={"type": "fileChange", "id": turn,
                  "status": "completed", "changes": [{"path": turn + ".py"}]})
        self.assertEqual(col.files, ["second.py"])


class ClientSignals(DesktopFixture):
    def test_a_finished_child_cannot_ask_or_write_in_the_next_turn(self):
        old = {"threadId": "child-1", "turnId": "child-turn-1"}
        events = [
            {"method": "item/commandExecution/requestApproval", "id": "old",
             "params": {**old, "itemId": "child-cmd", "command": "Get-Date", "cwd": str(self.project)}},
            {"method": "item/completed", "params": {**old, "item": {
                "type": "fileChange", "id": "child-edit", "status": "completed", "changes": [{"path": "child.py"}]}}},
        ]
        self.state(codex={"subagents": True, "then": {"subagents": False, "events": events}})
        w = self.launch("codex", "claude")
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        self.send("first", provider="codex")
        self.wait(lambda: w.prompt is not None)
        w.prompt.yes.click()
        self.idle()
        self.assertEqual(w.session.capture[-1]["files"], ["child.py"])
        with patch.object(w.session, "confirm", return_value=False) as ask:
            self.send("second", provider="codex")
            self.idle()
        self.assertEqual(len({t["pid"] for t in self.turns("codex")}), 1)
        self.assertEqual([c["approval"] for c in self.calls("codex") if "approval" in c], ["decline"])
        self.assertEqual((ask.call_count, w.session.capture[-1]["files"]), (0, []))

    def test_a_helper_answer_is_kept_but_its_running_child_was_stopped(self):
        events = [
            {"method": "item/completed", "params": {"item": {
                "type": "subAgentActivity", "id": "sub-1", "kind": "started", "agentThreadId": "child-1"}}},
            {"method": "turn/started", "params": {"threadId": "child-1", "turn": {"id": "child-turn-1"}}},
            {"method": "thread/tokenUsage/updated", "params": {"threadId": "child-1", "turnId": "child-turn-1",
             "tokenUsage": {"total": {"inputTokens": 31, "cachedInputTokens": 18, "outputTokens": 7}}}},
            {"method": "item/completed", "params": {"threadId": "child-1", "turnId": "child-turn-1", "item": {
                "type": "fileChange", "id": "written", "status": "completed", "changes": [{"path": "child.py"}]}}},
        ]
        answer = "Parent answer" + team.ONLY_IF_ASKED + " literal."
        call = {"role": "code", "files": ["child.py"], "task": "Finish child.py."}
        self.state(claude={"handoffs": [call]}, codex={"events": events, "text": answer})
        w = self.launch("claude", "codex")
        w.save(lambda d: team.set_helper(d, "code", provider="codex"))
        w.session.access.select("auto", w.session.cwd)
        w.refresh_access()
        self.send("Use the helper", provider="claude")
        self.wait(lambda: self.turns("codex"))
        job = next(iter(w.session.crew.jobs.values()))
        rpc = job.crew.seats[0].pool.hot["codex"].rpc
        self.wait(lambda: "child-1" in rpc.children and rpc.children["child-1"].busy and rpc.active_turn is None)
        w.stop()
        self.idle()
        self.assertTrue(job.halted)
        self.assertFalse(job.ok)
        self.assertEqual(job.call["answer"]["state"], "stopped")
        self.assertIn("child.py", job.files)
        self.assertEqual(job.call["answer"]["usage"], {"input": 151, "cached": 108, "output": 16, "own": 38, "unmeasured": 1})
        self.assertEqual(job.text.count(answer), 1)
        row = outbox.add([], outbox.REPORT, job.text, job.report_id)
        retry = team.reopened([row])[0]["text"]
        self.assertIn(team.ASKED, retry)
        self.assertIn(answer, retry)
        self.state()
        self.send("What happened?", provider="claude")
        self.idle()
        prompt = self.turns("claude")[-1]["prompt"]
        self.assertIn(team.halted(True, True), prompt)
        self.assertEqual(prompt.count(answer), 1)
        self.send("Thanks", provider="claude")
        self.idle()
        self.assertNotIn(answer, self.turns("claude")[-1]["prompt"])

    def test_policy_change_before_a_helper_prompt_is_not_a_user_decision(self):
        call = {"role": "code", "files": ["one.py"], "task": "Finish one.py"}
        self.state(claude={"handoffs": [call]})
        w = self.launch("claude", "codex")
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="codex", policy="always"))
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        original = w.session._confirm
        jobs = []

        def restricted(request, pool, stopped):
            jobs.extend(w.session.crew.jobs.values())
            with patch.object(type(w.session.access), "mode", return_value="read"):
                return original(request, pool, stopped)

        with patch.object(w.session, "_confirm", restricted):
            self.send("Use the helper", provider="claude")
            self.idle()
        job, = jobs
        self.assertFalse(job.started or job.ok or self.turns("codex"))
        self.assertNotIn("user declined", job.text)
        self.assertIn("permission", job.text)
        self.assertIn("ask the user before you do it yourself", job.text)

    def check_block(self, access, request):
        self.state(agy={"mode": request})
        w = self.launch("agy")
        w.session.access.select(access, w.session.cwd)
        w.refresh_access()
        with patch.object(w.session, "confirm", return_value=False) as ask:
            self.send("Show me a summary", provider="agy")
            self.idle()
        self.assertEqual(ask.call_count, 0)
        self.assertEqual([c["permission"] for c in self.calls("agy") if "permission" in c],
                         ["cancelled" if request == "foreign" else "no"])
        self.assertNotIn(agy_acp.DECLINED, w.session.recap(1))
        self.assertNotIn(agy_acp.DECLINED, team.recap(w.session.history))
        self.assertNotIn(agy_acp.DECLINED_SHOWN, str(w.activity.answers))
        if request != "foreign":
            self.assertIn(agy_acp.BLOCKED, w.session.recap(1))

    def test_read_only_is_not_a_user_denial(self):
        self.check_block("read", "ask")

    def test_no_one_shot_option_is_not_a_user_denial(self):
        self.check_block("manual", "always")

    def test_a_foreign_request_is_not_a_user_denial(self):
        self.check_block("manual", "foreign")

    def test_claude_background_without_tool_events(self):
        self.state(claude={"background": 1})
        w = self.launch("claude")
        self.send("Delegate an independent check.", provider="claude")
        self.idle()
        self.assertEqual(w.session.pool.hot["claude"].seen, {"task-0"})
        answer = w.session.capture[-1]
        self.assertIn("task-0", answer["text"])
        self.assertEqual(answer["usage"].get("unmeasured"), 1)
