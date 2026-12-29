"""A safe permission for this opening is not a request to change the saved chat."""
from contextlib import nullcontext
from unittest.mock import patch

from nexus_desktop import engine
from nexus_desktop.engine import Archive
from nexus_desktop.tests import test_retry_identity
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_model_access import choose
from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal


class ChoiceRecovery(ChoiceFixture):
    def test_a_late_permission_never_replaces_a_newer_read_only_choice_after_a_failed_first_open(self):
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))
        w = self.launch("codex")
        for reopen in (False, True, "key unavailable"):
            for still_locked in (False, True):
                with self.subTest(reopen=reopen, still_locked=still_locked):
                    w.new()
                    self.idle()
                    self.pick(("codex", "gpt-top"), "high", "manual")
                    sid = self.chat("First")
                    w = self.restart()
                    with patch.object(Archive, "choices", return_value=None):
                        w.restore(sid)
                        self.idle()
                    archive = Archive(w.store.path, w.session.cwd)
                    with patch.object(Archive, "keep_choices", side_effect=ConfigError("locked")):
                        locked = patch.object(Journal, "connect", side_effect=ConfigError("locked"))
                        with locked if still_locked else nullcontext():
                            choose(w.composer.access, "auto")
                            self.idle()
                    self.assertEqual(w.choice_writer.pending(), [sid])
                    archive.keep_choices(sid, {"access": "read"}, {"access"})
                    if reopen:
                        w.new()
                        self.idle()
                        # A row first seen *after* the pick isn't its original baseline.
                        error = patch.object(engine, "unseal", side_effect=ConfigError("key unavailable"))
                        with error if reopen == "key unavailable" else nullcontext():
                            w.restore(sid)
                            self.idle()
                        self.assertEqual(self.look()[-1], "read")
                    w.choice_writer.repeat(sid)
                    self.idle()
                    self.assertEqual(Archive.choices(w.session)["access"], "read")
                    self.assertFalse(w.choice_writer.pending())

    def test_a_failed_first_read_is_retried_before_falling_back_to_the_last_turn(self):
        w = self.launch("codex", "claude")
        self.pick(("codex", "gpt-top"), "high", "manual")
        sid = self.chat("First")
        self.pick(("claude", "claude-opus-9-9"), "low", "read")
        stored = Archive.choices(w.session)
        w = self.restart()
        with patch.object(Archive, "choices", side_effect=[None, stored]):
            w.restore(sid)
            self.idle()
        self.assertEqual(self.look(), (("claude", "claude-opus-9-9"), "low", "read", "read"))
        self.assertFalse(w.session.choices_unread)

    def test_a_pending_effort_keeps_its_model_after_a_read_failure(self):
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))
        w = self.launch("codex", "claude")
        self.pick(("codex", "gpt-top"), "high", "manual")
        sid = self.chat("First")
        self.pick(("claude", "claude-opus-9-9"), "high", "manual")
        with patch.object(Archive, "keep_choices", side_effect=ConfigError("locked")):
            self.effort()
        self.assertEqual(list(w.choice_writer.wanted[sid][2]), ["effort"])
        w.new()
        self.idle()
        with patch.object(Archive, "choices", return_value=None):
            w.restore(sid)
            self.idle()
        self.assertEqual(self.look(), (("claude", "claude-opus-9-9"), "low", "read", "read"))
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session)["effort"], "low")
        self.chat("Second")
        answer = w.activity.answers[-1]
        self.assertEqual((answer["provider"], answer["effort"]), ("claude", "low"))

    def test_retry_after_restart_preserves_the_model_if_the_choices_cannot_be_read_later(self):
        w = self.launch("codex", "claude")
        self.pick(("claude", "claude-opus-9-9"), "high", "manual")
        self.state(claude={"mode": "quota"})
        sid = self.chat("First")
        self.assertTrue(w.session.retryable)
        self.state()
        w = self.restart()
        w.restore(sid)
        self.idle()
        test_retry_identity.RetryIdentity.retry(self, w)
        self.assertFalse(w.session.retryable)
        w = self.restart()
        with patch.object(Archive, "choices", return_value=None):
            w.restore(sid)
            self.idle()
        self.assertEqual(self.look(), (("claude", "claude-opus-9-9"), "high", "read", "read"))
        self.assertIn("모델", w.notice_label.text())
        self.chat("Second")
        answer = w.activity.answers[-1]
        self.assertEqual((answer["provider"], answer["effort"]), ("claude", "high"))

    def trouble(self, *, pending=None, blank=False, fresh=False):
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))
        w = self.launch("codex", "claude")
        if not blank:
            other = self.chat("Other chat")
            w.new()
            self.idle()

        self.pick(("codex", "gpt-top"), None, "auto" if pending == "access" else "manual")
        sid = self.chat("First")
        if pending:
            with patch.object(Archive, "keep_choices", side_effect=ConfigError("temporary write failure")):
                if pending == "model":
                    w.composer.provider.select_choice(("claude", "claude-opus-9-9"))
                else:
                    self.pick(("codex", "gpt-top"), None, "manual")
                self.idle()
            self.assertEqual(list(w.choice_writer.wanted[sid][2]), [pending])
        if blank:
            w.new()
        else:
            w.restore(other)
        self.idle()
        if fresh:
            w = self.restart()
        unseal = engine.unseal

        def unread(raw):
            value = unseal(raw)
            if isinstance(value, dict) and value.get("model") == ["codex", "gpt-top"]:
                raise ConfigError("temporary read failure")
            return value

        with patch.object(engine, "unseal", unread):
            w.restore(sid)
            self.idle()
        self.assertEqual(self.look()[-1], "read")
        return w, sid

    def test_model_waiting_does_not_hide_the_read_error(self):
        w, sid = self.trouble(pending="model")
        self.assertIn("읽기 전용으로 열었습니다", w.notice_label.text())
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[0], ("claude", "claude-opus-9-9"))
        self.assertEqual(self.look()[-1], "manual")
        self.chat("Continue")
        self.assertEqual(len(self.turns("claude")), 1)

    def test_return_from_an_empty_chat_keeps_what_is_stored(self):
        w, sid = self.trouble(blank=True)
        self.assertEqual(Archive.choices(w.session)["access"], "manual")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[-1], "manual")

    def effort(self):
        picker = self.win.composer.effort
        choose(picker, "low")
        picker.activated.emit(picker.currentIndex())
        self.idle()

    def test_an_unreadable_row_survives_an_unrelated_change_and_retry(self):
        w, sid = self.trouble()
        before = Archive.choices(w.session)
        with patch.object(engine, "unseal", side_effect=ConfigError("still unreadable")):
            self.effort()
        self.assertEqual(Archive.choices(w.session), before)
        self.assertIn(sid, w.choice_writer.pending())
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session), {**before, "effort": "low"})
        self.assertEqual(self.look()[-1], "read")
        self.assertEqual(w.choice_writer.pending(), [])

    def test_a_pending_permission_is_preserved_without_granting_it_while_unverified(self):
        w, sid = self.trouble(pending="access")
        self.effort()
        self.assertEqual(self.look()[-1], "read")
        self.assertEqual(Archive.choices(w.session)["access"], "manual")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[-1], "manual")

    def select_read(self):
        picker = self.win.composer.access
        picker.pick("read")
        picker.activated.emit(picker.currentIndex())
        self.idle()

    def test_selecting_read_explicitly_persists_it_even_when_already_restricted(self):
        w, sid = self.trouble(pending="model")
        self.select_read()
        self.assertEqual(Archive.choices(w.session)["access"], "read")
        self.restart().restore(sid)
        self.idle()
        self.assertEqual(self.look()[-1], "read")

    def first_read_and_save_failed(self):
        w, sid = self.trouble(fresh=True)
        with patch.object(engine, "unseal", side_effect=ConfigError("still unreadable")):
            self.select_read()
        self.assertIn(sid, w.choice_writer.pending())
        self.assertEqual(Archive.choices(w.session)["access"], "manual")
        return w, sid

    def test_explicit_read_survives_a_failed_first_open_and_first_save(self):
        w, sid = self.first_read_and_save_failed()
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session)["access"], "read")

    def test_the_pick_counts_if_the_store_was_locked_when_the_chat_opened_and_when_it_was_made(self):
        """Nothing was ever read here, so nothing tells a newer choice from an older one. The pick was taken for the older."""
        self.enterContext(patch("nexus_desktop.workspace.SAVE_AGAIN", 60_000))
        real = Archive.choices

        def locked(session, **kwargs):
            if kwargs.get("fallback", True):
                return real(session, **kwargs)
            with patch.object(Journal, "connect", side_effect=ConfigError("database is locked")):
                return real(session, **kwargs)

        for before, name, value in (("manual", "access", "read"), ("auto", "access", "read"), ("read", "access", "manual"),
                                    ("manual", "effort", "low"), ("auto", "provider", ("claude", "claude-opus-9-9"))):
            with self.subTest(before, name=name, value=value):
                w = self.launch("codex", "claude")
                w.new()
                self.idle()
                self.pick(("codex", "gpt-top"), "high", before)
                sid = self.chat("First")
                w = self.restart()
                with patch.object(Archive, "choices", staticmethod(locked)):
                    w.restore(sid)
                    self.idle()
                self.assertEqual(self.look()[-1], "read")  # until it can be read
                with patch.object(Archive, "keep_choices", side_effect=ConfigError("database is locked")):
                    picker = getattr(w.composer, name)
                    if name == "provider":
                        picker.select_choice(value)
                    else:
                        picker.pick(value)
                        picker.activated.emit(picker.currentIndex())
                    self.idle()
                self.assertEqual(w.choice_writer.pending(), [sid])
                w.choice_writer.repeat(sid)
                self.idle()
                self.assertFalse(w.choice_writer.pending())
                saved = Archive.choices(w.session)
                self.assertEqual(saved["access"], value if name == "access" else before)
                self.assertEqual(saved["model"][0], "claude" if name == "provider" else "codex")
                if name == "effort":
                    self.assertEqual(saved["effort"], value)
                w = self.restart()
                w.restore(sid)
                self.idle()
                self.assertEqual(self.look()[-1], saved["access"])
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_recovered_first_open_respects_a_newer_permission_from_another_window(self):
        w, sid = self.first_read_and_save_failed()
        Archive(w.store.path, w.session.cwd).keep_choices(sid, {"access": "auto"}, {"access"})
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        w.choice_writer.repeat(sid)
        self.idle()
        self.assertEqual(Archive.choices(w.session)["access"], "auto")
