"""/compact makes the chosen AI shorten its own conversation, and it changes nothing else in the chat."""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop.commands import matches
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_terminal.config import PROVIDERS
from nexus_terminal.planner import COMPACT

DONE = "대화를 압축했습니다"


class Compact(ChoiceFixture):
    def ask(self, name, text):
        self.send(text, provider=name)
        self.idle()
        return self.turns(name)[-1]["prompt"].partition("\n\n[Nexus]")[0]

    def compact(self, wait=True):
        w = self.win
        w.composer.editor.setPlainText("/comp")  # the menu completes it
        w.submit()
        if wait:
            self.idle()

    def compacted(self, name):
        """How often this client was asked to shorten its conversation, each in its own way."""
        if name == "codex":
            self.assertFalse(any(t["prompt"] == COMPACT for t in self.turns(name)))  # the model would only read the word
            return [c for c in self.calls(name) if c.get("compact")]
        return [t for t in self.turns(name) if t["prompt"] == COMPACT]

    def lines(self):
        return [part.text() for part in self.win.thread_view.findChildren(QLabel)]

    def test_every_ai_goes_on_in_the_same_conversation_also_after_a_restart(self):
        self.assertEqual([c.name for c in matches("/com")], [COMPACT])
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w = self.win
                w.new()
                self.idle()
                self.ask(name, "One")
                sid = w.active_id
                self.compact()
                call, = self.compacted(name)
                self.assertTrue(w.activity.phase.text().startswith(DONE), w.activity.phase.text())
                self.assertEqual(self.lines().count(DONE), 1)
                self.assertFalse(w.notice.isVisible(), w.notice_label.text())
                self.assertEqual(self.ask(name, "Two"), "Two")
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertEqual(self.lines().count(DONE), 1)
                self.compact()
                self.assertEqual(self.ask(name, "Three"), "Three")
                self.assertEqual({t["sid"] for t in self.turns(name)} | {c["sid"] for c in self.compacted(name)}, {call["sid"]})
                self.assertEqual(len(self.compacted(name)), 2)

    def test_what_the_ai_has_missed_still_reaches_it_and_nobody_hears_of_the_command(self):
        w = self.launch(*PROVIDERS)
        for history in (True, False):
            w.save(lambda d, h=history: edit_preferences(d, history=h))
            for main, other in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
                with self.subTest(main=main, history=history):
                    w.new()
                    self.idle()
                    self.ask(main, "FIRST-WORDS")
                    self.ask(other, "MISSED-WORDS")
                    self.send_choice(main)
                    self.compact()
                    prompt = self.ask(main, "Go on")
                    self.assertIn("MISSED-WORDS", prompt)
                    self.assertNotIn("FIRST-WORDS", prompt)
                    self.compact()
                    self.assertEqual(self.ask(main, "Further"), "Further")
                    prompt = self.ask(other, "And you?")
                    self.assertIn("Further", prompt)
                    self.assertNotIn(COMPACT, prompt)
                    self.assertNotIn("left out", prompt)
                    self.compact()
                    self.assertEqual(self.ask(other, "Alone again"), "Alone again")

    def send_choice(self, name):
        model = {"codex": "gpt-top", "claude": "claude-opus-9-9", "agy": "gemini-9-pro"}[name]
        self.win.composer.provider.select_choice((name, model))

    def test_only_the_command_changes_with_model_permission_and_instructions(self):
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")):
            with self.subTest(name):
                w.new()
                self.idle()
                self.ask(name, "One")
                self.pick((name, model), None, "read")
                w.save(lambda d: edit_preferences(d, instructions="Use orange."))
                self.compact()
                self.assertEqual(self.look(), ((name, model), None, "read", "read"))
                self.assertEqual(self.ask(name, "Two"), "Two")
                w.save(lambda d: edit_preferences(d, instructions=""))
                self.assertEqual(len({t["sid"] for t in self.turns(name)}), 1)

    def test_nothing_to_compact_costs_nothing_and_keeps_the_input(self):
        w = self.launch("codex", "claude")
        self.compact()
        self.assertIn("압축할 대화가 아직 없습니다", w.notice_label.text())
        self.ask("codex", "One")
        self.send_choice("claude")
        self.compact()
        self.assertIn("Claude에는 압축할", w.notice_label.text())
        self.assertFalse(self.turns("claude"))
        self.assertFalse(self.compacted("codex"))
        self.assertEqual(len(Archive.read(w.session)[0]), 1)

    def test_a_message_sent_meanwhile_waits_and_a_stop_or_a_limit_leaves_the_conversation_usable(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w.new()
                self.idle()
                self.state()
                self.ask(name, "One")
                self.state(**{name: {"compact_delay": 1.2}})
                w.session.pool.close()
                self.compact(wait=False)
                self.wait(lambda: self.compacted(name) and w.accept)
                self.compact(wait=False)  # once is enough
                self.assertIn("끝나면", w.notice_label.text())
                w.composer.editor.setPlainText("Two")
                w.submit()
                self.assertIsNotNone(w.waiting)
                self.wait(lambda: any(t["prompt"] == "Two" for t in self.turns(name)))
                self.idle()
                self.assertEqual(len(self.compacted(name)), 1)

                self.state(**{name: {"compact_delay": 8}})
                w.session.pool.close()
                self.compact(wait=False)
                self.wait(lambda: len(self.compacted(name)) == 2 and w.accept)
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
                self.idle()
                self.state()
                self.assertEqual(self.ask(name, "Three"), "Three")

                self.state(**{name: {"mode": "quota"}})
                w.session.pool.close()
                self.compact()
                self.assertTrue(w.session.retryable)
                self.state()
                w.chat.retry()
                self.wait(lambda: w.prompt is not None or w.state == "idle")
                if w.prompt:
                    w.prompt.yes.click()
                self.idle()
                self.assertTrue(w.activity.phase.text().startswith(DONE), w.activity.phase.text())
                self.assertEqual(self.ask(name, "Four"), "Four")
                self.assertEqual(len({t["sid"] for t in self.turns(name)}), 1)

    def test_claude_says_why_it_could_not(self):
        w = self.launch("claude")
        self.ask("claude", "One")
        self.state(claude={"too_short": "Not enough messages to compact."})
        w.session.pool.close()
        self.compact()
        self.assertNotIn(DONE, self.lines())
        self.assertEqual(w.activity.answers[-1]["text"], "Not enough messages to compact.")

    def test_a_compaction_that_claude_starts_itself_is_shown(self):
        w = self.launch("claude")
        self.state(claude={"events": [{"type": "system", "subtype": "status", "status": "compacting"},
                                      {"type": "system", "subtype": "status", "status": None},
                                      {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto"}},
                                      {"type": "system", "subtype": "status", "status": "requesting"}]})
        self.ask("claude", "One")
        steps = [e[2]["step"] for e in w.session.chat_events if e[1] == "step" and e[2]["step"]["title"] == COMPACT]
        self.assertEqual([s["state"] for s in steps], ["ok"])
        self.assertTrue(w.activity.phase.text().startswith("작업 완료"))
