"""A task is stopped while a helper has something to do with it. Whoever goes on hears once how that helper ended."""
from __future__ import annotations

import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests import test_helpers
from nexus_desktop.tests.test_delivery import CODE, LOOK, Chat
from nexus_terminal import providers, team
from nexus_terminal.config import ConfigError
from nexus_terminal.crew import Crew, Job
from nexus_terminal.transport import Clock, Interrupted
from nexus_terminal.workers import Worker

MAINS = ("codex", "claude", "agy")
REPORT = "REPORT-4417"
STOPPED, UNSTARTED = "this helper was stopped before it was done", "this helper never started"
ENDS = (STOPPED, UNSTARTED, REPORT, "declined", "Do this part yourself")


def told(prompt):
    return {text: prompt.count(text) for text in ENDS if text in prompt}


class Resuming(Chat):
    def stop_at(self, main, moment, *, call=CODE, history=True, background=True, policy="auto", helper="", **said):
        """Stop the task once its helper is at that moment. Returns the window and the helper's service."""
        helper = helper or ("claude" if main == "codex" else "codex")
        self.state(**{main: {"handoffs": [{**call, "background": background}], "update": "Go", "delay": 6},
                      helper: {"text": REPORT, "delay": 8 if moment == "working" else 0, **said}})
        w = self.launch(*MAINS)
        w.save(lambda d: (team.set_helper(d, call["role"], provider=helper, policy=policy), edit_preferences(d, history=history))[0])
        made, here, work, finish, assess, turn = [], threading.Event(), Crew._run, Job.finish, providers.assessed, Worker.turn

        def spy(crew, job):
            made.append(job)
            work(crew, job)

        def hold():
            here.set()
            made[0].stop.wait(60)  # until the main AI's side cleans up

        def finished(job, ok, *args):
            finish(job, ok, *args)
            if ok and moment == "noting":
                hold()

        def assessed(col, *args):
            if made and moment == "answered" and threading.current_thread() is made[0].thread:
                hold()
            return assess(col, *args)

        def turned(worker, prompt, clock, col):
            turn(worker, prompt, clock, col)
            if made and moment == "replied" and threading.current_thread() is made[0].thread:
                hold()  # its client has answered, and Nexus has not looked at it yet

        if moment == "approval":
            self.access("manual")
        before = len(self.turns(helper))
        ready = {"working": lambda: len(self.turns(helper)) > before, "approval": lambda: made and made[0].asking and w.prompt is not None,
                 "done": lambda: made and made[0].state == "done"}.get(moment, here.is_set)
        with mock.patch.object(Crew, "_run", spy), mock.patch.object(Job, "finish", finished), \
                mock.patch.object(providers, "assessed", assessed), mock.patch.object(Worker, "turn", turned):
            self.send("Build it", provider=main)
            self.wait(lambda: w.accept and ready())
            w.stop()
            self.idle()
        self.assertEqual(len(made), 1)
        self.state()
        return w, helper

    def goes_on(self, who, text="Continue"):
        self.send(text, provider=who)
        self.idle()
        return self.turns(who)[-1]["prompt"]

    def check(self, main, moment, expected, *, other=False, **options):
        with self.subTest(main=main, moment=moment, other=other, **{k: v for k, v in options.items() if k != "call"}):
            w, helper = self.stop_at(main, moment, **options)
            runs = len(self.turns(helper))
            who = next(p for p in MAINS if p not in (main, helper)) if other else main
            prompt = self.goes_on(who)
            self.assertEqual(told(prompt), {expected: 1}, prompt)
            self.assertTrue(prompt.endswith("Continue"))
            self.assertEqual(self.goes_on(who, "Again"), "Again")  # once, and then only what the user says
            self.assertEqual(len(self.turns(helper)), runs)  # nothing started by itself
            w.close()
            return prompt

    def test_a_helper_that_was_stopped_is_reported_to_every_main_ai(self):
        for main in MAINS:
            for background, history in ((True, False), (False, True)):
                prompt = self.check(main, "working", STOPPED, background=background, history=history, policy="always")
                self.assertIn("may already have changed some files", prompt)
                self.assertIn("only if the user asks", prompt)
                self.assertIn("settings that apply now", prompt)

    def test_another_ai_hears_it_as_well(self):
        for main in MAINS:
            self.check(main, "working", STOPPED, other=True, history=main != "codex")

    def test_a_reader_that_was_stopped_changed_nothing(self):
        self.assertIn("It changed no files.", self.check("claude", "working", STOPPED, call=LOOK))

    def test_a_result_from_the_moment_of_the_stop_arrives_once(self):
        """The helper has its answer, but its thread has not said so yet when the main AI's side cleans up."""
        for main in MAINS:
            for moment in ("answered", "noting", "done"):
                self.check(main, moment, REPORT, other=moment == "noting", history=moment == "answered")

    def test_an_answer_nexus_had_not_looked_at_yet_arrives_once(self):
        for main, helper in (("claude", "codex"), ("codex", "claude"), ("codex", "agy")):
            for other in (False, True):
                self.check(main, "replied", REPORT, helper=helper, other=other)

    def test_only_a_real_answer_counts_as_one(self):
        """At the same moment, but the client failed or said nothing."""
        for said in ({"mode": "quota"}, {"text": ""}):
            self.check("claude", "replied", STOPPED, **said)

    def test_a_retry_takes_the_work_up_and_a_question_does_not(self):
        """The task failed while its helper worked. The button says to go on, and a new message says what it says."""
        receive = Clock.receive
        for main in MAINS:
            for retry in (True, False):
                with self.subTest(main=main, retry=retry):
                    expire = threading.Event()

                    def late(clock, pipe, expire=expire):
                        if clock.crew and expire.is_set():
                            raise Interrupted("timeout")
                        return receive(clock, pipe)

                    helper = "claude" if main == "codex" else "codex"
                    self.state(**{main: {"handoffs": [{**CODE, "background": True}], "update": "Go", "delay": 9}, helper: {"delay": 12}})
                    w = self.launch(*MAINS)
                    w.save(lambda d, helper=helper: team.set_helper(d, "code", provider=helper))
                    before = len(self.turns(helper))
                    with mock.patch.object(Clock, "receive", late):
                        self.send("Build it", provider=main)
                        self.wait(lambda: w.accept and len(self.turns(helper)) > before)
                        expire.set()
                        self.idle()
                    stage = w.session.pending[0].stages[0]
                    self.state()
                    if retry:
                        # What is picked now is for the next message. The task keeps the AI and model it began with.
                        w.composer.provider.populate(w.cfg, w.catalogs, (helper, None))
                        w.refresh_efforts()
                        w.chat.retry()
                        self.wait(lambda: w.prompt is not None or w.state == "running")
                        if w.prompt is not None:
                            w.prompt.yes.click()
                        self.idle()
                    else:
                        self.send("What happened?", provider=main)
                        self.idle()
                    last = self.turns(main)[-1]
                    if retry:
                        answer = w.session.capture[-1]
                        self.assertEqual(answer["provider"], main)
                        self.assertIn(stage.model, answer["model"])
                    self.assertEqual(told(last["prompt"]), {STOPPED: 1}, last["prompt"])
                    self.assertEqual("asked to continue this task" in last["prompt"], retry)
                    self.assertEqual("only if the user asks" in last["prompt"], not retry)
                    self.assertEqual(len(self.turns(helper)), before + 1)
                    w.close()

    def test_a_question_withdrawn_by_the_stop_was_not_declined(self):
        for other in (False, True):
            self.assertIn("It changed no files.", self.check("claude", "approval", UNSTARTED, other=other, policy="always"))

    def test_going_on_follows_the_settings_of_that_moment(self):
        """The user changes the role, turns it off or makes the chat read-only between the stop and the next message."""
        for change in ("service", "off", "read"):
            with self.subTest(change):
                w, helper = self.stop_at("claude", "working")
                before = {p: len(self.turns(p)) for p in MAINS}
                answers = len(self.handoffs())
                if change == "read":
                    self.access("read")
                else:
                    w.save(lambda d, change=change: team.set_helper(d, "code", **({"provider": "agy"} if change == "service" else
                                                                                 {"policy": "off"})))
                self.state(claude={"handoffs": [CODE]}, agy={"text": "The rest is done."})
                self.assertEqual(told(self.goes_on("claude")), {STOPPED: 1})
                ran = {p for p in MAINS if len(self.turns(p)) > before[p]}
                self.assertEqual(ran, {"claude", "agy"} if change == "service" else {"claude"})
                for answer in self.handoffs()[answers:]:
                    self.assertEqual(answer["handoff"], change == "service")
                w.close()

    def test_asking_for_a_report_later_is_answered_truthfully(self):
        w, _ = self.stop_at("claude", "working")
        self.state(claude={"handoffs": [{"collect": {}}]})
        self.goes_on("claude")
        answer = self.handoffs()[-1]["report"]
        self.assertNotIn("every report was delivered", answer)
        self.assertIn("ends with the task that started it", answer)
        w.close()

    def test_an_ordinary_task_gets_nothing_extra(self):
        """With and without a helper that finished: the AI reads the user's words and nothing else."""
        for main in MAINS:
            helper = "claude" if main == "codex" else "codex"
            with self.subTest(main):
                self.state(**{main: {"handoffs": [CODE]}, helper: {"text": REPORT}})
                w = self.launch(*MAINS)
                w.save(lambda d, helper=helper: team.set_helper(d, "code", provider=helper))
                self.goes_on(main, "Build it")
                self.assertEqual(sum(REPORT in c["report"] for c in self.handoffs()), 1)
                self.state()
                self.assertEqual([self.goes_on(main, text) for text in ("Next", "Then")], ["Next", "Then"])
                w.close()
                for file in (self.bin / "calls").glob("*.json"):
                    file.unlink()


