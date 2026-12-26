"""User-owned files, live CLIs and unknown scratch paths must survive cleanup."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys
import unittest
from unittest.mock import patch

from nexus_terminal import process, scratch, providers, workspace
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, unseal, seal
from nexus_terminal.tests.test_nexus_terminal import Base, result_folder


class Storage(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.journal = Journal(self.config, str(self.project))
        self.journal.sid = "1345789abcde"
        self.journal.output = result_folder(self.project)
        self.destination = workspace.check(self.project, self.journal.output)
        self.native = self.tmp / "native"
        self.native.mkdir()
        os.environ["CLAUDE_CODE_TMPDIR"] = str(self.native)

    def allocate(self, provider="claude", write=True):
        env = providers.run_env(provider)
        orig = dict(os.environ)
        slot = scratch.Scratch(self.journal, provider, env, write)
        self.addCleanup(slot.close)
        self.assertTrue(slot.record)
        self.assertEqual(orig, dict(os.environ))
        self.assertEqual([env["TEMP"]] * 2, [env["TMP"], env["TMPDIR"]])
        self.assertEqual(env["NEXUS_WORKER_TEMP"], env["TEMP"])
        if provider == "claude":
            self.assertEqual(env["CLAUDE_CODE_TMPDIR"], str(self.native))
        p = Path(env["TEMP"])
        self.assertFalse(p.is_relative_to(self.destination))
        self.assertTrue(p.is_dir())
        return slot, p

    @unittest.skipUnless(process.WINDOWS, "Windows starts Store apps outside the job of their caller")
    def test_everything_a_program_started_is_found_without_its_job(self):
        code = "import subprocess,sys;c=subprocess.Popen([sys.executable,'-c','input()'],stdin=subprocess.PIPE);print(c.pid,flush=True);input()"
        top = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            inner = int(top.stdout.readline())
            self.assertIn(inner, [pid for pid, _ in process._descendants(top.pid)])
            self.assertNotIn(os.getpid(), [pid for pid, _ in process._descendants(top.pid)])
        finally:
            for pid, handle in process._descendants(top.pid):
                process._kernel()[1].TerminateProcess(handle, 1)
                process._kernel()[1].CloseHandle(handle)
            top.wait(5)
            for stream in (top.stdin, top.stdout):
                stream.close()
        self.assertFalse(process._descendants(top.pid)[1:])

    def test_threads_and_providers_have_different_temp_and_preserve_native_state(self):
        marker = self.native / "keep.tmp"
        marker.write_text("resume")
        old = self.destination / "saved.png"
        old.write_text("output")
        slots = [self.allocate(name) for name in ("codex", "claude", "agy")]
        self.assertEqual(len({p for _, p in slots}), 3)
        for _, p in slots:
            if os.name == "nt":
                self.assertEqual(p.parent, self.destination.parent / ".nexus-tmp")
                self.assertTrue(p.stat().st_file_attributes & stat.FILE_ATTRIBUTE_NOT_CONTENT_INDEXED)
            (p / "work.tmp").write_bytes(b"temporary")
        self.assertEqual(scratch.sweep(), 0)
        slots[0][0].close()
        self.assertFalse(slots[0][1].exists())
        self.assertTrue(slots[1][1].is_dir())
        self.assertEqual(scratch.sweep(), 0)
        for slot, path in slots:
            slot.close()
            self.assertFalse(path.exists())
        self.assertFalse(slots[0][1].parent.exists())
        self.assertEqual(marker.read_text(), "resume")
        self.assertEqual(old.read_text(), "output")

    def test_hot_worker_removes_only_browser_profiles_then_cleans_on_close(self):
        slot, path = self.allocate()
        home = path / "cdp-K5nrPG" / "Default"
        home.mkdir(parents=True)
        (home / "Preferences").write_text("{}")
        (path / "worker.tmp").write_text("state")
        (path / "cdp-unknown").mkdir()
        slot.idle()
        self.assertFalse(home.parent.exists())
        self.assertTrue((path / "worker.tmp").exists())
        self.assertTrue((path / "cdp-unknown").exists())
        slot.close()
        self.assertFalse(slot.ticket.exists())
        self.assertFalse(path.exists())

    def test_running_child_prevents_idle_profile_cleanup(self):
        code = """import sys,subprocess
