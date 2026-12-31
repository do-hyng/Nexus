"""Provider counters shown while working are snapshots, never extra charges on the saved result."""
from collections import deque
import os
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from nexus_terminal import agy_acp, lead, planner, providers, transport, workers
from nexus_terminal.sessions import Journal
from nexus_terminal.tests import test_receipts as replay
from nexus_terminal.tests.test_nexus_terminal import Base


class LiveTokens(TestCase):
    def setUp(self):
        self.updates = []
        self.pool = workers.Pool()
        self.pool.on_tokens = lambda name, usage: self.updates.append((name, usage))

    def play(self, who, act):
        self.turn = replay.Turn()
        with patch.object(workers, "Pool", return_value=self.pool):
            return self.turn.play(who, act)

    def test_codex_duplicate_updates_and_followup_are_one_run(self):
        def events(turn, packet):
            params = {"threadId": replay.MAIN, "turnId": f"t{turn}"}
            total = {"inputTokens": 20 * turn, "cachedInputTokens": 15 * turn, "outputTokens": 4 * turn}
            event = {"method": "thread/tokenUsage/updated", "params": {**params, "tokenUsage": {"total": total}}}
            return [event, event, {"method": "item/completed", "params": {**params, "item": {
                "type": "agentMessage", "text": "answer", "phase": "final_answer"}}}]

        for _ in range(2):  # a callback cannot carry a previous run into the new one
            self.updates.clear()
            result = self.play("codex", events)
            self.assertTrue(result.ok, result)
            self.assertEqual(self.updates, [
                ("codex", {"input": 20, "cached": 15, "output": 4}),
                ("codex", {"input": 40, "cached": 30, "output": 8})])
            self.updates[-1][1].clear()
            self.assertEqual(result.usage, {"input": 40, "cached": 30, "output": 8})
            self.pool.close()

    def test_claude_counts_each_message_once_until_the_result_settles_it(self):
        def events(turn, packet):
            def stream(kind, **data):
                return {"type": "stream_event", "event": {"type": kind, **data}}

            def assistant(key, **usage):
                return {"type": "assistant", "message": {"id": key, "usage": usage, "content": []}}

            start = assistant("one", input_tokens=10, cache_creation_input_tokens=5, cache_read_input_tokens=3)
            delta = stream("message_delta", usage={"output_tokens": 2})
            return [stream("message_start", message=start["message"]), delta, delta,
                    {**assistant("past", input_tokens=300), "isReplay": True},
                    {**assistant("child", input_tokens=300), "parent_tool_use_id": "sub"},
                    assistant("one", input_tokens=10, output_tokens=3), assistant("one", output_tokens=2),
                    stream("message_stop"), stream("message_delta", usage={"output_tokens": 999}),
                    assistant("two", input_tokens=4, output_tokens=1),
                    {"type": "result", "session_id": replay.MAIN, "subtype": "success", "result": "done",
                     "user_message_uuids": [self.turn.uid], "usage": {"input_tokens": 14, "output_tokens": 5,
                     "cache_read_input_tokens": 3, "cache_creation_input_tokens": 5}}, replay.WAIT]

        result = self.play("claude", events)
        self.assertTrue(result.ok, result)
        self.assertEqual(self.updates, [("claude", dict(cached=3, write=5, input=i, **extra)) for i, extra in (
            (10, {}), (10, {"output": 2}), (10, {"output": 3}), (14, {"output": 4}),
            (14, {"output": 5, "unmeasured": 1}))])
        self.assertEqual(result.usage, self.updates[-1][1])

    def test_acp_context_size_is_not_token_spend(self):
        usage = {"inputTokens": 12, "cacheReadTokens": 88, "outputTokens": 17}
        packets = deque([
            {"method": "session/update", "params": {"sessionId": "same", "update": {
                "sessionUpdate": "usage_update", "used": 97122, "size": 200000}}},
            {"id": 1, "result": {"stopReason": "end_turn", "_meta": {"antigravity": {"turnUsage": usage}}}}])
        worker = NS(stage=NS(effort="low"), model="example-low", remote="same", started=False, bound=False,
                    bridge=None, resumed=True, pipe=NS(send=lambda packet: None, receive=lambda timeout: packets.popleft()))
        col = providers.Collector("agy", worker.model, on_tokens=self.pool.on_tokens)
        agy_acp.Antigravity(worker).turn("continue", transport.Clock(5, lambda text: None, lambda close: []), col)
        self.assertEqual(self.updates, [("agy", {"input": 12, "cached": 88, "output": 17})])
        self.assertEqual(col.usage, self.updates[-1][1])


class CounterClients(Base):
    def test_two_jobs_per_client_do_not_charge_cache_or_subagents_twice(self):
        self.enterContext(patch.dict(os.environ, {**self.env, "HOME": str(self.tmp / "home"),
                          "USERPROFILE": str(self.tmp / "home"), "CODEX_HOME": str(self.tmp / "codex"),
                          "CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}))
        self.state(codex={"subagents": True}, claude={"subagents": True}, agy={})
        for who, main, expected, fresh in (
                ("codex", True, {"input": 1120, "cached": 890, "output": 59, "own": 1050}, 230),
                ("claude", False, {"input": 15, "write": 20, "cached": 290, "output": 16, "own": 212}, 35),
                ("agy", True, {"input": 120, "output": 9, "cached": 90}, 120),
                ("agy", False, {"input": 30, "output": 9, "cached": 90}, 30)):
            with self.subTest(who=who, main=main):
                self.assertEqual(providers.command(who)[-1], str(self.bin / f"{who}.py"))
                pool = workers.Pool()
                journal = Journal(self.config, str(self.project))
                status = providers.Status(who, "ready", "", identity="fake")
                model, effort = ("gemini-9-base-low", "low") if who == "agy" and main else (None, None)
                stage = planner.Stage("Writing", "chat" if main else "code", who, model, effort)
                if main:
                    pool.lead = lead.Lead("read")
                try:
                    for _ in range(2):
                        snapshots = []
                        pool.on_tokens = lambda name, usage: snapshots.append((name, usage))
                        result = pool.run(stage, str(self.project), journal, status, "tiny task", lambda _: None, 15,
                                          lambda close: [], lambda: None)
                        self.assertTrue(result.ok, result)
                        self.assertEqual(result.usage, expected)
                        first = [("codex", {"input": 120, "cached": 90, "output": 9})] if who == "codex" else []
                        self.assertEqual(snapshots, [*first, (who, expected)])
                        self.assertEqual(providers.cache_stats(who, snapshots[-1][1])["fresh"], fresh)
                finally:
                    pool.close(force=True)
