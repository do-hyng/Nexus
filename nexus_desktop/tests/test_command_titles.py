"""The line of a group names what runs right now, and a shell has the name that its client gives it."""
from __future__ import annotations

import json
import unittest

from PySide6.QtCore import QEvent

from nexus_desktop.tests.test_desktop import QT
from nexus_desktop.timeline import Work
from nexus_terminal.steps import Steps, compact, restored

TEST, STATUS, BUILD = "python -m unittest", "git status", "npm run build"


class Group:
    """A block of steps fed with what a client really sends."""

    def __init__(self, case, provider):
        assert QT
        self.case = case
        self.provider, self.work, self.made = provider, Work(provider), {}
        self.steps = Steps(provider, self.show)
        case.addCleanup(self.dispose)

    def dispose(self):
        # Release the parentless Qt tree on this thread before the next test starts workers.
        self.work.deleteLater()
        QT.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def show(self, provider, step):
        self.made[step["id"]] = step
        self.work.add(step)

    def begins(self, command, name="Bash"):
        if self.provider == "codex":
            self.steps.codex("item/started", {"item": {"type": "commandExecution", "id": command, "command": command}})
        elif self.provider == "agy":
            self.steps.agy({"kind": "execute", "toolCallId": command, "title": command, "status": "in_progress"})
        else:
            self.steps.claude_call({"type": "tool_use", "id": command, "name": name, "input": {"command": command}})

    def ends(self, command, refused=""):
        if self.provider == "codex":
            self.steps.codex("item/completed", {"item": {"type": "commandExecution", "id": command, "command": command,
                                                         "status": "completed", "exitCode": 0}})
        elif self.provider == "agy":
            self.steps.agy({"kind": "execute", "toolCallId": command, "title": command, "status": "completed"})
        else:
            self.steps.claude_result({"type": "tool_result", "tool_use_id": command, "content": refused or "ok",
                                      **({"is_error": True} if refused else {})})

    @property
    def title(self):
        return self.work.last.head.accessibleName()

    def rows(self):
        self.work.last.expand(True)
        return [row.head.accessibleName() for row in self.work.last.rows.values()]

    def reopened(self):
        """The same steps as a reopened chat gets them: stored as text and read back."""
        again = Group(self.case, self.provider)
        for step in json.loads(json.dumps([compact(step) for step in self.made.values()])):
            again.show(self.provider, restored(step))
        return again


class SideBySide(unittest.TestCase):
    def test_the_title_moves_to_a_command_that_still_runs(self):
        for provider, running in (("codex", "Running {}"), ("agy", "Running ({})")):
            with self.subTest(provider):
                group = Group(self, provider)
                group.begins(TEST)
                group.begins(STATUS)
                self.assertEqual(group.title, running.format(STATUS))
                group.ends(STATUS)  # the one that began last is over first
                self.assertEqual(group.title, running.format(TEST))
                self.assertIn(running.format(TEST), group.rows())
                group.begins(BUILD)
                self.assertEqual(group.title, running.format(BUILD))
                group.ends(TEST)
                self.assertEqual(group.title, running.format(BUILD))
                group.ends(BUILD)
                self.assertNotIn("Running", group.title)
                self.assertFalse([row for row in group.rows() if "Running" in row])

    def test_output_belongs_to_the_command_in_the_title(self):
        group = Group(self, "codex")
        group.begins(TEST)
        group.begins(STATUS)
        group.ends(STATUS)
        group.steps.codex("item/commandExecution/outputDelta", {"itemId": TEST, "delta": "test_login ... ok\n"})
        self.assertEqual(group.title, f"Running {TEST}")
        self.assertIn("test_login ... ok", group.work.last.peek.text())

    def test_claude_goes_on_counting_the_whole_group(self):
        group = Group(self, "claude")
        group.begins(TEST)
        group.begins(STATUS)
        group.ends(STATUS)
        self.assertEqual(group.title, "Running 2 shell commands…")


class ShellNames(unittest.TestCase):
    def test_each_shell_keeps_its_name_alone_in_a_group_and_after_a_restart(self):
        group = Group(self, "claude")
        for command, shell in (("Get-ChildItem", "PowerShell"), ("ls", "Bash"), ("Get-Date", "PowerShell")):
            group.begins(command, shell)
            group.ends(command)
        for shown in (group, group.reopened()):
            self.assertEqual(shown.title, "Ran 3 shell commands")
            self.assertEqual(shown.rows(), ["PowerShell (Get-ChildItem)", "Bash (ls)", "PowerShell (Get-Date)"])

    def test_a_refused_command_has_it_too(self):
        for shell in ("PowerShell", "Bash"):
            group = Group(self, "claude")
            group.begins("Get-Date", shell)
            group.ends("Get-Date", refused=f"Permission to use {shell} denied.")
            for shown in (group, group.reopened()):
                with self.subTest(shell, reopened=shown is not group):
                    self.assertEqual(shown.title, f"{shell} (Get-Date) denied")
