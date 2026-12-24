"""Exercise the app with offline workers, isolated user storage and a simulated recycle bin."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QDialog, QMessageBox

from nexus_desktop.engine import Archive
from nexus_desktop.organize import DeleteDialog
from nexus_desktop.outputs import Capture, EXISTING, INDIRECT, MODIFIED, OBSERVED, Removal
from nexus_desktop.tests.test_desktop import DesktopFixture, RequestOptions
from nexus_desktop.tests.test_library import seed
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal import scratch, workspace
from nexus_terminal.sessions import Journal, seal, unseal


class ConversationFolders(DesktopFixture):
    def setUp(self):
        super().setUp()
        self.recycled = self.tmp / "fake-recycle"
        self.recycled.mkdir()
        self.enterContext(patch("nexus_desktop.outputs.recycle", side_effect=self.recycle))
        self.state(claude={"mode": "workspace-test"})
        self.removal = Removal(self.config, self.project)

    def recycle(self, path):
        self.assertTrue(path.is_relative_to(self.project) and path.is_file())
        path.rename(self.recycled/path.name)
        return True

    def build(self):
        self.send("자기소개 웹페이지 제작", "code", difficulty="easy")
        self.idle()
        self.assertEqual(self.win.session.journal.state, "done", self.win.notice_label.text())
        area = Path(self.win.session.workdir)
        self.assertTrue((area/"self-intro"/"index.html").is_file())
        self.assertEqual(len(list((area/"self-intro-test").glob("*.png"))), 10)
        return area

    def test_cancelled_options_and_questions_are_side_effect_free(self):
        w = self.launch("claude")
        def decline(options):
            self.assertIsNone(options.layout_choice.currentData())
            options.layout_choice.pick("direct")
            return QDialog.DialogCode.Rejected
        with intercept(RequestOptions, decline):
            w.request_options()
        self.assertFalse(w.overrides)
        self.assertIsNone(w.active_id)
        self.assertEqual(list(self.project.iterdir()), [])
        self.send("안녕", "question")
        self.idle()
        self.assertEqual(list(self.project.iterdir()), [])
        self.assertTrue(w.session.journal.can_choose)
        area = self.build()
        self.assertTrue(workspace.NAME.fullmatch(area.parent.name))
        self.assertEqual(area.parent.parent, self.project)
        self.assertEqual(area.name, "output")

    def test_immediate_creates_and_sibling_screenshots_in_an_existing_project(self):
        journal = seed(self.config, self.project, "폴더 안에서 직접 작업")
        before = self.project / "self-intro"
        before.mkdir()
        old = before / "saved.txt"
        old.write_text("user file")
        with journal.own():
            scan = Capture(journal, self.project)
            (before / "index.html").write_text("created without waiting for a clock tick")
            shots = self.project / "self-intro-test"
            shots.mkdir()
            (shots / "mobile.png").write_bytes(b"test image")
            (self.project / "personal.png").write_bytes(b"unrelated")
            scan.finish({"ok": True, "files": ["self-intro/index.html", "self-intro/saved.txt"]})
        plan = self.removal.preview(journal.sid)
        names = {f.name: f for f in plan.files}
        self.assertEqual(names["self-intro/saved.txt"].reason, EXISTING)
        self.assertTrue(names["self-intro/index.html"].enabled)
        self.assertNotIn("personal.png", names)
        self.assertEqual(names["self-intro-test/mobile.png"].reason, INDIRECT)
        self.assertEqual(self.removal.commit(plan, [f.name for f in plan.files if f.enabled]), 2)
        self.assertFalse(shots.exists())
        self.assertEqual(old.read_text(), "user file")
        self.assertTrue((self.project / "personal.png").is_file())

    def test_no_profile_left_after_turn_and_same_output_after_hot_and_cold_resume(self):
        w = self.launch("claude")
        area = self.build()
        sid = w.active_id
        row = next(r for r in self.calls("claude") if "scratch" in r)
        worker = Path(row["scratch"])
        self.assertFalse((worker / "cdp-test").exists())
        self.assertTrue((worker / "scratch.tmp").is_file())
        self.assertFalse(Path(row["native_temp"]).is_relative_to(worker))
        self.assertEqual(scratch.sweep(), 0)
        self.assertEqual(self.build(), area)
        self.assertEqual(len({r["pid"] for r in self.turns("claude")}), 1)
        w.new()
        self.idle()
        self.assertFalse(worker.exists())
        self.assertTrue(area.exists())
        other = self.build()
        self.assertNotEqual(area, other)
        w.restore(sid)
        self.idle()
        self.assertEqual(w.session.workdir, str(area))
        self.assertEqual(self.build(), area)
        self.assertEqual(len(w.entries), 2)
        self.assertEqual(sum(i.enabled for i in self.removal.preview(sid).files), 11)
        self.assertEqual({str(area), str(other)}, {r["cwd"] for r in self.turns("claude")})

    def test_code_and_all_ten_unreported_screenshots_removed_with_verified_empty_directories(self):
        w = self.launch("claude")
        area = self.build()
        sid = w.active_id
        plan = self.removal.preview(sid)
        self.assertEqual(len(plan.files), 11)
        self.assertEqual(sum(item.reason == OBSERVED for item in plan.files), 10)
        self.assertTrue(all(item.enabled for item in plan.files))
        self.assertEqual(sum(not item.manual for item in plan.files), 1)
        checked = []
        def choose(box):
            self.assertEqual(box.selected(), ())
            box.both.click()
            self.assertEqual(len(box.selected()), 11)
            box.confirmed.click()
            self.assertEqual(len(box.selected()), 1)
            box.pick_all.click()
            self.assertEqual(len(box.selected()), 11)
            with intercept(QMessageBox, lambda _: QMessageBox.StandardButton.No, "organize"):
                box.apply.click()
                self.assertNotEqual(box.result(), QDialog.DialogCode.Accepted)
            with intercept(QMessageBox, lambda _: QMessageBox.StandardButton.Yes, "organize"):
                box.apply.click()
            checked.append(box.result())
            return box.result()
        with intercept(DeleteDialog, choose):
            w.confirm_removal(next(r for r in w.entries if r["id"] == sid))
            self.idle()
        self.assertEqual(checked, [QDialog.DialogCode.Accepted])
        self.assertEqual(len(list(self.recycled.iterdir())), 11)
        self.assertFalse(area.parent.exists())
        self.assertTrue(self.project.is_dir())
        self.assertEqual(Archive(self.config, self.project).list(), [])

    def test_manual_changes_unlisted_data_and_deselected_files_protect_their_ancestors(self):
        w = self.launch("claude")
        area = self.build()
        w.session.close()
        extra = area / "self-intro" / "mine.txt"
        extra.write_text("unrelated")
        selected_later = area / "self-intro-test" / "desktop-hero.png"
        changed = area / "self-intro-test" / "mobile-story.png"
        changed.write_text("user")
        preview = self.removal.preview(w.active_id)
        by_name = {Path(i.name).name: i for i in preview.files}
        self.assertNotIn(extra.name, by_name)
        self.assertEqual(by_name[changed.name].reason, MODIFIED)
        eligible = [i.name for i in preview.files if i.enabled and Path(i.name).name != selected_later.name]
        self.assertEqual(self.removal.commit(preview, eligible), 9)
        self.assertTrue(selected_later.is_file())
        self.assertEqual(extra.read_text(), "unrelated")
        self.assertEqual(changed.read_text(), "user")
        self.assertTrue(area.is_dir())

    def test_conversation_only_leaves_all_files_and_not_the_temp_folder(self):
        w = self.launch("claude")
        area = self.build()
        w.session.close()
        self.assertEqual(self.removal.commit(self.removal.preview(w.active_id)), 0)
        self.assertTrue((area / "self-intro" / "index.html").exists())
        self.assertEqual(len(list(area.rglob("*.png"))), 10)
        self.assertFalse((area.parent / ".nexus-tmp").exists())

    def test_legacy_session_safe_default_and_current_project_override(self):
        w = self.launch("claude")
        self.state(claude={"mode":"desktop-copy"})
        (self.project / "index.html").write_text("already here")
        self.send("기존 파일을 수정", "code", difficulty="easy")
        self.idle()
        self.assertEqual(Path(w.session.workdir), self.project)
        old = w.active_id
        w.new()
        self.idle()
        # Restore a v0.4.1 checkpoint, before the folder-choice fields existed.
        j = Journal(self.config, str(self.project))
        with j.connect(True) as db:
            body = unseal(db.execute("SELECT data FROM sessions WHERE id=?", (old,)).fetchone()[0])
            body.pop("output")
            body.pop("can_choose")
            db.execute("UPDATE sessions SET data=? WHERE id=?", (seal(body),old))
        w.restore(old)
        self.idle()
        self.assertFalse(w.session.journal.can_choose)
        self.assertEqual(Path(w.session.workdir), self.project)
        self.assertEqual((self.project / "index.html").read_text(), "already here")

    def test_replaced_result_folder_refuses_write_and_still_displays_history(self):
        w = self.launch("claude")
        area = self.build()
        sid = w.active_id
        w.new()
        self.idle()
        area.rename(area.parent / "preserved")
        area.mkdir()
        w.restore(sid)
        self.idle()
        calls = len(self.turns())
        self.send("새 페이지 추가", "code", difficulty="easy")
        self.idle()
        self.assertEqual(calls, len(self.turns()))
        self.assertEqual([], list(area.iterdir()))
        self.assertIn("결과물 폴더", w.notice_label.text())
        self.assertTrue(w.session.history)
