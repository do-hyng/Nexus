"""Launch behavior must not depend on the packager's machine."""
import json
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QAbstractButton

from nexus_desktop import __main__ as launcher
from nexus_desktop.__main__ import choose_project
from nexus_desktop.engine import edit_preferences, preferences
from nexus_desktop.locales.interface import ui
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.visuals import Switch
from nexus_desktop.welcome import Welcome
from nexus_terminal.config import ConfigError, ConfigStore

PICKER = "nexus_desktop.welcome.QFileDialog.getExistingDirectory"


class FirstLaunch(DesktopFixture):
    def test_choose_remember_and_override(self):
        store, ask = ConfigStore(self.config), Mock(return_value=str(self.project))
        self.assertEqual(choose_project(store, ask), str(self.project))
        self.assertEqual(choose_project(store, ask), str(self.project))
        self.assertEqual(choose_project(store, ask, str(self.bin)), str(self.bin))
        self.assertEqual(preferences(store.load())["folder"], str(self.project))
        ask.assert_called_once()
        with self.assertRaises(ConfigError):
            choose_project(store, ask, str(self.tmp / "missing"))

    def test_an_explicit_startup_folder_survives_disabling_automatic_changes(self):
        w = self.launch("codex")
        w.open_settings(4)
        switch = next(b for b in w.settings.findChildren(Switch) if b.accessibleName() == ui("마지막 작업 폴더 기억"))
        switch.click()
        button = next(b for b in w.settings.findChildren(QAbstractButton) if b.text().strip() == ui("폴더 선택"))
        chosen = str(self.bin)
        with patch("nexus_desktop.settings.QFileDialog.getExistingDirectory", return_value=chosen):
            button.click()
        w.close_settings()
        w.new(folder=str(self.tmp))
        self.idle()
        w.close()
        self.wait(lambda: w.bus.closed)
        self.assertFalse(preferences(w.store.load())["remember_folder"])
        ask = Mock(return_value=None)
        self.assertEqual(choose_project(w.store, ask), chosen)
        ask.assert_not_called()

    def test_closing_and_a_missing_folder(self):
        store, ask, gone = ConfigStore(self.config), Mock(return_value=None), str(self.tmp / "missing")
        self.assertIsNone(choose_project(store, ask))
        self.assertFalse(self.config.exists())
        store.update(lambda c: edit_preferences(c, folder=gone))
        self.assertIsNone(choose_project(store, ask))
        store.update(lambda c: edit_preferences(c, folder=str(self.project), remember_folder=False))
        self.assertIsNone(choose_project(store, ask))
        self.assertEqual([call.args[1] for call in ask.call_args_list], ["", gone, ""])

    def test_the_first_screen_explains_before_any_file_dialog(self):
        gone = str(self.tmp / "missing")
        page = Welcome({"desktop": {"recent": [gone, str(self.project)]}})
        self.addCleanup(page.deleteLater)
        with patch(PICKER, return_value="") as pick:
            page.show()
            pick.assert_not_called()
            self.assertTrue(page.alert.isHidden())
            page.pick.click()  # cancelled: the screen stays
            pick.assert_called_once()
            self.assertIsNone(page.chosen)
            page.recent[0].click()
            self.assertFalse(page.alert.isHidden())
            self.assertIn(gone, page.reason.text())
            QTimer.singleShot(0, page.recent[1].click)
            self.assertEqual(page.choose(), str(self.project))
            self.assertTrue(page.isVisible())  # until the main window takes its place
            page.close()
            pick.assert_called_once()
        closed = Welcome({}, gone)
        self.addCleanup(closed.deleteLater)
        self.assertIn(gone, closed.reason.text())
        self.assertFalse(closed.recent)
        QTimer.singleShot(0, closed.close)
        self.assertIsNone(closed.choose())

    def test_the_main_window_opens_in_the_same_place(self):
        seen = {}

        class Page(Welcome):
            def choose(page):
                page.show()
                page.setGeometry(60, 70, 1000, 700)
                seen["page"] = page
                return str(self.project)

        class App(Mock):
            def __init__(app, *_, **options):
                super().__init__(**options)

            def exec(app):
                seen["closed"] = not seen["page"].isVisible()
                return 0

        def window(config, folder):
            seen["window"] = launcher_window(config, folder)
            self.windows.append(seen["window"])
            return seen["window"]

        launcher_window = launcher.Window
        with patch.object(launcher, "Welcome", Page), patch.object(launcher, "QApplication", App), \
                patch.object(launcher, "apply_style"), patch.object(launcher, "Window", window):
            self.assertEqual(launcher.main(["--config", str(self.config)]), 0)
        self.assertTrue(seen["closed"] and seen["window"].isVisible())
        self.assertEqual(seen["window"].geometry(), seen["page"].geometry())
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["desktop"]["folder"], str(self.project))
