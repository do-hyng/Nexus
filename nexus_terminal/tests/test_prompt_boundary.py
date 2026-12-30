"""An Antigravity client can keep its connection across several distinct prompts."""
from contextlib import ExitStack
import json
from threading import Event, Thread
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_terminal import bridge


class PromptBoundary(TestCase):
    def setUp(self):
        self.server = bridge.Bridge(tuple({"name": name} for name in ("delegate", "collect", "recall")))
        self.addCleanup(self.server.close)
        entry = self.server.entry()
        self.headers = {"Host": self.server.address, "Authorization": entry["headers"][0]["value"]}

    def queue(self, name):
        call = bridge.Call(name, {}, name)
        queued = Event()
        add = self.server.calls.put

        def put(item):
            add(item)
            queued.set()

        proxy = Mock(wraps=self.server.calls)
        proxy.put = put
        with patch.object(self.server, "calls", proxy):
            sender = Thread(target=self.server.ask, args=(call,), daemon=True)
            sender.start()
            self.assertTrue(queued.wait(16))
        return call

    def test_end_turn_rejects_only_unclaimed_work_and_reuse_starts_clean(self):
        with self.server.prompt("same-session"):
            claimed = self.queue("collect")
            self.server.pump(lambda c: None, self.fail)
            self.assertTrue(claimed.taken)
            # These arrived after the last pump, just as session/prompt returned.
            late = [self.queue(name) for name in ("delegate", "collect", "recall")]
        self.assertFalse(claimed.done.is_set())
        self.assertTrue(claimed.reply(True, "Completed report"))
        with self.server.prompt("same-session"):
            current = self.queue("delegate")
            seen = []
            self.server.pump(seen.append, self.fail)
            self.assertEqual(seen, [current])
            self.assertTrue(current.reply(True, "Accepted"))
        for call in late:
            self.assertFalse(call.answer[0])
            self.assertFalse(call.taken)

    def test_idle_is_closed_even_when_a_request_body_finishes_in_a_later_prompt(self):
        with patch.object(bridge, "LIMIT", 0):
            for name in ("delegate", "collect", "recall"):
                self.assertFalse(self.server.ask(bridge.Call(name, {}, 1))[0])
            self.assertTrue(self.server.calls.empty())
        packet = json.dumps({"id": 7, "method": "tools/call", "params": {"name": "delegate"}}).encode()
        http = Mock(path="/mcp", headers={**self.headers, "Content-Length": str(len(packet))})
        with ExitStack() as prompts, patch.object(bridge, "LIMIT", 0):
            prompts.enter_context(self.server.prompt("same-session"))

            def finish(size):
                prompts.close()
                prompts.enter_context(self.server.prompt("same-session"))
                return packet

            http.rfile.read.side_effect = finish
            self.server.receive(http)
        self.assertTrue(http.answer.call_args.args[1]["result"]["isError"])
        self.assertTrue(self.server.calls.empty())
