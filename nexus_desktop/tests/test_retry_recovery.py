"""A failed lookup must not hold up a later retry. An interrupted prompt has no answer."""
import threading
from unittest import TestCase, mock

from nexus_desktop.engine import DesktopSession
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import providers
from nexus_terminal.transport import Clock


class RetryAfterLookup(DesktopFixture):
    def test_pinned_claude_rechecks_after_a_failed_lookup_without_a_manual_refresh(self):
        self.state(claude={"mode": "quota"})
        w = self.launch("claude")
        self.send("Try this", provider="claude", model="claude-sonnet-9-9", effort="high")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.state()
        w.session._catalogs.clear()
        w.shared.clear()
        capture = providers.process.capture
        attempts = []

        def unavailable_twice(command, *args, **kwargs):
            if "--safe-mode" in command:
                attempts.append(True)
                if len(attempts) <= 2:
                    return 1, ""
            return capture(command, *args, **kwargs)

        def retry():
            w.chat.retry()
            self.wait(lambda: w.prompt is not None or w.state == "idle")
            if w.prompt:
                w.prompt.yes.click()
            self.idle()

        with mock.patch.object(providers.process, "capture", unavailable_twice):
            retry()
            self.assertTrue(w.session.retryable)
            self.assertEqual(len(self.turns()), 1)
            self.assertEqual(len(attempts), 2)
            self.assertIn("모델 목록을 읽지 못했습니다", w.notice_label.text())
            retry()
            self.assertEqual(len(attempts), 3)
        first, last = self.turns("claude")
        for flag, value in (("--model", "claude-sonnet-9-9"), ("--effort", "high")):
            for turn in (first, last):
                self.assertEqual(turn["args"][turn["args"].index(flag) + 1], value)


class InterruptedPrompt(TestCase):
    def test_cancel_while_another_prompt_is_open_or_just_closed(self):
        for waiting in (True, False):
            with self.subTest(waiting=waiting):
                session = object.__new__(DesktopSession)
                session._asking = threading.Lock()
                session.cancel = threading.Event()
                if waiting:
                    session._asking.acquire()
                session.cancel.set()
                self.assertIsNone(session.confirm(None))
                session.cancel.clear()
                clock = Clock(10, None, None, session.cancel.is_set)

                def interrupt(request):
                    session.cancel.set()
                    return session.confirm(request)

                clock.approval = interrupt
                with self.assertRaises(KeyboardInterrupt):
                    clock.ask(None)
