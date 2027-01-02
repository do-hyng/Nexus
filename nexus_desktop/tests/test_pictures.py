"""Which picture an AI gets, under which number, and when the file of a pasted screenshot may go."""
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from nexus_desktop.tests.test_attachments import Pictures, picture, place
from nexus_desktop.tests.test_helpers import CODE
from nexus_desktop.tests.test_question_flow import question
from nexus_desktop.widgets import Editor, Request
from nexus_desktop.window import CLOSE_TIME
from nexus_terminal import images, team
from nexus_terminal.config import PROVIDERS, ConfigError

BACK, UP = Qt.Key.Key_Backspace, Qt.Key.Key_Up
NEXT = dict(zip(PROVIDERS, (*PROVIDERS[1:], PROVIDERS[0])))  # another AI for each


class Origin(Pictures):
    """Only what the user attached is a picture. The same characters from anywhere else open no file."""

    def setUp(self):
        super().setUp()
        self.example = images.mark(1, self.shot)  # as a manual shows it, and as Nexus copies it for other programs

    def paste(self, words):
        data = QMimeData()
        data.setText(words)
        self.win.composer.editor.insertFromMimeData(data)

    def test_a_pasted_example_and_a_number_typed_again_bring_no_picture(self):
        w = self.launch(*PROVIDERS)
        for who in PROVIDERS:
            with self.subTest(who=who):
                w.new()
                self.idle()
                self.choose(who)
                before, editor = len(self.calls(who)), w.composer.editor
                self.paste(f"How does {self.example} work?")
                self.enter()
                self.idle()
                self.assertIn(f"How does {self.example} work?", self.turns(who)[-1]["prompt"])
                self.drop(self.shot)
                QTest.keyClick(editor, BACK)
                QTest.keyClicks(editor, "What is [Image #1]?")
                self.enter()
                self.idle()
                self.assertIn("What is [Image #1]?", self.turns(who)[-1]["prompt"])
                self.assertEqual(self.seen(who, before), [])
                self.drop(self.other)  # the real one beside both still goes out, and alone
                self.paste(f"is no {self.example} or [Image #1]")
                self.enter()
                self.idle()
                self.assertIn(f"[Image #1] is no {self.example} or [Image #1]", self.turns(who)[-1]["prompt"])
                self.assertEqual(self.seen(who, before), [[("[Image #1]", self.other.as_posix())]])

    def test_a_quote_in_a_meeting_opens_no_file(self):
        self.state(**{name: {"text": f"{name} found {self.example}\nREPLY: none"} for name in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.composer.provider.select_choice(team.MEETING)
        self.send("Read the manual")
        self.idle()
        self.assertEqual(w.session.journal.state, "done")
        self.assertEqual({name: self.seen(name) for name in PROVIDERS}, {name: [] for name in PROVIDERS})
        before = {name: len(self.turns(name)) for name in PROVIDERS}
        self.drop(self.other)  # with the quotes of the others in the same message
        QTest.keyClicks(w.composer.editor, "and this?")
        self.enter()
        self.idle()
        for name in PROVIDERS:
            read = "".join(turn["prompt"] for turn in self.turns(name)[before[name]:])
            self.assertTrue(any(f"{other} found {self.example}" in read for other in PROVIDERS if other != name), name)
            files = {picture for message in self.seen(name) for picture in message}
            # Antigravity reads along through an interface that only takes words.
            self.assertEqual(files, set() if name == "agy" else {("[Image #1]", self.other.as_posix())}, name)

    def test_an_example_in_an_assignment_gives_the_helper_no_picture(self):
        for main, helper in NEXT.items():
            with self.subTest(main=main, helper=helper):
                self.state(**{main: {"handoffs": [{**CODE, "task": f"Write {self.example} into the guide."}]}})
                w = self.launch(*PROVIDERS)
                w.save(lambda d: team.set_helper(d, "code", provider=helper, policy="always"))
                before = {name: len(self.calls(name)) for name in PROVIDERS}
                w.new()
                self.idle()
                self.send("Build this", provider=main)
                self.idle()
                self.assertIn(f"Write {self.example} into the guide.", self.turns(helper)[-1]["prompt"])
                self.assertEqual([self.seen(name, before[name]) for name in (main, helper)], [[], []])
                w.close()

    def test_a_copy_brings_the_pictures_and_one_step_back_takes_them_out(self):
        editor, third = Editor(), picture(self.tmp / "third.png", "#20A040")
        a, b, c = (path.as_posix() for path in (self.shot, self.other, third))
        editor.attach([a, b])
        editor.selectAll()
        copy = editor.createMimeDataFromSelection()
        editor.take()
        editor.attach([c])
        editor.insertFromMimeData(copy)
        self.assertEqual((editor.toPlainText(), editor.pictures), ("[Image #1] [Image #2] [Image #3] ", {1: c, 2: a, 3: b}))
        editor.undo()
        self.assertEqual((editor.toPlainText(), editor.pictures), ("[Image #1] ", {1: c}))
        editor.redo()
        self.assertEqual(editor.pictures, {1: c, 2: a, 3: b})
        place(editor, 0, 10)  # without the first one the others move up, and one step back restores all three
        QTest.keyClick(editor, BACK)
        self.assertEqual(editor.pictures, {1: a, 2: b})
        editor.undo()
        self.assertEqual(editor.pictures, {1: c, 2: a, 3: b})
        editor.selectAll()
        QTest.keyClick(editor, BACK)
        QTest.keyClicks(editor, "[Image #1]")
        self.assertEqual((editor.pictures, images.pictures(editor.take())), ({}, []))
        self.assertTrue(self.shot.exists() and self.other.exists() and third.exists())


class Numbers(Pictures):
    def test_a_number_in_the_words_means_the_same_picture_after_another_is_gone(self):
        """Codex counts what it gets by itself, so there "#2" would silently become the third picture."""
        third, gone = picture(self.tmp / "third.png", "#20A040"), self.tmp / "gone.png"
        file = gone.as_posix()
        codex = ((f"[Image #1, not attached: {file}] [Image #2, attached as [Image #1]] [Image #3, attached as [Image #2]]", 1, 2),
                 (f"[Image #1] [Image #2, not attached: {file}] [Image #3, attached as [Image #2]]", 1, 2))
        others = ((f"[Image #1: {file}] [Image #2] [Image #3]", 2, 3), (f"[Image #1] [Image #2: {file}] [Image #3]", 1, 3))
        w = self.launch(*PROVIDERS)
        for who in PROVIDERS:
            for at, (words, first, second) in enumerate(codex if who == "codex" else others):
                with self.subTest(who=who, gone=at + 1):
                    w.new()
                    self.idle()
                    self.choose(who)
                    before, files = len(self.calls(who)), [self.other, third]
                    files.insert(at, picture(gone))
                    self.drop(*files)
                    QTest.keyClicks(w.composer.editor, "compare #2 with #3")
                    gone.unlink()
                    self.enter()
                    self.idle()
                    self.assertEqual(w.thread_view.findChildren(Request)[-1].view.toPlainText(),
                                     "[Image #1] [Image #2] [Image #3] compare #2 with #3")
                    self.assertIn(f"{words} compare #2 with #3", self.turns(who)[-1]["prompt"])
                    self.assertEqual(self.seen(who, before), [[
                        (f"[Image #{first}]", self.other.as_posix()), (f"[Image #{second}]", third.as_posix())]])

    def test_waiting_messages_count_on_and_go_out_with_the_numbers_on_the_screen(self):
        for who, busy in NEXT.items():
            with self.subTest(who=who):
                self.state(**{busy: {"wait_for_release": True}})
                (self.bin / "release").unlink(missing_ok=True)
                w = self.launch(*PROVIDERS)
                before, started = len(self.calls(who)), len(self.turns(busy))
                w.new()
                self.idle()
                self.send("First", provider=busy)
                self.wait(lambda: w.accept and self.turns(busy)[started:])
                self.choose(who)
                for file, words in ((self.shot, "left"), (self.other, "right"), (self.shot, "left again")):
                    self.drop(file)
                    QTest.keyClicks(w.composer.editor, words)
                    self.enter()
                rows = ["[Image #1] left", "[Image #2] right", "[Image #1] left again"]
                self.assertEqual([row.view.toPlainText() for row in w.chat.queue.held], rows)
                (self.bin / "release").touch()
                self.idle()
                self.assertIn("\n\n".join(rows), self.turns(who)[-1]["prompt"])
                self.assertEqual(self.seen(who, before), [[
                    ("[Image #1]", self.shot.as_posix()), ("[Image #2]", self.other.as_posix())]])
                w.close()


class Screenshots(Pictures):
    """Nexus saves a pasted screenshot as a file of its own. It goes with a message that was never sent, and with no other."""

    def paste(self, editor=None):
        editor, data = editor or self.win.composer.editor, QMimeData()
        data.setImageData(QImage(str(self.shot)))
        known = set(editor.pictures.values())
        editor.insertFromMimeData(data)
        file, = set(editor.pictures.values()) - known
        return Path(file)

    def delete(self, file):
        editor = self.win.composer.editor
        start = editor.attached()[list(editor.pictures.values()).index(file.as_posix())][1]
        place(editor, start)
        QTest.keyClick(editor, BACK)
        self.assertNotIn(file.as_posix(), editor.pictures.values())

    def close(self):
        self.win.close()
        self.wait(lambda: self.win.bus.closed)

    def work(self, who, *others, **state):
        """Another AI works, so that what is sent to ``who`` has to wait."""
        busy = NEXT[who]
        self.state(**{busy: {"wait_for_release": True}}, **state)
        (self.bin / "release").unlink(missing_ok=True)
        w = self.launch(*PROVIDERS)
        w.new()
        self.idle()
        before = len(self.turns(busy))
        self.send("First", provider=busy)
        self.wait(lambda: w.accept and self.turns(busy)[before:])
        self.choose(who)
        return w

    def test_a_deleted_one_goes_once_there_is_no_step_back(self):
        w = self.launch("codex")
        file, editor = self.paste(), w.composer.editor
        self.drop(self.other)
        self.delete(file)
        editor.undo()
        self.assertEqual((editor.pictures, file.exists()), ({1: file.as_posix(), 2: self.other.as_posix()}, True))
        self.delete(file)
        QTest.keyClicks(editor, "x")
        self.enter()
        self.assertFalse(file.exists())
        self.idle()
        left = self.paste()
        self.assertTrue(left.exists())
        self.close()
        self.assertFalse(left.exists())  # a draft ends with the window
        self.assertTrue(self.shot.exists() and self.other.exists())
        self.assertEqual(self.seen("codex"), [[("[Image #1]", self.other.as_posix())]])

    def test_a_draft_given_up_for_another_chat_takes_its_screenshot_along(self):
        w = self.launch("codex")
        self.send("First")
        self.idle()
        sid = w.active_id
        for name, step, leave in (("new chat", "reset", w.new), ("earlier chat", "open_saved", lambda: w.restore(sid))):
            with self.subTest(name):
                file = self.paste()
                with patch.object(w.session, step, side_effect=ConfigError("locked")):
                    leave()
                    self.idle()
                self.assertEqual((w.composer.editor.pictures, file.exists()), ({1: file.as_posix()}, True))  # it came back
                leave()
                self.idle()
                self.assertEqual((w.composer.editor.empty, file.exists()), (True, False))

    def test_a_reply_to_a_question_keeps_its_screenshot_only_once_it_is_sent(self):
        for answered in (True, False):
            with self.subTest(answered=answered):
                w = self.launch("codex", "claude")
                w.chat.show_chat(True)
                w.set_state("running")
                w.chat.handle("inquiry", question("free"))
                field = w.chat.choices.editor
                file = self.paste(field)
                if answered:
                    QTest.keyClick(field, Qt.Key.Key_Return)
                    self.assertTrue(w.composer.editor.empty)
                w.chat.end_inquiry()
                w.set_state("idle")
                if not answered:  # the words move to the input, and the file with them
                    self.assertEqual(w.composer.editor.pictures, {1: file.as_posix()})
                    self.delete(file)
                self.assertTrue(file.exists())
                self.close()
                self.assertEqual(file.exists(), answered)

    def test_close_during_a_question_discards_only_the_unsent_screenshots(self):
        self.state(codex={"mode": "native_question"})
        w = self.launch("codex")
        self.send("Choose")
        self.wait(lambda: w.chat.inquiry)
        w.chat.choices.rows[0][0].click()
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        field = w.chat.choices.editor
        draft = self.paste(field)
        field.attach([str(self.other)])
        self.close()
        self.assertFalse(draft.exists())
        self.assertTrue(self.other.exists())

    def test_only_screenshots_in_the_answer_survive_a_choice_and_the_next_question(self):
        self.state(claude={"mode": "native_question"})
        w = self.launch("claude")
        self.send("Choose", provider="claude")
        self.wait(lambda: w.chat.inquiry)
        panel = w.chat.choices
        draft = self.paste(panel.editor)
        panel.editor.attach([str(self.other)])
        panel.rows[0][0].click()  # just the option, not the custom answer
        self.wait(lambda: w.chat.inquiry and w.chat.inquiry.current == 2)
        self.assertFalse(draft.exists())
        self.assertTrue(self.other.exists())
        panel.rows[0][0].click()  # multiple choice includes the custom answer
        sent = self.paste(panel.editor)
        panel.send.click()
        self.idle()
        reply, = [c["input_replies"] for c in self.calls("claude") if "input_replies" in c]
        self.assertEqual(reply["Which style?"], "Minimal")
        self.assertIn(sent.name, reply["Which pages?"])
        self.close()
        self.assertTrue(sent.exists())

    def test_the_words_of_a_message_an_ai_has_never_take_its_screenshot_along(self):
        self.launch()
        editor, file = self.win.composer.editor, self.paste()
        message = editor.take()
        editor.settle(message)
        editor.give_back(message)
        self.delete(file)
        editor.take()
        self.assertTrue(file.exists())

    def test_a_message_that_comes_back_from_the_queue_still_owns_its_screenshot(self):
        for who in PROVIDERS:
            with self.subTest(who=who):
                w = self.work(who)
                editor, before = w.composer.editor, len(self.calls(who))
                first = self.paste()
                QTest.keyClicks(editor, "one")
                self.enter()
                second = self.paste()
                self.delete(second)
                QTest.keyClicks(editor, "two")
                self.enter()  # this one clears up after itself, and the first is still to be sent
                self.assertEqual((first.exists(), second.exists(), len(w.chat.queue.held)), (True, False, 2))
                QTest.keyClick(editor, UP)
                self.assertEqual((editor.toPlainText(), editor.pictures), ("[Image #1] one\n\ntwo", {1: first.as_posix()}))
                self.delete(first)
                self.assertTrue(first.exists())  # one step back still returns it
                self.enter()
                self.assertFalse(first.exists())
                (self.bin / "release").touch()
                self.idle()
                self.assertIn("one\n\ntwo", self.turns(who)[-1]["prompt"])
                self.assertEqual(self.seen(who, before), [])
                self.close()

    def test_a_message_never_sent_takes_its_screenshot_along_when_the_window_closes(self):
        for name, limit in (("taken back", CLOSE_TIME), ("waiting", CLOSE_TIME), ("waiting for a client that hangs", 0)):
            with self.subTest(name):
                w = self.work("claude")
                file = self.paste()
                self.enter()
                self.assertTrue(file.exists() and w.chat.queue.held)
                if name == "taken back":
                    QTest.keyClick(w.composer.editor, UP)
                    self.delete(file)
                    self.assertTrue(file.exists() and w.composer.editor.empty)
                with patch("nexus_desktop.window.CLOSE_TIME", limit):
                    self.close()
                self.assertFalse(file.exists())
                self.assertEqual(self.seen("claude"), [])

    def test_a_message_that_could_not_start_or_be_stored_still_owns_its_screenshot(self):
        w = self.launch("codex")
        file = self.paste()
        with patch.object(w.session, "prepare", side_effect=OSError("local check failed")):
            self.enter()
            self.idle()
        self.assertEqual((w.composer.editor.pictures, file.exists()), ({1: file.as_posix()}, True))
        self.delete(file)
        self.state(codex={"wait_for_release": True})
        self.send("First")
        self.assertFalse(file.exists())
        self.wait(lambda: w.accept and self.turns("codex"))
        file = self.paste()
        with patch("nexus_desktop.window.Journal.enqueue", side_effect=ConfigError("disk full")):
            self.enter()
            self.wait(lambda: not w.adding)
        self.assertEqual((w.composer.editor.pictures, file.exists()), ({1: file.as_posix()}, True))
        self.delete(file)
        (self.bin / "release").touch()
        self.idle()
        self.close()
        self.assertFalse(file.exists())
        self.assertEqual(self.seen("codex"), [])

    def test_a_sent_one_stays_for_the_record_and_for_a_retry(self):
        for who in PROVIDERS:
            with self.subTest(who=who):
                w = self.work(who, **{who: {"mode": "quota"}})
                before = len(self.calls(who))
                file = self.paste()
                QTest.keyClicks(w.composer.editor, "look")
                self.enter()
                (self.bin / "release").touch()
                self.wait(lambda: w.session.retryable and w.state == "idle")
                self.send("x")  # anything typed since clears up only after itself
                self.idle()
                self.assertTrue(file.exists())
                self.close()
                self.assertTrue(file.exists())
                self.assertTrue(self.seen(who, before))
                self.assertEqual({row[0] for row in self.seen(who, before)}, {("[Image #1]", file.as_posix())})

    def test_a_copy_keeps_the_file_for_another_chat(self):
        def button(band):
            with patch("nexus_desktop.widgets.QApplication.clipboard") as board:
                band.findChild(QPushButton).click()
            return board.return_value.setMimeData.call_args.args[0]

        def selection(field):
            field.selectAll()
            return field.createMimeDataFromSelection()

        def dropped(file):
            data = QMimeData()
            data.setUrls([QUrl.fromLocalFile(f"{file.parent}/../{file.parent.name}/{file.name}")])
            return data

        ways = {"button of a waiting message": lambda w, _: button(w.chat.queue.held[0]),
                "selection in a waiting message": lambda w, _: selection(w.chat.queue.held[0].view),
                "selection in the input": lambda w, _: QTest.keyClick(w.composer.editor, UP) or selection(w.composer.editor),
                "the file itself under another spelling": lambda _, file: dropped(file)}
        for way, copy in ways.items():
            with self.subTest(way):
                w = self.work("claude")
                before, first = len(self.calls("claude")), w.chat
                file = self.paste()
                self.enter()
                data = copy(w, file)
                if first.queue.held:
                    QTest.keyClick(first.composer.editor, UP)
                w.new()
                self.assertIsNot(w.chat, first)
                self.choose("claude")
                w.composer.editor.insertFromMimeData(data)
                second = w.chat
                w.switch_chat(first)
                self.delete(file)
                QTest.keyClicks(first.composer.editor, "without it")
                self.enter()
                w.switch_chat(second)
                self.assertEqual((w.composer.editor.pictures, file.exists()), ({1: file.as_posix()}, True))
                (self.bin / "release").touch()
                self.wait(lambda: first.state == "idle" and w.state == "idle")
                self.enter()
                self.idle()
                self.assertEqual(self.seen("claude", before), [[("[Image #1]", file.as_posix())]])
                self.close()
                self.assertTrue(file.exists())
