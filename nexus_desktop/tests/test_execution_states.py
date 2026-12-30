"""A retry after a failed save must start with the same input as a retry after reopening."""
from unittest import mock

from nexus_desktop import room
from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal


class ExecutionStates(DesktopFixture):
    def test_an_access_change_after_planning_returns_the_unsent_draft(self):
        w = self.launch("codex")
        execute = w.session.execute_gui

        def changed(*args, **kwargs):
            w.session.access.select("read", w.session.cwd)
            return execute(*args, **kwargs)

        with mock.patch.object(w.session, "execute_gui", changed):
            self.send("Make a button")
            self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Make a button")
        self.assertIsNone(w.session.pending)
        self.assertFalse(self.turns("codex"))

    def test_a_failed_pause_keeps_late_input_in_the_first_retry_prompt(self):
        self.retry_after_failure(save_first=True)

    def test_a_retry_before_the_store_recovers_cannot_overtake_late_input(self):
        self.retry_after_failure(save_first=False)

    def retry_after_failure(self, *, save_first):
        self.state(codex={"mode": "quota"})
        w = self.launch("codex")
        incoming, save = Journal.incoming, Journal.save
        words = ("Use blue instead", "Preview only")
        failures = []

        def drain(journal, close=False):
            if close and not failures:
                for word in words:
                    journal.enqueue(word)
                failures.append("drain")
                raise ConfigError("busy")
            if close and not save_first:
                raise ConfigError("busy")
            return incoming(journal, close)

        def blocked(journal, state, *args, **kwargs):
            if state in ("paused", "uncertain"):
                failures.append("save")
                raise ConfigError("busy")
            return save(journal, state, *args, **kwargs)

        with mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
            with mock.patch.object(Journal, "incoming", drain), mock.patch.object(Journal, "save", blocked):
                self.send("Make a button")
                self.idle()
                self.assertFalse(w.session.save_again())
            if save_first:
                self.assertTrue(w.session.save_again())
        self.assertEqual(failures, ["drain", "save", "save"] if save_first else ["drain"])
        self.assertEqual(len(self.turns("codex")), 1)
        self.state(codex={})
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt is not None:
            w.prompt.yes.click()
        self.idle()
        first = self.turns("codex")[1]["prompt"]
        self.assertEqual([first.count(word) for word in words], [1, 1], first)
        self.assertLess(first.index(words[0]), first.index(words[1]))
        self.assertEqual(len(self.turns("codex")), 2)
        stored = Archive.read(w.session)[0][-1]
        shown = "\n".join(text for _, text in room.messages(stored))
        self.assertEqual([shown.count(word) for word in words], [1, 1], shown)
        self.assertLess(shown.index(words[0]), shown.index(words[1]))
