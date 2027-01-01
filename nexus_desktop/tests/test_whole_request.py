"""A helper can answer only its own whole, successful request."""
import threading
from unittest import mock

from nexus_desktop import handover, room
from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import lead, outbox, team
from nexus_terminal.sessions import Journal


PART = {"role": "code", "task": "Finish the parser", "files": ["settings.py"]}
WHOLE = {"parts": [PART], "final": True}


class WholeRequest(DesktopFixture):
    def configure(self, main="codex", *, helper=None, review=False, extra=None, task=WHOLE, mode=None):
        helper = helper or ("claude" if main == "codex" else "codex")
        state = {main: {"handoffs": [task], "text": "Main response", **(extra or {})}}
        state.setdefault(helper, {"text": "Parser ready"}).update(helper_answer="Parser ready")
        if mode:
            state[helper]["mode"] = mode
        self.state(**state)
        w = self.launch("codex", "claude", "agy")
        w.store.update(lambda d: (team.set_main(d, provider=main),
                                  team.set_helper(d, "code", provider=helper, policy="always"),
                                  team.set_helper(d, "review", provider=main, policy="always" if review else "off")))
        w.cfg = w.store.load()
        return w

    def check_answer(self, main, helper):
        before = len(self.turns(helper))
        w = self.configure(main, helper=helper, extra={"finish_after_tool": main == "agy"})
        self.send("Finish the parser")
        self.idle()
        a = w.session.capture[-1]
        self.assertEqual(a["text"], "Parser ready")
        self.assertEqual(a["author"]["provider"], helper)
        self.assertEqual(a["provider"], main)  # cost belongs to the caller
        self.assertFalse(w.session.journal.unread)
        self.assertEqual(len(self.turns(helper)) - before, 1 + int(helper == main))
        row = w.session.turn_body(False)
        self.assertEqual(handover.recap([row], 1).count("Parser ready"), 1)
        self.assertEqual(sum(m == "Parser ready" for _, m in room.messages(row)), 1)
        self.assertEqual(w.session.journal.rounds, 1)
        return w

    def test_all_main_and_helper_pairs_including_same_service(self):
        for main in ("codex", "claude", "agy"):
            for helper in ("codex", "claude", "agy"):
                with self.subTest(main=main, helper=helper):
                    w = self.check_answer(main, helper)
                    w.close()

    def test_codex_finishes_only_after_the_matching_interrupt(self):
        w = self.check_answer("codex", "claude")
        self.wait(lambda: any(e["id"] == w.active_id and e["title"] for e in w.entries))
        sent = [c["injected"] for c in self.calls("codex") if c.get("injected")]
        self.assertEqual(sent[-1][-1], ["assistant", "Parser ready"])

    def test_same_service_distinct_models_and_effort(self):
        w = self.configure("codex", helper="codex")
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="codex", model="gpt-top", effort="high", policy="always"))
        self.send("Finish the parser")
        self.idle()
        answer = w.session.capture[-1]
        self.assertEqual(answer["author"]["model"], "gpt-top")
        self.assertEqual(answer["author"]["effort"], "high")
        self.assertNotEqual(answer["model"], answer["author"]["model"])
        self.assertNotEqual(self.turns("codex")[0]["sid"], self.turns("codex")[1]["sid"])

    def test_a_native_agent_or_an_earlier_denial_prevents_direct_completion(self):
        offer = lead._offer
        for reason in ("busy", "denied"):
            with self.subTest(reason=reason):
                w = self.configure()
                def check(worker, clock, ref, use):
                    if reason == "busy":
                        with mock.patch.object(worker.rpc, "children_busy", return_value=True):
                            return offer(worker, clock, ref, use)
                    clock.collector.denials.append("permission refused")
                    return offer(worker, clock, ref, use)

                with mock.patch.object(lead, "_offer", check):
                    self.send("Finish the parser")
                    self.idle()
                self.assertEqual(w.session.capture[-1]["text"], "Main response")
                self.assertNotIn("author", w.session.capture[-1])
                w.close()

    def test_main_files_do_not_change_owners_when_a_helper_answers(self):
        row = {"answers": [{"provider": "codex", "author": {"provider": "claude"}, "text": "Done", "files": ["main.py"]}]}
        entries = list(room.messages(row))
        self.assertIn(("Claude", "Done"), entries)
        self.assertIn(("Codex files", "main.py"), entries)

    def test_claude_stops_only_at_the_matching_hook(self):
        w = self.check_answer("claude", "codex")
        row = w.session.turn_body(False)
        self.assertEqual(room.role_work(row, team.HELPERS["code"])[0].get("report"), "Parser ready")
        self.assertEqual(handover.snapshot("", {1: row}, {}, role="code").count("Parser ready"), 1)

    def test_same_run_compaction_before_a_late_input_resends_new_rules(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="always"))
        self.send("Begin")
        self.idle()
        w.save(lambda d: team.set_helper(d, "code", provider="agy", policy="always"))
        clocks = []
        turn = lead.NativeCodex.turn

        def run(rpc, prompt, clock, col):
            turn(rpc, prompt, clock, col)
            clocks.append(clock)
            if len(clocks) == 1:
                rpc.worker.shortened()
                outbox.add(clock.owed, outbox.MESSAGE, "Late follow-up")

        with mock.patch.object(lead.NativeCodex, "turn", run):
            self.send("Second")
            self.idle()
        self.assertEqual(len(self.turns("codex")), 3)
        self.assertIs(clocks[0], clocks[1])
        told = [c["injected"][0][1] for c in self.calls("codex") if "injected" in c]
        self.assertEqual(sum("code: agy" in text for text in told), 2)

    def test_long_request_and_review_always_stay_with_main(self):
        w = self.configure()
        self.send("Finish " + "very " * 400 + "carefully")
        self.idle()
        self.assertEqual(w.session.capture[-1]["text"], "Main response")
        w.close()
        w = self.configure(review=True)
        self.send("Finish")
        self.idle()
        self.assertEqual(w.session.capture[-1]["text"], "Main response")

    def test_foreign_hook_does_not_end_claude(self):
        w = self.configure("claude", extra={"foreign_post": True})
        self.send("Finish")
        self.idle()
        self.assertEqual(w.session.capture[-1]["text"], "Main response")

    def test_unavailable_or_incomplete_work_returns_to_the_caller(self):
        for case in ("background", "two", "denied", "quota", "switch"):
            with self.subTest(case=case):
                task = ({**WHOLE, "background": True} if case == "background" else
                        {**WHOLE, "parts": [PART, {**PART, "task": "Check the constants", "files": ["constants.py"]}]}
                        if case == "two" else WHOLE)
                w = self.configure(task=task, mode=case if task is WHOLE else None)
                self.send("Finish the parser")
                self.idle()
                answer = w.session.capture[-1]
                self.assertNotIn("author", answer)
                self.assertEqual(answer["text"], "Main response")
                w.close()

    def test_switching_main_and_back_preserves_one_answer_from_the_actual_writer(self):
        w = self.check_answer("codex", "claude")
        self.state()
        self.send("Check the previous reply", provider="agy")
        self.idle()
        prompt = self.turns("agy")[-1]["prompt"]
        self.assertIn("Claude helper answered: Parser ready", prompt)
        self.assertEqual(prompt.count("Parser ready"), 1)
        self.send("Now go on", provider="codex")
        self.idle()
        self.assertNotIn("Parser ready", self.turns("codex")[-1]["prompt"])
        self.assertEqual(len(self.turns("claude")), 1)
        self.assertEqual(w.session.journal.rounds, 3)

    def test_failed_codex_interrupt_or_injection_is_never_a_completed_answer(self):
        for option in ({"refuse_answer": True}, {"interrupt_status": "failed"}):
            with self.subTest(option=option):
                w = self.configure(extra=option)
                before = len(self.turns("claude"))
                self.send("Finish the parser")
                self.idle()
                self.assertTrue(w.session.retryable)
                self.state()
                w.chat.retry()
                self.wait(lambda: w.state == "running" or w.prompt is not None)
                if w.prompt:
                    w.prompt.yes.click()
                self.idle()
                self.assertFalse(w.session.retryable)
                self.assertEqual(len(self.turns("claude")), before + 1)
                sent = self.turns("codex")[-1]["prompt"]
                self.assertEqual(sent.count("Parser ready"), 1)
                self.assertIn(outbox.FINISHED.strip(), sent)
                w.close()

    def test_stop_or_shutdown_before_injecting_a_finished_answer(self):
        call = lead.NativeCodex.call
        for close in (False, True):
            with self.subTest(close=close):
                w = self.configure()
                ready = threading.Event()

                def hold(rpc, clock, method, params):
                    if method == "thread/inject_items" and clock.direct:
                        ready.set()
                        w.session.cancel.wait(10)
                        clock.check_cancel()
                    return call(rpc, clock, method, params)

                with mock.patch.object(lead.NativeCodex, "call", hold):
                    self.send("Finish the parser")
                    self.wait(lambda: ready.is_set() and w.accept)
                    sid = w.active_id
                    if close:
                        w.close()
                    else:
                        w.stop()
                        self.idle()
                        w.close()
                self.wait(lambda: w.bus.closed)
                w.bus.lane.shutdown(wait=True)
                self.state()
                w = self.launch()
                w.restore(sid)
                self.idle()
                self.assertFalse(w.session.retryable)
                self.send("What was finished?")
                self.idle()
                sent = self.turns("codex")[-1]["prompt"]
                self.assertEqual(sent.count("Parser ready"), 1)
                self.assertIn(outbox.FINISHED.strip(), sent)
                self.assertFalse(w.session.journal.unread)
                w.close()

    def test_claude_followup_after_the_hook_keeps_both_answers_in_order(self):
        self.check_claude_followup(next_turn=False)

    def test_claude_followup_stored_after_close_keeps_the_first_answer_in_its_own_turn(self):
        self.check_claude_followup(next_turn=True)

    def check_claude_followup(self, *, next_turn):
        w = self.configure("claude")
        ready, go = threading.Event(), threading.Event()
        insert, enqueue = threading.Event(), Journal.enqueue
        control = lead.LeadWorker.control

        def store(journal, *args, **kwargs):
            if next_turn:
                insert.wait(20)
            return enqueue(journal, *args, **kwargs)

        def hold(worker, ev, clock):
            value = control(worker, ev, clock)
            if clock.direct and clock.direct.stopped and not ready.is_set():
                ready.set()
                go.wait(10)
                clock.poll_at = 0
            return value

        with mock.patch.object(lead.LeadWorker, "control", hold), mock.patch.object(Journal, "enqueue", store):
            self.send("Finish the parser")
            try:
                self.wait(lambda: ready.is_set() and w.accept)
                self.send("Now check it again")
                # Enter schedules an asynchronous insert. Exercise both sides of
                # the inbox closing boundary without relying on its timing.
                if next_turn:
                    go.set()
                    self.wait(lambda: w.session.journal.rounds == 1)
                else:
                    self.wait(lambda: not w.adding)
            finally:
                go.set()
                insert.set()
            self.idle()
        self.assertEqual(len(self.turns("codex")), 1)
        self.assertEqual(len(self.turns("claude")), 2)
        self.assertIn("Now check it again", self.turns("claude")[-1]["prompt"])
        self.assertEqual(w.session.journal.rounds, 2 if next_turn else 1)
        if next_turn:
            saved, _ = Archive.turns(w.session)
            self.assertEqual([m for n in (1, 2) for _, m in room.messages(saved[n])
                              if m in ("Parser ready", "Now check it again", "Main response")],
                             ["Parser ready", "Now check it again", "Main response"])
            return
        row = w.session.turn_body(False)
        self.assertEqual(sum(m == "Parser ready" for _, m in room.messages(row)), 1)
        self.assertTrue(any(k == "codex" and text == "Parser ready" for _, k, text in row["events"]))
        self.assertIn("Codex helper answered: Parser ready", handover.recap([row], 1))
        self.assertEqual(room.role_work(row, team.HELPERS["code"])[0].get("report"), "Parser ready")
        self.assertNotIn("author", w.session.capture[-1])
        self.assertEqual(w.session.capture[-1]["text"], "Main response")
