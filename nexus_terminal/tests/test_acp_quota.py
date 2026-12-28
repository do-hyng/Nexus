"""ACP can end a prompt with just a client quota warning, before the model receives anything."""
from collections import deque
from types import SimpleNamespace as NS
import unittest

from nexus_terminal import agy_acp, outbox, providers, transport, workers


WARNING = "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 28m55s."


class Quota(unittest.TestCase):
    def play(self, *parts, usage=None, update=False, initial=False, resumed=False, previous=None, messages=None):
        stage = NS(kind="chat", effort="low")
        worker = NS(model="model-low", remote="a" * 28, stage=stage, started=False, bound=False, bridge=None,
                    link=lambda journal: {}, resumed=resumed)
        owed = [{"id": "m", "kind": outbox.MESSAGE, "text": "correct this", "state": outbox.SENT},
                {"id": "r", "kind": outbox.REPORT, "text": "helper report", "state": outbox.SENT}]
        clock = transport.Clock(10, lambda text: None, lambda close: [], owed=owed)
        run = workers._Run(stage, NS(links={}), "agy", clock, lambda: None, worker)
        run.travelling = list(owed)
        col = providers.Collector("agy", worker.model)
        if messages is not None:
            col.on_message = lambda provider, text: messages.append(text) or True
        run.answer = workers._Answer(col)
        clock.confirmed, clock.watch = run.noted, run.accepted
        packets, pending = deque(), []

        def event(name, **fields):
            packets.append({"method": "session/update", "params": {
                "sessionId": worker.remote, "update": {"sessionUpdate": name, **fields}}})

        if previous is not None:
            event("usage_update", used=previous, size=8000)
        elif initial:
            event("usage_update", used=0, size=8000)
        for part in parts:
            if isinstance(part, int):
                event("usage_update", used=part, size=8000)
            elif isinstance(part, dict):
                event("tool_call", **part)
            else:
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

    def test_the_limit_can_be_reached_in_the_middle_of_the_work(self):
        edit = {"toolCallId": "edit-1", "kind": "edit", "status": "completed", "locations": [{"path": "app.py"}]}
        spent = {"inputTokens": 900, "outputTokens": 30}
        for resumed, previous in ((False, None), (True, None), (True, 500)):
            for work, said in (((700, edit), []),
                               (("Go on.", 700, edit), ["Go on."]),
                               (("Go on.\n", 700, edit, 800, edit, "Almost done.\n", 900), ["Go on.", "Almost done."]),
                               (("A sample:\n" + WARNING, 700, edit, 800), ["A sample:\n" + WARNING])):
                for ending in (("\n" + WARNING + "\n",), ("\n⚠", "\ufe0f" + WARNING[1:30], WARNING[30:])):
                    with self.subTest(resumed=resumed, previous=previous, work=work, ending=len(ending)):
                        shown = []
                        result, _, owed = self.play(600, *work, *ending, resumed=resumed, previous=previous, usage=spent,
                                                    messages=shown)
                        self.assertEqual((result.ok, result.kind, result.text), (False, "quota", ""))
                        self.assertEqual([text.strip() for text in shown], said)
                        self.assertEqual(result.files, ["app.py"])
                        self.assertEqual((result.usage["input"], result.usage["output"]), (900, 30))
                        self.assertFalse(owed)  # the model had the request

    def test_words_of_the_model_are_never_taken_for_the_notice_of_the_client(self):
        edit = {"toolCallId": "edit-1", "kind": "edit", "status": "completed", "locations": [{"path": "app.py"}]}
        for parts in ((600, "Look.", 700, edit, "It shows:\n" + WARNING, 800),  # counted, so the model wrote it
                      (600, edit, WARNING, 800),
                      (600, edit, "\n" + WARNING + "\n", 700, "\nThat was all.", 800),
                      (600, edit, 700, "It says " + WARNING),
                      (600, edit, 700, "\n" + WARNING + " Bye."),
                      (edit, "It shows:\n" + WARNING)):  # a client that counts nothing
            with self.subTest(parts=parts):
                shown = []
                result, _, owed = self.play(*parts, usage={"inputTokens": 900, "outputTokens": 30}, messages=shown)
                self.assertTrue(result.ok, result)
                self.assertIn(WARNING, result.text)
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
