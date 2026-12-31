"""Long random orders of messages, answers, reports, stops, failures and restarts. Everything is real apart from the clients.

A stand-in client writes down what it really heard and whether it told Nexus so. After every turn that must fit: whoever
finishes a turn has heard everything, what a conversation confirmed never comes again, and each prompt keeps the order.
Only what another conversation has confirmed may be shortened for the next AI: a long message, or the report of a helper.
A confirmed word may come again with a note, when an older one from the same turn is still missing. It then has to: on its own
the older one would look like the newest.
A failing order is shortened and printed as a value for ``Sequences.run_order``. NEXUS_SEQUENCES="first,count" runs others.
"""
from __future__ import annotations

import contextlib
import copy
import itertools
import json
import os
from pathlib import Path
import random
import re
import shutil
from types import SimpleNamespace
from unittest import mock
import uuid

from nexus_desktop import room
from nexus_desktop.engine import Archive, DesktopSession, edit_preferences, turn_record
from nexus_terminal import agy_acp, codex_rpc, inquiries, lead, outbox, planner, providers, workers
from nexus_terminal.config import PROVIDERS, ConfigError, ConfigStore
from nexus_terminal.crew import Job
from nexus_terminal.sessions import Journal
from nexus_terminal.tests.test_nexus_terminal import Base
from nexus_terminal.transport import Interrupted

WORD = re.compile(r"\b[WR]\d+\b")
FILLER = "Keep this in mind while you work on it. " * 90  # longer than any summary leaves a single message


class Killed(BaseException):
    """Nexus was ended from outside. Only what is on the disk is left."""


class Pipe:
    """The process of a client, as far as the pool looks at it."""
    def __init__(self, *args, **kwargs):
        self.proc = SimpleNamespace(poll=lambda: None)
        self.child = SimpleNamespace(alone=lambda: False)
        self.scratch = SimpleNamespace(idle=lambda: None)

    def close(self, *args, **kwargs):
        pass

    def send(self, message):
        pass

    def receive(self, left):
        return {}


