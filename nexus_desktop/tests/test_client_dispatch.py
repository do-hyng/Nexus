"""An updated launcher or client cannot inherit a prepared job from another version."""
from unittest import mock

from nexus_desktop.engine import DesktopSession
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import providers, team


class ClientAtDispatch(DesktopFixture):
    def test_refresh_of_client_behind_the_same_launcher_restarts_only_the_process(self):
        version = self.bin / "codex.version"
        version.write_text("1.9.0", encoding="utf-8")
        w = self.launch("codex")
        self.send("Initial request")
        self.idle()
        w.refresh_provider("codex", True)
        self.idle()
        self.send("Same version")
        self.idle()
        version.write_text("1.10.0", encoding="utf-8")
        w.refresh_provider("codex", True)
        self.idle()
        self.assertEqual(w.states["codex"].version, "1.10.0")
        self.send("Updated version")
        self.idle()
        first, same, updated = self.turns("codex")
        self.assertEqual(first["pid"], same["pid"])
        self.assertEqual(first["sid"], updated["sid"])
        self.assertNotEqual(first["pid"], updated["pid"])
        self.assertEqual(updated["prompt"], "Updated version")

    def test_a_queued_helper_never_sends_an_old_model_to_the_new_client(self):
        parts = [{"role": "code", "files": [name], "task": "Finish " + name} for name in ("one.py", "two.py")]
        self.state(claude={"handoffs": [{"parts": parts}]})
        w = self.launch("claude", "codex")
        w.save(lambda cfg: team.set_helper(cfg, "code", provider="codex", policy="always"))
        w.session.access.select("auto", w.session.cwd)
        w.refresh_access()
        jobs = []
        original = DesktopSession.run_helper

        def start(session, job):
            # Both stages are prepared together. Only the first has had a turn on the seat.
            if jobs:
                script = self.bin / "codex.py"
                text = script.read_text(encoding="utf-8")
                script.write_text(text.replace("gpt-mid", "gpt-replacement"), encoding="utf-8")
            jobs.append(job)
            return original(session, job)

        with mock.patch.object(DesktopSession, "run_helper", start):
            self.send("Use both helpers", provider="claude")
            self.idle()
        first, waiting = jobs
        self.assertTrue(first.ok)
        self.assertEqual([j.stage.model for j in jobs], ["gpt-mid", "gpt-mid"])
        self.assertEqual(len(self.turns("codex")), 1)
        self.assertFalse(waiting.started)
        self.assertFalse(waiting.ok)
        self.assertIn("CLI", waiting.text)
        self.assertIn("ask", waiting.text)

    def test_version_refresh_after_probe_cannot_launch_the_old_plan(self):
        w = self.launch("codex")
        self.send("First")
        self.idle()
        pool = w.session.pool
        run = pool.run
        fresh = []

        def refreshed(*args, **kwargs):
            (self.bin / "codex.version").write_text("1.10.0", encoding="utf-8")
            fresh.append(providers.probe("codex", w.session.cwd, refresh=True).version)
            return run(*args, **kwargs)

        with mock.patch.object(pool, "run", refreshed):
            self.send("Second")
            self.idle()
        self.assertEqual(fresh, ["1.10.0"])
        self.assertEqual(len(self.turns("codex")), 1)
        self.assertTrue(w.session.retryable)
        self.assertNotIn("codex", pool.hot)
        w.chat.retry()
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            w.prompt.yes.click()
        self.idle()
        self.assertEqual(len(self.turns("codex")), 2)
        self.assertEqual(w.session.pool.hot["codex"].client_version, "1.10.0")
