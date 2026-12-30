"""Nested dialog event loops can deliver a prepared request or free a folder."""
from pathlib import Path
from tempfile import TemporaryDirectory

from nexus_desktop.commands import PermissionPicker
from nexus_desktop.permission_ui import FullWarning
from nexus_desktop.tests import test_typing
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_model_access import choose
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal.tests.test_nexus_terminal import cleanup_test_folder


class StartDialogs(DesktopFixture):
    pause = test_typing.Typing.pause

    def test_close_during_preparation_and_compaction(self):
        for compact in (False, True):
            with self.subTest(compact=compact):
                w = self.launch("claude")
                if compact:
                    self.send("First", provider="claude")
                    self.idle()
                before = len(self.turns("claude"))
                release = self.pause(w.session, "prepare")
                self.send("/compact Keep the tests" if compact else "New task", provider="claude")
                self.dialog.reset_mock()
                w.close()
                self.assertFalse(w.isVisible())
                release.set()
                self.wait(lambda: w.bus.closed)
                self.dialog.assert_not_called()
                self.assertEqual(len(self.turns("claude")), before)

    def test_close_cancels_a_writer_before_the_folder_becomes_free(self):
        w = self.launch("codex", "agy")
        first = w.chat
        release = self.pause(first.session, "execute_gui")
        self.send("First", provider="codex")
        self.wait(lambda: first.state == "running")
        w.new()
        self.send("Second", provider="agy")
        self.wait(lambda: w.state == "queued")
        test_typing.Typing.enter(self, "Third")
        self.dialog.reset_mock()
        w.close()
        self.assertFalse(w.isVisible())
        release.set()
        self.wait(lambda: w.bus.closed)
        self.dialog.assert_not_called()
        self.assertFalse(self.turns())

    def test_permission_dialog_finishes_before_prepared_task_starts(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parents[2], prefix=".nexus-permission-test-")
        self.addCleanup(cleanup_test_folder, folder)
        self.project = Path(folder.name)
        for full in (False, True):
            with self.subTest(full=full):
                w = self.launch("codex")
                release = self.pause(w.session, "prepare")
                self.send("First", provider="codex")
                job = w.bus.counter
                during = []

                def approve(box):
                    release.set()
                    self.wait(lambda: job not in w.bus.callbacks)
                    during.append(w.state)
                    (box.allow if full else box.options["read"]).click()
                    return box.result()

                if full:
                    with intercept(FullWarning, approve, "settings"):
                        choose(w.composer.access, "full")
                else:
                    with intercept(PermissionPicker, approve):
                        w.open_permissions()
                self.idle()
                self.assertEqual(during, ["planning"])
                self.assertEqual(self.connections()[-1]["scope"], "danger-full-access" if full else "read-only")
                w.close()
                self.wait(lambda: w.bus.closed)
