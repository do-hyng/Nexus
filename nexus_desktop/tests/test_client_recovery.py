"""Resume through the real worker paths, including refusal before a client can hear anything."""
import os
from unittest.mock import patch

from PySide6.QtWidgets import QLabel

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests import test_retry_identity
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_terminal import team
from nexus_terminal.config import PROVIDERS
from nexus_terminal.sessions import Journal

CHANGED = "로그인한 계정이 바뀌어 지금 계정으로 이어 갑니다."
ENGLISH = "You signed in with another account. This chat continues with it."
TASK = {"role": "docs", "task": "List the source files."}


class ClientRecovery(ChoiceFixture):
    def ask(self, name, words):
        self.send(words, provider=name)
        self.idle()

    def reopen(self):
        sid = self.win.active_id
        w = self.restart()
        w.restore(sid)
        self.idle()
        return w

    def lines(self):
        return [item.text() for item in self.win.thread_view.findChildren(QLabel)]

    def test_missing_record_does_not_compact_an_empty_session_then_recovers_long_chat_once(self):
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w = self.win
                w.new()
                self.idle()
                self.state(**{name: {"text": "Decision-532\n" + "Background notes. " * 2820}})
                self.ask(name, "Preserve the footer")
                old = self.turns(name)[-1]
                self.state(**{name: {"gone": True}})
                w = self.reopen()
                w.save(lambda d: edit_preferences(d, instructions="Use plain text."))
                self.chat("/compact")
                self.assertIn("이 AI의 대화를 이어갈 수 없어 압축하지 않았습니다.", self.lines())
                self.assertEqual(self.turns(name)[-1]["sid"], old["sid"])
                self.assertFalse(any(c.get("compact") for c in self.calls(name)))
                self.ask(name, "Do it now")
                current = self.turns(name)[-1]
                self.assertNotEqual(current["sid"], old["sid"])
                self.assertLess(len(current["prompt"]), 18000)
                for part in ("Preserve the footer", "Decision-532", "Do it now"):
                    self.assertEqual(current["prompt"].count(part), 1)
                self.assertNotIn("/compact", current["prompt"])
                self.assertIn("Use plain text.", self.connections(name)[-1]["rules"])
                if name == "agy":
                    tried = self.connections(name)[-3:]
                    self.assertEqual([c["connect"] for c in tried], ["session/resume", "session/load", "session/new"])
                    self.assertEqual(len({c["pid"] for c in tried}), 1)
                self.state()
                self.reopen()
                self.ask(name, "Next")
                last = self.turns(name)[-1]
                self.assertEqual((last["sid"], last["prompt"]), (current["sid"], "Next"))

    def test_retry_after_limit_lost_record_changed_account_and_late_message(self):
        self.launch(*PROVIDERS, language="en")
        for name in PROVIDERS:
            with self.subTest(name):
                w = self.win
                w.new()
                self.idle()
                self.state()
                self.ask(name, "Project Violet")
                w.session.pool.close()
                self.state(**{name: {"mode": "quota", "update": "Checking."}})
                incoming = Journal.incoming
                sent = []

                def late(journal, close=False):
                    if close and journal.state == "running" and not sent:
                        sent.append(journal.enqueue("Leave margins unchanged"))
                    return incoming(journal, close)

                with patch.object(Journal, "incoming", late):
                    self.ask(name, "Check the palette")
                self.assertTrue(w.session.retryable and sent)
                old = self.turns(name)[-1]
                self.state(**{name: {"gone": True, "user": "second"}})
                w = self.reopen()
                test_retry_identity.RetryIdentity.retry(self, w)
                self.assertFalse(w.session.pending)
                current = self.turns(name)[-1]
                self.assertNotEqual(current["sid"], old["sid"])
                for part in ("Project Violet", "Check the palette", "Leave margins unchanged"):
                    self.assertEqual(current["prompt"].count(part), 1)
                self.assertNotIn(ENGLISH, current["prompt"])
                self.assertEqual(self.lines().count(ENGLISH), 1)
                self.reopen()
                self.assertEqual(self.lines().count(ENGLISH), 1)

    def test_stopped_turns_unread_report_reaches_the_replacement_once(self):
        task = {"role": "research", "task": "Read the release notes.", "background": True}
        self.state(codex={"handoffs": [task], "delay": 8}, agy={"text": "REPORT-445"})
        w = self.launch("codex", "agy")
        w.save(lambda d: team.set_helper(d, "research", provider="agy"))
        self.send("Find the notes", provider="codex")
        self.wait(lambda: w.session.pending and any(r["kind"] == "report" for r in w.session.pending[0].stages[0].owed))
        w.stop()
        self.idle()
        self.state(codex={"user": "other", "gone": True})
        self.reopen()
        self.ask("codex", "Continue")
        self.ask("codex", "Next")
        self.assertEqual(len(self.turns("codex")), 3)
        old, first, last = self.turns("codex")
        self.assertNotEqual(old["sid"], first["sid"])
        self.assertEqual(first["prompt"].count("REPORT-445"), 1)
        self.assertEqual((last["sid"], last["prompt"]), (first["sid"], "Next"))

    def test_unrelated_session_is_never_replaced_and_antigravity_loads_if_possible(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w.new()
                self.idle()
                self.state()
                self.ask(name, "One")
                original = self.turns(name)[-1]
                w.session.pool.close()
                self.state(**{name: {"gone": "other"}})
                self.ask(name, "Two")
                self.assertTrue(w.session.retryable)
                self.assertEqual(len(self.turns(name)), 1)
                if name == "agy":
                    self.state(agy={"gone": "load"})
                    test_retry_identity.RetryIdentity.retry(self, w)
                    self.assertFalse(w.session.pending)
                    self.assertEqual(self.connections(name)[-1]["connect"], "session/load")
                    last = self.turns(name)[-1]
                    self.assertEqual((last["sid"], last["prompt"]), (original["sid"], "Two"))

    def test_a_helper_cannot_switch_the_main_account_or_keep_an_old_process_alive(self):
        os.environ["CODEX_HOME"] = str(self.tmp)
        stamp = self.tmp / "auth.json"
        stamp.write_bytes(b"first")
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w.new()
                self.idle()
                self.state()
                w.save(lambda d, p=name: team.set_helper(d, "docs", provider=p))
                self.ask(name, "First")
                first = self.turns(name)[-1]
                account = w.session.journal.accounts[name]
                w.usage.tokens[name] = 999_999
                other = "claude" if name == "codex" else "codex"
                self.state(**{name: {"user": "second"}, other: {"handoffs": [TASK]}})
                if name == "codex":
                    stamp.write_bytes(b"second")
                self.ask(other, "Ask for a list")
                self.assertIn(TASK["task"], self.turns(name)[-1]["prompt"])
                self.assertEqual(w.session.journal.accounts[name], account)
                self.assertNotEqual(w.usage.account(name), account)
                self.assertLess(w.usage.tokens[name], 999_999)
                self.assertNotIn(CHANGED, self.lines())
                self.ask(name, "Go on")
                second = self.turns(name)[-1]
                self.assertNotEqual(first["pid"], second["pid"])
                self.assertEqual(first["sid"], second["sid"])
                self.assertNotEqual(w.session.journal.accounts[name], account)
                self.assertEqual(w.usage.account(name), w.session.journal.accounts[name])
                self.ask(name, "Again")
                third = self.turns(name)[-1]
                self.assertEqual((third["pid"], third["prompt"]), (second["pid"], "Again"))
                self.assertEqual(self.lines().count(CHANGED), 1)

    def test_codex_encrypted_context_refusal_can_only_start_over_before_work(self):
        w = self.launch("codex")
        for acted in (True, False):
            with self.subTest(acted=acted):
                w.new()
                self.idle()
                self.state()
                self.chat("Original")
                old = self.turns()[-1]
                w.session.pool.close()
                self.state(codex={"user": "another", "encrypted": old["sid"], "acted": acted})
                before = len(self.turns())
                self.chat("Continue")
                turns = self.turns()[before:]
                self.assertEqual(len(turns), 1 if acted else 2)
                self.assertEqual(w.session.retryable, acted)
                if not acted:
                    self.assertNotEqual(old["sid"], turns[-1]["sid"])
                    for part in ("Original", "Continue"):
                        self.assertEqual(turns[-1]["prompt"].count(part), 1)

    def test_codex_compact_follows_live_model_and_reports_actual_settings_on_older_clients(self):
        w = self.launch("codex")
        for older in (False, True):
            with self.subTest(older=older):
                w.new()
                self.idle()
                self.state(codex={"mode": "older" if older else "ok"})
                self.pick(("codex", "gpt-mini"), "low", "auto")
                self.chat("One")
                old = self.turns()[-1]
                self.pick(("codex", "gpt-top"), "high", "auto")
                self.chat("/compact")
                self.assertIn("대화를 압축했습니다", self.lines())
                actual = [c for c in self.calls() if c.get("compact")][-1]
                self.assertEqual(actual["pid"], old["pid"])
                expected = ("gpt-mini", "low") if older else ("gpt-top", "high")
                self.assertIn(expected[0], w.activity.logs.toPlainText())
                for record in (actual, w.activity.answers[-1]):
                    self.assertEqual((record["model"], record["effort"]), expected)
                self.chat("Two")
                last = self.turns()[-1]
                self.assertEqual((last["sid"], last["model"], last["effort"]), (old["sid"], "gpt-top", "high"))

    def test_claude_refuses_cross_account_resume_before_initialize(self):
        self.launch("claude")
        self.ask("claude", "Project Violet")
        self.state(claude={"user": "second", "account_stop": True})
        self.reopen()
        self.ask("claude", "Continue")
        first, second = self.turns("claude")
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertEqual(self.lines().count(CHANGED), 1)
        for part in ("Project Violet", "Continue"):
            self.assertEqual(second["prompt"].count(part), 1)

    def test_claude_connector_wait_only_on_main_and_resume_even_after_another_restart(self):
        for key in ("MCP_CONNECTION_NONBLOCKING", "MCP_CONNECT_TIMEOUT_MS", "CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG"):
            os.environ.pop(key, None)
        w = self.launch("claude", "codex")
        w.save(lambda d: team.set_helper(d, "docs", provider="claude"))
        self.state(codex={"handoffs": [TASK]})
        self.ask("codex", "Make a list")
        helper = self.turns("claude")[-1]
        self.assertFalse(set(helper["env"]) & {"MCP_CONNECTION_NONBLOCKING", "MCP_CONNECT_TIMEOUT_MS"})
        self.ask("claude", "Describe it")
        self.state(claude={"user": "second"})
        self.reopen()
        self.ask("claude", "Continue")
        os.environ.update(MCP_CONNECTION_NONBLOCKING="1", MCP_CONNECT_TIMEOUT_MS="5000")
        self.reopen()
        self.ask("claude", "Next")
        starts = self.connections("claude")
        self.assertEqual(len({c["sid"] for c in starts}), 1)
        self.assertEqual([c["startup"] for c in starts], [
            ["0", "3000", None], ["0", "3000", "1"], ["1", "5000", "1"]])
