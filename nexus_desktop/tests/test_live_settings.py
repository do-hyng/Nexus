"""The task owns its Nexus team from Send through the last helper, including in a background chat."""
import threading
from contextlib import contextmanager
from unittest.mock import patch

from PySide6.QtWidgets import QLabel

from nexus_desktop.settings import AGENTS
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_failed_lookup import PICKED
from nexus_desktop.tests.test_helpers import CODE
from nexus_desktop.tests.test_setting_changes import pick
from nexus_terminal import team
from nexus_terminal.config import ConfigError


class LiveSettings(DesktopFixture):
    @contextmanager
    def paused(self, method="prepare"):
        session = self.win.session
        original = getattr(session, method)
        entered, go = threading.Event(), threading.Event()

        def hold(*args, **kwargs):
            entered.set()
            if not go.wait(15):
                raise AssertionError("The test did not release the task")
            return original(*args, **kwargs)

        with patch.object(session, method, hold):
            try:
                yield entered
            finally:
                go.set()

    def test_a_settings_change_during_planning_reserves_the_next_message_for_the_new_team(self):
        for main, helper, other in (("codex", "claude", "agy"), ("claude", "agy", "codex"), ("agy", "codex", "claude")):
            with self.subTest(main=main):
                self.state(**{main: {"handoffs": [CODE]}})
                w = self.launch(*PICKED)
                w.save(lambda cfg: (team.set_main(cfg, provider=main, model=None, effort=None),
                                    team.set_helper(cfg, "code", provider=helper, policy="always")))
                start = len(self.turns())
                with self.paused() as entered:
                    self.send("First request")
                    self.wait(entered.is_set)
                    w.open_settings()
                    pane = w.settings
                    self.assertEqual(pane.stack.currentIndex(), AGENTS)
                    pick(pane.main_agent.boxes["provider"], other)
                    model, effort = PICKED[other]
                    pick(pane.main_agent.boxes["model"], model)
                    pick(pane.main_agent.boxes["effort"], effort)
                    pick(pane.roles["code"][0], "off")
                    pane.side.click()
                    w.close_settings()
                    self.assertTrue(w.chat.changed_roles())
                    w.duties.prepare()
                    self.assertIn("다음 작업의 역할 분담", [v.text() for v in w.duties.findChildren(QLabel)])
                    self.assertEqual(w.chat.routing().route("Next request"), "wait")
                    w.composer.editor.setPlainText("Next request")
                    w.submit()
                    self.assertFalse(w.chat.waiting.early)
                self.idle()
                turns = self.turns()[start:]
                self.assertEqual([t["name"] for t in turns], [main, helper, other])
                self.assertIn(CODE["task"], turns[1]["prompt"])
                self.assertNotIn("Next request", str(turns[:2]))
                self.assertIn("Next request", turns[-1]["prompt"])
                self.assertEqual((turns[-1]["model"], turns[-1]["effort"]), (model, effort))
                self.assertFalse(w.chat.changed_roles())
                w.close()

    def test_a_background_helper_keeps_its_assignment_and_its_next_message_waits(self):
        self.state(codex={"handoffs": [CODE]})
        w = self.launch(*PICKED)
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="claude", policy="always"))
        chat = w.chat
        with self.paused("run_helper") as entered:
            self.send("Implement")
            self.wait(lambda: entered.is_set() and w.accept)
            w.new()
            self.wait(lambda: w.chat is not chat and w.state == "idle")
            w.open_settings(AGENTS)
            pick(w.settings.roles["code"][1].boxes["provider"], "agy")
            self.assertEqual(team.helper_choice(w.store.load(), "code")["provider"], "agy")
            self.assertEqual(chat.routing().route("New request"), "wait")
            pick(w.settings.main_agent.boxes["provider"], "agy")
            self.assertEqual(chat.composer.provider.service(), "agy")
            self.assertEqual(chat.task_service, "codex")
            w.close_settings()
            w.switch_chat(chat)
            self.send("New request")
            self.assertEqual(chat.waiting.text, "New request")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["codex", "claude", "agy"])
        self.assertIn(CODE["task"], self.turns("claude")[0]["prompt"])
        self.assertIn("New request", self.turns("agy")[0]["prompt"])

    def test_new_nexus_choices_do_not_redirect_a_direct_model(self):
        w = self.launch(*PICKED)
        with self.paused() as entered:
            self.send("Direct", provider="claude", model=PICKED["claude"][0])
            self.wait(entered.is_set)
            w.open_settings()
            pick(w.settings.main_agent.boxes["provider"], "agy")
            pick(w.settings.roles["code"][0], "off")
            w.close_settings()
            self.assertFalse(w.chat.other_model())
            self.assertEqual(w.chat.routing().route("More"), "early")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["claude"])

    def test_an_external_service_revocation_still_blocks_an_already_selected_helper(self):
        self.state(codex={"handoffs": [CODE]})
        w = self.launch(*PICKED)
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="claude", policy="always"))
        with self.paused("run_helper") as entered:
            self.send("Implement")
            self.wait(entered.is_set)
            w.open_settings()
            pick(w.settings.roles["code"][1].boxes["provider"], "agy")
            w.close_settings()
            w.store.update(lambda cfg: cfg["providers"]["claude"].update(enabled=False))
        self.idle()
        self.assertFalse(self.turns("claude"))
        self.assertFalse(self.turns("agy"))

    def test_reuse_is_opt_in_persistent_and_a_failed_save_restores_the_switch(self):
        w = self.launch(*PICKED, language="en")
        w.open_settings(AGENTS)
        switch = w.settings.reuse
        self.assertFalse(switch.isChecked())
        with patch.object(w.store, "update", side_effect=ConfigError("busy")):
            switch.click()
        self.assertFalse(switch.isChecked())
        switch.click()
        self.assertIs(w.store.load()["reuse_helpers"], True)
        w.close_settings()
        w.open_settings(AGENTS)
        self.assertTrue(w.settings.reuse.isChecked())
        w.settings.reuse.click()
        self.assertIs(w.store.load()["reuse_helpers"], False)
