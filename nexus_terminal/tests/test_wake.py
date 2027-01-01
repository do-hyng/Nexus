"""A finished helper or a tool call beside the pipe ends the main agent's wait. Its own loop still does the work."""
from collections import deque
import queue
import threading
from types import SimpleNamespace as NS
from unittest import TestCase, mock

from nexus_terminal import bridge, crew, transport


class Wake(TestCase):
    def test_it_reads_like_a_quiet_moment_and_hides_no_event_and_no_end(self):
        pipe = transport.Pipe.__new__(transport.Pipe)
        pipe.lines, pipe.errors, pipe.closed = queue.Queue(), deque(), False
        pipe.proc = NS(poll=mock.Mock(return_value=None))
        pipe.lines.put(b'{"id": 1}')
        pipe.wake()
        pipe.lines.put(b'{"id": 2}')
        pipe.lines.put(None)
        self.assertEqual([pipe.receive(9) for _ in range(3)], [{"id": 1}, {}, {"id": 2}])
        pipe.proc.poll.assert_not_called()  # the quiet moment came without waiting for the time to run out
        with self.assertRaises(transport.Interrupted):
            pipe.receive(9)

    def crew(self, work):
        stage = NS(provider="claude", kind="code", write=True)
        made = crew.Crew(".", NS(links={}), lambda raw, clock, worker: ([(stage, {"task": "t", "files": ["a.py"]})], False),
                         work, lambda job: None)
        self.seen, self.got = [], []
        made.wake = lambda: self.seen.append([job.state for job in made.jobs.values()])
        made.call("delegate", {}, None, None, lambda ok, text: self.got.append((ok, text)), "call")
        return made, *made.jobs.values()

    def test_a_helper_wakes_the_loop_once_its_report_is_ready(self):
        for fails in (False, True):
            with self.subTest(fails=fails):
                go = threading.Event()

                def work(job):
                    go.wait(30)
                    if fails:
                        raise RuntimeError("lost")
                    job.finish(True, "REPORT")

                made, job = self.crew(work)
                self.assertEqual(self.seen, [])
                go.set()
                job.thread.join(30)
                self.assertEqual((self.seen, self.got), ([["done"]], []))  # the thread itself answers nothing
                made.tick(transport.Clock(60, lambda text: None, lambda close: []))
                (ok, text), = self.got
                self.assertEqual(ok, not fails)
                self.assertIn("RuntimeError" if fails else "REPORT", text)
                made.finish()

    def test_a_helper_that_was_stopped_with_its_turn_leaves_the_next_one_alone(self):
        made, job = self.crew(lambda job: job.stop.wait(30))
        made.finish()
        job.thread.join(30)
        self.assertEqual((job.state, self.seen), ("done", []))

    def test_a_tool_call_wakes_the_loop_after_it_was_queued(self):
        server = bridge.Bridge(({"name": "collect"},))
        self.addCleanup(server.close)
        server.wake = lambda: server.pump(lambda call: call.reply(True, "REPORT"), self.fail)
        with mock.patch.object(bridge, "LIMIT", .5):
            self.assertEqual(server.ask(bridge.Call("collect", {}, 1)), (True, "REPORT"))
