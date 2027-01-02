"""What the user and the helpers said arrives once, in order, and says how it really ended."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop import handover, phrases, room
from nexus_desktop.details import Details
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.locales.interface import activate
from nexus_desktop.timeline import HelperWork
from nexus_terminal import agy_acp, app, codex_rpc, config, inquiries, outbox, planner, providers, team, transport, workers
from nexus_terminal.bridge import Bridge, Call
from nexus_terminal.config import PROVIDERS, ConfigError
from nexus_terminal.crew import Crew, Job
from nexus_terminal.sessions import Journal, seal, unseal

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_question_geometry import settle

CODE = {"role": "code", "task": "Add a parser.", "files": ["app.py"]}
DOCS = {"role": "docs", "task": "Update the guide.", "files": ["guide.md"]}
LOOK = {"role": "research", "task": "Find where settings are read."}


ASYNC = "Question: Which style?\nThe user answered: Bold\n\nQuestion: Name?\nThe user answered: Gallery"


class Chat(DesktopFixture):
    def handoffs(self):
        return [c for c in self.calls() if "handoff" in c]

    def additions(self, name="codex"):
        return [c["addition"] for c in self.calls(name) if "addition" in c]

    def access(self, mode):
        self.win.session.access.select(mode, self.win.session.cwd, confirmed=mode == "full")
        self.win.refresh_access()

    def reply_to_both(self, first, second):
        """Pick the second option, then type or pick the other answer."""
        self.wait(lambda: self.win.chat.inquiry is not None)
        panel = self.win.chat.choices
        self.mouse(panel.rows[1][0])
        self.wait(lambda: self.win.chat.inquiry and self.win.chat.inquiry.current == 2)
        editor = panel.editor
        if second:
            QTest.keyClicks(editor, second)
        else:
            QTest.keyClick(editor, Qt.Key.Key_Space)
        QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)


class Conversation(Chat):
    def setUp(self):
        # Full access refuses AppData, where the default fixture lives.
        area = tempfile.TemporaryDirectory(prefix=".nexus-permission-test-", dir=Path(__file__).resolve().parents[2])
        self.addCleanup(area.cleanup)
        super().setUp()
        self.project = Path(area.name) / "project"
        self.project.mkdir()

    # --- order ---------------------------------------------------------------
    def sent_just_before_the_question(self, provider, mode, history):
        """The message is stored, but the engine has not looked for new ones when the question comes."""
        name = "codex_message" if mode == "async_question" else provider + "_reply"
        real, here, sent = getattr(inquiries, name), threading.Event(), threading.Event()

        def late(event, *args):
            if name != "codex_message" or event.get("questions"):
                here.set()
                sent.wait(60)
            return real(event, *args)

        self.state(**{provider: {"mode": mode}})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda c: edit_preferences(c, history=history))
        with mock.patch.object(inquiries, name, late):
            try:
                self.send("Help with choices", provider=provider)
                self.wait(lambda: here.is_set() and w.accept)
                self.send("Make it plain")
                self.wait(lambda: not w.chat.adding)
            finally:
                sent.set()
            self.reply_to_both("Bold", "Gallery" if provider == "codex" else "")
            self.idle()
        return w

    def check_order(self, w, provider):
        other = "claude" if provider == "codex" else "codex"
        self.state()
        self.send("Continue", provider=other)
        self.idle()
        text = self.turns(other)[-1]["prompt"]
        self.assertEqual(text.count("Make it plain"), 1)
        self.assertLess(text.index("Make it plain"), text.index("Bold", text.index("Make it plain")))
        self.assertIn("Added during the task: Make it plain", text)
        self.assertNotIn("answered: Bold", text[:text.index("Make it plain")])
        w.close()

    def test_a_message_sent_before_a_question_stays_before_the_answer(self):
        for history in (True, False):
            with self.subTest(history=history):
                before = len(self.additions())
                w = self.sent_just_before_the_question("codex", "async_question", history)
                self.assertEqual(self.additions()[before:], ["Make it plain\n\n" + ASYNC])
                self.check_order(w, "codex")

    def test_a_follow_up_during_a_set_stays_after_both_answers_everywhere(self):
        from nexus_desktop.tests.test_waiting import Waiting

        def check(text):
            words = ["Choose the pages", "Gallery", "Keep the logo", "Finished pages"]
            self.assertEqual([text.count(word) for word in words], [1] * len(words), text)
            self.assertEqual(sorted(words, key=text.index), words, text)

        for main, other in (("codex", "claude"), ("claude", "codex")):
            with self.subTest(main=main):
                self.state(**{main: {"mode": "native_question", "text": "Finished pages", "await_addition_at": [1]}})
                w = self.launch(main, other)
                before = len(self.additions(main))
                self.send("Choose the pages", provider=main)
                self.wait(lambda: w.chat.inquiry)
                self.send("Keep the logo")
                self.assertTrue(w.chat.messages.early)
                w.chat.choices.rows[1][0].click()
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                self.assertEqual(w.chat.messages.waiting, "Keep the logo")
                QTest.keyClicks(w.chat.choices.editor, "Gallery")
                QTest.keyClick(w.chat.choices.editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
                self.idle()
                self.assertEqual(self.additions(main)[before:], ["Keep the logo"])
                check(Waiting.shown(self))
                turn, = Archive.read(w.session)[0]
                check("\n".join(text for _, text in room.messages(turn)))
                sid = w.active_id
                w.close()
                self.wait(lambda: w.bus.closed)
                self.state()
                w = self.launch()
                w.restore(sid)
                self.idle()
                check(Waiting.shown(self))
                self.send("Continue", provider=other)
                self.idle()
                check(self.turns(other)[-1]["prompt"])
                w.close()

    def test_a_client_that_waits_for_the_answer_hears_which_one_is_newer(self):
        for provider in ("codex", "claude", "agy"):
            with self.subTest(provider):
                extra, asked = len(self.additions(provider)), len(self.turns(provider))
                w = self.sent_just_before_the_question(provider, "native_question", True)
                said = [*self.additions(provider)[extra:], *(t["prompt"] for t in self.turns(provider)[asked:])]
                self.assertEqual(sum("Make it plain" in text for text in said), 1)
                text = next(text for text in said if "Make it plain" in text)
                self.assertIn(inquiries.BEFORE + "\n\nMake it plain", text)
                self.check_order(w, provider)

    def held_back(self, provider="codex", mode="native_question"):
        """The user sends a message, but storing it takes until after the question was answered."""
        real, gate, name = Journal.enqueue, threading.Event(), provider + "_reply"
        self.addCleanup(gate.set)

        def slow(journal, *args):
            gate.wait(60)
            return real(journal, *args)

        ask, here, sent = getattr(inquiries, name), threading.Event(), threading.Event()
        self.addCleanup(sent.set)

        def late(event, *args):
            here.set()
            sent.wait(60)
            return ask(event, *args)

        self.state(**{provider: {"mode": mode}})
        w = self.launch("codex", "claude", "agy")
        with mock.patch.object(Journal, "enqueue", slow), mock.patch.object(inquiries, name, late):
            self.send("Help with choices", provider=provider)
            self.wait(lambda: here.is_set() and w.accept)
            self.send("Make it plain")
            self.assertEqual(w.composer.editor.toPlainText(), "")  # so it cannot be sent again as the answer
            sent.set()
            QTest.qWait(300)
            self.assertIsNone(w.chat.inquiry)  # the question waits for what was sent before it
            gate.set()
            self.reply_to_both("Bold", "Gallery" if provider == "codex" else "")
            self.idle()
        return w

    def test_the_order_does_not_depend_on_how_long_storing_takes(self):
        for provider in ("codex", "claude", "agy"):
            with self.subTest(provider):
                self.check_order(self.held_back(provider), provider)

    def test_a_message_on_its_way_while_the_question_is_shown_is_older_than_the_answer(self):
        real, gate = Journal.enqueue, threading.Event()
        self.addCleanup(gate.set)
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex", "claude")
        self.send("Help with choices", provider="codex")
        self.wait(lambda: w.chat.inquiry is not None)
        with mock.patch.object(Journal, "enqueue", lambda j, *args: gate.wait(60) and real(j, *args)):
            w.chat.messages.storing = "Make it plain"  # Enter preceded the question
            w.chat.add("Make it plain")
            QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Down)
            QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
            QTest.qWait(200)
            gate.set()
            self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
            QTest.keyClicks(w.chat.choices.target(), "Gallery")
            QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
            self.idle()
        from nexus_desktop.tests.test_waiting import Waiting
        settle()
        live, words = Waiting.shown(self), ["Which style?", "Bold", "Which pages?", "Gallery", "Make it plain"]
        self.assertEqual(sorted(words, key=live.index), words, live)  # the chat shows it where the client got it
        self.check_order(w, "codex")  # and the other AIs read when the user sent it

    def test_a_draft_is_no_answer_and_stays_visible(self):
        self.state(codex={"mode": "native_question", "delay": .5})
        w = self.launch("codex")
        self.send("Help with choices")
        w.composer.editor.setPlainText("half a thou")
        self.wait(lambda: w.chat.inquiry is not None)
        self.assertEqual(w.composer.editor.toPlainText(), "half a thou")
        self.assertTrue(w.chat.has_draft())
        self.mouse(w.chat.choices.rows[1][0])
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        self.assertEqual(w.composer.editor.toPlainText(), "half a thou")
        QTest.keyClicks(w.chat.choices.target(), "Gallery")
        QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
        self.assertEqual(w.composer.editor.toPlainText(), "half a thou")
        self.idle()

    def test_a_message_that_could_not_be_stored_returns_to_the_input(self):
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex")
        self.send("Help with choices")
        self.wait(lambda: w.chat.inquiry is not None)
        with mock.patch.object(Journal, "enqueue", side_effect=ConfigError("busy")):
            w.chat.messages.storing = "Make it plain"  # Enter preceded the question
            w.chat.add("Make it plain")
            self.wait(lambda: not w.chat.adding)
        self.assertEqual(w.composer.editor.toPlainText(), "Make it plain")
        self.assertFalse(w.chat.choices.editor.toPlainText())
        self.reply_to_both("Bold", "Gallery")
        self.assertEqual(w.composer.editor.toPlainText(), "Make it plain")
        self.idle()

    # --- answers survive a stop, once ------------------------------------------
    def test_a_stop_in_the_same_moment_as_the_answer_keeps_it(self):
        for provider, mode in (("codex", "native_question"), ("codex", "async_question"), ("claude", "native_question"),
                               ("agy", "native_question")):
            with self.subTest(provider=provider, mode=mode):
                self.state(**{provider: {"mode": mode}})
                w = self.launch(provider)
                self.send("Help with choices", provider=provider)
                self.wait(lambda: w.chat.inquiry is not None)
                for key in (Qt.Key.Key_Down, Qt.Key.Key_Return):  # nothing runs in between
                    QTest.keyClick(w.chat.choices.target(), key)
                w.stop()
                self.idle()
                self.state()
                self.send("Continue", provider=provider)
                self.idle()
                self.assertEqual(self.turns(provider)[-1]["prompt"].count("answered: Bold"), 1)
                self.send("And now", provider=provider)
                self.idle()
                self.assertEqual(self.turns(provider)[-1]["prompt"], "And now")
                w.close()

    def test_a_stop_keeps_the_order_while_an_earlier_message_is_still_being_stored(self):
        for history in (True, False):
            with self.subTest(history=history):
                self.state(codex={"mode": "native_question"})
                w = self.launch("codex")
                w.save(lambda c, history=history: edit_preferences(c, history=history))
                shown, sent, stored = threading.Event(), threading.Event(), threading.Event()
                self.addCleanup(sent.set)
                self.addCleanup(stored.set)
                dispatch, enqueue = w.session.send_event, Journal.enqueue

                def hold(event, *args, dispatch=dispatch, shown=shown, sent=sent):
                    if event == "inquiry":
                        shown.set()
                        sent.wait(60)
                    return dispatch(event, *args)

                def slow(journal, *args, stored=stored):
                    stored.wait(60)
                    return enqueue(journal, *args)

                with mock.patch.object(w.session, "send_event", hold), mock.patch.object(Journal, "enqueue", slow):
                    self.send("Help with choices", provider="codex")
                    self.wait(lambda: shown.is_set() and w.accept)
                    self.send("Make it plain")
                    sent.set()
                    self.wait(lambda: w.chat.inquiry is not None)
                    for key in (Qt.Key.Key_Down, Qt.Key.Key_Return, Qt.Key.Key_Escape):
                        QTest.keyClick(w.chat.choices.target(), key)
                    QTest.qWait(70)
                    stored.set()
                    self.idle()
                self.state()
                self.send("Continue", provider="codex")
                self.idle()
                text = self.turns("codex")[-1]["prompt"]
                self.assertEqual((text.count("Make it plain"), text.count("answered: Bold")), (1, 1))
                self.assertLess(text.index("Make it plain"), text.index("answered: Bold"))
                w.close()

    def test_an_answer_is_saved_before_the_next_question(self):
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex")
        self.send("Help with choices")
        self.wait(lambda: w.chat.inquiry is not None)
        QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Down)
        QTest.keyClick(w.chat.choices.target(), Qt.Key.Key_Return)
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        journal = w.session.journal
        with journal.connect() as db:  # what a computer that loses power now would find
            saved = unseal(db.execute("SELECT data FROM sessions WHERE id=?", (journal.sid,)).fetchone()[0])
        row, = saved["job"]["plan"]["stages"][0]["owed"]
        self.assertEqual((row["kind"], row["text"]), ("answer", "Question: Which style?\nThe user answered: Bold"))
        w.stop()
        self.idle()

    def test_a_stop_right_after_the_last_answer_keeps_every_answer(self):
        real, box = inquiries.codex_message, []

        def then_stop(item, clock):
            done = real(item, clock)
            if done:
                box.append(done)
                self.win.session.cancel.set()
            return done

        self.state(codex={"mode": "async_question"})
        w = self.launch("codex")
        with mock.patch.object(inquiries, "codex_message", then_stop):
            self.send("Help with choices")
            self.reply_to_both("Bold", "Gallery")
            self.idle()
        self.assertEqual((box, self.additions()), ([True], []))
        self.state()
        self.send("Continue")
        self.idle()
        text = self.turns()[-1]["prompt"]
        self.assertEqual((text.count("answered: Bold"), text.count("answered: Gallery")), (1, 1), text)
        self.send("And now")
        self.idle()
        self.assertEqual(self.turns()[-1]["prompt"], "And now")
        w.close()

    def test_an_answer_that_arrived_is_not_sent_again(self):
        for provider, mode in (("codex", "async_question"), ("codex", "native_question"), ("claude", "native_question"),
                               ("agy", "native_question")):
            with self.subTest(provider=provider, mode=mode):
                self.state(**{provider: {"mode": mode}})
                w = self.launch(provider)
                self.send("Help with choices", provider=provider)
                self.reply_to_both("Bold", "Gallery" if provider == "codex" else "")
                self.idle()
                self.state()
                self.send("Continue")
                self.idle()
                self.assertEqual(self.turns(provider)[-1]["prompt"], "Continue")
                w.close()

    # --- what the main AI hears ------------------------------------------------
    def test_always_is_never_answered_with_do_it_yourself(self):
        self.state(claude={"handoffs": [CODE, LOOK]})
        w = self.launch("claude", "codex", "agy")
        w.save(lambda d: (team.set_helper(d, "code", provider="codex", policy="always"),
                          team.set_helper(d, "research", provider="codex", policy="auto"))[0])
        self.access("manual")
        with mock.patch.object(w.session, "confirm", return_value=False):
            self.send("해줘", provider="claude")
            self.idle()
        declined = self.handoffs()[0]["report"]
        self.assertIn("The user declined this hand-off.", declined)
        self.assertIn("ask the user before you do it yourself", declined)
        self.assertFalse(self.turns("codex")[:-1])

    def test_a_subagent_of_the_main_ai_cannot_hand_work_over(self):
        self.state(claude={"handoffs": [{"child": CODE}, {"child": CODE, "own": False}, DOCS]})
        w = self.launch("claude", "codex", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider="codex", policy="always"))
        self.send("해줘", provider="claude")
        self.idle()
        refused, allowed = [c["child"] for c in self.calls("claude") if "child" in c]
        body = refused["hookSpecificOutput"]
        self.assertEqual(body["permissionDecision"], "deny")
        self.assertIn("always gives to a helper: code (", body["permissionDecisionReason"])
        self.assertIn("Leave that to the main agent", body["permissionDecisionReason"])
        self.assertEqual(allowed, {})
        self.assertTrue(self.handoffs()[-1]["handoff"])  # the main AI's own call and its turn went on
        self.assertIn("작업 완료", w.activity.summary)
        self.assertNotIn("except", team.not_yours(()))

    # --- Antigravity as the main AI ---------------------------------------------
    def test_antigravity_uses_helpers_in_a_read_only_chat(self):
        self.state(agy={"handoffs": [LOOK]}, codex={"text": "app.py:3"})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "research", provider="codex", policy="always"))
        self.access("read")
        self.send("찾아줘", provider="agy")
        self.idle()
        self.assertIn("app.py:3", self.handoffs()[-1]["report"])
        made = [c for c in self.calls("agy") if "connect" in c][-1]
        self.assertIn("research (", made["rules"])
        self.assertEqual(self.turns("agy")[-1]["scope"], "default")
        denied = self.turns("agy")[-1]["rules"]["deny"]
        self.assertTrue({"command(*)", "write_file(*)"} <= set(denied))

    def test_a_chat_from_an_earlier_version_moves_over_once(self):
        """Up to 0.4.2 Antigravity had a conversation of its own for each permission. Now one goes on whatever they are."""
        w = self.launch("agy", "codex")
        for mode in ("read", "full"):
            with self.subTest(mode):
                w.new()
                self.idle()
                self.access(mode)
                with mock.patch.object(workers, "key_for", lambda stage, full=False, native=False: "earlier"):
                    self.send("첫 번째 요청", provider="agy")
                    self.idle()
                picked, made = self.turns("agy")[-1]["model"], len(self.connections("agy"))
                for text in ("두 번째 요청", "세 번째 요청"):
                    self.send(text)
                    self.idle()
                first, second, third = self.turns("agy")[-3:]
                self.assertEqual([c["connect"] for c in self.connections("agy")[made:]], ["session/new"])
                self.assertIn("첫 번째 요청", second["prompt"])
                self.assertEqual((third["prompt"], third["sid"], third["model"]), ("세 번째 요청", second["sid"], picked))
                self.assertNotEqual(first["sid"], second["sid"])
                self.assertEqual(w.session.access.mode(w.session.config(), w.session.cwd), mode)

    def test_antigravity_hands_over_with_full_access(self):
        """The same interface, conversation and folder in every mode. The rules in it are those of the moment."""
        self.state(agy={"handoffs": [CODE]})
        (self.project / ".agents").mkdir()
        (self.project / ".agents" / "mcp_config.json").write_text('{"mcpServers": {"theirs": {"command": "x"}}}', encoding="utf-8")
        w = self.launch("agy", "codex", "claude")
        for helper in ("codex", "claude"):
            w.save(lambda d, h=helper: team.set_helper(d, "code", provider=h))
            folders = {}
            for mode in ("auto", "full", "manual"):
                with self.subTest(helper=helper, mode=mode):
                    self.access(mode)
                    before = len(self.handoffs())
                    with mock.patch.object(w.session, "confirm", return_value=True) as asked:
                        self.send("해줘", provider="agy")
                        self.idle()
                    turn = self.turns("agy")[-1]
                    folders[mode] = turn["args"][turn["args"].index("--gemini-dir") + 1]
                    self.assertEqual([h["handoff"] for h in self.handoffs()[before:]], [True])
                    self.assertEqual("--dangerously-skip-permissions" in turn["args"], mode == "full")
                    if mode == "full":
                        self.assertFalse(asked.called)
                    settings = json.loads((Path(folders[mode]) / "antigravity-cli" / "settings.json").read_text("utf-8"))
                    self.assertEqual(settings["allowNonWorkspaceAccess"], mode == "full")
                    self.assertEqual("mcp(theirs/*)" in settings["permissions"]["deny"], mode == "full")
            self.assertEqual(len(set(folders.values())), 1)
        self.assertEqual(len({turn["sid"] for turn in self.turns("agy")}), 1)

    def test_antigravity_hears_the_rules_when_no_role_is_left(self):
        def only_code(d):
            team.set_helper(d, "code", provider="claude", policy="always")  # and Claude is off
            for role in ("docs", "research", "review"):
                team.set_helper(d, role, policy="off")

        w = self.launch("codex", "agy")
        w.save(only_code)
        self.send("코드 만들어줘", provider="agy")
        self.idle()
        made = [c for c in self.calls("agy") if "connect" in c][-1]
        self.assertIn("is off now: code (", made["rules"])
        self.assertIn("ask the user before you do it yourself", made["rules"])
        self.assertEqual(made["tools"], ["recall"])
        # Once the user takes that back, the conversation has to hear it. The client would keep the old rules.
        w.save(lambda d: team.set_helper(d, "code", policy="off"))
        for _ in range(2):
            self.send("계속")
            self.idle()
            w.session.pool.close()
            self.assertIn("Current Nexus settings, in place of the earlier ones.", self.rules_told("agy"))
            self.assertNotIn("delegate", self.rules_told("agy"))
        self.assertEqual([len(t["blocks"]) for t in self.turns("agy")], [1, 2, 1])

    # --- how it ended ------------------------------------------------------------
    def test_a_declined_helper_is_not_done_because_it_wrote_something_first(self):
        self.state(claude={"handoffs": [DOCS]}, agy={"mode": "ask", "update": "확인해 볼게요."})
        w = self.launch("claude", "agy")
        w.save(lambda d: team.set_helper(d, "docs", provider="agy"))
        self.access("manual")
        real = w.session.confirm
        with mock.patch.object(w.session, "confirm", lambda request, *a: request.title == "delegate" and bool(real)):
            self.send("해줘", provider="claude")
            self.idle()
        answer = self.handoffs()[-1]
        self.assertFalse(answer["handoff"])
        self.assertIn("did not finish", answer["report"])
        self.assertIn("확인해 볼게요.", answer["report"])
        event = next(e[2] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "helper")
        self.assertEqual((event["ok"], event["state"]), (False, "failed"))
        self.assertTrue(any(q.text() == "Failed" for q in w.thread_view.findChildren(QLabel)))

    def test_every_outcome_of_a_helper_has_its_own_word(self):
        activate("ko")
        for state, ok, word, note in (("done", True, "Done", "(1s)"), ("limited", True, "Done", "(partly blocked · 1s)"), ("failed", False, "Failed", "(1s)"),
                                      ("stopped", False, "Interrupted", "(1s)"), (None, True, "Done", "(1s)"), (None, False, "Interrupted", "(1s)")):
            with self.subTest(state=state, ok=ok):
                line = HelperWork("codex", "검토")
                line.finish({"ok": ok, "elapsed": 1.0, **({"state": state} if state else {})})
                self.assertEqual((line.head.verb.text(), line.head.note.text()), (word, note))
                line.deleteLater()

    def test_an_unknown_share_of_subagents_is_said(self):
        activate("ko")
        base = {"role": "대화", "provider": "claude", "model": "m", "effort": None, "files": [], "denials": [], "text": "", "ok": True, "elapsed": 1}
        for more, shown in (({}, None), ({"own": 1200}, "1,200"), ({"unmeasured": 1}, "미집계"),
                            ({"own": 1200, "unmeasured": 1}, "1,200 + 미집계")):
            box = Details(None, {**base, "usage": {"input": 1, "cached": 1, "write": 1, "output": 1, **more}}, str(self.project))
            self.addCleanup(box.deleteLater)
            found = [v for v in box.values.values() if v == shown or "미집계" in v]
            self.assertEqual(found, [shown] if shown else [])

    # --- records -------------------------------------------------------------------
    def test_a_record_that_waits_in_memory_reaches_the_next_ai(self):
        w = self.launch("codex", "claude")
        w.save(lambda c: edit_preferences(c, history=True))
        self.state(codex={"text": "가" * 1900 + "MIDDLE-7731" + "나" * 1100})
        with mock.patch.object(Archive, "record", side_effect=ConfigError("busy")):
            self.send("길게 답해줘", provider="codex")
            self.idle()
            self.state()
            self.send("이어서", provider="claude")
            self.idle()
        self.assertIn("MIDDLE-7731", self.turns("claude")[-1]["prompt"])

    def test_a_line_like_a_mark_reaches_the_next_ai_as_it_was_typed(self):
        w = self.launch("codex", "claude")
        w.save(lambda c: edit_preferences(c, history=False))
        own = "첫 줄\n[Added during the task]\n  [Result]\n끝"
        self.state(codex={"text": own})
        self.send(own, provider="codex")
        self.idle()
        self.send("이어서", provider="claude")
        self.idle()
        self.assertEqual(self.turns("claude")[-1]["prompt"].count(own), 2)
        turn = Archive.read(w.session)[0][0]
        self.assertEqual(len(planner.split_request(turn["request"])), 1)


class Receipts(Chat):
    """What counts as a sign that an AI has something, and what goes out when that sign is missing."""
    def test_an_ordinary_chat_gets_nothing_but_the_words_of_the_user(self):
        words = ["Make a button.", "Now make it blue.", "Thanks. One more."]
        for who in ("codex", "claude", "agy"):
            with self.subTest(who):
                w = self.launch("codex", "claude", "agy")
                before = len(self.turns(who))
                for text in words:
                    self.send(text, provider=who)
                    self.idle()
                heard = [turn["prompt"] for turn in self.turns(who)[before:]]
                self.assertEqual(heard, words)
                w.close()

    def test_a_retry_never_makes_an_older_word_the_newest(self):
        """The message was sent just before the question came up. The client showed the answer, then broke off."""
        for who, reply in (("codex", "codex_reply"), ("claude", "claude_reply"), ("agy", "agy_reply")):
            with self.subTest(who):
                started, gate = threading.Event(), threading.Event()
                asked, arrived = getattr(inquiries, reply), transport.Clock.arrived

                def slow(*args, asked=asked, started=started, gate=gate):
                    started.set()
                    gate.wait(60)
                    return asked(*args)

                def cut(clock, call, only=None, arrived=arrived):
                    answer = any(row["kind"] == outbox.ANSWER for row in clock.replied.get(call, ()))
                    arrived(clock, call, only)
                    if answer:
                        raise transport.Interrupted("timeout")

                self.state(**{who: {"mode": "native_question"}})
                w = self.launch("codex", "claude", "agy")
                with mock.patch.object(inquiries, reply, slow), mock.patch.object(transport.Clock, "arrived", cut):
                    try:
                        self.send("Set the style.", provider=who)
                        self.wait(lambda w=w, started=started: started.is_set() and w.accept)
                        self.send("Use Minimal style.")
                        self.wait(lambda w=w: not w.chat.adding)
                    finally:
                        gate.set()
                    self.reply_to_both("Bold", "Gallery" if who == "codex" else "")
                    self.idle()
                self.state()
                w.chat.retry()
                self.wait(lambda w=w: w.prompt or w.state == "idle")
                if w.prompt:
                    w.prompt.yes.click()
                self.idle()
                text = self.turns(who)[-1]["prompt"]
                self.assertEqual((text.count("Use Minimal style."), text.count("answered: Bold"), text.count(outbox.UNSURE)), (1, 1, 1), text)
                self.assertLess(text.index("Use Minimal style."), text.index("answered: Bold"))
                w.close()

    def test_a_sign_from_another_request_or_conversation_proves_nothing(self):
        receive = transport.Pipe.receive

        def silent(pipe, left):
            return {} if (ev := receive(pipe, left)).get("isReplay") else ev

        def foreign(pipe, left):
            ev = receive(pipe, left)
            return {**ev, "session_id": "another"} if ev.get("isReplay") else ev

        for mode, changed in (("mismatch", silent), ("", foreign)):
            with self.subTest(changed.__name__):
                self.state(agy={"delay": 9})
                w = self.launch("agy", "claude")
                self.send("Make a board", provider="agy")
                self.wait(lambda w=w: w.accept and w.session.pending)
                self.send("Use the dark style.")
                self.wait(lambda w=w: not w.chat.adding and w.chat.received)
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
                self.idle()
                self.state(claude={"mode": mode} if mode else {})
                with mock.patch.object(transport.Pipe, "receive", changed):
                    self.send("Continue", provider="claude")
                    self.idle()
                self.state()
                self.send("Go on", provider="claude")
                self.idle()
                last = [turn["prompt"] for turn in self.turns("claude") if turn["prompt"].endswith("Go on")]
                self.assertEqual([text.count("Use the dark style.") for text in last][-1:], [1])
                w.close()

    def test_an_error_in_place_of_a_report_does_not_confirm_it(self):
        """A helper that failed is reported as an error as well. That one has arrived if the client shows our own words."""
        receive = transport.Pipe.receive

        def broken(pipe, left):
            ev = receive(pipe, left)
            item = ev.get("params", {}).get("item", {})
            if item.get("type") == "dynamicToolCall" and item.get("contentItems"):
                item.update(status="failed", success=False, contentItems=[{"type": "inputText", "text": "timed out"}])
            content = ev.get("message", {}).get("content")
            for part in content if isinstance(content, list) else ():
                if part.get("type") == "tool_result":
                    part.update(content="timed out", is_error=True)
            return ev

        for main, helper in (("codex", "claude"), ("claude", "codex")):
            for failed in (False, True):
                for lost in (False, True):
                    with self.subTest(main=main, failed=failed, lost=lost):
                        self.state(**{main: {"handoffs": [LOOK]}, helper: {"mode": "quota"} if failed else {}})
                        w = self.launch("codex", "claude", "agy")
                        w.save(lambda d, helper=helper: team.set_helper(d, "research", provider=helper))
                        told = lambda main=main: sum(turn["prompt"].count(outbox.LATE) for turn in self.turns(main))  # noqa: E731
                        before = told()
                        with mock.patch.object(transport.Pipe, "receive", broken if lost else receive):
                            self.send("Investigate", provider=main)
                            self.idle()
                        self.assertEqual(told() - before, int(lost))
                        w.close()


class LateReports(Chat):
    def interrupted(self, fail):
        """A background helper is done after the main AI's last word. Then the first write goes wrong."""
        self.state(codex={"handoffs": [{**LOOK, "background": True}]}, agy={"text": "REPORT-4417", "delay": 1})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "research", provider="agy"))
        settle, save, seen = Crew.settle, Journal.save, []

        def settled(crew, clock):
            settle(crew, clock)
            seen.append("report")

        def broken(journal, state, *args, **kwargs):
            if fail and seen == ["report"] and state == "running":
                seen.append("failed")
                raise ConfigError("busy")
            return save(journal, state, *args, **kwargs)

        with mock.patch.object(Crew, "settle", settled), mock.patch.object(Journal, "save", broken):
            self.send("찾아줘", provider="codex")
            self.idle()
        self.assertEqual("failed" in seen, fail)
        return w

    def told(self, provider):
        return sum(t["prompt"].count("REPORT-4417") for t in self.turns(provider))

    def test_a_stop_keeps_the_note_that_a_report_may_have_arrived(self):
        """Antigravity never showed the report. It goes out again after the stop, also if a message went out in between."""
        for added in (False, True):
            with self.subTest(added=added):
                self.state(agy={"handoffs": [LOOK], "silent_receipts": True, "update": "Checking.", "delay": 1.5}, codex={"text": "REPORT-4417"})
                w = self.launch("claude", "codex", "agy")
                w.save(lambda d: team.set_helper(d, "research", provider="codex"))
                before = len(self.handoffs())
                self.send("Investigate", provider="agy")
                self.wait(lambda w=w, before=before: w.accept and len(self.handoffs()) > before)
                if added:
                    self.send("Continue this work.")
                    self.wait(lambda: any("Continue this work." in turn["prompt"] for turn in self.turns("agy")))
                self.wait(lambda w=w: w.session.pending and [r["kind"] for r in w.session.pending[0].stages[0].owed] == ["report"])
                w.stop()
                self.idle()
                self.state()
                self.send("Next", provider="agy")
                self.idle()
                text = next(turn["prompt"] for turn in self.turns("agy") if turn["prompt"].endswith("Next") and "4417" in turn["prompt"])
                self.assertEqual((text.count("REPORT-4417"), text.count(outbox.UNSURE)), (1, 1))
                w.close()
                for file in (self.bin / "calls").glob("*.json"):
                    file.unlink()

    def test_a_report_comes_once_without_trouble(self):
        w = self.interrupted(False)
        self.send("다음", provider="codex")
        self.idle()
        self.assertEqual(self.told("codex"), 1)
        w.close()

    def test_a_report_survives_a_failed_save(self):
        for who in ("codex", "claude"):
            with self.subTest(who):
                w = self.interrupted(True)
                before = self.told(who)
                self.state()
                if who == "codex":
                    w.chat.retry()
                    self.wait(lambda: w.prompt is not None or w.state == "running")
                    if w.prompt is not None:
                        w.prompt.yes.click()
                else:
                    self.send("이어서", provider=who)
                self.idle()
                self.assertEqual(self.told(who) - before, 1, self.turns(who)[-1]["prompt"])
                self.send("다음", provider=who)
                self.idle()
                self.assertEqual(self.told(who) - before, 1)
                w.close()

    def test_a_report_nobody_read_survives_a_stop(self):
        """The helper was done, but the main AI still worked on something else when the user stopped it."""
        for history in (True, False):
            for who in ("codex", "claude"):
                with self.subTest(history=history, next=who):
                    self.state(codex={"handoffs": [{**LOOK, "background": True}], "delay": 8}, agy={"text": "REPORT-4417"})
                    w = self.launch("codex", "claude", "agy")
                    w.save(lambda d: (team.set_helper(d, "research", provider="agy"), edit_preferences(d, history=history)))
                    before = self.told(who)
                    self.send("찾아줘", provider="codex")
                    self.wait(lambda: w.session.pending and any(r["kind"] == "report" for r in w.session.pending[0].stages[0].owed))
                    w.stop()
                    self.idle()
                    self.state()
                    self.send("이어서", provider=who)
                    self.idle()
                    self.assertEqual(self.told(who) - before, 1, self.turns(who)[-1]["prompt"])
                    w.close()


