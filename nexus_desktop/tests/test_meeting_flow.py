"""Offline meeting recovery through the chat controls and the three CLI doubles."""
from unittest.mock import patch

from nexus_desktop import meeting
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import team
from nexus_terminal.config import PROVIDERS


class MeetingFlow(DesktopFixture):
    def replies(self, **change):
        self.state(**{name: {"text": f"answer-{name}\nREPLY: none", **change.get(name, {})}
                      for name in PROVIDERS})

    def start(self, **change):
        self.replies(**change)
        w = self.launch(*PROVIDERS)
        w.save(lambda cfg: team.set_meeting(cfg, lead="claude"))
        w.composer.access.pick("read")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        w.composer.provider.select_choice(team.MEETING)
        return w

    def retry(self):
        w = self.win
        self.assertTrue(w.resume.isVisible() and w.resume.isEnabled())
        w.resume.click()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            w.prompt.yes.click()
        self.idle()

    def test_missing_service_and_lost_login_do_not_send_the_request_to_anyone(self):
        w = self.start()
        w.save(lambda cfg: cfg["providers"]["agy"].update(enabled=False))
        self.send("Check this problem")
        self.idle()
        self.assertEqual(w.composer.editor.toPlainText(), "Check this problem")
        self.assertTrue(w.notice.isVisible())
        self.assertFalse(w.active_id or self.turns())
        # The last login can also disappear after a successful settings check.
        w.save(lambda cfg: cfg["providers"]["agy"].update(enabled=True))
        self.idle()
        self.replies(agy={"auth": "none"})
        w.composer.send.click()
        self.idle()
        self.assertFalse(self.turns())
        self.assertTrue(w.session.retryable)
        self.assertIn("Antigravity", w.session.pending[0].stop_reason)
        self.assertEqual(w.session.journal.rounds, 0)

    def test_retry_after_restart_keeps_completed_proposals_and_original_lead(self):
        w = self.start(agy={"mode": "quota"})
        self.send("Find the cause")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertEqual(len(self.turns()), 3)
        self.assertEqual(set(w.session.pending[0].meeting["rounds"]["proposal"]), {"codex", "claude"})
        sid = w.active_id
        w.save(lambda cfg: team.set_meeting(cfg, lead="codex"))
        w.close()
        self.wait(lambda: w.bus.closed)
        self.replies()
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.assertEqual(w.composer.provider.choice(), team.MEETING)
        self.assertEqual(len(self.turns()), 3)  # reopening is never a retry
        # Even the peer whose proposal is complete still needs its original model for review.
        model = w.session.pending[0].meeting["members"]["codex"]["model"]
        other = "gpt-top" if model != "gpt-top" else "gpt-mini"
        w.save(lambda d: d["providers"]["codex"].update(allowed_models=[other]))
        self.retry()
        self.assertTrue(w.session.retryable)
        self.assertEqual(len(self.turns()), 3)
        self.assertEqual(w.session.pending[0].meeting["members"]["codex"]["model"], model)
        w.save(lambda d: d["providers"]["codex"].pop("allowed_models"))
        self.retry()
        self.assertFalse(w.session.pending, w.notice_label.text())
        calls = self.turns()
        for name in PROVIDERS:
            proposals = [t for t in self.turns(name) if "[Nexus meeting · proposal]" in t["prompt"]]
            self.assertEqual(len(proposals), 2 if name == "agy" else 1, name)
            self.assertEqual(sum("[Nexus meeting · review]" in t["prompt"] for t in self.turns(name)), 1)
        self.assertEqual(calls[-1]["name"], "claude")
        self.assertIn("[Nexus meeting · final]", calls[-1]["prompt"])
        self.assertEqual(w.composer.provider.service(), "codex")
        self.assertEqual(w.session.journal.rounds, 1)

    def test_history_off_does_not_save_peer_replies_or_reuse_them_on_retry(self):
        w = self.start(agy={"mode": "quota"})
        w.save(lambda cfg: edit_preferences(cfg, history=False))
        self.send("Compare approaches")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertNotIn("rounds", w.session.pending[0].meeting)
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertNotIn("rounds", w.session.pending[0].meeting)
        self.assertFalse(Archive.attempt(w.session))
        spent = w.session.pending[0].spent
        self.assertCountEqual([item["provider"] for item in spent], PROVIDERS)
        self.assertTrue(all(set(item) == {"provider", "role", "model", "usage"} for item in spent))
        self.assertEqual(len(self.turns()), 3)
        self.replies(codex={"text": "revised-codex\nREPLY: none"})
        self.retry()
        self.assertFalse(w.session.pending)
        for name in PROVIDERS:
            self.assertEqual(sum("[Nexus meeting · proposal]" in t["prompt"] for t in self.turns(name)), 2)
        final = self.turns()[-1]["prompt"]
        self.assertIn("revised-codex", final)
        self.assertNotIn("answer-codex", final)
        self.assertEqual(w.session.helper_usage[:3], spent)
        self.assertEqual(len(w.session.helper_usage), 9)

    def test_switch_during_discussion_keeps_next_request_out_of_the_meeting(self):
        w = self.start(agy={"wait_for_release": True})
        picker = w.composer.provider
        picker.select_choice((None, None))
        self.send("First question")
        self.idle()
        sid = w.active_id
        picker.select_choice(team.MEETING)
        self.send("Discuss that answer")
        try:
            self.wait(lambda: self.turns("agy"))
            self.assertEqual(w.state, "running")
            picker.select_choice(("codex", "gpt-top"))
            self.send("Separate follow-up")
            self.assertTrue(w.chat.messages.waiting)
        finally:
            (self.bin / "release").touch()
        self.idle()
        self.assertEqual(w.active_id, sid)
        turns = Archive.read(w.session)[0]
        self.assertEqual([t["request"] for t in turns], ["First question", "Discuss that answer", "Separate follow-up"])
        self.assertEqual([t["chat_model"] for t in turns], [[None, None], list(team.MEETING), ["codex", "gpt-top"]])
        self.assertEqual([t["answers"][-1]["provider"] for t in turns], ["codex", "claude", "codex"])
        self.assertEqual([len(t["helpers"]) for t in turns], [0, 6, 0])
        calls = self.turns()
        self.assertIn("[Nexus meeting · final]", calls[-2]["prompt"])
        self.assertTrue(all("Separate follow-up" not in c["prompt"] for c in calls[:-1]))
        self.assertIn("Separate follow-up", calls[-1]["prompt"])
        self.assertNotIn("[Nexus meeting · final]", calls[-1]["prompt"])

    def test_stop_interrupts_every_participant_without_starting_the_lead_or_replaying_on_reopen(self):
        # The read-only Antigravity stream ends by closing its process. The other
        # two protocols also acknowledge an explicit interrupt message.
        w = self.start(codex={"mode": "await_interrupt"}, claude={"mode": "await_interrupt"}, agy={"delay": 40})
        self.send("Discuss this")
        self.wait(lambda: self.turns("agy") and sum(bool(t.get("waiting_for_stop")) for t in self.calls()) == 2)
        self.assertEqual(w.composer.send.property("symbol"), "stop")
        w.composer.send.click()
        self.idle()
        self.assertEqual({t["cancelled"] for t in self.calls() if "cancelled" in t}, {"codex", "claude"})
        self.assertFalse(w.chat.helpers or w.activity.live)
        self.assertTrue(all("[Nexus meeting · proposal]" in t["prompt"] for t in self.turns()))
        self.assertFalse(w.session.pending or w.resume.isVisible())
        turn, = Archive.read(w.session)[0]
        self.assertTrue(turn["stopped"] and turn["by_user"])
        stopped = {row["provider"] for _, kind, row in turn["events"] if kind == "helper" and row["state"] == "stopped"}
        self.assertEqual(stopped, set(PROVIDERS))
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertFalse(w.session.pending or w.resume.isVisible())
        self.assertEqual(len(self.turns()), 3)

    def test_stop_during_verification_keeps_the_completed_edit_and_cannot_retry_it(self):
        w = self.start()
        w.composer.access.pick("auto")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        verify = meeting.Conference.verify

        def slow_reviewers(conference, result):
            # Each verification starts a fresh read-only client. Make just those
            # two processes wait, after the lead has reported its edit.
            self.replies(codex={"mode": "await_interrupt"}, agy={"delay": 40})
            return verify(conference, result)

        with patch.object(meeting.Conference, "verify", slow_reviewers):
            self.send("Make the change")
            self.wait(lambda: any(t.get("waiting_for_stop") for t in self.calls("codex"))
                      and any("[Nexus meeting · verify]" in t["prompt"] for t in self.turns("agy")))
            self.assertEqual(w.state, "running")
            w.stop()
            self.idle()
        self.assertTrue(any(t.get("cancelled") == "codex" for t in self.calls("codex")))
        self.assertFalse(w.session.pending or w.resume.isVisible() or w.chat.helpers)
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertFalse(w.session.pending or w.resume.isVisible())
        turn, = Archive.read(w.session)[0]
        self.assertFalse(turn["stopped"])
        self.assertEqual(turn["answers"][-1]["provider"], "claude")
        self.assertIn("app.py", turn["answers"][-1]["files"])
        self.assertIn(meeting.INCOMPLETE, [data for _, kind, data in turn["events"] if kind == "verification"])
        self.assertEqual(sum("[Nexus meeting · final]" in t["prompt"] for t in self.turns()), 1)
