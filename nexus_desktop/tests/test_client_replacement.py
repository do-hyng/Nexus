"""Only a client checked for this run may receive its prompt. Use private copies of the offline CLI."""
from __future__ import annotations

import os
from unittest import mock

from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import compatibility


class ClientReplacement(DesktopFixture):
    def changed(self, name):
        """Model an in-place update without sleeping for the filesystem clock."""
        path = self.bin / f"{name}.py"
        old = path.stat()
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 5_000_000_000))

    def test_same_path_new_client_keeps_the_conversation(self):
        for name in ("codex", "claude", "agy"):
            with self.subTest(name):
                w = self.launch(name)
                self.send("First request", provider=name)
                self.idle()
                client = w.session.pool.hot[name]
                self.send("Second request", provider=name)
                self.idle()
                self.assertIs(w.session.pool.hot[name], client)
                self.changed(name)
                self.send("Third request", provider=name)
                self.idle()
                self.assertIsNot(w.session.pool.hot[name], client)
                self.assertIsNotNone(client.pipe.proc.poll())
                first, second, third = self.turns(name)
                self.assertEqual(len({first["sid"], second["sid"], third["sid"]}), 1)
                self.assertEqual(third["prompt"], "Third request")
                w.close()

    def test_an_update_does_not_interrupt_the_current_turn(self):
        self.state(codex={"mode": "await_addition"})
        w = self.launch("codex")
        self.send("First request")
        self.wait(lambda: w.accept and self.turns("codex"))
        client = w.session.pool.hot["codex"]
        self.changed("codex")
        self.send("Within this request")
        self.idle()
        self.assertIs(w.session.pool.hot["codex"], client)
        self.assertEqual([c["addition"] for c in self.calls("codex") if "addition" in c], ["Within this request"])
        self.state()
        self.send("Next request")
        self.idle()
        self.assertIsNot(w.session.pool.hot["codex"], client)
        self.assertEqual([c["connect"] for c in self.connections()], ["thread/start", "thread/resume"])
        self.assertEqual(len(self.turns("codex")), 2)

    def test_replacement_after_login_check_waits_for_an_explicit_retry(self):
        w = self.launch("claude")
        self.send("First request")
        self.idle()
        pool = w.session.pool
        run, results = pool.run, []

        def changed(*args, **kwargs):
            self.changed("claude")
            results.append(run(*args, **kwargs))
            return results[-1]

        with mock.patch.object(pool, "run", changed):
            self.send("Second request")
            self.idle()
        result, = results
        self.assertFalse(result.ok or result.started)
        self.assertEqual(result.kind, "session")
        self.assertNotIn("claude", pool.hot)
        self.assertEqual(len(self.turns("claude")), 1)
        self.assertTrue(w.session.retryable)
        w.chat.retry()
        self.idle()
        first, second = self.turns("claude")
        self.assertEqual(second["sid"], first["sid"])
        self.assertEqual(second["prompt"], "Second request")

    def test_a_replacement_missing_a_main_only_option_never_receives_the_prompt(self):
        w = self.launch("claude")
        self.send("First request")
        self.idle()
        self.state(claude={"omit": ["--append-system-prompt"]})
        self.changed("claude")
        self.send("Second request")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertNotIn("claude", w.session.pool.hot)
        self.assertEqual(len(self.turns("claude")), 1)
        self.assertIn(compatibility.MISSING, w.session.pending[0].stop_reason)