class Leftovers(Chat):
    """What the AI had not received when the user stopped it goes out with the next message, in full and once."""
    LONG = "A" * 3_000 + "NO_RENAME_TOKEN" + "B" * 2_000

    def stopped(self, history, prompt="Check project", added=None, provider="agy", more=None, **state):
        self.state(**{provider: state})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda c: edit_preferences(c, history=history))
        before = len(self.turns(provider))
        self.send(prompt, provider=provider)
        self.wait(lambda: w.accept and len(self.turns(provider)) > before)
        for n, text in enumerate(filter(None, (added, more)), 1):
            self.send(text)
            self.wait(lambda n=n: not w.chat.adding and len(w.chat.received) >= n)
            QTest.qWait(250)
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        self.state()
        return w

    def goes_on(self, w, provider, text="Continue"):
        self.send(text, provider=provider)
        self.idle()
        return self.turns(provider)[-1]["prompt"]

    def test_what_v030_had_noted_reaches_both_conversations_once(self):
        """It wrote no turn into the id of an entry, and no list into the link of a conversation."""
        for history in (True, False):
            with self.subTest(history=history):
                w = self.stopped(history, added="Make it plain", provider="codex", mode="slow_steer", taken=False)
                sid, journal = w.active_id, w.session.journal
                w.close()
                with journal.connect(True) as db:
                    data = unseal(db.execute("SELECT data FROM sessions WHERE id=?", (sid,)).fetchone()[0])
                    for link in data["links"].values():
                        del link["missed"]
                    data["unread"][0]["id"] = "message-1"
                    db.execute("UPDATE sessions SET data=? WHERE id=?", (seal(data), sid))
                w = self.launch("codex", "claude", "agy")
                w.restore(sid)
                self.wait(lambda w=w, sid=sid: w.state == "idle" and w.active_id == sid)
                self.assertEqual([self.goes_on(w, who).count("Make it plain") for who in ("claude", "codex", "claude")], [1, 1, 0])
                w.close()

    def test_a_long_message_reaches_whoever_goes_on(self):
        for history in (True, False):
            for who in ("agy", "claude"):
                with self.subTest(history=history, next=who):
                    w = self.stopped(history, added=self.LONG, delay=9)
                    first = self.goes_on(w, who)
                    self.assertEqual(first.count(self.LONG), 1)
                    self.assertTrue(first.endswith(f"{app.REQUEST}\nContinue"))
                    self.assertNotIn("NO_RENAME_TOKEN", self.goes_on(w, who, "Next"))
                    w.close()

    def test_it_is_still_there_after_a_restart_and_a_second_stop(self):
        w = self.stopped(True, added=self.LONG, delay=9)
        sid = w.active_id
        w.close()
        w = self.launch("codex", "claude", "agy")
        w.restore(sid)
        self.wait(lambda: w.state == "idle" and w.active_id == sid)
        self.state(codex={"mode": "never_started"})
        self.send("First try", provider="codex")
        self.wait(lambda: any(t["prompt"].endswith("First try") for t in self.turns("codex")))
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
        self.idle()
        self.state()
        text = self.goes_on(w, "claude")
        self.assertEqual((text.count(self.LONG), text.count("First try")), (1, 1))
        w.close()

    def test_a_long_request_that_no_client_took_is_not_shortened(self):
        w = self.stopped(True, prompt=self.LONG, provider="codex", mode="never_started")
        self.assertEqual(self.goes_on(w, "claude").count(self.LONG), 1)
        w.close()

    def test_an_added_message_counts_once_codex_took_it_up(self):
        """Codex accepts a message at once, but puts it into its conversation only before its next step."""
        for taken in (True, False):
            with self.subTest(taken=taken):
                w = self.stopped(True, added="Make it plain", provider="codex", mode="slow_steer", taken=taken)
                self.assertEqual(self.goes_on(w, "codex").count("Make it plain"), 0 if taken else 1)
                w.close()

    def test_a_reply_that_was_never_shown_is_repeated_once_with_a_note(self):
        for main in ("codex", "claude", "agy"):
            for silent in (False, True):
                with self.subTest(main=main, silent=silent):
                    helper = "claude" if main != "claude" else "codex"
                    self.state(**{main: {"handoffs": [LOOK], "silent_receipts": silent}, helper: {"text": "REPORT-4417"}})
                    w = self.launch("codex", "claude", "agy")
                    w.save(lambda d, helper=helper: team.set_helper(d, "research", provider=helper))
                    before = len(self.turns(main))
                    self.send("찾아줘", provider=main)
                    self.idle()
                    later = [t["prompt"] for t in self.turns(main)[before + 1:]]
                    self.assertEqual(len(later), int(silent), later)
                    if silent:
                        self.assertTrue(later[0].startswith(outbox.UNSURE))
                        self.assertEqual(later[0].count("REPORT-4417"), 1)
                    self.assertEqual((w.session.pending, w.session.journal.unread), (None, []))
                    w.close()


    def test_a_failed_turn_proves_nothing(self):
        """A turn that ends with an error may have ended before the client looked at the message."""
        for shown in (False, True):
            with self.subTest(shown=shown):
                self.state()
                w = self.launch("codex", "claude")
                w.session.journal.unread = outbox.carried([outbox.add([], outbox.MESSAGE, "Use the DARK style.")], 1)

                def turn(rpc, prompt, clock, col, shown=shown):
                    rpc.worker.bound, col.fatal = shown, "Selected model is at capacity"

                with mock.patch.object(codex_rpc.Codex, "_turn", turn):
                    self.send("Continue", provider="codex")
                    self.idle()
                self.assertEqual(self.goes_on(w, "codex", "Go on").count("DARK"), 0 if shown else 1)
                w.close()

    def test_whoever_worked_on_it_still_hears_what_another_ai_got_meanwhile(self):
        for restart in (False, True):
            with self.subTest(restart=restart):
                w = self.stopped(True, added="Make it plain", provider="codex", mode="slow_steer", taken=False)
                self.assertEqual(self.goes_on(w, "claude").count("Make it plain"), 1)
                if restart:
                    sid = w.active_id
                    w.close()
                    w = self.launch("codex", "claude", "agy")
                    w.restore(sid)
                    self.wait(lambda w=w, sid=sid: w.state == "idle" and w.active_id == sid)
                self.assertEqual([self.goes_on(w, who, "Next").count("Make it plain") for who in ("codex", "codex", "claude")], [1, 0, 0])
                w.close()

    def test_a_replacement_gets_only_unread_corrections_outside_its_summary(self):
        for history in (True, False):
            for told in (False, True):
                with self.subTest(history=history, told=told):
                    first = "Use RED" if told else self.LONG
                    w = self.stopped(history, added=first, provider="codex", mode="slow_steer", taken=False)
                    original = self.turns("codex")[-1]["sid"]
                    if told:
                        self.assertEqual(self.goes_on(w, "claude", "Use BLUE instead").count(first), 1)
                    sid = w.active_id
                    w.close()
                    self.wait(lambda: w.bus.closed)
                    self.state(codex={"gone": True})
                    w = self.launch("codex", "claude", "agy")
                    w.restore(sid)
                    self.wait(lambda: w.state == "idle" and w.active_id == sid)
                    prompt = self.goes_on(w, "codex", "Continue")
                    self.assertNotEqual(self.turns("codex")[-1]["sid"], original)
                    self.assertEqual(prompt.count(first), 1)
                    if told:
                        self.assertEqual(prompt.count("Use BLUE instead"), 1)
                        self.assertLess(prompt.index(first), prompt.index("Use BLUE instead"))
                    self.assertEqual(outbox.EARLIER in prompt, not told)
                    w.close()

    def test_a_correction_stays_behind_the_long_message_it_corrects(self):
        first = "A" * 3_000 + " Use the DARK style. " + "B" * 2_000
        for history in (True, False):
            for who in ("agy", "claude"):
                with self.subTest(history=history, next=who):
                    w = self.stopped(history, added=first, more="Correction: use LIGHT.", delay=9)
                    text = self.goes_on(w, who)
                    self.assertEqual((text.count(first), text.count("use LIGHT")), (1, 1))
                    self.assertLess(text.index("DARK"), text.index("LIGHT"))
                    w.close()

    def test_the_same_words_twice_are_two_messages(self):
        """The request holds the added words as well. An older Codex gives no numbers, so what was added may come again."""
        for taken, plain in ((False, False), (True, False), (True, True)):
            with self.subTest(taken=taken, no_numbers=plain):
                w = self.stopped(True, prompt="Choose red or blue", added="red", provider="codex", mode="slow_steer", taken=taken, no_numbers=plain)
                text = self.goes_on(w, "codex")
                self.assertEqual(text, "Continue" if taken and not plain else text)
                self.assertEqual(text.count("The user wrote:\nred"), int(not taken or plain))
                w.close()

    def test_a_chat_can_still_be_opened_by_the_version_before(self):
        """0.3.0 reads the entries strictly, and does not look at anything it does not know."""
        w = self.stopped(True, added="Make it plain", provider="codex", mode="slow_steer", taken=False)
        with w.session.journal.connect() as db:
            data = unseal(db.execute("SELECT data FROM sessions").fetchone()[0])
        link = next(iter(data["links"].values()))
        self.assertEqual([row["text"] for row in link["missed"]], ["Make it plain"])
        for row in (*data["unread"], *link["missed"]):
            self.assertEqual(set(row), {"id", "kind", "text", "state", "earlier"})
        w.close()


