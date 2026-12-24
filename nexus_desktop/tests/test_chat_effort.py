"""Exercise the chat effort picker through the local Qt and CLI doubles."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import effort_routes
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_model_access import choose, keys
from nexus_desktop.widgets import RequestOptions
from nexus_terminal import providers
from nexus_terminal.config import PROVIDERS


class ChatEffortTests(DesktopFixture):
    def test_automatic_model_menu_and_manual_selection_route_only_to_compatible_services(self):
        w = self.launch(*PROVIDERS)
        c = w.composer
        strength = c.effort
        self.assertEqual([strength.itemText(i) for i in range(strength.count())],
                         ["추론 · 자동", "Low", "Medium", "High", "XHigh", "Max", "Ultra", "Persistent"])
        self.assertIsNone(strength.currentData())
        self.assertEqual(strength.routes["persistent"], ("codex",))
        self.assertEqual(strength.routes["max"], ("codex", "claude"))
        self.assertEqual(set(strength.routes["high"]), set(PROVIDERS))
        before = self.calls()
        strength.view().window().setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        strength.showPopup()
        QTest.keyClick(strength.view(), Qt.Key.Key_End)
        QTest.keyClick(strength.view(), Qt.Key.Key_Return)
        self.assertEqual(strength.currentData(), "persistent")
        self.assertEqual(self.calls(), before)
        self.send("검토 없이 짧게 답해 주세요", "question")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["codex"])
        self.assertEqual([t["effort"] for t in self.calls("codex") if t.get("connect")], ["persistent"])
        self.assertEqual(w.activity.answers[-1]["effort"], "persistent")
        self.assertNotIn("effort_providers", w.session.last_options)
        self.assertIsNone(w.cfg["providers"]["codex"]["effort"])
        self.assertEqual(c.provider.choice(), (None, None))
        self.assertEqual(strength.currentData(), "persistent")

    def test_each_client_receives_its_exact_level(self):
        w = self.launch(*PROVIDERS)
        c = w.composer
        for client, key, level, actual in (
            ("codex", "gpt-top", "xhigh", "gpt-top"),
            ("claude", "claude-opus-9-9", "max", "claude-opus-9-9"),
            ("agy", "gemini-9-pro", "medium", "gemini-9-pro-medium"),
        ):
            c.provider.select_choice((client, key))
            choose(c.effort, level)
            self.send("한 문장으로 답변", "question")
            self.idle()
            answer = w.activity.answers[-1]
            self.assertEqual((answer["provider"], answer["model"], answer["effort"]), (client, actual, level))
            if client == "codex":
                self.assertEqual([t["effort"] for t in self.calls(client) if t.get("connect")], [level])
            else:
                args = self.turns(client)[-1]["args"]
                self.assertEqual(args[args.index("--effort") + 1], level)
        self.assertEqual(keys(c.effort), [None, "low", "medium", "high"])
        c.provider.select_choice(("agy", "claude-opus-9"))
        self.assertEqual(keys(c.effort), [None, "high"])
        self.assertIsNone(c.effort.currentData())

    def test_new_chat_resets_and_reopening_the_chat_restores_effort(self):
        w = self.launch("codex")
        c = w.composer
        c.provider.select_choice(("codex", "gpt-top"))
        choose(c.effort, "high")
        self.send("첫 번째 질문", "question")
        self.idle()
        sid = w.active_id
        self.send("추가 질문", "question")
        self.idle()
        self.assertEqual(w.activity.answers[-1]["effort"], "high")
        w.new()
        self.idle()
        self.assertEqual((c.provider.choice(), c.effort.currentData()), ((None, None), None))
        w.restore(sid)
        self.idle()
        self.assertEqual(c.provider.choice(), ("codex", "gpt-top"))
        self.assertEqual(c.effort.currentData(), "high")
        self.assertEqual(len(self.turns()), 2)

    def test_catalog_changes_do_not_silently_downgrade_strength_or_lose_draft(self):
        w = self.launch("codex")
        c = w.composer
        w.save(lambda d: d["providers"]["codex"].update(allowed_models=["gpt-top"]))
        choose(c.effort, "persistent")
        w.catalogs["codex"] = [providers.Model("gpt-new", ("max",)),
                               providers.Model("gpt-top", ("medium", "extended")),
                               providers.Model("gpt-hidden", ("ultra",), hidden=True)]
        w.refresh_services()
        self.assertEqual(keys(c.effort), [None, "medium", "extended", "persistent"])
        self.assertNotIn("persistent", c.effort.routes)
        self.assertEqual(c.effort.currentData(), "persistent")
        self.assertFalse(c.effort.model().item(c.effort.currentIndex()).isEnabled())
        self.send("보존할 초안", "question")
        self.idle()
        self.assertTrue(w.notice.isVisible())
        self.assertEqual(c.editor.toPlainText(), "보존할 초안")
        self.assertFalse(self.turns())
        choose(c.effort, "medium")
        w.refresh_services()
        self.assertEqual(keys(c.effort), [None, "medium", "extended"])
        self.assertEqual(c.effort.currentData(), "medium")

    def test_auto_avoids_incompatible_pins_and_respects_manual_roles(self):
        w = self.launch(*PROVIDERS)
        w.save(lambda d: d["providers"]["codex"].update(model="gpt-mini"))
        c = w.composer
        self.assertEqual(c.effort.routes["xhigh"], ("claude",))
        self.assertNotIn("persistent", keys(c.effort))
        choose(c.effort, "xhigh")
        self.send("자동 배정", "question")
        self.idle()
        self.assertEqual([t["name"] for t in self.turns()], ["claude"])
        self.assertEqual(w.activity.answers[-1]["effort"], "xhigh")
        self.send("역할 고정", "question", assign={"question": "codex"})
        self.idle()
        self.assertEqual(c.editor.toPlainText(), "역할 고정")
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.notice.isVisible())
        self.assertIn("Codex", w.notice_label.text())
        self.assertIn("추론 강도", w.notice_label.text())

    def test_once_only_model_and_strategy_do_not_replace_chat_defaults(self):
        w = self.launch("codex")
        c = w.composer
        c.provider.select_choice(("codex", "gpt-top"))
        choose(c.effort, "persistent")
        option = RequestOptions(w)
        choose(option.prefs["strategy"], "fast")
        choose(option.prefs["model"], "gpt-mini")
        self.assertEqual(keys(option.prefs["effort"]), [None, "low", "medium"])
        self.send("짧은 질문", "question", **option.values())
        option.deleteLater()
        self.idle()
        self.assertEqual(w.session.last_options["strategy"], "fast")
        self.assertEqual(w.activity.answers[-1]["model"], "gpt-mini")
        self.assertNotEqual(w.activity.answers[-1]["effort"], "persistent")
        self.assertEqual(c.effort.currentData(), "persistent")
        self.send("두 번째 질문", "question", effort="low")
        self.idle()
        self.assertEqual(w.activity.answers[-1]["effort"], "low")
        self.assertEqual(c.effort.currentData(), "persistent")
        self.send("세 번째 질문", "question")
        self.idle()
        self.assertNotIn("strategy", w.session.last_options)
        self.assertEqual(w.activity.answers[-1]["effort"], "persistent")

    def test_no_unverified_levels_for_disabled_or_unknown_clients(self):
        w = self.launch()
        self.assertEqual(keys(w.composer.effort), [None])
        w.save(lambda d: d["providers"]["agy"].update(enabled=True))
        data = {"agy": [providers.Model("gemini-a-low", ("low",), family="gemini-a"),
                        providers.Model("gemini-a-high", ("high",), family="gemini-a"),
                        providers.Model("claude-opus-9-max", ("max",), family="claude-opus-9")]}
        self.assertEqual(effort_routes(w.cfg, data), {"low": ("agy",), "high": ("agy",)})
        w.save(lambda d: d["providers"]["agy"].update(model="gemini-a-low"))
        self.assertEqual(effort_routes(w.cfg, data), {"low": ("agy",)})
        self.assertEqual(effort_routes(w.cfg, data, ("agy", "claude-opus-9")), {"max": ("agy",)})
        self.assertEqual(effort_routes(w.cfg, {}), {})
