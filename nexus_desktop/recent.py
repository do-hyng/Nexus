"""Accessible recent conversations list with per-row and keyboard actions."""
from __future__ import annotations

import datetime as dt
from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QAbstractItemView, QMenu, QWidget

from nexus_desktop.locales.interface import bind, count_ui, ui
from nexus_terminal.sessions import NAMES
from .visuals import Elided, KeyboardFocus, SubMenu, button, frame, icon, label, pic, popup, row, symbol_icon

USER = Qt.ItemDataRole.UserRole


class Entry(QWidget):
    """The row menu appears on hover, selection or keyboard focus. Its space never moves."""
    def __init__(self, margin, spacing):
        super().__init__()
        self.line = row(self, margin, spacing)
        self.more = None
        self.selected = self.inside = False

    def attach(self, more):
        self.more = more
        more.installEventFilter(self)
        self.line.addWidget(more)
        self.reveal()

    def reveal(self):
        if self.more:
            show = self.selected or self.inside or self.more.hasFocus()
            self.more.setIcon(symbol_icon(self.more) if show else QIcon())

    def select(self, on):
        self.selected = on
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
    ACTION_SIZE = 26

    def __init__(self):
        super().__init__()
        self.setObjectName("recents")
        bind(self, "accessibleName", ui("저장된 대화와 그룹"))
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.itemClicked.connect(self.choose)
        self.itemActivated.connect(self.choose)
        self.currentItemChanged.connect(self.mark_current)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.context_at)
        self.setMouseTracking(True)
        self.records, self.groups = {}, {}
        self.show_rows = {}

    def repaint_rows(self, entries, groups, query, active):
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

    def _add(self, widget, height, key, accessible, tip):
        item = QListWidgetItem()
        item.setSizeHint(QSize(170, height))
        item.setData(USER, key)
        item.setData(Qt.ItemDataRole.AccessibleTextRole, accessible)
        item.setToolTip(tip)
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
        self._add(wrap, 28, None, text, "")

    def mark_current(self, item, previous):
        for each, on in ((previous, False), (item, True)):
            widget = self.itemWidget(each) if each else None
            if isinstance(widget, Entry):
                widget.select(on)

    def _actions(self, entry, key, title):
        more = button("", "navIcon", "more", title + ui(" 메뉴"), 16)
        more.setFixedSize(self.ACTION_SIZE, self.ACTION_SIZE)
        more.clicked.connect(lambda: self.menu(key, more.mapToGlobal(more.rect().bottomLeft())))
        more.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        entry.attach(more)

    def folder(self, gid, group, count, folded):
        entry = Entry((8, 2, 3, 2), 7)
        h, title = entry.line, group["title"]
        h.addWidget(pic("folder", 15))
        h.addWidget(Elided(title, "groupTitle"), 1)
        if group.get("pinned"):
            h.addWidget(pic("pin", 12, "muted"))
        h.addWidget(label(str(count), "navMuted"))
        h.addWidget(pic("right" if folded else "down", 12, "muted"))
        self._actions(entry, gid, title)
        state = ui(", 접힘") if folded else ui(", 펼쳐짐")
        chats = count_ui(count, "대화 1개", "대화 {num}개")
        self._add(entry, 34, gid, ui("{title} 그룹, {count}{state}", title=title, count=chats, state=state),
                  f"{title}\n{chats}")

    def chat(self, record, active, nested=False):
        sid, title = record["id"], record["title"]
        saved = dt.datetime.fromtimestamp(record["updated"]).strftime("%Y-%m-%d  %H:%M")
        status = record.get("status") or ui(NAMES[record["state"]])
        entry = Entry((30 if nested else 9, 2, 3, 2), 6)
        entry.line.addWidget(Elided(title, "navText"), 1)
        running = record["state"] == "running"
        waiting = record["state"] == "waiting" and record.get("live_wait", False)
        if running or waiting or (record["state"] in ("done", "issues") and record.get("unread")):
            if not running and not waiting:
                status = ui("읽지 않은 답변")
            dot = frame("waitingDot" if waiting else "runningDot" if running else "unreadDot")
            dot.setFixedSize(8, 8)
            dot.setAccessibleName(status)
            entry.line.addWidget(dot, 0, Qt.AlignmentFlag.AlignVCenter)
        if record.get("temporary"):
            # Keep the dot aligned while a draft or a running task gets its ID.
            entry.line.addSpacing(self.ACTION_SIZE + entry.line.spacing())
        else:
            self._actions(entry, sid, title)
        details = f"{saved}   {status}"
        if record["pinned"] and record["group"]:
            details += ui("\n그룹  ") + self.groups[record["group"]]["title"]
        item = self._add(entry, 34, sid, f"{title}, {status}, {saved}", title + "\n" + details)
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
        picked = menu.exec(pos)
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
