"""Settings install an official client that is missing and update one that is there. No real installer ever runs here."""
import os
from pathlib import Path
from unittest.mock import patch

from nexus_desktop.engine import edit_preferences
from nexus_desktop.settings import Settings
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.visuals import Question
from nexus_terminal import providers
from nexus_terminal.config import PROVIDERS

SERVICES, UPDATES = 1, 3


class ClientInstall(DesktopFixture):
    def setUp(self):
        super().setUp()
        # Nothing of this PC may be found or started, wherever the test runs.
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.enterContext(patch.dict(os.environ, {"USERPROFILE": str(self.home), "LOCALAPPDATA": str(self.home / "Local"),
                                                  "PATH": str(self.tmp / "empty"), "OPENAI_API_KEY": "secret"}))
        self.ran = []
        self.leaves = ()  # the clients an installer leaves behind
        self.enterContext(patch.object(providers.process, "foreground", self.console))

    def console(self, argv, cwd, env):
        self.ran.append((argv, cwd, env))
        for name in self.leaves:
            os.environ[f"NEXUS_TERMINAL_{name.upper()}_EXE"] = str(self.bin / f"{name}.py")
        return 0 if self.leaves else 1

    def without(self, *names):
        for name in names:
            os.environ.pop(f"NEXUS_TERMINAL_{name.upper()}_EXE")

    def rows(self, pane, name):
        """(the button on the page of the services, the one beside the updates)"""
        return pane.services[name][4], pane.update_rows[name][1]

    def test_a_client_is_found_where_its_own_installer_puts_it(self):
        self.without(*PROVIDERS)
        for name in PROVIDERS:
            self.assertFalse(providers.installed(name))
            with self.assertRaises(providers.CliMissing):
                providers.command(name)
            own = Path(os.path.expandvars(providers.INSTALL[name][1]))
            self.assertTrue(own.is_relative_to(self.home))
            own.parent.mkdir(parents=True)
            own.write_bytes(b"MZ")
            self.assertTrue(providers.installed(name))
            self.assertEqual(providers.command(name), [str(own)])  # a window that was open during the installation has the old PATH
        found = self.tmp / "empty"
        found.mkdir()
        (found / "claude.exe").write_bytes(b"MZ")
        self.assertEqual(providers.command("claude"), [str(found / "claude.exe")])  # the user's own choice comes first

    def test_only_the_makers_command_runs_and_only_a_client_that_answers_counts(self):
        for name in PROVIDERS:
            with self.subTest(name=name):
                self.without(name)
                self.ran.clear()
                self.leaves = ()
                result = providers.install(name)
                self.assertEqual(result, ("failed", "설치가 끝나지 않았습니다 (종료 코드 1)"))
                (argv, cwd, env), = self.ran
                self.assertTrue(os.path.isabs(argv[0]) and argv[0].lower().endswith("windowspowershell\\v1.0\\powershell.exe"))
                self.assertEqual(argv[-2:], ["-Command", providers.INSTALL[name][0]])
                self.assertEqual(cwd, str(self.home))  # never in the project, which could bring programs of its own
                self.assertNotIn("OPENAI_API_KEY", env)
                self.assertTrue(providers.INSTALL[name][0].startswith("irm https://"))
                self.leaves = (name,)
                state, words = providers.install(name)
                self.assertEqual(state, "installed")
                self.assertRegex(words, r"설치했습니다 \(\d+\.\d+")
        with patch.object(providers.process, "foreground", side_effect=OSError("no shell")):
            self.without("codex")
            self.assertEqual(providers.install("codex"), ("failed", "no shell"))

    def test_missing_offers_to_install_and_there_offers_to_update(self):
        self.without("agy")
        w = self.launch("codex")
        words = {"ko": ("설치", "업데이트", "로그인"), "en": ("Install", "Update", "Log in")}
        for lang, (install, update, _) in words.items():
            w.save(lambda d: edit_preferences(d, language=lang))
            pane = Settings(w)
            self.addCleanup(pane.deleteLater)
            for name in PROVIDERS:
                pane.refresh(name)
                missing = name == "agy"
                login, button = self.rows(pane, name)
                with self.subTest(lang=lang, name=name):
                    self.assertEqual(button.text().strip(), install if missing else update)
                    self.assertTrue(button.isEnabled())
                    self.assertEqual(login.text().strip() == install, missing)
                    self.assertEqual(login.isEnabled(), missing or name == "codex")  # also for a service that is still off
        self.assertEqual(self.ran, [])

    def test_it_asks_first_shows_the_exact_command_and_tells_how_it_ended(self):
        for lang, page, leaves in (("ko", 0, ("agy",)), ("en", 1, ("agy",)), ("ko", 1, ())):
            with self.subTest(lang=lang, page=page, leaves=leaves):
                os.environ["NEXUS_TERMINAL_AGY_EXE"] = ""
                self.ran.clear()
                self.leaves = leaves
                w = self.launch("codex", language=lang)
                w.save(lambda d: edit_preferences(d, language=lang))
                pane = Settings(w)
                self.addCleanup(pane.deleteLater)
                pane.refresh("agy")
                control = self.rows(pane, "agy")[page]
                self.dialog.reset_mock()
                self.dialog.return_value = False
                control.click()
                self.assertEqual((self.ran, w.updating), ([], ""))
                self.assertEqual(self.dialog.call_args.kwargs["lines"], [providers.INSTALL["agy"][0]])
                self.assertEqual(self.dialog.call_args.kwargs["action"], "설치" if lang == "ko" else "Install")
                self.dialog.return_value = True
                with patch.object(Question, "tell") as told:
                    control.click()
                    self.assertEqual(w.updating, "agy")
                    self.assertFalse(any(b.isEnabled() for b in (*self.rows(pane, "agy"), *self.rows(pane, "codex"))))
                    w.update_provider("agy")  # a second click, or the other page
                    w.login("codex")
                    self.idle()
                self.assertEqual(len(self.ran), 1)
                self.assertEqual(w.updating, "")
                said = told.call_args.args[2]
                if leaves:
                    self.assertIn("설치했습니다" if lang == "ko" else "Installed", said)
                else:
                    self.assertIn("설치가 끝나지 않았습니다", said)
                pane.refresh("agy")
                again = "업데이트" if lang == "ko" else "Update"
                self.assertEqual(self.rows(pane, "agy")[1].text().strip() == again, bool(leaves))
                self.assertTrue(self.rows(pane, "agy")[1].isEnabled())
                w.close()

    def test_an_update_names_the_version_in_use_and_never_installs(self):
        w = self.launch("codex")
        with patch.object(providers, "update", return_value=("current", "이미 최신입니다 (1.0)")) as updated, \
                patch.object(providers, "install") as installed, patch.object(Question, "tell"):
            w.update_provider("codex")
            self.idle()
        self.assertIn(w.states["codex"].version, self.dialog.call_args.args[3])
        self.assertNotIn("lines", self.dialog.call_args.kwargs)
        self.assertEqual((updated.call_count, installed.call_count, self.ran), (1, 0, []))

    def test_nothing_is_installed_while_an_ai_works(self):
        self.without("agy")
        self.state(codex={"text": "a", "delay": 30})
        w = self.launch("codex")
        self.send("Work")
        self.wait(lambda: w.accept and self.turns("codex"))
        self.dialog.reset_mock()
        w.update_provider("agy")
        self.assertFalse(self.dialog.called or self.ran or w.updating)
