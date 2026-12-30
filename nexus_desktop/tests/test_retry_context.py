"""The original task and the work already done must survive a retry, also when it goes on in another client conversation."""
import json
from unittest.mock import patch

from nexus_desktop import engine
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_provider_events import read_file
from nexus_desktop.tests import test_retry_identity
from nexus_terminal import app, lead, planner, providers, team
from nexus_terminal.sessions import digest
from nexus_terminal.transport import Clock, Interrupted


class RetryContext(DesktopFixture):
    retry = test_retry_identity.RetryIdentity.retry

    def interrupted(self, name="codex", model=None, older=False):
        """``older``: up to 0.4.2 only shared chats gave a Codex conversation the search, and it takes no tools later."""
        w = self.launch(name)
        failure = {"mode": "quota", "update": "STEP-A-DONE password=Sample893"}
        if name == "codex":
            failure["events"] = [{"method": "item/completed", "params": {"item": {
                "type": "fileChange", "id": "edit1", "status": "completed", "changes": [{"path": "processed-A.txt"}]}}}]
        self.state(**{name: failure})
        offered = team.offered
        with patch.object(team, "offered", lambda tools: [t for t in offered(tools) if not older or t != team.RECALL]):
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
        for word in (app.CONTINUE, "TASK-ONE", "STEP-A-DONE password=Sample893"):
            self.assertEqual(prompt.count(word), 1, prompt)
        if name == "codex":
            self.assertIn("processed-A.txt", prompt)

    def check_same(self, w, name):
        """The client's own conversation goes on. It needs neither the request nor its own work again."""
        self.retry(w)
        first, second = self.turns(name)
        self.assertEqual(first["sid"], second["sid"])
        self.assertTrue(second["prompt"].endswith(app.CONTINUE), second["prompt"])
        for word in ("TASK-ONE", "STEP-A-DONE"):
            self.assertNotIn(word, second["prompt"])

    def test_an_older_chat_goes_on_after_a_restart(self):
        w = self.interrupted(older=True)
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w.bus.lane.shutdown(wait=True)
        w = self.launch()
        w.restore(sid)
        self.idle()
        self.check_same(w, "codex")

    def test_resume_rejected(self):
        w = self.interrupted()
        self.state(codex={"archived": True})
        self.check_fresh(w, "codex")

    def test_acp_permission(self):
        w = self.interrupted("agy")
        w.composer.access.pick("read")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.idle()
        self.check_same(w, "agy")

    def test_two_codex_conversations_of_an_older_shared_chat_become_one(self):
        """0.4.0 to 0.4.2 had a second one while the chat was shared. The one that was used last goes on, also after a stop."""
        for order in ((False, True), (True, False)):
            for stopped in (False, True):
                with self.subTest(order=order, stopped=stopped):
                    w = self.launch("codex")
                    w.new()
                    self.idle()
                    before = len(self.turns("codex"))

                    def key(provider):
                        return digest(json.dumps(["main", provider, *(["recall"] if second_one else [])]))

                    offered = team.offered
                    with patch.object(engine, "main_key", key), patch.object(lead, "key_for", key), \
                            patch.object(team, "offered", lambda tools: [t for t in offered(tools) if t != "recall"]):
                        for n, shared in enumerate(order):
                            second_one = shared
                            self.state(codex={"mode": "quota", "update": "HALF-DONE"} if n and stopped else {})
                            self.send(f"REQUEST-{n}")
                            self.idle()
                            w.session.pool.close()
                    first, second = self.turns("codex")[before:]
                    self.assertNotEqual(first["sid"], second["sid"])
                    self.assertEqual(len(w.session.journal.links), 2)
                    self.state()
                    sid = w.active_id
                    w.close()
                    self.wait(lambda: w.bus.closed)
                    w.bus.lane.shutdown(wait=True)
                    w = self.launch()
                    w.restore(sid)
                    self.idle()
                    if stopped:
                        self.retry(w)
                    self.send("LAST")
                    self.idle()
                    later = self.turns("codex")[before + 2:]
                    self.assertEqual({turn["sid"] for turn in later}, {second["sid"]})
                    self.assertEqual(len(w.session.journal.links), 1)
                    self.assertEqual(later[-1]["prompt"], "LAST")
                    self.assertFalse(any("REQUEST-" in turn["prompt"] for turn in later))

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
        self.state(codex={"archived": True})  # so a new one has to take over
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
