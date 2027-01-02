"""The conversation looks and reads like the screens of the clients themselves."""
from __future__ import annotations

from itertools import product
import time
import unittest
from unittest import mock

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from nexus_desktop import phrases
from nexus_desktop.engine import Archive, DesktopSession, edit_preferences
from nexus_desktop.locales.interface import activate
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.timeline import HelperWork, TurnFold, Work
from nexus_desktop.visuals import PATHS
from nexus_desktop.widgets import Reply, TextView
from nexus_desktop.workspace import COLUMN, PAD, Opening, animated
from nexus_terminal import planner, team
from nexus_terminal.config import PROVIDERS, ConfigError
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import Step

DIFF = [["-", 4, "a"], ["+", 4, "b"], ["+", 5, "c"]]


def step(kind, title="", state="ok", ident="", **more):
    return Step(ident or f"{kind} {title}", kind, title, state, **more).snapshot()


def hidden(widget):
    """A page that is not drawn yet counts as hidden for Qt, although nobody hid the part."""
    return widget.isHidden() and widget.testAttribute(Qt.WidgetAttribute.WA_WState_ExplicitShowHide)


class Words(unittest.TestCase):
    """Taken from recordings of Claude Code 2.1.358, Codex 0.180.0 and Antigravity 1.6.6."""

    def test_single_steps(self):
        read, run = step("read", "stock.py"), step("command", "python test_shop.py")
        for live, done, kind in (
            (["Reading stock.py", "Reading 1 file…", "Exploring 1 file (stock.py)"], ["Read stock.py", "Read 1 file", "Explored 1 file (stock.py)"], read),
            (["Running python test_shop.py", "Running 1 shell command…", "Running (python test_shop.py)"],
             ["Ran python test_shop.py", "Ran 1 shell command", "Ran (python test_shop.py)"], run),
            (["Searching def", "Searching for 1 pattern…", "Searching code for def"], ["Searched def", "Searched for 1 pattern", "Searched code for def"],
             step("search", "def")),
            (["Edited a.py", "Update(a.py)", "Editing 1 file (a.py)"], ["Edited a.py", "Update(a.py)", "Edited 1 file (a.py)"],
             step("edit", "a.py", change="update")),
            (["Added a.py", "Write(a.py)", "Editing 1 file (a.py)"], ["Added a.py", "Write(a.py)", "Edited 1 file (a.py)"], step("edit", "a.py", change="add")),
            (["Searching the web q", 'Web Search("q")', "Searching the web for q"], ["Searched the web for q", 'Web Search("q")', "Searched the web for q"],
             step("web", "q")),
            (["Calling docs.find", "docs(find)", "Running (docs · find)"], ["Called docs.find", "docs(find)", "Ran (docs · find)"], step("tool", "docs · find")),
            (["Thinking"] * 3, ["Thought for 1m 5s"] * 3, step("think", seconds=65)),
        ):
            for provider, now, later in zip(("codex", "claude", "agy"), live, done):
                with self.subTest(provider=provider, kind=kind["kind"]):
                    for state, want in (("running", now), ("ok", later)):
                        word, title = phrases.one(provider, {**kind, "state": state})
                        self.assertEqual(word + " " * (bool(title) and not phrases.tight(provider, title)) + title, want)

    def test_several_steps_share_one_line(self):
        reads = [step("read", "stock.py"), step("read", "pricing.py")]
        runs = [step("command", "one"), step("command", "two", "failed", code=1)]
        for provider, steps, words in (
            ("codex", runs, "Ran 2 commands"), ("codex", reads + runs, "4 tool calls · Ran two"), ("codex", runs[:1], "Ran one"),
            ("claude", [step("search", "def"), *reads], "Searched for 1 pattern, read 2 files"), ("claude", runs, "Ran 2 shell commands"),
            ("agy", reads, "Explored 2 files (stock.py, pricing.py)"), ("agy", runs, "Ran 2 commands (+1 · two)")):
            self.assertEqual(phrases.done(provider, steps), words)
        live = step("command", "python test_shop.py", "running", "live")
        self.assertEqual(phrases.doing("claude", [*runs, live], 2), "Running 3 shell commands · 2s…")
        self.assertEqual(phrases.hint("claude", live), ["$ python test_shop.py"])
        self.assertEqual(phrases.hint("claude", step("search", "def", "running")), ['"def"'])
        self.assertEqual([phrases.hint(p, live) for p in ("codex", "agy")], [[], []])

    def test_changes_failures_and_the_end_of_a_turn(self):
        new, old = step("edit", "notes.md", change="add", added=3), step("edit", "a.py", change="update", added=1, removed=2)
        self.assertEqual([phrases.change("claude", s) for s in (new, old)], ["Wrote 3 lines to notes.md", "Added 1 line, removed 2 lines"])
        self.assertEqual([phrases.change(p, new) for p in ("codex", "agy")], ["", ""])
        failed = step("command", "x", "failed", code=2)
        self.assertEqual([phrases.remark(p, failed) for p in ("codex", "claude", "agy")], ["exit 2", "exit code 2", "exit code: 2"])
        self.assertEqual(phrases.worked(65), "Worked for 1m 5s")
        self.assertRegex(phrases.worked(25, time.time()), r"^Worked for 25s • \d+:\d\d [AP]M$")
        self.assertEqual([phrases.worked(5, time.mktime((2027, 1, 2, h, 5, 0, 0, 0, -1)))[16:] for h in (0, 9, 12, 13)],
                         ["12:05 AM", "9:05 AM", "12:05 PM", "1:05 PM"])
        self.assertRegex(phrases.finished(17.3), r"^\w+ for 17s$")
        self.assertEqual(phrases.finished(17.3), phrases.finished(17.3))  # a chat that is opened again says the same

    def test_the_line_with_the_star(self):
        thought = "**Inspecting files**\n\nI look first.\n\n**Planning `tests`**\n\nThen I run them."
        self.assertEqual([phrases.heading(p, thought) for p in ("codex", "claude", "agy")], ["Planning `tests`", "", "Then I run them."])
        self.assertEqual([phrases.status(p, "Brewing") for p in ("codex", "claude", "agy")], ["Working", "Brewing…", "Generating..."])
        self.assertEqual([phrases.status("agy", "", "", a) for a in ("read", "write", "command")],
                         ["Reading file...", "Editing files...", "Running command..."])
        self.assertEqual([phrases.interrupt(p) for p in ("codex", "claude", "agy")], ["esc to interrupt", "esc to interrupt", "esc to cancel"])


