"""A retry reuses the actual choice. A queued plan cannot migrate to another program."""
from unittest import mock

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import app, providers, team


class RetryIdentity(DesktopFixture):
    def failed(self, *, pinned=False):
        self.state(codex={"mode": "quota"})
        w = self.launch("codex", "claude")
        self.send("Original request", **({"provider": "codex", "model": "gpt-mid"} if pinned else {}))
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertEqual(len(self.turns("codex")), 1)
        self.state()
        return w

    def replace(self, old="gpt-mid", new="gpt-replacement"):
        script = self.bin / "codex.py"
        text = script.read_text(encoding="utf-8")
        self.assertIn(old, text)
        script.write_text(text.replace(old, new), encoding="utf-8")

    def retry(self, w):
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            w.prompt.yes.click()
        self.idle()

    def check_same(self):
        first, second = self.turns()
        for key in ("name", "model", "effort"):
            self.assertEqual(first.get(key), second.get(key), key)

    def test_automatic_retry_after_changing_both_service_and_permission_and_reopening(self):
        w = self.failed()
        sid = w.active_id
        w.save(lambda d: team.set_main(d, provider="claude", model=None, effort=None))
        w.close()
        w = self.launch()
        w.restore(sid)
        self.idle()
        w.session.access.select("read", w.session.cwd)
        w.refresh_access()
        self.retry(w)
        self.check_same()

    def test_automatic_retry_after_changing_default_model_and_effort(self):
        w = self.failed()
        w.save(lambda d: team.set_main(d, provider="codex", model="gpt-top", effort="high"))
        self.retry(w)
        self.check_same()

    def test_changed_catalog_can_still_run_the_original_model(self):
        w = self.failed()
        self.replace("Go-to model for everyday work.", "General purpose model.")
        self.retry(w)
        self.check_same()

    def test_disabling_the_original_service_cannot_redirect_a_retry(self):
        w = self.failed()
        w.save(lambda d: d["providers"]["codex"].update(enabled=False))
        self.retry(w)
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.session.retryable)
        self.assertEqual(w.session.pending[0].stages[0].provider, "codex")

    def test_an_effort_that_disappeared_cannot_be_lowered(self):
        w = self.failed()
        self.replace('("low", "medium", "high", "xhigh")', '("low", "high", "xhigh")')
        self.retry(w)
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.session.retryable)
        self.assertEqual(w.session.pending[0].stages[0].effort, "medium")

    def test_claude_automatic_keeps_the_client_alias_when_the_default_changes(self):
        w = self.launch("claude")
        self.state(claude={"mode": "quota"})
        self.send("Initial choice")
        self.idle()
        self.assertEqual(w.session.pending[0].stages[0].model, "sonnet")
        w.save(lambda d: team.set_main(d, provider="claude", model="opus", effort="high"))
        self.state()
        self.retry(w)
        first, second = self.turns("claude")
        for option in ("--model", "--effort"):
            self.assertEqual(first["args"][first["args"].index(option) + 1],
                             second["args"][second["args"].index(option) + 1])

    def test_cli_default_during_failed_login_remains_the_cli_default(self):
        w = self.launch("agy")
        self.state(agy={"auth": "none"})
        with mock.patch.object(w.session, "catalog", return_value=[]):
            self.send("With the client's default")
            self.idle()
        self.assertIsNone(w.session.pending[0].stages[0].model)
        self.assertFalse(self.turns())
        self.state()
        self.retry(w)
        sent, = self.turns("agy")
        self.assertEqual(sent["model"], "gemini-9-base")

    def test_automatic_antigravity_preserves_the_full_model_id_and_effort(self):
        w = self.launch("agy")
        self.state(agy={"mode": "quota"})
        self.send("Initial choice")
        self.idle()
        w.save(lambda d: team.set_main(d, provider="agy", model="gemini-9-pro", effort="high"))
        self.state()
        self.retry(w)
        self.check_same()

    def test_acp_quota_notice_is_not_an_answer_and_waits_for_explicit_retry(self):
        w = self.launch("agy")
        self.state(agy={"mode": "quota_notice"})
        self.send("Check the decision")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertFalse(w.session.capture)
        self.assertEqual(len(self.turns()), 1)
        self.state()
        self.retry(w)
        self.check_same()
        self.assertIn("Check the decision", self.turns()[1]["prompt"])
        self.assertFalse(w.session.pending)

    def test_a_limit_reached_during_the_work_of_antigravity_keeps_the_progress_and_the_retry(self):
        for follow in ("retry", "codex"):
            with self.subTest(follow):
                w = self.launch("agy", "codex")
                before = len(self.turns())
                self.state(agy={"mode": "quota_late", "update": "I start with app.py."})
                self.send("Change app.py and test it", provider="agy")
                self.idle()
                self.assertEqual(w.activity.phase.text().split(" ")[:2], ["작업", "중단"])
                self.assertIn("사용 한도에 도달했습니다", w.session.pending[0].stop_reason)
                self.assertTrue(w.session.retryable)
                self.assertFalse(w.session.capture)
                self.assertEqual(w.session.turn_files, ["app.py"])
                self.assertEqual([e[2] for e in w.session.chat_events if e[1] == "agy"], ["I start with app.py."])
                self.state()
                w.session.pool.close()  # the imitated client reads its state when it starts
                if follow == "retry":
                    self.retry(w)
                else:
                    self.send("Finish it", provider="codex")
                    self.idle()
                first, second = self.turns()[before:]
                self.assertNotIn("⚠ Individual quota", second["prompt"])  # no answer of the AI
                if follow == "retry":
                    self.assertEqual((second["name"], second["sid"], second["model"]), ("agy", first["sid"], first["model"]))
                    self.assertTrue(second["prompt"].startswith(app.CONTINUE))
                else:
                    self.assertIn("Status: Antigravity was cut off before the end (You’ve reached your usage limit", second["prompt"])
                    self.assertIn("I start with app.py.", second["prompt"])
                    self.assertIn("Changed files: app.py", second["prompt"])
                self.assertFalse(w.session.pending)
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_an_error_that_antigravity_reports_as_a_finished_turn_can_be_retried(self):
        broken = 'agent executor error: generating and executing: request failed: Post "https://example.invalid/v1": Bad Gateway'
        for mode, update in (("quota_notice", ""), ("quota_notice", "I start with app.py."), ("quota_late", "I start with app.py.")):
            for follow in ("retry", "codex"):
                with self.subTest(mode=mode, update=update, follow=follow):
                    self.state()
                    w = self.launch("agy", "codex")
                    self.send("Hello", provider="agy")
                    self.idle()
                    before = len(self.turns())
                    self.state(agy={"mode": mode, "update": update, "notice": broken})
                    w.session.pool.close()
                    self.send("Change app.py and test it", provider="agy")
                    self.idle()
                    self.assertEqual(w.activity.phase.text().split(" ")[:2], ["작업", "중단"])
                    self.assertIn("Bad Gateway", w.session.pending[0].stop_reason)
                    self.assertTrue(w.session.retryable)
                    self.assertFalse(w.session.capture)
                    self.assertEqual([e[2] for e in w.session.chat_events if e[1] == "agy"], [update] if update else [])
                    self.state()
                    w.session.pool.close()  # the imitated client reads its state when it starts
                    if follow == "retry":
                        self.retry(w)
                    else:
                        self.send("Finish it", provider="codex")
                        self.idle()
                    first, second = self.turns()[before:]
                    self.assertNotIn("⚠", second["prompt"])
                    self.assertIn("Change app.py and test it" if follow == "codex" or not update else app.CONTINUE, second["prompt"])
                    if follow == "retry":
                        self.assertEqual((second["name"], second["sid"], second["model"]), ("agy", first["sid"], first["model"]))
                    else:
                        self.assertIn("Status: Antigravity was cut off before the end", second["prompt"])
                    self.assertFalse(w.session.pending)
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def missing(self, pinned):
        w = self.failed(pinned=pinned)
        self.replace()
        w.refresh_provider("codex", True)
        self.idle()
        w.composer.editor.setPlainText("An unrelated draft")
        self.retry(w)
        self.assertEqual(len(self.turns()), 1)
        self.assertTrue(w.session.retryable)
        self.assertEqual(w.session.pending[0].stages[0].model, "gpt-mid")
        self.assertEqual(w.composer.editor.toPlainText(), "An unrelated draft")
        self.replace("gpt-replacement", "gpt-mid")
        self.retry(w)
        self.check_same()

    def test_pinned_model_disappears(self):
        self.missing(True)

    def test_automatic_model_disappears(self):
        self.missing(False)

    def test_permission_change_in_queue_cannot_replan_with_a_different_cli(self):
        w = self.launch("codex")
        owner = object()
        self.assertTrue(w.writers.claim(owner, w.session.workdir))
        try:
            self.send("Queued request")
            self.wait(lambda: w.state == "queued")
            self.replace()
            w.composer.access.pick("read")
            w.composer.access.activated.emit(w.composer.access.currentIndex())
        finally:
            w.writers.finish(owner)
        self.idle()
        self.assertFalse(self.turns())
        self.assertIsNone(w.session.pending)
        self.assertEqual(w.composer.editor.toPlainText(), "Queued request")

    def test_program_changed_during_login_check(self):
        w = self.launch("codex")
        probe = providers.probe

        def change(*args, **kwargs):
            self.replace()
            return probe(*args, **kwargs)

        with mock.patch.object(providers, "probe", side_effect=change) as observed:
            self.send("Already saved")
            self.idle()
            observed.assert_called_once()
        self.assertFalse(self.turns())
        self.assertTrue(w.session.retryable)
        self.assertEqual(w.session.pending[0].request, "Already saved")

    def test_same_launcher_reports_a_new_version_after_refresh_in_queue(self):
        w = self.launch("codex")
        owner = object()
        self.assertTrue(w.writers.claim(owner, w.session.workdir))
        try:
            self.send("Check what is behind the launcher")
            self.wait(lambda: w.state == "queued")
            (self.bin / "codex.version").write_text("1.10.0", encoding="utf-8")
            w.refresh_provider("codex", True)
            self.wait(lambda: not w.fetching)
        finally:
            w.writers.finish(owner)
        self.idle()
        self.assertFalse(self.turns())
        self.assertIsNone(w.session.pending)
        self.assertEqual(w.composer.editor.toPlainText(), "Check what is behind the launcher")
