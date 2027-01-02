"""The AI setup button: who works in the two Nexus modes, with the way to those settings. And the menu for folders beside it."""
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QMenu

from nexus_desktop import meeting
from nexus_desktop.engine import edit_preferences, preferences
from nexus_desktop.settings import AGENTS
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.tests.test_recent import intercept
from nexus_desktop.timeline import HelperWork
from nexus_desktop.visuals import C
from nexus_terminal import team
from nexus_terminal.config import PROVIDERS

AUTO, DIRECT = (None, None), ("codex", "gpt-top")


class AISetup(DesktopFixture):
    def words(self, widget, inside=None):
        return [x.text() for x in widget.findChildren(QLabel) if x.isVisibleTo(inside or widget)]

    def test_it_is_there_for_the_nexus_modes_and_opens_the_page_of_the_mode_in_use(self):
        w = self.launch(*PROVIDERS)
        w.resize(1280, 800)
        for lang, title in (("ko", "AI 세팅"), ("en", "AI setup")):
            w.save(lambda d: edit_preferences(d, language=lang))
            for choice, page in ((DIRECT, None), (AUTO, "Auto"), (team.MEETING, "Assemble"), (DIRECT, None), (team.MEETING, "Assemble")):
                with self.subTest(lang=lang, choice=choice):
                    w.composer.provider.select_choice(choice)
                    QTest.qWait(30)
                    self.assertEqual(w.roles_button.isVisible(), bool(page))
                    if not page:
                        continue
                    shown = "Nexus · " + ("Codex" if page == "Auto" else page)  # in Auto it names the main AI
                    self.assertEqual((w.composer.provider.currentText(), w.roles_button.text().strip()), (shown, title))
                    self.mouse(w.roles_button)
                    pane = w.settings
                    self.assertEqual(pane.stack.currentIndex(), AGENTS)
                    self.assertEqual(pane.nexus_tabs.tabText(pane.nexus_tabs.currentIndex()), page)
                    w.close_settings()
                    self.assertEqual(w.composer.provider.choice(), choice)
        self.assertFalse(self.turns())

    def test_it_follows_the_chat_that_is_open_and_comes_back_after_a_restart(self):
        w = self.launch("codex", "claude")
        self.send("Only Codex", provider="codex", model="gpt-top")
        self.idle()
        direct = w.active_id
        w.new()
        self.idle()
        w.composer.provider.select_choice(AUTO)
        self.send("With Nexus")
        self.idle()
        nexus = w.active_id
        self.assertNotIn(None, (direct, nexus))
        for again in range(2):
            for sid, shown in ((direct, False), (nexus, True), (direct, False)):
                with self.subTest(again=again, shown=shown):
                    w.restore(sid)
                    self.idle()
                    QTest.qWait(30)
                    self.assertEqual((w.active_id, w.roles_button.isVisible()), (sid, shown))
            w.close()
            self.wait(lambda: w.bus.closed)
            w = self.launch()

    def test_the_overview_fits_the_smallest_window_in_both_languages_and_modes(self):
        w = self.launch(*PROVIDERS)
        w.resize(w.minimumSize())
        for lang, title in (("ko", "AI 세팅"), ("en", "AI setup")):
            w.save(lambda d: edit_preferences(d, language=lang))
            for choice in (AUTO, team.MEETING):
                with self.subTest(lang=lang, choice=choice):
                    w.composer.provider.select_choice(choice)
                    QTest.qWait(30)
                    self.assertTrue(w.roles_button.isVisible())
                    w.duties.show_near(w.roles_button) if hasattr(w.duties, "show_near") else w.duties.prepare()
                    w.duties.adjustSize()
                    words = self.words(w.duties)
                    self.assertIn(title, words)
                    self.assertFalse([x for x in words if "회의" in x or "Meeting" in x])
                    self.assertLessEqual(w.duties.width(), w.width())
                    for text in w.duties.findChildren(QLabel):
                        if text.isVisibleTo(w.duties) and not text.wordWrap():
                            self.assertGreaterEqual(text.width(), text.sizeHint().width(), text.text())
                    w.duties.hide()

    def test_the_modes_have_a_color_of_their_own_in_both_themes(self):
        w = self.launch(*PROVIDERS)
        picker, seen = w.composer.provider, set()
        for name in ("light", "dark"):
            w.save(lambda d: edit_preferences(d, theme=name))
            for choice in (AUTO, team.MEETING):
                picker.select_choice(choice)
                self.assertEqual(picker.color(), C.nexus_text)
            for who in PROVIDERS:
                model = next(picker.itemData(i, picker.MODEL) for i in range(picker.count())
                             if picker.itemData(i) == who and picker.itemData(i, picker.MODEL))
                picker.select_choice((who, model))
                self.assertEqual(picker.color(), getattr(C, who + "_text"))
                self.assertNotEqual(picker.color(), C.nexus_text)
            seen.add(C.nexus_text)
        self.assertEqual(len(seen), 2)

    def test_a_discussion_of_an_earlier_version_goes_by_the_names_of_today(self):
        old = {"proposal": "회의 · 독립 의견", "review": "회의 · 상호 검토", "response": "회의 · 재답변", "verify": "회의 · 결과 검증"}
        self.state(**{name: {"text": "It looks right.\nREPLY: none"} for name in PROVIDERS})
        with patch.dict(meeting.LABELS, old):  # this is how such a chat was saved
            w = self.launch(*PROVIDERS)
            w.composer.provider.select_choice(team.MEETING)
            self.send("Is it right?")
            self.idle()
            sid = w.active_id
            w.close()
            self.wait(lambda: w.bus.closed)
        w = self.launch()
        w.restore(sid)
        self.idle()
        for lang, names, none in (("ko", ("· 독립 의견", "· 상호 검토"), "추가 답변 요청 없음"),
                                  ("en", ("· Proposal", "· Cross-check"), "No further reply requested")):
            w.save(lambda d: edit_preferences(d, language=lang))
            with self.subTest(lang=lang):
                rows = w.thread_view.findChildren(HelperWork)
                self.assertEqual(len(rows), 6)
                titles = [row.who.text() if hasattr(row.who, "text") else " ".join(self.words(row.who)) for row in rows]
                for name in names:
                    self.assertEqual(sum(name in title for title in titles), 3, titles)
                self.assertFalse([title for title in titles if "회의" in title or "Assemble" in title])
                for row in rows:
                    if not row.head.opened:
                        row.head.head.click()
                said = [" ".join(reply.body.toPlainText() for reply in row.texts.values()) for row in rows]
                self.assertEqual(sum("REPLY: none" in text for text in said), 3)  # their opinions stay word for word
                self.assertEqual(sum("It looks right." in text for text in said), 6)

    def test_the_folder_menu_names_this_folder_and_no_earlier_ones(self):
        w = self.launch("codex")
        earlier = [self.tmp / name for name in ("alpha", "beta")]
        for folder in earlier:
            folder.mkdir()
        w.save(lambda d: edit_preferences(d, recent=[str(folder) for folder in earlier]))
        for lang, words in (("ko", ["다른 폴더 또는 Git 워크트리 선택…", "탐색기에서 열기"]),
                            ("en", ["Choose another folder or Git worktree…", "Show in File Explorer"])):
            w.save(lambda d: edit_preferences(d, language=lang))
            seen = []
            with intercept(QMenu, lambda menu, pos: seen.append([a.text() for a in menu.actions()]), "workspace"):
                self.mouse(w.project)
            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0], [str(self.project), "", *words])
        self.assertEqual(preferences(w.cfg)["recent"], [str(folder) for folder in earlier])  # the first screen still offers them
