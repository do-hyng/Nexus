"""Settings that nobody can ever decrypt again are replaced. Settings that can't be read right now are kept."""
from unittest.mock import patch

from nexus_desktop.engine import Archive, edit_preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_terminal import sessions
from nexus_terminal.config import ConfigError


def flipped(blob, at):
    return blob[:at] + bytes([blob[at] ^ 0x41]) + blob[at + 1:]


class DamagedChoices(ChoiceFixture):
    def row(self, sid, body=None):
        with self.win.session.journal.connect(True) as db:
            if body is not None:
                db.execute("UPDATE desktop_choices SET body=? WHERE sid=?", (body, sid))
            return db.execute("SELECT body FROM desktop_choices WHERE sid=?", (sid,)).fetchone()[0]

    def begin(self):
        """Two chats, the second with a model, an effort and a permission of its own."""
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))
        self.launch("codex", "claude")
        self.other = self.chat("Other chat")
        self.win.new()
        self.idle()
        self.pick(("codex", "gpt-top"), "high", "manual")
        return self.chat("First")

    def reopen(self, sid, body=None):
        self.win.restore(self.other)
        self.idle()
        if body is not None:
            self.row(sid, body)
        self.win.restore(sid)
        self.idle()

    def test_the_next_pick_replaces_a_record_that_cannot_be_decrypted_any_more(self):
        sid = self.begin()
        whole = self.row(sid)
        # Windows answers these with four different error codes, and none of them says "damaged".
        damages = {"version": flipped(whole, 1), "key": flipped(whole, 30), "content": flipped(whole, len(whole) // 2),
                   "seal": flipped(whole, len(whole) - 1), "cut": whole[:len(whole) // 3], "short": whole[:20], "empty": whole[:1]}
        picks = [("model", ("claude", "claude-opus-9-9"), "high", "read"), ("effort", ("codex", "gpt-top"), "low", "read"),
                 ("permission", ("codex", "gpt-top"), "high", "auto"),
                 ("nothing", ("codex", "gpt-top"), "high", "read")]
        for n, (name, body) in enumerate(damages.items()):
            changed, model, effort, mode = picks[n % len(picks)]
            with self.subTest(name, changed=changed):
                with self.assertRaises(sessions.InvalidRecord):
                    sessions.unseal(body)
                if n % 2:
                    self.row(sid, body)
                    self.restart().restore(sid)
                    self.idle()
                else:
                    self.reopen(sid, body)
                # It opens with what the last message used, read-only, and says what to look at.
                self.assertEqual(self.look(), (("codex", "gpt-top"), "high", "read", "read"))
                self.assertIn("모델과 권한을 확인하세요", self.win.notice_label.text())
                self.dialog.reset_mock()
                if changed == "nothing":
                    self.chat("Go on")  # a message is enough
                else:
                    self.pick(model, effort, mode)
                self.dialog.assert_not_called()
                self.assertFalse(self.win.choice_writer.pending())
                self.restart().restore(sid)
                self.idle()
                self.assertEqual(self.look(), (model, effort, mode, mode))
                self.assertFalse(self.win.notice.isVisible(), self.win.notice_label.text())
                self.row(sid, whole)
        self.reopen(sid)
        self.assertEqual(self.look()[0], ("codex", "gpt-top"))
        self.chat("Continue")  # the chat itself never lost anything
        self.assertEqual([len(turn["answers"]) for turn in Archive.read(self.win.session)[0]], [1, 1, 1])

    def test_a_damaged_chat_whose_last_task_was_cut_short_shows_what_that_task_used(self):
        used = ("claude", "claude-opus-9-9"), "max"
        for history in (True, False):
            for first in (True, False):  # whether anything came before that task
                with self.subTest(history=history, first=first):
                    w = self.launch("codex", "claude")
                    w.save(lambda d: edit_preferences(d, history=history))
                    w.new()
                    self.idle()
                    self.state()
                    if not first:
                        self.pick(("codex", "gpt-top"), "low", "auto")
                        self.chat("One")
                    self.pick(*used, "manual")
                    self.state(claude={"mode": "quota"})
                    sid = self.chat("Build it")
                    self.state()
                    self.row(sid, flipped(self.row(sid), 200))
                    w = self.restart()
                    w.restore(sid)
                    self.idle()
                    self.assertEqual(self.look(), (*used, "read", "read"))
                    self.assertIn("모델과 권한을 확인하세요", w.notice_label.text())
                    self.assertTrue(w.session.retryable)
                    self.chat("Something else")
                    answer = w.activity.answers[-1]
                    self.assertEqual((answer["provider"], answer["model"], answer["effort"]), ("claude", *used[0][1:], used[1]))
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def test_a_chat_that_is_open_repairs_its_record_with_everything_it_shows(self):
        sid = self.begin()
        self.row(sid, flipped(self.row(sid), 200))
        self.pick(("claude", "claude-opus-9-9"), "max", "manual")
        self.assertEqual(sessions.unseal(self.row(sid)), {"model": ["claude", "claude-opus-9-9"], "effort": "max",
                                                          "access": "manual"})

    def locked(self, body):
        """The user's key does not open this record, nor a fresh one: Windows can't use the key at the moment."""
        real = sessions._dpapi

        def fail(data, encrypt):
            if data in (body[1:], b"Nexus"):
                raise ConfigError("key unavailable")
            return real(data, encrypt)

        return patch.object(sessions, "_dpapi", fail)

    def test_an_unavailable_key_neither_replaces_the_record_nor_loses_the_pick(self):
        sid = self.begin()
        whole = self.row(sid)
        with self.locked(whole):
            self.reopen(sid)
            self.assertEqual(self.look()[-1], "read")
            self.assertNotIn("손상", self.win.notice_label.text())
            self.win.composer.provider.select_choice(("claude", "claude-opus-9-9"))
            self.idle()
            self.assertEqual(self.row(sid), whole)
            self.assertEqual(self.win.choice_writer.pending(), [sid])
        self.win.choice_writer.repeat(sid)
        self.idle()
        saved = sessions.unseal(self.row(sid))
        self.assertEqual((saved["model"], saved["access"]), (["claude", "claude-opus-9-9"], "manual"))
        self.assertFalse(self.win.choice_writer.pending())

    def test_a_damaged_record_is_replaced_once_the_key_works_again(self):
        """This window never saw what the record held. That must not keep the user's pick waiting for ever."""
        for restart in (True, False):
            for name in ("effort", "access"):
                with self.subTest(restart=restart, name=name):
                    sid = self.begin()
                    body = flipped(self.row(sid), 200)
                    self.row(sid, body)
                    w = self.restart() if restart else self.win
                    with self.locked(body):
                        w.restore(self.other)
                        self.idle()
                        w.restore(sid)
                        self.idle()
                        self.assertEqual(self.look()[-1], "read")
                        picker = getattr(w.composer, name)
                        picker.pick({"effort": "low", "access": "manual"}[name])
                        picker.activated.emit(picker.currentIndex())
                        self.idle()
                        self.assertEqual(self.row(sid), body)  # nobody can tell yet whether it is damaged
                        self.assertEqual(w.choice_writer.pending(), [sid])
                    w.choice_writer.repeat(sid)
                    self.idle()
                    saved = sessions.unseal(self.row(sid))
                    self.assertEqual((saved["effort"], saved["access"]),
                                     ("low", "read") if name == "effort" else ("high", "manual"))
                    self.assertFalse(w.choice_writer.pending())
                    w = self.restart()
                    w.restore(sid)
                    self.idle()
                    self.assertFalse(w.notice.isVisible(), w.notice_label.text())
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def test_the_offered_permission_can_be_confirmed(self):
        """Read-only is what a damaged chat opens with. Picking it is a choice like any other, and so is another one."""
        for mode in ("read", "auto"):
            for restart in (False, True):
                with self.subTest(mode, restart=restart):
                    sid = self.begin()
                    body = flipped(self.row(sid), 200)
                    if restart:
                        self.row(sid, body)
                        self.restart().restore(sid)
                        self.idle()
                    else:
                        self.reopen(sid, body)
                    self.win.composer.access.pick(mode)
                    self.win.composer.access.activated.emit(self.win.composer.access.currentIndex())
                    self.idle()
                    self.assertEqual(sessions.unseal(self.row(sid))["access"], mode)
                    self.restart().restore(sid)
                    self.idle()
                    self.assertEqual(self.look()[-1], mode)
                    self.assertFalse(self.win.notice.isVisible(), self.win.notice_label.text())
                    self.win.close()
                    self.wait(lambda: self.win.bus.closed)

    def test_a_permission_that_another_window_picked_in_the_damaged_chat_stays(self):
        """This one only shows read-only because it could not read the record. Nobody chose that here."""
        for theirs in ("manual", "auto", "read"):
            for mine in ("effort", "message", "access"):
                with self.subTest(theirs, mine=mine):
                    sid = self.begin()
                    self.reopen(sid, flipped(self.row(sid), 200))
                    Archive(self.win.store.path, self.win.session.cwd).keep_choices(
                        sid, {"model": ["codex", "gpt-top"], "effort": "high", "access": theirs}, {"access"})
                    if mine == "message":
                        self.chat("Go on")
                    else:
                        picker = getattr(self.win.composer, mine)
                        picker.pick({"effort": "low", "access": "read"}[mine])
                        picker.activated.emit(picker.currentIndex())
                        self.idle()
                    saved = sessions.unseal(self.row(sid))
                    self.assertEqual((saved["effort"], saved["access"]),
                                     ("low" if mine == "effort" else "high", "read" if mine == "access" else theirs))
                    self.assertEqual(self.look()[-1], "read")  # and nothing here is allowed more than it shows
                    self.win.close()
                    self.wait(lambda: self.win.bus.closed)

    def test_another_window_that_repaired_the_record_first_keeps_what_it_stored(self):
        sid = self.begin()
        self.reopen(sid, flipped(self.row(sid), 200))
        mine = Archive(self.win.store.path, self.win.session.cwd)
        mine.keep_choices(sid, {"model": ["claude", "claude-opus-9-9"], "effort": None, "access": "read"}, {"model"})
        self.win.composer.effort.pick("low")
        self.win.composer.effort.activated.emit(self.win.composer.effort.currentIndex())
        self.idle()
        saved = sessions.unseal(self.row(sid))
        self.assertEqual((saved["model"], saved["effort"]), (["claude", "claude-opus-9-9"], "low"))
