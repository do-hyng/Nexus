"""Real OS locks in separate Python processes, without running a provider."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import os
import subprocess
import sys
from unittest.mock import patch

from nexus_terminal.config import ConfigError, file_lock
from nexus_terminal.sessions import Journal, workspace_lock, writing
from nexus_terminal.tests.test_nexus_terminal import Base


def hold_project():
    """Signal readiness only after both locks are held. EOF releases them normally."""
    config, folder, sid = sys.argv[1:]
    chat = Journal(config, folder)
    chat.sid = sid
    with writing(folder, shared=True) as overlapping, chat.own():
        print(os.getpid(), "overlap" if overlapping() else "alone", flush=True)
        sys.stdin.buffer.read(1)


class SharedWriters(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.chat = Journal(self.config, self.project)
        self.chat.sid = "abcdef123456"

    @contextmanager
    def peer(self, expected):
        code = "from nexus_terminal.tests.test_shared_writers import hold_project; hold_project()"
        # A Windows venv's python.exe may be a launcher. Terminate the actual lock holder.
        executable = getattr(sys, "_base_executable", sys.executable)
        args = [executable, "-c", code, self.config, self.project, self.chat.sid]
        with (subprocess.Popen(args, cwd=self.project, env=self.env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child,
              ThreadPoolExecutor(1) as reader):
            try:
                line = reader.submit(child.stdout.readline).result(timeout=15)
                self.assertEqual(line.split(), [str(child.pid).encode(), expected])
                yield child
                if child.poll() is None:
                    child.stdin.close()
                    self.assertEqual(child.wait(10), 0)
            finally:
                if child.poll() is None:
                    child.kill()

    def test_a_shorter_writer_leaves_overlap_evidence_only_for_the_live_run(self):
        with writing(self.project, shared=True) as overlapping:
            self.assertFalse(overlapping())
            with self.peer(b"overlap"):
                pass  # No polling while the other process is active.
            self.assertTrue(overlapping())
            with self.assertRaises(TimeoutError), file_lock(workspace_lock(self.project), 0):
                self.fail("The first chat still protects the project from deletion.")
        with writing(self.project, shared=True) as next_run:
            self.assertFalse(next_run())

    def test_a_killed_process_releases_only_its_own_chat_and_project_locks(self):
        other = Journal(self.config, self.project)
        with self.peer(b"alone") as child, writing(self.project, shared=True) as overlapping, other.own():
            self.assertTrue(overlapping())
            with self.assertRaises(ConfigError), self.chat.own():
                self.fail("A shared project must not allow two writers of the same chat.")
            child.kill()
            child.wait(10)
            with file_lock(self.chat._lock(self.chat.sid), 2):
                pass  # Allow the OS to finish releasing handles after forced termination.
            with self.chat.own():
                self.assertNotEqual(self.chat.sid, other.sid)
            self.assertTrue(overlapping())
            with self.assertRaises(TimeoutError), writing(self.project, 0):
                self.fail("One shared writer is still active.")
        with writing(self.project.parent, 2), self.chat.own(), other.own():
            pass  # No leaked project, ancestor or chat lock after the last exit.

    def test_exclusive_operations_and_nested_projects_still_wait_for_another_process(self):
        child = self.project / "nested"
        sibling = self.project.with_name("sibling")
        child.mkdir()
        sibling.mkdir()
        with self.peer(b"alone"):
            with self.assertRaises(TimeoutError), file_lock(workspace_lock(self.project), 0):
                self.fail("Output deletion needs an exclusive lock.")
            with self.assertRaises(TimeoutError), writing(self.project, 0):
                self.fail("The terminal's exclusive writer cannot enter.")
            for folder in (child, self.project.parent):
                for shared in (False, True):
                    with self.subTest(folder=folder.name, shared=shared), self.assertRaises(TimeoutError):
                        with writing(folder, 0, shared=shared):
                            self.fail("Only identical project roots can share.")
            with writing(sibling, 0, shared=True) as overlapping:
                self.assertFalse(overlapping())
        with file_lock(workspace_lock(self.project), 0), self.assertRaises(TimeoutError):
            with writing(self.project, 0, shared=True):
                self.fail("A shared writer must wait for a deletion already in progress.")
