"""Files reach a message by dropping or pasting them: a picture as [Image #1], anything else as its path."""
import json
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from nexus_desktop import widgets
from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_helpers import CODE
from nexus_desktop.visuals import C
from nexus_desktop.widgets import Editor, Request
from nexus_terminal import images, team
from nexus_terminal.config import PROVIDERS

NO, SHIFT, CTRL = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier


def picture(path, color="#D02020"):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = QImage(12, 9, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    assert image.save(str(path))
    return path


def place(editor, at, anchor=None):
    cursor = editor.textCursor()
    cursor.setPosition(at if anchor is None else anchor)
    cursor.setPosition(at, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)


class Pictures(DesktopFixture):
    def setUp(self):
        super().setUp()
        self.shot = picture(self.project / "화면 캡처 1.png")
        self.other = picture(self.tmp / "elsewhere" / "b.png", "#2040D0")
        self.notes = self.project / "회의 메모.txt"
        self.notes.write_text("private words", encoding="utf-8")

    def seen(self, name, since=0):
        """The pictures each message to this AI carried, as the offline client opened them."""
        return [[(p[0], p[1]) for p in c["pictures"]] for c in self.calls(name)[since:] if "pictures" in c]

    def shutdown(self):
        super().shutdown()
        for call in self.calls():  # an AI that knew the seal of a picture could send one itself
            self.assertNotRegex(json.dumps(call, ensure_ascii=False), r"\(<[^<>]+> '[0-9a-f]+'\)")


class Attachments(Pictures):
    def test_every_kind_of_file_stands_where_the_caret_is(self):
        w = self.launch()
        editor = w.composer.editor
        wrong = self.project / "wrong.png"  # a suffix alone makes no picture, and a service would refuse it
        wrong.write_text("no picture", encoding="utf-8")
        editor.setPlainText("앞 뒤")
        place(editor, 2)
        self.drop(self.shot, self.notes, "C:/Data/plain.csv", self.tmp / "elsewhere", wrong, self.other, self.shot)
        self.assertEqual(editor.toPlainText(), f'앞 [Image #1] "{self.notes}" C:\\Data\\plain.csv "{self.tmp / "elsewhere"}" '
                                               f'"{wrong}" [Image #2] [Image #1] 뒤')
        QTest.keyClicks(editor, "x")
        self.assertTrue(editor.toPlainText().endswith("[Image #1] x뒤"))
        self.assertNotIn("private words", editor.toPlainText())
        self.assertFalse(w.notice.isVisible())

    def test_a_picture_is_sent_with_the_number_on_the_screen(self):
        editor = Editor()
        editor.attach([str(self.shot), str(self.other)])
        place(editor, 0)
        editor.attach([str(self.other)])
        self.assertEqual(editor.toPlainText(), "[Image #2] [Image #1] [Image #2] ")
        second, first = self.other.as_posix(), self.shot.as_posix()
        message = editor.committed()
        self.assertEqual(images.pictures(message), [(2, second), (1, first), (2, second)])
        self.assertEqual(images.shown(message), editor.toPlainText())
        self.assertEqual(editor.take(), message)
        self.assertEqual((editor.toPlainText(), editor.pictures), ("", {}))
        editor.setPlainText("[Image #7] is only what the user typed")
        self.assertEqual(editor.committed(), "[Image #7] is only what the user typed")

    def test_pasting_a_screenshot_a_copied_file_and_an_earlier_message(self):
        editor = Editor()
        shot = QMimeData()
        shot.setImageData(QImage(str(self.shot)))
        self.assertTrue(editor.canInsertFromMimeData(shot))
        editor.insertFromMimeData(shot)
        self.assertEqual(editor.toPlainText(), "[Image #1] ")
        kept = Path(editor.pictures[1])
        self.assertEqual((kept.parent, images.kind(kept)), (self.tmp, "image/png"))  # the temporary folder of the test
        explorer = QMimeData()  # it offers the address and the text of a file at the same time
        explorer.setUrls([QUrl.fromLocalFile(str(self.notes))])
        explorer.setText(self.notes.as_uri())
        editor.insertFromMimeData(explorer)
        self.assertEqual(editor.toPlainText(), f'[Image #1] "{self.notes}" ')
        editor.take()
        elsewhere = QMimeData()  # the same characters from anywhere else are only text
        elsewhere.setText(f"Compare [Image #1](<{self.other.as_posix()}>) with it")
        editor.insertFromMimeData(elsewhere)
        self.assertEqual((editor.toPlainText(), editor.pictures), (elsewhere.text(), {}))
        editor.take()
        editor.insertFromMimeData(widgets.copied(f"Compare {images.sealed(1, self.other)} with it"))
        self.assertEqual(editor.toPlainText(), "Compare [Image #1] with it")
        self.assertEqual(editor.pictures, {1: self.other.as_posix()})
        cells = QMimeData()  # a spreadsheet offers a picture of its cells beside the text
        cells.setText("a\tb")
        cells.setImageData(QImage(str(self.shot)))
        editor.take()
        editor.insertFromMimeData(cells)
        self.assertEqual((editor.toPlainText(), editor.pictures), ("a\tb", {}))

    def test_an_attached_file_counts_as_one_character(self):
        for file in (self.shot, self.notes):
            for before in ("가", "🙂 가"):
                with self.subTest(file=file.name, before=before):
                    editor = Editor()
                    editor.setPlainText(before + "나")
                    lead = len(before.encode("utf-16-le")) // 2
                    place(editor, lead)
                    editor.attach([str(file)])
                    start, end = editor.attached()[0]
                    self.assertEqual(start, lead + 1)
                    whole = editor.toPlainText()
                    rest = before + " 나"
                    for key, at, left in ((Qt.Key.Key_Backspace, end + 1, rest), (Qt.Key.Key_Backspace, end, before + "  나"),
                                          (Qt.Key.Key_Delete, start, rest)):
                        place(editor, at)
                        QTest.keyClick(editor, key)
                        self.assertEqual(editor.toPlainText(), left)
                        editor.undo()
                        self.assertEqual(editor.toPlainText(), whole)
                        self.assertEqual(editor.attached(), [(start, end)])
                    place(editor, start)
                    QTest.keyClick(editor, Qt.Key.Key_Right)
                    self.assertEqual(editor.textCursor().position(), end)
                    QTest.keyClick(editor, Qt.Key.Key_Left)
                    self.assertEqual(editor.textCursor().position(), start)
                    QTest.keyClick(editor, Qt.Key.Key_Right, SHIFT)
                    self.assertEqual(editor.textCursor().selectedText(), whole.encode("utf-16-le")[2 * start:2 * end].decode("utf-16-le"))
                    QTest.keyClick(editor, Qt.Key.Key_Left, SHIFT)
                    self.assertFalse(editor.textCursor().hasSelection())
                    place(editor, end)
                    for _ in range(12):  # word by word, whatever the path holds
                        QTest.keyClick(editor, Qt.Key.Key_Left, CTRL)
                        self.assertFalse(start < editor.textCursor().position() < end)
                    for at in range(start + 1, end):  # wherever a click or the program puts it
                        place(editor, at)
                        self.assertIn(editor.textCursor().position(), (start, end))

    def test_the_mouse_never_lands_inside_an_attached_file(self):
        w = self.launch()
        editor = w.composer.editor
        QTest.keyClicks(editor, "See ")
        self.drop(self.shot)
        QTest.qWait(30)
        (start, end), = editor.attached()
        cursor = editor.textCursor()
        cursor.setPosition(start)
        left = editor.cursorRect(cursor).center()
        cursor.setPosition(end)
        right = editor.cursorRect(cursor).center()
        for x in range(left.x() + 2, right.x() - 1, 7):
            point = left
            point.setX(x)
            QTest.mouseClick(editor.viewport(), Qt.MouseButton.LeftButton, NO, point)
            self.assertIn(editor.textCursor().position(), (start, end), x)

    def test_files_have_the_color_of_a_link_before_and_after_sending(self):
        w = self.launch("codex")
        editor = w.composer.editor
        QTest.keyClicks(editor, "Look ")
        self.drop(self.shot, self.notes)
        seen = set()
        for name in ("light", "dark"):
            w.save(lambda d: edit_preferences(d, theme=name))
            marks = editor.extraSelections()
            self.assertEqual([(m.cursor.selectionStart(), m.cursor.selectionEnd()) for m in marks], editor.attached())
            self.assertEqual({m.format.foreground().color().name() for m in marks}, {QColor(C.link).name()})
            seen.add(C.link)
        self.assertEqual(len(seen), 2)
        self.enter()
        self.idle()
        for name in ("light", "dark"):
            w.save(lambda d: edit_preferences(d, theme=name))
            band = w.thread_view.findChild(Request)
            self.assertEqual(band.view.toPlainText(), f'Look [Image #1] "{self.notes}"')
            links = {}
            block = band.view.document().begin()
            run = block.begin()
            while not run.atEnd():
                part = run.fragment()
                form = part.charFormat()
                if form.isAnchor():
                    self.assertEqual((form.foreground().color().name(), form.fontWeight() < 600), (QColor(C.link).name(), True))
                    links[part.text()] = QUrl(form.anchorHref()).toLocalFile()
                else:
                    self.assertNotIn("Image", part.text())
                run += 1
            self.assertEqual(links, {"[Image #1]": self.shot.as_posix(), f'"{self.notes}"': self.notes.as_posix()})

    def test_every_ai_gets_the_picture_once_and_the_next_one_reads_its_name(self):
        for who, other in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
            with self.subTest(who=who):
                w = self.launch(*PROVIDERS)
                w.new()
                self.idle()
                mine, theirs = len(self.calls(who)), len(self.calls(other))
                self.choose(who)
                self.drop(self.shot)
                w.composer.editor.insertPlainText("무슨 색이야?")  # QTest can only type ASCII
                self.enter()
                self.idle()
                self.assertEqual(self.seen(who, mine), [[("[Image #1]", self.shot.as_posix())]])
                prompt = self.turns(who)[-1]["prompt"]
                self.assertIn("[Image #1] 무슨 색이야?", prompt)
                self.assertNotIn(self.shot.name, prompt)
                self.send("이어서 해줘", provider=other)
                self.idle()
                self.assertEqual(self.seen(other, theirs), [])
                prompt = self.turns(other)[-1]["prompt"]
                self.assertIn(f"[Image #1: {self.shot.as_posix()}]", prompt)
                w.close()

    def test_early_and_busy_pictures_count_together_until_the_task_ends(self):
        self.state(agy={"wait_for_release": True})
        w = self.launch("agy")
        self.send("First", provider="agy")
        editor = w.composer.editor
        rows = ["[Image #1] left", "[Image #2] right", "[Image #3] use #3", "[Image #1] left again"]
        third = picture(self.tmp / "third.png", "#20A040")
        try:
            for index, file in enumerate((self.shot, self.other, third, self.shot)):
                if index == 2:
                    self.assertEqual([row.view.toPlainText() for row in w.chat.queue.held], rows[:2])
                    self.wait(lambda: w.accept and not w.adding and self.turns("agy"))
                self.drop(file)
                QTest.keyClicks(editor, rows[index].split("] ")[1])
                self.assertEqual(editor.toPlainText(), rows[index])
                self.enter()
            self.wait(lambda: not w.adding)
        finally:
            (self.bin / "release").touch()
        self.idle()
        self.assertIn("\n\n".join(rows), self.turns("agy")[-1]["prompt"])
        self.assertEqual(self.seen("agy"), [[(f"[Image #{n}]", file.as_posix())
                                             for n, file in enumerate((self.shot, self.other, third), 1)]])
        self.drop(third)
        self.assertEqual(editor.toPlainText(), "[Image #1] ")

    def test_a_picture_added_during_the_task_reaches_the_same_ai(self):
        for who in PROVIDERS:
            with self.subTest(who=who):
                self.state(**{who: {"delay": 1} if who == "agy" else {"mode": "await_addition"}})
                w = self.launch(who)
                before = len(self.calls(who))
                w.new()
                self.idle()
                self.send("First", provider=who)
                self.wait(lambda: w.accept and any("prompt" in c for c in self.calls(who)[before:]))
                self.assertEqual(self.seen(who, before), [])
                self.drop(self.shot)
                QTest.keyClicks(w.composer.editor, "like this")
                self.enter()
                self.idle()
                self.assertEqual(self.seen(who, before), [[("[Image #1]", self.shot.as_posix())]])
                self.assertIn("[Image #1] like this", w.thread_view.findChildren(Request)[-1].view.toPlainText())
                w.close()

    def test_a_client_without_pictures_and_a_file_that_is_gone_only_get_the_name(self):
        gone = picture(self.tmp / "gone.png")
        for who, state, file in (("agy", {"no_pictures": True}, self.shot), ("codex", {}, gone), ("claude", {}, gone),
                                 ("agy", {}, gone)):
            with self.subTest(who=who, file=file.name):
                self.state(**{who: state})
                w = self.launch(who)
                before = len(self.calls(who))
                w.new()
                self.idle()
                self.choose(who)
                picture(gone)
                self.drop(file)
                QTest.keyClicks(w.composer.editor, "describe it")
                if file is gone:
                    gone.unlink()
                self.enter()
                self.idle()
                self.assertEqual(self.seen(who, before), [])
                self.assertIn(f"[Image #1: {file.as_posix()}] describe it", self.turns(who)[-1]["prompt"])
                self.assertEqual(w.session.journal.state, "done")
                w.close()

    def test_a_helper_and_every_member_of_a_meeting_see_the_picture(self):
        self.state(codex={"handoffs": [CODE]})
        w = self.launch(*PROVIDERS)
        w.save(lambda d: team.set_helper(d, "code", provider="claude", policy="always"))
        self.drop(self.shot)
        QTest.keyClicks(w.composer.editor, "build this")
        self.enter()
        self.idle()
        for name in ("codex", "claude"):
            self.assertEqual(self.seen(name), [[("[Image #1]", self.shot.as_posix())]], name)
        self.state()
        w.new()
        self.idle()
        before = {name: len(self.calls(name)) for name in PROVIDERS}
        w.composer.provider.select_choice(team.MEETING)
        self.drop(self.other)
        QTest.keyClicks(w.composer.editor, "is this right?")
        self.enter()
        self.idle()
        self.assertEqual(w.session.journal.state, "done")
        for name in ("codex", "claude"):
            self.assertEqual(self.seen(name, before[name])[0], [("[Image #1]", self.other.as_posix())], name)
        # Antigravity reads along through an interface that only takes words, and opens the file itself.
        first = next(c["prompt"] for c in self.calls("agy")[before["agy"]:] if "prompt" in c)
        self.assertIn(f"[Image #1: {self.other.as_posix()}] is this right?", first)
        self.assertNotIn("](<", first)

    def test_it_stays_one_file_while_it_waits_comes_back_and_after_a_restart(self):
        self.state(codex={"text": "a", "delay": 30})
        w = self.launch("codex", "claude")
        editor = w.composer.editor
        self.send("First", provider="codex")
        self.wait(lambda: w.accept and self.turns("codex"))
        self.choose("claude")
        self.drop(self.shot, self.notes)
        words = f'[Image #1] "{self.notes}" '
        self.enter()
        self.assertEqual(w.chat.queue.held[0].view.toPlainText(), words.rstrip())
        self.assertEqual(editor.toPlainText(), "")
        QTest.keyClick(editor, Qt.Key.Key_Up)
        self.assertEqual((editor.toPlainText().rstrip(), len(editor.attached()), w.chat.queue.held), (words.rstrip(), 2, []))
        self.enter()
        self.escape()  # stopping returns it as well
        self.idle()
        self.assertEqual((editor.toPlainText().rstrip(), len(editor.attached())), (words.rstrip(), 2))
        QTest.keyClick(editor, Qt.Key.Key_Backspace)
        self.assertEqual(editor.toPlainText(), "[Image #1] ")
        self.state()
        QTest.keyClicks(editor, "now")
        self.enter()
        self.idle()
        self.assertEqual(self.seen("claude"), [[("[Image #1]", self.shot.as_posix())]])
        sid = w.active_id
        w.close()
        self.wait(lambda: w.bus.closed)
        w = self.launch()
        w.restore(sid)
        self.idle()
        band = w.thread_view.findChildren(Request)[-1]
        self.assertEqual(band.view.toPlainText(), "[Image #1] now")
        with patch("nexus_desktop.widgets.QApplication.clipboard") as board:
            band.findChild(QPushButton).click()
        copied = board.return_value.setMimeData.call_args.args[0]
        self.assertEqual(copied.text(), f"[Image #1](<{self.shot.as_posix()}>) now")  # another program can find the file as well
        w.composer.editor.insertFromMimeData(copied)
        self.assertEqual((w.composer.editor.toPlainText(), len(w.composer.editor.attached())), ("[Image #1] now", 1))

    def test_the_list_of_chats_shows_the_short_form(self):
        w = self.launch("codex")
        self.drop(self.shot)
        QTest.keyClicks(w.composer.editor, "what is it")
        self.enter()
        self.assertEqual(w.chat.caption, "[Image #1] what is it")
        self.idle()
        w.reload_list()
        self.idle()
        self.assertEqual(w.entries[0]["title"], "[Image #1] what is it")
