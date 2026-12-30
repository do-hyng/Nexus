"""Accessible recent conversations list with per-row and keyboard actions."""
from __future__ import annotations

import datetime as dt
from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QAbstractItemView, QGridLayout, QMenu, QWidget

from nexus_desktop.locales.interface import bind, count_ui, language, ui
from nexus_terminal.sessions import NAMES
from .theme import C
from .visuals import Elided, KeyboardFocus, SubMenu, button, frame, icon, label, pic, popup, row, symbol_icon

USER = Qt.ItemDataRole.UserRole


class Entry(QWidget):
    """A status dot rests at the right edge. The row menu takes its place under the pointer or the keyboard."""
    SLOT = 26

    def __init__(self, margin, spacing, reserve=False):
        super().__init__()
        self.line = row(self, margin, spacing)
        self.reserve = reserve  # a group keeps the space, so that its count never moves
        self.dot = self.more = None
        self.inside = self.held = False
        self.slot = QWidget()
        self.cell = QGridLayout(self.slot)
        self.cell.setContentsMargins(0, 0, 0, 0)

    def finish(self, more=None, dot=None):
        self.dot, self.more = dot, more
        for part in filter(None, (dot, more)):
            self.cell.addWidget(part, 0, 0, Qt.AlignmentFlag.AlignCenter)
        if more:
            more.installEventFilter(self)
        self.line.addWidget(self.slot)
        self.reveal()

    def reveal(self):
        show = bool(self.more and (self.inside or self.held or self.more.hasFocus()))
        if self.more:
            self.more.setIcon(symbol_icon(self.more) if show else QIcon())
        if self.dot:
            self.dot.setVisible(not show)
        # Without a dot the title has the whole line. The button stays within reach of the Tab key.
        self.slot.setFixedSize(self.SLOT if show or self.dot or self.reserve else 0, self.SLOT)

    def hold(self, on):
        """The menu of this row is open."""
        self.held = on
        self.reveal()

    def enterEvent(self, event):
        self.inside = True
        self.reveal()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.inside = False
        self.reveal()
        super().leaveEvent(event)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.reveal()
        return False


