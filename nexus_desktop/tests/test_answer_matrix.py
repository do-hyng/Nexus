"""Finished answers survive a later interruption, including a restart before Retry."""
import itertools
import re
from types import SimpleNamespace as NS
from unittest import mock

from nexus_desktop import handover, room
from nexus_desktop.engine import Archive, DesktopSession
from nexus_desktop.tests.test_finished_answers import Answers, MAINS
from nexus_desktop.tests.test_title_and_final import message
from nexus_terminal import agy_acp, app, codex_rpc, outbox, planner, providers, workers
from nexus_terminal.config import ConfigStore
from nexus_terminal.tests.test_nexus_terminal import Base
from nexus_terminal.transport import Interrupted


class LostConnection(Answers):
    def test_disconnect_after_a_final_item_then_reopen_retry_and_switch(self):
        first, last = "The color changed.", "I ran the tests."
        for history in (True, False):
            with self.subTest(history=history):
                self.state(codex={"mode": "noend", "events": message(first)})
                w = self.begin(history=history)
                self.send("Change the color", provider="codex")
                self.idle()
                self.assertTrue(w.session.retryable)
                live = self.shown(first)
                self.state(codex={"text": last})
                w = self.reopen()
                before = self.shown(first)
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.state == "idle")
                if w.prompt:
                    w.prompt.yes.click()
                self.idle()
                self.assertFalse(w.session.retryable)
                after = self.shown(first), self.shown(last)
                self.state()
                w = self.reopen()
                reopened = self.shown(first), self.shown(last)
                prompt = self.ask("claude")
                w.close()
                self.assertEqual((live, before, *after, *reopened), (1,) * 6)
                self.assertEqual((prompt.count(first), prompt.count(last)), (1, 1), prompt)
                self.assertLess(prompt.index(first), prompt.index(last))


def orders():
    """A and B are answers, P progress, U a correction, H a helper report."""
    for n in range(4):
        for extra in itertools.combinations("PUH", n):
            for answers in ("", "A", "AB"):
                for row in itertools.permutations((*answers, *extra)):
                    if "B" not in row or row.index("A") < row.index("B"):
                        yield "".join(row)


