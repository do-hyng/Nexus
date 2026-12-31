"""Display only counters reported by a CLI, for the correct request and participant."""
from unittest import mock

from PySide6.QtWidgets import QApplication

from nexus_desktop.details import RequestUsage, token_pair
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import planner


class TokenDisplay(DesktopFixture):
    def test_replacements_helpers_and_measured_cache_shares(self):
        w = self.launch("claude", language="en")
        chat = w.chat
        chat.set_state("running")
        self.addCleanup(chat.set_state, "idle")
        self.assertNotIn("↑", w.elapsed.text())
        chat.helper_work("a", "claude", "코드 작성", "same")
        main = dict(role=planner.CHAT, provider="claude", model="same")
        helper = dict(role="코드 작성", provider="claude", model="same")
        for n in (5, 8, 8):
            chat.handle("tokens", dict(main, usage={"input": 10, "write": 5, "cached": 25, "output": n}))
        self.assertIn("↑ 40 · ↓ 8 tokens", w.elapsed.text())
        chat.handle("tokens", dict(helper, helper="a", usage={"input": 60, "write": 20, "cached": 80, "output": 3}))
        self.assertIn("↑ 200 · ↓ 11 tokens", w.elapsed.text())
        self.assertIn("New input 95 · Cached input 105 (52.5%)", w.elapsed.toolTip())
        self.assertIn("Main AI", w.elapsed.accessibleDescription())
        self.assertIn("Write code", w.elapsed.accessibleDescription())
        self.assertEqual(chat.helpers["a"].tokens.text(), "↑ 160 · ↓ 3 tokens")
        self.assertFalse(w.usage.tokens)  # previews never debit the account display
        stage = planner.Stage("코드 작성", "code", "claude", "same", None)
        done = dict(helper, usage=dict(input=60, write=20, cached=80, output=4), elapsed=1, ok=True, files=[])
        chat.handle("helper", dict(id="a", state="done", stage=stage, answer=done, limits={}))
        chat.handle("tokens", dict(helper, helper="a", usage={"output": 300}))
        self.assertIn("↑ 200 · ↓ 12 tokens", w.elapsed.text())
        self.assertEqual(w.usage.tokens["claude"], 164)
        self.assertNotIn("a", chat.activity.live)
        chat.activity.count(dict(main, usage=dict(input=10, write=5, cached=25, output=9)))
        chat.set_state("idle")
        self.assertEqual(w.elapsed.text(), "")
        self.assertEqual(w.elapsed.toolTip(), "")
        w.usage.prepare()
        self.assertFalse(w.usage.by_role.isHidden())
        with mock.patch.object(RequestUsage, "show", autospec=True):
            w.usage.by_role.click()
        report = w.findChild(RequestUsage)
        self.assertIn("↑ 200 · ↓ 13 tokens", report.text.toPlainText())
        self.assertTrue(report.text.isReadOnly())
        report.close()
        chat.activity.reset()
        w.usage.prepare()
        self.assertTrue(w.usage.by_role.isHidden())

    def test_missing_counts_stale_turns_and_long_running_requests(self):
        w = self.launch()
        w.resize(935, 630)
        p = w.chat
        p.show_chat(True)
        p.set_state("running")
        self.addCleanup(p.set_state, "idle")
        p.launch_time -= 125
        data = dict(provider="codex", role=planner.CHAT, model="test", usage={"input": 100_000, "cached": 93_000})
        p.handle("tokens", dict(data, turn=object()))
        self.assertNotIn("↑", w.elapsed.text())
        p.handle("tokens", dict(data, turn=p.session.turn))
        self.assertIn("2분", w.elapsed.text())
        self.assertIn("↑ 100,000 · ↓ — 토큰", w.elapsed.text())
        self.assertIn("신규 입력 7,000", w.elapsed.toolTip())
        p.helper_work("b", "agy", "조사")
        report = dict(provider="agy", role="조사", helper="b", usage={"output": 0})
        p.handle("tokens", report)
        self.assertIn("↑ 100,000 · ↓ 0 토큰", w.elapsed.text())
        report["usage"] = {"input": 35, "cached": 21, "output": 3_456}
        p.handle("tokens", report)
        self.assertIn("↑ 100,056 · ↓ 3,456 토큰", w.elapsed.text())
        QApplication.processEvents()
        self.assertGreaterEqual(w.elapsed.width(), w.elapsed.sizeHint().width())
        self.assertLess(w.elapsed.geometry().right(), p.interrupt_hint.geometry().left())
        self.assertEqual(token_pair([{"usage": {"output": True, "input": -12}}]), "")
        self.assertEqual(token_pair([{"usage": None}]), "")
        self.assertEqual(token_pair([{"usage": {"output": 4}}]), "↑ — · ↓ 4 토큰")
