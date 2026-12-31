"""Every chat keeps its own model, effort and permission."""
import shutil
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtWidgets import QDialog, QLabel

from nexus_desktop import modes
from nexus_desktop.engine import Archive
from nexus_desktop.organize import DeleteDialog
from nexus_desktop.settings import FullWarning
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_failed_lookup import PICKED
from nexus_desktop.tests.test_model_access import choose
from nexus_desktop.tests.test_recent import intercept
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import seal, unseal


class ChoiceFixture(DesktopFixture):
    def look(self):
        c = self.win.composer
        return c.provider.choice(), c.effort.currentData(), c.access.currentData(), modes.mode_for(self.win)

    def pick(self, model, effort, mode):
        w = self.win
        w.composer.provider.select_choice(model)
        choose(w.composer.effort, effort)
        w.composer.effort.activated.emit(w.composer.effort.currentIndex())
        w.composer.access.pick(mode)
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.idle()
        self.assertEqual(self.look(), (model, effort, mode, mode))

    def pick_main(self, choice, effort, mode):
        """Change the model while continuing to exercise the configured Nexus team."""
        provider, model = choice
        self.win.save(lambda cfg: team.set_main(cfg, provider=provider, model=model, effort=None))
        self.pick((None, None), effort, mode)

    def restart(self):
        w = self.win
        w.close()
        self.wait(lambda: w.bus.closed)
        w.bus.lane.shutdown(wait=True)
        return self.launch()

    def chat(self, text):
        self.send(text)
        self.idle()
        return self.win.active_id


class ReportedModels(ChoiceFixture):
    def test_only_the_permitted_claude_model_can_answer_under_its_reported_id(self):
        base = "claude-sonnet-9-9"
        for chosen, seen, ok in ((base + "[1m]", base, True), (base, base + "-20261111", True),
                                 (base, base + "-other", False)):
            with self.subTest(chosen=chosen, seen=seen):
                self.state(claude={"catalog": [{"value": "sonnet", "resolvedModel": chosen,
                                                "supportedEffortLevels": ["low", "high"]}],
                                   "events": [{"type": "assistant", "message": {"model": seen,
                                               "content": [{"type": "text", "text": "Ready"}]}}],
                                   "plain_end": True, "text": "Ready"})
                w = self.launch("claude")
                w.new()
                self.idle()
                w.save(lambda cfg: cfg["providers"]["claude"].update(allowed_models=[chosen]))
                self.pick(("claude", chosen), "low", "read")
                self.chat("Check the file")
                self.assertEqual(self.turns("claude")[-1]["model"], chosen)
                self.assertEqual(w.session.retryable, not ok)
                self.assertEqual([r["text"] for r in w.session.capture], ["Ready"] if ok else [])
                w.close()


