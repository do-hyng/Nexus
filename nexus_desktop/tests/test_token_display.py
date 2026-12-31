"""Live estimates and reported totals stay with the correct request and participant."""
from unittest import mock
from threading import Event

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from nexus_desktop.commands import matches
from nexus_desktop.details import RequestUsage, token_pair
from nexus_desktop.engine import preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.visuals import Elided
from nexus_terminal import planner
from nexus_terminal.config import ConfigError


class TokenToggle(DesktopFixture):
    def test_one_local_command_reports_in_chat_and_survives_restart(self):
        w = self.launch("codex")
        editor = w.composer.editor
        editor.setPlainText("/t")
        w.composer.commands.rows["/tokens"].click()
        self.assertFalse(editor.toPlainText())
        self.assertTrue(w.chat.thread_area.isVisible())
        lines = [t.text() for t in w.thread_view.findChildren(QLabel)]
        self.assertIn("Nexus", lines)
        self.assertIn("실시간 토큰 표시를 껐습니다.", lines)
        self.assertFalse(w.active_id or self.turns() or w.session.pending)
        w.close()
        w = self.launch("codex")
        self.assertFalse(preferences(w.cfg)["live_tokens"])
        editor = w.composer.editor
        for text in ("/tokens on", "/tokens off", "/tokens\nmore"):
            self.assertFalse(matches(text, exact=True))
            editor.setPlainText(text)
            w.submit()
            self.assertEqual(editor.toPlainText(), text)
            self.assertFalse(preferences(w.cfg)["live_tokens"])
        editor.setPlainText(" /TOKENS ")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertIn("실시간 토큰 표시를 켰습니다.", [t.text() for t in w.thread_view.findChildren(QLabel)])
        self.assertTrue(preferences(w.store.load())["live_tokens"])
        self.assertFalse(w.active_id or self.turns() or w.session.pending)

    def test_switch_during_work_updates_other_chats_and_helpers_but_keeps_final_totals(self):
        w = self.launch("codex", "claude", language="en")
        p = w.chat
        p.set_state("running")
        self.addCleanup(p.set_state, "idle")
        other = w.create_chat(w.session.cwd)
        w.switch_chat(other)
        other.set_state("running")
        self.addCleanup(other.set_state, "idle")
        other.handle("tokens", dict(provider="codex", role=planner.CHAT, usage={"input": 300}))
        w.switch_chat(p)
        p.helper_work("a", "claude", "코드 작성", "same")
        line = p.helpers["a"]
        helper = dict(role="코드 작성", provider="claude", model="same")
        p.handle("tokens", dict(helper, helper="a", usage={"estimate": 100}))
        self.assertIn("↓", line.tokens.text())
        p.composer.editor.setPlainText("/tokens")
        QTest.keyClick(p.composer.editor, Qt.Key.Key_Return)
        self.assertIn("Live token counts are off.", [t.text() for t in w.thread_view.findChildren(QLabel)])
        p.handle("tokens", dict(helper, helper="a", usage={"estimate": 130}))
        p.handle("activity", dict(helper="a", provider="claude", action="read"))
        p.handle("tokens", dict(helper, helper="a", usage={"input": 33, "output": 7}))
        QTest.qWait(140)
        for chat in (p, other):
            chat.tick()
            self.assertTrue(chat.elapsed.text())
            self.assertNotIn("↑", chat.elapsed.text())
            self.assertNotIn("↓", chat.elapsed.text())
            self.assertFalse(chat.elapsed.toolTip() or chat.elapsed.accessibleDescription())
            self.assertFalse(chat.token_timer.isActive())
        self.assertTrue(line.tokens.isHidden())
        self.assertFalse(line.tokens.text() or line.head.head.accessibleDescription())
        self.assertFalse(w.usage.tokens or p.waiting or p.adding)
        p.composer.editor.setPlainText("/tokens")
        w.submit_now()
        self.assertIn("↑ 300 tokens", other.elapsed.text())
        self.assertIn("↓ 7 tokens", line.tokens.text())
        p.composer.editor.setPlainText("/tokens")
        w.submit()
        done = dict(helper, usage=dict(input=33, output=9), elapsed=1, ok=True, files=[])
        stage = planner.Stage("코드 작성", "code", "claude", "same", None)
        p.handle("helper", dict(id="a", state="done", stage=stage, answer=done, limits={}))
        self.assertEqual(line.tokens.text(), "↑ 33 · ↓ 9 tokens")
        self.assertEqual(w.usage.tokens["claude"], 42)
        self.assertNotIn("↓", p.elapsed.text())
        self.assertEqual(p.state, "running")

    def test_saved_choice_hides_the_next_request_but_not_the_final_answer(self):
        self.state(codex={"thoughts": ["one chunk"]})
        w = self.launch("codex")
        self.send("/tokens")
        self.send("Explain /tokens in one line")
        try:
            self.wait(lambda: None in w.activity.live)
            self.assertNotIn("↑", w.elapsed.text())
            self.assertNotIn("↓", w.elapsed.text())
            self.assertFalse(w.chat.token_timer.isActive())
        finally:
            (self.bin / "continue-codex-0").touch()
            self.idle()
        self.assertEqual(len(self.turns()), 1)
        prompt = self.turns()[0]["prompt"]
        self.assertIn("Explain /tokens in one line", prompt)
        self.assertNotIn("실시간 토큰 표시", prompt)
        self.assertIn("↑", w.activity.tokens)
        self.assertIn("↓", w.activity.tokens)
        self.assertTrue(any(w.activity.tokens in line.full for line in w.thread_view.findChildren(Elided)))

    def test_failed_save_keeps_the_command_and_previous_display(self):
        w = self.launch("codex")
        w.composer.editor.setPlainText("/tokens")
        with mock.patch.object(w.store, "update", side_effect=ConfigError("locked")):
            w.submit()
        self.assertEqual(w.composer.editor.toPlainText(), "/tokens")
        self.assertTrue(preferences(w.cfg)["live_tokens"])
        self.assertFalse(w.active_id or self.turns())
        self.assertNotIn("실시간 토큰 표시를 껐습니다.", [t.text() for t in w.thread_view.findChildren(QLabel)])


