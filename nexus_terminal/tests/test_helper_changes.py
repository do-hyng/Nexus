"""Only complete, bounded workspace comparisons may keep a helper's context."""
import os
from pathlib import Path
import stat
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from nexus_terminal import changes
from nexus_terminal.tests.test_nexus_terminal import Base


class HelperChanges(Base):
    @unittest.skipUnless(os.name == "nt", "NTFS metadata is specific to Windows")
    def test_metadata_only_guard_rejects_same_size_edit_even_with_old_timestamp(self):
        from time import sleep
        private = self.project / ".env"
        private.write_text("old")
        stamp = private.stat()
        with patch.object(Path, "open", side_effect=AssertionError("private content")):
            before = changes.capture(self.project, guarded=True)
            self.assertIsNotNone(before)
            self.assertEqual(before.files, {})
            self.assertEqual(changes.since(before, changes.capture(self.project, guarded=True)), ())
        sleep(.02)
        private.write_text("new")
        os.utime(private, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        self.assertIsNone(changes.since(before, changes.capture(self.project, guarded=True)))
        with patch.object(changes, "_version", side_effect=PermissionError):
            self.assertIsNone(changes.capture(self.project, guarded=True))
        private.unlink()
        self.assertIsNone(changes.since(before, changes.capture(self.project, guarded=True)))

    def test_expanded_tree_still_has_a_hard_limit(self):
        (self.project / "a.txt").touch()
        (self.project / "b.txt").touch()
        with patch.object(changes, "MAX_ENTRIES", 1):
            self.assertIsNone(changes.capture(self.project))
            self.assertIsNotNone(changes.capture(self.project, guarded=True))
            for name in ("c", "d", "e"):
                (self.project / name).touch()
            self.assertIsNone(changes.capture(self.project, guarded=True))

    def test_larger_tree_and_same_size_late_edit_in_a_multiblock_file(self):
        for i in range(520):
            (self.project / f"module{i}.py").touch()
        asset = self.project / "asset.bin"
        with asset.open("wb") as stream:
            stream.truncate(9 << 20)
        stamp = asset.stat()
        # Test the size limits independently of filesystem speed on a busy runner.
        with patch.object(changes, "SECONDS", 60):
            before = changes.capture(self.project)
            self.assertIsNotNone(before)
            with asset.open("r+b") as stream:
                stream.seek(-1, os.SEEK_END)
                stream.write(b"x")
            os.utime(asset, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertEqual(changes.since(before, changes.capture(self.project)), ("asset.bin",))

    def test_slow_read_abandons_a_large_file_before_the_last_block(self):
        asset = self.project / "asset.bin"
        asset.write_bytes(b"x" * (1 << 20))
        with asset.open("rb") as stream, patch.object(Path, "open", return_value=stream), \
                patch.object(changes.time, "monotonic", return_value=0.0) as clock:
            read = stream.read
            sizes = []

            def slow(size):
                clock.return_value += changes.SECONDS
                data = read(size)
                sizes.append(len(data))
                return data

            with patch.object(stream, "read", slow):
                self.assertIsNone(changes.capture(self.project))
            self.assertEqual(len(sizes), 1)
            self.assertLess(sizes[0], asset.stat().st_size)

    def test_repository_hooks_are_compared_and_nested_private_files_still_block_reuse(self):
        hooks = self.project / ".githooks"
        hooks.mkdir()
        before = changes.capture(self.project)
        (hooks / "pre-commit").write_bytes(b"exit 1")
        self.assertEqual(changes.since(before, changes.capture(self.project)), (".githooks/pre-commit",))
        (hooks / "pre-commit").unlink()
        secret = hooks / ".env"
        secret.touch()
        with patch.object(Path, "open", side_effect=AssertionError("private content")):
            self.assertIsNone(changes.capture(self.project))
            secret.unlink()
            hooks.rmdir()
            hooks.touch()
            self.assertIsNone(changes.capture(self.project))

    def test_manual_and_helper_edits_rename_creation_and_removal(self):
        folder = self.project / "배송 요금"
        folder.mkdir()
        source = folder / "rates.py"
        source.write_bytes(b"fee = 420")
        stamp = source.stat()
        (folder / "old.txt").touch()
        (folder / "removed.txt").touch()
        before = changes.capture(str(self.project))
        self.assertIsNotNone(before)
        self.assertEqual(changes.since(before, changes.capture(self.project)), ())
        source.write_bytes(b"fee = 430")
        os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        (folder / "old.txt").rename(folder / "renamed.txt")
        (folder / "removed.txt").unlink()
        (self.project / "guide.md").touch()
        after = changes.capture(self.project)
        self.assertEqual(changes.since(before, after), (
            "guide.md", "배송 요금/old.txt", "배송 요금/rates.py", "배송 요금/removed.txt", "배송 요금/renamed.txt"))
        self.assertNotIn("fee", repr(after))

    def test_a_new_project_rule_requires_a_fresh_start(self):
        before = changes.capture(self.project)
        (self.project / "AGENTS.md").write_text("New rules")
        self.assertIsNone(changes.since(before, changes.capture(self.project)))

    def test_unknown_or_replaced_workspace_never_means_no_changes(self):
        before = changes.capture(self.project)
        self.project.rename(self.tmp / "previous")
        self.project.mkdir()
        after = changes.capture(self.project)
        self.assertIsNotNone(after)
        self.assertIsNone(changes.since(before, after))
        self.assertIsNone(changes.since(before, None))
        self.assertIsNone(changes.since(None, after))
        self.assertIsNone(changes.capture(self.project / "missing"))

    def test_no_file_read_for_secrets_hard_links_or_ambiguous_names(self):
        for name in (".env.local", "credentials.json", "cert.pem", "access.key", ".npmrc",
                     "export-" + "sk-" + "x"*46 + ".txt", "token.pfx", "id_ed25519", "trick\u202etxt", "link.txt"):
            with self.subTest(name=name):
                target = self.project / name
                if name == "link.txt":
                    outside = self.tmp / "private"
                    outside.touch()
                    os.link(outside, target)
                else:
                    target.touch()
                with patch.object(Path, "open", side_effect=AssertionError("private content")):
                    self.assertIsNone(changes.capture(self.project))
                target.unlink()

    def test_repository_metadata_and_generated_caches_are_not_opened(self):
        before = changes.capture(self.project)
        for folder in (".git", "__pycache__", "node_modules"):
            path = self.project / folder
            path.mkdir()
            (path / "test").touch()
        with patch.object(Path, "open", side_effect=AssertionError("unrelated content")):
            self.assertEqual(changes.since(before, changes.capture(self.project)), ())

    def test_private_root_and_junction_do_not_reach_their_contents(self):
        private = self.tmp / ".ssh"
        private.mkdir()
        (private / "config").touch()
        with patch.object(Path, "open", side_effect=AssertionError("private content")):
            self.assertIsNone(changes.capture(private))

        sub = self.project / "external"
        sub.mkdir()
        (sub / "test.py").touch()
        lstat = Path.lstat

        def junction(path):
            if path == sub:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return lstat(path)

        with patch.object(Path, "lstat", junction), patch.object(Path, "open", side_effect=AssertionError("outside")):
            self.assertIsNone(changes.capture(self.project))

    def test_file_replaced_during_scan_requires_a_fresh_start(self):
        file = self.project / "example.py"
        file.write_bytes(b"old")
        other = self.tmp / "replacement"
        other.write_bytes(b"new")
        original = Path.open

        def replace(path, *args):
            other.replace(file)
            return original(path, *args)

        with patch.object(Path, "open", replace):
            self.assertIsNone(changes.capture(self.project))

    def test_partial_results_are_never_used(self):
        (self.project / "test.py").write_bytes(b"abcdef")
        for key, limit in (("MAX_BYTES", 5), ("MAX_ENTRIES", 0), ("SECONDS", 0)):
            with self.subTest(key=key), patch.object(changes, key, limit):
                self.assertIsNone(changes.capture(self.project))
        with patch.object(Path, "open", side_effect=PermissionError):
            self.assertIsNone(changes.capture(self.project))
        before = changes.capture(self.project)
        for index in range(25):
            (self.project / f"{index}.txt").touch()
        after = changes.capture(self.project)
        self.assertIsNotNone(after)
        self.assertIsNone(changes.since(before, after))
