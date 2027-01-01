"""The conversation shows what each AI does, in order, and keeps it."""
from __future__ import annotations

from unittest import mock

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from nexus_desktop import window
from nexus_desktop.details import Details
from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.locales.interface import activate, duration, language, retranslate
from nexus_desktop.locales.notifications import notice
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.theme import C
from nexus_desktop.timeline import Bundle, CodeView, HelperWork, Notes, StepLine, Work, remark
from nexus_desktop.widgets import TextView
from nexus_terminal import providers, steps


def item(kind, ident, **values):
    done = {"id": ident, "type": kind, **values}
    return [{"method": "item/started", "params": {"item": done}}, {"method": "item/completed", "params": {"item": done}}]


def command(ident, text, output="", code=0):
    return item("commandExecution", ident, command=text, commandActions=[{"type": "unknown", "command": text}],
                aggregatedOutput=output, exitCode=code, status="failed" if code else "completed")


def looked(ident, kind, **action):
    return item("commandExecution", ident, command="x", status="completed", exitCode=0, aggregatedOutput="a\nb",
                commandActions=[{"type": kind, "command": "x", **action}])


def said(ident, text):
    return item("agentMessage", ident, phase="commentary", text=text)[1:]


CHANGE = item("fileChange", "change", status="completed", changes=[
    {"path": "app.py", "kind": {"type": "update"}, "diff": "@@ -1,2 +1,2 @@\n a\n-b\n+c\n"}])
PLAN = [{"method": "turn/plan/updated", "params": {"plan": [
    {"step": "Look", "status": "completed"}, {"step": "Fix", "status": "inProgress"}]}}]