class World:
    """The user, the three clients and what each of their conversations has heard."""
    def __init__(self, test, history):
        self.test, self.history, self.count = test, history, 0
        self.heard = {}  # conversation -> [(words of one message, whether it was marked as uncertain)]
        self.confirmed = {}  # conversation -> words whose receipt Nexus was shown
        self.replied = set()  # words of a prompt that a client answered, also if storing that failed. A summary may shorten them.
        self.said = []  # every word that Nexus has accepted, in order
        self.long, self.worked = set(), {}  # what may be shortened, and the conversation that worked on the turn of a word
        self.turns = {}  # word -> the number of its turn
        self.steps, self.sick, self.saved = [], False, None
        self.clock, self.silent = None, []  # what went out in this task without a sign that it arrived
        self.store = ConfigStore(test.config)
        self.store.update(lambda data: ([data["providers"][p].update(enabled=True) for p in PROVIDERS],
                                        edit_preferences(data, history=history)))
        self.session = self.open()

    def open(self, sid=None):
        session = DesktopSession(self.store, str(self.test.project), self.event)
        session.catalog = lambda name: self.test.models[name]
        if sid:
            session.open_saved(sid)
        session.access.select("auto", session.cwd, confirmed=False)
        return session

    def word(self, kind="W", long=False):
        self.count += 1
        word = f"{kind}{self.count}"
        self.turns[word] = self.session.journal.rounds
        self.long.update([word] * (long or kind == "R"))
        return word, f"{FILLER}{word}. {FILLER}" if long else f"Mind {word}."

    # --- the user ------------------------------------------------------------
    def event(self, kind, data):
        if kind != "inquiry":
            return
        if self.answers and self.answers.pop(0):
            word, text = self.word()
            self.said.append(word)
            data.reply([text], self.session.sending)
        else:
            self.stop()

    def stop(self):
        self.session.cancel.set()

    def add(self, long):
        word, text = self.word(long=long)
        message, session = self.session.submitting(), self.session
        try:
            Journal(self.store.path, session.cwd).enqueue(text, session.journal.sid, message.noted)
            self.said.append(word)
        except ConfigError:
            pass  # the task takes no more, and the window gives the words back
        finally:
            message.set()

    # --- a client ------------------------------------------------------------
    def hear(self, worker, text, confirmed):
        words = WORD.findall(text)
        self.test.assertEqual(len(words), len(set(words)), f"twice in one message: {words}")
        spoken = [int(word[1:]) for word in words if word[0] == "W"]
        self.test.assertEqual(spoken, sorted(spoken), "the order was lost")
        again = self.confirmed.setdefault(worker.remote, set()).intersection(words)
        if again and outbox.UNSURE in text:
            again = {word for word in again if not any(self.turns[w] == self.turns[word] and w not in self.confirmed[worker.remote]
                                                       for w in words[:words.index(word)])}
        self.test.assertFalse(again, f"{worker.name} had confirmed these")
        if inquiries.BEFORE not in text:
            newer = {n for w in words for n in self.confirmed[worker.remote] if w[0] == n[0] == "W" and self.turns[w] == self.turns[n]
                     and int(n[1:]) > int(w[1:]) and n not in words}
            self.test.assertFalse(newer, f"{words} looks newer than these")
        self.heard.setdefault(worker.remote, []).append(words)
        if confirmed:  # a client that shows anything of this turn has the prompt it belongs to
            self.confirmed[worker.remote].update([*words, *self.prompted])
            worker.bound = True

    def turn(self, worker, prompt, clock, col):
        """One turn of a stand-in client. ``self.steps`` says what happens in it."""
        worker.started, self.at, self.prompted = True, worker.remote, WORD.findall(prompt)
        if self.clock is not clock:
            self.clock, self.silent = clock, []
        while self.steps:
            step, *how = self.steps.pop(0)
            if step == "lost":  # the prompt goes nowhere
                return self.fail(col)
            if prompt and step != "early":
                shown = not (step == "hears" and how[0] == "silent")
                self.hear(worker, prompt, shown)
                prompt = ""
                clock.receive(worker.pipe)
            if step in ("early", "add"):
                self.add(how[0])
                if step == "add" and how[1] and worker.name != "agy":
                    self.take(worker, clock, how[1] == "shown")
            elif step == "ask" and worker.name != "agy":
                self.ask(worker, clock, *how)
            elif step == "report":
                self.report(worker, clock, *how)
            elif step == "reread":
                self.reread(worker, clock, *how)
            elif step == "late":
                self.show(worker, clock)
            elif step == "progress":
                col.message(how[0])
            elif step == "end":  # what is left happens after the next message, if there is one
                break
            elif step == "sick":
                self.sick = True
            elif step == "fail":
                return self.fail(col)
            elif step == "stop":
                self.stop()
                raise KeyboardInterrupt
            elif step == "kill":
                clock.receive(worker.pipe)  # what was shown a moment ago is on the disk by now
                shutil.copytree(self.session.journal.directory, self.copy)
                self.saved = self.session.journal.sid, len(self.said)
                raise Killed
            clock.check_cancel()
        if prompt:
            self.hear(worker, prompt, True)
        self.answered += self.prompted
        self.replied.update(self.prompted)
        while worker.name != "agy" and self.take(worker, clock, True):
            pass
        col.text, col.done, col.success = "Fine.", True, True

    @staticmethod
    def fail(col):
        col.fatal = "Selected model is at capacity"

    def take(self, worker, clock, shown):
        clock.poll_at = 0
        rows = clock.additions()
        if rows:
            number = uuid.uuid4().hex
            clock.replied[number] = rows
            self.receipt(worker, clock, number, worker.follow(rows), shown)
        return rows

    def receipt(self, worker, clock, number, text, shown):
        self.hear(worker, text, shown)
        if shown:
            clock.arrived(number)
        else:
            self.silent.append((number, text))

    def show(self, worker, clock):
        """The signs that were missing so far come after all."""
        silent, self.silent = self.silent, []
        for number, text in silent:
            self.confirmed.setdefault(worker.remote, set()).update([*WORD.findall(text), *self.prompted])
            worker.bound = True
            clock.arrived(number)

    def ask(self, worker, clock, answers, shown):
        self.answers = list(answers)
        batch = inquiries.parse([{"id": str(n), "question": f"Question {self.count}-{n}?"} for n in range(len(answers))])
        call = uuid.uuid4().hex
        before = len(self.said)
        if inquiries._answers(clock, worker.name, batch, call):
            self.receipt(worker, clock, call, " ".join(self.said[before:]), shown)

    def report(self, worker, clock, collected, shown):
        """A helper is done. The main AI may ask for the report, and the call may end without it."""
        crew = self.session.crew
        word, text = self.word("R")
        job = Job(SimpleNamespace(provider="codex", kind="research", write=False, role="조사"), {"task": "t", "files": []}, True,
                  id=f"research-{self.count}", state="running")
        crew.jobs[job.id] = job
        job.finish(True, text)
        job.state = "done"
        clock.receive(worker.pipe)
        self.said.append(word)
        if collected:
            got, call = [], uuid.uuid4().hex
            crew.call("collect", {}, clock, worker, lambda ok, text: got.append(text), call)
            self.receipt(worker, clock, call, got[0], shown)

    def reread(self, worker, clock, shown):
        """It asks by name for a report that it never showed."""
        known, got, call = self.confirmed.get(worker.remote, ()), [], uuid.uuid4().hex
        ids = [job.id for job in self.session.crew.jobs.values() if job.delivered and not {*WORD.findall(job.text)} & {*known}]
        if ids:
            self.session.crew.call("collect", {"ids": ids}, clock, worker, lambda ok, text: got.append(text), call)
            self.receipt(worker, clock, call, got[0], shown)

    # --- turns ---------------------------------------------------------------
    def play(self, order):
        for who, how, steps in order:
            self.steps, self.at, self.answers, self.answered = [list(step) for step in steps], None, [], []
            self.copy = Path(self.test.config).parent / f"copy-{uuid.uuid4().hex}"
            with contextlib.suppress(ConfigError):
                self.once(who, how)
            if self.saved:
                self.restart(killed=True)
            elif how == "reopen" and self.session.save_again():
                self.restart()

    def once(self, who, how):
        session = self.session
        self.sick = False
        session.cancel.clear()
        retry = bool(how == "retry" and session.retryable)
        if retry:
            old = session.pending[0]
            options, text = {"provider": old.stages[0].provider}, old.request
            first = self.first
        else:
            word, text = self.word(long=how == "long")
            options = {"provider": who}
            if session.pending:
                session.finish_paused(silent=True)
            first = len(self.said)
            self.said.append(word)
            self.turns[word] = session.journal.rounds
        plan = session.prepare(text, options, retry=copy.deepcopy(old) if retry else None)
        self.first = first  # with "continue" the words of the earlier attempt belong to the same turn
        try:
            code = session.execute_gui(plan, options, retry, True, session.planned_mode)
        except Killed:
            return
        finally:
            if self.answered and not session.pending:  # an answer to a prompt proves that it was there, also if storing it failed
                self.confirmed[self.at].update(self.answered)
            if self.at and not self.confirmed.get(self.at, set()).isdisjoint(self.said[first:]):
                self.worked.update(dict.fromkeys(self.said[first:], self.at))
        if code == 0:
            self.worked.update(dict.fromkeys(self.said[first:], self.at))
            heard = {word for words in self.heard[self.at] for word in words}
            passed = self.replied.union(*self.confirmed.values())
            gone = [word for word in self.said if word not in heard
                    and not (word in self.long & passed and self.worked.get(word) != self.at)
                    # Without the full record only the last four turns are left.
                    and not (not self.history and word in passed and self.turns[word] < session.journal.rounds - 4)]
            self.test.assertEqual(gone, [], f"{who} never heard these")

    def restart(self, killed=False):
        sid = self.session.journal.sid
        if killed:
            # Simulate OS handle release without an orderly session close, which would save the interrupted turn.
            self.session.pool.close(force=True)
            sid, count = self.saved
            directory = self.session.journal.directory
            self.saved = None
            shutil.rmtree(directory)
            shutil.move(self.copy, directory)
            del self.said[count:]
        else:
            self.session.close()
        self.session = self.open(sid)


