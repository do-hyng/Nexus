"""A stopped turn can have a finished answer, even when only recovery history is available."""
from unittest import TestCase

from nexus_desktop import handover, room
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_delivery import CODE
from nexus_desktop.tests.test_finished_answers import ANSWER, MAINS, Answers
from nexus_terminal import planner, team


class StoppedRoom(TestCase):
    def check_context(self, row, expected, hidden):
        pairs = [(1, row)]
        contexts = (room.recall({}, pairs), room.recall({"turn": 1}, pairs),
                    room.recall({"query": expected}, pairs),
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
        summary = handover.recap([row], 1)
        self.assertIn("Codex answered: First part\n\nSecond part\nAdded during the task: Change it", summary)
        self.assertIn("Last progress:\nDraft A\nDraft B", summary)
        for text in (room.recall({}, [(1, row)]), handover.snapshot("", {1: row}, {})):
            self.assertIn("Second part", text)
            self.assertNotIn("Draft B", text)


class StoppedChat(Answers):
    def test_a_declined_hand_off_counts_but_a_withdrawn_card_does_not(self):
        for history, stop, decline in ((True, False, True), (False, False, True), (True, True, True),
                                       (False, True, True), (True, True, False)):
            with self.subTest(history=history, stop=stop, decline=decline):
                self.state(claude={"handoffs": [CODE], "delay": 12 if stop else 0})
                w = self.begin(history=history)
                w.save(lambda d: team.set_helper(d, "code", provider="codex", policy="always"))
                self.access("manual")
                before = len(self.handoffs())
                self.send("Write a parser", provider="claude")
                card = self.inline(ToolPrompt)
                if decline:
                    card.no.click()
                    self.wait(lambda: len(self.handoffs()) > before)
                    self.assertIn("The user declined", self.handoffs()[-1]["report"])
                if stop:
                    w.stop()
                self.idle()
                self.assertFalse(self.turns("codex"))
                w = self.reopen()
                self.state(agy={"handoffs": [{"recall": {"turn": 1}}]})
                prompt = self.ask("agy")
                report = [c["report"] for c in self.calls("agy") if "recall" in c][-1]
                for text in (prompt, report):
                    self.assertEqual(text.count(room.BLOCKED), int(decline), text)
                w.close()

    def test_declining_before_stop_survives_reopen_recall_and_takeover(self):
        for main in MAINS:
            for history, confirmed in ((True, True), (False, True), (False, False)):
                with self.subTest(main=main, history=history, confirmed=confirmed):
                    self.state(**{main: {"mode": "ask", "tells_refusal": confirmed, "silent": False, "delay": 15}})
                    w = self.begin(history=history)
                    self.access("manual")
                    self.send("Check the date", provider=main)
                    self.inline(ToolPrompt).no.click()
                    marked = sum(kind == "blocked" for _, kind, _ in w.session.chat_events)
                    if confirmed:
                        self.wait(lambda: any(kind == "step" and data["step"]["state"] == "denied"
                                             for _, kind, data in w.session.chat_events))
                    w.stop()
                    self.idle()
                    self.assertEqual(marked, 1)
                    w = self.reopen()
                    other = self.other(main)
                    self.state(**{other: {"handoffs": [{"recall": {"turn": 1}}]}})
                    prompt = self.ask(other)
                    report = [c["report"] for c in self.calls(other) if "recall" in c][-1]
                    for text in (prompt, report):
                        self.assertEqual(text.count(room.BLOCKED), 1, text)
                        self.assertNotIn("Get-Date", text)
                    w.close()

    def test_reopen_and_switch_after_answer_while_helper_was_running_without_full_history(self):
        for main in MAINS:
            with self.subTest(main=main):
                w = self.waiting(main, history=False)
                w.stop()
                self.idle()
                self.assertIn(ANSWER, w.session.history[-1][1])
                w = self.reopen()
                other = self.other(main)
                self.state(**{other: {"handoffs": [{"recall": {"turn": 1}}, {"recall": {"query": ANSWER}}]}})
                prompt = self.ask(other)
                self.assertEqual(prompt.count(ANSWER), 1)
                results = [c["report"] for c in self.calls(other) if "recall" in c]
                self.assertEqual([s.count(ANSWER) for s in results[-2:]], [1, 1])
                w.close()