class Limits(Chat):
    def test_a_read_only_chat_hands_over_only_what_reads(self):
        for main, helper in (("claude", "codex"), ("codex", "claude")):
            with self.subTest(main):
                self.state(**{main: {"handoffs": [CODE, {**CODE, "role": "review"}]}})
                w = self.launch("claude", "codex")
                w.save(lambda d, h=helper: (team.set_helper(d, "code", provider=h, policy="always"), team.set_helper(d, "review", provider=h)))
                self.access("read")
                before = len(self.handoffs())
                self.send("해줘", provider=main)
                self.idle()
                code, review = self.handoffs()[before:]
                self.assertEqual((code["handoff"], review["handoff"]), (False, True))
                self.assertIn("read-only", code["report"])
                self.assertNotIn("ask whether", code["report"])
                offered = [c for c in self.calls(main) if c.get("tools")][-1]["tools"]
                roles = offered[0]["inputSchema"]["properties"]["parts"]["items"]["properties"]["role"]["enum"]
                self.assertEqual("code" in roles, main == "codex")  # its conversation keeps the tool, also for later
                self.assertEqual(team.LOOK_ONLY in w.session.pool.lead.rules, main == "codex")
                self.assertNotIn("code (", w.session.pool.lead.rules)
                w.close()

    def test_a_helper_that_was_refused_one_thing_is_limited_whoever_it_is(self):
        """It could ask, it went on without that part and reported. Nobody has to have named a changed file."""
        for main, helper in (("claude", "codex"), ("codex", "claude")):
            with self.subTest(helper):
                self.state(**{main: {"handoffs": [CODE]}, helper: {"mode": "ask", "text": "REPORT-5521", "tells_refusal": True}})
                w = self.launch(main, helper)
                w.save(lambda d, h=helper: team.set_helper(d, "code", provider=h))
                self.access("manual")
                with mock.patch.object(w.session, "confirm", side_effect=lambda r, *_: r.categories == ("tool",)):
                    self.send("해줘", provider=main)
                    self.idle()
                ended = [e[2]["state"] for e in w.session.chat_events if e[1] == "helper"]
                self.assertEqual(ended, ["limited"])
                self.assertIn("REPORT-5521", self.handoffs()[-1]["report"])
                w.close()

    def test_a_refused_command_never_ran(self):
        self.state(agy={"mode": "ask"})
        w = self.launch("agy")
        self.access("manual")
        with mock.patch.object(w.session, "confirm", return_value=False):
            self.send("해줘", provider="agy")
            self.idle()
        steps = [e[2]["step"] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "step"]
        self.assertEqual([(s["kind"], s["state"]) for s in steps if s["kind"] == "command"], [("command", "denied")])
        for provider in PROVIDERS:
            self.assertNotIn("Ran", phrases.done(provider, steps) + phrases.one(provider, steps[-1])[0])

    def test_every_notice_about_a_service_that_is_off_is_shown(self):
        def setup(data):
            team.set_helper(data, "code", provider="claude", policy="always")
            team.set_helper(data, "docs", provider="claude", policy="auto")

        w = self.launch("codex")
        w.save(setup)
        self.send("해줘", provider="codex")
        self.idle()
        text = w.notice_label.text()
        self.assertIn("코드 작성 역할을 맡긴 Claude", text)
        self.assertIn("문서 작성 역할을 맡긴 Claude", text)
        w.session.told_missing.clear()
        w.tell()
        self.access("read")
        self.send("해줘", provider="codex")
        self.idle()
        self.assertEqual(w.notice_label.text(), "")  # nobody writes in a read-only chat anyway

    def test_a_role_that_is_newly_affected_is_news(self):
        def setup(data):
            for role in ("review", "code"):
                team.set_helper(data, role, provider="claude", policy="auto")

        w = self.launch("codex")
        w.save(setup)
        seen, emit = [], w.session.send_event
        w.session.send_event = lambda kind, data: (seen.append(data["text"]) if kind == "warning" else None, emit(kind, data))
        for access in ("read", "auto", "read", "auto"):
            self.access(access)
            self.send("해줘", provider="codex")
            self.idle()
        self.assertEqual([text.split(" 역할")[0] for text in seen], [team.HELPERS["review"], team.HELPERS["code"]])

    def test_every_notice_is_shown_in_english_too(self):
        def setup(data):
            for role, policy in (("code", "always"), ("docs", "auto")):
                team.set_helper(data, role, provider="claude", policy=policy)

        w = self.launch("codex", language="en")
        w.save(setup)
        self.send("Do it", provider="codex")
        self.idle()
        self.assertEqual(w.notice_label.text().count("Claude is off"), 2)
        self.assertNotRegex(w.notice_label.text(), "[가-힣]")


