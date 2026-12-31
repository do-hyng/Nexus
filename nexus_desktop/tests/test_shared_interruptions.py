"""Failed reads during a pending save and a stop while a helper prepares its context."""
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop import engine
from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_delivery import CODE, Chat
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.crew import Crew


class PendingChoices(ChoiceFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))

    def pending(self):
        w = self.launch("codex", "claude")
        self.pick(("claude", "claude-opus-9-9"), "max", "auto")
        sid = self.chat("First")
        with patch.object(Archive, "keep_choices", side_effect=ConfigError("busy")):
            self.pick(("codex", "gpt-top"), "high", "read")
            w.new()
            self.idle()
        unseal, errors = engine.unseal, []

        def failed_read(raw):
            value = unseal(raw)
            if isinstance(value, dict) and "model" in value and "access" in value:
                errors.append(True)
                raise ConfigError("could not read choices")
            return value

        with patch.object(engine, "unseal", failed_read):
            w.restore(sid)
            self.idle()
        self.assertTrue(errors)
        return w, sid

    def test_failed_read_preserves_all_picks_through_flush_and_restart(self):
        w, sid = self.pending()
        self.assertEqual(self.look(), (("codex", "gpt-top"), "high", "read", "read"))
        self.assertIn(sid, w.choice_writer.pending())
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look(), (("codex", "gpt-top"), "high", "read", "read"))
        self.chat("Continue")
        self.assertEqual(self.connections()[-1]["scope"], "read-only")
        self.assertEqual(self.turns()[-1]["name"], "codex")

    def test_failed_read_keeps_the_baseline_for_another_window(self):
        w, sid = self.pending()
        other = Archive(w.store.path, w.session.cwd)
        other.keep_choices(sid, {"effort": "low"}, {"effort"})
        w.choice_writer.repeat(sid)
        self.idle()
        saved = Archive.choices(w.session)
        self.assertEqual((saved["model"], saved["effort"], saved["access"]), (["codex", "gpt-top"], "low", "read"))
        self.assertFalse(w.choice_writer.pending())


class PreparingHelper(Chat):
    def stop_during_snapshot(self, main, cleanup_first):
        helper = "claude" if main == "codex" else "codex"
        self.state(**{main: {"handoffs": [{**CODE, "background": True}], "delay": 6}})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider=helper))
        entered, finished = Event(), Event()
        jobs, snapshot, run, finish = [], engine.handover.snapshot, Crew._run, Crew.finish

        def observe(crew, job):
            jobs.append(job)
            try:
                return run(crew, job)
            finally:
                finished.set()

        def during(*args, **kwargs):
            entered.set()
            (jobs[0].stop if cleanup_first else w.session.cancel).wait(60)
            return snapshot(*args, **kwargs)

        def cleanup(crew, *args, **kwargs):
            if entered.is_set() and not cleanup_first:
                finished.wait(60)
            return finish(crew, *args, **kwargs)

        before = len(self.turns(helper))
        with (patch.object(Crew, "_run", observe), patch.object(Crew, "finish", cleanup),
              patch.object(engine.handover, "snapshot", during)):
            self.send("Build it", provider=main)
            self.wait(lambda: w.accept and entered.is_set())
            QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
            self.idle()
        self.assertEqual(len(self.turns(helper)), before)
        self.state()
        self.send("What happened?", provider=main)
        self.idle()
        prompt = self.turns(main)[-1]["prompt"]
        self.assertEqual(prompt.count("this helper never started"), 1, prompt)
        self.assertIn("It changed no files.", prompt)
        self.assertNotIn("KeyboardInterrupt", prompt)
        self.assertNotIn("Do this part yourself", prompt)
        self.assertFalse(jobs[0].started)
        w.close()

    def test_stop_before_the_helper_receives_its_stop_signal(self):
        for main in ("codex", "claude", "agy"):
            with self.subTest(main=main):
                self.stop_during_snapshot(main, False)

    def test_stop_after_cleanup_starts_but_before_the_client_runs(self):
        self.stop_during_snapshot("codex", True)
