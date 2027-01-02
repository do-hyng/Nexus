"""Nested dialog event loops can deliver a prepared request or free a folder."""
from pathlib import Path
from tempfile import TemporaryDirectory

from nexus_desktop.tests import test_typing
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_model_access import choose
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
        self.private_folder()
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

    def test_a_permission_choice_finishes_before_the_prepared_task_starts(self):
        folder = TemporaryDirectory(dir=Path(__file__).resolve().parents[2], prefix=".nexus-permission-test-")
        self.addCleanup(cleanup_test_folder, folder)
        self.project = Path(folder.name)
        for full, where in ((False, "command"), (True, "command"), (True, "selector")):
            with self.subTest(full=full, where=where):
                w = self.launch("codex")
                release = self.pause(w.session, "prepare")
                self.send("First", provider="codex")
                job = w.bus.counter
                during = []

                def prepared():
                    release.set()
                    self.wait(lambda: job not in w.bus.callbacks)
                    during.append(w.state)

                rows = w.composer.permission_list
                if where == "selector":
                    choose(w.composer.access, "full")
                else:
                    w.open_permissions()
                    if full:
                        rows.rows["full"].click()
                prepared()
                rows.rows[rows.YES if full else "read"].click()
                self.idle()
                self.assertEqual(during, ["planning"])
                self.assertEqual(self.connections()[-1]["scope"], "danger-full-access" if full else "read-only")
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_stopping_or_leaving_while_the_list_is_open_starts_or_returns_the_task_once(self):
        for how in ("stop", "escape", "other chat"):
            with self.subTest(how):
                w = self.launch("codex")
                before = len(self.turns("codex"))
                release = self.pause(w.session, "prepare")
                self.send("Task " + how, provider="codex")
                page, job = w.chat, w.bus.counter
                w.open_permissions()
                release.set()
                self.wait(lambda: job not in w.bus.callbacks)
                self.assertEqual(page.state, "planning")
                if how == "stop":
                    w.stop()
                    self.idle()
                    self.assertEqual(w.composer.editor.toPlainText(), "Task stop")
                    self.assertEqual(len(self.turns("codex")), before)
                else:
                    page.composer.permission_list.hide() if how == "escape" else w.new()
                    self.wait(lambda: page.state == "idle")
                    self.assertEqual([t["prompt"].count("Task " + how) for t in self.turns("codex")[before:]], [1])
                    self.assertEqual(page.composer.editor.toPlainText(), "")
                w.close()
                self.wait(lambda: w.bus.closed)
