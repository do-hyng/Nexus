"""One look-up that fails must not stop a chat, take its models away or part a message from a running task."""
import threading
from dataclasses import replace
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from nexus_desktop import window
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_terminal import app, providers, team
from nexus_terminal.config import PROVIDERS, ConfigError

PICKED = {"codex": ("gpt-top", "high"), "claude": ("claude-opus-9-9", "max"), "agy": ("gemini-9-pro", "low")}


class Lookups(DesktopFixture):
    def silent(self, name, *questions):
        """The client gives no answer in time to these questions, like on a busy computer. The rest works."""
        real, exe = providers.process.capture, providers.command(name)

        def capture(cmd, *args, **kwargs):
            asked = "status" if any("status" in part for part in cmd[len(exe):]) else (
                "models" if "models" in cmd or "--safe-mode" in cmd else "")
            return (None, "") if cmd[:len(exe)] == exe and asked in questions else real(cmd, *args, **kwargs)

        return patch.object(providers.process, "capture", side_effect=capture)

    def listed(self, name):
        """Whether the window has a list from the client itself, not only the names Nexus falls back to."""
        return any(not model.provisional for model in self.win.catalogs.get(name, ()))

    def look_up(self, name):
        self.win.refresh_provider(name, True)
        self.wait(lambda: name not in self.win.fetching)

    def pick(self, name):
        model, effort = PICKED[name]
        w = self.win
        w.composer.provider.select_choice((name, model))
        w.composer.effort.pick(effort)
        w.composer.effort.activated.emit(w.composer.effort.currentIndex())
        self.idle()

    def ran(self, name):
        """What the client really got in its last turn: the picked model and effort, and nothing else."""
        model, effort = PICKED[name]
        answer = self.win.activity.answers[-1]
        self.assertEqual((answer["provider"], answer["model"], answer["effort"]),
                         (name, f"{model}-{effort}" if name == "agy" else model, effort))

    def replace(self, name, old, new):
        script = self.bin / f"{name}.py"
        text = script.read_text(encoding="utf-8")
        self.assertIn(old, text)
        script.write_text(text.replace(old, new), encoding="utf-8")


