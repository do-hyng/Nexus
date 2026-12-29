"""ACP reports a prompt that failed as finished. Only a last message of the client says that it reached a limit or broke off."""
from collections import deque
from types import SimpleNamespace as NS
import unittest

from nexus_terminal import agy_acp, outbox, providers, transport, workers


WARNING = "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in 28m55s."
ERRORS = ('agent executor error: generating and executing: request failed: Post "https://example.invalid/v1": Bad Gateway',
          "agent executor error: generating and executing: A response attempt was blocked by content safety filters: Try "
          "rephrasing the prompt.\nOutput retries exhausted after 4 attempts")


class Quota(unittest.TestCase):
    def play(self, *parts, usage=None, update=False, initial=False, resumed=False, previous=None, messages=None,
             last_turn=None):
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
        client = agy_acp.Antigravity(worker)
        if last_turn is not None:  # a running client remembers the size from the end of its last prompt
            client.context_used = last_turn
        client.turn("continue", clock, col)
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

    def test_the_first_count_covers_what_comes_before_it_also_in_a_resumed_conversation(self):
        """The client counts a reply before it starts the tool that the reply asks for. After a restart nothing comes before
        that count, and after a compaction it is lower than the one before."""
        first, second = ({"toolCallId": f"read-{n}", "kind": "read", "status": "completed"} for n in (1, 2))
        spent = {"inputTokens": 900, "outputTokens": 30}
        for start, resumed in (((0, 12_059), False), ((12_450,), True), ((12_059, 12_450), True), ((13_383, 12_803), True)):
            for work, said in (((first,), []), ((first, 12_950, second), []),
                               (("Let me look.", *start, first), ["Let me look."]),
                               ((first, "Found it.", 12_950, second), ["Found it."])):
                for ending in (("\n" + WARNING,), ("\n" + WARNING[:20], WARNING[20:] + "\n")):
                    with self.subTest(start=start, work=work, ending=len(ending)):
                        parts, shown = (work if work[0] == "Let me look." else (*start, *work)), []
                        result, _, owed = self.play(*parts, *ending, resumed=resumed, usage=spent, messages=shown)
                        self.assertEqual((result.ok, result.kind, result.text), (False, "quota", ""))
                        self.assertEqual([text.strip() for text in shown], said)
                        self.assertFalse(owed)
            # The model quotes the notice in its answer. The client counts that as well.
            result, _, owed = self.play(*start, first, "The log says:\n" + WARNING, 12_990, resumed=resumed, usage=spent)
            self.assertTrue(result.ok, (start, result))
            self.assertIn(WARNING, result.text)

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

    def test_any_other_error_of_the_client_is_no_answer_either(self):
        read = {"toolCallId": "read-1", "kind": "read", "status": "completed"}
        spent = {"inputTokens": 900, "outputTokens": 30}
        for error in ERRORS:
            for notice in (f"\n⚠ {error}\n", f"\n⚠\ufe0f {error}\n"):
                for start in (dict(initial=True), dict(resumed=True), dict(resumed=True, previous=500)):
                    with self.subTest(error=error[:60], start=start):
                        result, pending, owed = self.play(notice, **start)
                        self.assertEqual((result.ok, result.kind, result.text), (False, "error", ""))
                        self.assertEqual(result.detail, error.replace("\n", " "))
                        self.assertTrue(all(rows == ["m", "r"] for rows in pending))
                        self.assertEqual([row["id"] for row in owed], ["m", "r"])  # so the request goes along once more
                        for work, said in ((("one\ntwo", 900), ["one\ntwo"]), ((900, read), []),
                                           (("Let me look.", 900, read), ["Let me look."]),
                                           (("one\ntwo",), ["one\ntwo"]),  # it broke off before it counted anything
                                           ((900, read, "Found it.", 950, read, "Almost done."), ["Found it.", "Almost done."])):
                            shown = []
                            result, _, owed = self.play(*work, notice, usage=spent, messages=shown, **start)
                            self.assertEqual((result.ok, result.detail, result.text), (False, error.replace("\n", " "), ""), work)
                            self.assertEqual([text.strip() for text in shown], said)
                            self.assertEqual((result.usage["input"], result.usage["output"]), (900, 30))
                            self.assertFalse(owed)  # the model had the request

    def test_a_split_error_cannot_acknowledge_a_message_or_helper_report_even_briefly(self):
        for error in ERRORS:
            notice = f"\n⚠\ufe0f {error}\n"
            for cut in range(1, len(notice)):
                with self.subTest(error=error[-12:], cut=cut):
                    result, pending, owed = self.play(notice[:cut], notice[cut:], "", resumed=True)
                    self.assertTrue(all(rows == ["m", "r"] for rows in pending))
                    self.assertEqual([row["id"] for row in owed], ["m", "r"])
                    self.assertEqual((result.ok, result.kind, result.text), (False, "error", ""))
                    self.assertEqual(result.detail, error.replace("\n", " "))
            said = []
            result, _, owed = self.play("Checking.", 900, *notice, messages=said)
            self.assertEqual((result.ok, result.kind, said, owed), (False, "error", ["Checking."], []))

    def test_first_count_after_a_notice_may_be_only_the_previous_context_size(self):
        for options, count in (({}, 0), (dict(resumed=True), 84), (dict(last_turn=84), 84), (dict(last_turn=84), 30)):
            for notice, kind in (("\n⚠ " + ERRORS[0] + "\n", "error"), ("\n" + WARNING + "\n", "quota")):
                with self.subTest(options=options, count=count, kind=kind):
                    result, pending, owed = self.play(notice, count, **options)
                    self.assertEqual((result.ok, result.kind), (False, kind))
                    self.assertTrue(all(rows == ["m", "r"] for rows in pending))
                    self.assertEqual([row["id"] for row in owed], ["m", "r"])
                    said = []
                    result, _, owed = self.play("Checking.", notice, count, messages=said, **options)
                    self.assertEqual((result.ok, result.kind, said, owed), (False, kind, ["Checking."], []))
                    result, _, _ = self.play("Checking.", notice[:6], count, notice[6:], **options)
                    self.assertEqual((result.ok, result.kind), (False, kind))
            result, _, _ = self.play("Checking.\n", WARNING[:6], count, WARNING[6:], **options)
            self.assertEqual((result.ok, result.kind), (False, "quota"))

    def test_a_model_can_still_quote_a_split_warning(self):
        for notice in ("\n⚠ " + ERRORS[0] + "\n", "\n" + WARNING + "\n"):
            for parts in (("Example:" + notice[:6], notice[6:], 84), (notice[:6], notice[6:], 85),
                          (notice[:6], notice[6:], "That was all."), (notice, "That was all.\n")):
                with self.subTest(parts=parts):
                    result, _, owed = self.play(*parts, last_turn=84)
                    self.assertTrue(result.ok, result)
                    self.assertIn(notice.strip(), result.text)
                    self.assertFalse(owed)

    def test_a_warning_can_itself_be_the_answer(self):
        usage = {"inputTokens": 24, "outputTokens": 8}
        warning = "\n⚠ Back up the file first.\n"
        for count in ((), (900,), (500,)):
            with self.subTest(count=count):
                result, _, owed = self.play(warning, *count, usage=usage, last_turn=900)
                self.assertEqual((result.ok, result.text, owed), (True, warning.strip(), []))
                # A final token total alone cannot clear a known client error.
                result, _, owed = self.play("\n⚠ " + ERRORS[0] + "\n", *count, usage=usage, last_turn=900)
                self.assertEqual((result.ok, result.kind, len(owed)), (False, "error", 2))

    def test_a_warning_after_work_can_be_part_of_a_resumed_answer(self):
        usage = {"inputTokens": 900, "outputTokens": 10}
        read = {"toolCallId": "read-1", "kind": "read", "status": "completed"}
        warning = "\n⚠ Back up first.\n"
        for before in (("Make sure you test it.",), (read,), (read, "Make sure you test it.")):
            with self.subTest(before=before):
                result, _, owed = self.play(*before, warning, 84, resumed=True, usage=usage)
                expected = "".join(part for part in before if isinstance(part, str)) + warning
                self.assertEqual((result.ok, result.text, owed), (True, expected.strip(), []))
                for notice, kind in (("\n⚠ " + ERRORS[0] + "\n", "error"), ("\n" + WARNING + "\n", "quota")):
                    result, _, owed = self.play(*before, notice, 84, resumed=True, usage=usage)
                    self.assertEqual((result.ok, result.kind, owed), (False, kind, []))

    def test_words_about_an_error_are_an_answer(self):
        read = {"toolCallId": "read-1", "kind": "read", "status": "completed"}
        for error in ERRORS:
            notice = f"\n⚠ {error}\n"
            for parts in ((600, read, "The log says:" + notice, 900), (600, read, "The log says:" + notice),
                          (600, read, notice, 900),  # counted, so the model wrote it
                          (600, read, notice, "That was all.", 900), (600, read, 700, notice[1:]), (600, read, 700, notice[:-1]),
                          (600, notice, read, "It works again.", 900)):  # the client went on
                with self.subTest(parts=parts):
                    result, _, owed = self.play(*parts, usage={"inputTokens": 900, "outputTokens": 30}, messages=[])
                    self.assertTrue(result.ok, result)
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
