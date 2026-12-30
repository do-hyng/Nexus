"""A login result belongs to the AI and the executable checked when typing began."""
import threading
from unittest.mock import patch

from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_terminal import providers


class LoginAhead(ChoiceFixture):
    def checks(self, provider):
        return sum(c["args"][:2] in (["login", "status"], ["auth", "status"], ["login", "--status"])
                   for c in self.calls(provider))

    def write(self, words):
        w = self.win
        name = w.composer.provider.service()
        before = self.checks(name)
        w.composer.editor.insertPlainText(words[:1])
        w.composer.editor.insertPlainText(words[1:])
        self.wait(lambda: self.checks(name) > before, timeout=4)
        self.wait(lambda: w.session.checking[-1].done())

    def test_typing_checks_once_then_expiry_replacement_and_failed_login_check_again(self):
        w = self.launch("claude")
        self.pick(("claude", "claude-sonnet-9-9"), "high", "auto")
        self.chat("First")  # Exercise login caching with an already running client.
        for case in ("fresh", "expired", "replaced", "logged out"):
            with self.subTest(case):
                before = self.checks("claude")
                self.state(claude={"auth": "none"} if case == "logged out" else {})
                self.write(case)
                self.assertEqual(self.checks("claude"), before + 1)
                name, when, cwd, job = w.session.checking
                if case == "expired":
                    w.session.checking = name, when - 61, cwd, job
                elif case == "replaced":
                    with (self.bin / "claude.py").open("a", encoding="utf-8") as f:
                        f.write("\n# updated client\n")
                elif case == "logged out":
                    self.assertIsNone(job.result())
                    self.state()
                w.submit()
                self.idle()
                # A changed executable also triggers the window's independent catalog refresh.
                self.assertEqual(self.checks("claude"), before + {"fresh": 1, "replaced": 3}.get(case, 2))
                self.assertFalse(w.session.pending)
                self.assertEqual(self.turns("claude")[-1]["prompt"], case)

    def test_a_manual_refresh_that_finds_another_account_invalidates_the_draft_check(self):
        w = self.launch("claude")
        self.pick(("claude", "claude-sonnet-9-9"), "high", "auto")
        self.chat("First")
        self.write("Private follow-up")
        self.state(claude={"user": "another"})
        w.refresh_provider("claude", force=True)
        self.idle()
        w.submit()
        self.idle()
        self.assertFalse(w.session.pending)
        first, second = self.turns("claude")
        self.assertNotEqual(first["pid"], second["pid"])
        self.assertEqual(first["sid"], second["sid"])
        self.assertEqual(second["prompt"], "Private follow-up")

    def test_switching_ai_and_sending_during_a_slow_check_use_the_normal_login_path(self):
        w = self.launch("codex", "agy")
        self.pick(("codex", "gpt-top"), "high", "auto")
        self.write("First")
        self.pick(("agy", "gemini-9-pro"), "low", "auto")
        before = self.checks("agy")
        w.submit()
        self.idle()
        self.assertEqual(self.checks("agy"), before + 1)
        self.assertFalse(self.turns("codex"))
        started, release = threading.Event(), threading.Event()
        probe = providers.probe

        def slow(*args, **kwargs):
            if not started.is_set():
                started.set()
                release.wait(12)
            return probe(*args, **kwargs)

        with patch.object(providers, "probe", slow):
            try:
                w.composer.editor.insertPlainText("Second")
                self.wait(started.is_set)
                early = w.session.checking[-1]
                w.submit()
                self.idle()
                self.assertFalse(early.done())
                self.assertEqual(self.turns("agy")[-1]["prompt"], "Second")
            finally:
                release.set()
        self.wait(early.done)
