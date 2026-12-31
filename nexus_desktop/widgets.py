"""Native workspace widgets for the start screen and conversation."""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetricsF, QTextBlockFormat, QTextCharFormat, QTextCursor,
                           QTextDocument, QTextFormat, QTextFrameFormat, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect, QGridLayout, QLineEdit, QMenu,
                               QPlainTextEdit, QSizePolicy, QTextBrowser, QTextEdit, QMessageBox, QProgressBar)
from nexus_desktop.locales.interface import bind, duration, joined, ui
from nexus_terminal import providers
from .engine import effort_label, effort_routes, main_choice, model_options, model_title, model_used, strings
from . import links, modes
from .commands import CommandMenu, permission_description
from .details import Details
from nexus_terminal.providers import LABELS
from nexus_terminal.config import PROVIDERS
from nexus_terminal.textutil import trim_message
from .visuals import (C, Combo, Elided, Page, SubMenu, box, button, frame, icon, label, line, popup, restyle,
                      row, scroll, service_label, set_role, symbol_icon, wipe)


def typing_in(field):
    return (isinstance(field, (QLineEdit, QPlainTextEdit, QTextEdit))
            and field.isVisible() and field.isEnabled() and not field.isReadOnly())


class Editor(QPlainTextEdit):
    height_limit = 180
    reading = None
    content_changed = Signal()  # Includes uncommitted input, unlike textChanged.
    submitted = Signal()
    hurried = Signal()
    recalled = Signal()
    focused = Signal(bool)
    layout_changed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("input")
        self.setTabChangesFocus(True)
        self.setAcceptDrops(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        bind(self, "accessibleName", ui("작업 요청 입력"))
        self.key = "enter"
        self.holding = False  # a message waits for its turn, and Up brings it back
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(3)
        self.document().documentLayout().documentSizeChanged.connect(self.layout_changed)
        self.setViewportMargins(3, 0, 3, 0)
        self.composing = False
        self.textChanged.connect(self.content_changed)
        self.adapt()

    @staticmethod
    def words(doc):
        # Qt's plain text conversion changes nonbreaking spaces in file names into ordinary spaces.
        return doc.toRawText().replace("\u2028", "\n").replace("\u2029", "\n")

    def toPlainText(self):
        return self.words(self.document())

    @property
    def has_text(self):
        return self.composing or bool(self.toPlainText().strip())

    @property
    def empty(self):
        return not self.composing and self.document().isEmpty()

    def committed(self):
        if self.composing:
            QApplication.inputMethod().reset()  # Windows commits the pending syllable here.
        return self.toPlainText()

    def take(self):
        text = self.committed()
        self.clear()
        return text

    def append_reply(self, text, follow):
        if not text:
            return
        anchor, position = self.textCursor().anchor(), self.textCursor().position()
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(("" if self.empty else "\n\n") + text)
        if not follow:
            cursor.setPosition(anchor)
            cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)

    def give_back(self, text):
        if not text:
            return
        doc = self.document()
        if self.empty:
            doc.setPlainText(text)  # Undo should only remove what the user types next.
            self.moveCursor(QTextCursor.MoveOperation.End)
            return
        QTextCursor(doc).insertText(text + "\n\n")
        # Qt moves the caret but leaves the uncommitted syllable on the first line.
        first = doc.firstBlock().layout()
        if preedit := first.preeditAreaText():
            current = self.textCursor().block().layout()
            current.setPreeditArea(first.preeditAreaPosition(), preedit)
            current.setFormats(first.formats())
            first.setPreeditArea(-1, "")
            first.clearFormats()
        self.ensureCursorVisible()

    def complete_command(self, name):
        self.selectAll()
        self.insertPlainText(name)

    def attach(self, text):
        self.appendPlainText(text)
        self.moveCursor(QTextCursor.MoveOperation.End)
        self.setFocus()

    def adapt(self):
        # Use Qt's shaped lines. Hangul, Latin and emoji can have different heights.
        # The last block already includes the bottom document margin.
        doc = self.document()
        height = doc.documentMargin() + 1
        block = doc.firstBlock()
        while block.isValid() and height < self.height_limit:
            height += self.blockBoundingRect(block).height()
            block = block.next()
        policy = (Qt.ScrollBarPolicy.ScrollBarAsNeeded if height >= self.height_limit
                  else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if self.verticalScrollBarPolicy() != policy:
            self.setVerticalScrollBarPolicy(policy)
        wanted = min(self.height_limit, math.ceil(height))
        if wanted != self.height() or self.minimumHeight() != wanted:
            self.setFixedHeight(wanted)

    def resizeEvent(self, event):
        old, new = event.oldSize(), event.size()
        # A narrower viewport can also push the caret down by wrapping a line.
        keep_caret = ((new.width() < old.width() or new.height() < old.height())
                      and QRect(QPoint(), old).contains(self.cursorRect()))
        super().resizeEvent(event)
        if keep_caret and self.cursorRect().bottom() >= new.height():
            self.ensureCursorVisible()
        if new.width() != old.width():
            self.layout_changed.emit()

    def changeEvent(self, event):
        # Applying a theme can change fonts several times. Wait for the final
        # wrap before restoring the line within the top paragraph.
        if event.type() == QEvent.Type.FontChange and self.reading is None and self.verticalScrollBar().value():
            top = self.firstVisibleBlock()
            self.reading = (top, self.verticalScrollBar().value() - top.firstLineNumber())
            QTimer.singleShot(0, self, self.restore_line)
        super().changeEvent(event)

    def restore_line(self):
        block, line = self.reading
        self.reading = None
        if not block.isValid():
            return
        self.blockBoundingRect(block)
        self.verticalScrollBar().setValue(block.firstLineNumber() + min(line, block.lineCount() - 1))

    def inputMethodEvent(self, event):
        before = self.composing
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        if before != self.composing:
            self.content_changed.emit()
        self.layout_changed.emit()

    def keyPressEvent(self, e):
        if not self.composing and e.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if not e.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier):
                if self.key == "enter" or ctrl:
                    if not e.isAutoRepeat():
                        now = ctrl and (self.key == "enter" or not self.has_text)
                        (self.hurried if now else self.submitted).emit()
                    e.accept()
                    return
        if self.holding and e.key() == Qt.Key.Key_Up and self.empty:
            self.recalled.emit()
            e.accept()
            return
        super().keyPressEvent(e)

    def focusInEvent(self, e):
        super().focusInEvent(e)
        self.focused.emit(True)

    def focusOutEvent(self, e):
        super().focusOutEvent(e)
        self.focused.emit(False)


