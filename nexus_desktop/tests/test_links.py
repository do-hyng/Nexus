"""Links in answers look like links, and a file link shows the file without opening it."""
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtCore import QPoint, Qt, QUrl
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from nexus_desktop import links
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.visuals import C
from nexus_desktop.widgets import TextView


class Links(DesktopFixture):
    def anchors(self, text, user=False):
        view, found = TextView(text, 15, user), []
        block = view.document().begin()
        while block.isValid():
            pieces = block.begin()
            while not pieces.atEnd():
                form = pieces.fragment().charFormat()
                if form.isAnchor():
                    self.assertEqual((form.foreground().color().name().upper(), form.fontUnderline(), form.fontWeight()),
                                     (C.link, False, 600))
                    found.append((pieces.fragment().text(), form.anchorHref()))
                pieces += 1
            block = block.next()
        return found

    def test_links_stand_out_and_plain_addresses_count(self):
        site = "http://localhost:5173"
        self.assertEqual(self.anchors(f"[사이트 바로가기]({site})"), [("사이트 바로가기", site)])
        self.assertEqual(self.anchors(f"주소는 {site}입니다. `http://127.0.0.1:80/a`."),
                         [(site, site), ("http://127.0.0.1:80/a", "http://127.0.0.1:80/a")])
        self.assertEqual(self.anchors("https://example.com/x."), [("https://example.com/x", "https://example.com/x")])
        self.assertEqual(self.anchors(f"```\n{site}\n```\n\nhttp:// `app.py`"), [])
        self.assertEqual(self.anchors(site, user=True), [])

    def test_plain_addresses_keep_path_and_query_parts_but_stop_before_particles(self):
        site = "https://example.org"
        for path, after in (("", "을 보세요"), ("/page", "를 참고"), ("/", " 입니다"),
                            ("/보고서.pdf", "를 참고"), ("/자료/올해-매출_서울?지역=강남", "."),
                            ("/中文/日本語", ".")):
            address = site + path
            self.assertEqual(self.anchors("🎉 " + address + after), [(address, address)])

    def test_numbers_in_korean_names_and_before_particles(self):
        report = "https://example.org/제2차보고서.pdf"
        query = "https://example.org/자료?q=제12차"
        pull, local = "https://example.org/pull/29", "http://localhost:3000"
        text = f"🎉 {report}를 참고하고 {query}, {pull}를 봐줘. {local}에서 확인해."
        self.assertEqual(self.anchors(text), [(url, url) for url in (report, query, pull, local)])

    def test_an_emoji_before_an_address_does_not_move_the_link(self):
        site = "http://localhost:5173/a"
        for text in (f"🎉🎉 여기 {site} 🎉", f"🎉 {site}.", f"🎉 <{site}>"):
            self.assertEqual(self.anchors(text), [(site, site)], text)
        for text, address in (("http://localhost:80/~ 입니다", "http://localhost:80/~"), ("http://localhost:80/b~!", "http://localhost:80/b")):
            self.assertEqual(self.anchors(text), [(address, address)])

    def test_a_file_link_shows_the_file_in_its_folder(self):
        w = self.launch("codex")
        folder = Path(w.session.cwd)
        (folder / "a b.html").write_text("x", encoding="utf-8")
        view = TextView("x", 15)
        view.setParent(w)
        full = (folder / "a b.html").as_posix()
        with patch.object(view, "offer") as shown, patch("nexus_desktop.widgets.QDesktopServices.openUrl") as opened:
            for href in ("a%20b.html", "a%20b.html#L3", links.place_removed("a%20b.html:12"), full, "/" + full, "file:///" + full):
                shown.reset_mock()
                view.follow(QUrl(href))
                shown.assert_called_once_with(folder / "a b.html")
            shown.reset_mock()
            for href in ("missing.html", "//server/share/a.html", "file://server/share/a.html", "javascript:1"):
                with patch.object(QApplication, "clipboard") as board:
                    view.follow(QUrl(href))
                board.return_value.setText.assert_called_once_with(QUrl(href).toDisplayString())
            shown.assert_not_called()
            opened.assert_not_called()

    def test_the_file_menu_never_offers_to_run_a_program(self):
        w = self.launch("codex")
        view = TextView("x", 15)
        view.setParent(w)
        for name, opens in (("a.pdf", True), ("a.HTML", True), ("a.exe", False), ("a.py", False), ("a.bat", False),
                            ("a.lnk", False), ("a.pdf.js", False), ("a", False)):
            path = Path(w.session.cwd) / name
            path.write_text("x", encoding="utf-8")
            menu = view.file_menu(path)
            names = [a.text() for a in menu.actions()]
            self.assertEqual(names, [*(["열기"] if opens else []), "폴더에서 보기", "경로 복사"], name)
            with (patch.object(links, "reveal") as shown, patch("nexus_desktop.widgets.QDesktopServices.openUrl") as opened,
                  patch.object(QApplication, "clipboard") as board):
                for action in menu.actions():
                    action.trigger()
                shown.assert_called_once_with(path)
                self.assertEqual(opened.call_count, int(opens))
            board.return_value.setText.assert_called_once_with(str(path))

    def test_only_the_link_below_the_pointer_is_underlined(self):
        view = TextView("앞 [일부 **굵게** 끝](https://a.example) 뒤 [둘](https://b.example)", 15)
        view.resize(600, 60)
        view.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        view.show()
        QTest.qWait(20)

        def point(position):
            cursor = QTextCursor(view.document())
            cursor.setPosition(position)
            return view.cursorRect(cursor).center() + QPoint(3, 0)

        text = view.toPlainText()
        view.light(point(text.index("굵")))
        chosen, = view.extraSelections()
        self.assertEqual(chosen.cursor.selectedText(), "일부 굵게 끝")
        view.light(point(text.index("둘")))
        chosen, = view.extraSelections()
        self.assertEqual(chosen.cursor.selectedText(), "둘")
        view.light(point(0))
        self.assertEqual(view.extraSelections(), [])

    def test_a_web_link_asks_first_unless_it_is_this_pc(self):
        view = TextView("x", 15)
        with patch("nexus_desktop.widgets.QDesktopServices.openUrl") as opened, \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as asked:
            for address in ("https://example.com/", "http://localhost.example.com/", "http://localhost@example.com/"):
                view.follow(QUrl(address))
            self.assertEqual(asked.call_count, 2)
            opened.assert_not_called()
            view.follow(QUrl("http://localhost:5173/"))
            self.assertEqual((opened.call_count, asked.call_count), (1, 2))
            asked.return_value = QMessageBox.StandardButton.Yes
            view.follow(QUrl("https://example.com/"))
            self.assertEqual(opened.call_count, 2)

    def test_explorer_only_selects_the_file(self):
        with patch.object(links.subprocess, "Popen") as run:
            links.reveal(Path("C:/a b/c.exe"))
        self.assertTrue(run.call_args.args[0].endswith('explorer.exe" /select,"C:\\a b\\c.exe"'))


if __name__ == "__main__":
    unittest.main()
