"""A second prompt in the same task has its own answer and can fail independently."""
from __future__ import annotations

import threading
from unittest import mock

from nexus_desktop.tests.test_finished_answers import ANSWER, MAINS, Answers
from nexus_terminal.sessions import Journal
from nexus_terminal.transport import Clock


class Responses(Answers):
    def two_prompts(self, main, second, *, expire=False):
        """An addition reaches the inbox just as the first prompt ends, before the route closes."""
        self.state(**{main: {"text": ANSWER, "then": second}})
        w = self.begin()
        incoming, receive = Journal.incoming, Clock.receive
        added, expired = [], threading.Event()
        before = len(self.turns(main))

        def once(journal, close=False):
            if close and not added:
                added.append(journal.enqueue("Do the same for the second file."))
            return incoming(journal, close)

        def limit(clock, pipe):
            if expired.is_set():
                clock.deadline = 0
            return receive(clock, pipe)

        with mock.patch.object(Journal, "incoming", once), mock.patch.object(Clock, "receive", limit):
            self.send("Check the first file.", provider=main)
            self.wait(lambda: len(self.turns(main)) == before + 2)
            if expire:
                self.wait(lambda: self.shown("SECOND-STARTED"))
                process = w.session.pool.hot[main].pipe.proc
                expired.set()
            self.idle()
        if expire:
            self.assertTrue(w.session.retryable)
            self.assertIsNotNone(process.poll())
            self.assertNotIn(main, w.session.pool.hot)
        return w

    def test_timeout_closes_the_second_prompt_before_retry(self):
        for main in MAINS:
            with self.subTest(main):
                w = self.two_prompts(main, {"text": "TOO-LATE", "update": "SECOND-STARTED", "delay": 12}, expire=True)
                self.state(**{main: {"text": "RETRY-OK"}})
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.state == "running")
                if w.prompt:
                    w.prompt.yes.click()
                self.idle()
                self.assertFalse(w.session.retryable)
                self.assertEqual([self.recorded(t) for t in (ANSWER, "RETRY-OK", "TOO-LATE")], [1, 1, 0])
                w.close()

    def test_same_words_in_two_answers_survive_restart_and_handoff(self):
        for main in MAINS:
            with self.subTest(main):
                self.two_prompts(main, {"text": ANSWER})
                self.assertEqual((self.shown(ANSWER), self.recorded(ANSWER)), (2, 2))
                self.state()
                w = self.reopen()
                self.assertEqual((self.shown(ANSWER), self.recorded(ANSWER)), (2, 2))
                self.assertEqual(self.ask(self.other(main)).count(ANSWER), 2)
                w.close()

    def test_unmatched_claude_result_is_not_an_answer_or_progress(self):
        for plain in (True, False):
            with self.subTest(plain=plain):
                self.state(claude={"mode": "mismatch", "plain_end": plain, "text": "UNRELATED-RESULT"})
                w = self.begin()
                self.ask("claude", "Check the file.")
                self.assertTrue(w.session.retryable)
                self.assertEqual((self.shown("UNRELATED-RESULT"), self.recorded("UNRELATED-RESULT")), (0, 0))
                self.state()
                w = self.reopen()
                self.assertNotIn("UNRELATED-RESULT", self.ask("codex"))
                w.close()
