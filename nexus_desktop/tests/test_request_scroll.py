"""Keep the user's place in a request while the messages above it rewrap."""
from itertools import product
import json
import random

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QKeyEvent, QWheelEvent
from PySide6.QtTest import QTest

from nexus_desktop.engine import Ticket, edit_preferences
from nexus_desktop.tests.test_desktop import DesktopFixture, QT
from nexus_desktop.tests.test_question_flow import question
from nexus_desktop.tests.test_question_geometry import delete_request, settle
from nexus_desktop.timeline import TurnFold
from nexus_terminal.approvals import ToolRequest


class RequestScroll(DesktopFixture):
    def setUp(self):
        super().setUp()
        w = self.launch("codex", language="en")
        self.page = p = w.chat
        self.other = w.create_chat(w.session.cwd)
        w.pages.addWidget(self.other)
        for chat in (p, self.other):
            chat.set_state("running")
            self.addCleanup(chat.set_state, "idle")
        self.addCleanup(p.end_inquiry)
        p.show_chat(True)
        w.resize(935, 630)
        self.view = p.thread_area.viewport()
        self.bar = p.thread_area.verticalScrollBar()
        self.draft = p.composer.editor
        self.draft.setPlainText("\n".join(f"Line {n}" for n in range(12)))
        for user in (False, True):
            p.append_message({"text": "Keep the customer history and the monthly report. " * 40}, user)
        settle()

    def request(self, *, expanded=False, number=0):
        self.page.handle("permission", Ticket(delete_request(), ("edit", number)))
        settle()
        if expanded:
            self.mouse(self.page.prompt.more)
            settle()
        return self.page.prompt

    def top(self):
        return self.page.prompt.mapTo(self.view, QPoint()).y()

    def check_buttons(self):
        for button in (self.page.prompt.no, self.page.prompt.yes):
            self.assertEqual(button.visibleRegion().boundingRect(), button.rect())

    def check_jump(self):
        jump = self.page.jump
        if jump.isVisible():
            self.assertLess(self.bar.value(), self.bar.maximum())
            self.assertEqual(jump.visibleRegion().boundingRect(), jump.rect())
            self.assertIs(self.win.childAt(jump.mapTo(self.win, jump.rect().center())), jump)
        else:
            self.assertLess(self.bar.maximum() - self.bar.value(), 55)

    def decide(self):
        self.page.prompt.reject()
        settle()
        self.page.append_message({"text": "The next answer. " * 24})
        settle()
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_first_line_after_widening_or_returning_to_a_chat(self):
        w, p = self.win, self.page
        p.handle("inquiry", question("several"))
        for expanded, away in product((False, True), repeat=2):
            with self.subTest(expanded=expanded, away=away):
                w.resize(935, 630)
                settle()
                card = self.request(expanded=expanded)
                try:
                    if expanded:
                        self.assertGreater(card.height(), self.view.height())
                    for width in (1260, 1450):
                        if away:
                            self.bar.setValue(self.bar.maximum())
                            w.switch_chat(self.other)
                        w.resize(width, 630)
                        settle()
                        if away:
                            w.switch_chat(p)
                            settle()
                        self.assertGreaterEqual(self.top(), 0, width)
                        self.assertLess(self.top(), self.view.height(), width)
                finally:
                    card.reject()
                    settle()

    def test_buttons_stay_in_view_when_a_message_or_question_arrives(self):
        p = self.page
        self.request(expanded=True)
        self.mouse(p.jump)
        settle()
        self.check_buttons()
        p.append_message({"text": "Another progress update. " * 12})
        settle()
        self.check_buttons()
        p.handle("inquiry", question("several"))
        settle()
        self.check_buttons()
        QTest.keyClick(self.draft, Qt.Key.Key_X)
        settle()
        self.check_buttons()
        self.decide()

    def test_resizing_with_a_long_draft_keeps_the_buttons_in_view(self):
        self.win.resize(1100, 630)
        self.page.handle("inquiry", question("several"))
        settle()
        self.request(expanded=True)
        self.mouse(self.page.jump)
        settle()
        self.check_buttons()
        self.win.resize(1260, 947)
        settle()
        self.check_buttons()
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_middle_of_details_stays_put_until_the_whole_card_fits(self):
        p = self.page
        p.handle("inquiry", question("several"))
        card = self.request(expanded=True)
        self.bar.setValue((self.bar.value() + self.bar.maximum()) // 2)
        settle()
        before = self.top()
        self.assertLess(before, -55)
        self.assertGreater(self.bar.maximum() - self.bar.value(), 55)
        p.append_message({"text": "Another update. " * 12}, True)
        settle()
        self.assertEqual(self.top(), before)
        self.win.resize(1450, 1400)
        settle()
        self.assertEqual(card.visibleRegion().boundingRect(), card.rect())
        self.win.resize(935, 630)
        settle()
        self.check_buttons()
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.decide()

    def test_space_reveals_an_unseen_decision_even_when_held(self):
        w = self.activate_window()
        p = self.page
        p.handle("inquiry", question("several"))
        for size, expanded in product(((935, 630), (1180, 690)), (False, True)):
            with self.subTest(size=size, expanded=expanded):
                w.resize(*size)
                settle()
                self.mouse(self.view, QPoint(3, 33))
                card = self.request(expanded=expanded)
                # A wide chat can fit the entire decision. Page away while keeping
                # focus on Deny, just as when the user rereads the work above it.
                QTest.keyClick(w.windowHandle(), Qt.Key.Key_PageUp)
                settle()
                self.assert_focus(card.no)
                self.assertNotEqual(card.no.visibleRegion().boundingRect(), card.no.rect())
                handle, space = w.windowHandle(), Qt.Key.Key_Space
                QTest.keyPress(handle, space)
                settle()
                for kind in (QEvent.Type.KeyRelease, QEvent.Type.KeyPress) * 3:
                    QT.sendEvent(handle, QKeyEvent(kind, space, Qt.KeyboardModifier.NoModifier, " ", True))
                QTest.keyRelease(handle, space)
                settle()
                self.assertIs(p.prompt, card)
                self.check_buttons()
                QTest.keyClick(handle, space)
                self.assertIsNone(p.prompt)

    def test_releasing_space_after_paging_away_does_not_decide(self):
        handle = self.activate_window().windowHandle()
        for name in ("yes", "no", "repeat"):
            with self.subTest(button=name):
                card = self.request(expanded=True)
                self.mouse(self.page.jump)
                settle()
                button = getattr(card, name)
                button.setFocus()
                self.assertEqual(button.visibleRegion().boundingRect(), button.rect())
                QTest.keyPress(handle, Qt.Key.Key_Space)
                self.assertTrue(button.isDown())
                QTest.keyClick(handle, Qt.Key.Key_PageUp)
                settle()
                self.assertNotEqual(button.visibleRegion().boundingRect(), button.rect())
                QTest.keyRelease(handle, Qt.Key.Key_Space)
                settle()
                self.assertIs(self.page.prompt, card)
                self.assertFalse(button.isDown())
                self.assertEqual(button.visibleRegion().boundingRect(), button.rect())
                QTest.keyClick(handle, Qt.Key.Key_Space)
                self.assertIsNone(self.page.prompt)

    def test_paging_through_clipped_details_skips_no_part_of_the_command(self):
        handle = self.activate_window().windowHandle()
        paths = [f"frontend/src/components/CustomerSubscriptionManagementAndOrder{name}.tsx"
                 for name in ("Dialog", "Panel", "Widget", "List", "Table")]
        command = "node build.js " + " ".join(paths) + " --overwrite " + " ".join(x + ".bak" for x in paths)
        request = ToolRequest("codex", "command", "D:/Work", json.dumps({"command": command}),
                              "Clean up.", ("command",))
        for asking in (False, True):
            if asking:
                self.page.handle("inquiry", question("several"))
                settle()
            for key in (Qt.Key.Key_PageDown, Qt.Key.Key_Space):
                with self.subTest(asking=asking, key=key):
                    self.page.handle("permission", Ticket(request))
                    settle()
                    card = self.page.prompt
                    card.more.setFocus(Qt.FocusReason.TabFocusReason)
                    QTest.keyClick(handle, Qt.Key.Key_Space)
                    settle()
                    QTest.keyClick(handle, Qt.Key.Key_Tab)
                    settle()
                    self.assert_focus(card.details)
                    bar, view = card.details.verticalScrollBar(), card.details.viewport()
                    page, end = bar.pageStep(), 0
                    self.assertGreater(bar.maximum(), 0)
                    try:
                        while True:
                            visible = view.visibleRegion().boundingRect().translated(0, bar.value())
                            self.assertLessEqual(visible.top(), end)
                            end = visible.bottom() + 1
                            if bar.value() == bar.maximum():
                                break
                            before = bar.value()
                            QTest.keyClick(handle, key)
                            settle()
                            self.assertGreater(bar.value(), before)
                            self.assertEqual(bar.pageStep(), page)
                        QTest.keyClick(handle, Qt.Key.Key_Tab)
                        settle()
                        last = view.visibleRegion().boundingRect().translated(0, bar.value())
                        self.assertLessEqual(last.top(), end)
                        self.assertEqual(last.bottom() + 1, bar.maximum() + view.height())
                    finally:
                        card.reject()
                        settle()

    def test_keyboard_returns_to_scrolled_details_and_reveals_them_after_the_wheel(self):
        handle = self.activate_window().windowHandle()
        key, mod = Qt.Key, Qt.KeyboardModifier

        def press(code, modifier=mod.NoModifier):
            QTest.keyClick(handle, code, modifier)
            settle()

        for language, asking in product(("en", "ko"), (False, True)):
            with self.subTest(language=language, asking=asking):
                self.win.save(lambda d: edit_preferences(d, language=language, font_size=21))
                if asking:
                    self.page.handle("inquiry", question("several"))
                card = self.request()
                card.more.setFocus(Qt.FocusReason.TabFocusReason)
                box = card.details
                bar, view = box.verticalScrollBar(), box.viewport()

                def visible():
                    self.assert_focus(box)
                    rect = view.visibleRegion().boundingRect()
                    self.assertGreaterEqual(rect.height(), min(view.height(), self.view.height()) - 2)
                    return rect.translated(0, bar.value())

                try:
                    press(key.Key_Space)
                    press(key.Key_Tab)
                    self.assertGreater(bar.maximum(), 0)
                    for down in (True, False):
                        if not down:
                            press(key.Key_Tab)
                            self.assert_focus(card.no)
                            self.check_buttons()
                            press(key.Key_Backtab, mod.ShiftModifier)
                        previous = visible()
                        self.assertEqual(bar.value(), 0 if down else bar.maximum())
                        while bar.value() != (bar.maximum() if down else 0):
                            before = bar.value()
                            press(key.Key_PageDown if down else key.Key_PageUp)
                            current = visible()
                            self.assertGreater(bar.value() - before if down else before - bar.value(), 0)
                            self.assertLessEqual(max(previous.top(), current.top()), min(previous.bottom(), current.bottom()) + 1)
                            previous = current

                    for code, modifier in ((key.Key_PageDown, mod.NoModifier), (key.Key_Space, mod.ShiftModifier),
                                           (key.Key_PageUp, mod.KeypadModifier), (key.Key_Up, mod.NoModifier),
                                           (key.Key_Down, mod.NoModifier), (key.Key_Home, mod.NoModifier),
                                           (key.Key_End, mod.NoModifier)):
                        bar.setValue(bar.maximum() // 2)
                        point = QPoint(4, 4)
                        for _ in range(30):
                            if view.visibleRegion().isEmpty():
                                break
                            QT.sendEvent(self.view, QWheelEvent(point, self.view.mapToGlobal(point), QPoint(), QPoint(0, 120),
                                         Qt.MouseButton.NoButton, mod.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
                            settle()
                        self.assertTrue(view.visibleRegion().isEmpty())
                        before = self.bar.value(), bar.value()
                        press(key.Key_Shift)
                        press(key.Key_Control)
                        press(key.Key_C, mod.ControlModifier)
                        self.assertEqual((self.bar.value(), bar.value()), before)
                        press(code, modifier)
                        visible()
                        self.assertNotEqual(bar.value(), before[1], code)
                finally:
                    card.reject()
                    self.page.end_inquiry()
                    settle()

    def test_jump_at_maximum_follows_the_buttons_after_shrinking(self):
        w, p = self.win, self.page
        self.request(expanded=True)
        self.bar.setValue(self.bar.maximum() - 65)
        settle()
        # The range has shrunk under the pointer before the jump button disappears.
        w.resize(935, 735)
        self.assertEqual(self.bar.value(), self.bar.maximum())
        point = p.jump.mapTo(w, p.jump.rect().center())
        self.assertIs(w.childAt(point), p.jump)
        QTest.mouseClick(w.windowHandle(), Qt.MouseButton.LeftButton, pos=point)
        settle()
        self.check_jump()
        w.resize(935, 630)
        settle()
        p.append_message({"text": "Another update. " * 24})
        settle()
        self.check_buttons()
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_deciding_at_the_top_follows_again_when_everything_fits(self):
        p = self.page
        p.show_chat(False)
        p.show_chat(True)
        p.append_message({"text": "Inspect the changes."}, True)
        settle()
        self.request(expanded=True)
        self.bar.setValue(0)
        settle()
        self.assertTrue(p.jump.isVisible())
        p.prompt.reject()
        settle()
        self.assertEqual(self.bar.maximum(), 0)
        self.assertFalse(p.jump.isVisible())
        p.append_message({"text": "The next answer. " * 120})
        settle()
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_narrowing_keeps_the_jump_button_above_the_draft(self):
        w, p = self.win, self.page
        paths = [rf"D:\Work\frontend\src\components\CustomerSubscriptionManagementAndOrder{name}.tsx"
                 for name in ("Dialog", "Panel", "Widget")]
        script = "; ".join(f"fs.writeFileSync('{x}',fs.readFileSync('{x}.bak'))" for x in paths)
        command = json.dumps({"command": f'node -e "{script}"'})
        request = ToolRequest("codex", "command", "D:/Work", command,
                              "Clean up obsolete components after finishing the new version of the project and checking the results.",
                              ("command",))
        for height in (755, 785):  # Different fonts wrap the paths at different widths.
            with self.subTest(height=height):
                w.resize(1260, height)
                settle()
                p.handle("permission", Ticket(request, ("command",)))
                settle()
                w.resize(1180, height)
                settle()
                try:
                    self.check_jump()
                finally:
                    p.prompt.reject()
                    settle()

    def read_progress_after_deciding(self):
        p = self.page
        p.turn_start = p.append_message({"text": "Check the files"}, True)
        for n in range(9):
            p.show_update("codex", f"Checked file {n}.")
        p.fold_turn(35)
        settle()
        head = p.thread_view.findChildren(TurnFold)[-1].head
        self.check_buttons()
        self.mouse(p.prompt.no)
        settle()
        self.assertIsNone(p.prompt)
        before = head.mapTo(self.view, QPoint()).y()
        self.mouse(head)
        settle()
        self.assertEqual(head.mapTo(self.view, QPoint()).y(), before)
        p.append_message({"text": "The next answer. " * 24})
        settle()
        self.assertEqual(head.mapTo(self.view, QPoint()).y(), before)

    def test_opening_progress_after_a_decision_keeps_its_heading_in_place(self):
        self.request(expanded=True)
        self.mouse(self.page.jump)
        settle()
        self.read_progress_after_deciding()

    def test_request_walk(self):
        self.activate_window()
        w, p = self.win, self.page
        rng = random.Random(4317)
        self.request()
        buttons = False
        for step in range(320):
            action = rng.choice(("width", "height", "side", "draft", "message", "message", "ask",
                                 "details", "chat", "font", "jump", "jump", "space", "decide"))
            if action == "width":
                w.resize(rng.choice((935, 1100, 1260, 1450)), w.height())
            elif action == "height":
                w.resize(w.width(), rng.choice((630, 720, 900, 1100)))
            elif action == "side":
                w.toggle_nav()
            elif action == "draft":
                self.draft.setPlainText("line\n" * rng.randrange(40))
            elif action == "message":
                p.append_message({"text": "New information. " * rng.randrange(1, 40)}, rng.choice((True, False)))
            elif action == "ask":
                if p.inquiry:
                    p.end_inquiry()
                else:
                    p.handle("inquiry", question("several"))
            elif action == "details" and not buttons:
                self.mouse(p.prompt.more)
            elif action == "chat":
                w.switch_chat(self.other)
                settle()
                w.switch_chat(p)
                buttons = False
            elif action == "font":
                w.save(lambda d: edit_preferences(d, font_size=rng.choice((13, 15, 21))))
            elif action == "jump" and p.jump.isVisible():
                self.mouse(p.jump)
                buttons = True
            elif action == "space":
                card = p.prompt
                button = rng.choice((card.yes, card.no, card.repeat))
                button.setFocus()
                seen = button.visibleRegion().boundingRect() == button.rect()
                QTest.keyClick(w.windowHandle(), Qt.Key.Key_Space)
                settle()
                if seen:
                    self.assertIsNone(p.prompt, step)
                    self.request(number=step + 1)
                else:
                    self.assertIs(p.prompt, card, step)
                    self.check_buttons()
                buttons = not seen
            elif action == "decide":
                if buttons and not p.inquiry:
                    self.read_progress_after_deciding()
                else:
                    self.decide()
                self.request(number=step + 1)
                buttons = False
            settle()
            with self.subTest(step=step, action=action):
                self.check_jump()
                if buttons:
                    self.check_buttons()
                else:
                    self.assertGreaterEqual(self.top(), 0)
