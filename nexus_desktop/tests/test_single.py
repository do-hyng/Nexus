"""Starting Nexus twice shows the window that is already open."""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt

from nexus_desktop import __main__ as launcher
from nexus_desktop import single
from nexus_desktop.tests.test_desktop import DesktopFixture

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.name == "nt", "Windows objects")
class Single(DesktopFixture):
    def start(self, code):
        proc = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.config)], cwd=ROOT, text=True,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(lambda: (proc.kill(), proc.wait(), proc.stdin.close(), proc.stdout.close()))
        return proc

    def owner(self):
        """Another Nexus that has the window but never answers."""
        proc = self.start("import sys; from nexus_desktop.single import OneWindow\n"
                          "only = OneWindow(sys.argv[1]); print(only.enter(), flush=True); input()")
        self.assertEqual(proc.stdout.readline().strip(), single.FIRST)
        return proc

    def test_a_window_that_does_not_answer_and_one_that_closes(self):
        proc = self.owner()
        self.assertEqual(single.OneWindow(self.config).enter(.3), single.SILENT)
        self.assertEqual(single.OneWindow(self.tmp / "other.json").enter(.3), single.FIRST)  # other settings, other window
        timer = threading.Timer(.4, proc.kill)  # a crash counts as closed
        timer.start()
        self.assertEqual(single.OneWindow(self.config).enter(10), single.FIRST)
        timer.join()

    def test_the_open_window_comes_forward(self):
        w = self.launch("codex")
        holder = {}
        second = "import sys; from nexus_desktop.single import OneWindow; print(OneWindow(sys.argv[1]).enter(15), flush=True)"

        def run(app):
            """The first Nexus, with a window that the user has minimized."""
            for closing in (False, True):
                w.closing = closing
                w.setWindowState(Qt.WindowState.WindowMinimized)
                others = [self.start(second) for _ in range(1 if closing else 3)]
                if closing:
                    time.sleep(1.5)
                    self.wait(lambda: True)
                    self.assertTrue(w.isMinimized())
                    self.assertIsNone(others[0].poll())  # it waits until this window is gone
                    others[0].kill()
                else:
                    self.wait(lambda: all(p.poll() is not None for p in others), 25)
                    self.assertEqual([p.stdout.read().strip() for p in others], [single.SHOWN] * 3)
                    self.assertFalse(w.isMinimized())
            w.closing = False
            holder["ran"] = True
            return 0

        with patch.object(launcher, "Window", return_value=w), patch.object(launcher, "QApplication") as app, \
                patch.object(launcher, "apply_style"):
            app.activeModalWidget.return_value = None
            app.return_value.exec = lambda: run(app)
            self.assertEqual(launcher.main(["--config", str(self.config), "--project", str(self.project)]), 0)
        self.assertTrue(holder)

    def test_the_second_start_opens_nothing(self):
        for answer, code in ((single.SHOWN, 0), (single.SILENT, 1)):
            with patch.object(launcher.OneWindow, "enter", return_value=answer), patch.object(launcher, "Window") as window, \
                    patch.object(launcher, "QApplication"), patch.object(launcher, "apply_style"), \
                    patch.object(launcher.QMessageBox, "warning") as warning:
                self.assertEqual(launcher.main(["--config", str(self.config)]), code)
                window.assert_not_called()
                self.assertEqual(warning.called, answer == single.SILENT)
        self.assertFalse(self.config.exists())


if __name__ == "__main__":
    unittest.main()
