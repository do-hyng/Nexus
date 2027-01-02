"""What the user sent waits above the input, in its order, until the AI has it. Then it moves into the conversation."""
from itertools import product

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

from nexus_desktop.engine import edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_question_geometry import settle
from nexus_desktop.widgets import TextView

CLIENTS = ("codex", "claude", "agy")
CTRL = Qt.KeyboardModifier.ControlModifier
ASKED = ["Which style?", "Bold", "Which pages?", "Home"]


class Rows(DesktopFixture):
    def rows(self):
        """(what waits, what the conversation shows), each from top to bottom."""
        settle()
        p = self.win.chat

        def words(area):
            views = [v for v in area.findChildren(TextView) if v.isVisible()]
            return [v.toPlainText() for v in sorted(views, key=lambda v: v.mapTo(area, QPoint()).y())]
        waiting = words(p.queue)
        self.assertEqual(p.queue.isVisible(), bool(waiting))
        if waiting:
            self.assertTrue(all(row.view.faded for row in (*p.queue.sent, *p.queue.held)))
            self.assertEqual(p.queue.mapTo(p, QPoint()).y() + p.queue.height(), p.composer.mapTo(p, QPoint()).y())
        return waiting, words(p.thread_view)

    def begin(self, main, history=True, **state):
        """A task that goes on until the test releases it."""
        (self.bin / "release").unlink(missing_ok=True)
        self.state(**{main: {"text": "Done", "wait_for_release": True, **state}})
        w = self.launch(*CLIENTS, language="en")
        w.save(lambda d: edit_preferences(d, history=history))
        before = len(self.turns(main))
        self.send("First", provider=main)
        self.wait(lambda: w.accept and len(self.turns(main)) > before)
        return w

    def add(self, *texts):
        for text in texts:
            self.send(text)
            self.wait(lambda: not self.win.adding)

    def release(self):
        (self.bin / "release").touch()

    def answer(self):
        """The second option of each question."""
        for n in (1, 2):
            self.wait(lambda: self.win.chat.inquiry and self.win.chat.inquiry.current == n)
            settle()
            QTest.keyClick(self.win.focusWidget(), Qt.Key.Key_Down)
            if self.win.chat.inquiry.request.multiple:
                QTest.keyClick(self.win.focusWidget(), Qt.Key.Key_Space)
            QTest.keyClick(self.win.focusWidget(), Qt.Key.Key_Return, CTRL)

    def reopen(self, *, restart):
        sid = self.win.active_id
        if restart:
            self.win.close()
            self.wait(lambda: self.win.bus.closed)
            self.launch(language="en")
        else:
            self.win.new()
            self.idle()
        self.win.restore(sid)
        self.idle()


