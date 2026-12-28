"""Version and launch checks without an account, a network or a model."""
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest import mock

from nexus_terminal import compatibility, providers
from nexus_terminal.tests.test_nexus_terminal import Base


class ClientChecks(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, self.env))

    def probe(self, name, **options):
        return providers.probe(name, str(self.project), **options)

    def blocked(self, status, *, model="", effort="", write=True, **options):
        stage = SimpleNamespace(provider=status.provider, model=model, effort=effort, write=write)
        return providers.compatibility_error(status, stage, **options)

    def test_parallel_chats_share_metadata_but_never_share_the_login_check(self):
        with mock.patch.object(providers.process, "capture", wraps=providers.process.capture) as run:
            with ThreadPoolExecutor(3) as pool:
                states = list(pool.map(self.probe, ["codex"] * 3))
            self.assertTrue(all(s.ready and s.compatibility == "checked" and s.version == "1.9.0" for s in states))
            calls = [c.args[0][-1] for c in run.call_args_list]
            self.assertEqual(calls.count("--version"), 1)
            self.assertEqual(calls.count("--help"), 1)
            self.assertEqual(calls.count("status"), 3)
        self.state(codex={"auth": "api"})
        self.assertFalse(self.probe("codex").ready)
        self.assertFalse(self.turns())

    def test_new_versions_are_checked_by_options_and_manual_refresh_bypasses_the_cache(self):
        (self.bin / "codex.version").write_text("99.10.4", encoding="utf-8")
        status = self.probe("codex")
        self.assertEqual((status.ready, status.compatibility, status.version), (True, "checked", "99.10.4"))
        self.state(codex={"omit": ["--forced-login-method"]})
        self.assertTrue(self.probe("codex").ready)
        status = self.probe("codex", refresh=True)
        self.assertEqual((status.ready, status.compatibility, status.missing),
                         (False, "incompatible", ("--forced-login-method",)))
        self.assertFalse(self.turns())

    def test_an_update_after_a_successful_check_invalidates_the_old_options(self):
        self.assertEqual(self.probe("claude").version, "1.9.0")
        self.state(claude={"omit": ["--permission-mode"]})
        self.assertEqual(providers.update("claude", str(self.project))[0], "updated")
        status = self.probe("claude")
        self.assertEqual(status.version, "1.10.0")
        self.assertEqual(status.compatibility, "incompatible")
        self.assertFalse(status.ready)
        self.assertFalse(self.turns())

    def test_only_the_affected_claude_launch_is_blocked(self):
        self.state(claude={"omit": ["--mcp-config", "--strict-mcp-config", "--effort"]})
        status = self.probe("claude")
        self.assertEqual((status.ready, status.compatibility), (True, "limited"))
        self.assertFalse(self.blocked(status, lead=True, interactive=True))
        self.assertTrue(self.blocked(status, lead=True, tools=True, interactive=True))
        self.assertTrue(self.blocked(status, lead=True, interactive=True, effort="high"))
        self.assertTrue(self.blocked(status, lead=False))

    def test_the_approval_channel_can_be_documented_under_the_host_option(self):
        flags = [f"  {flag}" for flag in compatibility.CLAUDE if flag != "--permission-prompts"]
        flags.extend(['  --append-system-prompt', '  --permission-prompts <target>  "host"',
                      '                    (use --permission-prompt-tool)'])
        login = (0, '{"loggedIn":true,"authMethod":"claude.ai"}')
        with mock.patch.object(providers.process, "capture",
                               side_effect=[login, (0, "2.1.358 (Claude Code)"), (0, "\n".join(flags))]):
            status = self.probe("claude")
        self.assertTrue(status.ready)
        self.assertFalse(self.blocked(status, interactive=True, lead=True))

    def test_antigravity_keeps_acp_and_plain_options_apart(self):
        self.state(agy={"omit": ["--sandbox", "--dangerously-skip-permissions", "--mode"]})
        status = self.probe("agy")
        self.assertEqual((status.ready, status.compatibility), (True, "limited"))
        self.assertFalse(self.blocked(status, interactive=True))
        self.assertFalse(self.blocked(status, interactive=True, write=False))
        self.assertFalse(self.blocked(status, write=False))
        self.assertTrue(self.blocked(status, interactive=True, native=True))
        self.assertTrue(self.blocked(status, interactive=True, full=True))
        self.assertTrue(self.blocked(status, full=True))
        self.assertTrue(self.blocked(status))

    def test_unknown_help_does_not_expose_output_or_grant_a_different_mode(self):
        capture = providers.process.capture

        def partial(argv, *args, **kwargs):
            if argv[-2:] == ["acp", "--help"]:
                return None, "secret --gemini-dir"
            if argv[-1] == "--version":
                return 1, "do not keep this text 1.2.3"
            return capture(argv, *args, **kwargs)

        with mock.patch.object(providers.process, "capture", partial):
            status = self.probe("agy")
        self.assertEqual((status.version, status.compatibility, status.unverified), ("", "unknown", ("acp",)))
        self.assertFalse(self.blocked(status, write=False))
        self.assertEqual(self.blocked(status, interactive=True), compatibility.UNKNOWN)
        self.assertNotIn("secret", repr(status))
        self.assertNotIn("do not keep", repr(status))
        self.assertFalse(self.turns())
        self.assertEqual(self.probe("agy", refresh=True).compatibility, "checked")

    def test_a_similarly_named_argument_or_a_reference_in_prose_is_not_an_option(self):
        with mock.patch.object(providers.process, "capture", side_effect=[
            (0, "Logged in using ChatGPT"), (0, "codex-cli 0.180.0"),
            (0, "Usage: codex app-server\n  --stdio\n  --forced-login-method-v2\n  See --forced-login-method")]):
            status = self.probe("codex")
        self.assertFalse(status.ready)
        self.assertEqual(status.missing, ("--forced-login-method",))

    def test_a_change_during_login_cannot_validate_a_new_executable(self):
        capture = providers.process.capture

        def change(argv, *args, **kwargs):
            result = capture(argv, *args, **kwargs)
            if argv[-1] == "status":
                with (self.bin / "codex.py").open("a", encoding="utf-8") as client:
                    client.write("\n# replacement\n")
            return result

        with mock.patch.object(providers.process, "capture", change):
            state = self.probe("codex")
        self.assertFalse(state.ready)
        self.assertEqual(state.detail, compatibility.CHANGED)
        self.assertTrue(self.probe("codex").ready)
        self.assertFalse(self.turns())
