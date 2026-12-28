"""ACP can end a prompt with just a client quota warning, before the model receives anything."""
from collections import deque
from types import SimpleNamespace as NS
import unittest

from nexus_terminal import agy_acp, outbox, providers, transport, workers


WARNING = "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 28m55s."


class Quota(unittest.TestCase):
    def play(self, *parts, usage=None, update=False, initial=False, resumed=False, previous=None):
        stage = NS(kind="chat", effort="low")
        worker = NS(model="model-low", remote="a" * 28, stage=stage, started=False, bound=False, bridge=None,
                    link=lambda journal: {}, resumed=resumed)
        owed = [{"id": "m", "kind": outbox.MESSAGE, "text": "correct this", "state": outbox.SENT},
                {"id": "r", "kind": outbox.REPORT, "text": "helper report", "state": outbox.SENT}]
        clock = transport.Clock(10, lambda text: None, lambda close: [], owed=owed)
        run = workers._Run(stage, NS(links={}), "agy", clock, lambda: None, worker)
        run.travelling = list(owed)
        col = providers.Collector("agy", worker.model)
        run.answer = workers._Answer(col)
        clock.confirmed, clock.watch = run.noted, run.accepted
        packets, pending = deque(), []

        def event(kind, **fields):
            packets.append({"method": "session/update", "params": {
                "sessionId": worker.remote, "update": {"sessionUpdate": kind, **fields}}})

        if previous is not None:
            event("usage_update", used=previous, size=8000)
        elif initial:
            event("usage_update", used=0, size=8000)
        for part in parts:
            event("agent_message_chunk", content={"type": "text", "text": part})
        if update:
            event("usage_update", used=84, size=8000)
        result = {"stopReason": "end_turn"}
        if usage:
            result["usage"] = usage
        packets.append({"id": 1, "result": result})

        def receive(timeout):
            # Clock.watch has already run. A later quota verdict cannot undo a saved receipt.
            pending.append([row["id"] for row in owed])
            return packets.popleft()

        worker.pipe = NS(receive=receive, send=lambda packet: None)
        agy_acp.Antigravity(worker).turn("continue", clock, col)
        run.answer.ended = True
        run.accepted()
        worker.bound = worker.bound or col.success
        run.accepted()
        return run.answer.assess(False), pending, owed

    def test_quota_never_acknowledges_the_request_or_report(self):
        for parts, initial in (((WARNING,), False),
                               ((WARNING[:1], WARNING[1:20], WARNING[20:]), False),
                               (("\n" + WARNING + "\n",), True),
                               (("\n", WARNING[:1], WARNING[1:], "\n"), True)):
            with self.subTest(chunks=len(parts), initial=initial):
                result, pending, owed = self.play(*parts, initial=initial)
                self.assertEqual(pending, [["m", "r"]] * (len(parts) + 1 + int(initial)))
                self.assertEqual([row["id"] for row in owed], ["m", "r"])
                self.assertFalse(result.ok)
                self.assertEqual(result.kind, "quota")
                self.assertFalse(result.text)

    def test_a_real_answer_can_discuss_the_warning_or_have_no_counters(self):
        for text, options in ((WARNING, {"usage": {"inputTokens": 20, "outputTokens": 11}}),
                              (WARNING, {"update": True}),
                              ("\n" + WARNING + "\n", {"initial": True, "update": True}),
                              ("Regular answer", {}),
                              ("A sample message:\n" + WARNING, {})):
            with self.subTest(text=text, options=options):
                result, _, owed = self.play(text, **options)
                self.assertTrue(result.ok)
                self.assertEqual(result.text, text.strip())
                self.assertFalse(owed)

    def test_a_resumed_context_is_not_proof_of_new_work(self):
        for duration in ("28m55s.", "1h 28m.", "<1m."):
            warning = WARNING.replace("28m55s.", duration)
            for previous in (None, 84, 128):
                with self.subTest(duration=duration, previous=previous):
                    result, pending, owed = self.play(warning[:4], warning[4:], resumed=True,
                                                      previous=previous, update=True)
                    self.assertEqual(result.kind, "quota")
                    self.assertTrue(all(rows == ["m", "r"] for rows in pending))
                    self.assertEqual([row["id"] for row in owed], ["m", "r"])
            result, _, owed = self.play(warning, resumed=True, previous=70, update=True)
            self.assertTrue(result.ok)
            self.assertFalse(owed)
        for suffix in ("1h 28m. Example", "<1m.\nSee details", "1h later.", "1h. 28m."):
            result, _, _ = self.play(WARNING.replace("28m55s.", suffix))
            self.assertTrue(result.ok)