class Delivery(Rows):
    def test_messages_wait_in_their_order_and_move_once_the_ai_has_them(self):
        """Also behind a question, and the same after reopening the chat."""
        for main, asking, history in product(CLIENTS, (False, True), (True, False)):
            with self.subTest(main=main, asking=asking, history=history):
                # Antigravity takes them as its next prompt, the others while they work. Both go out together.
                reading = {"await_addition_at": [1], "last_addition": "Third"} if main != "agy" else {}
                w = self.begin(main, history, **reading, **({"mode": "native_question"} if asking else {}))
                self.add("Second", "Third")
                self.assertEqual(self.rows(), (["Second", "Third"], ["First"]))
                if history:  # they reach the client before its question, else about the same time
                    QTest.qWait(600)
                self.release()
                if asking:
                    self.wait(lambda: w.chat.inquiry)
                    self.assertEqual(self.rows(), (["Second", "Third"], ["First", "Which style?"]))
                    self.answer()
                self.idle()
                course = ["First", *(ASKED if asking else []), *(["Done"] if main == "agy" else []), "Second", "Third", "Done"]
                self.assertEqual(self.rows(), ([], course))
                for restart in (False, True):
                    self.reopen(restart=restart)
                    waiting, again = self.rows()
                    if history:
                        self.assertEqual((waiting, again), ([], course))
                    else:  # only a short record is kept, but every message is in it once and in order
                        said = [text for text in again if text in ("First", "Second", "Third")]
                        self.assertEqual((waiting, said), ([], ["First", "Second", "Third"]))
                self.win.close()

    def test_each_message_moves_on_its_own(self):
        """One that is typed later waits by itself, while the earlier one already stands in the conversation."""
        for main, history in product(("codex", "claude"), (True, False)):
            with self.subTest(main=main, history=history):
                w = self.begin(main, history, await_addition_at=[1], additions=2)
                self.add("Second")
                self.release()
                self.wait(lambda: not w.chat.queue.sent)
                self.assertEqual(self.rows(), ([], ["First", "Second"]))
                enqueue = w.chat.enqueue
                seen = []

                def watched(*args, seen=seen, enqueue=enqueue, **more):
                    item = enqueue(*args, **more)
                    seen.append((item.view.raw, item.waiting, self.win.chat.queue.isAncestorOf(item)))
                    return item
                w.chat.enqueue = watched
                self.add("Third")
                self.idle()
                self.assertEqual(seen, [("Third", True, True)])
                live = self.rows()
                self.assertEqual(live[0], [])
                self.assertEqual([t for t in live[1] if t != "Done"], ["First", "Second", "Third"])
                self.assertEqual(live[1][-1], "Done")
                self.reopen(restart=True)
                self.assertEqual(self.rows(), live)
                self.win.close()

    def test_what_a_stopped_task_never_got_waits_for_the_next_request(self):
        for main, other, restart in product(CLIENTS, (False, True), (False, True)):
            asking = restart != other  # so that every two of these conditions meet
            follower = CLIENTS[(CLIENTS.index(main) + other) % 3]
            with self.subTest(main=main, follower=follower, restart=restart, asking=asking):
                w = self.begin(main, **({"mode": "native_question"} if asking else {}))
                self.add("Second", "Third")
                if asking:
                    self.release()
                    self.wait(lambda: w.chat.inquiry)
                w.stop()
                self.idle()
                waiting, course = self.rows()
                self.assertEqual((waiting, course[0]), (["Second", "Third"], "First"))
                if restart:
                    self.reopen(restart=True)
                    self.assertEqual(self.rows()[0], ["Second", "Third"])
                before = len(self.turns(follower))
                self.release()
                self.state(**{name: {"text": "Continued"} for name in CLIENTS})
                self.send("Fourth", provider=follower)
                self.idle()
                prompt = self.turns(follower)[before]["prompt"]
                places = [prompt.index(word) for word in ("Second", "Third", "Fourth")]
                self.assertEqual(places, sorted(places), prompt)
                self.assertEqual([prompt.count(word) for word in ("Second", "Third", "Fourth")], [1] * 3, prompt)
                live = self.rows()
                self.assertEqual((live[0], live[1][0], live[1][-4:]), ([], "First", ["Second", "Third", "Fourth", "Continued"]))
                self.reopen(restart=True)
                self.assertEqual(self.rows(), live)
                self.win.close()

    def test_messages_for_another_model_stand_below_the_ones_on_their_way(self):
        """They are sent after the task. ↑ takes back only these, since the others have left."""
        for main, other in zip(CLIENTS, ("claude", "agy", "codex")):
            for back in (False, True):
                with self.subTest(main=main, other=other, back=back):
                    w = self.begin(main)
                    self.add("Second")
                    self.choose(other)
                    w.chat.model_picked()
                    self.add("Third", "Fourth")
                    self.assertEqual(self.rows(), (["Second", "Third", "Fourth"], ["First"]))
                    self.assertEqual(w.chat.queue.held, list(w.chat.queue.items.itemAt(i).widget() for i in (1, 2)))
                    if back:
                        QTest.keyClick(w.composer.editor, Qt.Key.Key_Up)
                        self.assertEqual((self.rows()[0], w.composer.editor.toPlainText()), (["Second"], "Third\n\nFourth"))
                        w.composer.editor.clear()
                    self.state(**{other: {"text": "Taken over"}})
                    self.release()
                    self.wait(lambda: back or len(self.turns(other)) and self.turns(other)[-1]["prompt"].endswith("Fourth"))
                    self.idle()
                    waiting, course = self.rows()
                    self.assertEqual(waiting, [])
                    said = [text for text in course if text not in ("Done", "Taken over")]
                    self.assertEqual(said, ["First", "Second", *([] if back else ["Third\n\nFourth"])])
                    self.reopen(restart=True)
                    self.assertEqual(self.rows(), ([], course))
                    self.win.close()

    def test_a_long_list_of_messages_scrolls_and_shows_the_newest(self):
        w = self.begin("codex")
        w.resize(935, 630)
        self.add(*(f"Message {n}" for n in range(14)))
        self.assertEqual(self.rows()[0], [f"Message {n}" for n in range(14)])
        bar = w.chat.queue.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertGreater(w.chat.thread_area.height(), w.chat.queue.height())
        last = w.chat.queue.sent[-1]
        self.assertEqual(last.band.visibleRegion().boundingRect(), last.band.rect())
        w.stop()
        self.release()
        self.idle()
