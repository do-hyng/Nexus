"""Launch behavior must not depend on the packager's machine."""
from unittest.mock import patch
from nexus_desktop.__main__ import choose_project
from nexus_desktop.engine import edit_preferences, preferences
from nexus_terminal.config import ConfigStore, ConfigError
from nexus_terminal.tests.test_nexus_terminal import Base


class FirstLaunch(Base):
    def test_choose_remember_and_override(self):
        store = ConfigStore(self.config)
        with patch("nexus_desktop.__main__.QFileDialog.getExistingDirectory", return_value=str(self.project)) as pick:
            self.assertEqual(choose_project(store), str(self.project))
            self.assertEqual(choose_project(store), str(self.project))
            self.assertEqual(choose_project(store, str(self.bin)), str(self.bin))
            self.assertEqual(preferences(store.load())["folder"], str(self.project))
            pick.assert_called_once()
            with self.assertRaises(ConfigError):
                choose_project(store, str(self.tmp/"missing"))

    def test_cancel_and_missing_folder(self):
        store = ConfigStore(self.config)
        with patch("nexus_desktop.__main__.QFileDialog.getExistingDirectory", return_value="") as pick:
            self.assertIsNone(choose_project(store))
            self.assertFalse(self.config.exists())
            store.update(lambda c: edit_preferences(c, folder=str(self.tmp/"missing")))
            self.assertIsNone(choose_project(store))
            store.update(lambda c: edit_preferences(c, folder=str(self.project), remember_folder=False))
            self.assertIsNone(choose_project(store))
            self.assertEqual(pick.call_count, 3)
