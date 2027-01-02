"""The same model can lead Nexus or work on its own in the same chat."""
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_failed_lookup import PICKED
from nexus_desktop.tests.test_helpers import CODE
from nexus_terminal import lead, team


class NexusMode(ChoiceFixture):
    def tools(self, name):
        return {t["name"] if isinstance(t, dict) else t for t in self.connections(name)[-1]["tools"]}

    def configure(self, name):
        def defaults(cfg):
            team.set_main(cfg, provider=name, model=model, effort=effort)
            team.set_helper(cfg, "code", policy="always", provider="claude" if name != "claude" else "codex")

        model, effort = PICKED[name]
        w = self.launch(*PICKED)
        w.save(defaults)
        return w

    def test_direct_models_can_search_without_the_configured_helper_roles(self):
        for name, (model, effort) in PICKED.items():
            with self.subTest(name=name):
                self.state(**{name: {"handoffs": [{"recall": {}}]}})
                w = self.configure(name)
                self.pick((name, model), effort, "auto")
                self.chat("Check the previous request.")
                self.assertTrue(w.session.capture[-1]["ok"])
                self.assertEqual([c["recall"] for c in self.calls(name) if "recall" in c], [True])
                self.assertEqual(self.tools(name), {team.RECALL})
                self.assertNotIn("always gives this work to a helper", self.heard(name))
                self.assertEqual(team.helper_choice(w.cfg, "code")["policy"], "always")
                w.close()

    def test_direct_messages_are_verbatim_with_only_title_instructions_at_startup(self):
        for name, (model, effort) in PICKED.items():
            with self.subTest(name=name):
                self.state(**{name: {"text": "OK"}})
                w = self.configure(name)
                self.pick((name, model), effort, "auto")
                for text in ("지금 넥서스 리뷰해줘", "다시해줘"):
                    self.chat(text)
                    call = self.turns(name)[-1]
                    self.assertEqual(call["prompt"], text)
                    self.assertEqual(self.heard(name).strip(), lead.AGY_TITLE if name == "agy" else lead.TITLE)
                self.assertEqual(len({c["sid"] for c in self.turns(name)}), 1)
                self.assertEqual(self.tools(name), {team.RECALL})
                w.close()

    def test_switching_to_nexus_and_back_on_the_same_model(self):
        for name, (model, effort) in PICKED.items():
            with self.subTest(name=name):
                self.state()
                w = self.configure(name)
                self.pick((name, model), effort, "auto")
                sid = self.chat("First, inspect the current design.")
                before = self.tools(name)
                self.pick((None, None), None, "auto")
                self.assertEqual(self.chat("Use the configured roles."), sid)
                self.assertTrue(w.session.capture[-1]["ok"])
                self.assertTrue(set(team.TOOLS) <= self.tools(name))
                self.assertIn("always gives this work to a helper", self.heard(name))
                self.pick((name, model), effort, "auto")
                self.assertEqual(self.chat("Continue alone."), sid)
                self.assertTrue(w.session.capture[-1]["ok"])
                self.assertEqual(before, {team.RECALL})
                self.assertNotIn("always gives this work to a helper", self.heard(name))
                w.close()

    def test_direct_models_keep_their_own_subagents(self):
        for name in ("codex", "claude"):
            with self.subTest(name=name):
                self.state(**{name: {"subagents": True, "text": "Done."}})
                w = self.configure(name)
                model, effort = PICKED[name]
                self.pick((name, model), effort, "manual" if name == "codex" else "auto")
                self.send("Use your own subagent.")
                if name == "codex":
                    self.wait(lambda: w.prompt is not None)
                    w.prompt.yes.click()
                self.idle()
                self.assertTrue(w.session.capture[-1]["ok"])
                self.assertIn("child.py", w.session.capture[-1]["files"])
                self.assertEqual(self.tools(name), {team.RECALL})
                w.close()

    def test_reopening_a_direct_choice_blocks_a_remembered_codex_tool(self):
        self.state()
        self.configure("codex")
        sid = self.chat("Check the design.")
        self.assertIn(team.TOOL, self.tools("codex"))
        self.pick(("codex", "gpt-top"), "high", "auto")
        # Codex remembers its original tools when it resumes this thread.
        self.state(codex={"handoffs": [CODE], "text": "Done."})
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.assertEqual(self.look()[0], ("codex", "gpt-top"))
        self.assertEqual(self.chat("Continue alone."), sid)
        self.assertTrue(w.session.capture[-1]["ok"])
        self.assertEqual([row["handoff"] for row in self.calls("codex") if "handoff" in row], [False])
        self.assertFalse(self.turns("claude"))

    def test_retry_keeps_the_original_mode_even_when_the_model_is_the_same(self):
        self.state(codex={"mode": "quota"})
        w = self.configure("codex")
        self.pick(("codex", "gpt-top"), "high", "auto")
        self.chat("Check the design.")
        self.assertTrue(w.session.retryable)
        self.pick((None, None), None, "auto")
        self.state()
        w.chat.retry()
        self.wait(lambda: w.state == "idle" or w.prompt)
        if w.prompt:
            w.prompt.accept()
        self.idle()
        self.assertTrue(w.session.capture[-1]["ok"])
        self.assertEqual(self.tools("codex"), {team.RECALL})
        self.assertNotIn("always gives this work to a helper", self.heard("codex"))
        self.chat("Now use the configured roles.")
        self.assertIn(team.TOOL, self.tools("codex"))

    def test_nexus_can_use_a_second_model_on_the_same_service(self):
        self.state(codex={"handoffs": [CODE], "text": "Done."})
        w = self.configure("codex")
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="codex", model="gpt-mini", effort="low"))
        self.chat("Implement the parser.")
        self.assertTrue(w.session.capture[-1]["ok"])
        self.assertEqual([row["model"] for row in self.turns("codex")], ["gpt-top", "gpt-mini"])
        self.assertEqual([row["handoff"] for row in self.calls("codex") if "handoff" in row], [True])
