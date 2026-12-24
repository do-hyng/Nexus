"""Exercise provider-specific model controls with the offline Qt fixture."""
import time
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QMessageBox, QScrollArea
from PySide6.QtTest import QTest

from nexus_desktop.model_access import ModelAccess
from nexus_desktop.settings import Settings
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_recent import intercept
from nexus_desktop.widgets import RequestOptions
from nexus_terminal import app, providers
from nexus_terminal.config import ConfigStore


def choose(combo, key):
    combo.pick(key)
    assert combo.currentData() == key
    combo.activated.emit(combo.currentIndex())


def keys(combo):
    return [combo.itemData(i) for i in range(combo.count())]


class ModelAccessTests(DesktopFixture):
    def restrict(self, settings, name, key):
        def edit(dialog):
            dialog.clear.click()
            self.assertFalse(dialog.apply.isEnabled())
            dialog.checks[key].click()
            self.assertFalse(dialog.unrestricted.isChecked())
            self.assertEqual(dialog.selection(), [key])
            dialog.apply.click()
            return dialog.result()
        with intercept(ModelAccess, edit, "settings"):
            settings.model_access[name].click()
        self.idle()

    def test_separate_provider_choices_are_persistent_and_used_by_the_workers(self):
        w = self.launch("codex", "claude", "agy")
        settings = Settings(w, 1)
        cases = (("codex", "gpt-top", "persistent", "Codex · GPT Top", "gpt-top"),
                 ("claude", "claude-opus-9-9", "high", "Claude Code · Opus 9.9", "claude-opus-9-9"),
                 ("agy", "claude-opus-9", "high", "Antigravity · Claude Opus 9", "claude-opus-9-high"))
        for name, model, effort, title, actual in cases:
            self.restrict(settings, name, model)
            combo, levels = settings.models[name][1:3]
            self.assertEqual(keys(combo), [None, model])
            self.assertEqual(combo.itemText(1), title)
            choose(combo, model)
            choose(levels, effort)
            w.composer.provider.pick(name)
            options = RequestOptions(w)
            self.assertEqual(keys(options.prefs["model"]), [None, model])
            self.assertEqual(options.prefs["model"].itemText(1), title)
            self.assertIn(effort, keys(options.prefs["effort"]))
            options.deleteLater()
            self.send("간단한 질문", "question")
            self.idle()
            answer = w.activity.answers[-1]
            self.assertEqual((answer["provider"], answer["model"], answer["effort"]), (name, actual, effort))
        saved = ConfigStore(self.config).load()
        for name, model, effort, *_ in cases:
            entry = saved["providers"][name]
            self.assertEqual((entry["allowed_models"], entry["model"], entry["effort"]), ([model], model, effort))
        settings.close()
        self.assertEqual([row["name"] for row in self.turns()], ["codex", "claude", "agy"])

    def test_manual_effort_is_scoped_to_the_model_and_can_be_reset(self):
        w = self.launch("codex")
        settings = Settings(w, 1)
        combo, levels = settings.models["codex"][1:3]
        choose(combo, "gpt-top")
        self.assertIn("ultra", keys(levels))
        choose(levels, "persistent")
        w.composer.provider.pick("codex")
        one = RequestOptions(w)
        choose(one.prefs["model"], "gpt-mini")
        self.assertEqual(keys(one.prefs["effort"]), [None, "low", "medium"])
        self.assertNotEqual(w.session.prepare("질문", dict(provider="codex", **one.values())).stages[0].effort,
                            "persistent")
        one.close()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.restrict(settings, "codex", "gpt-mini")
        self.assertNotIn("allowed_models", w.cfg["providers"]["codex"])
        self.restrict(settings, "codex", "gpt-mini")
        self.assertIsNone(combo.currentData())
        self.assertEqual(keys(levels), [None, "low", "medium"])
        self.assertIsNone(w.cfg["providers"]["codex"]["effort"])
        settings.close()

    def test_refresh_adds_new_choices_without_granting_access(self):
        w = self.launch("codex")
        settings = Settings(w, 1)
        self.restrict(settings, "codex", "gpt-top")
        initial = w.catalogs["codex"]
        w.composer.provider.pick("codex")
        options = RequestOptions(w)
        future = [providers.Model("gpt-next", ("new-level",)), providers.Model("gpt-top", ("medium", "extended"))]
        with patch("nexus_desktop.window.available_models",
                   return_value=(w.states["codex"], future, time.monotonic())) as lookup:
            w.refresh_catalogs()
            lookup.assert_not_called()
            w.catalog_times["codex"] -= app.CATALOG_TTL + 1
            w.refresh_catalogs()
            self.idle()
            lookup.assert_called_once()
        self.assertIsNot(w.catalogs["codex"], initial)
        self.assertEqual(keys(settings.models["codex"][1]), [None, "gpt-top"])
        self.assertEqual(keys(options.prefs["model"]), [None, "gpt-top"])
        self.assertEqual(keys(options.prefs["effort"]), [None, "medium", "extended"])
        dialog = ModelAccess(settings, "codex", w.catalogs["codex"], ["gpt-top"])
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dialog.resize(466, 390)
        dialog.show()
        QTest.qWait(30)
        self.assertFalse(dialog.checks["gpt-next"].isChecked())
        self.assertTrue(dialog.checks["gpt-top"].isChecked())
        self.assertTrue(dialog.rect().contains(dialog.apply.geometry()))
        self.assertEqual(dialog.findChild(QScrollArea).horizontalScrollBar().maximum(), 0)
        dialog.all.click()
        self.assertEqual(dialog.selection(), ["gpt-next", "gpt-top"])
        dialog.unrestricted.click()
        self.assertIsNone(dialog.selection())
        dialog.reject()
        self.assertEqual(w.cfg["providers"]["codex"]["allowed_models"], ["gpt-top"])
        self.assertFalse(self.turns())
        options.close()
        settings.close()
