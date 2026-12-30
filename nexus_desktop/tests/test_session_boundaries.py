"""Failures between a completed turn and the next one. Only temporary journals and test clients."""
import threading
import unittest
from unittest import mock

from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_finished_answers as cases
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal


class SessionBoundaries(cases.Answers):
    def test_unsent_draft_survives_a_failed_lease(self):
        w = self.begin()
        self.ask("claude", "Previous request")
        entered, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def unavailable():
            entered.set()
            go.wait(60)
            raise ConfigError("busy")

        draft = "Inspect the earlier work"
        for stop in (False, True):
            with self.subTest(stop=stop), mock.patch.object(w.session.journal, "own", unavailable):
                entered.clear()
                go.clear()
                self.send(draft, provider="codex")
                self.wait(lambda: w.state == "running" and entered.is_set())
                w.composer.editor.setPlainText("More context")
                if stop:
                    w.stop()
                go.set()
                self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), draft + "\n\nMore context")
                self.assertFalse(w.session.retryable)
                self.assertFalse(self.turns("codex"))
                self.assertNotIn(draft, repr(Archive.read(w.session)[0]))
        w.close()

    def test_a_stop_before_ready_has_no_files_of_its_own(self):
        w = self.begin()
        self.ask("claude", "Old request")
        self.assertIn("app.py", w.session.turn_files)
        entered, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        save = Journal.save

        def blocked(journal, state, *args, **kwargs):
            if state == "ready":
                entered.set()
                go.wait(60)
                raise ConfigError("busy")
            return save(journal, state, *args, **kwargs)

        with mock.patch.object(Journal, "save", blocked):
            self.send("New request", provider="codex")
            self.wait(lambda: w.state == "running" and entered.is_set())
            w.stop()
            go.set()
            self.idle()
        self.assertFalse(self.turns("codex"))
        w = self.reopen()
        self.assertFalse(w.session.retryable)
        self.assertNotIn("app.py", Archive.read(w.session)[0][-1]["progress"])
        self.assertEqual(self.ask("agy").count("app.py"), 1)
        w.close()

    def late_messages(self, count):
        """Enqueue in the last instant of the turn, then fail the next few attempts to close it."""
        incoming = Journal.incoming
        hits = []

        def delayed(journal, close=False):
            if close and len(hits) < count:
                if not hits:
                    journal.enqueue(cases.FIRST)
                    journal.enqueue(cases.SECOND)
                hits.append(1)
                raise ConfigError("busy")
            return incoming(journal, close)

        self.enterContext(mock.patch.object(Journal, "incoming", delayed))
        self.enterContext(mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000))
        self.state(claude={"text": cases.ANSWER})
        self.ask("claude", "Make a button")

    def check_order(self, text):
        words = (cases.FIRST, cases.SECOND, cases.NEWER)
        self.assertEqual([text.count(word) for word in words], [1, 1, 1], text)
        self.assertLess(text.index(words[0]), text.index(words[1]))
        self.assertLess(text.index(words[1]), text.index(words[2]))

    def test_a_third_ai_reads_late_input_in_the_short_record(self):
        self.begin(history=False)
        self.late_messages(1)
        self.reopen()
        self.check_order(self.ask("codex", cases.NEWER))
        w = self.reopen()
        self.check_order(self.ask("agy"))
        w.close()

    def test_a_failed_stop_does_not_undo_an_earlier_turns_receipts(self):
        w = self.begin()
        self.late_messages(2)
        self.assertTrue(w.session.unclosed)
        entered, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        incoming, save = Journal.incoming, Journal.save

        def delayed(journal, close=False):
            if close and not entered.is_set():
                entered.set()
                go.wait(60)
                raise ConfigError("busy")
            return incoming(journal, close)

        def blocked(journal, state, *args, **kwargs):
            if state == "paused":
                raise ConfigError("busy")
            return save(journal, state, *args, **kwargs)

        with mock.patch.object(Journal, "incoming", delayed), mock.patch.object(Journal, "save", blocked):
            self.send(cases.NEWER, provider="codex")
            self.wait(lambda: w.state == "running" and entered.is_set())
            w.stop()
            go.set()
            self.idle()
        self.assertTrue(w.session.unsaved)
        self.assertTrue(w.session.save_again())
        self.assertFalse(self.turns("codex"))
        w = self.reopen()
        self.check_order(self.ask("claude"))
        self.assertEqual(self.ask("claude", "Again"), "Again")
        w.close()


if __name__ == "__main__":
    unittest.main()
