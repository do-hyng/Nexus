"""The settings a queued part sees at dispatch."""
from unittest.mock import patch

from nexus_desktop.engine import DesktopSession, edit_preferences
from nexus_desktop.locales import Strings
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import team
from nexus_terminal.config import ConfigStore


class Dispatch(DesktopFixture):
    def test_the_card_shows_which_files_go_with_the_same_task(self):
        for helper, language in (("codex", "en"), ("agy", "ko"), ("claude", "en")):
            with self.subTest(helper):
                parts = [{"role": "code", "task": "Update the default timeout", "files": files}
                         for files in (["staging.py"], ["one.py", "two.py", "three.py", "production.py"])]
                self.state(claude={"handoffs": parts})
                w = self.launch("claude", "codex", "agy")
                w.save(lambda d: edit_preferences(d, language=language))
                w.save(lambda d: team.set_helper(d, "code", provider=helper, policy="always"))
                w.session.access.select("manual", w.session.cwd)
                w.refresh_access()
                self.send("Adjust timeouts", provider="claude")
                cards = []
                for _ in parts:
                    card = self.inline(ToolPrompt)
                    card.more.click()
                    cards.append((card.summary.targets, card.details.toPlainText()))
                    card.yes.click()
                    self.wait(lambda: w.prompt is not card)
                self.idle()
                prompts = [row["prompt"] for row in self.turns(helper) if "[Your part]" in row["prompt"]]
                self.assertEqual(len(prompts), 2)
                label = Strings(language)("files")
                for part, (targets, detail), prompt in zip(parts, cards, prompts):
                    self.assertIn(part["files"][0], dict(targets)[label])
                    self.assertIn(label, detail)
                    for path in part["files"]:
                        self.assertIn(path, detail)
                        self.assertIn(path, prompt)
                w.close()

    def test_queued_writer_obeys_the_latest_helper_and_provider_settings(self):
        w = self.launch("claude", "codex")
        w.session.access.select("auto", w.session.cwd)
        w.refresh_access()
        parts = [{"role": "code", "files": [name], "task": "Finish " + name} for name in ("one.py", "two.py")]
        self.state(claude={"handoffs": [{"parts": parts}]})
        run = DesktopSession.run_helper

        def change(cfg):
            if case == "off":
                team.set_helper(cfg, "code", policy="off")
            elif case == "disabled":
                cfg["providers"]["codex"]["enabled"] = False
            elif case == "allowlist":
                cfg["providers"]["codex"]["allowed_models"] = []
            else:
                team.set_helper(cfg, "code", model="gpt-top")

        def start(session, job):
            if jobs and case == "during":
                snapshot = job.crew.snapshot

                def refresh(*args, **kwargs):
                    ConfigStore(self.config).update(change)
                    return snapshot(*args, **kwargs)

                job.crew.snapshot = refresh
            elif jobs:
                ConfigStore(self.config).update(change)  # another window, after selection
            jobs.append(job)
            return run(session, job)

        def reset(cfg):
            cfg["providers"]["codex"]["enabled"] = True
            cfg["providers"]["codex"].pop("allowed_models", None)
            team.set_helper(cfg, "code", provider="codex", policy="always", model=None)

        for case in ("off", "disabled", "allowlist", "fixed", "during"):
            with self.subTest(case), patch.object(DesktopSession, "run_helper", start):
                jobs = []
                w.session.pool.close()  # the client double makes its calls on the first message
                w.save(reset)
                before = len(self.turns("codex"))
                self.send("Use both helpers " + case, provider="claude")
                self.idle()
                first, second = jobs
                self.assertTrue(first.ok)
                self.assertFalse(second.started)
                self.assertFalse(second.ok)
                self.assertEqual(len(self.turns("codex")), before + 1)
                self.assertIn(team.instead(w.session.config(), "code"), second.text)
