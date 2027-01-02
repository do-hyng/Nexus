"""Exercise multiple live conversation pages with offline provider fixtures."""
from pathlib import Path
import tempfile
import threading
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFrame, QLabel

from nexus_desktop import meeting, modes
from nexus_desktop.engine import Archive
from nexus_desktop.library import Library
from nexus_desktop.outputs import Removal, UNCERTAIN
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_library import seed
from nexus_desktop.writers import Writers
from nexus_terminal import team
from nexus_terminal.config import PROVIDERS, file_lock
from nexus_terminal.sessions import workspace_lock


class Parallel(DesktopFixture):
    def setUp(self):
        # A full-access grant requires a real working directory outside AppData.
        isolated = tempfile.TemporaryDirectory(prefix=".nexus-permission-test-", dir=Path(__file__).resolve().parents[2])
        self.addCleanup(isolated.cleanup)
        super().setUp()
        self.project = Path(isolated.name) / "내 프로젝트"
        self.project.mkdir()

    def wait_for_chat(self, chat):
        self.wait(lambda: chat.state == "idle" and not chat.adding)

    def start(self, text, folder="private"):
        if folder == "private" and not self.win.session.journal.output:
            self.private_folder()
        self.send(text)
        self.wait(lambda: self.win.prompt or self.win.state in ("queued", "idle"))
        return self.win.chat

    def allow_full(self):
        chat = self.win.chat
        chat.session.access.select("full", chat.session.cwd, confirmed=True)
        chat.refresh_access()
        self.assertEqual(modes.mode_for(chat), "full")

    def test_first_full_access_writer_does_not_block_four_auto_output_chats(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        pages = []
        for i in range(5):
            if pages:
                w.new()
            if i == 0:
                self.allow_full()
            self.start(f"Build page {i}")
            self.assertIsInstance(w.prompt, ToolPrompt)
            pages.append(w.chat)
        self.assertEqual(len(w.writers.active), 5)
        self.assertFalse(w.writers.pending)
        self.assertEqual(len({p.session.workdir for p in pages}), 5)
        self.assertEqual(len(self.turns("claude")), 5)
        self.assertEqual([p.session.pool.full_access for p in pages], [True, False, False, False, False])
        self.assertTrue(pages[0].prompt.repeat.isHidden())
        with self.assertRaises(TimeoutError), file_lock(workspace_lock(self.project), 0):
            self.fail("The workspace must still have a cross-process lock.")
        for p in pages:
            self.assert_dot(p, "waitingDot")
            self.assertFalse(p.session.cancel.is_set())
            p.prompt.yes.click()
        self.wait(lambda: not w.has_work() and not w.bus.callbacks)
        self.assertTrue(all(p.session.journal.state == "done" for p in pages))
        self.assertEqual(sum(p.unread for p in pages), 4)
        self.assertFalse(w.writers.active or w.writers.pending)

    def test_two_full_access_private_writers_delay_their_parent_project(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        self.allow_full()
        first = self.start("First page")
        w.new()
        self.allow_full()
        second = self.start("Second page")
        self.assertEqual(len(w.writers.active), 2)
        w.new()
        self.allow_full()
        direct = self.start("Edit the shared project", "current")
        self.assertEqual(direct.state, "queued")
        first.prompt.no.click()
        self.wait_for_chat(first)
        self.assertEqual(direct.state, "queued")
        second.prompt.yes.click()
        self.wait(lambda: direct.prompt is not None)
        self.assertEqual(direct.session.workdir, str(self.project.resolve()))
        self.assertEqual(len(self.turns("claude")), 3)
        direct.prompt.yes.click()
        self.idle()
        self.assertEqual([r["permission"] for r in self.calls() if "permission" in r], ["deny","allow","allow"])

    def assert_dot(self, chat, name):
        rows = self.win.recents
        row = rows.itemWidget(rows.show_rows[chat.key])
        self.assertEqual([dot.objectName() for dot in row.findChildren(QFrame)
                          if dot.objectName().endswith("Dot")], [name] if name else [])
        self.assertFalse(any(label.objectName() in ("navMuted", "navWarn") for label in row.findChildren(QLabel)))

    def open_row(self, chat):
        rows = self.win.recents
        item = rows.show_rows[chat.key]
        rows.scrollToItem(item)
        QTest.mouseClick(rows.viewport(), Qt.MouseButton.LeftButton, pos=rows.visualItemRect(item).center())
        self.assertIs(self.win.chat, chat)

    def test_approve_another_chat_without_losing_an_unsubmitted_draft(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        request = self.start("Check the project")
        w.new()
        draft = w.chat
        draft.composer.editor.setPlainText("Do not submit this draft")
        self.open_row(request)
        self.assertFalse(self.dialog.called)
        self.assertIn(draft.key, w.recents.show_rows)
        self.assertNotIn("Do not submit", w.recents.records[draft.key]["title"])
        self.assert_dot(draft, None)
        request.prompt.yes.click()
        self.open_row(draft)
        self.wait(lambda: not w.has_work() and not w.bus.callbacks)
        self.assertIsNone(request.lane)
        self.assertEqual(w.composer.editor.toPlainText(), "Do not submit this draft")
        self.assert_dot(request, "unreadDot")
        self.open_row(request)
        self.assert_dot(request, None)
        self.state()
        self.send("Summarize the result")
        self.idle()
        self.assertEqual(len(self.turns()), 2)
        self.open_row(draft)
        self.assertEqual(w.composer.editor.toPlainText(), "Do not submit this draft")

    def test_five_live_chats_across_folders_can_be_stopped_individually(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        pages = [self.start("First")]
        for label in ("Second", "Third", "Fourth"):
            w.fresh.click()
            pages.append(self.start(label))
        other = self.tmp / "other"
        other.mkdir()
        w.new(folder=str(other))
        pages.append(self.start("Fifth"))
        self.assertTrue(all(page.prompt is not None for page in pages))
        self.assertEqual(len({page.session.workdir for page in pages}), 5)
        for page in pages:
            self.assert_dot(page, "waitingDot")
        self.open_row(pages[1])
        self.assertEqual(w.session.cwd, str(self.project.resolve()))
        w.stop()
        self.wait_for_chat(pages[1])
        self.assert_dot(pages[1], None)
        others = [page for page in pages if page is not pages[1]]
        self.assertTrue(all(page.busy and page.prompt is not None for page in others))
        self.open_row(pages[-1])
        self.assertEqual(w.session.cwd, str(other.resolve()))
        w.prompt.yes.click()
        self.wait_for_chat(pages[-1])
        self.assertEqual(pages[-1].session.journal.state, "done")
        self.assertEqual(len(w.writers.active), 3)
        w.close()
        self.wait(lambda: w.bus.closed)
        self.assertFalse(w.writers.active or w.writers.pending)

    def test_close_immediately_after_a_reply_keeps_the_unread_marker(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        page = self.start("Hidden response")
        w.new()
        release = threading.Event()
        w.bus.lane.submit(release.wait, 60)
        try:
            page.prompt.yes.click()
            self.wait(lambda: page.unread)
            w.close()
            self.assertTrue(w.bus.closed)
        finally:
            release.set()
        w.bus.lane.shutdown(wait=True)
        rows = Archive(self.config, self.project).list()
        self.assertTrue(next(r for r in rows if r["id"] == page.key).get("unread"))

    def test_running_chat_can_open_a_saved_chat_in_a_collapsed_group(self):
        self.state(claude={"mode": "ask"})
        sid = seed(self.config, self.project, "Archived").sid
        lib = Library(self.config, self.project)
        group = lib.save_group("Apps", [sid])
        lib.change_group(group, collapsed=True)
        w = self.launch("claude")
        w.resize(1080, 715)
        running = self.start("New app")
        prompt = running.prompt
        self.assertTrue(w.nav.isVisible())
        self.assertNotIn(sid, w.recents.show_rows)
        version = w.organization.version
        w.recents.choose(w.recents.show_rows[group])
        self.wait(lambda: w.organization.version > version and sid in w.recents.show_rows)
        self.assertEqual(running.state, "running")
        self.assertIs(w.prompt, prompt)
        w.recents.choose(w.recents.show_rows[sid])
        self.wait(lambda: w.state == "idle")
        self.assertEqual(w.active_id, sid)
        self.open_row(running)
        self.assertIs(w.prompt, prompt)
        prompt.yes.click()
        self.idle()
        self.assertFalse(w.organization.groups[group]["collapsed"])

    def test_concurrent_writers_permissions_drafts_and_unread(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        w.composer.access.pick("manual")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        first = self.start("First isolated app")
        self.assertIsInstance(first.prompt, ToolPrompt)
        first.composer.editor.setPlainText("Unsent follow-up for A")
        self.assertTrue(w.fresh.isEnabled() and w.recents.isEnabled())
        w.fresh.click()
        self.assertEqual(modes.mode_for(w), "auto")
        self.assertFalse(w.composer.editor.toPlainText())
        second = self.start("Second isolated app")
        self.assertIsInstance(second.prompt, ToolPrompt)
        self.assertNotEqual(first.active_id, second.active_id)
        self.assertNotEqual(first.session.workdir, second.session.workdir)
        self.assertEqual(len(self.turns()), 2)
        self.assert_dot(first, "waitingDot")
        self.assert_dot(second, "waitingDot")
        with self.assertRaises(TimeoutError), file_lock(workspace_lock(self.project), 0):
            self.fail("The parent workspace must remain protected.")
        w.recents.choose(w.recents.show_rows[first.key])
        self.assertIs(w.chat, first)
        self.assertEqual(modes.mode_for(w), "manual")
        self.assertEqual(w.composer.editor.toPlainText(), "Unsent follow-up for A")
        first.prompt.no.click()
        w.restore(second.key)
        self.wait_for_chat(first)
        self.assertIs(w.prompt, second.prompt)
        self.assert_dot(first, "unreadDot")
        with self.assertRaises(TimeoutError), file_lock(workspace_lock(self.project), 0):
            self.fail("The second writer still owns the project lease.")
        second.prompt.yes.click()
        self.idle()
        self.assert_dot(second, None)
        self.assertEqual([r["permission"] for r in self.calls() if "permission" in r], ["deny", "allow"])
        w.restore(first.key)
        self.idle()
        self.assertIs(w.chat, first)
        self.assert_dot(first, None)
        self.assertEqual(w.composer.editor.toPlainText(), "Unsent follow-up for A")
        self.assertFalse(any(r.get("unread") for r in Archive(self.config, self.project).list()))
        with file_lock(workspace_lock(self.project), 0):
            pass

    def test_only_direct_chats_at_the_same_path_can_pass_each_other(self):
        writers, started = Writers(), []
        child = self.project / "nested"
        child.mkdir()
        self.assertTrue(writers.submit(1, self.project, lambda: started.append(1), shared=True))
        self.assertTrue(writers.submit(2, child / "..", lambda: started.append(2), shared=True))
        self.assertFalse(writers.submit(3, child, lambda: started.append(3), shared=True))
        self.assertFalse(writers.submit(4, self.project, lambda: started.append(4), shared=True))
        self.assertFalse(writers.claim(object(), child))
        self.assertEqual(started, [1, 2])
        writers.finish(3)  # Cancelling the nested job frees its place immediately.
        self.assertEqual(started, [1, 2, 4])
        self.assertFalse(writers.submit(5, self.project, lambda: started.append(5), shared=False))
        for page in (1, 2, 4):
            writers.finish(page)
        self.assertEqual(started, [1, 2, 4, 5])
        self.assertFalse(writers.submit(6, self.project, lambda: started.append(6), shared=True))
        writers.finish(5)
        self.assertEqual(started[-1], 6)

    def test_same_project_chats_keep_independent_approvals_and_hold_the_lease_until_both_finish(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        first = self.start("First project edit", "current")
        w.new()
        self.allow_full()
        w.composer.provider.select_choice(("claude", "claude-opus-9-9"))
        second = self.start("Second project edit", "current")
        self.assertIsInstance(first.prompt, ToolPrompt)
        self.assertIsInstance(second.prompt, ToolPrompt)
        self.assertIsNot(first.prompt, second.prompt)
        self.assertNotEqual(first.key, second.key)
        self.assertEqual(first.session.workdir, second.session.workdir)
        self.assertEqual([p.session.pool.full_access for p in (first, second)], [False, True])
        self.assertIn("병렬 작업", w.sharing.text())
        self.assertEqual(len(self.turns()), 2)
        self.assertFalse(w.writers.claim(object(), self.project))
        w.restore(first.key)
        w.stop()
        self.wait_for_chat(first)
        self.assertIsInstance(second.prompt, ToolPrompt)
        self.assertFalse(second.session.cancel.is_set())
        self.assertEqual(w.sharing.text(), "")
        self.assertFalse(w.writers.claim(object(), self.project))
        with self.assertRaises(TimeoutError), file_lock(workspace_lock(self.project), 0):
            self.fail("Stopping the first chat must not release the second chat's lock.")
        w.restore(second.key)
        second.prompt.yes.click()
        self.idle()
        self.assertEqual(second.session.journal.state, "done")
        self.assertFalse(w.writers.active or w.writers.pending)
        with file_lock(workspace_lock(self.project), 0):
            pass

    def test_parallel_file_keeps_its_history_but_is_not_offered_for_deletion(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        first = self.start("Wait for approval", "current")
        self.assertIsInstance(first.prompt, ToolPrompt)
        self.state(claude={"mode": "desktop-copy"})
        w.new()
        second = self.start("Create a page", "current")
        self.assertEqual((first.state, second.state), ("running", "idle"))
        name = "자기소개.html"
        self.assertTrue((self.project / name).is_file())
        self.assertIn(name, [Path(path).name for path in second.session.capture[-1]["files"]])
        first.prompt.no.click()
        self.wait_for_chat(first)
        files = Removal(self.config, self.project).preview(second.key).files
        page = next(file for file in files if file.name == name)
        self.assertFalse(page.enabled)
        self.assertEqual(page.reason, UNCERTAIN)

    def test_two_auto_meetings_in_the_same_project_can_finish_in_reverse_order(self):
        self.state(**{name: {"text": f"idea-{name}\nREPLY: none"} for name in PROVIDERS})
        w = self.launch(*PROVIDERS)
        first = w.chat
        reviewing, release = threading.Event(), threading.Event()
        original = meeting.Conference.round

        def pause_first(panel, phase, prompts):
            if phase == "review" and panel.session is first.session:
                reviewing.set()
                release.wait(40)
            return original(panel, phase, prompts)

        with patch.object(meeting.Conference, "round", pause_first):
            try:
                w.composer.provider.select_choice(team.MEETING)
                self.send("Discuss topic A")
                self.wait(reviewing.is_set)
                w.new()
                second = w.chat
                w.composer.provider.select_choice(team.MEETING)
                self.send("Discuss topic B")
                self.wait(lambda: second.state in ("idle", "queued"))
                self.assertEqual(second.state, "idle")
                self.assertEqual(second.session.journal.state, "done")
                self.assertEqual(first.state, "running")
                self.assertEqual(first.session.workdir, second.session.workdir)
                self.assertNotEqual(first.key, second.key)
                self.assertEqual([modes.mode_for(page) for page in (first, second)], ["auto", "auto"])
            finally:
                release.set()
            self.wait(lambda: not w.has_work())
        for page, request in ((first, "Discuss topic A"), (second, "Discuss topic B")):
            saved = Archive.read(page.session)[0]
            self.assertEqual([r["request"] for r in saved], [request])
            self.assertEqual(len(saved[0]["helpers"]), 6)
        self.assertEqual(len(self.turns()), 14)

    def test_waiting_private_folder_keeps_its_place_and_cancelling_the_queue_does_not_start_it(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        first = self.start("First project edit", "current")
        self.assertIsInstance(first.prompt, ToolPrompt)
        w.new()
        second = self.start("Next edit in a private folder")
        self.assertEqual(second.state, "queued")
        self.assertTrue(second.composer.editor.isVisible())
        self.assert_dot(second, None)
        w.new()
        third = self.start("Cancel this edit", "current")
        self.assertEqual(third.state, "queued")
        self.assertEqual(len(self.turns()), 1)
        self.escape()
        self.assertFalse(third.busy)
        w.restore(first.key)
        w.prompt.yes.click()
        self.wait(lambda: second.prompt is not None)
        self.assertEqual(len(self.turns()), 2)
        self.assertEqual(first.session.journal.state, "done")
        self.assertIsNone(w.prompt)
        w.restore(second.key)
        self.assertIs(w.chat, second)
        w.stop()
        self.idle()
        self.assertEqual(first.session.journal.state, "done")
        self.assertFalse(w.writers.active or w.writers.pending)
        self.assertEqual(len(self.turns()), 2)

    def test_background_completion_is_read_only_after_opening_the_chat(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        first = self.start("First app")
        sid = first.key
        first.prompt.yes.click()
        w.new()
        self.idle()
        self.assert_dot(first, "unreadDot")
        w.close()
        w = self.launch()
        self.assertTrue(w.recents.records[sid].get("unread"))
        w.restore(sid)
        self.idle()
        self.assertFalse(w.recents.records[sid].get("unread"))
        self.assertEqual(len(self.turns()), 1)

    def test_new_during_planning_stays_separate_and_close_cancels_every_worker(self):
        self.state(claude={"mode": "ask"})
        w = self.launch("claude")
        self.private_folder()
        self.send("First page")
        a = w.chat
        self.assertEqual(a.state, "planning")
        w.new()
        self.assertIsNot(a, w.chat)
        self.assertIn(a.key, w.recents.show_rows)
        b = self.start("Second page")
        self.wait(lambda: a.prompt is not None)
        self.assertIsNot(a.prompt, b.prompt)
        self.dialog.reset_mock()
        w.close()
        self.wait(lambda: w.bus.closed)
        self.dialog.assert_not_called()
        for page in (a, b):
            page.lane.shutdown(wait=True)
        self.assertFalse(any(p.session.retryable for p in (a, b)))
        self.assertTrue(all(p.session.cancel.is_set() for p in (a, b)))
        self.assertFalse(any(row.get("permission") == "allow" for row in self.calls()))
        self.assertFalse(w.writers.active or w.writers.pending)