class LostClient(World):
    """The client disappears with corrections still in the inbox."""
    def fail(self, col):
        if self.blocked:
            col.touch("prior.py")
            stage = planner.Stage("Research", "research", "agy", None, None)
            answer = dict(turn_record(stage, providers.Result(True, "ok"), 0), state="done")
            call = dict(task="Check", answer=answer, report="Helper finding", limits={})
            crew = self.session.crew
            crew._changed(Job(stage, call, crew=crew, id="research-1", state="done"))
        if self.spoke:
            col.message("First draft")
            col.on_complete()
        for _ in range(self.left):
            self.add(False)
        if self.blocked:
            self.down = True
            self.clock.fetch()  # neither this correction nor the pause can be saved
            self.test.fail("expected a failed checkpoint")
        self.sick = self.fault == "save"
        raise Interrupted("unfinished")

    def turn(self, worker, prompt, clock, col):
        if worker.name != self.main:
            self.check_order(prompt, self.history)
            # A helper gets the first and last user messages of the previous turn, then the new request.
            self.test.assertEqual(WORD.findall(self.session.crew.snapshot()), [self.said[0], *self.said[-2:]])
            if self.blocked and self.history:
                self.check_work(self.session.crew.recall({"turn": 1}))
        super().turn(worker, prompt, clock, col)

    def check_work(self, text):
        for item in ("Helper finding", "prior.py", "Checking layout"):
            self.test.assertEqual(text.count(item), 1, text)

    def check_order(self, text, full):
        expected = list(self.said)
        self.test.assertEqual(text.count("First draft"), int(self.spoke), text)
        # Short history keeps complete answers together, without their positions.
        if full and self.spoke:
            expected.insert(self.before, "First draft")
        if self.asked:
            expected.insert(self.before - 1, f"Question {self.before - 1}-0?")
        pattern = r"\bW\d+\b|Question \d+-0\?"
        self.test.assertEqual(re.findall(pattern + "|First draft" if full else pattern, text), expected, text)

    def check_record(self, turn, full):
        self.check_order("\n".join(body for _, body in room.messages(turn)), full)

    def blocked_starts(self, steps):
        session = self.session
        save = session.journal.save
        self.down = False
        failed = []

        def broken(state, *args, **kwargs):
            if self.down:
                failed.append(state)
                raise ConfigError("disk unavailable")
            return save(state, *args, **kwargs)

        with mock.patch.object(session.journal, "save", broken):
            super().play([(self.main, "new", [*steps, ("progress", "Checking layout"), ("fail",)])])
            self.test.assertTrue(session.unsaved)
            self.down = self.fault == "storage"
            guard = mock.patch.object(session, "writer_guard", side_effect=TimeoutError)
            with contextlib.nullcontext() if self.down else guard as busy:
                for _ in range(self.blocked):
                    super().play([(self.main, "retry", [])])
                    self.test.assertIsNone(self.at)
                    self.test.assertTrue(session.retryable)
                self.test.assertEqual(failed.count("ready") if self.down else busy.call_count, self.blocked)
        self.test.assertTrue(session.save_again())

    def play(self, case):
        self.main, taken, self.asked, self.spoke, self.left, path, self.fault, self.blocked = case
        steps = [("add", False, "shown")] * taken + [("ask", [True], True)] * self.asked
        self.before = 1 + taken + self.asked
        journal = self.session.journal
        incoming = journal.incoming

        def read(close=False):
            if close and self.fault == "read":
                raise ConfigError("inbox unavailable until Retry")
            return incoming(close)

        if self.blocked:
            self.blocked_starts(steps)
        else:
            with mock.patch.object(journal, "incoming", read):
                super().play([(self.main, "new", [*steps, ("fail",)])])
        self.test.assertTrue(self.session.retryable)
        self.test.assertEqual(len(self.said), self.before + self.left)
        if self.fault == "read":
            self.test.assertTrue(self.session.unsaved)
        else:
            self.test.assertFalse(self.sick)
            self.check_record(self.session.turn_body(False), True)
            self.check_record(Archive.read(self.session)[0][0], self.history)
        if path == "reopen":
            self.restart()
            self.check_record(Archive.read(self.session)[0][0], self.history)
        if path == "middle":
            super().play([(self.main, "retry", [("progress", "Second attempt"), ("sick",), ("add", False, "shown")])])
            plan = self.session.pending[0]
            self.test.assertEqual(plan.stop_reason, "busy")
            self.test.assertEqual(plan.progress.count("Second attempt"), 1)
            self.check_record(self.session.turn_body(False), True)
            return
        if path != "switch":
            super().play([(self.main, "retry", [])])
            self.test.assertIsNone(self.session.pending)
            self.check_record(Archive.read(self.session)[0][0], self.history)
        other = "claude" if self.main == "codex" else "codex"
        super().play([(other, "new", [])])
        self.test.assertIsNone(self.session.pending)
        self.restart()
        text = "\n".join(body for turn in Archive.read(self.session)[0] for _, body in room.messages(turn))
        self.check_order(text, self.history)
        if self.blocked and self.history:
            self.check_work(text)


