"""Only temporary test programs are replaced. Looking for a new version must never start a model."""
from unittest import mock

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import planner, providers


class CatalogReplacement(DesktopFixture):
    def replace_codex(self):
        script = self.bin / "codex.py"
        text = script.read_text(encoding="utf-8")
        script.write_text(text.replace("gpt-mid", "gpt-replacement"), encoding="utf-8")

    def lists(self):
        return [c for c in self.calls("codex") if c["args"] == ["debug", "models"]]

    def test_queued_request_returns_to_editor_if_the_program_changed_even_after_a_refresh(self):
        w = self.launch("codex")
        owner = object()
        self.assertTrue(w.writers.claim(owner, w.session.workdir))
        try:
            self.send("Queued request")
            self.wait(lambda: w.state == "queued")
            self.replace_codex()
            w.refresh_provider("codex", True)
            self.wait(lambda: not w.fetching)
        finally:
            w.writers.finish(owner)
        self.idle()
        self.assertFalse(self.turns())
        self.assertIsNone(w.session.pending)
        self.assertEqual(w.composer.editor.toPlainText(), "Queued request")
        self.send("Queued request")
        self.idle()
        self.assertEqual(w.activity.answers[-1]["model"], "gpt-replacement")
        self.assertEqual(len(self.turns("codex")), 1)

    def test_next_request_uses_the_replacement_without_polling_the_cli_on_every_message(self):
        w = self.launch("codex")
        self.assertEqual(len(self.lists()), 1)
        self.send("First")
        self.idle()
        self.assertEqual(len(self.lists()), 1)
        self.replace_codex()
        self.send("Next")
        self.idle()
        self.assertEqual(w.activity.answers[-1]["model"], "gpt-replacement")
        self.assertIn("gpt-replacement", [m.name for m in w.catalogs["codex"]])
        self.assertEqual(w.session.prepare("One more", {}).stages[0].model, "gpt-replacement")
        self.assertEqual(len(self.lists()), 2)
        self.assertFalse(self.calls("agy") or self.calls("claude"))

    def test_manual_refresh_checks_the_new_program_and_shares_the_catalog(self):
        w = self.launch("codex")
        self.replace_codex()
        with mock.patch.object(providers, "probe", wraps=providers.probe) as probe:
            w.refresh_provider("codex", True)
            self.idle()
        probe.assert_called_once_with("codex", w.session.cwd, refresh=True)
        page = w.create_chat(str(self.project))
        w.pages.addWidget(page)
        for session in (w.session, page.session):
            with self.assertRaises(planner.PlanError):
                session.prepare("Pinned", {"provider": "codex", "model": "gpt-mid"})
            self.assertEqual(session.prepare("Automatic", {}).stages[0].model, "gpt-replacement")
        self.assertEqual(len(self.lists()), 2)
        self.assertFalse(self.turns())

    def test_refresh_during_a_turn_leaves_the_running_client_alone(self):
        self.state(codex={"mode": "hang"})
        w = self.launch("codex")
        self.send("Wait here")
        self.wait(lambda: w.accept and self.turns("codex"))
        process = w.session.pool.hot["codex"].pipe.proc
        self.replace_codex()
        w.refresh_provider("codex", True)
        self.wait(lambda: not w.fetching)
        self.assertIn("gpt-replacement", [m.name for m in w.catalogs["codex"]])
        self.assertIsNone(process.poll())
        w.stop()
        self.idle()
