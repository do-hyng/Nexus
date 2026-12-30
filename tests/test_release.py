from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import check_repository  # noqa: E402
import publish  # noqa: E402
import run_tests  # noqa: E402
from nexus_terminal import team  # noqa: E402
from pre_push_check import scan_text  # noqa: E402
from verify_release import verify  # noqa: E402


class Policies(unittest.TestCase):
    def test_both_languages_document_the_title_tags_for_each_client(self):
        guide = (ROOT / "docs/ARCHITECTURE.md").read_text(encoding="utf8")
        english, korean = guide.split("## 한국어")
        for section in (english, korean):
            for client, tag in (("Codex", "nexus-title"), ("Claude Code", "nexus-title"), ("Antigravity", "title")):
                lines = [line for line in section.splitlines() if client in line]
                self.assertTrue(any(f"`<{tag}>`" in line for line in lines), f"Missing <{tag}> for {client}")

    def test_downloads_in_both_readmes_match_this_release(self):
        tag = "v" + publish.__version__
        prefix = f"https://github.com/do-hyng/Nexus/releases/download/{tag}/"
        names = (f"Nexus-{tag}-Setup.msi", f"Nexus-{tag}-portable-x64.zip", "SHA256SUMS.txt")
        self.assertIn(tag, (ROOT / "docs/images/version.svg").read_text(encoding="utf8"))
        for name in ("README.md", "README.ko.md"):
            with self.subTest(guide=name):
                guide = (ROOT / name).read_text(encoding="utf8")
                for filename in names:
                    self.assertIn(prefix + filename, guide)

    def test_every_test_runs_in_exactly_one_part(self):
        def names(suite):
            return [test.id() for test in run_tests.split(suite, 1, 1)]

        whole = unittest.TestLoader().loadTestsFromTestCase(type(self))
        for count in (1, 2, 3, 5, 12):
            parts = [names(run_tests.split(unittest.TestSuite([whole]), number, count)) for number in range(1, count + 1)]
            self.assertEqual(sorted(sum(parts, [])), sorted(names(whole)))
        self.assertEqual(run_tests.part("2/3"), (2, 3))
        for wrong in ("0/3", "4/3", "3", "a/b", ""):
            with self.assertRaises(run_tests.argparse.ArgumentTypeError):
                run_tests.part(wrong)

    def test_first_task_in_each_readme_matches_the_diagram(self):
        cfg = {"providers": {name: {"enabled": True} for name in team.PROVIDERS}}
        clients = {"Codex": "codex", "Claude Code": "claude", "Antigravity": "agy"}
        for name, labels in (("README.md", ("Main AI · {} by default", "Code", "Documents")),
                             ("README.ko.md", ("메인 AI · 기본은 {}", "코드", "문서"))):
            with self.subTest(guide=name):
                guide = (ROOT / name).read_text(encoding="utf8")
                task = next((s[2:] for s in guide.splitlines() if s.startswith("> ") and " README.md" in s), None)
                self.assertIsNotNone(task, "Missing example request for the calendar app and README")
                diagram = guide.split("```mermaid", 1)[1].split("```", 1)[0]
                main, code, docs = labels
                names = {value: key for key, value in clients.items()}
                plan = team.make_plan(task, cfg, list(team.PROVIDERS), lambda _: [])
                self.assertEqual(len(plan.stages), 1)
                self.assertIn(f'["{main.format(names[plan.stages[0].provider])}"]', diagram)
                for label, role in ((code, "code"), (docs, "docs")):
                    helper = team.helper_choice(cfg, role)["provider"]
                    self.assertIn(f'["{label} · {names[helper]}"]', diagram)

    def test_number_must_be_real_and_final(self):
        self.assertEqual(publish.number_from_subject("feat: add the app (#42)"), 42)
        for subject in ("fix: update", "test: add (#0)", "feat: hello (#12) extra", "Nonconforming (#4)"):
            with self.assertRaises(ValueError):
                publish.number_from_subject(subject)

    def test_mismatched_pr_blocks_release(self):
        sha = "a" * 40
        for merged, base, target in ((False, "main", sha), (True, "other", sha), (True, "main", "b" * 40)):
            responses = [
                {"sha": sha, "commit": {"message": "fix: save once (#4)"}},
                {"merged": merged, "base": {"ref": base}, "merge_commit_sha": target},
            ]
            with patch.object(publish, "api", side_effect=responses), self.assertRaises(ValueError):
                publish.verify_main(sha)

    def test_moved_tag_blocks_release(self):
        with (
            patch.object(publish, "api", side_effect=[{"commit": {"sha": "main"}}, {"sha": "elsewhere"}]),
            self.assertRaises(ValueError),
        ):
            publish.same_target("main", "v1.1.1")

    def test_untested_and_non_upstream_releases_blocked(self):
        with (
            patch.dict(os.environ, {"GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY": "do-hyng/Nexus"}),
            patch.object(publish, "same_target"),
            patch.object(publish, "verify_main"),
            patch.object(publish, "api", return_value={"workflow_runs": []}),
            patch.object(publish, "gh") as send,
        ):
            with self.assertRaises(ValueError):
                publish.release("a" * 40, "v" + publish.__version__)
            os.environ["GITHUB_REPOSITORY"] = "example/fork"
            with self.assertRaises(ValueError):
                publish.release("a" * 40, "v" + publish.__version__)
            send.assert_not_called()

    def test_release_set_allowlist(self):
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / "unrelated.txt").write_text("synthetic")
            with self.assertRaisesRegex(ValueError, "Unexpected release"):
                verify(Path(folder), "v" + publish.__version__)

    def test_template_is_not_a_completed_pr(self):
        raw = (ROOT / ".github/pull_request_template.md").read_text(encoding="utf8")
        self.assertGreaterEqual(len(check_repository.check_pr_body(raw)), 3)

    def test_email_gate_rejects_private_and_accepts_noreply(self):
        self.assertTrue(scan_text("fictional" + "@" + "mail" + ".com"))
        self.assertFalse(scan_text("12345+sample@users.noreply.github.com"))