class Late(Chat):
    """A helper that is still busy with its own start when its task has ended, and the next one is under way."""

    def test_it_leaves_the_next_task_alone(self):
        real, prepare = providers.probe, Crew.seat
        for question in (False, True):
            with self.subTest(question=question):
                waiting, go, asked, seats = threading.Event(), threading.Event(), [], []
                self.addCleanup(go.set)

                def probe(who, folder, waiting=waiting, go=go):
                    if who == "codex" and threading.current_thread().name.startswith("code-") and not waiting.is_set():
                        waiting.set()
                        go.wait(60)
                    return real(who, folder)

                def seat(crew, *args, seats=seats):
                    seats.append((threading.current_thread(), crew))
                    return prepare(crew, *args)

                self.state(claude={"handoffs": [{**CODE, "background": True}], "delay": 9})
                w = self.launch(*MAINS)
                if question:
                    self.access("manual")
                w.save(lambda d: team.set_helper(d, "code", provider="codex"))
                send = w.session.send_event
                w.session.send_event = lambda event, data, asked=asked, send=send: (asked.append(event), send(event, data))[1]
                runs = len(self.turns("codex"))
                with mock.patch.object(providers, "probe", probe), mock.patch.object(Crew, "seat", seat), \
                        mock.patch("nexus_terminal.crew.CLOSING", .5):
                    self.send("Create a parser", provider="claude")
                    self.wait(lambda: w.accept and waiting.is_set())
                    old, = w.session.crew.jobs.values()
                    w.stop()
                    self.idle()
                    self.assertTrue(old.thread.is_alive())
                    self.state(claude={"delay": 5, **({} if question else {
                        "handoffs": [{**CODE, "task": "Another module.", "background": True}]})}, codex={"text": "Module done"})
                    before = len(self.turns("claude"))
                    self.send("New work", provider="claude")
                    self.wait(lambda: w.accept and len(self.turns("claude")) > before)
                    crew = w.session.crew
                    if not question:
                        self.wait(lambda: crew.jobs and all(job.state == "done" for job in crew.jobs.values()))
                        client = crew.seats[0].pool.hot["codex"].pipe.proc
                    asked.clear()
                    records = lambda s=w.session: (list(s.helper_usage), list(s.unstarted), list(s.helper_files),  # noqa: E731
                                                   [e for e in s.chat_events if e[1] == "helper"])
                    known = records()
                    go.set()
                    self.wait(lambda: not old.thread.is_alive())
                    self.assertEqual(records(), known)
                    self.assertFalse({"permission", "withdrawn", "helper"} & set(asked), asked)
                    self.assertFalse([1 for thread, used in seats if thread is old.thread and used is crew])
                    if not question:
                        self.assertIsNone(client.poll())  # the next hand-over still finds its client
                    self.idle()
                self.assertEqual(len(self.turns("codex")), runs + (not question))
                self.assertEqual(self.turns("claude")[before]["prompt"].count("The task ended early"), 1)
                w.close()


