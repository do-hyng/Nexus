"""A typed draft may open an idle client. Only Send may give it the conversation or start work."""
from copy import deepcopy
import os
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_chat_choices import ChoiceFixture
from nexus_desktop.tests.test_setting_changes import MODELS
from nexus_terminal import leftovers
from nexus_terminal.config import PROVIDERS


class EarlyStart(ChoiceFixture):
    def fresh(self, name, *, saved=True):
        w = self.win
        self.state()
        w.new()
        self.idle()
        self.pick((name, MODELS[name][0]), "low", "auto")
        if saved:
            sid = self.chat("Remember violet")
            w.new()
            self.idle()
            w.restore(sid)
            self.idle()
        self.assertEqual(w.composer.provider.service(), name)
        self.assertFalse(w.session.pool.hot)
        return w

    def starts(self, name):
        return [c["pid"] for c in self.calls(name) if "opening" in c]

    def type_draft(self, name, action="ok", **options):
        w = self.win
        journal = w.session.journal

        def record():
            return (journal.sid, journal.rev, journal.links, journal.accounts, w.thread_body.count(),
                    set(leftovers.folder().glob("*")), set(self.bin.glob("prompt-*")), len(self.turns()))

        old = deepcopy(record())
        self.state(**{name: {"opening": action, **options}})
        before = len(self.starts(name))
        w.composer.editor.insertPlainText("Draft only")
        self.wait(lambda: len(self.starts(name)) > before, 4)
        if action != "wait":
            self.idle()
        self.assertEqual(old, record())
        self.assertEqual(w.state, "idle")
        self.assertFalse(w.writers.active or w.writers.pending or w.session.pending)
        self.assertFalse(w.notice.isVisible(), w.notice_label.text())
        return self.starts(name)[-1]

    def test_running_antigravity_reopens_only_for_new_secret_paths(self):
        self.launch("agy")
        first, later = self.project / "earlier.key", self.project / ".env.local"
        first.touch()
        self.chat("Read project files")
        later.touch()
        with patch("nexus_terminal.providers.secret_paths", return_value=[(self.project / ".env").as_posix()]):
            self.chat("Short scan")
        self.chat("Review project files")
        start, short, updated = self.turns("agy")
        self.assertEqual(start["pid"], short["pid"])
        self.assertNotEqual(start["pid"], updated["pid"])
        self.assertEqual(start["sid"], updated["sid"])
        for path in (first, later):
            self.assertIn(f"read_file({path.as_posix()})", updated["rules"]["deny"])

    def test_first_message_waits_for_the_same_process_and_next_message_reuses_it(self):
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name=name):
                w = self.fresh(name)
                sid = self.turns(name)[-1]["sid"]
                release = self.bin / "release"
                release.unlink(missing_ok=True)
                pid = self.type_draft(name, "wait")
                w.submit()
                self.assertEqual(w.state, "planning")
                try:
                    QTest.qWait(120)
                    self.assertFalse(w.writers.active)
                    self.assertEqual(self.turns(name)[-1]["sid"], sid)
                finally:
                    release.touch()
                self.idle()
                self.chat("Again")
                self.assertEqual([(c["pid"], c["sid"], c["prompt"]) for c in self.turns(name)[-2:]],
                                 [(pid, sid, "Draft only"), (pid, sid, "Again")])
                self.assertEqual(self.starts(name), [pid])

    def test_new_chat_makes_no_record_and_send_applies_later_model_and_effort(self):
        self.launch("codex", "claude")
        for name in ("codex", "claude"):
            with self.subTest(name=name):
                w = self.fresh(name, saved=False)
                pid = self.type_draft(name)
                if name == "codex":
                    self.assertTrue(any(c.get("config_read") for c in self.calls(name)))
                    self.assertFalse(any(c.get("base") for c in self.calls(name)))
                    self.assertFalse(self.connections(name))
                else:
                    self.assertEqual(len(self.connections(name)), 1)
                model = MODELS[name][1]
                self.pick((name, model), "high", "auto")
                w.submit()
                self.idle()
                turn, = self.turns(name)
                self.assertEqual((turn["prompt"], turn["model"], turn["effort"]), ("Draft only", model, "high"))
                if name == "claude":
                    self.assertTrue(leftovers.noted(name, turn["sid"]))
                self.assertEqual(turn["pid"], pid)

    def test_codex_keeps_changed_rules_out_until_send_and_accepts_an_immediate_followup(self):
        self.launch("codex")
        w = self.fresh("codex")
        w.save(lambda cfg: edit_preferences(cfg, instructions="Use violet ink."))
        pid = self.type_draft("codex", mode="await_addition")
        self.assertFalse(any(c.get("injected") for c in self.calls("codex")))
        w.submit()
        self.wait(lambda: w.accept and len(self.turns("codex")) == 2)
        self.send("Two copies")
        self.idle()
        self.assertEqual(self.starts("codex"), [pid])
        self.assertEqual([c["addition"] for c in self.calls("codex") if "addition" in c], ["Two copies"])
        self.assertEqual(self.rules_told("codex").count("Use violet ink."), 1)

    def test_a_replaced_client_and_a_new_antigravity_session_wait_for_send(self):
        self.launch("claude", "agy")
        w = self.fresh("claude")
        pid = self.type_draft("claude")
        with (self.bin / "claude.py").open("a", encoding="utf-8") as f:
            f.write("\n# client update\n")
        w.submit()
        self.idle()
        first, second = self.turns("claude")
        self.assertNotEqual(second["pid"], pid)
        self.assertEqual((first["sid"], "Draft only"), (second["sid"], second["prompt"]))

        w = self.fresh("agy", saved=False)
        self.state(agy={"opening": "ok"})
        w.composer.editor.insertPlainText("New request")
        self.wait(lambda: w.session.checking and w.session.checking[-1].done())
        QTest.qWait(50)
        self.idle()
        self.assertFalse(self.starts("agy"))
        w.submit()
        self.idle()
        self.assertEqual(self.starts("agy"), [self.turns("agy")[0]["pid"]])

    def test_changed_permission_and_instructions_are_applied_after_the_draft(self):
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name=name):
                w = self.fresh(name)
                pid = self.type_draft(name)
                w.save(lambda cfg: edit_preferences(cfg, instructions=f"Remember {name}."))
                self.pick((name, MODELS[name][1]), "high", "read")
                w.submit()
                self.idle()
                first, second = self.turns(name)
                self.assertNotEqual(second["pid"], pid)
                self.assertEqual((second["sid"], second["model"], second["effort"]), (first["sid"], MODELS[name][1], "high"))
                self.assertIn(f"Remember {name}.", self.rules_told(name))
                if name == "codex":
                    self.assertEqual(self.connections(name)[-1]["scope"], "read-only")
                elif name == "claude":
                    self.assertIn("plan", second["args"])
                else:
                    self.assertIn("write_file(*)", second["rules"]["deny"])

    def test_draft_prepares_only_the_last_service_selected_before_send(self):
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                w = self.fresh(name)
                before = {p: len(self.starts(p)) for p in PROVIDERS}
                self.state(**{p: {"opening": "ok"} for p in PROVIDERS})
                others = [p for p in PROVIDERS if p != name]
                picker = w.composer.provider
                picker.select_choice((others[0], MODELS[others[0]][0]))
                w.composer.editor.insertPlainText("Two routes")
                self.wait(lambda: w.session.checking and w.session.checking[-1].done())
                self.idle()
                picker.select_choice((others[1], MODELS[others[1]][0]))
                picker.select_choice((name, MODELS[name][0]))
                self.wait(lambda: len(self.starts(name)) > before[name], 4)
                self.idle()
                self.assertEqual(len(self.starts(others[1])), before[others[1]])
                pid = self.starts(name)[-1]
                w.submit()
                self.idle()
                self.assertEqual((self.turns(name)[-1]["pid"], self.turns(name)[-1]["prompt"]), (pid, "Two routes"))
                self.state()

    def test_switch_keeps_other_client_even_when_preparation_fails(self):
        self.launch("codex", "claude")
        w = self.fresh("claude")
        self.pick(("codex", MODELS["codex"][0]), "low", "auto")
        self.chat("Use three shades")
        other = w.session.pool.hot["codex"]
        self.pick(("claude", MODELS["claude"][0]), "low", "auto")
        self.type_draft("claude", "fail", user="other")
        self.assertIsNone(w.session.checking)
        self.assertIs(w.session.pool.hot["codex"], other)
        w.composer.editor.clear()
        self.wait(lambda: not w.chat.typing)  # textChanged is queued.
        pid = self.type_draft("claude")
        w.submit()
        self.idle()
        turn = self.turns("claude")[-1]
        self.assertEqual(turn["pid"], pid)
        self.assertIn("Use three shades", turn["prompt"])
        self.assertIs(w.session.pool.hot["codex"], other)

    def test_external_login_change_after_typing_uses_cached_check_once(self):
        os.environ["CODEX_HOME"] = str(self.tmp)
        (self.tmp / "auth.json").write_bytes(b"one")
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name=name):
                w = self.fresh(name)
                pid = self.type_draft(name)
                self.state(**{name: {"user": "second"}})
                if name == "codex":
                    (self.tmp / "auth.json").write_bytes(b"two-two")
                w.submit()
                self.idle()
                notice = "로그인한 계정이 바뀌어 지금 계정으로 이어 갑니다."
                first, second = self.turns(name)
                self.assertEqual((first["sid"], "Draft only"), (second["sid"], second["prompt"]))
                if name != "codex":  # Codex independently detects the changed login file at Send.
                    self.assertEqual(second["pid"], pid)
                    self.assertNotIn(notice, [l.text() for l in w.thread_view.findChildren(QLabel)])
                    self.chat("Next")
                    second = self.turns(name)[-1]
                    self.assertEqual((first["sid"], "Next"), (second["sid"], second["prompt"]))
                self.assertNotEqual(second["pid"], pid)
                labels = [l.text() for l in w.thread_view.findChildren(QLabel)]
                self.assertEqual(labels.count(notice), 1)

    def test_failed_or_missing_resume_is_silent_and_recovery_waits_for_send(self):
        self.launch(*PROVIDERS)
        for name in PROVIDERS:
            for gone in (False, True):
                with self.subTest(name=name, gone=gone):
                    w = self.fresh(name)
                    original = self.turns(name)[-1]
                    count = len(self.connections(name))
                    self.type_draft(name, "ok" if gone else "fail", gone=gone, user="other")
                    self.assertFalse(w.session.pool.hot)
                    for c in self.connections(name)[count:]:
                        self.assertEqual(c["sid"], original["sid"])
                    # The user signed back in to the original account after the failed startup.
                    self.state(**{name: {"gone": gone}})
                    w.submit()
                    self.idle()
                    labels = [l.text() for l in w.thread_view.findChildren(QLabel)]
                    self.assertNotIn("로그인한 계정이 바뀌어 지금 계정으로 이어 갑니다.", labels)
                    last = self.turns(name)[-1]
                    self.assertEqual(last["sid"] != original["sid"], gone)
                    self.assertEqual(last["prompt"].count("Remember violet"), int(gone))
                    self.assertEqual(last["prompt"].count("Draft only"), 1)

    def test_stop_switch_folder_sign_in_and_exit_interrupt_a_hung_start(self):
        self.launch(*PROVIDERS)
        for name, action in (("codex", "stop"), ("agy", "folder"), ("claude", "login"), ("claude", "close")):
            with self.subTest(name=name, action=action):
                w = self.fresh(name)
                pid = self.type_draft(name, "wait")
                proc = w.session.pool.hot[name].pipe.proc
                if action == "stop":
                    w.submit()
                    QTest.qWait(40)  # The input has been seen empty before the user presses Stop.
                    QTest.keyClick(w.composer.editor, Qt.Key.Key_Escape)
                elif action == "folder":
                    folder = self.tmp / "Other"
                    folder.mkdir()
                    w.new(folder=str(folder))
                elif action == "login":
                    with patch("nexus_desktop.window.subprocess.Popen") as login:
                        login.return_value.poll.return_value = None
                        w.login(name)
                    login.return_value.poll.return_value = 0
                    w.follow_logins()
                else:
                    w.close()
                self.wait(lambda: proc.poll() is not None, 3)
                self.assertFalse(any(c["pid"] == pid for c in self.turns()))
                if action == "close":
                    self.wait(lambda: w.bus.closed, 3)
                else:
                    self.idle()
                if action == "stop":
                    self.assertEqual(w.composer.editor.toPlainText(), "Draft only")
                    QTest.qWait(50)
                    self.assertIsNone(w.session.checking)  # Returning the draft is not typing another character.
                    self.assertEqual(self.starts(name), [pid])
                if action == "folder":
                    self.assertEqual(w.session.cwd, str(folder))
                    self.state()
                    self.send("New place", provider=name)
                    self.idle()
                    self.assertEqual(self.turns(name)[-1]["cwd"], str(folder))
