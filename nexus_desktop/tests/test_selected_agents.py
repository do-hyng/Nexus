"""Retry and delegation keep the identity behind a model selection."""
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.tests.test_delivery import Chat, LOOK
from nexus_terminal import team


class SelectedAgents(Chat):
    def retry_with_new_default(self, origin, target, ctrl=False, model=None, original_model=None):
        w = self.launch("codex", "claude", "agy")

        def default(service, chosen=None):
            w.open_settings()
            w.settings.change_main(dict(provider=service, model=chosen, effort=None))
            w.close_settings()
            self.idle()

        default(origin, original_model)
        self.state(**{origin: {"mode": "quota"}})
        self.send("First request")
        self.idle()
        self.assertTrue(w.session.retryable)
        default(target, model)
        self.state(**{origin: {"text": "First reply", "delay": 2}})
        w.chat.retry()
        self.wait(lambda: w.prompt or w.accept)
        if w.prompt:
            w.prompt.yes.click()
        self.wait(lambda: w.accept and len(self.turns(origin)) == 2)
        self.assertEqual(w.composer.provider.choice(), (None, None))
        self.assertEqual(w.composer.provider.service(), target)
        self.assertTrue(w.chat.reserves())
        follow = "A separate request for the new default"
        w.composer.editor.setPlainText(follow)
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Return,
                       Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier)
        self.wait(lambda: len(self.turns()) == 3)
        self.idle()
        self.assertEqual([c["name"] for c in self.turns()], [origin, origin, target])
        self.assertIn(follow, self.turns()[-1]["prompt"])
        if origin != target:
            self.assertNotIn(follow, str(self.calls(origin)))

    def test_automatic_retries_codex_then_sends_to_claude(self):
        self.retry_with_new_default("codex", "claude")

    def test_ctrl_enter_changes_from_claude_to_antigravity(self):
        self.retry_with_new_default("claude", "agy", ctrl=True)

    def test_automatic_retries_antigravity_then_sends_to_codex(self):
        self.retry_with_new_default("agy", "codex")

    def test_a_new_default_model_in_the_same_service_gets_its_own_turn(self):
        self.retry_with_new_default("claude", "claude", ctrl=True, model="claude-opus-9-9")

    def test_returning_to_an_automatic_model_after_a_fixed_default(self):
        self.retry_with_new_default("claude", "claude", ctrl=True, original_model="claude-opus-9-9")

    def test_two_services_can_check_the_same_question_independently(self):
        w = self.launch("codex", "claude", "agy")
        w.save(lambda c: team.set_helper(c, "research", provider=None, policy="auto"))
        parts = [{**LOOK, "service": service} for service in ("claude", "agy")]
        self.state(codex={"handoffs": [{"parts": parts}]},
                   claude={"text": "First reading"}, agy={"text": "Second reading"})
        self.send("Compare two readings", provider="codex")
        self.idle()
        self.assertCountEqual([c["name"] for c in self.turns()], ["codex", "claude", "agy"])
        for report in ("First reading", "Second reading"):
            self.assertEqual(self.handoffs()[-1]["report"].count(report), 1)

    def test_two_models_can_check_the_same_question_but_repeats_are_merged(self):
        w = self.launch("codex", "claude")
        w.save(lambda c: team.set_helper(c, "research", provider="claude", policy="auto"))
        parts = [{**LOOK, "model": model} for model in ("small", "top", "small")]
        self.state(codex={"handoffs": [{"parts": parts}]}, claude={"text": "Reading"})
        self.send("Compare model results", provider="codex")
        self.idle()
        self.assertEqual(len(self.turns("claude")), 2)


if __name__ == "__main__":
    unittest.main()
