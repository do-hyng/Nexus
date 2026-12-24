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
from nexus_terminal import planner  # noqa: E402
from pre_push_check import scan_text  # noqa: E402
from verify_release import verify  # noqa: E402


class Policies(unittest.TestCase):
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

    def test_first_task_in_each_readme_matches_the_diagram(self):
        for name in ("README.md", "README.ko.md"):
            with self.subTest(guide=name):
                lines = (ROOT / name).read_text(encoding="utf8").splitlines()
                task = next((s[2:] for s in lines if s.startswith("> ") and " README.md" in s), None)
                self.assertIsNotNone(task, "Missing example request for the calendar app and README")
                plan = planner.make_plan(task, ["codex", "claude", "agy"], lambda _: [], {})
                self.assertEqual(
                    [(s.kind, s.provider, s.write, s.only_if_issues) for s in plan.stages],
                    [
                        ("code", "claude", True, False),
                        ("review", "codex", False, False),
                        ("code", "claude", True, True),
                        ("review", "codex", False, True),
                        ("docs", "agy", True, False),
                    ],
                )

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
