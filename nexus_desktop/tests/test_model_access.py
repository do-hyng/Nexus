"""Exercise provider-specific model controls with the offline Qt fixture."""
import time
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QScrollArea
from PySide6.QtTest import QTest

from nexus_desktop.model_access import ModelAccess
from nexus_desktop.settings import AGENTS, Settings
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_recent import intercept

from nexus_terminal import app, providers, team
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
            settings.model_access[name][0].click()
        self.idle()

    def test_changing_allowed_models_closes_the_live_client_on_its_chat_thread(self):
        from threading import get_ident

        w = self.launch("codex")
        self.send("Open a client")
        self.idle()
        settings = Settings(w, AGENTS)
        thread = w.chat.lane.submit(get_ident).result()
        closed = []
        close = w.session.pool.close

        def record(name):
            closed.append((name, get_ident()))
            close(name)

        with patch.object(w.session.pool, "close", record):
            self.restrict(settings, "codex", "gpt-top")
        settings.close()
        self.assertEqual(closed, [("codex", thread)])
        self.assertFalse(w.session.pool.hot)

    def test_separate_provider_choices_are_persistent_and_used_by_the_workers(self):
        w = self.launch("codex", "claude", "agy")
        settings = Settings(w, AGENTS)
        cases = (("codex", "gpt-top", "persistent", "Codex · GPT Top", "gpt-top"),
                 ("claude", "claude-opus-9-9", "high", "Claude Code · Opus 9.9", "claude-opus-9-9"),
                 ("agy", "claude-opus-9", "high", "Antigravity · Claude Opus 9", "claude-opus-9-high"))
        for name, model, effort, title, actual in cases:
            self.restrict(settings, name, model)
            choose(settings.main_agent.boxes["provider"], name)
            combo, levels = settings.main_agent.boxes["model"], settings.main_agent.boxes["effort"]
            self.assertEqual(keys(combo), [None, model])
            self.assertEqual(combo.itemText(1), title)
            choose(combo, model)
            choose(levels, effort)
            w.composer.provider.select_choice((None, None))
            self.assertEqual(self.offered(name), [model])
            self.assertIn(effort, keys(w.composer.effort))
            self.send("간단한 질문")
            self.idle()
            answer = w.activity.answers[-1]
            self.assertEqual((answer["provider"], answer["model"], answer["effort"]), (name, actual, effort))
        saved = ConfigStore(self.config).load()
        for name, model, effort, *_ in cases:
            self.assertEqual(saved["providers"][name]["allowed_models"], [model])
        self.assertEqual(saved["main"], {"provider": name, "model": model, "effort": effort})
        settings.close()
        self.assertEqual([row["name"] for row in self.turns()], ["codex", "claude", "agy"])

    def test_a_choice_left_out_of_the_new_list_returns_to_automatic_only_after_asking(self):
        w = self.launch("codex", "claude")
        w.save(lambda d: (team.set_main(d, provider="codex", model="gpt-top", effort="persistent"),
                          team.set_helper(d, "review", provider="codex", model="gpt-top", effort="high"),
                          team.set_helper(d, "docs", provider="claude", model="claude-opus-9-9", effort="high")))
        settings = Settings(w, AGENTS)
        w.composer.provider.select_choice(("codex", "gpt-mini"))
        self.assertEqual(keys(w.composer.effort), [None, "low", "medium"])
        self.assertNotEqual(w.session.prepare("질문", dict(provider="codex", model="gpt-mini")).stages[0].effort, "persistent")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.restrict(settings, "codex", "gpt-mini")
        self.assertNotIn("allowed_models", w.cfg["providers"]["codex"])
        self.assertEqual(team.main_choice(w.cfg)["model"], "gpt-top")
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.restrict(settings, "codex", "gpt-mini")
        self.assertEqual(team.main_choice(w.cfg), {"provider": "codex", "model": None, "effort": None})
        self.assertEqual(settings.main_agent.value(), {"provider": "codex", "model": None, "effort": None})
        self.assertEqual(keys(settings.main_agent.boxes["effort"]), [None, "low", "medium"])
        review, docs = (team.helper_choice(w.cfg, role) for role in ("review", "docs"))
        self.assertEqual((review["provider"], review["model"], review["effort"]), ("codex", None, None))
        self.assertEqual((docs["model"], docs["effort"]), ("claude-opus-9-9", "high"))
        settings.close()

    def test_refresh_adds_new_choices_without_granting_access(self):
        w = self.launch("codex")
        settings = Settings(w, AGENTS)
        self.restrict(settings, "codex", "gpt-top")
        initial = w.catalogs["codex"]
        w.composer.provider.select_choice(("codex", "gpt-top"))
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
        self.assertIn("1/2", settings.model_access["codex"][1].text())
        self.assertEqual(self.offered("codex"), ["gpt-top"])
        self.assertEqual(keys(w.composer.effort), [None, "medium", "extended"])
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
        settings.close()

    def offered(self, name):
        picker = self.win.composer.provider
        return [picker.itemData(i, picker.MODEL) for i in range(picker.count()) if picker.itemData(i) == name]