def orders(chance):
    """A random order: some turns, each with its AI, how it starts and what happens in it."""
    order = []
    for _ in range(chance.randint(2, 6)):
        steps = []
        for _ in range(chance.randint(0, 4)):
            shown = chance.random() < .8
            steps.append(chance.choice((
                ("early", chance.random() < .3), ("add", chance.random() < .3, chance.choice(("", "shown", "silent"))),
                ("ask", [True] * chance.randint(0, 2) + [chance.random() < .6], shown), ("report", chance.random() < .6, shown),
                ("hears", "shown" if shown else "silent"), ("sick",), ("reread", shown), ("late",), ("end",))))
            if steps[-1][0] == "report" and not shown and chance.random() < .7:
                steps += chance.choice(([("reread", True)], [("late",)], [("end",), ("late",)], [("reread", False), ("late",)]))
        if chance.random() < .6:
            steps.append((chance.choice(("lost", "fail", "stop", "stop", "stop", "kill")),))
        order.append((chance.choice(PROVIDERS), chance.choice(("new", "new", "long", "retry", "reopen")), steps))
    return order


class Sequences(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env))
        self.models = {"codex": [providers.Model("gpt-mid", ("low", "medium", "high"), "Go-to model for everyday work.")],
                       "claude": [providers.Model("sonnet", ("low", "medium", "high"))],
                       "agy": [providers.Model("gemini-9-pro-medium")]}

    def run_order(self, order, history=True, world_type=World):
        world = None

        def connect(rpc, clock, journal):
            w = rpc.worker
            if not w.remote:
                w.bind(uuid.uuid4().hex)
            w.initialized, w.model = True, w.stage.model
            w.check_account(journal, "account")

        def turn(worker, prompt, clock, col):
            return world.turn(worker, prompt, clock, col)

        def save(journal, state, *args, **kwargs):
            if world and world.sick and world.session.journal is journal:
                world.sick = False
                raise ConfigError("busy")
            return self.save(journal, state, *args, **kwargs)

        self.save = Journal.save
        with (mock.patch.object(workers, "Pipe", Pipe), mock.patch.object(lead, "Pipe", Pipe), mock.patch.object(Journal, "save", save),
              mock.patch.object(codex_rpc.Codex, "connect", connect), mock.patch.object(lead.NativeCodex, "connect", connect),
              mock.patch.object(agy_acp.Antigravity, "connect", connect), mock.patch.object(lead.LeadWorker, "_initialize", lambda *args: None),
              mock.patch.object(workers.Worker, "turn", turn), mock.patch.object(lead.LeadWorker, "turn", turn),
              mock.patch.object(providers, "command", lambda name: [name]),
              mock.patch.object(providers, "probe", lambda name, cwd: SimpleNamespace(ready=True, detail="", identity="account"))):
            world = world_type(self, history)
            try:
                world.play(order)
            finally:
                with contextlib.suppress(ConfigError):
                    world.session.close()

    def test_loss_with_corrections_still_in_the_inbox(self):
        cases = itertools.product(("codex", "claude"), range(3), (True, False), (True, False),
                                  (1, 2), ("retry", "reopen", "switch"), ("",), (0,))
        faults = itertools.product(("codex", "claude"), (1,), (True,), (True,), (2,), ("retry",), ("save", "read"), (0,))
        for case, history in itertools.product(itertools.chain(cases, faults), (True, False)):
            with self.subTest(case=case, history=history):
                self.run_order(case, history, LostClient)

    def test_retry_that_never_starts_preserves_the_previous_attempt(self):
        for main, history, path, fault, count in itertools.product(
                ("codex", "claude"), (True, False), ("retry", "switch"), ("storage", "folder"), (1, 2)):
            with self.subTest(main=main, history=history, path=path, fault=fault, count=count):
                self.run_order((main, 1, True, True, 1, path, fault, count), history, LostClient)

    def test_save_failure_after_retry_starts_keeps_its_own_reason_and_progress(self):
        self.run_order(("codex", 1, True, True, 1, "middle", "storage", 1), True, LostClient)

    def fails(self, order, history):
        try:
            self.run_order(order, history)
        except AssertionError as error:
            return error
        return None

    def shorter(self, order, history):
        """Leave out whatever the failure does not need."""
        changed = True
        while changed:
            changed = False
            for n in range(len(order)):
                who, how, steps = order[n]
                tries = [order[:n] + order[n + 1:], *(order[:n] + [(who, how, steps[:k] + steps[k + 1:])] + order[n + 1:] for k in range(len(steps)))]
                if how != "new":
                    tries.append(order[:n] + [(who, "new", steps)] + order[n + 1:])
                if found := next((t for t in tries if t and self.fails(t, history)), None):
                    order, changed = found, True
                    break
        return order

    def test_a_long_request_that_was_answered_may_be_shortened_for_another_ai(self):
        """Storing the answer failed, so the task stays open. The next AI gets the summary, as after any other task."""
        self.assertIsNone(self.fails([["agy", "long", [["hears", "silent"], ["sick"]]], ["codex", "new", []]], True))

    def test_recovered_inbox_follows_the_addition_already_in_the_transcript(self):
        """A crash leaves the next correction in the inbox. The summary must omit that one, not the previous one."""
        for history in (True, False):
            for main, other in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
                with self.subTest(main=main, history=history, retry=True):
                    self.run_order([[main, "new", [["early", False], ["sick"]]],
                                    [main, "retry", [["early", True], ["kill"]]],
                                    [other, "new", []]], history)
            with self.subTest(main="agy", history=history, retry=False):
                self.run_order([["agy", "new", [["early", True], ["end"], ["add", False, ""], ["kill"]]],
                                ["claude", "new", []]], history)

    def test_a_later_addition_is_not_an_answer_to_an_unanswered_question(self):
        turn = {"request": f"First\n\n{planner.ADDED}\nRecovered\n\n{planner.ADDED}\nNewer",
                "added": [1, 1], "answers": [{"asked": True, "unanswered": True, "text": "Which?"}],
                "events": [(1, "added", 1)]}
        self.assertEqual(room.recent_user(turn), ["First", "Recovered", "Newer"])

    def test_a_reply_after_a_saved_partial_turn_survives_a_crash_and_a_handoff(self):
        """The first answer was archived before the helper's report prompted another question."""
        self.run_order([["codex", "new", [["report", False, False], ["end"], ["ask", [True], True], ["kill"]]],
                        ["agy", "new", []]])

    def test_a_reply_already_archived_is_not_repeated_with_later_replies(self):
        self.run_order([["codex", "new", [["ask", [True], True], ["report", False, False], ["end"],
                                          ["ask", [True, True], True], ["kill"]]],
                        ["claude", "new", []]])

    def test_reopening_shows_each_reply_once_even_if_the_user_responded_the_same_way_twice(self):
        stage = planner.Stage(planner.CHAT, "chat", "codex", None, None, write=True, web=True)
        plan = planner.Plan("Start", "question", "normal", "auto", [stage], sizes=[], dialog=[
            {"at": 0, "question": {"text": text, "asked": True}, "answer": "Yes"} for text in ("First?", "Second?")])
        chat = SimpleNamespace(journal=SimpleNamespace(rounds=0), pending=(plan, 0, []), last_options={})
        saved = [[1, "", "Yes"], [1, "codex", "First result"]]
        expected = [*saved, (2, "", "Yes")]
        with (mock.patch.object(Archive, "turns", return_value=({}, False)),
              mock.patch.object(Archive, "attempt", return_value={"events": saved})):
            for _ in range(2):
                turns, _ = Archive.read(chat)
                self.assertEqual(turns[0]["events"], expected)
        self.assertEqual(len(saved), 2)

    def test_a_simulated_crash_releases_an_idle_antigravity_profile(self):
        # Keep the old pool reachable so that garbage collection cannot stand in for process exit.
        pools, restart = [], World.restart

        def observe(world, killed=False):
            if killed:
                pools.append(world.session.pool)
            return restart(world, killed)

        with mock.patch.object(World, "restart", observe):
            self.run_order([("agy", "new", []), ("codex", "new", [["kill"]]), ("claude", "new", [])])
        self.assertEqual(len(pools), 1)
        self.addCleanup(pools[0].close, force=True)
        self.assertFalse(pools[0].hot)

    def test_random_orders(self):
        first, count = map(int, os.environ.get("NEXUS_SEQUENCES", "0,60").split(","))
        for seed in range(first, first + count):
            chance = random.Random(seed)
            history, order = chance.random() < .6, orders(chance)
            if self.fails(order, history):
                order = self.shorter(order, history)
                self.fail(f"seed {seed}, history={history}: {self.fails(order, history)}\n  run_order({json.dumps(order)}, {history})")