class ChatModel(Combo):
    """Use Nexus with the configured team or run a specific model directly."""

    opening = Signal()
    refreshed = Signal()
    MODEL = Qt.ItemDataRole.UserRole + 1
    UNAVAILABLE = Qt.ItemDataRole.UserRole + 2

    def __init__(self):
        super().__init__([], None, True)
        self.menu = None
        self.main = None
        self.currentIndexChanged.connect(self.describe)

    def choice(self):
        return (self.currentData(), self.currentData(self.MODEL))

    def service(self):
        return self.currentData() or self.main

    def describe(self):
        self.fit_label(242)

    def initStyleOption(self, option):
        super().initStyleOption(option)
        if (self.currentData(self.MODEL) and not self.currentData(self.UNAVAILABLE)
                and self.fontMetrics().horizontalAdvance(self.currentText()) > self.width() - self.RESERVED):
            # Keep the service at the start and the version at the end. The
            # list always shows the full qualified model name.
            option.currentText = self.fontMetrics().elidedText(
                self.currentText(), Qt.TextElideMode.ElideMiddle, max(0, self.width() - 40))

    def populate(self, cfg, catalogs, selected=None):
        t = strings(cfg)
        self.setAccessibleName(t("model"))
        wanted = selected if selected is not None else self.choice()
        self.main = main = main_choice(cfg)[0]
        items = [(None, None, f"Nexus · {LABELS[main]}" if main else "Nexus")]
        for provider in PROVIDERS:
            settings = cfg["providers"][provider]
            if not settings["enabled"]:
                continue
            if wanted == (provider, None):
                # Chats from before 0.2.0 can hold a service without a model. Keep it, but don't offer it.
                items.append((provider, None, f"Nexus · {LABELS[provider]}"))
            models = providers.permitted_models(provider, catalogs.get(provider, []), settings.get("allowed_models"))
            for key in model_options(provider, models):
                items.append((provider, key, model_title(provider, models, key)))
        index = next((n for n, row in enumerate(items) if row[:2] == wanted), None)
        unavailable = index is None and wanted[0] in PROVIDERS
        if unavailable:
            index = len(items)
            title = t("unavailable") + " · " + LABELS[wanted[0]]
            items.append((*wanted, title + (" · " + wanted[1] if wanted[1] else "")))
        self.blockSignals(True)
        self.clear()
        for n, (provider, model, title) in enumerate(items):
            self.addItem(title, provider)
            self.setItemData(n, model, self.MODEL)
        self.setCurrentIndex(index or 0)
        if unavailable:
            self.setItemData(index, True, self.UNAVAILABLE)
        self.blockSignals(False)
        self.describe()
        self.refreshed.emit()
        if self.menu is not None:
            self.update_menu()

    def select_choice(self, choice):
        # A refresh can change row indices or revoke a model while its menu is open.
        if not self.isEnabled():
            return
        for i in range(self.count()):
            if (self.itemData(i), self.itemData(i, self.MODEL)) == choice and not self.itemData(i, self.UNAVAILABLE):
                self.setCurrentIndex(i)
                self.activated.emit(i)
                return

    def option(self, menu, text, choice):
        action = menu.addAction(text.replace("&", "&&"))
        action.setData(choice)
        action.setCheckable(True)
        action.setChecked(self.choice() == choice)
        action.triggered.connect(lambda _checked=False: self.select_choice(choice))

    def update_menu(self):
        """Populate submenus from the same filtered catalog used for execution."""
        nexus, *groups = self.menu.actions()
        nexus.setChecked(self.choice() == (None, None))
        for service, parent in zip(PROVIDERS, groups):
            sub = parent.menu()
            choices = {}
            for i in range(self.count()):
                if self.itemData(i) != service or self.itemData(i, self.UNAVAILABLE):
                    continue
                model = self.itemData(i, self.MODEL)
                if model:
                    choices[service, model] = self.itemText(i).partition(" · ")[2] or model
            parent.setEnabled(bool(choices))
            parent.setChecked(self.currentData() == service)
            # An in-flight lookup may finish during a hover. Keep old rows in
            # place under the pointer and append newly discovered models.
            for action in sub.actions():
                key = tuple(action.data())
                text = choices.pop(key, None)
                action.setEnabled(text is not None)
                action.setChecked(key == self.choice())
                if text:
                    action.setText(text.replace("&", "&&"))
            for key, text in choices.items():
                self.option(sub, text, key)

    def showPopup(self):
        if self.menu is not None or not self.isEnabled():
            return
        self.opening.emit()
        self.menu = menu = popup(QMenu(self))
        menu.setObjectName("modelPicker")
        menu.setMinimumWidth(179)
        self.option(menu, "Nexus", (None, None))
        for service in PROVIDERS:
            sub = popup(SubMenu(LABELS[service], menu))
            sub.setObjectName("modelPicker")
            sub.setMinimumWidth(205)
            menu.addMenu(sub).setCheckable(True)
        self.update_menu()
        menu.aboutToHide.connect(self.menu_closed)
        origin = self.mapToGlobal(QPoint())
        size = menu.sizeHint()
        y = origin.y() + self.height() + 4
        if y + size.height() > self.screen().availableGeometry().bottom():
            y = origin.y() - size.height() - 4
        menu.popup(QPoint(origin.x() + self.width() - size.width(), y))

    def menu_closed(self):
        menu, self.menu = self.menu, None
        super().hidePopup()
        if menu is not None:
            menu.deleteLater()

    def hidePopup(self):
        if self.menu is not None:
            self.menu.close()
        else:
            super().hidePopup()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Space,
                           Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4):
            self.showPopup()
            if self.menu is not None:
                actions = self.menu.actions()
                self.menu.setActiveAction(next((a for a in actions if a.isChecked() and a.isEnabled()), actions[0]))
            event.accept()
            return
        super().keyPressEvent(event)