class AnswerOrders(Base):
    def setUp(self):
        super().setUp()
        # Only replace the connection and disk. Use the protocol readers, pool, session and both records.
        self.s = s = DesktopSession(ConfigStore(self.config), str(self.project), self.display)
        s.record_turns = lambda *args: True
        s._save_job = lambda *a, **kw: None
        s.journal.incoming = lambda close: []
        for target, name, method in ((providers, "command", lambda name: ""),
                                     (providers, "fingerprint", lambda path: ()),
                                     (providers, "compatibility_error", lambda *a, **kw: ""),
                                     (workers, "_codex_login", lambda: ""),
                                     (workers, "Worker", self.connect)):
            self.enterContext(mock.patch.object(target, name, method))

    def connect(self, stage, *a, **kw):
        self.worker = w = NS(stage=stage, remote="a" * 24, model=None, interactive=False,
                             check_account=lambda *a: None, close=lambda *a, **kw: None,
                             link=lambda j: {"id": w.remote, "round": j.rounds + 1},
                             pipe=NS(child=NS(alone=lambda: False)), rpc=NS(connect=lambda *a: None),
                             follow=outbox.words, turn=self.turn)
        return w

    def display(self, event, data):
        if event == "message":
            self.live.append(data["text"])
        elif event == "result":
            if data["echo"]:
                del self.live[-data["echo"]:]
            if data["answer"]["ok"]:
                self.live.append(data["answer"]["text"])

    def turn(self, prompt, clock, col):
        w = self.worker
        w.bound = w.started = True
        clock.watch()
        if col.provider == "agy":
            rpc = agy_acp.Antigravity(w)
            rpc.call = lambda *a, **kw: {"stopReason": "end_turn"}
        while self.events:
            kind, self.events = self.events[0], self.events[1:]
            if kind == "U":
                self.s.take_over(self.plan, 0, [(1, "Correction")])
                self.s.journal.recovered_seq = 0  # the fake save consumed the inbox
                self.s.notify("accepted", messages=["Correction"], numbers=[1])
                clock.received([clock.owed[-1]])
                if col.provider == "codex":
                    codex_rpc._messages({"method": "item/completed", "params": {"item": {"type": "userMessage"}}}, col)
                continue
            if kind == "H":
                self.s.chat_events.append((0, "helper", {"provider": "codex", "ok": True, "task": "Check"}))
                continue
            text = "Progress" if kind == "P" else "Answer-" + kind
            if col.provider == "codex":
                for event in message(text, "commentary" if kind == "P" else "final_answer"):
                    codex_rpc._messages(event, col)
                if kind == "A" and self.events and self.split:
                    col._codex({"type": "turn.completed"})
            elif col.provider == "claude":
                if self.echo or kind == "P":
                    col._claude({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
                if kind != "P":
                    col._claude({"type": "result", "subtype": "success", "result": text})
            else:
                rpc.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}, col, {})
                if kind == "P":
                    if col.message(col.text):
                        col.published = len(col.text)
                else:
                    rpc.turn(prompt, clock, col)
            if col.done and self.events:
                # More input after a result needs another prompt. The pool keeps the previous answer first.
                outbox.add(clock.owed, outbox.REPORT, "Report")
                return
        if self.end == "cancel":
            raise KeyboardInterrupt
        if self.end != "ok":
            raise Interrupted(self.end)
        if col.provider == "codex":
            col._codex({"type": "turn.completed"})

    def attempt(self, events, end):
        s, plan = self.s, self.plan
        self.events, self.end = events, end
        s.note_request(plan)
        attempt = s.turn.running = app.Attempt(plan, 0, [])
        res = s.pool.run(plan.stages[0], s.cwd, s.journal, NS(identity="test"), "Start",
                         lambda text: None, 10, lambda close: [], lambda: None)
        self.assertEqual((self.events, res.kind), ("", end), res)
        if end == "cancel":
            s.cancel.set()
        s._finish_attempt(attempt, res, 0)
        if res.ok:
            s.journal.rounds = 1
        if s.pending:  # reopen an interrupted attempt before deciding whether to retry
            kept = s.lasting_events() if s.preserve else []
            s.turn.events, s.turn.joined = kept, []
            s.note_request(plan)
            s._restore_transcript(plan, [])
            s.turn.recovering = True

    def check(self, main, history, events, end, retry, echo=True, split=False):
        s = self.s
        self.live, self.echo, self.split = [], echo, split
        s.close()
        s._clear_turn()
        s.cancel.clear()
        s.history, s.preserve = [], history
        s.journal.rounds, s.journal.links, s.journal.unread = 0, {}, []
        stage = planner.Stage(planner.CHAT, "chat", main, None, None)
        self.plan = planner.Plan("Start", "question", "normal", "auto", [stage], sizes=[])
        s.pending = self.plan, 0, []
        self.attempt(events, end)
        if retry:
            self.attempt("P" if retry == "quota" else "R", retry)
        if s.pending:
            s.end_turn(self.plan, 0)
        row = s.turn_body((retry or end) != "ok") if history else Archive.turns(s, saved=False)[0][1]
        if retry and retry != "quota":
            events += "R"
        expected = ["Answer-" + k for k in events if k in "ABR"]
        messages = list(room.messages(row))
        reopened = "\n".join(body for _, body in messages)
        prompt = handover.recap([row], 1)
        for place, text in (("live", "\n".join(self.live)), ("reopened", reopened), ("handover", prompt)):
            self.assertEqual(re.findall("Answer-[ABR]", text), expected, (place, text, row))
        for author, body in messages:
            if author.endswith(" progress"):
                self.assertNotRegex(body, "Answer-[ABR]")
        if history and not row["stopped"]:
            # Taking the echo over as the result must remove its mark as well as its text.
            self.assertEqual(sum(kind == room.COMPLETE for _, kind, _ in row["events"]), len(expected) - 1)
            self.assertNotIn("Progress", prompt)
        if history and "U" in events:
            order = ["Correction" if k == "U" else "Answer-" + k for k in events if k in "UABR"]
            for text in (reopened, prompt):
                self.assertEqual(re.findall("Answer-[ABR]|Correction", text), order, (text, row))

    def test_correction_during_helper_then_limit_reopen_and_retry(self):
        for main in MAINS:
            with self.subTest(main=main):
                self.check(main, True, "AUH", "quota", "ok", split=True)

    def test_codex_final_after_the_progress_limit_survives_a_steer_or_disconnect(self):
        for history in (True, False):
            for events, end, retry in (("AUB", "ok", None), ("A", "unfinished", "ok"), ("A", "ok", None)):
                with self.subTest(history=history, events=events, end=end):
                    self.check("codex", history, "P" * 257 + events, end, retry)
                    self.assertEqual(self.live.count("Progress"), 256)

    def test_every_order_and_interruption(self):
        for main, history, events in itertools.product(MAINS, (True, False), orders()):
            for end in ("ok", "cancel", "unfinished", "quota", "permission"):
                if end == "ok" and not events.endswith(("A", "B")):
                    continue
                for retry in (None,) if end in ("ok", "cancel") else (None, "ok", "quota", "unfinished"):
                    for echo in (False, True) if main == "claude" else (True,):
                        try:
                            self.check(main, history, events, end, retry, echo)
                        except AssertionError as exc:
                            self.fail(f"{main=} {history=} {events=} {end=} {retry=} {echo=}\n{exc}")