class TokenDisplay(DesktopFixture):
    def test_cancelling_during_preparation_stops_input_and_never_shows_the_last_answer(self):
        w = self.launch("codex")
        w.activity.count(dict(provider="codex", usage={"output": 870}))
        entered, release = Event(), Event()
        prepare = w.session.prepare

        def blocked(*args, **kwargs):
            entered.set()
            release.wait(8)
            return prepare(*args, **kwargs)

        with mock.patch.object(w.session, "prepare", blocked):
            try:
                self.send("안녕" * 200)
                self.wait(entered.is_set)
                self.assertIn("↑ ≈", w.elapsed.text())
                w.stop()
                self.assertEqual(w.state, "stopping")
                QTest.qWait(160)
                w.chat.tick()
                self.assertFalse(w.chat.token_timer.isActive())
                self.assertFalse(w.elapsed.toolTip())
                self.assertNotIn("↑", w.elapsed.text())
                self.assertNotIn("↓", w.elapsed.text())
            finally:
                release.set()
                self.idle()

    def test_nexus_greeting_counts_the_typed_input_before_the_first_client_event(self):
        self.state(codex={"thoughts": ["x" * 40]})
        w = self.launch("codex")
        self.assertIsNone(w.composer.provider.choice()[0])
        gate = self.bin / "continue-codex-0"
        try:
            self.send("안녕")
            self.assertIn("↑ ≈1 토큰", w.elapsed.text())
            self.wait(lambda: "↑ ≈2 토큰" in w.elapsed.text())
            self.assertFalse(w.usage.tokens)
            self.wait(lambda: "↓ ≈10 토큰" in w.elapsed.text())
            self.assertNotIn("↑", w.elapsed.text())
        finally:
            gate.touch()
            self.idle()
        self.assertFalse(w.elapsed.text())
        self.assertNotIn("≈", w.activity.report())
        self.assertIn("↑", w.activity.tokens)
        self.assertIn("↓", w.activity.tokens)

    def test_bursts_after_input_start_at_one_and_final_usage_cancels_animation(self):
        w = self.launch("codex")
        p = w.chat
        p.set_state("running")
        self.addCleanup(p.set_state, "idle")
        def send(**usage):
            p.handle("tokens", dict(role=planner.CHAT, provider="codex", usage=usage))
        send(input=120)
        for n in range(5, 21):
            send(input=120, estimate=n)
        for n in (1, 2, 3, 20):
            self.wait(lambda: f"↓ ≈{n} 토큰" in w.elapsed.text(), timeout=2)
            p.tick()
            self.assertIn(f"↓ ≈{n} 토큰", w.elapsed.text())
        QTest.qWait(140)
        self.assertFalse(p.token_timer.isActive())
        self.assertIn("↓ ≈20 토큰", w.elapsed.text())
        send(input=120, estimate=1190)
        send(input=121, output=25)
        QTest.qWait(160)
        self.assertIn("↓ 25 토큰", w.elapsed.text())
        self.assertNotIn("≈", w.elapsed.toolTip())
        self.assertFalse(w.usage.tokens)

    def test_only_the_changing_side_is_visible_until_the_answer(self):
        w = self.launch("claude", language="en")
        chat = w.chat
        chat.set_state("running")
        self.addCleanup(chat.set_state, "idle")
        main = dict(role=planner.CHAT, provider="claude", model="same")

        def check(value, **usage):
            chat.handle("tokens", dict(main, usage=usage))
            self.wait(lambda: value + " tokens" in w.elapsed.text(), timeout=2)
            self.assertEqual(w.elapsed.text().count("↑") + w.elapsed.text().count("↓"), 1)
            self.assertNotIn("↑" if value.startswith("↓") else "↓", w.elapsed.toolTip())

        check("↑ 150", input=20, cached=100, write=30, output=0)
        check("↓ ≈12", input=20, cached=100, write=30, output=0, estimate=12)
        check("↓ 9", input=20, cached=100, write=30, output=9)
        chat.handle("activity", {"provider": "claude", "action": "read"})
        self.assertIn("↑ 150 tokens", w.elapsed.text())
        self.assertNotIn("↓", w.elapsed.text())
        check("↑ 180", input=20, cached=130, write=30, output=9)
        check("↓ ≈13", input=20, cached=130, write=30, output=9, estimate=4)
        check("↓ 11", input=20, cached=130, write=30, output=11)
        chat.activity.count(dict(main, usage=dict(input=20, cached=130, write=30, output=11)))
        chat.update_tokens()
        self.assertNotIn("↑", w.elapsed.text())  # the timer still belongs to the running task
        self.assertIn("↑ 180 · ↓ 11 tokens", chat.activity.tokens)

    def test_thinking_counter_moves_before_any_answer_or_usage_report(self):
        pieces = ["Checking the first part. ", "Checking the second part. ", "Checking the last part."]
        names = ("codex", "claude", "agy")
        self.state(**{who: {"thoughts": pieces} for who in names})
        w = self.launch(*names)
        for who in names:
            with self.subTest(who=who):
                self.send("Check the sections", provider=who)
                count = 0
                try:
                    for i, piece in enumerate(pieces):
                        count += len(piece.encode())
                        self.wait(lambda: f"↓ ≈{(count + 3) // 4} " in w.elapsed.text(), timeout=9)
                        self.assertNotIn("↑", w.elapsed.text())
                        self.assertEqual(w.state, "running")
                        self.assertFalse(w.activity.answers)
                        self.assertNotIn(piece.strip(), w.elapsed.toolTip())
                        (self.bin / f"continue-{who}-{i}").touch()
                finally:
                    for i in range(len(pieces)):
                        (self.bin / f"continue-{who}-{i}").touch()
                    self.idle()
                self.assertFalse(w.activity.live)
                self.assertNotIn("≈", w.activity.report())
                self.assertNotIn("estimate", w.activity.answers[-1]["usage"])
                pair = token_pair([w.activity.answers[-1]])
                self.assertIn("↑", pair)
                self.assertIn("↓", pair)
                self.assertTrue(any(pair in label.full for label in w.thread_view.findChildren(Elided)))

    def test_estimates_are_replaced_independently_and_never_billed(self):
        w = self.launch("claude", language="en")
        p = w.chat
        p.set_state("running")
        self.addCleanup(p.set_state, "idle")
        p.helper_work("a", "claude", "코드 작성", "same")
        main = dict(role=planner.CHAT, provider="claude", model="same")
        helper = dict(role="코드 작성", provider="claude", model="same", helper="a")
        p.handle("tokens", dict(main, usage={"input": 20, "cached": 40, "output": 3, "estimate": 10}))
        p.handle("tokens", dict(helper, usage={"estimate": 50}))
        self.wait(lambda: "↓ ≈63 tokens" in w.elapsed.text(), timeout=2)
        self.assertNotIn("↑", w.elapsed.text())
        self.assertEqual(p.helpers["a"].tokens.text(), "↓ ≈50 tokens")
        self.assertIn("estimate", w.elapsed.toolTip().lower())
        p.handle("tokens", dict(main, usage={"input": 20, "cached": 40, "output": 7}))
        self.assertIn("↓ ≈57 tokens", w.elapsed.text())
        p.handle("tokens", dict(helper, usage={"input": 2, "output": 35}))
        self.assertIn("↓ 42 tokens", w.elapsed.text())
        self.assertNotIn("↑", w.elapsed.text())
        self.assertNotIn("≈", w.elapsed.toolTip())
        self.assertFalse(w.usage.tokens)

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
        self.assertIn("↓ 8 tokens", w.elapsed.text())
        self.assertNotIn("↑", w.elapsed.text())
        chat.handle("tokens", dict(helper, helper="a", usage={"input": 60, "write": 20, "cached": 80, "output": 3}))
        self.assertIn("↓ 11 tokens", w.elapsed.text())
        self.assertNotIn("↑", w.elapsed.text())
        self.assertIn("New input 95 · Cached input 105 (52.5%)", w.elapsed.toolTip())
        self.assertIn("Main AI", w.elapsed.accessibleDescription())
        self.assertIn("Write code", w.elapsed.accessibleDescription())
        line = chat.helpers["a"]
        self.assertEqual(line.tokens.text(), "↓ 3 tokens")
        chat.handle("activity", dict(provider="claude", action="read", helper="a"))
        self.assertEqual(line.tokens.text(), "↑ 160 tokens")
        self.assertIn("↑ 200 tokens", w.elapsed.text())
        self.assertNotIn("↓", w.elapsed.text())
        self.assertFalse(w.usage.tokens)  # previews never debit the account display
        stage = planner.Stage("코드 작성", "code", "claude", "same", None)
        done = dict(helper, usage=dict(input=60, write=20, cached=80, output=4), elapsed=1, ok=True, files=[])
        chat.handle("helper", dict(id="a", state="done", stage=stage, answer=done, limits={}))
        chat.handle("tokens", dict(helper, helper="a", usage={"output": 300}))
        self.assertEqual(line.tokens.text(), "↑ 160 · ↓ 4 tokens")
        self.assertIn("↓ 12 tokens", w.elapsed.text())
        self.assertNotIn("↑", w.elapsed.text())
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
        self.assertIn("↑ 100,000 토큰", w.elapsed.text())
        self.assertNotIn("↓", w.elapsed.text())
        self.assertIn("신규 입력 7,000", w.elapsed.toolTip())
        p.helper_work("b", "agy", "조사")
        report = dict(provider="agy", role="조사", helper="b", usage={"output": 0})
        p.handle("tokens", report)
        self.assertIn("↓ 0 토큰", w.elapsed.text())
        self.assertNotIn("↑", w.elapsed.text())
        report["usage"] = {"input": 35, "cached": 21, "output": 3_456}
        p.handle("tokens", report)
        self.assertIn("↓ 3,456 토큰", w.elapsed.text())
        self.assertNotIn("↑", w.elapsed.text())
        QApplication.processEvents()
        self.assertGreaterEqual(w.elapsed.width(), w.elapsed.sizeHint().width())
        self.assertLess(w.elapsed.geometry().right(), p.interrupt_hint.geometry().left())
        self.assertEqual(token_pair([{"usage": {"output": True, "input": -12}}]), "")
        self.assertEqual(token_pair([{"usage": None}]), "")
        self.assertEqual(token_pair([{"usage": {"output": 4}}]), "↑ — · ↓ 4 토큰")
