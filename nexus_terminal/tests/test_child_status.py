"""The parent can answer before Codex announces the child's first turn."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from nexus_terminal import codex_rpc, lead, planner, providers
from nexus_terminal.tests.test_child_replay import activity, edit, end, event
from nexus_terminal.tests.test_receipts import MAIN, Client
from nexus_terminal.transport import Clock


class ChildStatus(TestCase):
    def play(self, adapter, *events):
        def script(packet):
            if packet.get("method") != "turn/start":
                return []
            return [{"id": packet["id"], "result": {"turn": {"id": "main"}}},
                    event("turn/started", threadId=MAIN, turn={"id": "main"}),
                    event("item/completed", threadId=MAIN, turnId="main", item={
                        "type": "userMessage", "id": "input", "clientId": packet["params"]["clientUserMessageId"]}),
                    activity("spawn", "started", True), *events]

        pipe = Client("codex", script)
        stage = planner.Stage("chat", "chat", "codex", "test", None, write=True)
        rpc = adapter(SimpleNamespace(remote=MAIN, bound=False, interactive=True, stage=stage, model="test", cwd=".", pipe=pipe))
        clock = Clock(15, None, lambda _: [])
        clock.approval = Mock(return_value=True)
        col = providers.Collector("codex")
        rpc.turn("Start", clock, col)
        self.assertTrue(col.success and not rpc.children_busy())
        self.assertEqual(len(pipe.queue), 0)
        return col.files, [p["result"]["decision"] for p in pipe.answers], clock.approval.call_count

    def test_only_a_matching_or_untagged_status_can_end_the_wait(self):
        def ask(turn):
            return {"id": turn, **event("item/fileChange/requestApproval", turnId=turn, itemId="edit")}

        start = event("turn/started", turn={"id": "new"})
        answer = event("turn/completed", threadId=MAIN, turn={"id": "main", "status": "completed"})
        for adapter in (codex_rpc.Codex, lead.NativeCodex):
            for kind in ("idle", "notLoaded", "systemError"):
                with self.subTest(adapter=adapter.__name__, kind=kind):
                    old = event("thread/status/changed", turnId="old", status={"type": kind})
                    current = event("thread/status/changed", turnId="new", status={"type": kind})
                    untagged = event("thread/status/changed", status={"type": kind})
                    self.assertEqual(self.play(adapter, untagged, answer), ([], [], 0))
                    self.assertEqual(self.play(adapter, start, edit("new", False), current, ask("new"), edit("new", True),
                                               answer), (["new.py"], ["decline"], 0))
                    self.assertEqual(self.play(adapter, old, answer, start, edit("new", False), old,
                                               ask("old"), ask("new"), edit("new", True), end("new")),
                                     (["new.py"], ["decline", "accept"], 1))
