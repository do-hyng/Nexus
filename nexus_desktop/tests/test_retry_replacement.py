"""An unsent replacement must not discard the retry that predates it."""
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture


class RetryReplacement(DesktopFixture):
    def test_cli_change_in_queue_keeps_the_full_retry_after_reopening(self):
        w = self.launch("codex", "claude")
        w.save(lambda d: edit_preferences(d, history=False))
        original = "a" * 1000 + "unique instruction" + "b" * 1000
        self.state(codex={"mode": "quota"})
        self.send(original, provider="codex", model="gpt-mid", effort="low")
        self.idle()
        self.assertTrue(w.session.retryable)
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        self.state()
        w = self.launch()
        w.restore(sid)
        self.idle()
        owner = object()
        self.assertTrue(w.writers.claim(owner, w.session.workdir))
        try:
            self.send("Replacement draft", provider="claude")
            self.wait(lambda: w.state == "queued")
            with (self.bin / "claude.py").open("a", encoding="utf-8") as script:
                script.write("\n# new CLI version\n")
        finally:
            w.writers.finish(owner)
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Replacement draft")
        self.assertTrue(w.session.retryable)
        w.close()
        self.wait(lambda: w.bus.closed)
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertEqual(w.session.pending[0].request, original)
        self.assertEqual(w.session.journal.rounds, 0)
        self.assertEqual(len(self.turns()), 1)

    def test_cancel_queue_then_change_provider_closes_the_old_turn_once(self):
        w = self.launch("codex", "claude")
        self.state(codex={"mode": "quota"})
        self.send("First", provider="codex", model="gpt-mid", effort="low")
        self.idle()
        self.state()
        owner = object()
        self.assertTrue(w.writers.claim(owner, w.session.workdir))
        try:
            self.send("Take over", provider="claude")
            self.wait(lambda: w.state == "queued")
            w.stop()
            self.idle()
            self.assertTrue(w.session.retryable)
            self.assertEqual(w.composer.editor.toPlainText(), "Take over")
        finally:
            w.writers.finish(owner)
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.send("Take over", provider="claude")
        self.idle()
        first, second = Archive.read(w.session)[0]
        self.assertTrue(first["stopped"])
        self.assertEqual((first["chat_model"], first["chat_effort"]), (["codex", "gpt-mid"], "low"))
        self.assertEqual(second["chat_model"], ["claude", None])
        self.assertEqual(len(self.turns()), 2)
        self.assertEqual(self.turns("claude")[0]["prompt"].count("First"), 1)
