"""Failed reads during a pending save and a stop while a helper prepares its shared context."""
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from nexus_desktop import engine
from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_shared_chat_ui
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_delivery import CODE, Chat
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.crew import Crew


class PendingChoices(ChoiceFixture):
    edit = test_shared_chat_ui.SharedChat.edit
    unread_pin = test_shared_chat_ui.SharedChat.unread_pin

    def setUp(self):
        super().setUp()
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))

    def test_unread_pin_waits_for_explicit_save_while_model_and_permission_are_stored(self):
        w, sid = self.unread_pin()
        with (patch.object(engine, "unseal", side_effect=ConfigError("unreadable")),
              patch.object(Archive, "keep_choices", side_effect=ConfigError("busy"))):
            self.edit(lambda d: d.apply.click())
        # The first partial write cannot discard an unreadable pin to save the other choices.
        with patch.object(engine, "unseal", side_effect=ConfigError("still unreadable")):
            w.choice_writer.repeat(sid)
            self.idle()
        self.assertTrue(Archive.choices(w.session)["room"]["enabled"])
        self.pick(("codex", "gpt-top"), "high", "read")
        w.choice_writer.repeat(sid)
        self.idle()
        saved = Archive.choices(w.session)
        self.assertEqual((saved["model"], saved["effort"], saved["access"]), (["codex", "gpt-top"], "high", "read"))
        self.assertTrue(saved["room"]["enabled"])
        self.assertIn(sid, w.choice_writer.pending())
        self.dialog.return_value = QMessageBox.StandardButton.No
        w.close()
        self.assertFalse(w.bus.closed)
        self.assertIn("공용 대화", self.dialog.call_args.args[2])
        self.idle()
        self.edit(lambda d: d.apply.click())
        self.assertFalse(w.choice_writer.pending())
        self.assertEqual(Archive.choices(w.session)["room"], {"enabled": False, "note": ""})

    def pending(self, *, sharing):
        def pin(dialog):
            dialog.share.click()
            dialog.note.setPlainText("Only this chat")
            dialog.apply.click()

        w = self.launch("codex", "claude")
        self.pick(("claude", "claude-opus-9-9"), "max", "auto")
        sid = self.chat("First")
        with patch.object(Archive, "keep_choices", side_effect=ConfigError("busy")):
            self.pick(("codex", "gpt-top"), "high", "read")
            if sharing:
                self.edit(pin)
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
        w, sid = self.pending(sharing=True)
        self.assertEqual(self.look(), (("codex", "gpt-top"), "high", "read", "read"))
        self.assertIn(sid, w.choice_writer.pending())
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look(), (("codex", "gpt-top"), "high", "read", "read"))
        self.assertEqual(self.win.session.room, {"enabled": True, "note": "Only this chat"})
        self.chat("Continue")
        self.assertEqual(self.connections()[-1]["scope"], "read-only")
        self.assertEqual(self.turns()[-1]["name"], "codex")

    def test_failed_read_without_room_keeps_the_baseline_for_another_window(self):
        w, sid = self.pending(sharing=False)
        other = Archive(w.store.path, w.session.cwd)
        other.keep_choices(sid, {"effort": "low"}, {"effort"})
        w.choice_writer.repeat(sid)
        self.idle()
        saved = Archive.choices(w.session)
        self.assertEqual((saved["model"], saved["effort"], saved["access"]), (["codex", "gpt-top"], "low", "read"))
        self.assertNotIn("room", saved)
        self.assertFalse(w.choice_writer.pending())


class PreparingHelper(Chat):
    def stop_during_snapshot(self, main, cleanup_first):
        helper = "claude" if main == "codex" else "codex"
        self.state(**{main: {"handoffs": [{**CODE, "background": True}], "delay": 6}})
        w = self.launch("codex", "claude", "agy")
        w.save(lambda d: team.set_helper(d, "code", provider=helper))
        w.session.room = {"enabled": True, "note": "Share this"}
        entered, finished = Event(), Event()
        jobs, snapshot, run, finish = [], engine.handover.snapshot, Crew._run, Crew.finish

        def observe(crew, job):
            jobs.append(job)
            try:
                return run(crew, job)
            finally:
                finished.set()

        def during(*args):
            entered.set()
            (jobs[0].stop if cleanup_first else w.session.cancel).wait(8)
            return snapshot(*args)

        def cleanup(crew, *args, **kwargs):
            if entered.is_set() and not cleanup_first:
                finished.wait(8)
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
