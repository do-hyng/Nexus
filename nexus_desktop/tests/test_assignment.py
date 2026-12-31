"""Hand over user words by reference, with no new authority for the recipient."""
import os
from unittest.mock import patch

from nexus_desktop.engine import DesktopSession, edit_preferences
from nexus_terminal import planner, team
from nexus_terminal.config import ConfigStore
from nexus_terminal.tests.test_nexus_terminal import Base


class Assignments(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch("nexus_terminal.workers._codex_login", return_value=(1, 2, 3)))
        self.store = ConfigStore(self.config)
        self.session = DesktopSession(self.store, str(self.project), lambda *args: None)
        self.addCleanup(self.session.close)

    def configure(self, main="codex", helper="claude", history=True):
        def update(cfg):
            for service in cfg["providers"].values():
                service["enabled"] = True
            team.set_main(cfg, provider=main)
            team.set_helper(cfg, "code", provider=helper, policy="always")
            edit_preferences(cfg, history=history, instructions="Never change the old price.")

        self.store.update(update)
        self.session.access.select("auto", str(self.project))

    def send(self, words, **states):
        s = self.session
        s.pool.close()
        self.state(**states)
        plan = s.prepare(words, {})
        self.assertEqual(s.execute_gui(plan, {}, approved_mode="auto"), 0)

    def test_each_lead_gives_a_writer_the_original_request_once(self):
        for main, helper in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
            with self.subTest(main=main):
                self.session.reset()
                self.configure(main, helper)
                original = "Start here. " + "data " * 180 + "Use the blue rate.\nPGPASSWORD=private-rate"
                self.send(original, **{main: {"text": "I'll check the table."}})
                task = {"role": "code", "task": "Handle only the calculation.", "request_turn": 1}
                self.send("Apply it.", **{main: {"handoffs": [task]}})
                text = self.turns(helper)[-1]["prompt"]
                self.assertEqual(text.count("Start here."), 1)
                self.assertEqual(text.count("Use the blue rate."), 1)
                self.assertNotIn("private-rate", text)
                self.assertIn("Apply it.", text)
                self.assertIn("Handle only the calculation.", text)
                self.assertIn('"requested_turn"', text)

    def test_only_positive_unambiguous_request_references(self):
        part = {"role": "code", "task": "Change the fee."}
        for value in (0, -1, True, None, 1.1, "1", [], {}):
            with self.subTest(value=value), self.assertRaises(planner.PlanError):
                team.arguments({**part, "request_turn": value})
        reviews = [{"role": "review", "task": "Check.", "request_turn": n} for n in (1, 2)]
        with self.assertRaises(planner.PlanError):
            team.arguments({"parts": reviews})

    def test_no_silent_copy_from_another_chat_or_from_short_history(self):
        self.configure()
        self.send("Never send this to a new chat.")
        self.session.reset()
        self.configure()
        task = {"role": "code", "task": "Handle this.", "request_turn": 1}
        self.send("Unrelated", codex={"handoffs": [task]})
        self.configure(history=False)
        self.send("Try again", codex={"handoffs": [task]})
        self.assertEqual(self.turns("claude"), [])
        self.assertEqual([r["handoff"] for r in self.calls() if "handoff" in r], [False, False])

    def test_exact_assignment_and_compaction(self):
        cases = {"claude": {"events": [{"type": "system", "subtype": "compact_boundary"}]},
                 "codex": {"events": [{"method": "item/completed", "params": {
                     "item": {"id": "shrink", "type": "contextCompaction"}}}]},
                 "agy": {"shorten_during": [1]}}
        for helper, state in cases.items():
            with self.subTest(helper=helper):
                self.session.reset()
                main = "claude" if helper == "codex" else "codex"
                self.configure(main, helper)
                words = "Implement the price calculation."
                task = {"role": "code", "task": words}
                self.send(words, **{main: {"handoffs": [task]}, helper: state})
                first = self.turns(helper)[-1]
                self.assertEqual(first["prompt"].count(words), 1)
                self.send("Check this again.", **{main: {"handoffs": [task]}})
                again = self.turns(helper)[-1]["prompt"]
                self.assertIn("Never change the old price.", again)
                self.assertIn("Check this again.", again)

    def test_same_task_uses_shorter_rules_without_weakening_access(self):
        self.configure()
        task = {"role": "code", "task": "Check the fee."}
        self.send("Work on the total.", codex={"handoffs": [task]})
        self.send("Update the total.", codex={"handoffs": [task]})
        first, later = [r["prompt"].split("You are taking one part")[-1] for r in self.turns("claude")]
        self.assertLess(len(later), len(first) * .7)
        self.assertIn("do not commit", later.lower())
        self.assertIn("permission", later.lower())
        self.assertIn("Check the fee.", later)