class ChatEffort(Combo):
    """Reasoning effort for this conversation. Automatic follows Nexus settings."""

    opening = Signal()

    def __init__(self):
        super().__init__([(None, strings({})("autoEffortLabel"))], None, True)
        # Keep short effort names legible. Long model names already elide in the middle.
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.t = strings({})
        self.routes = {}
        self.currentIndexChanged.connect(self.describe)
        self.describe()

    def populate(self, cfg, catalogs, choice, *, switched=False, restore=None):
        self.t = strings(cfg)
        self.setAccessibleName(self.t("effort"))
        self.routes = effort_routes(cfg, catalogs, main_choice(cfg, choice))
        selected = restore or self.currentData()
        rows = [(None, self.t("autoEffortLabel")), *((key, effort_label(key)) for key in self.routes)]
        if selected and selected not in self.routes:
            # Changing to another model clears incompatible settings. A background
            # refresh or restore must never silently change an explicit selection.
            if switched:
                selected = None
            else:
                rows.append((selected, effort_label(selected) + " · " + self.t("unavailable")))
        if rows != [(self.itemData(i), self.itemText(i)) for i in range(self.count())]:
            self.hidePopup()
            self.set_items(rows, selected)
            if selected and selected not in self.routes:
                self.model().item(self.currentIndex()).setEnabled(False)
        else:
            self.pick(selected)
        self.describe()

    def describe(self):
        selected = self.currentData()
        tip = self.t("autoEffort") if self.routes else self.t("noEffort")
        if selected:
            names = ", ".join(LABELS[k] for k in self.routes.get(selected, ()))
            tip = self.t("effort") + " · " + self.currentText() + "\n" + names if names else self.t("selectEffort")
        self.setAccessibleDescription(tip)
        self.fit_label(152)

    def showPopup(self):
        self.opening.emit()
        super().showPopup()


class ChatPermissions(Combo):
    """The compact selector and slash menu operate on the same live session."""

    def __init__(self):
        super().__init__([], None, True)

    def display_text(self):
        mode = self.currentData()
        if mode is None:
            return ""
        return ui("권한 · {mode}", mode=ui(modes.ACCESS_NAMES[mode]))

    def initStyleOption(self, option):
        super().initStyleOption(option)
        option.currentText = self.display_text()

    def populate(self, mode, default):
        rows = [(key, ui("{mode} · 기본값", mode=ui(name)) if key == default else ui(name))
                for key, name in modes.ACCESS_NAMES.items()]
        self.set_items(rows, mode)
        self.setAccessibleName(ui("세션 권한"))
        self.setAccessibleDescription(permission_description(mode))
        if self.property("fullAccess") != (mode == "full"):
            self.setProperty("fullAccess", mode == "full")
            restyle(self)
        self.ensurePolished()
        self.setFixedWidth(self.sizeHint().width())

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Space,
                           Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4):
            if not event.isAutoRepeat():
                self.showPopup()
            event.accept()
            return
        super().keyPressEvent(event)