class ChatChoices(ChoiceFixture):
    def test_each_chat_returns_with_its_own_choices(self):
        w = self.launch("codex", "claude")
        models = [w.composer.provider.itemData(i, w.composer.provider.MODEL) for i in range(w.composer.provider.count())
                  if w.composer.provider.itemData(i) == "claude"]
        first = (("codex", "gpt-top"), "high", "read")
        second = (("claude", models[0]), "low", "manual")
        a = self.chat("첫 대화")
        w.new()
        self.idle()
        self.assertEqual(self.look(), ((None, None), None, "auto", "auto"))
        self.pick(*second)  # before the first message
        b = self.chat("둘째 대화")
        w.restore(a)
        self.idle()
        self.assertEqual(self.look(), ((None, None), None, "auto", "auto"))
        self.pick(*first)  # and with no message afterwards
        for _ in range(2):
            for sid, (model, effort, mode) in ((b, second), (a, first), (b, second)):
                self.win.restore(sid)
                self.idle()
                self.assertEqual(self.look(), (model, effort, mode, mode))
            self.win.new()
            self.idle()
            self.assertEqual(self.look(), ((None, None), None, "auto", "auto"))
            self.restart()
        self.win.restore(a)
        self.idle()
        self.send("이어서")
        self.idle()
        self.assertEqual(self.connections()[-1]["scope"], "read-only")
        self.assertEqual((self.win.activity.answers[-1]["provider"], self.win.activity.answers[-1]["effort"]), ("codex", "high"))

    def test_going_back_to_auto_is_kept_too(self):
        self.launch("codex")
        self.pick(("codex", "gpt-top"), "high", "read")
        sid = self.chat("하나")
        self.pick((None, None), None, "auto")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look(), ((None, None), None, "auto", "auto"))

    def test_a_mode_chosen_during_a_task_is_kept(self):
        self.state(codex={"text": "Done", "delay": 1.5})
        w = self.launch("codex")
        self.send("하나")
        self.wait(lambda: w.accept)
        w.composer.access.pick("read")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.idle()
        sid = w.active_id
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(self.win), "read")

    def test_model_and_effort_can_change_during_a_task(self):
        self.state(codex={"text": "Done", "wait_for_release": True}, claude={"text": "Done"})
        w = self.launch("codex", "claude")
        c = w.composer
        c.provider.select_choice(("codex", "gpt-top"))
        self.send("하나")
        self.wait(lambda: w.accept)
        self.assertTrue(c.provider.isEnabled() and c.effort.isEnabled() and c.access.isEnabled())
        model = next(c.provider.itemData(i, c.provider.MODEL) for i in range(c.provider.count())
                     if c.provider.itemData(i) == "claude")
        c.provider.select_choice(("claude", model))
        choose(c.effort, "low")
        c.effort.activated.emit(c.effort.currentIndex())
        self.assertIn("Claude · 자동 차례에 예약", w.hint.text())
        self.assertEqual(w.state, "running")
        (self.bin / "release").touch()
        self.idle()
        # The task that was running finished with what it began with, and its record says so.
        self.assertEqual(w.activity.answers[-1]["provider"], "codex")
        self.assertEqual(Archive.read(w.session)[0][-1]["chat_model"], ["codex", "gpt-top"])
        self.assertNotIn("예약", w.hint.text())
        self.assertEqual((c.provider.choice(), c.effort.currentData()), (("claude", model), "low"))
        sid = w.active_id
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[:2], (("claude", model), "low"))
        self.send("둘")
        self.idle()
        answer = self.win.activity.answers[-1]
        self.assertEqual((answer["provider"], answer["effort"]), ("claude", "low"))

    def lines(self):
        texts = [lab.text() for lab in self.win.thread_view.findChildren(QLabel) if not lab.isHidden()]
        return [t for t in texts if t.endswith("전환됨")]

    def test_a_changed_setting_leaves_a_line_in_the_chat(self):
        w = self.launch("codex")
        self.pick(("codex", "gpt-top"), "high", "read")
        self.assertEqual(self.lines(), [])  # nothing has been said yet
        sid = self.chat("하나")
        self.pick(("codex", "gpt-top"), "high", "read")
        self.assertEqual(self.lines(), [])  # the same again is no change
        self.pick((None, None), "low", "manual")
        expected = ["Nexus 모드로 전환됨", "Low 추론으로 전환됨", "직접 승인 권한으로 전환됨"]
        self.assertEqual(self.lines(), expected)
        self.state(codex={"text": "Done", "delay": 1.5})
        self.send("둘")
        self.wait(lambda: w.accept)
        w.composer.access.pick("read")
        w.composer.access.activated.emit(w.composer.access.currentIndex())
        self.idle()
        expected.append("읽기 전용 권한으로 전환됨")
        self.assertEqual(self.lines(), expected)
        self.assertFalse(any("전환됨" in t["prompt"] for t in self.turns("codex")))
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.lines(), expected)
        records = Archive.read(self.win.session)[0]
        self.assertEqual([len(r["picked"]) for r in records], [0, 3])
        for broken in ({}, {"kind": "access", "value": "x"}, {"kind": "model", "value": 3}, {"kind": "other"}):
            self.win.chat.show_choice(broken)
        self.assertEqual(self.lines(), expected)

    def stored(self, sid):
        archive = Archive(self.win.store.path, self.win.session.cwd)
        with archive.journal.connect() as db:
            return unseal(db.execute("SELECT body FROM desktop_choices WHERE sid=?", (sid,)).fetchone()[0])

    def test_a_failed_write_is_done_again(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        for by_itself in (True, False):
            with self.subTest(by_itself=by_itself), patch("nexus_desktop.workspace.SAVE_AGAIN", 50 if by_itself else 60_000):
                mode = "read" if by_itself else "manual"
                with self.failing():
                    self.pick((None, None), None, mode)
                    if not by_itself:
                        self.assertIn(sid, w.choice_writer.failed)
                        self.assertNotEqual(self.stored(sid)["access"], mode)
                        self.chat("다음 메시지")
                    self.wait(lambda: self.stored(sid)["access"] == mode)
                    self.idle()

    def test_two_windows_only_store_what_each_changed(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        self.restart().restore(sid)
        self.idle()
        w = self.win
        other = Archive(w.store.path, w.session.cwd)  # the second window picked read-only meanwhile
        other.keep_choices(sid, {"model": [None, None], "effort": None, "access": "read"}, {"access"})
        w.composer.provider.select_choice(("codex", "gpt-top"))
        self.wait(lambda: self.stored(sid)["model"] == ["codex", "gpt-top"])
        self.assertEqual(self.stored(sid)["access"], "read")
        self.chat("둘")
        self.assertEqual(self.stored(sid)["access"], "read")

    def other_window(self, sid, changed=("access",), **choices):
        Archive(self.win.store.path, self.win.session.cwd).keep_choices(
            sid, {"model": [None, None], "effort": None, "access": None, **choices}, set(changed))

    def access(self, mode):
        self.win.composer.access.pick(mode)
        self.win.composer.access.activated.emit(self.win.composer.access.currentIndex())

    def test_a_pick_counts_after_another_window_changed_the_same_setting(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        self.access("read")
        w.new()
        self.idle()
        self.other_window(sid, access="manual")
        w.restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(w), "manual")
        self.access("read")
        self.idle()
        self.assertEqual(self.stored(sid)["access"], "read")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(self.win), "read")

    def test_an_older_chat_only_stores_what_was_changed(self):
        self.launch("codex")
        sid = self.chat("하나")
        self.idle()
        with self.win.session.journal.connect(True) as db:
            db.execute("DELETE FROM desktop_choices")
        w = self.restart()
        w.restore(sid)
        self.idle()
        self.other_window(sid, ("model", "effort", "access"), access="read")
        w.composer.provider.select_choice(("codex", "gpt-top"))
        self.idle()
        self.assertEqual(self.stored(sid), {"model": ["codex", "gpt-top"], "effort": None, "access": "read"})

    def failing(self, times=1):
        keep = Archive.keep_choices

        def fail(*args, **kwargs):
            nonlocal times
            if times:
                times -= 1
                raise ConfigError("x")
            return keep(*args, **kwargs)

        return patch.object(Archive, "keep_choices", fail)

    def test_a_failed_write_is_done_again_after_moving_on(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
            with self.failing():
                self.access("read")
                self.wait(lambda: w.choice_writer.failed)
            w.new()
            w.choice_writer.repeat(sid)
            self.wait(lambda: self.stored(sid)["access"] == "read")
        self.idle()
        self.assertFalse(w.choice_writer.failed)
        w.restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(w), "read")

    def test_a_repeated_write_keeps_what_was_picked_since(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        self.access("manual")
        self.idle()
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
            for here in (False, True):
                with self.subTest(here=here):
                    with self.failing(2):
                        self.access("auto")
                        w.composer.provider.select_choice(("codex", "gpt-top") if here else (None, None))
                        self.idle()
                        self.assertIn(sid, w.choice_writer.failed)
                    if here:
                        self.access("read")
                    else:
                        self.other_window(sid, access="read")
                    w.choice_writer.repeat(sid)
                    self.wait(lambda: not w.choice_writer.failed and not w.bus.callbacks)
                    self.assertEqual(self.stored(sid)["access"], "read")
                    self.assertEqual(self.stored(sid)["model"], ["codex", "gpt-top"] if here else [None, None])
        # Back to the first value: the failed one in between must not return.
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
            with self.failing():
                self.access("manual")
                self.wait(lambda: w.choice_writer.failed)
            self.access("read")
            self.idle()
            w.choice_writer.repeat(sid)
            self.idle()
        self.assertEqual(self.stored(sid)["access"], "read")

    def test_the_last_pick_is_stored_whatever_fails(self):
        for fails in (1, 2):
            for then in ("stay", "leave", "reopen", "reopen and pick a model", "restart", "other window"):
                with self.subTest(fails=fails, then=then), patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
                    w = self.launch("codex")
                    sid = self.chat("하나")
                    self.access("manual")
                    self.idle()
                    with self.failing(fails):
                        for mode in ("auto", "read")[-fails:]:
                            self.access(mode)
                            self.wait(lambda: not w.bus.callbacks)
                    self.assertEqual(self.stored(sid)["access"], "manual")
                    last = "read"
                    if then in ("leave", "reopen", "reopen and pick a model"):
                        w.new()
                        self.idle()
                    if then.startswith("reopen"):
                        w.restore(sid)
                        self.idle()
                        self.assertEqual(modes.mode_for(w), "read")
                    if then.endswith("model"):
                        w.composer.provider.select_choice(("codex", "gpt-top"))
                    if then == "other window":
                        self.other_window(sid, access="auto")
                        last = "auto"
                    if then == "restart":
                        w = self.restart()
                    else:
                        w.choice_writer.repeat(sid)
                        self.wait(lambda: not w.choice_writer.wanted)
                    self.wait(lambda: self.stored(sid)["access"] == last)
                    if then.endswith("model"):
                        self.assertEqual(self.stored(sid)["model"], ["codex", "gpt-top"])
                    if then in ("leave", "restart"):
                        w.restore(sid)
                        self.idle()
                    if then != "other window":
                        self.assertEqual(modes.mode_for(w), last)
                    self.assertFalse(w.choice_writer.failed)
                    w.close()

    def test_two_repeated_writes_in_a_row_keep_a_newer_pick(self):
        for then in ("repeat", "pick a model", "reopen"):
            with self.subTest(then=then), patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000):
                w = self.launch("codex")
                sid = self.chat("하나")
                self.access("manual")
                self.idle()
                with self.failing():
                    self.access("read")
                    self.wait(lambda: w.choice_writer.failed)
                if then == "reopen":
                    w.new()
                    self.idle()
                self.other_window(sid, access="auto")
                w.choice_writer.repeat(sid)  # its result has not arrived yet when the next one starts
                if then == "repeat":
                    w.choice_writer.repeat(sid)
                elif then == "reopen":
                    w.restore(sid)
                    w.choice_writer.repeat(sid)
                else:
                    w.composer.provider.select_choice(("codex", "gpt-top"))
                self.idle()
                self.assertEqual(self.stored(sid)["access"], "auto")
                self.assertFalse(w.choice_writer.wanted)
                if then == "reopen":
                    self.assertEqual(modes.mode_for(w), "auto")
                w.close()

    def test_a_pick_replaces_a_permission_that_cannot_be_used(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        w.new()
        self.idle()
        self.other_window(sid, access="full.gone")
        w.restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(w), "read")
        with patch("nexus_desktop.workspace.SAVE_AGAIN", 50):
            with self.failing():
                self.access("manual")
                self.wait(lambda: self.stored(sid)["access"] == "manual")

    def test_closing_while_a_long_chat_opens(self):
        self.launch("codex")
        sid = self.chat("하나")
        self.chat("둘")
        w = self.restart()
        with patch("nexus_desktop.window.SLICE", 0):
            w.restore(sid)
            self.wait(lambda: w.thread_area.isVisible())
            self.assertEqual(w.state, "loading")
            w.close()
            with patch.object(w.chat, "append_message", side_effect=AssertionError("still drawing")):
                self.wait(lambda: w.bus.closed)

    def test_a_damaged_record_opens_as_read_only(self):
        self.launch("codex")
        self.pick(("codex", "gpt-top"), "high", "manual")
        sid = self.chat("하나")
        for damage in (b"broken", seal(["other"]), seal({"model": [None, None], "effort": None, "access": "full.x"}),
                       seal({"model": [None, None], "effort": None})):
            with self.subTest(damage[:6]):
                self.wait(lambda: not self.win.bus.callbacks)
                with self.win.session.journal.connect(True) as db:
                    db.execute("UPDATE desktop_choices SET body=? WHERE sid=?", (damage, sid))
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertEqual(modes.mode_for(w), "read")
                self.assertIn("읽기 전용으로 열었습니다", w.notice_label.text())
                self.chat("이어서")
                self.assertEqual(self.connections()[-1]["scope"], "read-only")
                self.wait(lambda: self.stored(sid)["access"] == "read")

    def test_a_pick_while_waiting_for_the_folder_stays_with_that_message(self):
        w = self.launch("codex")
        sid = self.chat("준비")
        w.new()
        self.idle()
        w.session.pool.close()
        self.state(codex={"text": "Done", "delay": 3})
        self.send("앞 작업")
        self.wait(lambda: w.accept)
        first = w.chat
        w.restore(sid)
        self.wait(lambda: w.active_id == sid and w.state == "idle")
        second = w.chat
        self.assertIsNot(first, second)
        self.send("뒤 작업")
        self.wait(lambda: second.state == "queued")
        w.composer.provider.select_choice(("codex", "gpt-top"))
        w.composer.editor.setPlainText("미리 쓴 말")
        self.wait(lambda: first.state == second.state == "idle")
        self.assertEqual(w.composer.editor.toPlainText(), "미리 쓴 말")
        records = Archive.read(second.session)[0]
        self.assertEqual([r["picked"] for r in records], [[], []])
        self.assertEqual([e[:2] for e in records[1]["events"] if e[1] == "picked"], [[0, "picked"]])
        w.composer.editor.clear()

    def test_a_chat_without_its_own_mode_follows_the_default(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        w.save(lambda d: modes.set_access(d, w.session.cwd, w.session.journal.scope, "manual"))
        self.idle()
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        self.assertEqual(modes.mode_for(w), "manual")

    def test_deleting_the_open_chat_resets_the_choices_and_keeps_the_draft(self):
        w = self.launch(*PICKED)
        defaults = self.look()
        for name, (model, effort) in PICKED.items():
            with self.subTest(name=name):
                self.pick((name, model), effort, "manual")
                sid = self.chat("First")
                w.composer.editor.setPlainText("Draft")
                with intercept(DeleteDialog, lambda _: QDialog.DialogCode.Accepted):
                    w.confirm_removal(next(e for e in w.entries if e["id"] == sid))
                    self.idle()
                self.assertEqual(w.composer.editor.toPlainText(), "Draft")
                self.assertEqual(self.look(), defaults)

    def test_deleting_a_chat_removes_its_choices(self):
        w = self.launch("codex")
        self.pick(("codex", "gpt-top"), "high", "read")
        sid = self.chat("하나")
        self.wait(lambda: not w.bus.callbacks)
        path = w.session.journal.db

        def stored():
            with closing(sqlite3.connect(path)) as db:
                return [r[0] for r in db.execute("SELECT sid FROM desktop_choices")]

        self.assertEqual(stored(), [sid])
        Archive(w.store.path, w.session.cwd).keep_choices("missing", {"access": "read"})
        self.assertEqual(stored(), [sid])
        with intercept(DeleteDialog, lambda _: QDialog.DialogCode.Accepted):
            w.confirm_removal(next(e for e in w.entries if e["id"] == sid))
            self.idle()
        self.assertEqual(stored(), [])


class FullAccess(ChoiceFixture):
    """Full access refuses AppData, where the default folder of the tests is."""

    def setUp(self):
        super().setUp()
        self.project = Path(self.enterContext(TemporaryDirectory(dir=Path(__file__).resolve().parents[2],
                                                                 prefix=".nexus-permission-test-"))) / "내 프로젝트"
        self.project.mkdir()

    def test_picking_the_current_default_during_work_survives_a_new_default(self):
        def confirm(box):
            box.allow.click()
            return box.result()

        w = self.launch("codex", "claude", "agy")
        for main, mode in (("codex", "read"), ("claude", "manual"), ("agy", "auto"), ("codex", "full")):
            with self.subTest(main=main, mode=mode):
                w.new()
                self.idle()
                scope = w.session.journal.scope
                w.save(lambda d: modes.set_access(d, self.project, scope, mode, confirmed=True))
                self.state(**{main: {"delay": 1}})
                before = len(self.turns(main))
                self.send("Inspect", provider=main)
                self.wait(lambda: w.accept and len(self.turns(main)) > before)
                with intercept(FullWarning, confirm, "settings"):
                    w.composer.access.pick(mode)
                    w.composer.access.activated.emit(w.composer.access.currentIndex())
                self.idle()
                sid = w.active_id
                w.new()
                self.idle()
                w.save(lambda d: modes.set_access(d, self.project, scope, "auto" if mode == "read" else "read"))
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertEqual(self.look()[2:], (mode, mode))

    def test_full_access_returns_only_for_the_approved_folder(self):
        w = self.launch("codex")
        sid = self.chat("하나")
        w.session.access.select("full", w.session.cwd, confirmed=True)
        w.chat.keep_choices()
        w.new()
        self.idle()
        self.assertEqual(modes.mode_for(w), "auto")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[2:], ("full", "full"))
        value = self.win.session.access.stored()
        shutil.rmtree(self.project)
        self.project.mkdir()  # another folder at the same place
        access = modes.SessionAccess(self.win.session.journal.scope)
        access.recall(value, self.win.session.cwd)
        self.assertIsNone(access.override)
        for broken in ("full.x", "full", 7, None, "everything"):
            access.recall(broken, self.win.session.cwd)
            self.assertIsNone(access.override)


if __name__ == "__main__":
    unittest.main()
