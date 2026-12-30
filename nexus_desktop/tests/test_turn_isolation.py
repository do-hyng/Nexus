"""A delayed callback belongs to the attempt that produced it, even across a failed save."""
from __future__ import annotations

import threading
from unittest import mock

from nexus_desktop.engine import Archive, Capture
from nexus_desktop.tests.test_delivery import CODE, Chat
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal


class TurnIsolation(Chat):
    def test_a_queued_helper_update_cannot_reach_a_later_stopped_turn(self):
        """The same notification is valid after its crew closes, but stale after the next turn."""
        self.state(claude={"handoffs": [CODE], "text": "First answer"}, codex={"text": "Helper report"})
        w = self.launch("claude", "codex")
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="codex"))
        queued, send = [], w.session.send_event

        def delay(event, data):
            if event == "helper" and data["state"] == "done":
                queued.append((event, data))
            else:
                send(event, data)

        with mock.patch.object(w.session, "send_event", delay):
            self.send("Implement the parser", provider="claude")
            self.idle()
        self.assertEqual(len(queued), 1)
        self.assertTrue(queued[0][1]["answer"]["ok"])
        with mock.patch.object(w.chat, "show_helper", wraps=w.chat.show_helper) as shown:
            w.chat.handle(*queued[0])
            shown.assert_called_once()

        # Stop while the next request is being stored. It must never acquire a result or start a client.
        here, release, save = threading.Event(), threading.Event(), Journal.save
        self.addCleanup(release.set)

        def fail_ready(journal, state, *args, **kwargs):
            if state == "ready" and not here.is_set():
                here.set()
                release.wait(60)
                raise ConfigError("세션 저장소 오류(OperationalError)")
            return save(journal, state, *args, **kwargs)

        with mock.patch.object(Journal, "save", fail_ready):
            self.send("A separate task", provider="claude")
            self.wait(here.is_set)
            w.stop()
            release.set()
            self.idle()
        self.assertTrue(w.session.save_again())
        self.assertFalse(w.session.retryable)
        self.assertEqual(len(self.turns("claude")), 1)
        with mock.patch.object(w.chat, "show_helper") as shown:
            w.chat.handle(*queued.pop())
            shown.assert_not_called()
        first, stopped = Archive.read(w.session)[0]
        self.assertEqual([h["provider"] for h in first["helpers"]], ["codex"])
        self.assertTrue(stopped["by_user"])
        self.assertEqual(stopped["helpers"], [])
        self.assertEqual(stopped["answers"], [])

    def test_a_previous_result_cannot_finish_the_next_file_capture(self):
        """Both runs use the same service, model and stage index. Only their execution differs."""
        self.state(codex={"text": "First answer", "then": {"text": "Second answer"}})
        w = self.launch("codex")
        previous, captured = [], []
        notify, finish = w.session.notify, Capture.finish

        def record(tracker, answer):
            captured.append((answer["text"], answer["files"]))
            return finish(tracker, answer)

        def deliver(event, **data):
            if event == "result":
                data["result"].files.append("second.txt" if previous else "first.txt")
                if not previous:
                    previous.append(data)
            notify(event, **data)
            if event == "stage" and previous:
                notify("result", **previous[0])

        with mock.patch.object(w.session, "notify", deliver), mock.patch.object(Capture, "finish", record):
            for _ in range(2):
                self.send("Write a file", provider="codex")
                self.idle()
        self.assertEqual(len(self.turns("codex")), 2)
        self.assertEqual(captured, [("First answer", ["first.txt"]), ("Second answer", ["second.txt"])])
        turns = Archive.read(w.session)[0]
        self.assertEqual([[a["text"] for a in t["answers"]] for t in turns], [["First answer"], ["Second answer"]])

    def test_repeated_result_and_retrying_storage_do_not_repeat_the_answer(self):
        self.state(codex={"text": "Final answer"})
        w = self.launch("codex")
        notify, save = w.session.notify, Journal.save
        failures, results = [], []

        def deliver(event, **data):
            notify(event, **data)
            if event == "result":
                results.append(data["result"])
                notify(event, **data)

        def fail_end(journal, state, *args, **kwargs):
            if state == "done":
                failures.append(state)
                raise ConfigError("세션 저장소 오류(OperationalError)")
            return save(journal, state, *args, **kwargs)

        with mock.patch.object(w.session, "notify", deliver), mock.patch.object(Journal, "save", fail_end), \
                mock.patch("nexus_desktop.window.SAVE_AGAIN", 60_000):
            self.send("Finish once", provider="codex")
            self.idle()
            self.assertTrue(failures)
            self.assertTrue(w.session.unstored)
        self.assertTrue(w.session.save_again())
        self.assertTrue(w.session.save_again())
        self.assertEqual((len(self.turns("codex")), len(results)), (1, 1))
        turn, = Archive.read(w.session)[0]
        self.assertEqual([a["text"] for a in turn["answers"]], ["Final answer"])
