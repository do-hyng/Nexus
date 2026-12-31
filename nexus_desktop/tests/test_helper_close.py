"""A client that takes longer than the app to close cannot leave a helper running in the record."""
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from nexus_desktop.tests.test_delivery import CODE
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_stopped_helpers import MAINS, STOPPED, UNSTARTED
from nexus_terminal import outbox, team
from nexus_terminal.crew import Crew, Job
from nexus_terminal.sessions import unseal
from nexus_terminal.transport import Pipe


class StopCopy(unittest.TestCase):
    def test_an_answer_wins_over_a_stop_and_the_live_jobs_do_not_change(self):
        crew = Crew(".", None, None, None, None)
        stage = SimpleNamespace(provider="claude", write=True)
        crew.jobs = {key: Job(stage, {}, id=key) for key in ("ready", "sent", "waiting")}
        ready = crew.jobs["ready"]
        ready.state = "running"
        ready.finish(True, "The parser is ready.")  # the thread has not marked it done yet
        crew.jobs["sent"].delivered = True
        copy = []
        crew.note_stop(copy)
        crew.note_stop(copy)
        self.assertEqual([row["id"] for row in copy], ["ready", "waiting" + outbox.HALTED])
        self.assertIn(ready.text, copy[0]["text"])
        self.assertIn(UNSTARTED, copy[1]["text"])
        self.assertFalse(crew.owed)
        self.assertFalse(crew.jobs["waiting"].halted)
        self.assertEqual(ready.state, "running")
        self.assertTrue(ready.ok)


class HelperClose(DesktopFixture):
    def test_the_first_save_already_reports_the_stop_and_the_final_save_does_not_repeat_it(self):
        for main in MAINS:
            with self.subTest(main=main):
                helper = "claude" if main == "codex" else "codex"
                before = len(self.calls(helper))
                self.state(**{main: {"handoffs": [CODE]}, helper: {"mode": "await_interrupt"}})
                w = self.launch(main, helper)
                w.save(lambda cfg: team.set_main(cfg, provider=main))
                w.save(lambda cfg: team.set_helper(cfg, "code", provider=helper))
                self.send("Make a page.")
                self.wait(lambda: any(c.get("waiting_for_stop") for c in self.calls(helper)[before:]))
                journal, crew = w.session.journal, w.session.crew
                waiting, release = threading.Event(), threading.Event()
                interrupt = Pipe.interrupt

                def slow(*args):
                    waiting.set()
                    release.wait(30)
                    return interrupt(*args)

                def reports():
                    with journal.connect() as db:
                        row = db.execute("SELECT data FROM sessions WHERE id=?", (journal.sid,)).fetchone()
                    record = unseal(row[0])
                    self.assertIsNone(record["job"])
                    return [item for item in record.get("unread", []) if item["kind"] == outbox.REPORT]

                with patch.object(Pipe, "interrupt", slow):
                    try:
                        w.close()
                        self.wait(lambda: waiting.is_set() and w.session._stop_saved)
                        first = reports()  # the only record left if the process ends right now
                        self.assertFalse(crew.owed)
                    finally:
                        release.set()
                    self.wait(lambda: w.bus.closed)
                    w.chat.lane.shutdown(wait=True)
                self.assertEqual(len(first), 1)
                self.assertTrue(outbox.halted(first[0]))
                self.assertIn(STOPPED, first[0]["text"])
                self.assertEqual(reports(), first)
