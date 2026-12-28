"""Late results must not replace a new choice or address an old settings panel."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QMessageBox

from nexus_desktop import modes
from nexus_desktop.engine import Archive, available_models
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_desktop import QT
from nexus_desktop.tests.test_model_access import choose
from nexus_terminal import compatibility, providers
from nexus_terminal.config import ConfigError


class Closing(ChoiceFixture):
    def setUp(self):
        # Full access needs a project outside AppData. Close workers before removing the project.
        folder = self.enterContext(TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2], prefix=".nexus-permission-test-"))
        super().setUp()
        self.project = Path(folder)

    def test_close_warns_before_losing_a_more_restrictive_permission(self):
        w = self.launch("codex")
        sid = self.chat("One request")
        w.session.access.select("full", w.session.cwd, confirmed=True)
        w.chat.keep_choices()
        self.idle()
        self.dialog.reset_mock()
        self.dialog.return_value = QMessageBox.StandardButton.No
        with patch.object(Archive, "keep_choices", side_effect=ConfigError("disk error")) as save:
            choose(w.composer.access, "read")
            w.close()  # no event loop between the user's last choice and closing
            self.assertFalse(w.bus.closed)
            self.dialog.assert_called_once()
            self.assertIn("권한", self.dialog.call_args.args[2])
            self.assertEqual(save.call_count, 2)
            self.assertEqual(modes.mode_for(w), "read")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(self.win), "read")
        self.assertEqual(len(self.turns()), 1)

    def test_cancel_close_after_stopping_a_running_chat_restores_controls(self):
        self.state(codex={"mode": "await_addition"})
        w = self.launch("codex")
        self.send("Background")
        self.wait(lambda: w.accept and self.turns("codex") and not w.choice_writer.wanted)
        self.dialog.reset_mock()
        self.dialog.side_effect = lambda *_: (QMessageBox.StandardButton.Yes if self.dialog.call_count == 1
                                              else QMessageBox.StandardButton.No)
        try:
            with patch.object(Archive, "keep_choices", side_effect=ConfigError("disk error")):
                choose(w.composer.access, "read")
                w.close()
                self.wait(lambda: self.dialog.call_count >= 2 or w.bus.closed)
                self.idle()
                QT.processEvents()
                self.assertFalse(w.bus.closed or w.closing)
                self.assertEqual(self.dialog.call_count, 2)
                self.assertTrue(w.composer.access.isEnabled() and w.fresh.isEnabled())
                self.assertEqual(modes.mode_for(w), "read")
        finally:
            self.dialog.side_effect = None

    def test_close_waits_for_a_successful_retry_without_asking(self):
        w = self.launch("codex")
        sid = self.chat("One request")
        store, attempts = Archive.keep_choices, []

        def fail_once(*args):
            attempts.append(1)
            if len(attempts) == 1:
                raise ConfigError("busy")
            return store(*args)

        self.dialog.reset_mock()
        with patch.object(Archive, "keep_choices", fail_once):
            choose(w.composer.access, "read")
            w.close()
            self.assertTrue(w.bus.closed)
            self.assertEqual(len(attempts), 2)
        self.dialog.assert_not_called()
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(self.win), "read")


class WindowLifetime(ChoiceFixture):
    def test_startup_restore_respects_a_model_or_effort_picked_before_the_index_arrives(self):
        w = self.launch("codex")
        self.chat("Previous chat")
        choose(w.composer.access, "manual")
        self.idle()
        for model, effort in ((("codex", "gpt-top"), None), ((None, None), "high")):
            with self.subTest(model=model, effort=effort):
                w.new()
                self.idle()
                w.reload_list(auto=True)
                if effort:
                    choose(w.composer.effort, effort)
                else:
                    w.composer.provider.select_choice(model)
                self.idle()
                self.assertIsNone(w.active_id)
                self.assertEqual(self.look(), (model, effort, "auto", "auto"))

    def test_refresh_after_settings_was_destroyed_and_reopened(self):
        w = self.launch("codex")
        release = Event()

        def delayed(*args):
            release.wait(10)
            return available_models(*args)

        with patch("nexus_desktop.window.available_models", delayed):
            try:
                w.open_settings()
                w.settings.services["codex"][3].click()
                self.assertIn("codex", w.fetching)
                w.close_settings()
                QT.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                w.open_settings()
            finally:
                release.set()
            self.idle()
        self.assertTrue(w.settings.services["codex"][3].isEnabled())
        self.assertIn("1.9.0", w.settings.services["codex"][-1].text())

    def test_parked_draft_can_use_a_model_added_by_a_refresh_in_another_chat(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("codex", "claude")
        first = w.chat
        self.send("Question", provider="claude")
        self.wait(lambda: first.prompt is not None)
        w.new()
        draft = w.chat
        draft.composer.editor.setPlainText("Draft")
        w.restore(first.key)
        w.prompt.yes.click()
        self.idle()
        self.assertIsNone(draft.lane)
        future = [*w.catalogs["codex"], providers.Model("gpt-new", ("medium",))]
        with patch.object(providers, "catalog", return_value=future):
            w.open_settings()
            w.settings.services["codex"][3].click()
            self.idle()
            w.close_settings()
            self.assertIsNone(draft.lane)  # the refresh must not create idle chat workers
            w.restore(draft.key)
            self.idle()
            self.assertEqual(w.composer.editor.toPlainText(), "Draft")
            w.composer.provider.select_choice(("codex", "gpt-new"))
            w.submit()
            self.idle()
        self.assertEqual(len(self.turns("codex")), 1, w.notice_label.text())
        self.assertEqual(w.activity.answers[-1]["model"], "gpt-new")

    def test_replacement_during_catalog_read_invalidates_the_connection_too(self):
        w = self.launch("codex")
        catalog = providers.catalog

        def replace(name, folder):
            with (self.bin / "codex.py").open("a", encoding="utf-8") as f:
                f.write("\n# new client\n")
            self.state(codex={"omit": ["--stdio"]})
            return catalog(name, folder)

        w.open_settings()
        row = w.settings.services["codex"]
        with patch.object(providers, "catalog", replace):
            row[3].click()
            self.idle()
        self.assertFalse(w.states["codex"].ready)
        self.assertFalse(w.catalogs.get("codex"))
        self.assertEqual(row[2].text(), compatibility.CHANGED)
        self.assertTrue(row[-1].isHidden())
        row[3].click()
        self.idle()
        self.assertEqual(row[2].text(), compatibility.MISSING)
        self.assertIn("--stdio", row[-1].text())
        self.assertFalse(self.turns())

    def test_same_launcher_new_version_does_not_reuse_the_old_model_list(self):
        w = self.launch("codex")
        old = w.session._catalogs["codex"]
        (self.bin / "codex.version").write_text("2.0.0", encoding="utf-8")
        future = [providers.Model("gpt-new", ("medium",))]
        with patch.object(providers, "catalog", return_value=future):
            w.refresh_provider("codex", True, recent=old)
            self.idle()
        self.assertEqual(old.fingerprint, w.states["codex"].fingerprint)
        self.assertEqual(w.catalogs["codex"], future)
        self.assertEqual(w.session._catalogs["codex"].client_version, "2.0.0")

    def test_same_launcher_version_changes_during_catalog_read(self):
        w = self.launch("codex")
        catalog = providers.catalog

        def change_version(name, folder):
            (self.bin / "codex.version").write_text("2.0.0", encoding="utf-8")
            providers.probe(name, folder, refresh=True)
            return catalog(name, folder)

        with patch.object(providers, "catalog", change_version):
            w.refresh_provider("codex", True)
            self.idle()
        self.assertEqual(w.states["codex"].detail, compatibility.CHANGED)
        self.assertNotIn("codex", w.session._catalogs)

    def test_late_lookahead_cannot_undo_a_manual_model_refresh(self):
        w = self.launch("codex")
        w.composer.provider.select_choice(("codex", "gpt-top"))
        old = w.session._catalogs.pop("codex")
        status = w.states["codex"]
        with patch.object(w.bus, "submit") as lookup:
            w.look_ahead(w.chat)
            finish = lookup.call_args.args[1]
        future = [*old.models, providers.Model("gpt-new", ("medium",))]
        with patch.object(providers, "catalog", return_value=future):
            w.refresh_provider("codex", True)
            self.idle()
        finish((status, old.models, old.when), None)
        self.assertEqual(w.catalogs["codex"], future)
        self.assertEqual(w.session._catalogs["codex"].models, future)