class Timeline(DesktopFixture):
    def test_duration_in_replies_steps_and_copied_details(self):
        w = self.launch("codex")
        self.addCleanup(activate, language())
        answer = {"provider": "codex", "role": "답변", "text": "Ready", "elapsed": 155.8}
        w.append_message(answer)
        for lang, expected, copy, heading in (
            ("ko", ["0초", "59초", "1분 0초", "2분 35초", "60분 1초"], "정보 복사", "소요 시간"),
            ("en", ["0s", "59s", "1m 0s", "2m 35s", "60m 1s"], "Copy details", "Time"),
        ):
            with self.subTest(lang=lang):
                activate(lang)
                retranslate(w)
                self.assertEqual([duration(n) for n in (0, 59.9, 60, 155.8, 3601)], expected)
                self.assertEqual(notice("작업 중… 155초"), ("작업 중… " if lang == "ko" else "Working… ") + expected[3])
                self.assertEqual(remark({"kind": steps.COMMAND, "state": steps.OK, "seconds": 155.8}), expected[3])
                labels = [str(t.full) for t in w.thread_view.findChildren(QLabel) if hasattr(t, "full")]
                self.assertIn(expected[3], labels)
                dialog = Details(w, answer, str(self.project))
                self.assertIn(expected[3], [t.text() for t in dialog.findChildren(QLabel)])
                with mock.patch.object(QApplication, "clipboard") as board:
                    next(b for b in dialog.findChildren(QPushButton) if b.text().strip() == copy).click()
                    self.assertIn(heading + "  " + expected[3], board.return_value.setText.call_args.args[0])
                dialog.deleteLater()
        self.assertEqual(answer["elapsed"], 155.8)

    def test_a_failed_read_of_several_files_keeps_no_mixed_output(self):
        events = []
        for ident, paths, output in (("both", ["a.txt", "b.txt"], "Private file text\nMissing file"),
                                     ("single", ["a, b.txt"], "Missing file")):
            if events:
                events += said("note", "Trying one file")
            events += item("commandExecution", ident, command="cat " + " ".join(paths), status="failed",
                           commandActions=[{"type": "read", "path": p, "command": "cat " + p} for p in paths],
                           exitCode=1, aggregatedOutput=output)
        self.state(codex={"events": events})
        w = self.launch("codex")
        self.send("Read both files")
        self.idle()
        for reopen in (False, True):
            if reopen:
                sid = w.active_id
                w.close()
                w = self.launch()
                w.restore(sid)
                self.idle()
            reads = [row.step for row in w.findChildren(StepLine) if row.step["kind"] == "read"]
            self.assertEqual({s["id"]: (s["state"], s["code"], s["output"]) for s in reads},
                             {"both": ("failed", 1, ""), "single": ("failed", 1, "Missing file")})
            self.assertNotIn("Private file text", repr(Archive.read(w.session)))

    def test_a_long_chat_arrives_in_parts_and_folds_its_updates(self):
        w = self.launch("codex")
        self.send("처음")
        self.idle()
        sid = w.active_id
        w.new()
        self.idle()
        talk = [{"request": f"질문 {n}", "events": [(0, "codex", f"설명 {n}-{i}") for i in range(6)], "chat_model": ["codex", None],
                 "answers": [{"role": "대화", "provider": "codex", "text": f"답변 {n}"}]} for n in range(40)]
        opened = w.session.open_saved
        with mock.patch.object(window, "SLICE", 0), mock.patch.object(
                w.session, "open_saved", lambda sid: (opened(sid), (talk, False))[1]):
            w.restore(sid)
            self.idle()
        self.assertTrue(w.chat.thread_area.updatesEnabled())
        folds = w.thread_view.findChildren(Notes)
        self.assertEqual(len(folds), len(talk))
        shown = [v.toPlainText() for v in w.thread_view.findChildren(TextView)]
        wanted = [t for turn in talk for t in (turn["request"], turn["answers"][0]["text"])]
        self.assertEqual(shown[-len(wanted):], wanted)  # in order, without the folded texts
        QTest.qWait(50)
        bar = w.chat.thread_area.verticalScrollBar()
        before = bar.value()
        folds[-1].head.head.click()
        QTest.qWait(80)
        self.assertEqual(bar.value(), before)  # the line stays under the pointer
        self.assertEqual([v.toPlainText() for v in folds[-1].findChildren(TextView)], [t for *_, t in talk[-1]["events"]])

    def order(self):
        """Everything in the conversation from top to bottom, without the empty space."""
        body, found = self.win.thread_body, []
        for i in range(body.count() - 2):
            band = body.itemAt(i).layout()
            widget = next(band.itemAt(n).widget() for n in range(band.count()) if band.itemAt(n).widget())
            view = widget.findChild(TextView)
            found.append(widget if isinstance(widget, Work) else view.toPlainText() if view else widget)
        return found

    def shown(self, work):
        return [t.text() if not hasattr(t, "full") else str(t.full) for t in work.findChildren(QLabel) if t.isVisible() and t.text()]

    def test_count_distinct_paths_across_grouped_and_repeated_reads(self):
        events = item("commandExecution", "pair", command="cat a.py b.py", status="completed", exitCode=0,
                      commandActions=[{"type": "read", "path": path} for path in ("a.py", "b.py")])
        self.state(codex={"events": [*events, *looked("more", "read", path="c.py"),
                                     *looked("again", "read", path="c.py")]})
        w = self.launch("codex", language="en")
        self.send("Read the sources")
        self.idle()
        self.assertEqual(self.shown(w.thread_view.findChild(Work)), ["Read 3 files"])

    def test_steps_sit_between_the_messages_and_fold_at_the_end(self):
        self.state(codex={"events": [*PLAN, *said("m1", "First note"), *looked("r", "read", path="app.py"), *looked("q", "search", query="main"),
                                     *CHANGE, *command("a", "pytest", "1\n2\n3\n4\n"), *command("b", "nosuch", "not found", 1),
                                     *said("m2", "Second note"), {"wait_for_release": True}], "text": "All done"})
        w = self.launch("codex")
        self.send("고쳐줘")
        self.wait(lambda: "Second note" in self.order())
        QTest.qWait(30)
        asked, first, work, second = self.order()
        self.assertEqual((asked, first, second), ("고쳐줘", "First note", "Second note"))
        bundle, change, ran = (work.inner.itemAt(i).widget() for i in range(3))
        self.assertIsInstance(bundle, Bundle)
        self.assertEqual(self.shown(bundle), ["파일 1개 읽음 · 검색 1회"])
        self.assertEqual(self.shown(ran), ["명령 2개 실행"])  # finished commands are quiet, and a failed one shows inside
        self.assertEqual((change.plus.text(), change.minus.text(), change.opened), ("+1", "−1", True))
        self.assertIn("- b", change.findChild(CodeView).toPlainText())
        self.assertTrue(w.chat.plan_view.isVisible())
        # The live status belongs to the conversation and stays below everything else.
        self.assertTrue(w.thread_view.isAncestorOf(w.progress))
        self.assertGreater(w.progress.mapTo(w.thread_view, w.progress.rect().topLeft()).y(),
                           work.mapTo(w.thread_view, work.rect().bottomLeft()).y())
        (self.bin / "release").touch()
        self.idle()
        self.assertFalse(w.progress.isVisible())
        self.assertFalse(w.chat.plan_view.isVisible())
        self.assertFalse(work.folded)
        self.assertEqual(self.order()[-1], "All done")
        self.assertTrue(change.findChild(CodeView).isVisible())  # a change stays in sight
        bundle.head.click()
        self.assertEqual(bundle.rows["q"].title.full, "main")
        ran.head.click()
        run, last = ran.rows.values()
        self.assertEqual((run.title.full, last.title.full, last.note.text()), ("pytest", "nosuch", "실패 · 코드 1"))
        last.head.click()
        self.assertEqual(last.findChild(CodeView).toPlainText(), "not found")
        ran.head.click()
        self.assertFalse(last.isVisible())

    def feed(self, provider, *made):
        chat = self.win.chat
        chat.state = "running"
        for step in made:
            chat.show_step({"provider": provider, "helper": "", "role": "", "step": step.snapshot()})
        QTest.qWait(20)
        return chat.works[-1]

    def close_feed(self):
        self.win.chat.state = "idle"
        self.win.chat.settle_work()

    def test_steps_in_a_row_share_one_line_for_every_client(self):
        for provider in ("codex", "claude", "agy"):
            with self.subTest(provider):
                w = self.launch(provider)
                kinds = ("think", "command", "read", "command", "search", "web", "tool", "command")
                work = self.feed(provider, *(steps.Step(str(n), kind, f"s{n}", "failed" if n == 3 else "ok", code=1 if n == 3 else None)
                                             for n, kind in enumerate(kinds)))
                self.assertEqual(work.inner.count(), 1)
                self.assertEqual(self.shown(work), ["명령 3개 실행 · 파일 1개 읽음 · 검색 1회 · 웹 확인 1회 · 도구 1회 사용"])
                self.feed(provider, steps.Step("e", "edit", "a.py", "ok", diff=[["+", 1, "x"]], added=1), steps.Step("z", "command", "last", "ok"))
                self.assertEqual(work.inner.count(), 3)
                self.assertTrue(work.lines["e"].findChild(CodeView).isVisible())
                self.close_feed()
                w.close()

    def test_a_running_command_shows_the_end_of_its_output_only_while_it_runs(self):
        w = self.launch("codex")
        self.addCleanup(setattr, w.chat, "state", "idle")
        work = self.feed("codex", steps.Step("a", "command", "one", "ok", "old"), steps.Step("b", "command", "build all", output="1\n2\n3\n4\n5"))
        group = work.lines["b"]
        self.assertEqual(self.shown(group), ["실행 중", "build all", "2개", "3\n4\n5"])
        group.head.click()
        QTest.qWait(20)
        self.assertFalse(group.peek.isVisible())  # the line inside shows it now
        self.assertEqual(group.rows["b"].peek.text(), "3\n4\n5")
        group.head.click()
        self.feed("codex", steps.Step("b", "command", "build all", "ok", output="1\n2\n3\n4\n5"))
        self.assertEqual(self.shown(group), ["명령 2개 실행"])
        self.close_feed()

    def test_failed_reads_and_unconfirmed_actions_are_not_counted_in_either_language(self):
        from nexus_desktop.timeline import summary
        self.addCleanup(activate, "ko")
        failed = [steps.Step(str(n), kind, f"x{n}", state).snapshot() for n, (kind, state) in enumerate((
            ("read", "failed"), ("read", "denied"), ("edit", "unknown"), ("command", "stopped")))]
        ok = steps.Step("ok", "read", "real.txt", "ok").snapshot()
        for lang in ("ko", "en"):
            activate(lang)
            self.assertEqual(str(summary(failed + [ok])), str(summary([ok])))
            self.assertNotEqual(str(summary(failed[:1])), str(summary([ok])))

    def test_an_unconfirmed_change_is_not_counted(self):
        w = self.launch("claude")
        work = self.feed("claude", steps.Step("a", "edit", "a.py", "stopped", added=9))
        self.assertFalse(work.lines["a"].plus.isVisible())
        from nexus_desktop.timeline import summary
        self.assertEqual(str(summary(list(work.steps.values()))), "중지됨")
        self.close_feed()
        w.close()

    def test_open_changes_follow_the_theme(self):
        w = self.launch("claude")
        w.save(lambda d: d["desktop"].update(theme="light"))
        self.feed("claude", steps.Step("a", "edit", "a.py", "ok", diff=[["+", 1, "x"]], added=1))
        view = w.chat.works[-1].findChild(CodeView)
        color = lambda: view.document().begin().blockFormat().background().color().name().lower()  # noqa: E731
        self.assertEqual(color(), C.added.lower())
        light = color()
        w.save(lambda d: d["desktop"].update(theme="dark"))
        w.apply_theme()
        self.assertEqual(color(), C.added.lower())
        self.assertNotEqual(color(), light)
        self.close_feed()

    def test_the_status_says_when_a_command_or_file_is_being_written(self):
        begin = lambda name: {"type": "stream_event", "event": {"type": "content_block_start", "content_block": {  # noqa: E731
            "type": "tool_use", "id": "t", "name": name, "input": {}}}}
        for name, told in (("Bash", "명령 작성 중"), ("Write", "파일 작성 중")):
            with self.subTest(name):
                # Let the client finish only after the GUI has shown the writing status.
                self.state(claude={"mode": "await_addition", "events": [begin(name)], "text": "Done"})
                w = self.launch("claude")
                self.send("해줘")
                self.wait(lambda: w.accept and told in str(w.chat.phase.full))
                self.send("계속")
                self.idle()
                w.close()

    def test_a_refused_command_never_counts_as_run(self):
        self.state(codex={"events": [*item("commandExecution", "a", command="del x", commandActions=[], status="declined"),
                                     *command("b", "one"), *command("c", "two")], "text": "Done"})
        self.launch("codex")
        self.send("해줘")
        self.idle()
        work = next(x for x in self.order() if isinstance(x, Work))
        self.assertEqual(self.shown(work), ["명령 2개 실행", "거부 1개"])
        group = work.inner.itemAt(0).widget()
        group.head.click()
        first = group.rows["a"]
        self.assertEqual((first.verb.text(), first.note.text()), ("실행 안 함", "거부됨"))

    def test_green_and_red_tell_how_a_command_and_a_helper_ended(self):
        self.addCleanup(activate, "ko")
        activate("ko")
        def look(line):
            return line.symbol.property("artname"), line.symbol.property("artcolor"), line.note.objectName()

        good, bad = steps.Step("a", "command", "one", "ok"), steps.Step("b", "command", "two", "failed", code=2)
        group = Bundle("codex", [s.snapshot() for s in (good, bad, steps.Step("c", "read", "a.py", "ok"))])
        self.assertEqual((look(group), group.note.text()), (("layers", "muted", "small"), ""))
        group.expand(True)
        self.assertEqual([look(group.rows[i]) for i in "abc"],
                         [("terminal", "good", "small"), ("terminal", "bad", "navBad"), ("file", "muted", "small")])
        self.assertEqual(group.rows["b"].note.text(), "실패 · 코드 2")
        for ok, mark in ((True, ("check", "good", "small")), (False, ("close", "bad", "navBad"))):
            helper = HelperWork("claude", "코드 작성")
            for step in (good, bad):
                helper.add(step.snapshot())
            helper.finish({"ok": ok, "elapsed": 5, "reason": "", "files": 0})
            self.assertEqual(look(helper.head), mark)
            self.assertNotIn("실패", str(helper.head.note.text()))

    def test_steps_return_with_a_stored_conversation(self):
        self.state(codex={"events": [*command("a", "python app.py", "x" * 9_000), *said("m", "Note"), *CHANGE], "text": "Done"})
        w = self.launch("codex")
        self.send("해줘")
        self.idle()
        before = [x if isinstance(x, str) else "work" for x in self.order()]
        sid = w.active_id
        saved = [e[2]["step"] for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "step"]
        self.assertEqual([s["kind"] for s in saved], ["command", "edit"])
        self.assertLess(len(saved[0]["output"]), steps.SAVED[0] + 40)
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual([x if isinstance(x, str) else "work" for x in self.order()], before)
        work = next(x for x in self.order() if isinstance(x, Work))
        self.assertFalse(work.folded)
        self.assertEqual(work.inner.itemAt(0).widget().title.full, "python app.py")
        self.assertEqual(len(self.turns()), 1)

    def test_words_appear_while_they_are_written_and_are_not_kept_twice(self):
        delta = {"method": "item/agentMessage/delta", "params": {"itemId": "m", "delta": "Writing the answer now "}}
        self.state(codex={"events": [delta, {"pause": .5}], "text": "Writing the answer now for you."})
        w = self.launch("codex")
        self.send("설명해줘")
        self.wait(lambda: w.chat.draft_panel)
        self.assertEqual(w.chat.draft_panel[1].view.toPlainText().strip(), "Writing the answer now")
        self.idle()
        self.assertIsNone(w.chat.draft_panel)
        self.assertEqual(self.order(), ["설명해줘", "Writing the answer now for you."])
        self.assertEqual(Archive.read(w.session)[0][-1]["events"], [])

    def test_an_update_reads_like_an_answer(self):
        w = self.launch("codex")
        w.chat.state = "running"
        w.chat.show_update("agy", "\n\n`app.py`를 **고칩니다**. <img src='http://x.test/a.png'>")
        text = w.chat.findChildren(TextView)[-1].toPlainText()
        self.assertTrue(text.startswith("app.py를 고칩니다."), text)
        self.assertNotIn("\ufffc", text)  # no picture is loaded from an update
        w.chat.show_draft("agy", "\n\n쓰는 중")
        self.assertEqual(w.chat.draft_panel[1].view.toPlainText(), "쓰는 중")
        w.chat.clear_draft()
        w.chat.state = "idle"

    def test_a_helper_works_inside_the_conversation_from_start_to_end(self):
        read = {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": str(self.project / "app.py")}}]}}
        result = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "r", "content": "1\ta\n2\tb"}]}}
        self.state(codex={"handoffs": [{"role": "code", "task": "Fix", "files": ["app.py"]}]},
                   claude={"events": [read, {"pause": .5}, result], "text": "Fixed", "delay": .3})
        w = self.launch("codex", "claude")
        self.send("고쳐줘")
        self.wait(lambda: any(h.steps for h in w.chat.helpers.values()))
        helper = next(iter(w.chat.helpers.values()))
        self.assertIn(helper, self.order())
        self.assertEqual((helper.who.text(), helper.head.verb.text(), helper.head.title.full), ("Claude · 코드 작성", "읽는 중", "app.py"))
        self.assertTrue(helper.head.note.isVisible())  # the elapsed time
        helper.head.head.click()
        self.assertTrue(helper.rows.isVisible())
        helper.head.head.click()
        self.assertFalse(helper.rows.isVisible())
        self.idle()
        self.assertEqual([x for x in self.order() if isinstance(x, Work)], [helper])  # the same block, in the same place
        self.assertEqual(helper.head.verb.text(), "완료 · 파일 1개 수정 · 파일 1개 읽음")
        self.assertFalse(w.chat.helpers)
        sid = w.active_id
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        again, = (x for x in self.order() if isinstance(x, Work))
        self.assertEqual(again.head.verb.text(), "완료 · 파일 1개 수정 · 파일 1개 읽음")
        self.assertFalse(again.lines)
        again.head.head.click()
        self.assertTrue(again.rows.isVisible())

    def test_helpers_side_by_side_keep_one_block_each(self):
        w = self.launch("codex")
        chat = w.chat
        for ident in ("h1", "h2"):
            chat.helper_work(ident, "claude", "코드 작성").show_state("running")
        for n in range(6):  # their steps arrive mixed
            chat.add_step({"provider": "claude", "helper": f"h{n % 2 + 1}", "role": "코드 작성",
                           "step": steps.Step(f"s{n}", "command", f"run {n}", "ok").snapshot()}, folded=True)
        first, second = [x for x in self.order() if isinstance(x, HelperWork)]
        self.assertEqual((len(first.steps), len(second.steps)), (3, 3))
        first.act("asking")
        self.assertEqual(first.head.verb.text(), "승인 대기 중")
        first.act("read")
        self.assertEqual(first.head.verb.text(), "승인 대기 중")
        first.act("working")
        self.assertEqual((first.head.verb.text(), first.head.title.full), ("실행", "run 4"))
        first.add(steps.Step("s9", "command", "next").snapshot())
        self.assertEqual((first.head.verb.text(), first.head.title.full), ("실행 중", "next"))
        first.act("compose_file")
        self.assertEqual(first.head.verb.text(), "파일 작성 중")
        QTest.qWait(20)
        chat.end_helper("h2", {"ok": False, "elapsed": 65, "reason": "사용 한도", "files": 2})
        limit = providers.ADVICE["quota"]
        done = HelperWork("claude", "코드 작성")
        self.win.layout().addWidget(done)
        done.finish({"ok": False, "elapsed": 5, "reason": limit, "files": 0})
        self.win.save(lambda d: edit_preferences(d, language="en"))
        self.assertNotEqual(done.head.title.full, limit)  # follows the language
        self.win.save(lambda d: edit_preferences(d, language="ko"))
        self.assertEqual(done.head.title.full, limit)
        done.setParent(None)
        done.deleteLater()
        self.assertCountEqual(self.shown(second), ["Claude · 코드 작성", "중지됨 · 명령 3개 실행 · 변경 파일 2개", "사용 한도", "1분 5초"])
        chat.helper_work("h3", "agy", "자료 조사")
        chat.drop_helpers()
        self.assertEqual(len([x for x in self.order() if isinstance(x, HelperWork)]), 2)  # one never started

    def test_stopping_closes_what_was_running(self):
        self.state(claude={"mode": "hang", "events": [{"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "sleep 60"}}]}}]})
        w = self.launch("claude")
        self.send("기다려")
        self.wait(lambda: w.chat.works)
        work = w.chat.works[0]
        w.stop()
        self.idle()
        self.assertEqual([s["state"] for s in work.steps.values()], ["stopped"])
        self.assertIn("중지됨", self.shown(work))

    def test_paths_and_folder_changes_are_shortened(self):
        w = self.launch("codex")
        name = str(self.project)
        for kind, title, short in (("read", name + "\\src\\app.py", "src\\app.py"), ("read", "D:\\elsewhere\\x.py", "D:\\elsewhere\\x.py"),
                                   ("command", f"Set-Location '{name}'; git status", "git status"),
                                   ("command", f'cd "{name}" && git status', "git status"),
                                   ("command", "cd other && git status", "cd other && git status")):
            with self.subTest(title):
                self.assertEqual(w.session.short_title({"kind": kind, "title": title}), short)

    def test_labels_follow_the_app_language(self):
        self.launch("codex")
        line = StepLine(steps.Step("a", "command", "ls", "failed", code=2).snapshot(), "codex")
        self.addCleanup(line.deleteLater)
        self.assertEqual((line.verb.text(), line.note.text()), ("실행", "실패 · 코드 2"))
        activate("en")
        self.addCleanup(activate, "ko")
        retranslate(line)
        self.assertEqual((line.verb.text(), line.note.text()), ("Ran", "Failed · exit code 2"))

    def test_a_long_turn_stays_quick(self):
        w = self.launch("codex")
        w.chat.state = "running"
        for n in range(300):
            step = steps.Step(f"s{n}", "command" if n % 3 else "edit", f"file{n}.py", "ok").snapshot()
            w.chat.show_step({"provider": "codex", "helper": "", "role": "", "step": step})
        QTest.qWait(30)
        w.chat.state = "idle"
        w.chat.settle_work()
        work = next(x for x in self.order() if isinstance(x, Work))
        self.assertEqual(len(work.steps), 300)
        self.assertTrue(work.folded)  # one line instead of two hundred