class ProgressLayout(unittest.TestCase):
    def below(self, work):
        page = QWidget()
        page.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        page.resize(480, 450)
        layout = QVBoxLayout(page)
        layout.addWidget(work)
        marker = QLabel("Working")
        layout.addWidget(marker)
        layout.addStretch()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.close)
        page.show()

        def position():
            QTest.qWait(10)
            return marker.y()
        return position

    def test_folded_activity_never_pushes_the_next_participant_down(self):
        for name, role in product(PROVIDERS, ("Assemble · 독립 의견", "코드 작성")):
            with self.subTest(name=name, role=role):
                work = HelperWork(name, role)
                position = self.below(work)
                positions = [position()]
                work.show_state("running")
                positions.append(position())
                for kind, title in (("think", ""), ("read", "app.py"), ("search", "one\ntwo"), ("command", "run\n" * 6)):
                    for state in ("running", "ok"):
                        work.add(step(kind, title, state))
                        positions.append(position())
                        self.assertGreater(work.head.peek.width(), 0)
                        self.assertNotIn("\n", work.head.peek.text())
                work.act("asking")
                positions.append(position())
                work.show_draft("First line\n" + "long text " * 100)
                positions.append(position())
                work.finish({"ok": True, "elapsed": 3})
                positions.append(position())
                self.assertEqual(len(set(positions)), 1, positions)

    def test_live_output_stays_in_place_alone_grouped_and_inside_an_open_group(self):
        for name in PROVIDERS:
            with self.subTest(name=name):
                work = Work(name)
                position = self.below(work)
                first = "python -m unittest " + "tests.long_module " * 10
                work.add(step("command", first, "running", "a"))
                anchor = position()
                work.add(step("command", first, "running", "a", output="first line\nlast output"))
                self.assertEqual(position(), anchor)
                self.assertGreater(work.last.peek.contentsRect().width(), 50)
                work.add(step("command", "second\nwith arguments", "running", "b", output="one\ntwo\nthree"))
                self.assertTrue(work.last.isVisible())  # Even before Qt handles the next layout request.
                self.assertEqual(position(), anchor)
                work.add(step("command", "second\nwith arguments", ident="b"))
                self.assertEqual(position(), anchor)
                self.assertGreater(work.last.peek.contentsRect().width(), 50)
                self.assertIn("last output", work.last.peek.text())
                work.last.head.click()
                opened = position()
                self.assertGreater(opened, anchor)
                work.add(step("command", first, "ok", "a", output="first line\nlast output"))
                self.assertEqual(position(), opened)
                row = work.last.rows["b"]
                row.head.click()
                self.assertEqual(row.command.toPlainText(), "$ second\nwith arguments")
                work.last.head.click()
                self.assertEqual(position(), anchor)


