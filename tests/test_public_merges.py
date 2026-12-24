"""Public metadata is synthetic. No network or local Git configuration is needed."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pre_push_check as gate  # noqa: E402


class PublicMerges(unittest.TestCase):
    def setUp(self):
        self.oid = "a" * 40
        self.name = "sampleowner"
        self.accounts = frozenset({self.name})
        self.email = f"42+{gate.PUBLIC_OWNER}@users.noreply.github.com"
        self.owner = {"id": 42, "login": gate.PUBLIC_OWNER, "name": self.name}
        self.pr = {
            "number": 7, "merged_at": "synthetic", "merge_commit_sha": self.oid, "user": {"id": 42},
            "base": {"ref": "main", "repo": {"owner": {"id": 42}, "full_name": gate.PUBLIC_REPO, "private": False}},
        }
        self.row = {
            "sha": self.oid, "parents": [{}], "author": {"id": 42}, "committer": {"login": "web-flow"},
            "commit": {
                "verification": {"verified": True, "reason": "valid"},
                "message": "fix: verify the example (#7)",
                "committer": {"name": "GitHub", "email": "noreply@github.com"},
                "author": {"name": self.name, "email": self.email},
            },
        }
        paths = {
            "/users/" + gate.PUBLIC_OWNER: self.owner,
            f"/repos/{gate.PUBLIC_REPO}/pulls?state=closed&base=main&per_page=100&page=1": [self.pr],
            f"/repos/{gate.PUBLIC_REPO}/commits?sha=main&per_page=100&page=1": [self.row],
        }
        self.fetch = self.enterContext(patch.object(gate, "_github_public", side_effect=paths.__getitem__))
        self.author = f"author {self.name} <{self.email}> 12345 +0000"

    def findings(self, public, header=None, message="release", oid=None, kind="commit"):
        data = f"{header or self.author}\n\n{message}".encode()
        return list(gate._scan_metadata(kind, oid or self.oid, data, self.accounts, public))

    def test_exact_public_owner_only(self):
        self.assertFalse(self.findings(gate._public_merges))
        self.assertEqual(self.fetch.call_count, 3)
        self.assertTrue(self.findings(gate._public_merges, oid="b" * 40))
        self.assertTrue(self.findings(gate._public_merges, self.author.replace("42+", "17+")))
        self.assertTrue(self.findings(gate._public_merges, self.author.replace(self.name, self.name.upper())))

    def test_mismatched_public_proof_stays_blocked(self):
        commit = self.row["commit"]
        for obj, key, wrong in (
            (self.pr, "merged_at", None), (self.pr, "merge_commit_sha", "b" * 40), (self.pr, "number", 8),
            (self.pr["base"], "ref", "other"), (self.pr["base"]["repo"], "private", True),
            (self.pr["base"]["repo"], "full_name", "example/other"), (self.pr["user"], "id", 55),
            (self.row, "parents", [{}, {}]), (self.row["author"], "id", 55),
            (self.row["committer"], "login", "other"), (commit["committer"], "name", "other"),
            (commit["verification"], "verified", False), (commit["verification"], "reason", "invalid"),
            (commit["author"], "email", "other@example.org"), (self.owner, "name", "different"),
        ):
            with self.subTest(field=key), patch.dict(obj, {key: wrong}):
                self.assertTrue(self.findings(gate._public_merges))

    def test_name_occurrences_elsewhere_are_still_checked(self):
        for role in ("committer", "tagger"):
            self.assertTrue(self.findings(gate._public_merges, self.author.replace("author", role)))
        self.assertTrue(self.findings(gate._public_merges, kind="tag"))
        self.assertTrue(self.findings(gate._public_merges, message=self.name))
        self.assertIn("local_account_name", gate.scan_path("docs/" + self.name + ".txt", self.accounts))
        self.assertTrue(list(gate._scan_blob(self.oid, self.name.encode(), "sample", self.accounts)))
        private = self.author.replace(self.email, "person" + "@" + "mail.com")
        self.assertIn("personal_email", [f.rule for f in self.findings(gate._public_merges, private)])

    def test_offline_by_default_and_always_off_for_other_repositories(self):
        proof = Mock()
        self.assertFalse(self.findings(proof, self.author.replace(self.name, "ordinary")))
        proof.assert_not_called()
        with patch.object(gate, "_git", return_value=b"false"):
            self.assertEqual(gate._verified_authors(gate.PUBLIC_REPO.lower()), {})
        with patch.object(gate, "_git", return_value=b"true"):
            self.assertEqual(gate._verified_authors("example/other"), {})
        self.fetch.assert_not_called()

    def test_verification_error_stops_the_push(self):
        self.fetch.side_effect = TimeoutError()
        with patch.object(gate, "_git", return_value=b"true"), self.assertRaises(gate.CheckError):
            gate._verified_authors(gate.PUBLIC_REPO.lower())
