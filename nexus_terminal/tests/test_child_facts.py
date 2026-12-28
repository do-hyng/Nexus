"""Dropping diagnostic history must not drop work or reopen a permission."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from nexus_terminal import codex_rpc, providers


class ChildFacts(TestCase):
    def test_eviction_keeps_the_open_edit_and_does_not_replay_old_usage(self):
        rpc = codex_rpc.Codex(SimpleNamespace(remote="main", model="test", stage=SimpleNamespace(effort=None)))
        col = providers.Collector("codex")
        thread, turn = "private-thread", "private-turn"
        rpc.children[thread] = codex_rpc.Child(True)

        def emit(method, **params):
            rpc.child_event({"method": method, "params": {"threadId": thread, "turnId": turn, **params}}, col)

        def report(n):
            emit("thread/tokenUsage/updated", tokenUsage={"total": {"inputTokens": n}, "last": {"inputTokens": 1}})

        edit = {"type": "fileChange", "id": "private-item", "changes": [{"path": "private-file"}]}
        emit("turn/started", turn={"id": turn})
        emit("item/started", item=edit)
        initial = list(rpc.child_facts)
        for _ in range(10):
            emit("item/agentMessage/delta", delta="private-message")
            emit("item/reasoning/summaryTextDelta", delta="private-reasoning")
        self.assertEqual(list(rpc.child_facts), initial)
        for n in range(1, 301):
            report(n)
        report(1)
        self.assertEqual(col.usage["own"], 300)
        emit("turn/completed", turn={"id": turn})
        self.assertIsNone(rpc.scope({"threadId": thread, "turnId": turn}, "main", {})[1])
        emit("item/completed", item={**edit, "status": "completed"})
        self.assertEqual(col.files, ["private-file"])
        entries = list(rpc.child_facts)
        self.assertEqual(len(entries), 256)
        self.assertGreater(entries[0].sequence, initial[-1].sequence)
        self.assertEqual([f.sequence for f in entries], sorted({f.sequence for f in entries}))
        self.assertNotIn("private-", repr(initial + entries))

        # A reused client starts a new request without carrying the old child activity into it.
        packets = [{"id": 1, "result": {"turn": {"id": "next"}}},
                   {"method": "turn/completed", "params": {"threadId": "main",
                    "turn": {"id": "next", "status": "completed"}}}]
        clock = SimpleNamespace(additions=lambda: [])
        with patch.object(rpc, "send", return_value=1), patch.object(rpc, "_received", side_effect=packets):
            rpc.turn("next", clock, providers.Collector("codex"))
        self.assertFalse(rpc.child_facts)
