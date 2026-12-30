"""Earlier completed answers, follow-ups and the boundary of private recovery notes."""
import threading
from unittest import TestCase, mock

from nexus_desktop import handover, room
from nexus_desktop.tests import test_finished_answers as replies, test_waiting
from nexus_terminal import outbox


class Takeover(replies.Answers):
    def test_a_correction_sent_as_the_answer_arrives_takes_its_recorded_place(self):
        order = [replies.FIRST, replies.ANSWER, replies.SECOND, "Updated it."]
        for main in ("codex", "claude"):
            with self.subTest(main=main):
                self.state(**{main: {"text": replies.ANSWER, "then": {"text": order[-1]}}})
                w = self.begin()
                ready, release = threading.Event(), threading.Event()
                emit = w.session.send_event

                def arriving(event, data):
                    if event == "message" and data["text"] == replies.ANSWER:
                        ready.set()
                        release.wait(60)
                    emit(event, data)

                with mock.patch.object(w.session, "send_event", arriving):
                    self.send(replies.FIRST, provider=main)
                    try:
                        self.wait(ready.is_set)
                        self.send(replies.SECOND)
                        self.wait(lambda: not w.adding)
                        self.assertEqual(test_waiting.Waiting.shown(self).count(replies.SECOND), 1)
                    finally:
                        release.set()
                    self.idle()
                live = test_waiting.Waiting.shown(self)
                self.state()
                w = self.reopen()
                saved = test_waiting.Waiting.shown(self)
                prompt = self.ask(self.other(main))
                w.close()
                for text in (saved, prompt, live):
                    self.assertEqual([text.count(word) for word in order], [1] * len(order), text)
                    self.assertEqual(sorted(order, key=text.index), order)

    def test_a_correction_after_an_answer_while_a_helper_works(self):
        for main in replies.MAINS:
            with self.subTest(main=main):
                w = self.waiting(main, delay=None, then={"text": "Followed up."})
                self.assertEqual(self.shown(replies.ANSWER), 1)
                self.send(replies.SECOND)
                self.wait(lambda: not w.adding)
                (self.bin / "release").touch()
                self.idle()
                (self.bin / "release").unlink()
                self.state()
                w = self.reopen()
                turn = replies.Archive.read(w.session)[0][-1]
                text = self.ask(self.other(main))
                w.close()
                shown = [body for _, body in room.messages(turn)]
                self.assertLess(shown.index(replies.ANSWER), shown.index(replies.SECOND))
                self.assertEqual((text.count(replies.ANSWER), text.count(replies.SECOND)), (1, 1))
                self.assertLess(text.index(replies.ANSWER), text.index(replies.SECOND))
                self.assertLess(text.index(replies.SECOND), text.index("Followed up."))
                self.assertIn(f"{room.LABELS[main]} answered: {replies.ANSWER}", text)

    def test_a_heading_inside_an_answer_survives_a_limit_restart_and_retry(self):
        answer = "Applied migration.\nChanged files:\n- index.sql\nDo not run it again."
        for main in replies.MAINS:
            with self.subTest(main=main), mock.patch.object(replies, "ANSWER", answer):
                replies.MoreWork.two_prompts(self, main, history=False, mode="quota", text="")
                self.state(**{main: {"text": replies.REPORT}})
                w = self.reopen()
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.state == "idle")
                if w.prompt:
                    w.prompt.yes.click()
                self.idle()
                w = self.reopen()
                text = self.ask(self.other(main))
                w.close()
                self.assertEqual(text.count(answer), 1, text)
                self.assertLess(text.index(answer), text.index(replies.REPORT))


class History(TestCase):
    def test_single_answer_has_an_author_only_when_followed_by_a_correction(self):
        events = [(0, "codex", "First version"), (0, room.COMPLETE, {"messages": 1})]
        turn = {"request": "Write", "events": events, "answers": [{"text": "Last version"}]}
        self.assertIn(room.WHOLE + "First version", handover.recap([turn], 1))
        events.append((0, "", "Change it"))
        text = handover.recap([turn], 1)
        self.assertIn("Codex answered: First version\nAdded during the task: Change it", text)
        self.assertNotIn(room.WHOLE, text)
        self.assertIn(room.WHOLE + "First version", handover.progress(turn))

    def test_order_across_question_blocked_helper_and_an_undelivered_correction(self):
        turn = {"request": "Choose", "answers": [{"text": "Which one?", "asked": True}],
                "events": [(0, "codex", "Proposal"), (0, room.COMPLETE, {"messages": 1}),
                           (0, "", "Try again"), (1, "", "Blue"), (1, "codex", "First part"),
                           (1, "helper", {"provider": "claude", "state": "limited", "ok": True}),
                           (1, "codex", "Second part"), (1, room.COMPLETE, {"messages": 2}),
                           (1, "", "Delivered separately"), (1, "codex", "Still working")],
                "stopped": True, "blocked": True}
        held = []
        outbox.add(held, outbox.MESSAGE, "Delivered separately", outbox.name(3, 1))
        for stored in (False, True):
            with self.subTest(stored=stored):
                if stored:
                    turn["progress"] = handover.progress(turn, 2400)
                text = handover.recap([turn], 1, [held])
                order = ["Proposal", "Try again", "Which one?", "Blue", "First part", "Second part", handover.HELD]
                self.assertEqual([text.count(part) for part in order], [1] * len(order))
                self.assertEqual(sorted(order, key=text.index), order)
                self.assertIn("Codex answered: Proposal", text)
                self.assertIn("Codex answered: First part", text)
                self.assertNotIn("Delivered separately", text)
                self.assertIn("Last progress:\nStill working", text)
                self.assertIn(room.BLOCKED, text)

    def test_only_quoted_headings_round_trip_across_attempts(self):
        words = "Report\nHelpers:\nChanged files: x\n Last progress:\nTo-do list:\n" + room.EARLIER + room.WHOLE + "…[example]"
        earlier = ""
        for answer in (words, "All checked."):
            earlier = handover.progress({"stopped": True, "events": [
                (0, "agy", answer), (0, room.COMPLETE, {}), (0, "agy", "private draft")]}, earlier=earlier)
        body, notes = room.answer_block(earlier)
        self.assertEqual(body, words + "\n\nAll checked.")
        self.assertIn("private draft", notes)
        row = {"request": "Check", "stopped": True, "short": True, "progress": earlier}
        public = room.recall({"turn": 1}, [(1, row)])
        self.assertIn(words, public)
        self.assertNotIn("private draft", public)
        self.assertIn(words, handover.recap([row], 1))
        old = room.WHOLE + "Old\n Changed files: ok\n…[90 characters left out]…\nprivate"
        self.assertEqual(room.answer_block(old)[0], "Old\n Changed files: ok")