class CutOff(unittest.TestCase):
    """The same without a client, for moments that a whole task hardly ever hits."""
    new, call, release = (getattr(test_helpers.CrewRules, name) for name in ("new", "call", "release"))

    def setUp(self):
        self.gates, self.log, self.saved = {}, [], 0
        self.crew = self.new()
        self.crew.record([], self.save)

    def save(self):
        self.assertFalse(self.crew.lock._is_owned())
        self.saved += 1

    def texts(self):
        return [row["text"] for row in self.crew.owed]

    def open(self, *tasks):
        self.call({"parts": [{**CODE, "task": task} for task in tasks], "background": True})
        return list(self.crew.jobs.values())

    def test_one_that_waited_for_its_turn_never_started(self):
        def work(job):
            job.stop.wait(60)
            job.halt()

        self.crew._work = work
        running, queued = self.open("first", "second")
        running.started = True
        self.assertEqual((running.state, queued.state), ("running", "queued"))
        self.crew.finish()
        self.crew.finish()  # closing the chat does it once more
        self.assertEqual([UNSTARTED in text for text in self.texts()], [False, True])
        self.assertEqual(len({row["id"] for row in self.crew.owed}), 2)
        self.assertEqual(self.saved, 1)

    def test_one_that_does_not_end_in_time_is_reported_too(self):
        job, = self.open("first")
        job.started = True
        with mock.patch("nexus_terminal.crew.CLOSING", .1):
            self.crew.finish()
        self.assertIn(STOPPED, self.texts()[0])
        self.release(job)
        self.crew.finish()
        self.assertEqual(len(self.texts()), 1)

    def test_the_end_is_waited_for_once(self):
        """The turn and the chat both close the helpers."""
        job, = self.open("first")
        with mock.patch("nexus_terminal.crew.CLOSING", .4), mock.patch.object(job.thread, "join", wraps=job.thread.join) as join:
            self.crew.finish()
            self.assertTrue(join.called)
            join.reset_mock()
            self.crew.finish()
            join.assert_not_called()

    def test_asking_again_says_what_is_known_about_a_report(self):
        first, = self.open("first")
        self.assertFalse(self.call({}, "collect"))  # still at work, so the answer waits
        self.crew.waiters.clear()
        self.release(first)
        self.assertIn("report of", self.call({}, "collect")[0][1])
        for _ in range(2):  # sent, and nobody knows whether it arrived
            text = self.call({}, "collect")[0][1]
            self.assertIn(first.id, text)
            self.assertIn("Do not hand the same work over again", text)
            self.assertNotIn("every report was delivered", text)
        self.assertIn("report of", self.call({"ids": [first.id]}, "collect")[0][1])
        self.crew.owed.clear()  # the client went on with it
        self.assertIn("every report was delivered", self.call({}, "collect")[0][1])

    def test_a_failed_save_loses_neither_the_note_nor_the_cleaning_up(self):
        job, = self.open("first")
        job.started, closed = True, []
        self.crew.seats.append(SimpleNamespace(pool=SimpleNamespace(close=lambda force: closed.append(force))))
        self.crew.record(self.crew.owed, mock.Mock(side_effect=ConfigError("busy")))
        with mock.patch("nexus_terminal.crew.CLOSING", .1), self.assertRaises(ConfigError):
            self.crew.finish()
        self.assertEqual((len(self.texts()), closed), (1, [True]))

    def test_a_delivered_report_is_not_noted_again(self):
        first, = self.open("first")
        self.release(first)
        self.call({}, "collect")
        self.crew.arrived(None)
        self.crew.owed.clear()
        self.crew.finish()
        self.assertEqual(self.texts(), [])

    def test_a_helper_that_got_no_client_because_of_the_stop_did_not_crash(self):
        started = threading.Event()

        def work(job):
            started.set()
            job.stop.wait(60)
            raise KeyboardInterrupt
        self.crew._work = work
        self.open("first")
        self.assertTrue(started.wait(16))
        self.crew.finish()
        self.assertIn(UNSTARTED, self.texts()[0])
        self.assertNotIn("unexpectedly", self.texts()[0])


if __name__ == "__main__":
    unittest.main()
