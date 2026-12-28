"""The original task and the work already done must survive a change of native session."""
from unittest.mock import patch

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_provider_events import read_file
from nexus_desktop.tests import test_retry_identity
from nexus_terminal import app, planner, providers
from nexus_terminal.transport import Clock, Interrupted


class RetryContext(DesktopFixture):
    retry = test_retry_identity.RetryIdentity.retry

    def interrupted(self, name="codex", shared=False, model=None):
        w = self.launch(name)
        w.session.room = {"enabled": shared, "note": ""}
        failure = {"mode": "quota", "update": "STEP-A-DONE"}
        if name == "codex":
            failure["events"] = [{"method": "item/completed", "params": {"item": {
                "type": "fileChange", "id": "edit1", "status": "completed", "changes": [{"path": "processed-A.txt"}]}}}]
        self.state(**{name: failure})
        self.send("TASK-ONE then TASK-TWO", provider=name, model=model)
        self.idle()
        self.assertTrue(w.session.retryable)
        self.state()
        return w

    def check_fresh(self, w, name):
        self.retry(w)
        first, second = self.turns(name)
        self.assertNotEqual(first["sid"], second["sid"])
        prompt = second["prompt"]
        for word in (app.CONTINUE, "TASK-ONE", "STEP-A-DONE"):
            self.assertEqual(prompt.count(word), 1, prompt)
        if name == "codex":
            self.assertIn("processed-A.txt", prompt)

    def test_enable_shared_after_restart(self):
        w = self.interrupted()
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w.bus.lane.shutdown(wait=True)
        w = self.launch()
        w.restore(sid)
        self.idle()
        w.session.room["enabled"] = True
        self.check_fresh(w, "codex")

    def test_disable_shared(self):
        w = self.interrupted(shared=True)
        w.session.room["enabled"] = False
        self.check_fresh(w, "codex")

    def test_resume_rejected(self):
        w = self.interrupted()
        self.state(codex={"archived": True})
        self.check_fresh(w, "codex")

    def test_acp_enable_shared(self):
        w = self.interrupted("agy")
        w.session.room["enabled"] = True
        self.check_fresh(w, "agy")

    def test_acp_disable_shared(self):
        w = self.interrupted("agy", True)
        w.session.room["enabled"] = False
        self.check_fresh(w, "agy")

    def test_acp_permission(self):
        w = self.interrupted("agy")
        w.composer.access.pick("read")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.idle()
        self.check_fresh(w, "agy")

    def test_round_trip_after_success_catches_up_the_interrupted_session(self):
        w = self.interrupted()
        w.session.room["enabled"] = True
        self.state(codex={"text": "STEP-B-FINISHED"})
        self.retry(w)
        w.session.room["enabled"] = False
        self.send("What did you finish?")
        self.idle()
        first, second, last = self.turns("codex")
        self.assertNotEqual(first["sid"], second["sid"])
        self.assertEqual(first["sid"], last["sid"])
        self.assertEqual(last["prompt"].count("STEP-B-FINISHED"), 1, last["prompt"])

    def test_round_trip_preserves_intervening_work(self):
        w = self.interrupted()
        w.session.room["enabled"] = True
        self.state(codex={"mode": "quota", "update": "STEP-B-DONE"})
        self.retry(w)
        self.assertTrue(w.session.retryable)
        self.state()
        w.session.room["enabled"] = False
        self.retry(w)
        first, _, last = self.turns("codex")
        self.assertEqual(first["sid"], last["sid"])
        self.assertNotIn("TASK-ONE", last["prompt"])
        self.assertEqual(last["prompt"].count("STEP-B-DONE"), 1)

    def test_returning_session_needs_even_a_correction_seen_by_the_other_session(self):
        w = self.interrupted()
        w.session.room["enabled"] = True
        plan = w.session.pending[0]
        planner.add_requests(plan, 0, ["Use orange instead"], turn=1)
        self.state(codex={"mode": "quota", "update": "STEP-B-DONE"})
        self.retry(w)
        self.state()
        w.session.room["enabled"] = False
        self.retry(w)
        _, second, last = self.turns("codex")
        self.assertEqual(second["prompt"].count("Use orange instead"), 1)
        self.assertEqual(last["prompt"].count("Use orange instead"), 1)
        self.assertNotIn("TASK-ONE", last["prompt"])

    def test_successful_command_without_prose_before_timeout(self):
        w = self.launch("codex")
        self.state(codex={"mode": "hang", "events": read_file("private-output", code=0)})
        receive = Clock.receive
        completed = False

        def timeout(clock, pipe):
            nonlocal completed
            if completed:
                raise Interrupted("timeout")
            event = receive(clock, pipe)
            if isinstance(event, dict) and event.get("method") == "item/completed":
                completed = event["params"]["item"]["type"] == "commandExecution"
            return event

        with patch.object(Clock, "receive", timeout):
            self.send("Run step A and then step B")
            self.idle()
        self.assertTrue(completed and w.session.retryable)
        self.state()
        w.session.room["enabled"] = True
        self.retry(w)
        prompt = self.turns("codex")[-1]["prompt"]
        self.assertIn(app.CONTINUE, prompt)
        self.assertIn("Successful commands recorded: 1", prompt)
        self.assertNotIn("private-output", prompt)
        self.assertNotIn("sample.txt", prompt)

    def test_transient_discovery_failure_does_not_change_the_model(self):
        w = self.interrupted()
        catalog = w.session.catalog("codex")
        with patch.object(w.session, "catalog", side_effect=[[], catalog]) as lookup:
            self.retry(w)
        self.assertEqual(lookup.call_count, 2)
        first, second = self.turns("codex")
        self.assertEqual(first["model"], second["model"])
        self.assertEqual(second["prompt"], app.CONTINUE)

    def test_repeated_discovery_failure_is_distinct_from_model_removed(self):
        w = self.interrupted("agy")
        with patch.object(w.session, "catalog", return_value=[]) as lookup:
            self.retry(w)
        self.assertEqual(lookup.call_count, 2)
        self.assertTrue(w.session.retryable)
        self.assertEqual(len(self.turns("agy")), 1)
        self.assertIn("모델 목록을 읽지 못했습니다", w.notice_label.text())

    def test_an_alias_cannot_replace_a_pinned_version_during_discovery(self):
        w = self.interrupted("claude", model="claude-opus-9-9")
        catalog = w.session.catalog("claude")
        with patch.object(w.session, "catalog", side_effect=[providers.claude_aliases(), catalog]) as lookup:
            self.retry(w)
        self.assertEqual(lookup.call_count, 2)
        first, second = self.turns("claude")
        for turn in (first, second):
            self.assertIn("claude-opus-9-9", turn["args"])
