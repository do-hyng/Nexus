"""/compact makes the chosen AI shorten its own conversation, and it changes nothing else in the chat."""
import json
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import engine
from nexus_desktop.commands import matches
from nexus_desktop.engine import UNSAVED, Archive, edit_preferences
from nexus_desktop.tests import test_retry_identity, test_typing
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_main_agent import CODE
from nexus_desktop.widgets import TextView
from nexus_terminal import app, lead, team
from nexus_terminal.config import PROVIDERS, ConfigError, file_lock
from nexus_terminal.planner import COMPACT
from nexus_terminal.sessions import Journal, digest, unseal
from nexus_terminal.transport import Pipe
from nexus_terminal.workers import Worker

DONE, REFUSED = "대화를 압축했습니다", "압축하지 못했습니다"
SAID = {"codex": "Context compacted", "claude": "Conversation compacted", "agy": "Conversation compacted"}  # in the chat, as each client puts it


class Compact(ChoiceFixture):
    retry = test_retry_identity.RetryIdentity.retry
    command = "/compact   Keep the test results  "

    def test_stop_or_failed_preparation_returns_the_command_before_waiting_and_new_words(self):
        for name in ("claude", "agy"):
            with self.subTest(name=name):
                w = self.launch(name)
                self.ask(name, "First")
                gate = test_typing.Typing.pause(self, w.session, "prepare", fail=name == "agy")
                self.send(self.command)
                test_typing.Typing.enter(self, "Second")
                if name == "claude":
                    w.stop()
                QTest.keyClicks(w.composer.editor, "Draft")
                gate.set()
                self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), self.command + "\n\nSecond\n\nDraft")
                self.assertEqual(len(self.turns(name)), 1)
                w.close()

    def test_a_declined_permission_keeps_the_unsent_command(self):
        w = self.launch("claude")
        self.ask("claude", "First")
        with patch.object(w.session, "_approved", side_effect=ConfigError("Permission changed")):
            self.send(self.command)
            QTest.keyClicks(w.composer.editor, "Later")
            self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), self.command + "\n\nLater")
        self.assertEqual(len(self.turns("claude")), 1)

    def test_the_command_changes_hands_when_the_client_pipe_takes_it(self):
        send = Pipe.send

        def broken(pipe, packet):
            if packet.get("type") == "user" or packet.get("method") == "session/prompt":
                raise BrokenPipeError("failed before dispatch")
            send(pipe, packet)

        for name in ("claude", "agy"):
            with self.subTest(name=name):
                w = self.launch(name)
                self.ask(name, "First")
                with patch.object(Pipe, "send", broken):
                    self.chat(self.command)
                self.assertEqual(len(self.turns(name)), 1)
                self.assertEqual(w.composer.editor.toPlainText(), self.command)
                with patch.object(w.session, "_keep_links", side_effect=ConfigError("failed after dispatch")):
                    self.chat(self.command)
                self.assertEqual(len(self.turns(name)), 2)
                self.assertEqual(w.composer.editor.toPlainText(), "Keep the test results" if name == "agy" else "")
                w.close()

    def ask(self, name, text):
        self.send(text, provider=name)
        self.idle()
        return self.turns(name)[-1]["prompt"]

    def compact(self, wait=True):
        w = self.win
        w.composer.editor.setPlainText("/comp")  # the menu completes it
        w.submit()
        if wait:
            self.idle()

    def compact_as_a_turn(self):
        """What 0.4.3 made of it. Its chats still hold such turns."""
        self.win.launch(self.win.chat, COMPACT)
        self.idle()

    def compacted(self, name):
        """How often this client was asked to shorten its conversation, each in its own way."""
        if name == "codex":
            self.assertFalse(any(t["prompt"] == COMPACT for t in self.turns(name)))  # the model would only read the word
            return [c for c in self.calls(name) if c.get("compact")]
        return [t for t in self.turns(name) if t["prompt"] == COMPACT]

    def at_work(self, name, count):
        self.wait(lambda: len(self.compacted(name)) == count and self.win.state == "running")

    def lines(self):
        return [part.text() for part in self.win.thread_view.findChildren(QLabel)]

    def marks(self):
        return [line for line in self.lines() if line in SAID.values()]

    def order(self):
        """What the chat shows from top to bottom: messages, answers and lines."""
        body, found = self.win.thread_body, []
        for i in range(body.count()):
            part = body.itemAt(i)
            parts = [part.widget()] if part.widget() else \
                [part.layout().itemAt(n).widget() for n in range(part.layout().count())] if part.layout() else []
            for widget in filter(None, parts):
                found += [v.toPlainText() for v in widget.findChildren(TextView)] or \
                    ["\n".join(t.text() for t in widget.findChildren(QLabel))]
        return found

    def fresh(self, name=None, **state):
        self.win.new()
        self.idle()
        self.next_start(**({name: state} if name else {}))

    def next_start(self, **state):
        """What the clients do from now on. One that is still running would not notice."""
        self.state(**state)
        self.win.session.pool.close()

    def cut_short(self, name, text):
        self.next_start(**{name: {"mode": "quota", "update": "HALF-DONE"}})
        self.ask(name, text)
        self.assertTrue(self.win.session.retryable)
        self.next_start()

    def stored(self):
        """The saved chat, apart from what the clients know of their own conversations."""
        journal = self.win.session.journal
        with journal.connect() as db:
            state, body = db.execute("SELECT state, data FROM sessions WHERE id=?", (journal.sid,)).fetchone()
        return state, {key: value for key, value in unseal(body).items() if key not in ("links", "accounts")}

    def requests(self):
        return [turn["request"] for turn in Archive.read(self.win.session)[0]]

    def test_every_ai_goes_on_in_the_same_conversation_also_after_a_restart(self):
        self.assertEqual([c.name for c in matches("/com")], [COMPACT])
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w = self.win
                self.fresh()
                self.ask(name, "One")
                sid = w.active_id
                self.compact()
                call, = self.compacted(name)
                self.assertTrue(w.activity.summary.startswith(DONE), w.activity.summary)
                self.assertEqual(self.marks(), [SAID[name]])
                self.assertNotIn(COMPACT, self.lines())
                self.assertFalse(w.notice.isVisible(), w.notice_label.text())
                self.assertEqual(self.ask(name, "Two"), "Two")
                self.compact()
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertEqual(self.marks(), [SAID[name]] * 2)  # also the one that nothing has followed yet
                self.assertEqual(self.requests(), ["One", "Two"])
                self.compact()
                self.assertEqual(self.ask(name, "Three"), "Three")
                self.assertEqual({t["sid"] for t in self.turns(name)} | {c["sid"] for c in self.compacted(name)}, {call["sid"]})
                self.assertEqual(len(self.compacted(name)), 3)

    def test_what_the_ai_has_missed_still_reaches_it_and_nobody_hears_of_the_command(self):
        """``older``: also in a chat of 0.4.3, which counted each one as a turn."""
        w = self.launch(*PROVIDERS)
        for history, older in ((True, False), (False, False), (True, True)):
            w.save(lambda d, h=history: edit_preferences(d, history=h))
            compact = self.compact_as_a_turn if older else self.compact
            for main, other in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
                with self.subTest(main=main, history=history, older=older):
                    self.fresh()
                    self.ask(main, "FIRST-WORDS")
                    self.ask(other, "MISSED-WORDS")
                    self.send_choice(main)
                    self.compact()
                    prompt = self.ask(main, "Go on")
                    self.assertIn("MISSED-WORDS", prompt)
                    self.assertNotIn("FIRST-WORDS", prompt)
                    compact()
                    self.assertEqual(self.ask(main, "Further"), "Further")
                    prompt = self.ask(other, "And you?")
                    self.assertIn("Further", prompt)
                    self.assertNotIn(COMPACT, prompt)
                    self.assertNotIn("left out", prompt)
                    compact()
                    self.assertEqual(self.ask(other, "Alone again"), "Alone again")

    def send_choice(self, name):
        model = {"codex": "gpt-top", "claude": "claude-opus-9-9", "agy": "gemini-9-pro"}[name]
        self.win.composer.provider.select_choice((name, model))

    def test_only_the_command_changes_with_model_permission_and_instructions(self):
        w = self.launch(*PROVIDERS)
        for name, model in (("codex", "gpt-top"), ("claude", "claude-opus-9-9"), ("agy", "gemini-9-pro")):
            with self.subTest(name):
                self.fresh()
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
        self.assertEqual(w.composer.editor.toPlainText(), "/comp")
        self.assertFalse(self.turns("claude"))
        self.assertFalse(self.compacted("codex"))
        self.assertEqual(self.requests(), ["One"])

    def test_a_task_that_was_cut_short_is_still_there_to_retry(self):
        """``by``: whose conversation is shortened in between. ``restart``: before that, after it or not at all."""
        self.launch(*PROVIDERS)
        for name, by, history, restart in (("codex", "codex", True, "after"), ("claude", "claude", False, "after"),
                                           ("agy", "agy", True, "before"), ("codex", "claude", True, "before"),
                                           ("claude", "claude", True, ""), ("agy", "codex", False, "after")):
            with self.subTest(name, by=by, history=history, restart=restart):
                w = self.win
                w.save(lambda d, h=history: edit_preferences(d, history=h))
                self.fresh()
                self.ask(by, "FIRST-WORDS")
                self.cut_short(name, "BUILD-IT")
                sid, before = w.active_id, self.stored()
                if restart == "before":
                    w = self.restart()
                    w.restore(sid)
                    self.idle()
                self.send_choice(by)
                self.compact()
                self.assertTrue(w.activity.summary.startswith(DONE), w.activity.summary)
                self.assertEqual(self.stored(), before)
                if restart == "after":
                    w = self.restart()
                    w.restore(sid)
                    self.idle()
                self.assertFalse(w.resume.isHidden())
                self.assertEqual(self.marks(), [SAID[by]] * (history or not restart))  # named after the one who did it
                self.retry(w)
                last = self.turns(name)[-1]
                self.assertTrue(last["prompt"].endswith(app.CONTINUE), last["prompt"])
                self.assertNotIn(COMPACT, last["prompt"])
                self.assertEqual(last["sid"], self.turns(name)[-2]["sid"])
                self.assertFalse(w.session.pending)
                self.assertEqual(self.requests(), ["FIRST-WORDS", "BUILD-IT"])
                other = next(p for p in PROVIDERS if p not in (name, by))
                prompt = self.ask(other, "And you?")
                self.assertIn("BUILD-IT", prompt)
                self.assertNotIn(COMPACT, prompt)

    def test_a_client_that_refuses_says_why_and_changes_nothing(self):
        w = self.launch(*PROVIDERS)
        limit = "사용 한도에 도달했습니다"
        for name, state, why, reported in (
                ("claude", {"mode": "quota"}, limit, True),
                ("claude", {"mode": "quota", "silent_limit": True}, "hit your usage limit", True),
                ("claude", {"too_short": "Not enough messages to compact."}, "Not enough messages to compact.", True),
                ("codex", {"mode": "quota", "refusal": "Your workspace is out of credits. Add credits to continue."}, limit, True),
                ("codex", {"mode": "quota", "code": "other", "refusal": "The summary failed."}, "The summary failed.", True),
                ("agy", {"mode": "quota_notice"}, limit, True), ("agy", {"mode": "quota_notice"}, limit, False),
                ("agy", {"mode": "quota_notice", "notice": "agent executor error: context summarization: Bad Gateway"},
                 "context summarization: Bad Gateway", True)):
            for open_task in (False, True):
                with self.subTest(name, state=state, open_task=open_task):
                    self.fresh()
                    w.save(lambda d, h=reported: edit_preferences(d, history=h))
                    self.ask(name, "One")
                    if open_task:
                        self.cut_short(name, "BUILD-IT")
                    before = self.stored()
                    self.next_start(**{name: state})
                    self.compact()
                    self.assertFalse(self.marks())
                    self.assertEqual(self.lines().count(REFUSED), 1)
                    self.assertTrue(any(why in line for line in self.lines()), self.lines()[-4:])
                    self.assertTrue(w.activity.summary.startswith(REFUSED), w.activity.summary)
                    self.assertEqual(self.stored(), before)
                    self.assertEqual(not w.resume.isHidden(), open_task)
                    self.next_start()
                    if open_task:
                        self.retry(w)
                        self.assertTrue(self.turns(name)[-1]["prompt"].endswith(app.CONTINUE))
                    self.compact()
                    self.assertEqual(len(self.marks()), 1)
                    self.assertEqual(self.ask(name, "Next"), "Next")
                    self.assertEqual(self.requests(), ["One", *(["BUILD-IT"] if open_task else []), "Next"])

    def test_a_stop_right_after_a_refusal_leaves_no_answer_behind(self):
        w = self.launch("claude")
        self.ask("claude", "One")
        self.cut_short("claude", "BUILD-IT")
        before, shown = self.stored(), self.order()
        self.next_start(claude={"mode": "quota", "silent_limit": True})
        turn = Worker.turn

        def turned(worker, prompt, clock, col):
            turn(worker, prompt, clock, col)
            if prompt == COMPACT:
                w.session.cancel.set()  # Esc, before Nexus has looked at the result

        with patch.object(Worker, "turn", turned):
            self.compact()
        line, = [part for part in self.order() if part not in shown]
        self.assertIn("사용자가 취소했습니다", line)
        self.assertEqual(self.stored(), before)
        self.next_start()
        self.retry(w)
        self.assertEqual(self.requests(), ["One", "BUILD-IT"])

    def test_a_message_sent_meanwhile_waits_and_a_stop_leaves_everything_as_it_was(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                self.fresh()
                self.ask(name, "One")
                self.next_start(**{name: {"compact_delay": 1.2}})
                self.compact(wait=False)
                self.at_work(name, 1)
                self.compact(wait=False)  # once is enough
                self.assertIn("끝나면", w.notice_label.text())
                w.composer.editor.setPlainText("Two")
                w.submit()
                self.assert_waits(w.chat.queue.held[-1])
                self.assertIn("압축이 끝나면 보내기", w.hint.text())
                self.wait(lambda: any(t["prompt"] == "Two" for t in self.turns(name)))
                self.idle()
                self.assertEqual(len(self.compacted(name)), 1)

                self.cut_short(name, "BUILD-IT")
                before = self.stored()
                self.next_start(**{name: {"compact_delay": 30}})
                self.compact(wait=False)
                self.at_work(name, 2)
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
                self.idle()
                self.assertIn("사용자가 취소했습니다", self.lines())
                self.assertEqual(self.stored(), before)
                self.assertFalse(w.resume.isHidden())

                self.compact(wait=False)
                self.at_work(name, 3)
                w.composer.editor.setPlainText("Three")
                w.submit_now()  # it can't wait, and it ends the open task like any other message
                self.wait(lambda: self.turns(name)[-1]["prompt"].endswith("Three"))
                self.idle()
                self.assertEqual(self.requests(), ["One", "Two", "BUILD-IT", "Three"])
                self.assertEqual(len({t["sid"] for t in self.turns(name)}), 1)

    def test_a_helper_still_sees_the_last_two_exchanges(self):
        self.launch("codex", "claude")
        for older in (False, True):
            for history in (True, False):
                with self.subTest(older=older, history=history):
                    w = self.win
                    w.save(lambda d, h=history: edit_preferences(d, history=h))
                    self.fresh()
                    for text in ("ZERO", "FIRST", "SECOND"):
                        self.ask("codex", text)
                    for _ in range(2):
                        self.compact_as_a_turn() if older else self.compact()
                    self.next_start(codex={"handoffs": [CODE]})
                    self.ask("codex", "THIRD")
                    context = json.loads(self.turns("claude")[-1]["prompt"].partition("[Excerpts of this chat, for reference]\n")[2].partition("\n")[0])
                    # The short history of a chat that is not recorded only reaches four turns back.
                    self.assertEqual([row["user"] for row in context["previous"]], ["FIRST", "SECOND"])
                    self.assertEqual(context["current_user"], ["THIRD"])

    def test_a_compaction_that_0_4_3_could_not_finish_is_no_task(self):
        """It was kept as one to retry, in place of what the user might have had there before."""
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                self.fresh()
                self.ask(name, "One")
                self.next_start(**{name: {"mode": "quota"}})
                self.compact_as_a_turn()
                sid = self.win.active_id
                self.assertTrue(self.win.session.retryable)
                self.state()
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertTrue(w.resume.isHidden())
                self.assertEqual(self.requests(), ["One"])
                self.assertEqual(self.ask(name, "Two"), "Two")  # and not only a word to go on
                self.assertEqual(self.requests(), ["One", "Two"])
                self.assertEqual(len({t["sid"] for t in self.turns(name)}), 1)

    def test_it_works_first_thing_in_an_older_shared_chat(self):
        """0.4.0 to 0.4.2 noted the Codex conversation of a shared chat under a name of its own."""
        w = self.launch("codex")

        def key(provider):
            return digest(json.dumps(["main", provider, team.RECALL]))

        offered = team.offered
        with patch.object(engine, "main_key", key), patch.object(lead, "key_for", key), \
                patch.object(team, "offered", lambda tools: [t for t in offered(tools) if t != team.RECALL]):
            self.ask("codex", "One")
            sid = w.active_id
            w.session.pool.close()
        self.assertEqual(list(w.session.journal.links), [key("codex")])
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.compact()
        self.assertEqual(len(self.compacted("codex")), 1, w.notice_label.text())
        self.assertEqual(self.ask("codex", "Two"), "Two")
        self.assertEqual(len({t["sid"] for t in self.turns("codex")}), 1)

    def test_compaction_preserves_the_author_across_two_restarts(self):
        from nexus_desktop.tests.test_interrupted_files import edits
        w = self.launch(*PROVIDERS)
        for name, by in (("codex", "codex"), ("claude", "agy"), ("agy", "claude")):
            with self.subTest(name=name, by=by):
                self.fresh()
                self.ask(by, "Start here")
                case = {"mode": "quota_late" if name == "agy" else "quota", "update": "Editing the app."}
                if name == "codex":
                    case["events"] = edits("partial.py")
                self.next_start(**{name: case})
                self.ask(name, "Update the app and run tests")
                sid = w.active_id
                self.next_start()
                w = self.restart()
                w.restore(sid)
                self.idle()
                files = list(w.session.turn.interrupted_files)
                self.assertTrue(files)
                self.send_choice(by)
                self.compact()
                self.assertTrue(w.activity.summary.startswith(DONE))
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertTrue(w.session.retryable)
                self.assertEqual(w.session.turn.interrupted_files, files)
                self.assertIn((name, files[0]), w.session.written)

    def test_focus_after_the_command_never_replaces_a_retry(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                self.fresh()
                self.ask(name, "First")
                self.cut_short(name, "Finish this task")
                self.send_choice(name)
                before = self.stored()
                text = "/compact Keep the file names and tests"
                self.chat(text)
                self.assertEqual(self.stored(), before)
                self.assertTrue(w.session.retryable)
                if name == "claude":
                    self.assertEqual(self.turns(name)[-1]["prompt"], text)
                    self.assertTrue(w.activity.summary.startswith(DONE))
                else:
                    self.assertEqual(len(self.turns(name)), 2)
                    self.assertIn("/compact", w.notice_label.text())
                    self.assertEqual(w.composer.editor.toPlainText(), text)
                    w.composer.editor.clear()
                self.retry(w)
                self.assertEqual(self.requests(), ["First", "Finish this task"])

    def test_the_command_within_a_message_is_only_text(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                self.fresh()
                self.ask(name, "One")
                texts = ("이 대화를 /compact 해도 괜찮을까?", "What does /compact do?\n/compact\nExplain it.", "Run src/compact")
                for text in texts:
                    self.assertEqual(self.ask(name, text), text)
                self.assertFalse(self.compacted(name))
                self.assertFalse(self.marks())
                self.assertEqual(self.requests(), ["One", *texts])
                self.compact()  # and alone it still is the command
                self.assertEqual(len(self.compacted(name)), 1)
                self.assertEqual(self.requests(), ["One", *texts])
                self.assertFalse(w.notice.isVisible(), w.notice_label.text())

    def test_an_empty_line_below_the_command_makes_it_no_message(self):
        w = self.launch("claude")
        self.ask("claude", "One")
        for text in ("/compact\n", "\n /Compact \n\n"):
            self.assertEqual([c.name for c in matches(text, exact=True)], [COMPACT])
            w.composer.editor.setPlainText(text)
            w.submit()
            self.idle()
        self.assertEqual(len(self.marks()), 2)
        self.assertEqual(self.requests(), ["One"])
        for text in ("/compact\nand go on", "/compact now"):
            self.assertEqual([c.name for c in matches(text, exact=True)], [COMPACT])
        for text in ("/compact.md", "/compact/folder", "/compactor now", "src/compact\n"):
            self.assertFalse(matches(text, exact=True))

    def test_antigravity_compacts_then_works_on_just_the_follow_up(self):
        w = self.launch("agy", "codex")
        self.send_choice("agy")
        self.chat("/compact First")
        self.assertTrue(self.turns("agy")[-1]["prompt"].startswith("First"))
        self.ask("codex", "Earlier work")
        self.send_choice("agy")
        self.chat("/compact Check the results")
        prompt = self.turns("agy")[-1]["prompt"]
        self.assertEqual(self.turns("agy")[-2]["prompt"], COMPACT)
        self.assertNotIn(COMPACT, prompt)
        self.assertTrue(self.marks())
        self.assertIn("Earlier work", prompt)
        self.assertTrue(prompt.endswith("Check the results"))
        self.assertEqual(self.requests(), ["First", "Earlier work", "Check the results"])

    def test_start_now_during_compaction_uses_the_new_message_once(self):
        w = self.launch("agy")
        self.ask("agy", "First")
        self.next_start(agy={"compact_delay": 30})
        self.send("/compact Check the results")
        self.at_work("agy", 1)
        w.composer.editor.setPlainText("New message")
        self.state()
        w.submit_now()
        self.idle()
        self.assertFalse(w.chat.handing_over)
        self.assertEqual(w.composer.editor.toPlainText(), "Check the results")
        self.assertEqual(self.requests(), ["First", "New message"])

    def test_an_aborted_follow_up_returns_queued_text_in_order(self):
        w = self.launch("agy")
        self.ask("agy", "First")
        self.next_start(agy={"compact_delay": 1.2})
        self.send("/compact Check the results")
        self.at_work("agy", 1)
        with patch.object(w.session, "prepare", side_effect=ConfigError("Temporary model failure")):
            w.composer.editor.setPlainText("Also check the files")
            w.submit()
            self.assertTrue(w.chat.messages.waiting)
            self.idle()
        self.assertFalse(w.chat.messages.waiting)
        self.assertEqual(w.composer.editor.toPlainText(), "Check the results\n\nAlso check the files")
        self.assertEqual(self.requests(), ["First"])

    def test_antigravity_does_not_start_the_follow_up_after_a_failed_compaction(self):
        w = self.launch("agy")
        self.ask("agy", "First")
        self.next_start(agy={"mode": "quota_notice"})
        self.chat("/compact Run the tests")
        self.assertEqual([t["prompt"] for t in self.turns("agy")][1:], [COMPACT])
        self.assertTrue(w.activity.summary.startswith(REFUSED))
        self.assertEqual(w.composer.editor.toPlainText(), "Run the tests")
        self.assertEqual(self.requests(), ["First"])

    def test_changed_settings_keep_their_place_beside_it(self):
        w = self.launch("claude", "codex")
        self.ask("claude", "One")
        sid = w.active_id
        self.pick(("claude", "claude-opus-9-9"), None, "read")
        self.next_start(claude={"compact_delay": 1.5})
        self.compact(wait=False)
        self.at_work("claude", 1)
        w.composer.provider.select_choice(("codex", "gpt-top"))
        self.idle()
        first, = Archive.read(w.session)[0]
        self.assertEqual([line["kind"] for line in first["after"]], ["model", "access", "compact"])
        self.assertEqual([line["kind"] for line in w.session.picks], ["model"])
        self.ask("codex", "Two")
        w = self.restart()
        w.restore(sid)
        self.idle()
        shown = [next((word for word in ("One", "Two", "Opus", "읽기 전용", SAID["claude"], "GPT Top") if word in part), None)
                 for part in self.order()]
        self.assertEqual([word for word in shown if word], ["One", "Opus", "읽기 전용", SAID["claude"], "GPT Top", "Two"], self.order())

    def test_it_waits_for_nobody_and_goes_on_in_the_background(self):
        """It touches no file, so a chat that works in the same folder doesn't matter."""
        w = self.launch("codex", "claude")
        self.ask("claude", "One")
        sid = w.active_id
        self.next_start(codex={"delay": 6}, claude={"compact_delay": 1})
        w.new()
        self.idle()
        self.send("Write for a while", provider="codex")
        self.wait(lambda: self.turns("codex"))
        writer = w.chat
        w.restore(sid)
        self.wait(lambda: w.active_id == sid and w.state == "idle")
        mine = w.chat
        self.assertIsNot(mine, writer)
        self.compact(wait=False)
        self.at_work("claude", 1)
        w.new()
        self.wait(lambda: mine.state == "idle")
        self.assertEqual(writer.state, "running")
        self.assertTrue(mine.unread)
        self.assertEqual(self.requests(), [])
        w.restore(writer.active_id)
        self.wait(lambda: w.chat is writer)
        w.chat.stop()
        self.idle()

    def test_a_store_that_fails_or_belongs_to_another_window_loses_nothing(self):
        w = self.launch("claude")
        self.enterContext(patch("nexus_desktop.window.SAVE_AGAIN", 60_000))
        self.ask("claude", "One")
        self.cut_short("claude", "BUILD-IT")
        sid, before = w.active_id, self.stored()
        with file_lock(w.session.journal._lock(sid), 0):
            self.compact()
        self.assertIn("다른 창이 이 세션을 사용 중입니다.", self.lines())
        self.assertFalse(self.compacted("claude"))
        with patch.object(Journal, "save", side_effect=ConfigError("disk full")):
            self.compact()
            self.assertEqual(len(self.marks()), 1)
            self.assertEqual(w.notice_label.text(), UNSAVED)
            self.compact()  # nothing starts on top of what is not stored
            self.assertEqual(len(self.compacted("claude")), 1)
        self.assertFalse(w.resume.isHidden())
        w.chat.save_again()
        self.idle()
        self.assertFalse(w.session.unstored)
        self.assertEqual(self.stored(), before)
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.assertEqual(len(self.marks()), 1)
        self.retry(w)
        self.assertEqual(self.requests(), ["One", "BUILD-IT"])
        self.assertEqual(len({t["sid"] for t in self.turns("claude")}), 1)

    def test_a_conversation_the_client_has_lost_is_replaced_by_the_next_message(self):
        w = self.launch("codex")
        self.ask("codex", "One")
        self.next_start(codex={"archived": True})
        self.compact()
        self.assertTrue(any("이어갈 수 없어 압축하지" in line for line in self.lines()), self.lines()[-3:])
        self.assertFalse(self.compacted("codex"))
        self.assertEqual(len([c for c in self.connections() if c["connect"] == "thread/start"]), 1)
        self.next_start(codex={"archived": True})  # /compact left the old link alone
        prompt = self.ask("codex", "Two")
        self.assertIn("One", prompt)
        self.assertTrue(prompt.endswith("Two"))
        self.assertEqual(self.requests(), ["One", "Two"])
        self.assertFalse(w.notice.isVisible(), w.notice_label.text())

    def test_a_compaction_that_claude_starts_itself_is_shown(self):
        w = self.launch("claude")
        self.state(claude={"events": [{"type": "system", "subtype": "status", "status": "compacting"},
                                      {"type": "system", "subtype": "status", "status": None},
                                      {"type": "system", "subtype": "compact_boundary", "compact_metadata": {"trigger": "auto"}},
                                      {"type": "system", "subtype": "status", "status": "requesting"}]})
        self.ask("claude", "One")
        steps = [e[2]["step"] for e in w.session.chat_events if e[1] == "step" and e[2]["step"]["title"] == COMPACT]
        self.assertEqual([s["state"] for s in steps], ["ok"])
        self.assertTrue(w.activity.summary.startswith("작업 완료"))
