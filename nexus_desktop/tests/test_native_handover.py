"""Subagent status can travel with public work. The agent itself stays with its client."""
import unittest

from nexus_desktop import handover, room
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_codex_child_turns import SPAWN, edit, end, start
from nexus_terminal import team


class NativeContext(unittest.TestCase):
    def test_unfinished_work_and_public_paths_only(self):
        event = {"provider": "claude", "native": {"unconfirmed": 1, "internal_id": "private-id",
                 "files": [r"C:\private-dir\rates.py", "PGPASSWORD=private-value"]}}
        turn = {"request": "Adjust the rate.", "stopped": True, "by_user": True, "answers": [],
                "events": [(0, "native", event),
                           (0, "native", {"provider": "agy", "private": True, "native": {"files": ["private.py"]}}),
                           (0, "step", {"output": "private-tool"})]}
        for text in (handover.recap([turn], 1), room.recall({"turn": 1}, [(1, turn)]),
                     handover.snapshot("", {1: turn}, {"request": "What changed?"}, role="code")):
            self.assertIn("unconfirmed", text)
            self.assertIn("rates.py", text)
            self.assertNotIn("private", text)
            self.assertNotIn("Continue the interrupted task", text)
        self.assertEqual(room.subwork({**turn, "hidden": True}), "")
        self.assertEqual(room.subwork({"events": [(0, "native", {"native": {"completed": True}})]}), "")
        self.assertNotIn("rates.py", handover.snapshot("", {1: turn}, {}, role="review"))


class NativeSwitch(ChoiceFixture):
    def test_change_main_after_restart_carries_confirmed_work_once(self):
        w = self.launch("codex", "claude")
        w.save(lambda data: edit_preferences(data, history=True))
        self.state(codex={"events": [SPAWN, start(), edit("prices.py"), end()]})
        self.send("Update pricing", provider="codex")
        self.idle()
        sid = w.active_id
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.send("Which work is complete?", provider="claude")
        self.idle()
        prompt = self.turns("claude")[-1]["prompt"]
        self.assertEqual(prompt.count("Reports of its own subagents"), 1)
        self.assertIn('"completed": 1', prompt)
        self.assertIn("prices.py", prompt)
        self.send("Thanks", provider="claude")
        self.idle()
        self.assertNotIn("Reports of its own subagents", self.turns("claude")[-1]["prompt"])

    def test_helper_native_edits_reach_a_replacement_writer(self):
        w = self.launch("claude", "codex", "agy")
        w.save(lambda data: edit_preferences(data, history=True))
        w.save(lambda data: team.set_main(data, provider="claude"))
        w.save(lambda data: team.set_helper(data, "code", provider="codex", policy="always"))
        task = {"role": "code", "task": "Review the rate."}
        self.state(claude={"handoffs": [task]}, codex={"events": [SPAWN, start(), edit("fees.py"), end()]})
        self.chat("Update rates")
        saved = Archive.read(w.session)[0][-1]
        self.assertIn("Codex helper", room.subwork(saved))
        w.save(lambda data: team.set_main(data, provider="codex"))
        w.save(lambda data: team.set_helper(data, "code", provider="agy", policy="always"))
        self.state(codex={"handoffs": [task]})
        self.chat("Continue on those files")
        prompt = self.turns("agy")[-1]["prompt"]
        self.assertIn("Reports of its own subagents", prompt)
        self.assertIn("fees.py", prompt)
        self.assertIn("same_role", prompt)
