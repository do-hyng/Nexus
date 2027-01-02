"""Exercise the desktop's actual menu, list, dialogs and asynchronous callbacks, offline."""
import time
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QLabel, QMenu, QPushButton, QScrollArea

from nexus_desktop.tests import test_desktop as td
from nexus_desktop.tests.test_library import seed
from nexus_desktop.engine import Archive
from nexus_desktop.library import Library
from nexus_desktop.organize import DeleteDialog, GroupDialog, RenameDialog
from nexus_desktop.outputs import Candidate, MISSING, MODIFIED, Preview, Removal
from nexus_desktop.visuals import PathText, Question
from nexus_terminal.config import ConfigError
from nexus_terminal.providers import Result
from nexus_terminal.sessions import seal


def intercept(cls, run, module="window"):
    # Exercise the real widgets without replacing methods on Qt's native types.
    class TestWidget(cls):
        def exec(self, *args):
            return run(self, *args)
    if cls is Question:
        TestWidget.ask = td.ASK  # the fixture answers every question itself
    return patch("nexus_desktop." + module + "." + cls.__name__, TestWidget)


class RecentTests(td.DesktopFixture):
    def setup_threads(self):
        self.one = seed(self.config,self.project,"프로젝트 화면").sid
        self.two = seed(self.config,self.project,"프로젝트 문서").sid
        self.archive = Archive(self.config, self.project)
        self.lib = Library(self.config, self.project)

    def key(self, sid, shortcut, modifiers=Qt.KeyboardModifier.NoModifier):
        recent = self.win.recents
        recent.setCurrentItem(recent.show_rows[sid])
        recent.setFocus()
        QTest.keyClick(recent, shortcut, modifiers)
        self.idle()

    def click_row(self, key):
        recent = self.win.recents
        td.QT.processEvents()
        item = recent.show_rows[key]
        recent.scrollToItem(item)
        td.QT.processEvents()
        widget = recent.itemWidget(item)
        target = widget.childAt(widget.rect().center()) or widget
        center = target.mapTo(recent.viewport(), target.rect().center())
        self.assertEqual(recent.itemAt(center), item)
        QTest.mouseClick(target, Qt.MouseButton.LeftButton)
        self.idle()

    def test_bad_status_or_date_in_one_row_does_not_hide_another_chat(self):
        self.setup_threads()
        self.lib.thread(self.two, pinned=True)
        with self.lib.journal.connect(True) as db:
            db.execute("UPDATE sessions SET state='unknown' WHERE id=?", (self.one,))
        w = self.launch()
        self.assertIn(self.two, w.recents.show_rows)
        with self.assertRaises(ConfigError):
            self.lib.journal.load(self.one)
        with self.lib.journal.connect(True) as db:
            db.execute("UPDATE sessions SET state='done', updated='broken' WHERE id=?", (self.one,))
        w.reload_list()
        self.idle()
        self.click_row(self.two)
        self.assertEqual(w.active_id, self.two)
        self.assertIn(self.one, w.recents.show_rows)

    def test_unreadable_groups_leave_chats_available_and_the_record_untouched(self):
        self.setup_threads()
        group = self.lib.save_group("Design", [self.one])
        self.lib.thread(self.two, pinned=True)
        with self.lib.journal.connect(True) as db:
            saved = db.execute("SELECT body FROM desktop_sidebar").fetchone()[0]
            db.execute("UPDATE desktop_sidebar SET body=?", (b"broken",))
        w = self.launch(language="en")
        self.assertEqual(set(w.recents.show_rows), {self.one, self.two})
        self.assertIn("groups", w.notice_label.text())
        self.assertFalse(any(r["group"] or r["pinned"] for r in w.entries))
        self.click_row(self.one)
        self.assertEqual(w.active_id, self.one)
        with self.assertRaises(ConfigError):
            self.lib.thread(self.one, title="Replace")
        with self.lib.journal.connect(True) as db:
            self.assertEqual(db.execute("SELECT body FROM desktop_sidebar").fetchone()[0], b"broken")
            db.execute("UPDATE desktop_sidebar SET body=?", (saved,))
        w.reload_list()
        self.idle()
        self.assertIn(group, w.organization.groups)
        self.assertTrue(w.organization.threads[self.two]["pinned"])

    def test_a_damaged_label_cannot_hide_other_chats_or_be_replaced_by_a_pin(self):
        self.setup_threads()
        self.lib.thread(self.one, title="Design")
        damaged = seal({"scope": self.lib.journal.scope, "v": 1, "groups": {}, "threads": {self.one: None}})
        with self.lib.journal.connect(True) as db:
            db.execute("UPDATE desktop_sidebar SET body=?", (damaged,))
        w = self.launch()
        self.assertEqual(set(w.recents.show_rows), {self.one, self.two})
        self.assertIn("그룹 없이", w.notice_label.text())
        with self.assertRaises(ConfigError):
            self.lib.thread(self.two, pinned=True)

    def test_create_group_via_button_fold_search_and_open(self):
        self.setup_threads()
        w = self.launch()

        def edit(dlg):
            self.assertFalse(dlg.apply.isEnabled())
            dlg.name.setText("일정 관리")
            self.assertTrue(dlg.apply.isEnabled())
            dlg.controls[self.one][0].click()
            dlg.query.setText("문서")
            self.assertTrue(dlg.controls[self.one][1].isHidden())
            dlg.controls[self.two][0].click()
            self.assertEqual(set(dlg.members()),{self.one,self.two})
            dlg.apply.click()
            return dlg.result()

        with intercept(GroupDialog, edit):
            w.create_group.click()
            self.idle()
        gid = next(iter(w.organization.groups))
        self.assertEqual(set(w.recents.show_rows),{gid,self.one,self.two})
        self.click_row(gid)
        self.assertEqual(set(w.recents.show_rows), {gid})
        w.search.setText("일정")
        self.assertEqual(set(w.recents.show_rows), {gid, self.one, self.two})
        w.search.setText("화면")
        self.assertEqual(set(w.recents.show_rows), {gid, self.one})
        w.search.clear()
        self.click_row(gid)
        self.click_row(self.one)
        self.assertEqual(w.active_id, self.one)
        self.assertFalse(self.archive.index()[1].groups[gid].get("collapsed"))
        self.assertFalse(self.calls())

    def test_rename_shortcuts_pin_independently_and_restart(self):
        self.setup_threads()
        gid = self.lib.save_group("진행 중",[self.one])
        w = self.launch()
        def rename(dlg):
            self.assertEqual(dlg.name.text(),"프로젝트 화면")
            dlg.name.setText("개발 버전")
            dlg.apply.click()
            return dlg.result()
        with intercept(RenameDialog, rename):
            self.key(self.one,Qt.Key.Key_F2)
        self.assertEqual(w.recents.records[self.one]["title"],"개발 버전")
        self.key(self.one, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
        self.key(gid, Qt.Key.Key_P, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(list(w.recents.show_rows), [self.one,gid,self.two])
        self.assertEqual(w.recents.records[self.one]["group"],gid)
        self.assertTrue(w.organization.groups[gid]["pinned"])
        self.assertEqual(w.entries[0]["id"],self.two)
        w.close()
        reopened = self.launch()
        self.assertEqual(list(reopened.recents.show_rows),[self.one,gid,self.two])
        self.assertTrue(reopened.recents.records[self.one]["pinned"])
        self.assertEqual(reopened.recents.records[self.one]["title"],"개발 버전")
        self.assertTrue(reopened.organization.groups[gid]["pinned"])

    def test_menu_on_other_row_moves_only_the_selected_chat(self):
        self.setup_threads()
        gid = self.lib.save_group("A & B",[])
        w = self.launch()
        self.click_row(self.one)
        menu_button = w.recents.itemWidget(w.recents.show_rows[self.two]).findChild(QPushButton)
        def choose(menu, pos):
            sub = next(a.menu() for a in menu.actions() if a.text()=="그룹으로 이동")
            return next(a for a in sub.actions() if "&&" in a.text())
        with intercept(QMenu, choose, "recent"):
            menu_button.click()
            self.idle()
        self.assertEqual(w.active_id,self.one)
        self.assertEqual(w.recents.records[self.two]["group"],gid)
        self.assertIsNone(w.recents.records[self.one]["group"])
        with intercept(Question, lambda _: True):
            w.conversation_action("dissolve",gid)
            self.idle()
        self.assertEqual(w.organization.groups,{})
        self.assertEqual({r["id"] for r in w.entries},{self.one,self.two})
        self.assertFalse(self.calls())

    def test_cancel_deletion_then_only_delete_active_chat_preserving_draft(self):
        self.setup_threads()
        w = self.launch()
        self.click_row(self.one)
        editor=w.composer.editor
        editor.setPlainText("보내지 않은 입력")
        def cancel(dlg):
            self.assertEqual(dlg.preview.sid, self.one)
            self.assertTrue(dlg.only.isChecked())
            self.assertFalse(dlg.both.isEnabled())
            self.assertFalse(dlg.apply.isDefault())
            dlg.reject()
            return dlg.result()
        with intercept(DeleteDialog, cancel):
            self.key(self.one, Qt.Key.Key_Delete)
        self.assertEqual(w.active_id, self.one)
        self.assertEqual(len(w.entries),2)
        self.assertTrue(w.deletion.isHidden())
        with intercept(DeleteDialog, lambda _: QDialog.DialogCode.Accepted):
            self.key(self.one, Qt.Key.Key_Delete)
        self.assertIsNone(w.active_id)
        self.assertTrue(w.deletion.isVisible())
        self.assertIn("대화만 삭제", w.deletion.message.text())
        self.assertEqual(editor.toPlainText(),"보내지 않은 입력")
        self.assertTrue(w.start.isVisible())
        self.assertFalse(w.thread_area.isVisible())
        self.assertEqual(set(w.recents.show_rows),{self.two})
        self.assertEqual([r["id"] for r in self.archive.list()],[self.two])
        self.assertFalse(self.calls())


    def test_written_files_toggle_and_commit_only_checked_in_actual_callback(self):
        w = self.launch("claude")
        w.save(lambda d: td.edit_preferences(d, history=False))
        project = self.project
        output = project/"demo.exe"
        kept = project/"source.py"
        base = project/"existing.txt"
        hint = project/"guide.md"
        base.write_text("before")
        def write(stage,*args,**kwargs):
            if stage.write:
                time.sleep(.02)
                for f in output, kept, base, hint:
                    f.write_bytes(b"inert temporary test")
                return Result(True,text="작업 완료 [설명서](guide.md)",files=[str(output), "source.py","existing.txt"])
            return Result(True,text="ok")
        with patch.object(w.session.pool, "run", side_effect=write):
            self.send("코드 작성")
            self.idle()
        sid = w.active_id
        self.assertIsNotNone(sid)
        plan = Removal(self.config,project).preview(sid)
        self.assertEqual({item.name for item in plan.files if item.enabled}, {"demo.exe","source.py","guide.md"})
        self.assertTrue(any(item.manual for item in plan.files))
        with w.session.journal.connect() as db:
            self.assertFalse(Archive.exists(db))
        def choose(dlg):
            self.assertFalse(dlg.apply.isDefault())
            self.assertTrue(dlg.only.isChecked())
            self.assertEqual(dlg.selected(),())
            dlg.both.click()
            self.assertEqual(set(dlg.selected()),{"demo.exe","source.py"})
            dlg.clear.click()
            self.assertFalse(dlg.apply.isEnabled())
            dlg.confirmed.click()
            self.assertNotIn("guide.md",dlg.selected())
            checks = {file.name:check for file,check in dlg.checks.items()}
            dlg.pick_all.click()
            self.assertEqual(set(dlg.selected()), {"demo.exe","source.py","guide.md"})
            with intercept(Question,lambda _:False,"organize"):
                dlg.apply.click()
                self.assertNotEqual(dlg.result(),QDialog.DialogCode.Accepted)
            checks["guide.md"].click()
            checks["source.py"].click()
            dlg.only.click()
            self.assertEqual(dlg.selected(),())
            dlg.both.click()
            self.assertEqual(dlg.selected(),("demo.exe",))
            dlg.apply.click()
            return dlg.result()

        def move(path):
            self.assertEqual(path,output)
            path.rename(self.tmp/"bin-inert")
            return True
        with patch("nexus_desktop.outputs.recycle", side_effect=move) as move_file, intercept(DeleteDialog,choose):
            self.key(sid,Qt.Key.Key_Delete)
            self.assertEqual(move_file.call_count,1)
        self.assertTrue(w.deletion.isVisible())
        self.assertIn("파일 1개", w.deletion.message.text())
        self.assertTrue(w.notice.isHidden())
        self.assertIsNone(w.active_id)
        self.assertFalse(output.exists())
        self.assertTrue(kept.is_file() and base.is_file() and hint.is_file())
        self.assertTrue((self.tmp/"bin-inert").exists())
        self.assertEqual(w.entries,[])
        self.assertFalse(self.turns())

    def test_select_all_eligible_files_shows_size_and_confirms_manual_and_exported_files(self):
        w = self.launch()
        local = Candidate("page.html", (0, 0, 1024))
        outside = Candidate(str(self.tmp / "copy.html"), (1, 0, 1024), "외부 사본", True, True)
        indirect = tuple(Candidate(f"check/file-{i}.txt", (i, 0, 1024), "생성 경로 확인", True)
                         for i in range(272))
        files = (local, *indirect, outside, Candidate("gone.html", reason=MISSING),
                 Candidate("changed.txt", reason=MODIFIED))
        plan = Preview("scope", "example", 1, 0, files, "done", 0, False)
        dialog = DeleteDialog(w, "일괄 선택", plan)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dialog.resize(518, 600)
        dialog.show()
        QTest.qWait(20)
        self.assertFalse(dialog.pick_all.isVisible())
        self.assertEqual(dialog.selected(), ())
        dialog.both.click()
        QTest.qWait(20)
        self.assertTrue(dialog.pick_all.isVisible())
        self.assertEqual(dialog.selected(), (local.name,))
        QTest.mouseClick(dialog.pick_all, Qt.MouseButton.LeftButton)
        eligible = tuple(item.name for item in files if item.enabled)
        self.assertEqual(dialog.selected(), eligible)
        self.assertFalse(dialog.pick_all.isEnabled())
        # The entire list is reachable in one scroll region. The final decision
        # stays outside it, even when the descriptive text wraps.
        dialog.resize(dialog.minimumSize())
        QTest.qWait(20)
        area, = dialog.findChildren(QScrollArea)
        self.assertGreater(area.verticalScrollBar().maximum(), 0)
        self.assertEqual(area.horizontalScrollBar().maximum(), 0)
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        QTest.qWait(20)
        self.assertFalse(dialog.checks[outside].visibleRegion().isEmpty())
        self.assertTrue(dialog.rect().contains(dialog.apply.geometry()))
        self.assertLess(area.geometry().bottom(), dialog.apply.y())
        area.verticalScrollBar().setValue(0)
        for part in ("274/274개", "274.0 KB", "보호 1개", "삭제됨 1개"):
            self.assertIn(part, dialog.summary.text())
        dialog.confirmed.click()
        self.assertEqual(dialog.selected(), (local.name,))
        dialog.clear.click()
        self.assertFalse(dialog.apply.isEnabled())
        self.assertEqual(dialog.selected(), ())
        dialog.pick_all.click()
        dialog.only.click()
        self.assertFalse(dialog.clear.isVisible())
        self.assertEqual(dialog.selected(), ())
        dialog.both.click()
        self.assertEqual(dialog.selected(), eligible)

        def decline(question):
            self.assertTrue(question.cancel.isDefault() and not question.apply.isDefault())
            asked, detail = [item.text() for item in question.findChildren(QLabel)]
            self.assertIn("274개", asked)
            self.assertIn("273개", detail)
            self.assertIn("작업 폴더 밖", detail)
            names = [item.toPlainText() for item in question.lines.findChildren(PathText)]
            self.assertEqual(names[0], outside.name)
            self.assertEqual(set(names), set(eligible) - {local.name})
            return False

        with intercept(Question, decline, "organize"):
            dialog.apply.click()
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.selected(), eligible)
        with intercept(Question, lambda _: True, "organize"):
            dialog.apply.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertEqual(dialog.selected(), eligible)
        self.assertFalse(self.calls())

    def test_select_all_on_legacy_manual_only_preview_requires_opt_in(self):
        w = self.launch()
        files = (Candidate("a.bin", (1, 1, 1 << 30), "이전 파일", True),)
        dialog = DeleteDialog(w, "기존 파일", Preview("scope", "example", 1, 0, files, "done", 0, True))
        dialog.both.click()
        self.assertTrue(dialog.confirmed.isHidden())
        self.assertEqual(dialog.selected(), ())
        self.assertFalse(dialog.apply.isEnabled())
        dialog.pick_all.click()
        self.assertIn("1.0 GB", dialog.summary.text())
        self.assertTrue(dialog.apply.isEnabled())
        dialog.clear.click()
        self.assertFalse(dialog.apply.isEnabled())
        dialog.reject()

    def test_long_external_filename_wraps_without_changing_the_selected_path(self):
        w = self.launch()
        path = str(self.tmp / ("report-" + "x" * 156 + ".html"))
        file = Candidate(path, (1, 0, 2048), "외부 사본", True, True)
        gone = Candidate("missing-" + "y" * 156 + ".html", reason=MISSING)
        plan = Preview("scope", "example", 1, 0, (file, gone), "done", 0, False)
        dialog = DeleteDialog(w, "Example", plan)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        dialog.show()
        dialog.both.click()
        dialog.pick_all.click()
        for width in (518, 950, 518):
            dialog.resize(width, 500)
            QTest.qWait(30)
            area = dialog.findChild(QScrollArea)
            self.assertEqual(area.horizontalScrollBar().maximum(), 0)
            name = next(t for t in dialog.findChildren(PathText) if t.toPlainText() == path)
            missing = next(t for t in dialog.findChildren(PathText) if t.toPlainText() == gone.name)
            self.assertTrue(missing.document().defaultFont().strikeOut())
            self.assertFalse(name.document().defaultFont().strikeOut())
            name.selectAll()
            self.assertEqual(name.textCursor().selectedText(), path)
            self.assertEqual(name.verticalScrollBar().maximum(), 0)
            self.assertEqual(dialog.selected(), (path,))
        dialog.reject()

    def test_delete_non_active_does_not_change_editor_or_open_session(self):
        self.setup_threads()
        w = self.launch()
        self.click_row(self.one)
        editor=w.composer.editor
        editor.setPlainText("임시 입력")
        w.tell("열린 대화에 남아 있는 경고")
        with intercept(DeleteDialog,lambda _:QDialog.DialogCode.Accepted):
            self.key(self.two,Qt.Key.Key_Delete)
        self.assertEqual(w.active_id,self.one)
        self.assertEqual(w.session.journal.sid,self.one)
        self.assertTrue(w.deletion.isVisible())
        self.assertTrue(w.hint.isVisible())
        self.assertTrue(w.notice.isVisible())
        self.assertEqual(w.notice_label.text(), "열린 대화에 남아 있는 경고")
        self.assertEqual(editor.toPlainText(),"임시 입력")
        self.assertEqual(set(w.recents.show_rows),{self.one})
        self.assertTrue(w.thread_area.isVisible())
        self.assertFalse(self.calls())

    def test_failed_removal_keeps_chat_and_successful_retry_removes_its_warning(self):
        self.setup_threads()
        w = self.launch()
        self.click_row(self.one)
        w.composer.editor.setPlainText("저장되지 않은 입력")
        with intercept(DeleteDialog, lambda d: QDialog.DialogCode.Accepted):
            with patch.object(Removal, "commit", side_effect=ConfigError("다른 창에서 사용 중입니다.")):
                self.key(self.two, Qt.Key.Key_Delete)
            self.assertTrue(w.notice.isVisible())
            self.assertIn("다른 창", w.notice_label.text())
            self.assertTrue(w.deletion.isHidden())
            self.assertEqual(set(w.recents.show_rows), {self.one, self.two})
            self.key(self.two, Qt.Key.Key_Delete)
        self.assertTrue(w.notice.isHidden())
        self.assertEqual(w.notice_label.text(), "")
        self.assertTrue(w.deletion.isVisible())
        self.assertEqual(w.active_id, self.one)
        self.assertEqual(w.composer.editor.toPlainText(), "저장되지 않은 입력")
        self.assertEqual(set(w.recents.show_rows), {self.one})

    def test_delete_key_escape_and_enter_cancel_with_native_dialog(self):
        self.setup_threads()
        w = self.launch()
        plan = Removal(self.config,self.project).preview(self.one)
        from PySide6.QtCore import QTimer
        for shortcut in [Qt.Key.Key_Escape,Qt.Key.Key_Return]:
            dialog = DeleteDialog(w,"취소 확인",plan)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen,True)
            QTimer.singleShot(30,dialog,lambda:QTest.keyClick(dialog,shortcut))
            QTimer.singleShot(1200,dialog,dialog.reject)
            self.assertEqual(dialog.exec(),QDialog.DialogCode.Rejected)
            dialog.deleteLater()
        self.assertEqual(len(self.archive.list()),2)