class Reports(unittest.TestCase):
    """A report counts as delivered only when the call that took it was really answered with it."""

    def crew(self):
        made = Crew(".", SimpleNamespace(links={}), None, None, lambda job: None)
        self.job = Job(SimpleNamespace(provider="codex", kind="code", write=False), {"task": "t", "files": []}, id="code-1", state="running")
        made.jobs["code-1"] = self.job
        return made

    def waiting(self, bridge, made):
        call, got = Call("collect", {}, 1), []
        thread = threading.Thread(target=lambda: got.append(bridge.ask(call)), daemon=True)
        thread.start()
        limit = time.monotonic() + 5
        while not made.waiters and time.monotonic() < limit:
            bridge.pump(lambda c: made.call(c.name, c.args, None, None, c.reply, c), made.drop)
        return call, got, thread

    def done(self):
        self.job.finish(True, "REPORT")
        self.job.state = "done"

    def reports(self, made):
        got = []
        made.call("collect", {}, None, None, lambda ok, text: got.append(text))
        return got[0]

    def test_a_report_that_just_missed_its_call_comes_with_the_next_one(self):
        bridge, made = Bridge(({"name": "collect"},)), self.crew()
        self.addCleanup(bridge.close)
        call, got, thread = self.waiting(bridge, made)
        bridge.give_up(call)  # after the loop looked for lost calls, before it answers
        self.done()
        made._answer()
        bridge.pump(lambda c: None, made.drop)
        thread.join(5)
        self.assertNotIn("REPORT", got[0][1])
        self.assertIn("REPORT", self.reports(made))
        self.assertNotIn("REPORT", self.reports(made))  # once

    def test_a_report_that_arrived_is_not_repeated(self):
        bridge, made = Bridge(({"name": "collect"},)), self.crew()
        self.addCleanup(bridge.close)
        call, got, thread = self.waiting(bridge, made)
        self.done()
        made._answer()
        bridge.give_up(call)  # too late: it has its answer
        bridge.pump(lambda c: None, made.drop)
        thread.join(5)
        self.assertIn("REPORT", got[0][1])
        self.assertNotIn("REPORT", self.reports(made))

    def test_a_report_for_a_client_that_hung_up_is_kept(self):
        bridge, made = Bridge(({"name": "collect"},)), self.crew()
        self.addCleanup(bridge.close)
        call, _, thread = self.waiting(bridge, made)
        self.done()
        made._answer()
        thread.join(5)
        bridge.gone.put(call)  # what the server does when it cannot write the answer
        bridge.pump(lambda c: None, made.drop)
        self.assertIn("REPORT", self.reports(made))

    def test_limits_say_what_to_do_with_a_role_set_to_always(self):
        cfg = {"providers": {p: {"enabled": True} for p in ("codex", "claude", "agy")}}
        team.set_helper(cfg, "code", provider="codex", policy="always")
        said = team.instead_of(cfg, ["code", "docs", "docs"])
        self.assertIn("code: The user always gives this work to a helper", said)
        self.assertIn("docs: Do this part yourself", said)
        self.assertEqual(team.instead_of(cfg, ["review"]), "Do this part yourself.")
        self.assertIn("ask the user before", team.unaided(team.always(cfg)))
        self.assertEqual(team.unaided(()), "Do this part yourself.")
        rules = team.rules(cfg, ["codex", "claude", "agy"], "claude")
        self.assertRegex(rules, r"always gives this work to a helper: code \([^;]*\)\. .*never do it yourself")

    def test_a_failed_start_leaves_no_server_behind(self):
        stage = planner.Stage("대화", "chat", "agy", "gemini-9-pro-high", "high", write=True, web=True)
        lead = SimpleNamespace(tools=({"name": "collect"},), rules="", crew=None)
        with (mock.patch.object(workers, "Pipe", side_effect=OSError("no")), mock.patch.object(agy_acp, "arguments", return_value=["x"]),
              mock.patch.object(Bridge, "close", autospec=True, side_effect=Bridge.close) as closed, self.assertRaises(OSError)):
            workers.Worker(stage, ".", ["agy"], {}, True, lead=lead)
        self.assertEqual(closed.call_count, 1)

    def test_two_open_calls_get_one_report_once(self):
        made, got = self.crew(), []
        first = self.job
        second = made.jobs["code-2"] = Job(first.stage, {"task": "u", "files": []}, id="code-2", state="running")
        made._wait("one", [second], lambda ok, text: got.append(("one", text)))
        made._collect({}, lambda ok, text: got.append(("both", text)), "both")
        second.finish(True, "REPORT-2")
        second.state = "done"
        made._answer()
        self.done()
        made._answer()
        self.assertEqual([name for name, _ in got], ["one", "both"])
        self.assertEqual(str(got).count("REPORT-2"), 1)
        self.assertIn("Already delivered with your other call: code-2", got[1][1])
        made._collect({"ids": ["code-2"]}, lambda ok, text: got.append(("again", text)), "again")
        self.assertIn("REPORT-2", got[-1][1])  # asked for by name

    def test_a_report_stays_noted_until_the_client_goes_on(self):
        made, saved = self.crew(), []
        clock = transport.Clock(60, lambda text: None, lambda close: [])
        clock.crew, clock.confirmed = made, lambda: saved.append([row["state"] for row in clock.owed])
        made.record(clock.owed, clock.store)
        self.done()
        made.tick(clock)
        self.assertEqual(saved, [["kept"]])
        made.call("collect", {}, None, None, lambda ok, text: True, "c")
        self.assertEqual([row["state"] for row in clock.owed], ["sent"])
        clock.receive(SimpleNamespace(receive=lambda left: {"id": 1}))  # something else the client had to say
        clock.arrived("another call")
        self.assertEqual([row["state"] for row in clock.owed], ["sent"])
        clock.arrived("c")
        self.assertEqual((clock.owed, saved[-1]), ([], []))

    def test_a_helper_that_finishes_while_another_report_is_saved_is_not_lost(self):
        """Whether the turn ends or a call waits for both: each report goes out exactly once."""
        for waiting in (False, True):
            with self.subTest(waiting=waiting):
                made, got = self.crew(), []
                clock = transport.Clock(60, lambda text: None, lambda close: [])
                clock.crew = made
                late = [made.jobs.setdefault(f"docs-{n}", Job(self.job.stage, {"task": str(n), "files": []}, id=f"docs-{n}", state="running"))
                        for n in range(2)]

                def store(late=late):
                    if late:
                        job = late.pop(0)
                        job.finish(True, f"REPORT of {job.id}")
                        job.state = "done"

                made.record(clock.owed, store)
                if waiting:
                    made.call("collect", {}, clock, None, lambda ok, text: got.append(text), "c")
                self.done()
                if waiting:
                    limit = time.monotonic() + 5
                    while not got and time.monotonic() < limit:
                        made.tick(clock)
                    self.assertEqual({row["state"] for row in clock.owed}, {"sent"})
                else:
                    made.settle(clock)
                    got = [outbox.reports(clock.outgoing())]
                self.assertEqual(len(clock.owed), 3)
                self.assertEqual([got[0].count(name) for name in ("REPORT of docs-0", "REPORT of docs-1", "REPORT")], [1, 1, 3])

    def test_a_helper_that_finishes_while_the_turn_ends_is_noted(self):
        made, saved = self.crew(), []
        made.record([], lambda: saved.append([row["id"] for row in made.owed]))
        self.done()
        made.finish()
        self.assertEqual(saved, [["code-1"]])

    def test_a_reply_that_nobody_showed_goes_out_again_with_a_note(self):
        made = self.crew()
        clock = transport.Clock(60, lambda text: None, lambda close: [])
        clock.crew = made
        made.record(clock.owed, clock.store)
        self.done()
        made.call("collect", {}, None, None, lambda ok, text: True, "c")
        clock.replied["q"] = [outbox.add(clock.owed, outbox.ANSWER, "a", state=outbox.SENT)]
        clock.doubt()
        made.settle(clock)
        self.assertEqual([row["kind"] for row in clock.outgoing()], ["report", "answer"])
        self.assertEqual(clock.unsure, {row["id"] for row in clock.owed})

    def test_a_rule_that_ends_a_helper_is_no_refusal_by_the_user(self):
        def turn(*after):
            rpc = agy_acp.Antigravity(SimpleNamespace(remote="s", model="m", stage=SimpleNamespace(effort=None)))
            col = providers.Collector("agy", "m")

            def client(*args, **kwargs):
                for text in ("Checking now", None, *after):
                    rpc.update({"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}} if text else {
                        "sessionUpdate": "tool_call_update", "kind": "execute", "toolCallId": "tool-1", "title": "Get-Date",
                        "status": "failed", "rawOutput": "Permission check failed"}, col, {})
                return {"stopReason": "end_turn"}

            with mock.patch.object(rpc, "call", client):
                rpc.turn("Go", None, col)
            return col

        col = turn()
        self.assertTrue(col.denials and col.declined and col.text.endswith(agy_acp.BLOCKED))
        self.assertNotIn(agy_acp.DECLINED, col.text)
        col = turn("The clock is off limits.")
        self.assertTrue(col.denials)
        self.assertFalse(col.declined)

    def test_antigravity_reports_deleted_files_and_refused_steps(self):
        touched, steps = [], []
        col = providers.Collector("agy", on_touch=touched.append, on_step=lambda provider, step: steps.append(step["state"]))
        agy_acp.Antigravity(SimpleNamespace()).update({"sessionUpdate": "tool_call_update", "kind": "delete", "status": "completed",
                                                       "toolCallId": "file-1", "locations": [{"path": "old.txt"}]}, col, {})
        self.assertEqual((touched, col.files), (["old.txt"], ["old.txt"]))
        for where in ("body", "info"):  # print mode calls a refused step done
            info = {"name": "run_command", "parameters": {"CommandLine": "Get-Date"}, **({"denied": True} if where == "info" else {})}
            col._agy({"event": "step_update", "step_update": {"step_index": len(steps), "state": "DONE", "tool_info": info,
                                                              **({"denied": True} if where == "body" else {})}})
            self.assertEqual(steps[-1], "denied")

    def three(self):
        """Three finished helpers, and Antigravity as the main AI."""
        made = self.crew()
        clock = transport.Clock(60, lambda text: None, lambda close: [])
        clock.crew = made
        made.record(clock.owed, clock.store)
        for name in "abc":
            job = made.jobs[name] = Job(self.job.stage, {"task": name, "files": []}, id=name, state="running")
            job.finish(True, f"{name} starts\n" + "line\n" * 300 + f"{name} ends")
            job.state = "done"
        del made.jobs["code-1"]
        made.tick(clock)
        return made, clock

    @staticmethod
    def asks(made, clock, *ids):
        call = Call("collect", {"ids": list(ids)}, 1)
        made.call(call.name, call.args, clock, None, call.reply, call)
        return call

    @staticmethod
    def shows(clock, output, status="completed"):
        agy_acp.Antigravity.confirm({"status": status, "kind": "read", "rawOutput": output}, clock)

    def left(self, made, clock):
        """What would go out again if the turn ended here."""
        clock.doubt()
        made.settle(clock)
        return [row["id"] for row in clock.outgoing()]

    def test_antigravity_confirms_each_report_on_its_own(self):
        """It saves a long reply to a file. Which call an output belongs to says nothing, the numbers around a report do."""
        made, clock = self.three()
        call = self.asks(made, clock, "a", "b", "c")
        text = call.answer[1]
        for output, status in (("Saved to C:/x/output.txt", "completed"), ("timed out", "failed"), ("a starts\na ends", "completed"), (text, "in_progress")):
            self.shows(clock, output, status)
            self.assertEqual([row["id"] for row in clock.owed], ["a", "b", "c"])
        lines = text.splitlines()
        self.shows(clock, "\n".join(lines[:320]))  # all of a, and the start of b
        self.assertEqual([row["id"] for row in clock.owed], ["b", "c"])
        self.shows(clock, "\n".join(lines[-320:]))  # all of c, and the end of b, which it has read in two parts by now
        self.assertEqual(clock.owed, [])
        self.assertEqual(self.left(made, clock), [])

    def test_a_report_in_the_middle_that_nobody_read_goes_out_again(self):
        made, clock = self.three()
        text = self.asks(made, clock, "a", "b", "c").answer[1]
        self.shows(clock, text[:text.index("b starts")].rpartition("[Report")[0])
        self.shows(clock, "error: " + text[text.index("b ends"):].partition("]")[2], "failed")
        self.assertEqual(self.left(made, clock), ["b"])

    def test_a_report_that_was_read_once_never_comes_again(self):
        """It was asked for by name a second time, or it was read only after the turn had ended."""
        for order in ("second", "first", "late"):
            with self.subTest(order):
                made, clock = self.three()
                one = self.asks(made, clock, "a")
                two = self.asks(made, clock, "a", "b")
                self.assertIn("a ends", two.answer[1])
                if order == "late":
                    self.assertEqual(self.left(made, clock), ["a", "b", "c"])
                    clock.doubt()
                self.shows(clock, (two if order == "second" else one).answer[1])
                made.tick(clock)
                self.assertEqual(self.left(made, clock), {"second": ["c"], "first": ["b", "c"], "late": ["b"]}[order])

    def test_a_call_that_was_given_up_says_nothing_about_the_other_one(self):
        made, clock = self.three()
        one, two = self.asks(made, clock, "a"), self.asks(made, clock, "a")
        made.drop(one)
        self.assertEqual([row["state"] for row in clock.owed], ["sent", "kept", "kept"])
        self.shows(clock, two.answer[1])
        made.drop(two)
        self.assertEqual(self.left(made, clock), ["b", "c"])

    def test_one_review_for_each_request(self):
        """Done: no other. At work: wait for it. Failed: what the user chose. Two at once: one that covers both."""
        cfg = {"providers": {p: {"enabled": True} for p in config.PROVIDERS}}
        team.set_helper(cfg, "review", provider="codex", policy="always")
        stage = SimpleNamespace(provider="codex", kind="review", write=False, role="검토")
        for outcome in ("done", "failed", "running"):
            with self.subTest(outcome):
                gate, got, ran = threading.Event(), [], []
                if outcome != "running":
                    gate.set()

                def work(job, gate=gate, ran=ran, good=outcome != "failed"):
                    ran.append(job.call["task"])
                    gate.wait(60)
                    job.finish(good, "THE REVIEW")

                made = Crew(".", SimpleNamespace(links={}), lambda raw, clock, main: ([(stage, c) for c in team.arguments(raw)[0]], False),
                            work, lambda job: None, instead=lambda roles: team.instead_of(cfg, roles))
                clock = transport.Clock(60, lambda text: None, lambda close: [])
                clock.crew = made
                two = {"parts": [{"role": "review", "task": "one", "files": ["a.py"]}, {"role": "review", "task": "two", "files": ["b.py"]}]}

                def until(n, made=made, clock=clock, got=got):
                    limit = time.monotonic() + 16
                    while len(got) < n and time.monotonic() < limit:
                        made.tick(clock)
                        time.sleep(.01)
                    self.assertEqual(len(got), n)

                try:
                    made.call("delegate", two, None, None, lambda ok, text: got.append(text), 1)
                    if outcome != "running":
                        until(1)
                    made.call("delegate", {"role": "review", "task": "three"}, None, None, lambda ok, text: got.append(text), 2)
                finally:
                    gate.set()
                until(2)
                self.assertEqual(ran, ["1. one\nFiles: a.py\n\n2. two\nFiles: b.py"])
                self.assertEqual(str(got).count("THE REVIEW"), 1)
                self.assertIn({"done": "already had its review", "failed": "ask the user before you do it yourself", "running": "already at work"}[outcome],
                              got[-1])
                made.finish()


