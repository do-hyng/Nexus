"""Meeting preferences are edited independently of the mode and draft in the chat."""
import time
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMessageBox

from nexus_desktop.engine import edit_preferences
from nexus_desktop.model_access import ModelAccess
from nexus_desktop.settings import AGENTS
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_failed_lookup import PICKED
from nexus_desktop.tests.test_model_access import choose, keys
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal import providers, team
from nexus_terminal.config import ConfigError, PROVIDERS


class MeetingSettings(DesktopFixture):
    def test_both_tabs_fit_in_both_languages_without_changing_the_chat(self):
        w = self.launch(*PROVIDERS)
        w.resize(w.minimumSize())
        w.composer.provider.select_choice(("codex", "gpt-top"))
        w.composer.editor.setPlainText("Draft")
        for language, tabs in (("ko", ["기본", "회의"]), ("en", ["Default", "Meeting"])):
            w.save(lambda cfg: edit_preferences(cfg, language=language))
            w.open_settings(AGENTS)
            pane = w.settings
            self.assertEqual(pane.tabs[AGENTS].text().strip(), "Nexus")
            self.assertEqual([pane.nexus_tabs.tabText(i) for i in range(2)], tabs)
            self.assertTrue(pane.main_agent.isVisible())
            QTest.keyClick(pane.nexus_tabs, Qt.Key.Key_Right)
            QTest.qWait(40)
            self.assertFalse(pane.main_agent.isVisible())
            area = pane.stack.currentWidget()
            self.assertEqual(area.horizontalScrollBar().maximum(), 0)
            self.assertEqual(area.verticalScrollBar().maximum(), 0)
            for text in area.widget().findChildren(QLabel):
                if text.isVisible() and text.wordWrap():
                    self.assertGreaterEqual(text.height(), text.heightForWidth(text.width()), text.text())
            self.assertEqual(set(pane.members), set(PROVIDERS))
            for name, (lead, picker, note) in pane.members.items():
                self.assertTrue(lead.isVisible() and picker.isVisible())
                self.assertFalse(note.isVisible())
                for control in (lead, *picker.boxes.values()):
                    self.assertIn(providers.LABELS[name], control.accessibleName())
            for key in ("model", "effort"):
                boxes = [picker.boxes[key] for _, picker, _ in pane.members.values()]
                self.assertEqual(len({c.mapTo(pane, QPoint()).x() for c in boxes}), 1)
            w.close_settings()
            self.assertEqual(w.composer.provider.choice(), ("codex", "gpt-top"))
            self.assertEqual(w.composer.editor.toPlainText(), "Draft")
            self.assertNotIn("meeting", w.store.load())
        self.assertFalse(self.turns())

    def test_independent_leads_models_and_effort_survive_reopening(self):
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_main(d, provider="claude", model="claude-sonnet-9-9", effort="high"))
        w.open_settings(AGENTS)
        pane = w.settings
        pane.nexus_tabs.setCurrentIndex(1)
        self.assertTrue(pane.members["claude"][0].isChecked())
        self.assertEqual(pane.members["claude"][1].value(), team.main_choice(w.cfg))
        expected = {}
        for name, (model, effort) in PICKED.items():
            picker = pane.members[name][1]
            choose(picker.boxes["model"], model)
            choose(picker.boxes["effort"], effort)
            expected[name] = {"provider": name, "model": model, "effort": effort}
        self.assertEqual(team.main_choice(w.cfg)["model"], "claude-sonnet-9-9")
        for main in PROVIDERS:
            pane.nexus_tabs.setCurrentIndex(0)
            choose(pane.main_agent.boxes["provider"], main)
            pane.nexus_tabs.setCurrentIndex(1)
            for lead in PROVIDERS:
                pane.members[lead][0].click()
                saved = w.store.load()
                self.assertEqual(team.main_choice(saved)["provider"], main)
                self.assertEqual(saved["meeting"], {"lead": lead, "members": expected})
                self.assertEqual([p for p, (radio, _, _) in pane.members.items() if radio.isChecked()], [lead])
        w.close_settings()
        w.open_settings(AGENTS)
        self.assertTrue(w.settings.members[lead][0].isChecked())
        self.assertEqual({p: row[1].value() for p, row in w.settings.members.items()}, expected)
        self.assertFalse(self.turns())

    def test_failed_saves_and_disabling_the_lead_preserve_the_last_saved_choices(self):
        w = self.launch(*PROVIDERS, language="en")
        w.open_settings(AGENTS)
        pane = w.settings
        pane.nexus_tabs.setCurrentIndex(1)
        lead, picker, note = pane.members["claude"]
        lead.click()
        choose(picker.boxes["model"], "claude-opus-9-9")
        saved = w.store.load()["meeting"]
        with patch.object(w.store, "update", side_effect=ConfigError("busy")):
            pane.members["agy"][0].click()
            choose(picker.boxes["effort"], "high")
            choose(picker.boxes["model"], None)
        self.assertEqual(picker.value(), saved["members"]["claude"])
        self.assertTrue(lead.isChecked())
        self.assertEqual(pane.notice.objectName(), "bad")
        w.set_service("claude", False)
        self.assertTrue(lead.isChecked() and note.isVisible())
        self.assertFalse(lead.isEnabled() or picker.isEnabled())
        self.assertEqual(w.store.load()["meeting"], saved)
        w.set_service("claude", True)
        self.wait(lambda: not w.fetching)
        self.assertTrue(lead.isChecked() and picker.isEnabled())
        self.assertFalse(note.isVisible())
        self.assertEqual(picker.value(), saved["members"]["claude"])

    def test_catalog_loss_is_temporary_and_changing_the_allowlist_requires_confirmation(self):
        w = self.launch(*PROVIDERS)
        w.open_settings(AGENTS)
        pane = w.settings
        pane.nexus_tabs.setCurrentIndex(1)
        lead, picker, note = pane.members["codex"]
        model, effort = picker.boxes["model"], picker.boxes["effort"]
        choose(model, "gpt-top")
        choose(effort, "persistent")
        saved = w.store.load()["meeting"]
        reduced = [providers.Model("gpt-mini", ("low", "medium"))]
        with patch("nexus_desktop.window.available_models", return_value=(w.states["codex"], reduced, time.monotonic())):
            w.refresh_provider("codex", True)
            self.wait(lambda: not w.fetching)
        self.assertTrue(note.isVisible())
        self.assertEqual(picker.value(), saved["members"]["codex"])
        self.assertIn("목록에 없음", model.currentText())
        self.assertIn("미지원", effort.currentText())
        w.refresh_provider("codex", True)
        self.wait(lambda: not w.fetching)
        self.assertFalse(note.isVisible())
        self.assertEqual(w.store.load()["meeting"], saved)

        def only_mini(dialog):
            dialog.clear.click()
            dialog.checks["gpt-mini"].click()
            dialog.apply.click()
            return dialog.result()

        pane.nexus_tabs.setCurrentIndex(0)
        with intercept(ModelAccess, only_mini, "settings"):
            self.dialog.return_value = QMessageBox.StandardButton.No
            pane.model_access["codex"][0].click()
            self.assertIn("회의", self.dialog.call_args.args[2])
            self.assertNotIn("allowed_models", w.store.load()["providers"]["codex"])
            self.assertEqual(w.store.load()["meeting"], saved)
            self.dialog.return_value = QMessageBox.StandardButton.Yes
            pane.model_access["codex"][0].click()
        pane.nexus_tabs.setCurrentIndex(1)
        self.assertTrue(lead.isChecked())
        self.assertEqual(keys(model), [None, "gpt-mini"])
        self.assertEqual(keys(effort), [None, "low", "medium"])
        self.assertEqual(w.store.load()["meeting"]["members"]["codex"],
                         {"provider": "codex", "model": None, "effort": None})
