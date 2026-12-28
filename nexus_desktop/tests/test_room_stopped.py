"""A stopped turn can have a finished answer, even when only recovery history is available."""
from unittest import TestCase

from nexus_desktop import handover, room
from nexus_desktop.tests.test_finished_answers import ANSWER, MAINS, Answers
from nexus_terminal import planner


class StoppedRoom(TestCase):
    def check_context(self, row, expected, hidden):
        pairs = [(1, row)]
        contexts = (room.recall({}, pairs), room.recall({"turn": 1}, pairs),
                    room.recall({"query": expected}, pairs), handover.shared(dict(pairs), 1, [], ""),
                    handover.snapshot("", dict(pairs), {"request": "Continue"}))
        for text in contexts:
            self.assertEqual(text.count(expected), 1, text)
            self.assertNotIn(hidden, text)
        self.assertNotIn(hidden, room.recall({"query": hidden}, pairs))

    def test_short_answer_stops_before_recovery_details(self):
        progress = handover.progress({"stopped": True, "events": [
            (0, "codex", "private draft"), (0, "codex", "Final color is blue. password=private-synthetic-data"),
            (0, handover.COMPLETE, {"messages": 1}), (0, "helper", {"task": "private assignment"})]})
        prefix = "\n".join((planner.REPLIED, "Which?", "→ Blue", planner.RESULT, ""))
        row = {"request": "Pick a color", "short": True, "stopped": True, "progress": prefix + progress}
        self.check_context(row, "Final color is blue.", "private")
        self.assertEqual(room.recent_user(row), ["Pick a color", "Blue"])
        for section in ("Helpers:\n", "Changed files: ", "To-do list:\n", "…[180 characters left out]…\n"):
            row["progress"] = progress.partition("\nLast progress:")[0] + "\n" + section + "private details"
            self.check_context(row, "Final color is blue.", "private")
        row["progress"] = "Last progress:\n" + progress
        self.assertNotIn("Final color", room.recall({"turn": 1}, [(1, row)]))

    def test_only_complete_blocks_are_answers_when_the_next_part_stops(self):
        row = {"request": "Pick a color", "stopped": True, "events": [
            (0, "codex", "Draft A"), (0, "codex", "First part"), (0, "step", {"output": "private"}),
            (0, "codex", "Second part"), (0, handover.COMPLETE, {"messages": 2}),
            (0, "", "Change it"), (0, "codex", "Draft B")]}
        full = room.recall({"turn": 1}, [(1, row)])
        self.assertEqual(full.count("Codex completed answer"), 2)
        self.assertEqual(full.count("Codex progress"), 2)
        self.assertLess(full.index("First part"), full.index("Second part"))
        summary = handover.shared({1: row}, 1, [], "")
        self.assertIn("Codex completed answer: Second part", summary)
        self.assertIn("Codex progress: Draft B", summary)
        for text in (room.recall({}, [(1, row)]), handover.snapshot("", {1: row}, {})):
            self.assertIn("Second part", text)
            self.assertNotIn("Draft B", text)


class StoppedChat(Answers):
    def test_reopen_and_switch_after_answer_while_helper_was_running_without_full_history(self):
        for main in MAINS:
            with self.subTest(main=main):
                w = self.waiting(main, history=False)
                w.stop()
                self.idle()
                self.assertIn(ANSWER, w.session.history[-1][1])
                w = self.reopen()
                w.session.room = {"enabled": True, "note": ""}
                other = self.other(main)
                self.state(**{other: {"handoffs": [{"recall": {"turn": 1}}, {"recall": {"query": ANSWER}}]}})
                prompt = self.ask(other)
                self.assertEqual(prompt.count(ANSWER), 1)
                results = [c["report"] for c in self.calls(other) if "recall" in c]
                self.assertEqual([s.count(ANSWER) for s in results[-2:]], [1, 1])
                w.close()