p = subprocess.Popen([sys.executable, "-B", "-c", "import sys;sys.stdin.readline()"], stdin=subprocess.PIPE)
print("active", flush=True)
sys.stdin.readline()
p.communicate(input=b'x', timeout=10)
print("done", flush=True)
sys.stdin.readline()
"""
        child = process.Child([sys.executable, "-B", "-c", code], str(self.project), self.env)
        try:
            self.assertEqual(child.proc.stdout.readline().strip(), b"active")
            self.assertFalse(child.alone())
            child.proc.stdin.write(b"\n")
            child.proc.stdin.flush()
            self.assertEqual(child.proc.stdout.readline().strip(), b"done")
            if os.name == "nt":
                self.assertTrue(child.alone())
                # Windows starts Store programs outside the job. They still work for this client.
                with patch.object(process, "_descendants", return_value=[(child.proc.pid, 0), (4, 0)]), \
                        patch.object(process._kernel()[1], "CloseHandle"):
                    self.assertFalse(child.alone())
        finally:
            try:
                child.proc.communicate(input=b"\n", timeout=10)
            finally:
                if child.proc.poll() is None:
                    child.kill()
                child.close()

    def test_read_only_and_existing_project_do_not_create_temp_in_workspace(self):
        slot, path = self.allocate("codex", write=False)
        self.assertFalse(path.is_relative_to(self.project))
        self.journal.output = None
        direct, other = self.allocate()
        self.assertFalse(other.is_relative_to(self.project))
        self.assertNotEqual(path, other)
        slot.close()
        direct.close()

    def test_os_lease_survives_another_client_and_recovers_after_interruption(self):
        child = """from nexus_terminal import providers, scratch
from nexus_terminal.sessions import Journal
import os,sys
j=Journal(sys.argv[1], os.getcwd())
j.sid="0aa1cc3444aa"
env=providers.run_env("codex")
area=scratch.Scratch(j, "codex", env, True)
assert area.record
print(env["TEMP"],flush=True)
sys.stdin.readline()
os._exit(0)
"""
        with subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-c", child, str(self.config)],
                              cwd=self.project, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as process:
            try:
                name = process.stdout.readline().decode("utf8").strip()
                self.assertTrue(name)
                root = Path(name)
                self.assertTrue(root.is_relative_to(self.tmp))
                (root / "live.tmp").write_bytes(b"x")
                self.assertEqual(scratch.sweep(), 0)
                self.assertTrue((root / "live.tmp").exists())
            finally:
                process.communicate(input=b"\n", timeout=8)
        self.assertEqual(process.returncode, 0)
        self.assertTrue(root.exists())
        self.assertEqual(scratch.sweep(), 1)
        self.assertFalse(root.exists())
        self.assertEqual(scratch.sweep(), 0)

    def test_busy_file_and_unregistered_neighbors_are_never_force_removed(self):
        slot, path = self.allocate()
        elsewhere = path.parent / "cdp-untouched"
        elsewhere.mkdir()
        preserved = elsewhere / "local.txt"
        preserved.write_text("user")
        target = path / "busy.tmp"
        target.write_text("test")
        with patch.object(Path, "unlink", side_effect=PermissionError):
            slot.close()
        self.assertTrue(slot.ticket.exists() and target.exists())
        self.assertEqual(scratch.sweep(), 1)
        self.assertFalse(path.exists())
        self.assertEqual(preserved.read_text(), "user")

    def test_moved_directory_and_hard_link_are_never_removed(self):
        slot, path = self.allocate()
        keep = self.destination / "protected.txt"
        keep.write_text("file")
        (path / "linked.tmp").hardlink_to(keep)
        slot.close()
        self.assertTrue((path / "linked.tmp").exists())
        original = path.with_name("moved")
        path.rename(original)
        path.mkdir()
        replacement = path / "replacement.txt"
        replacement.write_text("unrelated")
        self.assertEqual(scratch.sweep(), 0)
        self.assertEqual(keep.read_text(), "file")
        self.assertEqual(replacement.read_text(), "unrelated")

    def test_missing_malformed_and_changed_records_are_not_trusted(self):
        slot, path = self.allocate()
        slot.lease.close()
        slot.record = None
        record = unseal(slot.ticket.read_bytes())
        record["token"] = "claude-" + "b"*20
        slot.ticket.write_bytes(seal(record))
        self.assertEqual(scratch.sweep(), 0)
        slot.ticket.write_text("invalid")
        self.assertEqual(scratch.sweep(), 0)
        slot.ticket.unlink()
        self.assertEqual(scratch.sweep(), 0)
        self.assertTrue(path.is_dir())

    def test_a_damaged_folder_record_is_refused(self):
        for change in ({"name": ".."}, {"name": "extra/name"}, {"name": "Nexus-x"}, {"chat": [1, 2, 3]}, {"output": "x"}):
            with self.subTest(change), self.assertRaises(ConfigError):
                workspace.check(self.project, {**self.journal.output, **change})

    def test_a_chat_with_its_own_folder_continues_and_refuses_a_replaced_one(self):
        self.cli("enable", "claude")
        self.state(claude={"mode": "desktop-copy"})
        j = self.journal
        with j.own():
            j.save("done", [], None, {})
        args = ["run", "안내 페이지 작성", "--write", "--session", j.sid]
        for _ in range(2):
            code, out, err = self.cli(*args)
            self.assertEqual(code, 0, out + err)
        target = self.destination
        self.assertTrue((target / "자기소개.html").is_file())
        self.assertEqual({str(target)}, {row["cwd"] for row in self.turns("claude")})
        target.rename(target.with_name("original"))
        target.mkdir()
        n = len(self.turns())
        code, out, err = self.cli(*args)
        self.assertNotEqual(code, 0)
        self.assertIn("결과물 폴더", out + err)
        self.assertEqual(n, len(self.turns()))
        self.assertEqual([], list(target.iterdir()))
