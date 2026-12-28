"""Outcomes of a single task with more than one prompt, using the offline client."""
from __future__ import annotations

from unittest import mock

from nexus_desktop.tests.test_finished_answers import ANSWER, Answers
from nexus_terminal import workers
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal
from nexus_terminal.transport import Clock


class WorkerOutcomes(Answers):
    def followup(self, second, *, fail_after_answer=False):
        """A new prompt arrives as the first ends. Saving its predecessor can fail after recording it."""
        self.state(claude={"text": ANSWER, "then": second})
        w = self.begin()
        session = w.session
        incoming, answered, notify = Journal.incoming, session.answered, session.notify
        sent, results, recorded = [], [], []

        def once(journal, close=False):
            if close and not sent:
                sent.append(journal.enqueue("Check the other file."))
            return incoming(journal, close)

        def save(provider, text):
            recorded.append(text)
            shown = answered(provider, text)
            if fail_after_answer and len(recorded) == 1:
                raise ConfigError("The answer was recorded before the save failed.")
            return shown

        def heard(event, **data):
            if event == "result":
                results.append(data["result"])
            return notify(event, **data)

        with mock.patch.object(Journal, "incoming", once), mock.patch.object(session.pool, "on_answer", save), \
                mock.patch.object(session, "notify", heard):
            self.ask("claude", "Check the first file.")
        self.assertEqual(recorded, [ANSWER])
        result, = results
        self.assertEqual(self.shown(ANSWER), 1 if not result.ok else 2)
        self.assertEqual("claude" in session.pool.hot, result.ok)
        self.assertEqual(result.usage["output"], 9 * len(self.turns("claude")))
        return result

    def test_a_failed_save_after_recording_does_not_emit_the_answer_twice(self):
        result = self.followup({"text": "NOT-STARTED"}, fail_after_answer=True)
        self.assertIsInstance(result.error, ConfigError)
        self.assertEqual(len(self.turns("claude")), 1)
        self.assertEqual(self.recorded(ANSWER), 1)

    def test_only_the_second_of_two_identical_answers_has_the_wrong_request_id(self):
        receive = Clock.receive
        seen = []

        def other_id(clock, pipe):
            event = receive(clock, pipe)
            if event and event.get("type") == "result":
                if seen:
                    event["user_message_uuids"] = ["another-request"]
                seen.append(event)
            return event

        with mock.patch.object(Clock, "receive", other_id):
            result = self.followup({"text": ANSWER})
        self.assertEqual(len(seen), 2)
        self.assertFalse(result.ok)
        self.assertEqual(result.retract, ANSWER)
        self.assertEqual(self.recorded(ANSWER), 1)

    def test_finishing_again_never_counts_or_closes_the_same_response_twice(self):
        finish = workers._Run.finish

        def twice(run, pool):
            finish(run, pool)
            with mock.patch.object(run.clock.crew, "finish") as cleanup:
                finish(run, pool)
                cleanup.assert_not_called()

        with mock.patch.object(workers._Run, "finish", twice):
            result = self.followup({"text": ANSWER})
        self.assertTrue(result.ok)
        self.assertEqual((result.earlier, result.text), ([ANSWER], ANSWER))
        self.assertEqual(self.recorded(ANSWER), 2)