class RecentList(KeyboardFocus, QListWidget):
    action = Signal(str, str, object)

    def __init__(self):
        super().__init__()
        self.setObjectName("recents")
        bind(self, "accessibleName", ui("저장된 대화와 그룹"))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.itemClicked.connect(self.choose)
        self.itemActivated.connect(self.choose)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context_at)
        self.setMouseTracking(True)
        self.records, self.groups = {}, {}
        self.show_rows = {}
        self.drawn = self.menu_key = None

    def repaint_rows(self, entries, groups, query, active):
        # A running chat asks for this often. A title that slides by must not start over each time.
        drawn = repr((language(), C.dark, query, groups, [{**r, "updated": 0} for r in entries]))
        if drawn == self.drawn:
            self.setCurrentItem(self.show_rows.get(active))
            return
        self.drawn = drawn
        previous = self.verticalScrollBar().value()
        self.clear()
        self.show_rows = {}
        self.records = {r["id"]:r for r in entries}
        self.groups = groups
        query = query.strip().casefold()
        rows = [r for r in entries if query in r["title"].casefold()
                or query in groups.get(r["group"], {}).get("title", "").casefold()]
        pinned = sorted((r for r in rows if r["pinned"]), key=lambda r: -r["pinned"])
        if pinned:
            self.caption(ui("고정된 대화"))
            for r in pinned:
                self.chat(r, active)
        for gid, g in sorted(groups.items(), key=lambda x: -x[1].get("pinned", 0)):
            members = [r for r in rows if r["group"] == gid]
            if query and not members and query not in g["title"].casefold():
                continue
            folded = not query and g.get("collapsed")
            remaining = [r for r in members if not r["pinned"]]
            self.folder(gid, g, len(members), folded)
            if not folded:
                for r in remaining:
                    self.chat(r, active, nested=True)
                if not remaining and not query:
                    self.caption(ui("모두 상단에 고정됨") if members else ui("편집에서 대화를 추가하세요"))
        others = [r for r in rows if not r["group"] and not r["pinned"]]
        if (groups or pinned) and others:
            self.caption(ui("그룹 없음") if groups else ui("최근 순"))
        for r in others:
            self.chat(r, active)
        self.verticalScrollBar().setValue(previous)

    def _add(self, widget, height, key, accessible):
        item = QListWidgetItem()
        item.setSizeHint(QSize(170, height))
        item.setData(USER, key)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
        if key is None:
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.addItem(item)
        self.setItemWidget(item, widget)
        if key:
            self.show_rows[key] = item
        return item

    def caption(self, text):
        wrap = QWidget()
        row(wrap, (9, 6, 2, 0)).addWidget(label(text, "navMuted"))
        self._add(wrap, 28, None, text)

    def _actions(self, key, title):
        more = button("", "navIcon", "more", title + ui(" 메뉴"), 16)
        more.setFixedSize(Entry.SLOT, Entry.SLOT)
        more.clicked.connect(lambda: self.menu(key, more.mapToGlobal(more.rect().bottomLeft())))
        more.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        return more

    def folder(self, gid, group, count, folded):
        entry = Entry((8, 2, 3, 2), 7, reserve=True)
        h, title = entry.line, group["title"]
        h.addWidget(pic("folder", 15))
        h.addWidget(Elided(title, "groupTitle", entry), 1)
        if group.get("pinned"):
            h.addWidget(pic("pin", 12, "muted"))
        h.addWidget(label(str(count), "navMuted"))
        h.addWidget(pic("right" if folded else "down", 12, "muted"))
        entry.finish(self._actions(gid, title))
        state = ui(", 접힘") if folded else ui(", 펼쳐짐")
        chats = count_ui(count, "대화 1개", "대화 {num}개")
        self._add(entry, 34, gid, ui("{title} 그룹, {count}{state}", title=title, count=chats, state=state))

    def chat(self, record, active, nested=False):
        sid, title = record["id"], record["title"]
        try:
            saved = dt.datetime.fromtimestamp(record["updated"]).strftime("%Y-%m-%d  %H:%M") if record["updated"] else ""
        except (ValueError, OverflowError, OSError):
            saved = ""
        status = record.get("status") or ui(NAMES.get(record["state"], "저장된 세션 상태를 읽을 수 없습니다."))
        entry = Entry((30 if nested else 9, 2, 3, 2), 6)
        entry.line.addWidget(Elided(title, "navText", entry), 1)
        dot = None
        running = record["state"] == "running"
        waiting = record["state"] == "waiting" and record.get("live_wait", False)
        if running or waiting or (record["state"] in ("done", "issues") and record.get("unread")):
            if not running and not waiting:
                status = ui("읽지 않은 답변")
            dot = frame("waitingDot" if waiting else "runningDot" if running else "unreadDot")
            dot.setFixedSize(8, 8)
            dot.setAccessibleName(status)
        # A draft or a running task that has no ID yet has nothing to choose from.
        entry.finish(None if record.get("temporary") else self._actions(sid, title), dot)
        if self.menu_key == sid:
            entry.hold(True)
        item = self._add(entry, 34, sid, f"{title}, {status}, {saved}")
        if sid == active:
            self.setCurrentItem(item)

    def choose(self, item):
        key = item.data(USER)
        if key in self.groups:
            self.action.emit("fold", key, None)
        elif key in self.records:
            self.action.emit("open", key, None)

    def context_at(self, pos):
        item = self.itemAt(pos)
        if item and item.data(USER) and not self.records.get(item.data(USER), {}).get("temporary"):
            self.menu(item.data(USER), self.viewport().mapToGlobal(pos))

    def hold(self, key, on):
        self.menu_key = key if on else None
        entry = self.itemWidget(self.show_rows[key]) if key in self.show_rows else None
        if entry:
            entry.hold(on)

    def menu(self, key, pos):
        group = key in self.groups
        item = self.groups.get(key) if group else self.records.get(key)
        if not item or item.get("temporary"):
            return
        menu = popup(QMenu(self))
        choices = {}
        pinned = item.get("pinned")
        choices[menu.addAction(icon("unpin" if pinned else "pin"), ui("고정 해제") if pinned else ui("상단에 고정"))] = ("pin", None)
        if group:
            choices[menu.addAction(icon("edit"), ui("그룹 이름 및 대화 편집…"))] = ("edit_group", None)
            menu.addSeparator()
            choices[menu.addAction(icon("folder"), ui("그룹 해제…"))] = ("dissolve", None)
        else:
            choices[menu.addAction(icon("edit"), ui("이름 변경…"))] = ("rename", None)
            submenu = popup(SubMenu(ui("그룹으로 이동"), menu))
            submenu.setIcon(icon("folder"))
            menu.addMenu(submenu)
            choices[submenu.addAction(icon("folderAdd"), ui("새 그룹 만들기…"))] = ("new_group", None)
            if self.groups:
                submenu.addSeparator()
                for gid, entry in self.groups.items():
                    dest = submenu.addAction(entry["title"].replace("&", "&&"))
                    dest.setCheckable(True)
                    dest.setChecked(gid == item["group"])
                    choices[dest] = ("move", gid)
            if item["group"]:
                submenu.addSeparator()
                choices[submenu.addAction(ui("그룹에서 꺼내기"))] = ("move", None)
            menu.addSeparator()
            choices[menu.addAction(icon("trash", color="bad"), ui("대화 삭제…"))] = ("delete", None)
        self.hold(key, True)
        picked = menu.exec(pos)
        self.hold(key, False)
        command = choices.get(picked)
        menu.deleteLater()
        if command:
            self.action.emit(command[0], key, command[1])

    def keyPressEvent(self, e):
        item = self.currentItem()
        key = item.data(USER) if item else None
        if key and self.isEnabled() and not self.records.get(key, {}).get("temporary"):
            if e.key() == Qt.Key.Key_F2:
                self.action.emit("edit_group" if key in self.groups else "rename", key, None)
                return
            if e.key() == Qt.Key.Key_Delete and key in self.records:
                self.action.emit("delete", key, None)
                return
            if e.key() == Qt.Key.Key_P and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.action.emit("pin", key, None)
                return
        super().keyPressEvent(e)
