"""A Codex subagent can report its work out of order on the same client connection."""

from unittest.mock import patch

from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture


def parent(**item):
    return {"method": "item/completed", "params": {"item": item}}


def child(method, ident="first", **params):
    return {"method": method, "params": {"threadId": "child", "turnId": ident, **params}}


def start(turn="first"):
    return child("turn/started", turn, turn={"id": turn})


def end(turn="first"):
    return child("turn/completed", turn, turn={"id": turn, "status": "completed"})


def usage(n, turn="first"):
    return child("thread/tokenUsage/updated", turn, tokenUsage={"total": {
        "inputTokens": 10 * n, "cachedInputTokens": 8 * n, "outputTokens": n}})


def edit(path, turn="first", started=False, ident="edit"):
    return child("item/started" if started else "item/completed", turn, item={
        "type": "fileChange", "id": ident, "status": "inProgress" if started else "completed", "changes": [{"path": path}]})


SPAWN = parent(type="subAgentActivity", id="spawn", kind="started", agentThreadId="child")
WAIT = parent(type="collabAgentToolCall", id="wait", tool="wait", agentsStates={"child": {"status": "completed"}})


class ChildTurns(DesktopFixture):
    def approval(self):
        return {"id": "late", **child("item/commandExecution/requestApproval", itemId="cmd",
                                     command="Get-Date", cwd=str(self.project))}

    def run_turns(self, first, second):
        self.state(codex={"events": first, "then": {"events": second}})
        w = self.launch("codex", "claude")
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        replies = []
        with patch.object(w.session, "confirm", return_value=False) as ask:
            for message in ("First request", "Second request"):
                self.send(message, provider="codex")
                self.idle()
                replies.append(w.session.capture[-1])
        self.assertEqual(len({t["pid"] for t in self.turns("codex")}), 1)
        self.assertEqual(ask.call_count, 0)
        return replies

    def test_parent_done_closes_approval_but_keeps_the_child_file_and_final_usage(self):
        first, second = self.run_turns(
            [SPAWN, start(), edit("module.py", started=True), edit("extra.py", started=True, ident="extra"),
             edit("stale.py", started=True, ident="old"), usage(10), WAIT, self.approval(),
             edit("unknown.py", ident="unknown"), edit("wrong.py", "other"),
             edit("module.py"), usage(12), end(), edit("extra.py", ident="extra"), edit("closed.py")],
            [edit("stale.py", ident="old"), usage(12)])
        self.assertEqual([c["approval"] for c in self.calls("codex") if "approval" in c], ["decline"])
        self.assertEqual(first["usage"]["own"], 132)
        self.assertEqual(first["files"], ["module.py", "extra.py"])
        self.assertIn(("codex", "module.py"), self.win.session.written)
        self.assertEqual(Archive.read(self.win.session)[0][-2]["answers"][-1]["files"], first["files"])
        self.assertEqual(second["files"], [])

    def test_a_completion_without_a_start_still_prevents_reopening_the_turn(self):
        _, second = self.run_turns(
            [SPAWN, end()],
            [start(), self.approval(), edit("stale.py"), usage(10), end()])
        self.assertEqual([c["approval"] for c in self.calls("codex") if "approval" in c], ["decline"])
        self.assertEqual(second["files"], [])
        self.assertEqual(second["usage"], {"input": 120, "cached": 90, "output": 9})

    def test_a_replayed_sequence_and_a_late_increase_do_not_belong_to_the_next_prompt(self):
        first, second = self.run_turns(
            [SPAWN, start(), usage(90), usage(100), end()],
            [usage(90), usage(100), usage(102)])
        self.assertEqual(first["usage"]["own"], 1100)
        self.assertEqual(second["usage"], {"input": 120, "cached": 90, "output": 9})

    def test_a_finished_turn_cannot_reset_counts_but_a_new_turn_can(self):
        first, second = self.run_turns(
            [SPAWN, start(), usage(90), usage(100), end(), usage(90), usage(100), usage(102)],
            [start("next"), usage(3, "next"), usage(105), usage(5, "next"), edit("fresh.py", "next"), end("next")])
        self.assertEqual(first["usage"]["own"], 1122)
        self.assertEqual(second["usage"], {"input": 170, "cached": 130, "output": 14, "own": 55})
        self.assertEqual(second["files"], ["fresh.py"])

    def test_only_the_new_work_counts_when_the_child_continues_the_old_total(self):
        first, second = self.run_turns(
            [SPAWN, start(), end(), usage(10)],
            [start("next"), usage(12), usage(15, "next"), end("next")])
        self.assertEqual(first["usage"]["own"], 110)
        self.assertEqual(second["usage"], {"input": 150, "cached": 114, "output": 12, "own": 33})

    def test_a_pre_reset_replay_cannot_raise_the_shared_total_in_the_next_prompt(self):
        first, second = self.run_turns(
            [SPAWN, start(), usage(80), usage(100), usage(40), end()],
            [start("next"), usage(80), usage(100), usage(42), usage(45, "next"), end("next")])
        self.assertEqual(first["usage"]["own"], 1540)
        # The old turn really did finish at 42. The new turn used the remaining three units.
        self.assertEqual(second["usage"], {"input": 150, "cached": 114, "output": 12, "own": 33})