class Composer(QFrame):
    submitted = Signal()
    stopped = Signal()
    choose = Signal()
    service_change = Signal()

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = box(self, spacing=4)
        self.surface = frame("composer")
        layout.addWidget(self.surface)
        self.grid = QGridLayout(self.surface)
        self.grid.setContentsMargins(6, 6, 6, 6)
        self.grid.setSpacing(4)
        self.grid.setColumnStretch(1, 1)
        self.expanded = False
        self.add = button("", "attach", "plus", ui("프로젝트 파일 경로 첨부"), 20, "text")
        self.add.setFixedSize(36, 36)
        self.add.clicked.connect(self.choose)
        self.grid.addWidget(self.add, 1, 0)
        self.editor = Editor()
        self.commands = CommandMenu(self.editor)
        layout.insertWidget(0, self.commands)
        self.surface.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.surface.setFocusProxy(self.editor)
        self.editor.submitted.connect(self.submitted)
        self.editor.focused.connect(self.highlight)
        self.editor.setPlaceholderText(ui("원하는 작업을 입력하세요"))
        self.grid.addWidget(self.editor, 1, 1)
        self.send = button("", "send", "arrow", ui("요청 보내기"), 19)
        self.send.setFixedSize(36, 36)
        self.send.setFocusPolicy(Qt.FocusPolicy.TabFocus)  # Mouse clicks leave the caret in the editor.
        self._send_held = False
        self.send.installEventFilter(self)
        self.send.clicked.connect(self.activate_action)
        self.grid.addWidget(self.send, 1, 2)
        shadow = QGraphicsDropShadowEffect(self.surface)
        shadow.setBlurRadius(18)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 18))
        self.surface.setGraphicsEffect(shadow)

        self.controls = frame("composerControls")
        layout.addWidget(self.controls)
        tools = row(self.controls, (5, 0, 5, 0), 4)
        tools.addStretch()
        self.provider = ChatModel()
        self.provider.activated.connect(self.service_change)
        tools.addWidget(self.provider)
        self.effort = ChatEffort()
        tools.addWidget(self.effort)
        self.access = ChatPermissions()
        tools.addWidget(self.access)

        # Reflow after Qt lays out wrapping and IME preedit text, without changing focus.
        self.reflow = QTimer(self)
        self.reflow.setSingleShot(True)
        self.reflow.timeout.connect(self.fit_editor)
        self.editor.textChanged.connect(self.schedule_reflow)
        self.editor.layout_changed.connect(self.schedule_reflow)

    def schedule_reflow(self):
        self.reflow.start()

    def fit_editor(self):
        self.editor.adapt()
        doc = self.editor.document()
        paragraph = doc.firstBlock().layout()
        expanded = doc.blockCount() > 1 or paragraph.lineCount() > 1
        if not expanded and self.expanded and paragraph.lineCount():
            # A wrapped line may fit once the buttons move down. Only collapse when
            # the same text would also fit between them, or it would keep oscillating.
            space = self.editor.viewport().width() - 2 * doc.documentMargin() - 2
            for control in (self.add, self.send):
                if not control.isHidden():
                    space -= control.width() + self.grid.horizontalSpacing()
            expanded = paragraph.lineAt(0).horizontalAdvance() > space
        if expanded == self.expanded:
            return
        self.expanded = expanded
        self.grid.removeWidget(self.editor)
        if expanded:
            self.grid.addWidget(self.editor, 0, 0, 1, 3)
        else:
            self.grid.addWidget(self.editor, 1, 1)
        self.surface.setProperty("expanded", expanded)
        restyle(self.surface)

    def highlight(self, focused):
        self.surface.setProperty("active", focused)
        restyle(self.surface)

    def eventFilter(self, watched, event):
        if watched is self.send:
            kind = event.type()
            if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease):
                if event.button() == Qt.MouseButton.LeftButton:
                    self._send_held = kind == QEvent.Type.MouseButtonPress and self.send.isEnabled()
            elif kind == QEvent.Type.MouseMove and not self._send_held and event.buttons() & Qt.MouseButton.LeftButton:
                # Qt re-arms a held button on movement, even after setDown(False).
                return True
        return super().eventFilter(watched, event)

    def activate_action(self):
        self.editor.setFocus()
        # Enter in the editor always submits. Only an explicit Stop click cancels.
        if self.send.property("symbol") == "stop":
            self.stopped.emit()
        else:
            self.submitted.emit()

    def enable_run(self, routing):
        self.schedule_reflow()
        state = routing.phase
        self.editor.setPlaceholderText(ui("작업 중 반영할 내용을 입력하세요") if state == "running" else ui("원하는 작업을 입력하세요"))
        stop = routing.button() == "stop"
        symbol = "stop" if stop else "arrow"
        changed = self.send.property("symbol") != symbol
        if changed or not routing.button_enabled:
            self._send_held = False
            self.send.setDown(False)
        if changed:
            self.send.setProperty("symbol", symbol)
            self.send.setIcon(symbol_icon(self.send))
        self.send.setEnabled(routing.button_enabled)
        if stop:
            tip = ui("작업 중단 및 기록 저장 중") if state == "stopping" else ui("현재 작업 중단")
        else:
            tip = ui("요청 보내기 · 현재 권한으로 바로 실행")
        bind(self.send, "accessibleName", tip)


