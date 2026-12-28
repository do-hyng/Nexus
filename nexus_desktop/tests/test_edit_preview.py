"""An expanded edit should describe only the version that is up for approval."""
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.timeline import StepLine
from nexus_terminal import steps


class EditPreview(DesktopFixture):
    def test_a_revised_edit_clears_the_old_path_and_a_withdrawn_diff(self):
        def snapshot(name, text=""):
            diff = [["+", 1, text]] if text else []
            return steps.Step("edit", steps.EDIT, name, diff=diff).snapshot()

        original = "first/" * 16 + "a.py"
        replacement = "second/" * 16 + "b.py"
        line = StepLine(snapshot(original, "first version"), "codex", unfold=True)
        self.addCleanup(line.deleteLater)
        self.assertTrue(line.opened)
        self.assertIn(original, line.command.toPlainText())
        line.update_step(snapshot(replacement, "revised version"))
        self.assertEqual(line.command.toPlainText(), replacement)
        self.assertIn("revised version", line.code.toPlainText())
        line.update_step(snapshot("short.py"))
        self.assertFalse(line.can_open())
        self.assertTrue(line.body.isHidden())
        self.assertNotIn("revised version", line.code.toPlainText())
        line.update_step(snapshot("short.py", "last edit"))
        self.assertFalse(line.body.isHidden())
        self.assertTrue(line.command.isHidden())
        self.assertFalse(line.code.isHidden())
        self.assertIn("last edit", line.code.toPlainText())