class Look(DesktopFixture):
    def page(self, *services, main=None, language="ko"):
        w = self.launch(*(services or PROVIDERS))
        w.save(lambda data: edit_preferences(data, language=language))  # launch() sets one only for the first window of a test
        p = w.chat
        self.request = p.turn_start = p.append_message({"text": "Fix it"}, True)
        p.set_state("running", "")
        self.addCleanup(lambda: p.state == "idle" or w.closing or p.set_state("idle"))
        main = main or services[0]
        p.handle("stage", {"stage": planner.Stage("메인 AI", "chat", main, "model", "high", write=True)})
        return w, p

    def feed(self, p, provider, *items, helper=""):
        for item in items:
            if isinstance(item, str):
                p.handle("said" if helper else "message", {"provider": provider, "helper": helper, "role": "", "text": item})
            else:
                p.handle("step", {"provider": provider, "helper": helper, "role": "", "step": item})

    def end(self, p, provider, text, **more):
        class Result:
            limits = {}
        p.handle("result", {"answer": {"role": "메인 AI", "provider": provider, "model": "model", "effort": "high", "files": [], "denials": [], "ok": True,
                                       "elapsed": 35.2, "ended": time.time(), "text": text, "usage": {}, **more}, "result": Result})
        p.set_state("idle")

    def seen(self, p):
        """What can be seen from top to bottom: words, folds and blocks of steps."""
        found = []
        for i in range(p.thread_body.count() - 2):
            panel = p.thread_body.itemAt(i).widget()
            if not hidden(panel):
                view = None if isinstance(panel, Work) else panel.findChild(TextView)
                found.append(view.toPlainText() if view else panel.findChild(TurnFold) or panel)
        return found

    def test_the_text_fills_the_page_up_to_the_same_margin_on_three_sides(self):
        w, p = self.page("claude")
        self.feed(p, "claude", step("edit", "a.py", diff=DIFF, added=2, removed=1), "Done so far")
        for (width, height), nav, long in product(((935, 630), (1260, 900), (1920, 1040)), (True, False), (False, True)):
            with self.subTest(width=width, nav=nav, long=long):
                if long:
                    p.append_message({"text": "A long line of words. " * 400})
                w.resize(width, height)
                w.want_nav = nav
                w.arrange()
                QTest.qWait(40)
                self.assertEqual(p.thread_area.verticalScrollBar().isVisible(), long)
                left = w.pages.mapTo(w, QPoint()).x()
                for part in (self.request, w.composer, w.composer.surface):
                    x = part.mapTo(w, QPoint()).x()
                    self.assertEqual((x - left, w.width() - x - part.width()), (PAD, PAD), part)
                self.assertEqual(w.height() - w.composer.mapTo(w, QPoint(0, w.composer.height())).y(), PAD)
                if long:
                    p.remove_panel(p.thread_body.itemAt(p.thread_body.count() - 3).widget())

    def place(self):
        return QRect(self.win.composer.mapTo(self.win, QPoint()), self.win.composer.size())

    def first_screen(self, width=1500):
        w = self.launch("codex")
        w.resize(width, 900)
        QTest.qWait(40)
        place, left = self.place(), w.pages.mapTo(w, QPoint()).x()
        self.assertAlmostEqual(place.width(), COLUMN, delta=1)
        self.assertAlmostEqual(place.x() - left, w.width() - place.right() - 1, delta=1)
        self.assertTrue(w.chat.about.isVisible())
        return w, place, left

    def test_the_first_message_slides_the_input_down_while_it_widens(self):
        self.state(codex={"delay": .8})
        self.animated.return_value = True
        w, first, left = self.first_screen()
        w.composer.editor.setPlainText("Fix it")
        w.submit()
        seen = [self.place()]
        self.assertEqual((seen[0].x(), seen[0].width(), seen[0].bottom()), (first.x(), first.width(), first.bottom()))
        w.composer.editor.insertPlainText("typed on the way")
        while w.chat.opening:
            QTest.qWait(5)
            seen.append(self.place())
        for values in ([r.bottom() for r in seen], [r.width() for r in seen], [-r.x() for r in seen]):
            self.assertEqual(values, sorted(values))
            self.assertGreater(len(set(values)), 5)
        QTest.qWait(20)
        last = self.place()
        self.assertEqual((last.x() - left, w.width() - last.right() - 1, w.height() - last.bottom() - 1), (PAD,) * 3)
        self.assertFalse(w.findChildren(Opening))
        self.assertEqual(w.composer.editor.toPlainText(), "typed on the way")
        # Nothing slides for the next message or for a chat that is opened from the list.
        w.composer.editor.clear()
        self.idle()
        self.send("And then?")
        self.assertIsNone(w.chat.opening)
        self.idle()
        sid = w.active_id
        w.new()
        self.idle()
        self.assertAlmostEqual(self.place().width(), COLUMN, delta=1)
        w.restore(sid)
        self.assertIsNone(w.chat.opening)
        self.idle()
        QTest.qWait(40)
        self.assertEqual(self.place(), last)

    def test_a_message_that_comes_back_on_the_way_leaves_the_first_screen_as_it_was(self):
        self.animated.return_value = True
        w, first, _ = self.first_screen()
        with mock.patch.object(w.session, "prepare", side_effect=ConfigError("Not now")):
            w.composer.editor.setPlainText("Fix it")
            w.submit()
            self.assertIsNotNone(w.chat.opening)
            self.idle()
        self.assertIsNone(w.chat.opening)
        self.assertEqual(w.composer.editor.toPlainText(), "Fix it")
        w.tell()
        QTest.qWait(40)
        self.assertEqual(self.place(), first)
        self.assertTrue(w.title.isVisible() and w.chat.about.isVisible())

    def test_a_window_that_changes_on_the_way_still_ends_right(self):
        self.state(codex={"delay": .8})
        self.animated.return_value = True
        w, _, _ = self.first_screen()
        w.composer.editor.setPlainText("Fix it")
        w.submit()
        QTest.qWait(60)
        w.resize(1100, 700)
        w.toggle_nav()
        self.wait(lambda: not w.chat.opening)
        QTest.qWait(40)
        last, left = self.place(), w.pages.mapTo(w, QPoint()).x()
        self.assertEqual((last.x() - left, w.width() - last.right() - 1, w.height() - last.bottom() - 1), (PAD,) * 3)
        self.assertEqual(w.chat.footer.height(), 0)
        self.idle()

    def test_windows_can_turn_the_slide_off(self):
        self.assertIsInstance(animated(), bool)
        self.state(codex={"delay": .3})
        w, _, left = self.first_screen()
        w.composer.editor.setPlainText("Fix it")
        w.submit()
        self.assertIsNone(w.chat.opening)
        QTest.qWait(20)
        self.assertEqual(self.place().x() - left, PAD)
        self.idle()

    def test_an_ai_is_named_only_after_somebody_else(self):
        w, p = self.page(*PROVIDERS)
        say = lambda who, text="Words": p.append_message({"provider": who, "text": text})  # noqa: E731
        first, second = say("codex"), say("codex")
        p.append_message({"text": "A question"}, True)
        third = say("codex")
        p.helper_work("h", "agy", "자료 조사").show_state("running")
        fourth, fifth, sixth = say("codex"), say("claude"), say("codex")
        named = lambda panel: panel.name is not None and not panel.name.isHidden()  # noqa: E731
        self.assertEqual([named(x) for x in (first, second, third, fourth, fifth, sixth)], [True, False, False, False, True, True])
        self.assertEqual(fifth.name.text(), LABELS["claude"])
        p.remove_panel(fifth)  # a draft that gives way: the next one follows its own kind now
        self.assertFalse(named(sixth))
        p.remove_panel(first)
        self.assertTrue(named(second))
        helper = p.append_message({"provider": "codex", "author": {"provider": "agy", "role": "코드 작성"}, "text": "The report is the answer"})
        self.assertEqual(helper.name.text(), LABELS["agy"] + " · 코드 작성")

    def test_dots_take_the_color_of_their_ai_and_nothing_else_stands_before_the_words(self):
        w, p = self.page(*PROVIDERS)
        for name in PROVIDERS:
            reply = p.append_message({"provider": name, "text": "Words\n\nMore words"})
            QTest.qWait(20)
            self.assertEqual(reply.mark.dot, name + "_text")
            self.assertLess(reply.mark.mapTo(w, QPoint()).x(), reply.body.mapTo(w, QPoint()).x())
        self.assertEqual({"dot", "closed", "opened", "star"} - set(PATHS), set())

    def test_the_line_below_an_answer_separates_its_facts(self):
        w, p = self.page("codex", "claude")
        usage = {"input": 18_800, "cached": 11_656, "output": 132}
        for language, tail in (("ko", "35초 · ↑ 18,800 · ↓ 132 토큰 · 캐시 62.0%"), ("en", "35s · ↑ 18,800 · ↓ 132 tokens · 62.0% cached")):
            activate(language)
            self.addCleanup(activate, "ko")
            answer = p.append_message({"provider": "codex", "model": "gpt", "effort": "high", "elapsed": 35.2, "usage": usage, "text": "Done"})
            self.assertIn("gpt · high · " + tail, [x.text() for x in answer.findChildren(QLabel)])
            answer = p.append_message({"provider": "claude", "model": "opus", "effort": "high", "elapsed": 35.2, "text": "Done"})
            self.assertIn(phrases.finished(35.2) + " · opus · high", [x.text() for x in answer.findChildren(QLabel)])

    def test_the_status_line_follows_the_client_word_for_word(self):
        for name, think, words, rest in (
            ("codex", "**Planning tests**\n\nSoon", "Planning tests", "(3s • ↓ 314 tokens • esc to interrupt)"),
            ("claude", "Let me see", None, "(3s · ↓ 314 tokens · thinking · esc to interrupt)"),
            ("agy", "I look.\n\nThen I run it.", "Then I run it.", "(3s · ↓ 314 tokens · esc to cancel)")):
            for language in ("ko", "en"):
                with self.subTest(name=name, language=language):
                    w, p = self.page(name, language=language)
                    self.assertEqual(p.phase.full, {"codex": "Working", "claude": p.verb + "…", "agy": "Generating..."}[name])
                    self.feed(p, name, step("think", output=think, state="running"))
                    p.handle("tokens", {"provider": name, "model": "model", "role": "메인 AI", "usage": {"input": 9, "output": 314}})
                    self.wait(lambda: "314" in w.elapsed.text())
                    p.launch_time = time.monotonic() - 3.2
                    p.tick()
                    self.assertEqual((str(p.phase.full), w.elapsed.text()), (words or p.verb + "…", rest))
                    if name == "agy":
                        self.feed(p, name, step("think", output=think), step("command", "ls", "running"))
                        self.assertEqual(p.phase.full, "Running command...")
                    if name == "claude":
                        self.feed(p, name, step("think", output=think, seconds=4))
                        self.assertIn("thought for 4s", w.elapsed.text())
                    p.set_state("idle")
                    w.close()

    def test_both_halves_of_the_status_line_change_their_words_together(self):
        for name, language in product(PROVIDERS, ("ko", "en")):
            with self.subTest(name=name, language=language):
                w, p = self.page(name, language=language)
                line = lambda: (str(p.phase.full), w.elapsed.text())  # noqa: E731
                own, nexus = phrases.interrupt(name), {"ko": "Esc로 중단", "en": "Esc to stop"}[language]
                self.assertIn(own, line()[1])
                p.wait_for_helpers(True)
                self.assertEqual(line()[0], f"{LABELS[name]} · " + {"ko": "도우미 결과 대기 중", "en": "Waiting for helpers"}[language])
                self.assertTrue(line()[1].endswith(nexus + ")"), line())
                p.wait_for_helpers(False)
                self.assertTrue(line()[1].endswith(own + ")"), line())
                # A message that is being sent, a question for the user and the way back.
                p.set_state("planning", client=name)
                self.assertTrue(line()[1].endswith(own + ")"), line())
                p.set_state("running", "Nexus")
                self.assertTrue(line()[1].endswith(nexus + ")"), line())
                p.set_state("idle")
                self.assertEqual(w.elapsed.text(), "")
                w.close()

    def test_codex_folds_a_finished_turn_and_the_others_leave_it(self):
        for name in PROVIDERS:
            with self.subTest(name):
                w, p = self.page(name)
                self.feed(p, name, "I look", step("read", "a.py"), "Half of it")
                p.complete_update(p.stage_updates[-1])  # a whole answer before an addition
                added = p.append_message({"text": "One more thing"}, True)
                self.feed(p, name, step("command", "pytest"))
                p.helper_work("h", "agy" if name != "agy" else "codex", "자료 조사").show_state("running")
                p.end_helper("h", {"ok": True, "elapsed": 2, "files": 0, "speech": "Found it"})
                work, block = p.works[-1], p.thread_view.findChild(HelperWork)
                self.end(p, name, "All done")
                if name == "codex":
                    _, fold, *rest = self.seen(p)
                    self.assertIsInstance(fold, TurnFold)
                    self.assertEqual(rest, ["Half of it", "One more thing", block, "All done"])
                    fold.head.click()
                    self.assertEqual([type(x) for x in self.seen(p)], [str, TurnFold, str, Work, str, str, Work, HelperWork, str])
                    fold.head.click()
                    self.assertEqual(self.seen(p)[2:], rest)
                else:
                    self.assertFalse(p.thread_view.findChildren(TurnFold))
                    self.assertEqual([x for x in self.seen(p) if isinstance(x, str)], ["Fix it", "I look", "Half of it", "One more thing", "All done"])
                    self.assertIn(work, self.seen(p))
                self.assertFalse(hidden(added))
                w.close()

    def test_nothing_folds_under_the_eyes_of_a_reader(self):
        w, p = self.page("codex")
        w.resize(935, 630)
        self.feed(p, "codex", *(f"Message {n}. " * 60 for n in range(6)))
        bar = p.thread_area.verticalScrollBar()
        self.wait(lambda: bar.maximum() // 2 >= 55 and not p.placing)  # closer to the end than 55 still follows
        bar.setValue(bar.maximum() // 2)
        self.assertFalse(p.follow)
        place = bar.value()
        self.end(p, "codex", "All done")
        QTest.qWait(50)
        self.assertFalse(p.thread_view.findChildren(TurnFold))
        self.assertEqual(bar.value(), place)

    def member(self, w, p, name, *items, main="codex"):
        stage = planner.Stage("Assemble · 독립 의견", "research", name, "model-" + name, "high", write=False)
        p.handle("helper", {"id": name, "state": "running", "stage": stage})
        self.feed(p, name, *items, helper=name)
        return p.helpers[name]

    def inside(self, block):
        """What an opened block shows, from top to bottom."""
        out = []
        for i in range(block.inner.count()):
            part = block.inner.itemAt(i).widget()
            if isinstance(part, QLabel):
                out.append(part.text())
            elif isinstance(part, Reply):
                out.append(part.body.toPlainText())
            else:
                out.append(part.head.accessibleName())
        return out

    def test_each_member_of_assemble_is_one_line_that_opens_to_its_whole_screen(self):
        w, p = self.page(*PROVIDERS, main="codex")
        steps = step("read", "a.py", ident="r"), step("command", "pytest", "running", "c", output="1 passed")
        blocks = {name: self.member(w, p, name, steps[0], "I read it.", steps[1]) for name in PROVIDERS}
        QTest.qWait(20)
        for name, block in blocks.items():
            self.assertFalse(block.head.opened or block.rows.isVisible())
            self.assertEqual(block.who.text(), LABELS[name] + " · 독립 의견")
            self.assertTrue(block.head.peek.isVisible())  # the folded line follows what it does
        self.assertEqual([b.head.peek.text() for b in blocks.values()],
                         ["· Running pytest", "· Running 1 shell command… · $ pytest", "· Running (pytest)"])
        for name, block in blocks.items():
            with self.subTest(name):
                block.head.head.click()
                live = {"codex": "Running pytest", "claude": "Running 1 shell command…", "agy": "Running (pytest)"}[name]
                done = {"codex": "Ran pytest", "claude": "Ran 1 shell command", "agy": "Ran (pytest)"}[name]
                read = {"codex": "Read a.py", "claude": "Read 1 file", "agy": "Explored 1 file (a.py)"}[name]
                self.assertTrue(block.rows.isVisible())
                self.assertFalse(block.head.peek.isVisible())
                self.assertEqual(self.inside(block), ["model-" + name + " · high", read, "I read it.", live])
                # It goes on while it is open: the step ends, and the text appears as it is written.
                self.feed(p, name, {**steps[1], "state": "ok"}, helper=name)
                p.handle("draft", {"provider": name, "helper": name, "text": "My opinion so f"})
                self.assertEqual(self.inside(block), ["model-" + name + " · high", read, "I read it.", done, "My opinion so f"])
                block.head.head.click()
                self.assertEqual(block.head.peek.text(), "· My opinion so f")
                block.head.head.click()
                self.feed(p, name, "My opinion so far.", helper=name)
                self.assertEqual(self.inside(block)[-1], "My opinion so far.")
                p.end_helper(name, {"ok": True, "elapsed": 21.4, "files": 0, "speech": "My opinion so far."}, 1)
                self.assertEqual(self.inside(block)[2:][::2], ["I read it.", "My opinion so far."])  # the report is there once
                self.assertEqual((block.head.verb.text(), block.head.note.text()), ("Done", "(2 tool uses · 21s)"))

    def test_lines_of_a_block_that_was_never_opened_are_not_built(self):
        w, p = self.page("codex", "claude")
        block = self.member(w, p, "claude", *(step("command", f"run {n}") for n in range(200)), "Words")
        self.assertFalse(block.lines or block.texts)
        block.head.head.click()
        self.assertEqual(self.inside(block)[1:], ["Ran 200 shell commands", "Words"])

    def test_what_a_member_says_on_the_way_is_kept_with_the_chat_and_never_reaches_another_ai(self):
        self.state(**{name: {"update": f"NOTE-{name}", "text": f"OPINION-{name}\nREPLY: none"} for name in PROVIDERS})
        w = self.launch(*PROVIDERS)
        w.save(lambda cfg: team.set_meeting(cfg, lead="codex"))
        w.composer.provider.select_choice(team.MEETING)
        self.send("Is it right?")
        self.idle()
        for reopened in (False, True):
            if reopened:
                sid = w.active_id
                w.close()
                self.wait(lambda: w.bus.closed)
                w = self.launch()
                w.restore(sid)
                self.idle()
            with self.subTest(reopened=reopened):
                blocks = w.thread_view.findChildren(HelperWork)
                self.assertEqual(len(blocks), 6)
                for block in blocks:
                    block.head.head.click()
                    texts = [t for t in self.inside(block) if "NOTE-" in t or "OPINION-" in t]
                    self.assertEqual(texts[0], f"NOTE-{block.provider}")
                    self.assertEqual(len(texts), 2, texts)
                    self.assertTrue(texts[1].startswith(f"OPINION-{block.provider}"))
        prompts = [r["prompt"] for r in self.turns()]
        self.assertTrue(any("OPINION-claude" in text for text in prompts))
        self.assertFalse([text for text in prompts if "NOTE-" in text])
        w.composer.provider.select_choice(("claude", None))
        self.send("Go on")
        self.idle()
        self.assertNotIn("NOTE-", self.turns("claude")[-1]["prompt"])

    def test_lines_side_by_side_keep_their_places_in_a_reopened_chat(self):
        """The first one to begin is the last one to act."""
        def places():
            return [(b.provider, b.head.verb.text()) for b in w.thread_view.findChildren(HelperWork)]

        def overtaken(session, job):
            if job.state == "queued":
                job.crew._dispatch()  # another helper ends at this very moment and starts whoever waits
            changed(session, job)

        changed = DesktopSession.helper_changed
        parts = [{"role": "code", "task": "A", "files": ["a.py"]}, {"role": "docs", "task": "B", "files": ["b.md"]}]
        for mode in ("Assemble", "Auto", "Auto, started by another helper"):
            with self.subTest(mode), mock.patch.object(DesktopSession, "helper_changed", overtaken if "," in mode else changed):
                slow = {"delay": .6}
                self.state(**({"codex": slow, "claude": {"update": "Fast"}, "agy": {"update": "Fast"}} if mode == "Assemble" else
                              {"codex": {"handoffs": [{"parts": parts}]}, "claude": slow, "agy": {"update": "Fast"}}))
                w = self.launch(*PROVIDERS)
                if mode == "Assemble":
                    w.composer.provider.select_choice(team.MEETING)
                self.send("Look at it", provider=None if mode == "Assemble" else "codex")
                self.idle()
                before = places()
                self.assertEqual([who for who, _ in before][:3], list(PROVIDERS) if mode == "Assemble" else ["claude", "agy"])
                events = Archive.read(w.session)[0][-1]["events"]
                acted = [e[2]["provider"] for e in events if e[1] in ("said", "step") and e[2].get("helper")]
                self.assertNotEqual(acted[0], before[0][0])  # what they did would put another one first
                begun = [e[2]["helper"] for e in events if e[1] == "begun"]
                self.assertEqual(len(begun), len(set(begun)))
                sid = w.active_id
                w.new()
                self.idle()
                w.restore(sid)
                self.idle()
                self.assertEqual(places(), before)
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_a_helper_of_auto_shows_its_words_and_steps_live_and_from_the_record(self):
        read = [{"type": "assistant", "message": {"content": [{"type": "text", "text": "I read the file first."}, {
            "type": "tool_use", "id": "r", "name": "Read", "input": {"file_path": str(self.project / "app.py")}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "r", "content": "1\ta"}]}}]
        self.state(codex={"handoffs": [{"role": "code", "task": "Fix", "files": ["app.py"]}]},
                   claude={"events": [*read, {"wait_for_release": True}], "text": "REPORT-77 Fixed"})
        w = self.launch("codex", "claude")
        self.send("Fix it", provider="codex")
        self.wait(lambda: any(h.texts or len(h.items) > 1 for h in w.chat.helpers.values()))
        block, = w.chat.helpers.values()
        block.head.head.click()
        self.assertEqual(self.inside(block)[1:3], ["I read the file first.", "Read 1 file 1 line"])
        (self.bin / "release").touch()
        self.idle()
        self.assertEqual(sum("REPORT-77" in t for t in self.inside(block)), 1)
        kept = [e for e in Archive.read(w.session)[0][-1]["events"] if e[1] == "said"]
        self.assertEqual([e[2]["text"] for e in kept][0], "I read the file first.")
        sid, before = w.active_id, self.inside(block)
        w.new()
        self.idle()
        w.restore(sid)
        self.idle()
        again, = w.thread_view.findChildren(HelperWork)
        again.head.head.click()
        words = lambda rows: [t for t in rows[1:] if "tokens" not in t]  # noqa: E731
        self.assertEqual(words(self.inside(again)), words(before))

    def test_stopping_is_worded_by_the_ai_that_worked_also_after_reopening(self):
        waits = lambda: sum(bool(c.get("waiting_for_stop")) for c in self.calls())  # noqa: E731
        for want in (None, *PROVIDERS):
            with self.subTest(want or "Assemble"):
                self.state(**{name: {"mode": "await_interrupt"} for name in PROVIDERS})
                w = self.launch(*PROVIDERS)
                before = waits()
                if want:
                    self.send("Look at it", provider=want)
                else:
                    w.composer.provider.select_choice(team.MEETING)
                    self.send("Look at it")
                self.wait(lambda: waits() >= before + (1 if want else 3))
                self.escape()
                self.idle()
                sid = w.active_id
                lines = lambda: [x.text() for x in w.thread_view.findChildren(QLabel) if "nterrupted" in x.text() and x.objectName() == "muted"]  # noqa: E731
                live = lines()
                self.assertEqual(live, [phrases.stopped(want or "codex")])  # the lead speaks for all three
                w.new()
                self.idle()
                w.restore(sid)
                self.idle()
                self.assertEqual(lines(), live)
                w.close()
                self.wait(lambda: w.bus.closed)

    def test_lists_and_questions_show_no_sign_for_the_enter_key(self):
        from nexus_desktop.tests.test_question_flow import question
        w = self.launch(*PROVIDERS)
        c = w.composer
        signs = lambda: {x.text() for x in w.findChildren(QLabel) if x.isVisible() and len(x.text()) == 1}  # noqa: E731
        c.editor.setPlainText("/")
        QTest.qWait(30)
        self.assertEqual(signs() & {"↵", "›"}, {"›"})
        for panel in (c.model_list, c.permission_list):
            c.editor.clear()
            panel.open(w.session.cwd) if panel is c.permission_list else panel.open()
            QTest.qWait(30)
            self.assertEqual(signs() & {"↵", "›"}, {"›"})
            panel.hide()
        w.chat.handle("inquiry", question("other"))
        QTest.qWait(30)
        self.assertNotIn("↵", signs())
        w.chat.end_inquiry()
