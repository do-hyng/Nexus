"""An unanswered question stays where it was asked, including on Retry."""
from itertools import product
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop import handover, questions, room
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests import test_waiting
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import planner
from nexus_terminal.transport import Interrupted


class Unanswered(DesktopFixture):
    shown = test_waiting.Waiting.shown

    def test_enter_after_a_question_is_posted_but_before_it_is_shown(self):
        for main, end, reply in product(("codex", "claude"), ("esc", "close", "lost"), (False, True)):
            with self.subTest(main=main, end=end, reply=reply):
                self.before_question(main, end, reply)

    def before_question(self, main, end, reply):
        self.state(**{main: {"mode": "native_question"}})
        w = self.launch("codex", "claude", language="en")
        self.activate_window()
        session = w.session
        ask, send = session.pool.on_input, session.send_event
        release, posted = Event(), Event()

        def ready(*args):
            release.wait(60)
            return ask(*args)

        def post(event, *args):
            send(event, *args)
            if event == "inquiry":
                posted.set()

        with patch.object(session.pool, "on_input", ready), patch.object(session, "send_event", post):
            try:
                self.send("Design a site", provider=main)
                self.wait(lambda: w.accept)
                sid = w.active_id
                w.composer.editor.setFocus()
                QTest.keyClicks(w.composer.editor, "Keep the date")
            finally:
                release.set()
            self.assertTrue(posted.wait(16))  # Keep Qt from showing the panel until after Enter.
            self.assertIsNone(w.chat.inquiry)
            QTest.keyClick(w.windowHandle(), Qt.Key.Key_Return)
            self.wait(lambda: w.chat.inquiry and not w.adding)
            if reply:
                self.mouse(w.chat.choices.rows[1][0])
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
            live = [a.get("unanswered") for a in session.capture]
            if end == "lost":
                proc = session.pool.hot[main].pipe.proc
                proc.kill()
                proc.wait(timeout=5)
            elif end == "esc":
                QTest.keyClick(w.windowHandle(), Qt.Key.Key_Escape)
            if end != "close":
                self.idle()
            w.close()
            self.wait(lambda: w.bus.closed)

        self.state()
        w = self.launch()
        w.restore(sid)
        self.idle()
        turn = Archive.read(w.session)[0][-1]
        other = "claude" if main == "codex" else "codex"
        self.send("Next step", provider=other)
        self.idle()
        prompt = self.turns(other)[-1]["prompt"]
        w.close()
        self.wait(lambda: w.bus.closed)
        self.assertIn("Added during the task:", prompt)
        self.assertNotIn("The user answered: Keep the date", prompt)
        self.assertEqual("The user answered: Bold" in prompt, reply)
        if not reply:
            self.assertNotIn("The user answered:", prompt)
        transcript = handover.recap([turn], 1)
        self.assertIn("Added during the task: Keep the date", transcript)
        self.assertEqual("The user answered: Bold" in transcript, reply)
        self.assertEqual(live, [None, True] if reply else [True])
        self.assertEqual([a.get("unanswered") for a in turn["answers"]], live)

    def test_a_message_during_retry_is_not_a_reply_to_the_previous_question(self):
        plan = planner.Plan("Design a site", "question", "normal", "auto", [])
        plan.dialog.append(dict(at=0, question={"asked": True, "text": "Colour?\n1. Red\n2. Blue"}, answer=""))
        planner.add_requests(plan, 0, ["Check the logo"])
        self.assertEqual(planner.said(plan), 2)
        answers, events = questions.transcript(plan, [{"text": "Done"}])
        full = dict(request=plan.request, added=plan.added, answers=answers, events=events)
        request, summary = planner.remember_turn([], plan, "Done")[0]
        short = dict(request=request, short=True, answers=[{"role": "저장된 요약", "text": summary}])
        for turn in (full, short):
            text = handover.recap([turn], 1)
            self.assertIn("2. Blue\nAdded during the task: Check the logo", text)
            self.assertNotIn("The user answered", text)
        self.assertIn("Unanswered question: Colour?", questions.restated(plan))

    def test_lost_client_then_retry(self):
        self.endings("retry")

    def test_lost_client_then_another_ai_or_immediate_close(self):
        self.endings("disconnect", "disconnect and close")

    def test_stop_or_close(self):
        self.endings("stop", "close")

    def test_limit_or_withdrawal(self):
        self.endings("limit", "withdraw")

    def endings(self, *ends):
        for main, n, history, end in product(("codex", "claude"), (1, 2), (True, False), ends):
            with self.subTest(main=main, question=n, history=history, end=end):
                self.attempt(main, n, history, end)

    def attempt(self, main, n, history, end):
        self.state(**{main: {"mode": "native_question"}})
        w = self.launch("codex", "claude", language="en")
        w.save(lambda cfg: edit_preferences(cfg, history=history))
        ask = w.session._ask_user

        def question(*args):
            try:
                return ask(*args)
            except KeyboardInterrupt:
                # The protocol reader is waiting for the panel. A limit ends that wait.
                if end == "limit":
                    raise Interrupted("quota") from None
                raise

        def recorded():
            return "\n".join(text for turn in Archive.read(w.session)[0] for _, text in room.messages(turn))

        def reopen():
            w.close()
            self.wait(lambda: w.bus.closed)
            opened = self.launch()
            opened.restore(sid)
            self.idle()
            return opened

        def check(text):
            self.assertEqual([text.count(word) for word in words], [1] * len(words), text)
            self.assertEqual(sorted(words, key=text.index), words)
            self.assertNotIn("Waiting instruction", text)

        with patch.object(w.session, "_ask_user", question):
            self.send("Design a site", provider=main)
            self.wait(lambda: w.chat.inquiry)
            sid = w.active_id
            words = ["Which style?"]
            if n == 2:
                self.mouse(w.chat.choices.rows[1][0])
                self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
                words.append("Which pages?")
            words.append(w.chat.inquiry.request.labels[1])
            self.send("Waiting instruction")
            self.assertTrue(w.chat.messages.waiting)
            if end == "stop":
                QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
            elif end in ("withdraw", "limit"):
                self.assertTrue(w.chat.inquiry.reply(None))
            elif end == "close":
                w.close()
            else:
                proc = w.session.pool.hot[main].pipe.proc
                proc.kill()
                proc.wait(timeout=5)
                if end == "disconnect and close":
                    w.close()
            if not end.endswith("close"):
                self.idle()
                check(self.shown())
                self.assertEqual(w.composer.editor.toPlainText(), "Waiting instruction")
                check(recorded())
            w = reopen()
        check(self.shown())
        check(recorded())
        self.state(**{main: {"text": "Retry finished"}})
        if end == "retry":
            self.assertTrue(w.session.retryable)
            w.chat.retry()
            self.wait(lambda: w.prompt is not None or w.state == "idle")
            if w.prompt:
                w.prompt.yes.click()
            self.idle()
            words.append("Retry finished")
            check(self.shown())
            w = reopen()
            check(self.shown())
            check(recorded())
        other = "claude" if main == "codex" else "codex"
        self.send("Please do the second option.", provider=other)
        self.idle()
        prompt = self.turns(other)[-1]["prompt"]
        # The first reply in a batch may still be owed in full, with its own question.
        check(prompt.partition("[Nexus] An earlier task")[0])
        self.assertEqual(prompt.count("Which pages?" if n == 2 else "Which style?"), 1)
        check(recorded())
        w.close()
        self.wait(lambda: w.bus.closed)