class FailedLookup(Lookups):
    def test_models_stay_usable_after_a_failed_look_up(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            w.new()
            self.idle()
            self.pick(name)
            before, turns = list(w.catalogs[name]), 0
            for question in ("status", "models"):
                with self.subTest(name, question=question):
                    with self.silent(name, question):
                        self.look_up(name)
                    self.assertEqual(w.states[name].ready, question == "models")
                    self.assertEqual(w.catalogs[name], before)
                    picker = w.composer.provider
                    self.assertFalse(picker.currentData(picker.UNAVAILABLE), picker.currentText())
                    self.send(f"Message without an answer about {question}")
                    self.idle()
                    turns += 1
                    self.assertEqual(len(self.turns(name)), turns, w.notice_label.text())
                    self.ran(name)
                    w.refresh_catalogs()  # what the clock does every minute
                    self.wait(lambda: not w.fetching)
                    self.assertTrue(w.states[name].ready)

    def test_a_look_ahead_without_an_answer_keeps_the_list_of_the_chat(self):
        """Claude's aliases took its place then, and none of them is the one model the user allows."""
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            for question in ("status", "models"):
                for allowed in (None, [PICKED[name][0]]):
                    with self.subTest(name, question=question, allowed=allowed):
                        w.save(lambda d: d["providers"][name].pop("allowed_models", None) if allowed is None else
                               d["providers"][name].update(allowed_models=allowed))
                        w.new()
                        self.idle()
                        self.pick(name)
                        self.send("First")
                        self.idle()
                        known = w.session._catalogs[name]
                        w.session._catalogs[name] = replace(known, when=known.when - app.CATALOG_TTL)
                        with self.silent(name, question):
                            w.look_ahead(w.chat)
                            self.wait(lambda: not w.bus.callbacks)
                            QTest.qWait(50)
                        self.assertEqual(w.session._catalogs[name].models, known.models)
                        count = len(self.turns(name))
                        self.send("Hello")
                        self.idle()
                        self.assertEqual(len(self.turns(name)), count + 1, w.notice_label.text())
                        self.ran(name)

    def test_a_failed_refresh_is_shown_in_the_settings_while_the_models_stay_selectable(self):
        w = self.launch(*PROVIDERS)
        w.open_settings(1)
        for name in PROVIDERS:
            manage, note, reload_button = w.settings.model_access[name]
            for question in ("status", "models"):
                with self.subTest(name, question=question):
                    count = note.text()
                    self.assertIn("모델", count)
                    with self.silent(name, question):
                        reload_button.click()
                        self.wait(lambda: name not in w.fetching)
                    self.assertEqual((note.text(), manage.isEnabled()), ("목록 확인 필요", True))
                    reload_button.click()
                    self.wait(lambda: name not in w.fetching)
                    self.assertEqual((note.text(), manage.isEnabled()), (count, True))
        w.close_settings()

    def test_a_failed_check_of_the_balance_keeps_the_models_too(self):
        w = self.launch(*PROVIDERS)
        for name in PROVIDERS:
            with self.subTest(name):
                self.wait(lambda: not w.usage.pending)
                before = list(w.catalogs[name])
                w.catalog_times[name] = float("-inf")
                with self.silent(name, "status"):
                    w.usage.request(name, True)
                    self.wait(lambda: not w.usage.pending)
                self.assertFalse(w.states[name].ready)
                self.assertEqual(w.catalogs[name], before)
                self.assertIn(name, w.session._catalogs)
                w.refresh_catalogs()
                self.wait(lambda: not w.fetching)
                self.assertTrue(w.states[name].ready)

    def saved_chats(self):
        self.launch(*PROVIDERS)
        chats = {}
        for name in PROVIDERS:
            self.win.new()
            self.idle()
            self.pick(name)
            self.send("First")
            self.idle()
            chats[name] = self.win.active_id
        self.win.close()
        self.wait(lambda: self.win.bus.closed)
        return chats

    def test_a_chat_whose_models_were_never_listed_can_go_on(self):
        chats = self.saved_chats()
        for question in ("status", "models"):
            for name, sid in chats.items():
                with self.subTest(name, question=question):
                    count = len(self.turns(name))
                    with self.silent(name, question):
                        w = self.launch()
                        self.wait(lambda: not w.fetching)
                    self.assertFalse(self.listed(name))
                    w.restore(sid)
                    self.idle()
                    self.send("Second")
                    self.idle()
                    self.assertEqual(len(self.turns(name)), count + 1, w.notice_label.text())
                    self.ran(name)
                    self.wait(lambda: not w.fetching)
                    self.assertTrue(self.listed(name))  # the window has the planner's list now
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def test_a_failed_first_look_up_is_repeated_within_a_minute(self):
        for name in PROVIDERS:
            for question in ("status", "models"):
                with self.subTest(name, question=question):
                    with self.silent(name, question):
                        w = self.launch(*PROVIDERS)
                        self.wait(lambda: not w.fetching)
                    self.assertFalse(self.listed(name))
                    w.refresh_catalogs()  # what the clock does every minute
                    self.wait(lambda: not w.fetching)
                    self.assertTrue(w.states[name].ready and self.listed(name))
                    self.assertIn(name, w.session._catalogs)
                    w.close()
                    self.wait(lambda: w.bus.closed)

    def test_a_chat_keeps_the_list_it_read_by_itself_while_the_window_gets_none(self):
        chats, real = self.saved_chats(), window.available_models
        for name, sid in chats.items():
            def fails(who, *args, name=name):
                if who == name:
                    raise ConfigError("no answer")
                return real(who, *args)

            with self.subTest(name), patch.object(window, "available_models", fails):
                w = self.launch()
                w.restore(sid)
                self.idle()
                count, turns = self.lists(), len(self.turns(name))
                for text in ("Second", "Third"):
                    self.send(text)
                    self.idle()
                    self.ran(name)
                    w.refresh_catalogs()
                    self.wait(lambda: not w.fetching)
                    self.assertFalse(self.listed(name))
                self.assertEqual((len(self.turns(name)), self.lists()), (turns + 2, count + 1), w.notice_label.text())
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_a_client_that_gives_no_list_is_not_asked_before_every_message(self):
        """Claude goes on with its aliases then. The question can take ten seconds, so a chat asks it once."""
        with self.silent("claude", "models") as capture:
            def asked():
                return sum("--safe-mode" in call.args[0] and "/usage" not in call.args[0] for call in capture.call_args_list)

            w, counts = self.launch("claude"), []
            for text in ("First", "Second", "Third"):
                before = asked()
                self.send(text)
                self.idle()
                counts.append(asked() - before)
                w.refresh_catalogs()  # the window goes on trying
                self.wait(lambda: not w.fetching)
            self.assertEqual(len(self.turns("claude")), 3, w.notice_label.text())
            self.assertEqual(counts[1:], [0, 0])

    def test_a_message_sent_before_the_list_arrives(self):
        w = self.launch(*PROVIDERS)
        real = window.available_models
        for name in PROVIDERS:
            with self.subTest(name):
                w.new()
                self.idle()
                self.pick(name)
                gate = threading.Event()
                self.addCleanup(gate.set)
                with patch.object(window, "available_models", lambda *args: (gate.wait(60), real(*args))[1]):
                    w.forget_lookup(name)  # like after signing in or switching the service on
                    w.refresh_provider(name)
                    self.assertFalse(self.listed(name))
                    self.send("Sent at once")
                    self.wait(lambda: w.state != "idle" or w.notice.isVisible())
                    self.wait(lambda: w.state == "idle")
                    self.assertIn(name, w.fetching)
                    self.assertEqual(len(self.turns(name)), 1, w.notice_label.text())
                    self.ran(name)
                    gate.set()
                    self.wait(lambda: not w.fetching)
                    self.assertTrue(self.listed(name))

    def test_a_picked_model_is_never_replaced_when_the_list_is_missing(self):
        chats = self.saved_chats()
        for name, old, new in (("codex", "gpt-top", "gpt-next"), ("agy", "gemini-9-pro", "gemini-10-pro")):
            with self.subTest(name):
                with self.silent(name, "status", "models"):
                    w = self.launch()
                    self.wait(lambda: not w.fetching)
                self.replace(name, old, new)
                w.restore(chats[name])
                self.idle()
                self.send("Second")
                self.idle()
                self.assertEqual(len(self.turns(name)), 1)
                self.assertEqual(w.composer.editor.toPlainText(), "Second")
                self.assertIn(old, w.notice_label.text())
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_the_planner_goes_on_with_the_list_the_same_client_gave_before(self):
        """The window looks up every ten minutes, but not while it is minimized or a long task is on screen."""
        w = self.launch(*PROVIDERS)
        for name, old, new in (("codex", "gpt-top", "gpt-next"), ("agy", "gemini-9-pro", "gemini-10-pro"), ("claude", "", "")):
            with self.subTest(name):
                w.new()
                self.idle()
                self.pick(name)
                self.send("First")
                self.idle()
                known = w.session._catalogs
                known[name] = replace(known[name], when=known[name].when - app.CATALOG_TTL - 1)
                with self.silent(name, "models"):
                    self.send("Its list is older than ten minutes")
                    self.idle()
                self.assertEqual(len(self.turns(name)), 2, w.notice_label.text())
                self.ran(name)
                if old:  # another client gets no benefit of the doubt
                    self.replace(name, old, new)
                    with self.silent(name, "models"):
                        self.send("Its client was replaced")
                        self.idle()
                    self.assertEqual(len(self.turns(name)), 2)
                    self.assertEqual(w.composer.editor.toPlainText(), "Its client was replaced")
                    w.composer.editor.clear()

    def lists(self):
        return sum(c["args"] in (["debug", "models"], ["models"]) or "--safe-mode" in c["args"] and "metadata" not in c
                   for c in self.calls())

    def test_new_and_reopened_chats_and_their_helpers_start_with_the_lists_the_window_has(self):
        w = self.launch(*PROVIDERS)
        self.assertEqual(self.lists(), 3)
        chats = []
        self.state(codex={"handoffs": [{"role": "review", "task": "Check the result", "service": "claude"}]})
        for name in PROVIDERS:
            w.new()
            self.idle()
            self.send("First", provider=name)
            self.idle()
            chats.append(w.active_id)
        for sid in chats:
            w.restore(sid)
            self.idle()
            self.send("Second")
            self.idle()
        self.assertGreater(len(self.turns("claude")), 2)  # the helper took part
        self.assertEqual(self.lists(), 3)

    def test_a_kept_list_is_never_taken_for_that_of_a_new_client(self):
        w = self.launch("codex")
        self.replace("codex", "gpt-mid", "gpt-replacement")
        with self.silent("codex", "models"):
            self.look_up("codex")
        self.assertTrue(w.states["codex"].ready)
        self.assertIn("gpt-mid", [m.name for m in w.catalogs["codex"]])
        page = w.create_chat(str(self.project))
        w.pages.addWidget(page)
        for session in (w.session, page.session):
            self.assertEqual(session.prepare("Automatic", {}).stages[0].model, "gpt-replacement")


class RunningRetry(Lookups):
    def follow(self, origin, lost, ctrl):
        """A retry runs in the background while the list of its service is lost. Back there, a message belongs to it."""
        w = self.launch(*PROVIDERS)
        w.save(lambda d: (team.set_main(d, provider=origin, model=None, effort=None),
                          d["providers"][origin].update(allowed_models=[PICKED[origin][0]])))
        self.idle()
        self.state(**{origin: {"mode": "quota"}})
        self.send("First request")
        self.idle()
        self.assertTrue(w.session.retryable)
        chat, sid = w.chat, w.active_id
        self.state(**{origin: {"text": "First reply", "delay": 5}})
        chat.retry()
        self.wait(lambda: w.prompt or w.accept)
        if w.prompt:
            w.prompt.yes.click()
        self.wait(lambda: w.accept and len(self.turns(origin)) == 2)
        w.new()
        self.wait(lambda: w.chat is not chat and w.state == "idle")
        if lost == "silent":
            with self.silent(origin, "status"):
                self.look_up(origin)
        else:
            catalog = providers.catalog

            def replaced(name, folder):
                with (self.bin / f"{origin}.py").open("a", encoding="utf-8") as script:
                    script.write("\n# a new version, installed meanwhile\n")
                return catalog(name, folder)

            with patch.object(providers, "catalog", replaced):
                self.look_up(origin)
            self.assertFalse(self.listed(origin))
        w.restore(sid)
        self.wait(lambda: w.chat is chat)
        self.assertEqual(w.state, "running")
        self.assertFalse(chat.reserves())
        w.composer.editor.setPlainText("Also mention the second file")
        QTest.keyClick(w.composer.editor, Qt.Key.Key_Return,
                       Qt.KeyboardModifier.ControlModifier if ctrl else Qt.KeyboardModifier.NoModifier)
        QTest.qWait(50)
        self.assertEqual((chat.state, chat.messages.waiting, chat.handing_over), ("running", "", False))
        self.idle()
        self.assertEqual({c["name"] for c in self.turns()}, {origin})
        self.assertIn("Also mention the second file", str(self.calls(origin)))
        answers = w.session.capture
        self.assertTrue(all(a["ok"] for a in answers[1:]), answers)

    def test_codex_after_a_failed_look_up(self):
        self.follow("codex", "silent", ctrl=True)

    def test_antigravity_after_a_failed_look_up(self):
        self.follow("agy", "silent", ctrl=False)

    def test_claude_after_a_failed_look_up(self):
        self.follow("claude", "silent", ctrl=True)

    def test_codex_after_its_program_was_replaced(self):
        self.follow("codex", "replaced", ctrl=False)

    def test_antigravity_after_its_program_was_replaced(self):
        self.follow("agy", "replaced", ctrl=True)

    def test_claude_after_its_program_was_replaced(self):
        self.follow("claude", "replaced", ctrl=False)
