"""Offline conversation management and output-ownership tests."""
import os
import time
import unittest
from unittest.mock import patch

from nexus_desktop.engine import Archive
from nexus_desktop.library import Library
from nexus_desktop.outputs import Capture, Ineligible, Removal, relative, SHARED, MODIFIED, EXISTING
from nexus_terminal.config import ConfigError, file_lock
from nexus_terminal.sessions import Journal, workspace_lock, seal
from nexus_terminal.tests.test_nexus_terminal import Base


def seed(cfg, folder, title, answer=None, legacy=False):
    journal = Journal(cfg, folder)
    with journal.own():
        journal.rounds = 1
        journal.save("done", [(title, "완료")], None, {})
        body = {"request":title, "answers":[answer] if answer else []}
        if not legacy:
            body["outputs_version"] = 1
        Archive.record(journal,body)
    return journal


class LibraryTests(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(os.environ, self.env))
        self.archive = Archive(self.config, self.project)
        self.library = Library(self.config, self.project)
        self.rm = Removal(self.config, self.project)
        self.one = seed(self.config, self.project, "일정 기능")
        self.two = seed(self.config, self.project, "이어지는 작업")
        self.recycle = self.enterContext(patch("nexus_desktop.outputs.recycle", side_effect=self.to_bin))
        self.trash = self.tmp / "test-recovery"
        self.trash.mkdir()

    def to_bin(self, path):
        self.assertTrue(path.is_relative_to(self.project))
        self.assertTrue(path.is_file())
        self.assertFalse(path.is_symlink())
        path.rename(self.trash/path.name)
        return True

    def track(self, journal, outputs, reports=None, text="", success=True):
        with journal.own():
            snapshot = Capture(journal, self.project)
            time.sleep(.022)
            for name, value in outputs.items():
                path = self.project/name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(value.encode())
            snapshot.finish({"files": list(outputs) if reports is None else reports, "text": text, "ok": success})

    def test_group_rename_pin_and_search_metadata_survive_reload(self):
        sid = self.one.sid
        lib = self.library
        gid = lib.save_group("작업 모음", [sid, self.two.sid])
        lib.thread(sid, title="내 작업 이름", pinned=True)
        lib.change_group(gid, pinned=True, collapsed=True)
        rows, state = Archive(self.config,self.project).index()
        self.assertEqual([r["id"] for r in rows], [self.two.sid, sid])
        self.assertEqual(rows[1]["title"], "내 작업 이름")
        self.assertTrue(rows[1]["pinned"])
        self.assertEqual(rows[0]["group"], gid)
        self.assertTrue(state.groups[gid]["collapsed"])
        self.assertTrue(state.groups[gid]["pinned"])
        lib.save_group("다른 이름", [sid], gid)
        rows,state = self.archive.index()
        self.assertEqual(state.groups[gid]["title"], "다른 이름")
        self.assertIsNone(rows[0]["group"])
        self.assertTrue(rows[1]["pinned"])
        lib.thread(sid, title=None, pinned=False)
        self.assertEqual(self.archive.list()[1]["title"], "일정 기능")
        self.assertFalse(self.archive.list()[1]["pinned"])

    def test_move_and_dissolve_preserves_threads_and_pins(self):
        sid = self.one.sid
        g = self.library.save_group("A", [sid])
        other = self.library.save_group("B", [])
        self.library.thread(sid,group=other,pinned=True)
        self.library.change_group(other,dissolve=True)
        rows, state = self.archive.index()
        self.assertEqual(list(state.groups),[g])
        self.assertIsNone(rows[1]["group"])
        self.assertTrue(rows[1]["pinned"])
        self.assertEqual(len(rows),2)
        self.one.load(sid)
        self.assertFalse(self.recycle.called)

    def test_invalid_duplicate_and_stale_input(self):
        self.library.save_group("Calendar",[])
        with self.assertRaises(ConfigError):
            self.library.save_group("  calendar ",[self.one.sid])
        with self.assertRaises(ConfigError):
            self.library.save_group("  ",[])
        with self.assertRaises(ConfigError):
            self.library.thread(self.one.sid,title="new",version=0)
        with self.assertRaises(ConfigError):
            self.library.thread(self.one.sid,group="other")
        with self.assertRaises(ConfigError):
            self.library.thread("missing",pinned=True)

    def test_metadata_is_per_workspace_and_encrypted(self):
        secret = "대화별 분류 정보 보호"
        self.library.save_group(secret,[self.one.sid])
        self.library.thread(self.one.sid,title=secret,pinned=True)
        self.track(self.one, {"private-item.txt":"ok"})
        other = Archive(self.config,self.tmp)
        self.assertEqual(other.index()[0],[])
        self.assertEqual(other.index()[1].groups,{})
        if os.name == "nt":
            db=self.one.db.read_bytes()
            self.assertNotIn(secret.encode(),db)
            self.assertNotIn(b"private-item.txt",db)

    def test_only_history_removes_inbox_metadata_and_cli_recovery(self):
        sid = self.one.sid
        gid = self.library.save_group("묶음",[sid,self.two.sid])
        self.library.thread(sid,pinned=True)
        self.track(self.one,{"a.txt":"keep"})
        with self.one.connect(True) as c:
            c.execute("INSERT INTO inbox(sid,body,n) VALUES(?,?,1)",(sid,seal("q")))
        item=self.rm.preview(sid)
        self.assertEqual(item.pending,1)
        self.assertEqual(self.rm.commit(item),0)
        self.assertEqual((self.project/"a.txt").read_text(),"keep")
        with self.one.connect() as db:
            for table in ("desktop_outputs","inbox","desktop_turns"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table} WHERE sid=?",(sid,)).fetchone()[0],0)
        rows,state=self.archive.index()
        self.assertEqual([r["id"] for r in rows],[self.two.sid])
        self.assertEqual(rows[0]["group"],gid)
        self.assertNotIn(sid,state.threads)
        with self.assertRaises(ConfigError):
            self.one.load(sid)
        with self.assertRaises(ConfigError):
            with self.one.own():
                self.fail("deleted record resurrected")
        self.two.load(self.two.sid)

    def test_selective_app_and_source_removal_preserves_other_files(self):
        (self.project/"old.py").write_text("before")
        self.track(self.one,{"dist/demo.exe":"inert sample","script.py":"new","old.py":"after","keep.md":"ok"})
        preview=self.rm.preview(self.one.sid)
        blocked=[(t.name,t.reason) for t in preview.files if not t.enabled]
        self.assertEqual(blocked,[("old.py",EXISTING)])
        with self.assertRaises(ConfigError):
            self.rm.commit(preview,["old.py"])
        self.assertEqual(self.rm.commit(preview,["dist/demo.exe","script.py"]),2)
        for name in ("old.py","keep.md"):
            self.assertTrue((self.project/name).is_file())
        self.assertTrue((self.trash/"demo.exe").exists())
        self.assertTrue((self.trash/"script.py").exists())
        self.assertEqual(len(self.archive.list()),1)

    def test_repeated_own_edit_and_shared_conflict(self):
        path = "group/app.js"
        self.track(self.one,{path:"a"})
        self.track(self.one,{path:"b"})
        self.assertTrue(self.rm.preview(self.one.sid).files[0].enabled)
        self.track(self.two,{path:"c"})
        for j in (self.one,self.two):
            self.assertEqual(self.rm.preview(j.sid).files[0].reason,SHARED)
        self.rm.commit(self.rm.preview(self.two.sid))
        self.assertEqual(self.rm.preview(self.one.sid).files[0].reason,SHARED)

    def test_modified_by_user_before_later_execution_remains_protected(self):
        self.track(self.one,{"f.py":"first"})
        (self.project/"f.py").write_text("user")
        self.track(self.one,{"f.py":"latest"})
        f=self.rm.preview(self.one.sid).files[0]
        self.assertEqual(f.reason,MODIFIED)
        self.assertFalse(f.enabled)

    def test_modified_after_preview_invalidates_entire_selection(self):
        self.track(self.one,{"a.py":"first","b.py":"second"})
        plan=self.rm.preview(self.one.sid)
        p=self.project/"b.py"
        mtime=p.stat().st_mtime_ns
        p.write_bytes(b"other!")
        os.utime(p,ns=(mtime,mtime))
        with self.assertRaises(ConfigError):
            self.rm.commit(plan,["a.py","b.py"])
        self.assertFalse(self.recycle.called)
        self.assertTrue((self.project/"a.py").exists())
        self.assertEqual(len(self.archive.list()),2)
        self.assertFalse(next(f for f in self.rm.preview(self.one.sid).files if f.name=="b.py").enabled)

    def test_outside_links_ads_and_control_files_rejected(self):
        outside=self.tmp/"outside.py"
        outside.write_text("safe")
        for path in [str(outside),"../x","sub/../file",".git/config",".env","a:stream",
                     "auth.json","bad\nname","//server/share/app.exe",r"\\?\D:\test.exe"]:
            with self.subTest(path=path),self.assertRaises(Ineligible):
                relative(self.project,path)
        with self.one.own():
            before=Capture(self.one,self.project)
            os.link(outside,self.project/"hard.py")
            before.finish({"files":["hard.py",str(outside),"../outside.py",".env"],"ok":True})
        plan=self.rm.preview(self.one.sid)
        self.assertFalse(any(c.enabled for c in plan.files))
        with self.assertRaises(ConfigError):
            self.rm.commit(plan,["hard.py"])
        self.assertFalse(self.recycle.called)
        self.assertEqual(outside.read_text(),"safe")


    def test_busy_session_or_project_stops_removal(self):
        self.track(self.one, {"busy.py":"code"})
        preview = self.rm.preview(self.one.sid)
        with self.one.own():
            with self.assertRaises(ConfigError):
                self.rm.preview(self.one.sid)
            with self.assertRaises(ConfigError):
                self.rm.commit(preview)
        with file_lock(workspace_lock(self.project), 0):
            with self.assertRaises(ConfigError):
                self.rm.commit(preview, ["busy.py"])
        self.assertFalse(self.recycle.called)
        self.assertEqual(len(self.archive.list()), 2)

    def test_preview_must_match_group_version_revision_and_queue(self):
        sid = self.one.sid
        self.track(self.one, {"f.txt":"x"})
        plan = self.rm.preview(sid)
        self.library.thread(sid, title="new title")
        with self.assertRaises(ConfigError):
            self.rm.commit(plan, ["f.txt"])
        plan = self.rm.preview(sid)
        with self.one.own():
            self.one.save("done", [("latest","OK")], None, {})
        with self.assertRaises(ConfigError):
            self.rm.commit(plan, ["f.txt"])
        plan = self.rm.preview(sid)
        with self.one.connect(True) as db:
            db.execute("INSERT INTO inbox(sid,body,n) VALUES(?,?,1)", (sid,seal("new")))
        with self.assertRaises(ConfigError):
            self.rm.commit(plan, ["f.txt"])
        self.assertFalse(self.recycle.called)

    def test_failed_and_partial_recycling_keep_the_conversation(self):
        self.track(self.one,{"a.txt":"a","b.txt":"b"})
        self.library.thread(self.one.sid, title="보존되는 대화", pinned=True)
        plan = self.rm.preview(self.one.sid)
        self.recycle.side_effect = lambda path: False
        with self.assertRaisesRegex(ConfigError,"휴지통"):
            self.rm.commit(plan, ["a.txt"])
        self.recycle.side_effect = lambda path: path.name == "a.txt" and self.to_bin(path)
        with self.assertRaisesRegex(ConfigError, "파일 1개"):
            self.rm.commit(plan, ["a.txt","b.txt"])
        self.assertTrue((self.trash/"a.txt").is_file())
        self.assertTrue((self.project/"b.txt").is_file())
        self.assertEqual(self.archive.list()[1]["title"], "보존되는 대화")
        self.one.load(self.one.sid)
        self.assertTrue(self.archive.list()[1]["pinned"])
        self.assertEqual(sum(t.enabled for t in self.rm.preview(self.one.sid).files),1)

    def test_unreported_siblings_and_hints_are_individual_opt_in_only(self):
        self.track(self.one, {"new/app.py":"main","new/read.txt":"doc","hint.md":"hint","extra.py":"other"},
                   reports=["new/app.py"], text="저장한 "+chr(96)+"hint.md"+chr(96))
        files = {f.name:f for f in self.rm.preview(self.one.sid).files}
        self.assertEqual(set(files),{"new/app.py","new/read.txt","hint.md"})
        self.assertFalse(files["new/app.py"].manual)
        self.assertTrue(files["hint.md"].manual and files["new/read.txt"].manual)
        self.assertTrue(all(f.enabled for f in files.values()))
        self.track(self.two, {"partial.py":"something"}, success=False)
        self.assertTrue(self.rm.preview(self.two.sid).files[0].manual)

    def test_old_history_must_have_corresponding_last_round_or_be_protected(self):
        (self.project/"early.txt").write_text("text")
        time.sleep(.022)
        previous = seed(self.config, self.project, "이전 기록",
                        {"files":["early.txt","gone.txt"],"elapsed":3}, legacy=True)
        preview = self.rm.preview(previous.sid)
        self.assertTrue(preview.legacy)
        both = {f.name:f for f in preview.files}
        self.assertFalse(both["gone.txt"].enabled)
        if os.name == "nt":
            self.assertTrue(both["early.txt"].manual)
            self.assertTrue(both["early.txt"].enabled)
        with previous.own():
            previous.rounds += 1
            previous.save("done", [("new","ok")], None, {})
        self.assertFalse(any(f.enabled for f in self.rm.preview(previous.sid).files))
        self.assertFalse(self.recycle.called)

    def test_incomplete_capture_does_not_treat_unknown_paths_as_new(self):
        with patch("nexus_desktop.outputs._folders", return_value={}):
            self.track(self.one, {"no-record.py":"new"})
        self.assertFalse(self.rm.preview(self.one.sid).files[0].enabled)

    @unittest.skipUnless(os.name == "nt", "Windows search scopes")
    def test_windows_provider_scratch_does_not_change_parent(self):
        from nexus_terminal import providers
        keys = ("TMPDIR", "TEMP", "TMP")
        expected = {key:os.environ[key] for key in keys}
        for provider in ("claude", "agy", "codex"):
            env = providers.run_env(provider)
            target = self.tmp / "local" / "Temp" / "NexusWork" / provider
            self.assertTrue(target.is_dir())
            for key in keys:
                self.assertEqual(env[key], str(target))
                self.assertEqual(os.environ[key], expected[key])

    def test_unreadable_output_ledger_still_allows_history_only(self):
        self.track(self.one, {"safe.py":"untouched"})
        with self.one.connect(True) as db:
            db.execute("UPDATE desktop_outputs SET body=? WHERE sid=?", (seal({}),self.one.sid))
        plan = self.rm.preview(self.one.sid)
        self.assertFalse(any(f.enabled for f in plan.files))
        self.assertEqual(self.rm.commit(plan),0)
        self.assertTrue((self.project/"safe.py").exists())


    def test_build_outputs_are_not_automatic_or_cross_project(self):
        (self.project/"unrelated").mkdir()
        (self.project/"existing.exe").write_text("owned by tester")
        self.track(self.one,{"program.py":"a","dist/release/nexus.exe":"inert test",
                             "unrelated/dist/other.exe":"unrelated"},reports=["program.py"])
        files = {f.name:f for f in self.rm.preview(self.one.sid).files}
        self.assertEqual(set(files),{"program.py","dist/release/nexus.exe"})
        self.assertTrue(files["dist/release/nexus.exe"].manual)
        self.assertFalse(files["program.py"].manual)
        self.assertFalse(self.recycle.called)

    def test_approved_antigravity_write_path_is_used_only_when_reported(self):
        from nexus_terminal.providers import Collector
        collector = Collector("agy", None)
        for state, args in [("DONE",{"TargetFile":"about.md"}), ("DENIED",{"path":"no.txt"}), ("DONE",{})]:
            collector._agy({"event":"step_update","state":state,
                            "tool_info":{"name":"write_file","arguments":args}})
        self.assertEqual(collector.files,["about.md","(write_file)"])