class Counting(unittest.TestCase):
    def total(self, count):
        return {"modelUsage": {"m": {"inputTokens": count}}} if count else {}

    def test_a_result_without_a_total_is_counted_once(self):
        worker = workers.Worker.__new__(workers.Worker)
        worker.total, worker.loose, worker.resumed, used = {}, {}, False, {}
        col = SimpleNamespace(usage={"input": 100}, delegated=False)
        for count in (100, None, 300, 400):
            workers._sum(used, worker._whole(self.total(count), col))
        self.assertEqual(used, {"input": 400})
        col.delegated = True
        self.assertEqual(worker._whole({}, col), {"input": 100, "unmeasured": 1})

    def test_a_notebook_counts_as_a_changed_file(self):
        col = providers.Collector("claude")
        col._claude({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "1", "name": "NotebookEdit", "input": {"notebook_path": "a.ipynb"}}]}})
        col._claude({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]}})
        self.assertEqual(list(col.files), ["a.ipynb"])

    def test_antigravity_says_when_its_own_subagents_worked(self):
        col = providers.Collector("agy")
        col._agy({"event": "step_update", "step_update": {"step_index": 1, "subagent_info": {"id": "s"}, "state": "DONE"}})
        self.assertTrue(col.delegated)
        col = providers.Collector("agy")
        agy_acp.Antigravity(SimpleNamespace()).update({"sessionUpdate": "tool_call", "toolCallId": "t1", "kind": "other",
                                                       "title": "Run invoke_subagent"}, col, {})
        self.assertTrue(col.delegated)

    def test_a_refused_hand_off_of_a_subagent_is_no_blocked_action(self):
        col = providers.Collector("claude")
        col._claude({"type": "result", "subtype": "success", "result": "ok", "session_id": "s", "permission_denials": [
            {"tool_name": "mcp__nexus__delegate", "tool_input": {}}, {"tool_name": "Bash", "tool_input": {"command": "x"}}]})
        self.assertEqual(col.denials, ["Bash x"])

    def test_subagents_of_codex_without_a_number_are_not_counted_as_none(self):
        for told, turns, unknown in ((False, 1, True), (True, 1, False), (True, 2, True)):
            rpc, col = codex_rpc.Codex(SimpleNamespace(remote="m")), providers.Collector("codex")

            def turn(prompt, clock, col, rpc=rpc, told=told, turns=turns):
                rpc.children["k"] = codex_rpc.Child(True)
                rpc.child_event({"method": "turn/started", "params": {"threadId": "k", "turn": {"id": "t"}}}, col)
                if told:
                    rpc.child_event({"method": "thread/tokenUsage/updated", "params": {"threadId": "k", "tokenUsage": {
                        "total": {"inputTokens": 5}, "last": {"inputTokens": 5}}}}, col)
                rpc.child_event({"method": "turn/completed", "params": {"threadId": "k", "turn": {"id": "t"}}}, col)
                if turns == 2:  # it works again, and this time nobody says what that used
                    rpc.child_event({"method": "turn/started", "params": {"threadId": "k", "turn": {"id": "u"}}}, col)
                    rpc.child_event({"method": "thread/tokenUsage/updated", "params": {"threadId": "k", "turnId": "t", "tokenUsage": {
                        "total": {"inputTokens": 5}, "last": {"inputTokens": 5}}}}, col)  # late, and about the first turn
                    rpc.child_event({"method": "turn/completed", "params": {"threadId": "k", "turn": {"id": "u"}}}, col)

            with mock.patch.object(rpc, "_turn", turn):
                rpc.turn("", None, col)
            self.assertEqual("unmeasured" in col.usage, unknown)

    def test_a_late_or_empty_token_event_of_a_subagent_changes_nothing(self):
        def usage(*totals, turns=()):
            rpc, col = codex_rpc.Codex(SimpleNamespace(remote="m")), providers.Collector("codex")

            def turn(prompt, clock, col):
                rpc.children["k"] = codex_rpc.Child(True)
                turn = {"threadId": "k", "turn": {"id": "t"}}
                rpc.child_event({"method": "turn/started", "params": turn}, col)
                for n, total in enumerate(totals):
                    counts = total and {"total": {"inputTokens": total}, "last": {"inputTokens": totals[0]}}
                    about = turns[n] if turns else "t"
                    rpc.child_event({"method": "thread/tokenUsage/updated", "params": {"threadId": "k", "turnId": about, "tokenUsage": counts}}, col)
                rpc.child_event({"method": "turn/completed", "params": turn}, col)

            with mock.patch.object(rpc, "_turn", turn):
                rpc.turn("", None, col)
            return col.usage.get("own"), col.usage.get("unmeasured")

        self.assertEqual(usage(100, None, 175), (175, None))
        self.assertEqual(usage(None), (None, 1))
        self.assertEqual(usage(100, 175, 100, turns=("s", "t", "s")), (175, None))  # the turn before repeats what it used
        self.assertEqual(usage(100, 40), (140, None))  # Codex counts from the start again

    def test_an_answer_counts_as_received_once_the_client_shows_that_call(self):
        saved = []
        clock = transport.Clock(60, lambda text: None, lambda close: [])
        texts = lambda: [row["text"] for row in clock.owed]  # noqa: E731
        clock.confirmed = lambda: saved.append(texts())
        clock.replied["c"] = [outbox.add(clock.owed, outbox.ANSWER, "a", state=outbox.SENT)]
        outbox.add(clock.owed, outbox.MESSAGE, "b")
        for event in ({}, {"method": "thread/tokenUsage/updated", "params": {"threadId": "t"}}):
            clock.receive(SimpleNamespace(receive=lambda left, event=event: event))
        clock.arrived("d")
        clock.ended("c", "Tool execution failed")
        self.assertEqual((texts(), saved), (["a", "b"], []))
        clock.arrived("c")
        self.assertEqual((texts(), saved), (["b"], [["b"]]))

    def test_what_an_earlier_task_left_keeps_every_instruction(self):
        long = "A" * 9_000 + "KEEP_THIS" + "B" * 9_000
        rows = outbox.carried([outbox.add([], outbox.MESSAGE, long, "1@7", outbox.SENT), outbox.add([], outbox.MESSAGE, "short one", "2"),
                               outbox.add([], outbox.ANSWER, "Question: Which?\nThe user answered: Bold", "3"),
                               outbox.add([], outbox.NOTE, "only for the moment", "4"),
                               *(outbox.add([], outbox.REPORT, text, str(n), outbox.KEPT) for n, text in
                                 enumerate(("x" * 7_500, "The middle report. " * 5, "y" * 7_500), 5))], 7)
        self.assertTrue(outbox.valid(rows))
        text = outbox.unread(rows)
        self.assertIn(long, text)
        self.assertIn("The middle report. " * 5, text)
        self.assertIn("characters left out", text)
        self.assertLess(len(text), len(long) + outbox.REPORTS + 1_500)
        self.assertIn(outbox.UNSURE, text)
        self.assertNotIn("only for the moment", text)
        self.assertEqual(sorted((long, "short one", "Bold"), key=text.index), [long, "short one", "Bold"])
        self.assertEqual([outbox.place(row) for row in rows], [(7, int(row["id"][0])) for row in rows])
        # Whoever holds that turn needs only what it has missed. Everyone else gets all of it.
        self.assertEqual(outbox.due({"round": 7}, rows), [])
        self.assertEqual(outbox.due({"round": 7, "missed": rows[1:2]}, rows), rows[1:2])
        self.assertEqual(outbox.due({"round": 6}, rows), rows)
        self.assertEqual(outbox.due({}, rows), rows)
        old = [{**rows[0], "id": "message-17"}]  # from 0.3.0, which noted no turn
        self.assertEqual(outbox.due({"round": 9}, old), old)

    def test_a_summary_leaves_out_what_goes_along_in_full(self):
        full = {"request": "ask", "answers": [{"text": "Which?", "asked": True}], "events": [(0, "", "early"), (1, "", "Bold"), (1, "", "late")]}
        history = planner.remember_stopped([], self.plan(), app.STOPPED_TURN, "")
        short = {"request": history[0][0], "short": True, "answers": [], "stopped": True, "progress": history[0][1].removeprefix(app.STOPPED_TURN).strip()}
        words = ["ask", "early", "Bold", "late"]
        for turn in (full, short):
            for left in ((), (0,), (1,), (2, 3), (0, 1, 2, 3)):
                text = handover.recap([turn], 1, [[outbox.add([], outbox.MESSAGE, "", outbox.name(n, 1)) for n in left]])
                self.assertEqual([n for n, word in enumerate(words) if f": {word}\n" not in text + "\n"], list(left), text)
                self.assertEqual(text.count(handover.HELD), len(left))

    def test_entries_of_an_older_version_are_known_by_their_words(self):
        rows = [outbox.add([], outbox.MESSAGE, "same", "message-4"), outbox.add([], outbox.ANSWER, inquiries.exchange("Which?", ["Bold"]), "x")]
        links = {"one": {"round": 3}, "two": {"round": 2}, "new": {"round": 3, "missed": []}}
        new = outbox.add([], outbox.MESSAGE, "new", "1@2")
        outbox.dated([*rows, new], links, 3)
        self.assertEqual([row["id"] for row in (*rows, new)], ["message-4@3", "x@3", "1@2"])
        self.assertEqual(links, {"one": {"round": 3, "missed": rows}, "two": {"round": 2}, "new": {"round": 3, "missed": []}})
        turn = {"request": "ask", "answers": [{"text": "Which?", "asked": True}], "events": [(0, "", "same"), (0, "", "same"), (1, "", "Bold")]}
        text = handover.recap([turn], 1, [rows])
        self.assertEqual((text.count(": same\n"), text.count(handover.HELD), "Bold" in text), (1, 2, False))

    def plan(self):
        plan = planner.Plan("ask", "question", "normal", "auto", [planner.Stage("대화", "chat", "codex", "m", "low")], sizes=[])
        planner.add_requests(plan, 0, ["early"], turn=1)
        plan.dialog.append({"at": 0, "question": {"text": "Which?", "provider": "codex", "role": "대화"}, "answer": "Bold", "multiple": False})
        planner.add_requests(plan, 0, ["late"], turn=1)
        return plan

    def test_an_older_word_never_looks_like_the_newest(self):
        plan = self.plan()
        owed = plan.stages[0].owed
        self.assertEqual([row["id"] for row in owed], ["1@1", "3@1"])
        rows = planner.unheard(plan, 1, [owed[0], outbox.add([], outbox.REPORT, "r", "code-1")])
        self.assertEqual([(row["id"], row["state"]) for row in rows], [("1@1", "waiting"), ("2@1", "sent"), ("3@1", "sent"), ("code-1", "waiting")])
        self.assertEqual(rows[1]["text"], "Question: Which?\nThe user answered: Bold")
        self.assertEqual(planner.unheard(plan, 1, [owed[1]]), [owed[1]])
        self.assertEqual(planner.unheard(plan, 1, []), [])


if __name__ == "__main__":
    unittest.main()
