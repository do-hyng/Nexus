"""Synthetic events in the order Codex reports a child edit, with delays, replays and stops."""
import random
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from nexus_terminal import codex_rpc, planner, providers
from nexus_terminal.tests.test_receipts import CHILD, MAIN, Client
from nexus_terminal.transport import Clock


def event(method, **params):
    return {"method": method, "params": {"threadId": CHILD, **params}}


def activity(key, kind, done):
    return event("item/completed" if done else "item/started", threadId=MAIN, turnId="main",
                 item={"type": "subAgentActivity", "id": key, "kind": kind, "agentThreadId": CHILD})


def edit(turn, done):
    # The two child turns use the same item number.
    return event("item/completed" if done else "item/started", turnId=turn, item={
        "type": "fileChange", "id": "edit", "status": "completed" if done else "inProgress",
        "changes": [{"path": turn + ".py"}]})


def usage(total, last):
    return event("thread/tokenUsage/updated", turnId="one",
                 tokenUsage={"total": {"inputTokens": total}, "last": {"inputTokens": last}})


def end(turn):
    return event("turn/completed", turn={"id": turn, "status": "completed"})


class ChildReplay(TestCase):
    def play(self, events, cut=False):
        def script(packet):
            if packet.get("method") != "turn/start":
                return []
            return [{"id": packet["id"], "result": {"turn": {"id": "main"}}},
                    event("turn/started", threadId=MAIN, turn={"id": "main"}),
                    event("item/completed", threadId=MAIN, turnId="main", item={
                        "type": "userMessage", "id": "input", "clientId": packet["params"]["clientUserMessageId"]}),
                    activity("spawn", "started", False), event("thread/status/changed", status={"type": "active"}),
                    activity("spawn", "started", True), event("turn/started", turn={"id": "one"}),
                    *events, {} if cut else event("turn/completed", threadId=MAIN, turn={"id": "main", "status": "completed"})]

        pipe = Client("codex", script)
        stage = planner.Stage("chat", "chat", "codex", "test", None, write=True)
        rpc = codex_rpc.Codex(SimpleNamespace(remote=MAIN, bound=False, interactive=True,
                                             model=stage.model, stage=stage, cwd=".", pipe=pipe))
        clock = Clock(15, None, lambda _: [], cancelled=lambda: cut and not pipe.queue)
        clock.approval = Mock(return_value=True)
        col = providers.Collector("codex")
        if cut:
            with self.assertRaises(KeyboardInterrupt):
                rpc.turn("Start", clock, col)
        else:
            rpc.turn("Start", clock, col)
            self.assertTrue(col.success)
        self.assertFalse(pipe.queue)
        return col, pipe.answers, clock.approval

    def test_exact_replay_and_real_counter_restarts(self):
        for samples, expected in [
            ([(40, 40), (100, 60), (40, 40), (110, 10)], 110),
            ([(100, 100), (40, 100)], 140),
            ([(40, 40), (100, 60), (40, 15)], 140),  # same total but different last sample
        ]:
            with self.subTest(samples=samples):
                col, _, _ = self.play([*(usage(*pair) for pair in samples), end("one")])
                self.assertEqual(col.usage, {"input": expected, "own": expected})

    def test_approval_uses_the_updated_edit_and_a_finished_edit_stays_closed(self):
        initial, revised, finished = edit("one", False), edit("one", False), edit("one", True)
        for packet in (revised, finished):
            packet["params"]["item"]["changes"] = [{"path": "revised.py"}]

        def ask(number):
            return {"id": number, **event("item/fileChange/requestApproval", turnId="one", itemId="edit")}

        col, answers, prompt = self.play([initial, revised, revised, ask("open"), finished,
                                          initial, ask("closed"), end("one")])
        self.assertEqual([p["result"]["decision"] for p in answers], ["accept", "decline"])
        prompt.assert_called_once()
        self.assertIn("revised.py", prompt.call_args.args[0].detail)
        self.assertNotIn("one.py", prompt.call_args.args[0].detail)
        self.assertEqual(col.files, ["revised.py"])

    def test_permutations_during_two_child_turns(self):
        wait = {"type": "collabAgentToolCall", "tool": "wait", "id": "wait"}
        # The parent starts announcing completion before the child ends, then finishes both items.
        notices = [activity("done", "completed", False), event("thread/status/changed", status={"type": "idle"}),
                   end("one"), activity("done", "completed", True),
                   event("item/completed", threadId=MAIN, turnId="main", item={
                       **wait, "status": "completed", "agentsStates": {CHILD: {"status": "completed"}}})]
        for seed in range(128):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                first, more = rng.randint(5, 50), rng.randint(5, 50)
                stream = [edit("one", False), usage(first, first),
                          event("item/started", threadId=MAIN, turnId="main", item={**wait, "status": "inProgress"}),
                          usage(first + more, more)]
                # Repeat a complete earlier snapshot, either during work or after it ends.
                replay = usage(first, first)
                if rng.choice((True, False)):
                    stream.append(replay)
                stream += [*notices, replay, event("turn/started", turn={"id": "two"}), edit("two", False)]
                mixed = [rng.choice([notices[0], *notices[2:]]), end("one"),
                         *({"id": turn, **event("item/fileChange/requestApproval", turnId=turn, itemId="edit")}
                           for turn in ("one", "two"))]
                rng.shuffle(mixed)
                stream.extend(mixed)
                stream.insert(rng.randint(1, len(stream)), edit("one", True))
                cut = rng.choice((True, False))
                if not cut:
                    stream.extend([edit("two", True), end("two")])
                col, answers, ask = self.play(stream, cut)
                self.assertEqual(col.files, ["one.py"] if cut else ["one.py", "two.py"])
                self.assertEqual({p["id"]: p["result"]["decision"] for p in answers}, {"one": "decline", "two": "accept"})
                ask.assert_called_once()
                self.assertIn("two.py", ask.call_args.args[0].detail)
                self.assertEqual(col.usage["own"], first + more)