CODE_FONTS = ["Cascadia Mono", "Consolas", "Noto Sans KR", "Malgun Gothic"]


def markdown(document, text):
    """Show images as links. Qt drops the outer link and images with empty alt text."""
    empty = "\u2060"
    while empty in text:
        empty *= 2
    flags = QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML
    if "![" not in text:
        document.setMarkdown(text, flags)
        return
    # A temporary character just before each image keeps its enclosing link, if any.
    marked = re.sub(r"(\\.)|!\[", lambda m: m[1] or empty + "![", text.replace("![]", f"![{empty}]"))
    document.setMarkdown(marked, flags)
    cursor = document.find(empty)
    while not cursor.isNull():
        href = cursor.charFormat().anchorHref()
        cursor.removeSelectedText()  # also restore literal examples
        if cursor.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor):
            image = cursor.charFormat().toImageFormat()
            if image.isValid():
                label = image.stringProperty(QTextFormat.Property.ImageAltText)
                if label == empty or not label.strip():
                    label = QUrl(image.name().replace("\\", "/")).fileName() or image.name()
                ink = QTextCharFormat()
                ink.setAnchor(True)
                ink.setAnchorHref(href or image.name())
                cursor.insertText(label, ink)
        cursor = document.find(empty, cursor)


def typeset(document, spacing, web=True):
    """Open the Hangul line spacing and set links, code and tables apart. Copy still uses the original text."""
    cursor = QTextCursor(document)
    cursor.beginEditBlock()
    document.setIndentWidth(24)
    listings, tables = [], {}
    block = document.begin()
    while block.isValid():
        style = block.blockFormat()
        code = (style.hasProperty(QTextFormat.Property.BlockCodeFence)
                or style.hasProperty(QTextFormat.Property.BlockCodeLanguage))
        cursor.setPosition(block.position())
        table = cursor.currentTable()
        if table and not block.text() and block.next().isValid() and block.next().position() <= table.cellAt(
                cursor).lastPosition():
            # Qt adds an empty line to the first heading of a table that follows a code block.
            cursor.deleteChar()
            block = document.findBlock(cursor.position())
        change = QTextBlockFormat()
        if code or table:
            change.setLineHeight(100, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            change.setTopMargin(0)
            change.setBottomMargin(0)
        else:
            change.setLineHeight(spacing, QTextBlockFormat.LineHeightTypes.ProportionalHeight.value)
            if block.textList():
                change.setBottomMargin(3)
        cursor.mergeBlockFormat(change)
        spans = [(block.position(), block.length() - 1)] if code else []
        targets, tails = [], []
        if table and table.cellAt(block.position()).row() == 0:
            heading = QTextCharFormat()
            heading.setFontWeight(QFont.Weight.DemiBold)
            cursor.setPosition(block.position() + block.length() - 1, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(heading)
        if code:
            if listings and listings[-1][1] == block.position() - 1:
                listings[-1][1] = block.position() + block.length() - 1
            else:
                listings.append([block.position(), block.position() + block.length() - 1])
        else:
            pieces = block.begin()
            while not pieces.atEnd():
                part = pieces.fragment()
                if part.isValid() and part.charFormat().fontFixedPitch():
                    spans.append((part.position(), part.length()))
                if part.isValid() and part.charFormat().isAnchor():
                    href, size = part.charFormat().anchorHref(), part.length()
                    if part.text() == href:  # Markdown takes the full stop after an address along
                        href = links.trimmed(href)
                        tails.append((part.position() + links.width(href), size - links.width(href)))
                        size = links.width(href)
                    targets.append((part.position(), size, links.place_removed(href)))
                pieces += 1
            if web:
                known = [(start, start + size) for start, size, _ in targets]
                for start, end, address in links.addresses(block.text()):
                    first, last = block.position() + start, block.position() + end
                    if not any(first < stop and last > begin for begin, stop in known):
                        targets.append((first, last - first, address))
        for start, size in spans:
            ink = QTextCharFormat()
            ink.setFontFamilies(CODE_FONTS)
            if not code:
                ink.setBackground(QColor(C.alt))
            cursor.setPosition(start)
            cursor.setPosition(start + size, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(ink)
        for start, size in filter(lambda tail: tail[1], tails):
            ink = QTextCharFormat()
            ink.setAnchor(False)
            ink.setAnchorHref("")
            ink.setForeground(QColor(C.text))
            cursor.setPosition(start)
            cursor.setPosition(start + size, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(ink)
        for start, size, address in targets:
            ink = QTextCharFormat()
            ink.setForeground(QColor(C.link))
            ink.setFontUnderline(False)
            ink.setFontWeight(QFont.Weight.DemiBold)
            ink.setAnchor(True)
            ink.setAnchorHref(address)
            cursor.setPosition(start)
            cursor.setPosition(start + size, QTextCursor.MoveMode.KeepAnchor)
            cursor.mergeCharFormat(ink)
        if table:
            tables[table.firstPosition()] = table
        block = block.next()
    for table in tables.values():
        grid = table.format()
        grid.setBorder(1)
        grid.setBorderCollapse(True)
        grid.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        grid.setBorderBrush(QColor(C.edge))
        grid.setCellPadding(7)
        grid.setCellSpacing(0)
        grid.setTopMargin(8)
        grid.setBottomMargin(12)
        table.setFormat(grid)
    for start, end in reversed(listings):  # Later frames must not move earlier positions.
        panel = QTextFrameFormat()
        panel.setBackground(QColor(C.alt))
        panel.setPadding(12)
        panel.setTopMargin(8)
        panel.setBottomMargin(12)
        panel.setBorder(0)
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertFrame(panel)
    cursor.endEditBlock()


class TextView(QTextBrowser):
    """Permit formatted local text, never remote images or automatic URL navigation."""
    resized = Signal()
    LIMIT = 1800  # A taller answer scrolls by itself.

    def __init__(self, text, size, user=False):
        super().__init__()
        self.user = user
        self.raw = text
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(1)
        self.verticalScrollBar().rangeChanged.connect(self._limit_scroll)
        bind(self, "accessibleName", ui("보낸 요청") if user else ui("답변 본문"))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.anchorClicked.connect(self.follow)
        self.lit, self.released = None, False
        self.update_text(size)
        self.document().documentLayout().documentSizeChanged.connect(self.height_for_text)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        self.light(event.position().toPoint())

    def mouseReleaseEvent(self, event):
        self.released = True
        super().mouseReleaseEvent(event)
        self.released = False

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self.light(None)

    def light(self, point):
        """Underline the link below the pointer. A selection on top leaves the document as it is."""
        href = self.anchorAt(point) if point is not None else ""
        lit = self.link_range(self.cursorForPosition(point), href) if href else None
        if lit == self.lit:
            return
        self.lit, marks = lit, []
        if lit:
            mark = QTextEdit.ExtraSelection()
            cursor = QTextCursor(self.document())
            cursor.setPosition(lit[0])
            cursor.setPosition(lit[1], QTextCursor.MoveMode.KeepAnchor)
            ink = QTextCharFormat()
            ink.setUnderlineStyle(QTextCharFormat.UnderlineStyle.DashUnderline)
            ink.setUnderlineColor(QColor(C.link))
            mark.cursor, mark.format = cursor, ink
            marks.append(mark)
        self.setExtraSelections(marks)

    @staticmethod
    def link_range(cursor, href):
        """A link with bold words in it consists of several pieces."""
        where, start, end = cursor.position(), None, None
        pieces = cursor.block().begin()
        while not pieces.atEnd():
            part = pieces.fragment()
            if part.charFormat().isAnchor() and part.charFormat().anchorHref() == href:
                start = part.position() if start is None else start
                end = part.position() + part.length()
            elif start is not None:
                if start <= where <= end:
                    break
                start = None
            pieces += 1
        return (start, end) if start is not None and start <= where <= end else None

    def viewportEvent(self, event):
        return event.type() == QEvent.Type.ToolTip or super().viewportEvent(event)  # a link can bring its own

    def update_text(self, pixels):
        self.setStyleSheet(f"QTextBrowser {{color:{C.text};background:transparent;font-size:{pixels}px;border:0;}}")
        font = self.font()
        font.setPixelSize(pixels)
        self.document().setDefaultFont(font)
        self.natural = self.lit = None
        self.setExtraSelections([])
        if self.user:
            self.setPlainText(self.raw)
        else:
            markdown(self.document(), self.raw)
        typeset(self.document(), 135 if self.user else 150, not self.user)
        self.height_for_text()
        self.resized.emit()

    def natural_width(self):
        """Width the text would take without wrapping.

        Measured from the font. A scratch QTextDocument here ran on every resize, and creating
        one now and then crashed the process inside PySide.
        """
        if self.natural is None:
            option, font = QTextOption(), QFontMetricsF(self.document().defaultFont())
            widest = max(font.horizontalAdvance(line, option) for line in self.raw.split("\n"))
            self.natural = math.ceil(widest + 2 * self.document().documentMargin()) + 2
        return self.natural

    def loadResource(self, kind, url):
        return None

    def _limit_scroll(self, minimum, maximum):
        # Do not scroll into the unused leading when dragging across a short
        # answer. Long answers still have their own scroll bar.
        if maximum > minimum and self.document().size().height() + 2 <= self.LIMIT:
            self.verticalScrollBar().setRange(0, 0)

    def height_for_text(self):
        doc = self.document()
        height = math.ceil(doc.size().height()) + 2
        if not self.user and height < self.LIMIT:
            # Qt includes the leading for a hypothetical next line in the
            # document height. End the body at the last rendered line instead.
            # Frames and tables own their padding and must not be cropped.
            end = doc.lastBlock()
            if end.isValid() and end.text() and QTextCursor(end).currentFrame() == doc.rootFrame():
                bounds = doc.documentLayout().blockBoundingRect(end)
                if bounds.isValid():
                    height = min(height, math.ceil(bounds.bottom() + doc.documentMargin()) + 2)
        self.setFixedHeight(max(24, min(height, self.LIMIT)))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if height > self.LIMIT
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.document().setTextWidth(max(10, self.viewport().width()))
        self.height_for_text()

    def follow(self, url):
        if self.released:  # a clicked link would keep a dashed box; the keyboard still shows where it is
            cursor = self.textCursor()
            cursor.clearSelection()
            self.setTextCursor(cursor)
        if url.scheme() in ("http", "https") and url.host() and not url.userInfo():
            # An address on this PC is a page the user just had made. Others show where they lead first.
            if url.host().lower() in links.HERE or QMessageBox.question(self, ui("외부 링크"), ui("브라우저에서 다음 주소를 열까요?\n") + url.toDisplayString(),
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
                QDesktopServices.openUrl(url)
            return
        session = getattr(getattr(self.window(), "chat", None), "session", None)
        path = links.local_file(url.toString(), (session.workdir, session.cwd)) if session else None
        if path:
            self.offer(path)
        else:
            self.copy_path(url.toDisplayString())

    def copy_path(self, text):
        QApplication.clipboard().setText(text)
        tell = getattr(self.window(), "tell", None)
        if tell:
            tell(ui("경로를 복사했습니다."), False)

    def file_menu(self, path):
        menu = popup(QMenu(self))
        if links.can_open(path):
            menu.addAction(icon("open"), ui("열기")).triggered.connect(
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
        menu.addAction(icon("folder"), ui("폴더에서 보기")).triggered.connect(lambda: links.reveal(path))
        menu.addAction(icon("copy"), ui("경로 복사")).triggered.connect(lambda: self.copy_path(str(path)))
        return menu

    def offer(self, path):
        menu = self.file_menu(path)
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(QCursor.pos() if self.underMouse() else self.viewport().mapToGlobal(self.cursorRect().bottomLeft()))


def copy_button(answer):
    duplicate = button("", "icon", "copy", ui("본문 복사"), 15, "muted")
    duplicate.setFixedSize(28, 28)

    def copy_message():
        QApplication.clipboard().setText(answer["text"])
        duplicate.setProperty("symbol", "check")
        duplicate.setProperty("symbolColor", "good")
        duplicate.setIcon(symbol_icon(duplicate))
        bind(duplicate, "accessibleName", ui("복사했습니다"))

    duplicate.clicked.connect(copy_message)
    return duplicate


class Request(QFrame):
    """The user's words sit on the right in a bubble that is only as wide as needed."""
    def __init__(self, answer, size):
        super().__init__()
        self.setObjectName("message")
        whole = box(self, spacing=4)
        lay = row(spacing=4)
        whole.addLayout(lay)
        lay.addStretch()
        lay.addWidget(copy_button(answer), 0, Qt.AlignmentFlag.AlignBottom)
        self.bubble = frame("bubble")
        inside = box(self.bubble, (16, 10, 16, 3))  # The last line already carries its leading below.
        self.view = TextView(answer.get("text", ""), size, True)
        self.view.resized.connect(self.fit)
        inside.addWidget(self.view)
        lay.addWidget(self.bubble)
        self.delivery = label("", "small")  # under the bubble, since these aren't the user's words
        self.delivery.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.delivery.setContentsMargins(0, 0, 4, 0)
        self.delivery.hide()
        whole.addWidget(self.delivery)

    def set_delivery(self, note=""):
        bind(self.delivery, "text", note)
        self.delivery.setVisible(bool(note))

    def fit(self):
        limit = max(120, int(self.width() * .8) - 32)
        self.bubble.setFixedWidth(min(limit, max(24, self.view.natural_width())) + 32)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()


def update_message(provider, text, size):
    """A public update reads like an answer, without a second answer footer."""
    panel = frame("message")
    layout = box(panel, 0, 4)
    heading = row(spacing=8)
    heading.addWidget(service_label(provider))
    panel.status = label(ui("진행 상황"), "desc")
    heading.addWidget(panel.status)
    heading.addStretch()
    layout.addLayout(heading)
    panel.body = TextView(trim_message(text), size)
    bind(panel.body, "accessibleName", ui("진행 상황"))
    layout.addWidget(panel.body)
    return panel


def message(answer, size, user=False, folder=None, *, display=None):
    if user:
        return Request(answer, size)
    panel = frame("message")
    lay = box(panel, 0, 4)
    head = row(spacing=8)
    p = answer.get("provider")
    head.addWidget(service_label(p))
    head.addWidget(label(ui(answer.get("role", "답변")), "desc"))
    head.addStretch()
    lay.addLayout(head)
    panel.body = TextView(answer.get("text", "") if display is None else display, size)
    lay.addWidget(panel.body)
    if answer.get("denials"):
        lay.addWidget(label(ui("도구 실행이 거부된 기록이 있어요. 해당 요청은 상세에서 확인하세요."), "warning", True))
    foot = row(spacing=2)
    foot.addWidget(copy_button(answer))
    if folder and p in PROVIDERS:
        show = button(ui("상세"), "flat", "info", ui("단계별 시간과 사용량, 파일 변경 보기"), 15, "muted")
        show.setFixedHeight(28)
        def open_stage():
            dialog = Details(panel, answer, folder)
            dialog.exec()
            dialog.deleteLater()
        show.clicked.connect(open_stage)
        foot.addWidget(show)
    details = [str(v) for v in (answer.get("model"), answer.get("effort")) if v]
    elapsed = answer.get("elapsed")
    if elapsed is not None:
        details.append(duration(elapsed))
    stats = providers.cache_stats(p, answer.get("usage", {}))
    if stats:
        details.append(ui("캐시 {percent:.1f}%", percent=stats["percent"]))
    foot.addSpacing(6)
    foot.addWidget(Elided(joined(details, "   "), "small"), 1)
    lay.addLayout(foot)
    return panel


class Activity(QFrame):
    closeRequested = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("right")
        self.setFixedWidth(300)
        layout = box(self, (18, 8, 14, 16), 11)
        head = row()
        head.addWidget(label(ui("작업 현황"), "head"))
        head.addStretch()
        hide = button("", "icon", "close", ui("작업 현황 닫기"))
        hide.clicked.connect(self.closeRequested)
        head.addWidget(hide)
        layout.addLayout(head)
        self.phase = label(ui("대기 중"), "medium", True)
        layout.addWidget(self.phase)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(4)
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        layout.addWidget(self.bar)
        stages = Page()
        self.steps = box(stages, (0, 1, 7, 1), 10)
        self.steps.addStretch()
        layout.addWidget(scroll(stages), 2)
        layout.addWidget(line())
        layout.addWidget(label(ui("토큰 사용량"), "strong"))
        self.counts = []
        for title in (ui("신규 입력"), ui("캐시 읽기"), ui("출력"), ui("캐시 비율")):
            h = row()
            h.addWidget(label(title, "desc"))
            h.addStretch()
            value = label("—", "normal")
            self.counts.append(value)
            h.addWidget(value)
            layout.addLayout(h)
        self.caption = label(ui("CLI가 보고한 완료 단계 기준"), "small", True)
        layout.addWidget(self.caption)
        layout.addWidget(line())
        layout.addWidget(label(ui("실행 기록"), "strong"))
        self.logs = QPlainTextEdit()
        self.logs.setObjectName("logs")
        self.logs.setReadOnly(True)
        self.logs.setMaximumBlockCount(220)
        self.logs.setMinimumHeight(93)
        bind(self.logs, "placeholderText", ui("작업이 시작되면 진행 내역을 표시합니다."))
        layout.addWidget(self.logs, 2)
        self.reset()

    def reset(self):
        self.open = {}
        self.answers = []
        self.logs.clear()
        bind(self.phase, "text", ui("대기 중"))
        self.bar.setRange(0, 1)
        self.bar.setValue(0)
        bind(self.caption, "text", ui("CLI가 보고한 완료 단계 기준"))
        wipe(self.steps)
        self.steps.addStretch()
        for value in self.counts:
            value.setText("—")

    def step(self, stage, status="진행 중", key="main"):
        r = row(spacing=9)
        title = ui("{client} · {role}", client=LABELS[stage.provider], role=ui(stage.role))
        r.addWidget(service_label(stage.provider, role="desc"))
        r.addWidget(label(ui(stage.role), "desc", True), 1)
        state = label(ui(status), "accent" if status == "진행 중" else "small")
        self.open[key] = state
        r.addWidget(state)
        self.steps.insertLayout(self.steps.count()-1, r)
        self.logs.appendPlainText(" · ".join(filter(None, (f"• {title}", model_used(stage.model, stage.effort)))))

    def finish_step(self, text, style="ok", key="main"):
        state = self.open.pop(key, None)
        if state:
            bind(state, "text", text)
            set_role(state, "navBad" if style == "warning" else style)

    def count(self, answer):
        self.answers.append(answer)
        normalized = [providers.cache_stats(a.get("provider"), a.get("usage", {})) for a in self.answers]
        stats = [s for s in normalized if s]
        total = sum(s["total"] for s in stats)
        cached = sum(s["cached"] for s in stats)
        output = [a["usage"]["output"] for a in self.answers if "output" in a.get("usage", {})]
        values = [f"{total-cached:,}" if total else "—", f"{cached:,}" if total else "—",
                  f"{sum(output):,}" if output else "—", f"{100 * cached / total:.1f}%" if total else "—"]
        for w, text in zip(self.counts, values):
            w.setText(text)
        if len(stats) < len(self.answers):
            bind(self.caption, "text", ui("사용량이 보고된 단계만 집계합니다."))
