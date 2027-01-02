"""Native workspace widgets for the start screen and conversation."""
from __future__ import annotations

import contextlib
import math
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import (QColor, QCursor, QDesktopServices, QFont, QFontMetricsF, QImage, QPainter, QTextBlockFormat, QTextCharFormat,
                           QTextCursor, QTextDocument, QTextFormat, QTextFrameFormat, QTextLayout, QTextOption)
from PySide6.QtWidgets import (QApplication, QFrame, QLineEdit, QMenu,
                               QPlainTextEdit, QScrollArea, QSizePolicy, QTextBrowser, QTextEdit, QWidget)
from nexus_desktop.locales.interface import bind, duration, joined, ui
from nexus_terminal import images, providers, team
from .engine import effort_label, effort_routes, main_choice, model_options, model_title, strings
from . import links, modes
from .commands import CommandMenu, ModelList, PermissionList, permission_description
from .details import Details, token_pair
from nexus_terminal.providers import LABELS
from nexus_terminal.config import PROVIDERS
from . import phrases
from .visuals import (C, EDGE, GUTTER, Combo, Elided, Mark, Page, Question, SubMenu, box, button, frame, icon, label, popup, restyle, row,
                      service_label, symbol_icon, tone)


PAUSE = 1.  # seconds without a key
SEALED = "application/x-nexus-message"  # on the clipboard: words with their pictures, which only Nexus reads
PICTURE = QTextFormat.ObjectTypes.UserObject.value + 1  # Qt never passes an object type on to what is typed beside it
FILE = QTextFormat.Property.UserProperty.value + 1
_LABEL = re.compile(r"\[Image #(\d+)\]")
_shared = set()  # names of files that were copied or dropped. Any message can have them by now, so none of them is deleted


def typing_in(field):
    return (isinstance(field, (QLineEdit, QPlainTextEdit, QTextEdit))
            and field.isVisible() and field.isEnabled() and not field.isReadOnly())


def tallest_line(font):
    """(ascent, height) of a line in Hangul, whose font often stands taller than the one for Latin."""
    layout = QTextLayout("가", font)
    layout.beginLayout()
    line = layout.createLine()
    line.setLeadingIncluded(True)
    layout.endLayout()
    return line.ascent(), line.height()


def picture_ink(path):
    ink = QTextCharFormat()
    ink.setObjectType(PICTURE)
    ink.setProperty(FILE, path)
    return ink


def labels(document):
    """(start, end, number, file) of every picture in the text. Words that only look like one have no file."""
    text, cursor, out = document.toRawText(), QTextCursor(document), []
    for found in _LABEL.finditer(text):
        start, files = links.width(text[:found.start()]), set()
        for end in range(start + 1, start + len(found[0]) + 1):
            cursor.setPosition(end)
            ink = cursor.charFormat()
            files.add(ink.property(FILE) if ink.objectType() == PICTURE else None)
        if len(files) == 1 and None not in files:
            out.append((start, end, int(found[1]), *files))
    return out


def written(document, start=0, end=None):
    """The words from one place to another with the file behind each picture. Nothing else in them can have one."""
    raw = Editor.words(document).encode("utf-16-le", "surrogatepass")
    end = len(raw) // 2 if end is None else end

    def words(since, until):
        return images.plain(raw[2 * since:2 * until].decode("utf-16-le", "surrogatepass"))

    out, at = [], start
    for first, last, number, path in labels(document):
        if start <= first and last <= end:
            out += (words(at, first), images.sealed(number, path))
            at = last
    return "".join((*out, words(at, end)))


def files_in(text):
    return {path for _, path in images.pictures(text)}


def copied(text, words=images.shown):
    """For the clipboard. Another program reads the ``words``, and a paste into Nexus brings the pictures back."""
    data = QMimeData()
    data.setText(words(text))
    data.setData(SEALED, text.encode("utf-8", "surrogatepass"))
    _shared.update(map(os.path.basename, files_in(text)))
    return data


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
        self.typed_at = 0.  # the last key
        self.before = ()  # (number, file) of the pictures in waiting messages that go out as one with this
        self.captures = set()  # screenshots saved for this input that no message outside it has
        self.away = set()  # the same in messages that left the input and can still come back
        self.paths = []  # other attached files, as they stand in the text
        self.caret = 0
        self.textChanged.connect(self.renumber)
        self.textChanged.connect(self.mark_attached)
        self.cursorPositionChanged.connect(self.step_over)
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

    def resting(self):
        """For how many seconds the user must not type on before this counts as a pause."""
        return max(0., self.typed_at + PAUSE - time.monotonic())

    def at_edge(self, lower):
        """Whether the caret is in the last line, or with ``lower`` False in the first one."""
        cursor = self.textCursor()
        block, line = cursor.block(), cursor.block().layout().lineForTextPosition(cursor.positionInBlock())
        if lower:
            return not block.next().isValid() and line.lineNumber() == block.layout().lineCount() - 1
        return not block.previous().isValid() and line.lineNumber() == 0

    def committed(self):
        """What is sent: the text with the file behind each picture."""
        if self.composing:
            QApplication.inputMethod().reset()  # Windows commits the pending syllable here.
        return written(self.document())

    def take(self, *, sent=True):
        """The message, and the input is empty. What isn't ``sent`` either comes back or is given up with ``forget``."""
        text = self.committed()
        self.clear()
        self.forget(self.captures - files_in(text))  # taken out again before, and now there is no step back
        if sent:  # it may have to wait, and the next message must not take its screenshots for deleted ones
            self.away, self.captures = self.away | self.captures, set()
        return text

    def settle(self, text):
        """This message can't come back any more, so its screenshots stay."""
        self.away -= files_in(text)

    def forget(self, files):
        """Delete screenshots that were pasted here and never sent. A file of the user is never among them."""
        for path in self.captures.intersection(files):
            if os.path.basename(path) not in _shared:
                with contextlib.suppress(OSError):
                    os.remove(path)
        self.captures = self.captures.difference(files)

    @property
    def pictures(self):
        """{number: file} of the pictures that stand in the text."""
        return {number: path for _, _, number, path in labels(self.document())}

    def numbers(self):
        return [*self.before, *((number, path) for _, _, number, path in labels(self.document()))]

    def follow(self, pictures):
        """``pictures``: those of the messages that go out as one with this. The numbers here count on from them."""
        self.before = pictures
        self.renumber()

    def renumber(self):
        """What stands here is what the AI gets, so no number is left out once a picture or a message before it is gone."""
        if self.composing:
            return  # the finished syllable changes the text once more
        found, order = labels(self.document()), images.numbered(self.numbers())
        if all(order[path] == number for _, _, number, path in found):
            return
        cursor = QTextCursor(self.document())
        cursor.joinPreviousEditBlock()  # one step back returns the picture together with the numbers
        for start, end, number, path in reversed(found):
            cursor.setPosition(end - 1)
            cursor.setPosition(end - 1 - len(str(number)), QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(str(order[path]), picture_ink(path))
        cursor.endEditBlock()

    def write(self, cursor, text, *, first=False):
        """Insert words with the pictures they were sent or copied with. ``first``: these count before the ones already here."""
        self.paths += [found for found in links.PATH.findall(images.shown(text)) if found not in self.paths]
        at = 0
        cursor.beginEditBlock()
        for found in images.marks(text):
            number, path = int(found[1]), found[2]
            taken = {} if first else {file: n for n, file in self.numbers()}
            number = taken.get(path) or (max(taken.values()) + 1 if number in taken.values() else number)
            cursor.insertText(text[at:found.start()], QTextCharFormat())
            cursor.insertText(f"[Image #{number}]", picture_ink(path))
            at = found.end()
        cursor.insertText(text[at:], QTextCharFormat())
        cursor.endEditBlock()

    def attach(self, files):
        """A picture stands as [Image #1] and any other file as its path, like in the command lines of the AIs."""
        for name in files:
            path = os.path.normpath(name)
            if os.path.splitext(path)[1].lower() in images.SUFFIXES and images.kind(path):
                words = images.sealed(max((number for number, _ in self.numbers()), default=0) + 1, path)
            else:
                words = f'"{path}"' if re.search(r"\s", path) else path
                if words not in self.paths:
                    self.paths.append(words)
            cursor = self.textCursor()
            before = self.document().characterAt(cursor.selectionStart() - 1) if cursor.selectionStart() else " "
            self.write(cursor, ("" if before.isspace() else " ") + words + " ")
            self.setTextCursor(cursor)
        self.setFocus()

    def attached(self):
        """Where the attached files stand. Each of them counts as one character."""
        out = [(start, end) for start, end, _, _ in labels(self.document())]
        if self.paths:
            text = self.toPlainText()
            for found in re.finditer("|".join(map(re.escape, sorted(self.paths, key=len, reverse=True))), text):
                start = links.width(text[:found.start()])
                out.append((start, start + links.width(found[0])))
        return sorted(out)

    def mark_attached(self):
        ink, marks = QTextCharFormat(), []
        ink.setForeground(QColor(C.link))
        for start, end in self.attached():
            mark = QTextEdit.ExtraSelection()
            mark.cursor, mark.format = QTextCursor(self.document()), ink
            mark.cursor.setPosition(start)
            mark.cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            marks.append(mark)
        self.setExtraSelections(marks)

    def step_over(self):
        """The caret passes an attached file in one step, and a selection takes all of it."""
        cursor = self.textCursor()
        at, anchor = cursor.position(), cursor.anchor()
        pressed = QApplication.mouseButtons() & Qt.MouseButton.LeftButton
        for start, end in self.attached():
            if start < anchor < end:
                anchor = start if at > anchor else end if at < anchor else anchor
            if start < at < end:
                if not pressed:
                    right = at > self.caret  # on in the direction of the key, which also gives a selected file free again
                else:
                    right = at > cursor.anchor() if cursor.hasSelection() else 2 * at > start + end
                at = end if right else start
                if not cursor.hasSelection():
                    anchor = at
        self.caret = at
        if (at, anchor) != (cursor.position(), cursor.anchor()):
            cursor.setPosition(anchor)
            cursor.setPosition(at, QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(cursor)

    def remove_attached(self, forward):
        """Deleting one character of an attached file deletes the file, with the space that was set after it."""
        cursor = self.textCursor()
        at, text = cursor.position(), self.document()
        for start, end in [] if cursor.hasSelection() else self.attached():
            after = end + (text.characterAt(end) == " ")
            if at == start if forward else at in (end, after):
                cursor.setPosition(start)
                cursor.setPosition(after if forward else at, QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                return True
        return False

    def canInsertFromMimeData(self, source):
        return source.hasImage() or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source):
        """Pasting a file or a screenshot attaches it, the same as dropping it."""
        files = [url.toLocalFile() for url in source.urls() if url.isLocalFile()]
        _shared.update(map(os.path.basename, files))  # Explorer can spell the temporary folder another way
        if not files and source.hasImage() and not source.hasText():
            picture = Path(tempfile.gettempdir()) / f"nexus-image-{uuid.uuid4().hex[:12]}.png"
            if QImage(source.imageData()).save(str(picture)):
                files = [str(picture)]
                self.captures.add(picture.as_posix())
        if files:
            self.attach(files)
        elif source.hasFormat(SEALED):  # from an earlier message or this one
            cursor = self.textCursor()
            self.write(cursor, source.data(SEALED).data().decode("utf-8", "surrogatepass"))
            self.setTextCursor(cursor)
        elif source.hasText():
            super().insertFromMimeData(source)

    def createMimeDataFromSelection(self):
        cursor = self.textCursor()
        text = written(self.document(), cursor.selectionStart(), cursor.selectionEnd())
        if not images.marks(text):
            return super().createMimeDataFromSelection()
        return copied(text)

    def append_reply(self, text, follow):
        if not text:
            return
        anchor, position = self.textCursor().anchor(), self.textCursor().position()
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.write(cursor, ("" if self.empty else "\n\n") + text)
        if not follow:
            cursor.setPosition(anchor)
            cursor.setPosition(position, QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)

    def give_back(self, text):
        if not text:
            return
        back = self.away & files_in(text)
        self.away, self.captures = self.away - back, self.captures | back
        doc = self.document()
        if self.empty:
            doc.setUndoRedoEnabled(False)  # Undo should only remove what the user types next.
            self.write(QTextCursor(doc), text, first=True)
            doc.setUndoRedoEnabled(True)
            self.moveCursor(QTextCursor.MoveOperation.End)
            return
        self.write(QTextCursor(doc), text + "\n\n", first=True)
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

    def adapt(self):
        """Every line gets the room of the tallest letters. Nothing around the input moves when Hangul follows Latin."""
        doc = self.document()
        ascent, tall = tallest_line(doc.defaultFont())
        height = doc.documentMargin() + 1
        block = doc.firstBlock()
        while block.isValid() and height < self.height_limit:
            own = self.blockBoundingRect(block).height()  # the last block includes the bottom document margin
            following = block.next()
            height += max(own, block.lineCount() * tall + (0 if following.isValid() else doc.documentMargin()))
            block = following
        first, margins = doc.firstBlock().layout(), self.viewportMargins()
        lower = max(0, round(ascent - first.lineAt(0).ascent())) if first.lineCount() else 0  # the baseline stays as well
        if margins.top() != lower:
            margins.setTop(lower)
            self.setViewportMargins(margins)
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
        if event.type() == QEvent.Type.StyleChange and hasattr(self, "paths"):
            self.mark_attached()  # in the colors of the new theme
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
        self.typed_at = time.monotonic()
        self.composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        if before != self.composing:
            self.content_changed.emit()
        self.layout_changed.emit()

    def keyPressEvent(self, e):
        self.typed_at = time.monotonic()
        if not self.composing and e.key() in (Qt.Key.Key_Enter, Qt.Key.Key_Return):
            ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
            if not e.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier):
                if self.key == "enter" or ctrl:
                    if not e.isAutoRepeat():
                        self.typed_at = 0.  # whoever sends has finished
                        now = ctrl and (self.key == "enter" or not self.has_text)
                        (self.hurried if now else self.submitted).emit()
                    e.accept()
                    return
        if self.holding and e.key() == Qt.Key.Key_Up and self.empty:
            self.recalled.emit()
            e.accept()
            return
        if (not self.composing and e.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete)
                and self.remove_attached(e.key() == Qt.Key.Key_Delete)):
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
    GROUPS = {None: "Nexus", **{name: LABELS[name] for name in PROVIDERS}}

    def __init__(self):
        super().__init__([], None, True)
        self.menu = None
        self.main = self.meeting_lead = None
        self.currentIndexChanged.connect(self.describe)

    def choice(self):
        return (self.currentData(), self.currentData(self.MODEL))

    def service(self):
        if self.choice() == team.MEETING:
            return self.meeting_lead
        return self.currentData() or self.main

    def color(self):
        """A model picked directly has the color of its service. The Nexus modes have their own."""
        return tone((self.service() if team.direct_choice(*self.choice()) else "nexus") + "_text")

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
        self.meeting_lead = team.meeting_choice(cfg)["lead"]
        items = [(None, None, f"Nexus · {LABELS[main]}" if main else "Nexus"),
                 (*team.MEETING, f"Nexus · {team.MODES[team.MEETING]}")]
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

    def available(self, service):
        """The same filtered choices for the bottom selector and /model."""
        if service is None:
            return dict(team.MODES)
        choices = {}
        for i in range(self.count()):
            if self.itemData(i) != service or self.itemData(i, self.UNAVAILABLE):
                continue
            model = self.itemData(i, self.MODEL)
            if model:
                choices[service, model] = self.itemText(i).partition(" · ")[2] or model
        return choices

    def update_menu(self):
        """Populate submenus from the same filtered catalog used for execution."""
        for service, parent in zip(self.GROUPS, self.menu.actions()):
            sub = parent.menu()
            choices = self.available(service)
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
        for title in self.GROUPS.values():
            sub = popup(SubMenu(title, menu))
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
        self.before_meeting = None
        self.currentIndexChanged.connect(self.describe)
        self.describe()

    def populate(self, cfg, catalogs, choice, *, switched=False, restore=None):
        self.t = strings(cfg)
        self.setAccessibleName(self.t("effort"))
        meeting = choice == team.MEETING
        self.setVisible(not meeting)
        if meeting:
            # The three members each have their own effort. Keep the chat override
            # only for a switch back in this composer, never for a new chat.
            if switched:
                self.before_meeting = self.currentData()
            self.routes, selected = {}, None
        else:
            self.routes = effort_routes(cfg, catalogs, main_choice(cfg, choice))
            selected = restore or (self.before_meeting if switched else None) or self.currentData()
            self.before_meeting = None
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

    opening = Signal()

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

    def showPopup(self):
        self.opening.emit()
        super().showPopup()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Space,
                           Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_F4):
            if not event.isAutoRepeat():
                self.showPopup()
            event.accept()
            return
        super().keyPressEvent(event)


class PromptMark(QWidget):
    """The sign beside the first line of a text: the prompt before the user's words, or the dot of an AI in its color."""

    def __init__(self, view, dot="", width=GUTTER):
        super().__init__()
        self.view, self.dot = view, dot
        self.setFixedWidth(width)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, event):
        document = self.view.document()
        block = document.firstBlock()
        if not block.layout().lineCount():
            return
        # A long input scrolls below its mark.
        line, font = block.layout().lineAt(0), document.defaultFont()
        base = (document.documentLayout().blockBoundingRect(block).top() or document.documentMargin()) + line.y() + line.ascent()
        base += self.view.viewport().y()
        painter = QPainter(self)
        if self.dot:
            size = font.pixelSize() / 2
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(tone(self.dot)))
            painter.drawEllipse(QRectF(0, base - (QFontMetricsF(font).capHeight() + size) / 2, size, size))
        else:
            painter.setFont(font)
            painter.setPen(QColor(C.muted))
            painter.drawText(QPointF(0, base), ">")


class Composer(QFrame):
    """The input as a command line shows it: a prompt mark and one line that grows with the text."""
    submitted = Signal()
    service_change = Signal()

    def __init__(self):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        layout = box(self, spacing=4)
        self.surface = frame("composer")
        layout.addWidget(self.surface)
        line = row(self.surface, (EDGE, 4, EDGE, 4))
        self.editor = Editor()
        self.mark = PromptMark(self.editor, width=GUTTER - 6)  # the editor has margins of its own
        line.addWidget(self.mark)
        line.addWidget(self.editor, 1)
        self.commands = CommandMenu(self.editor)
        layout.insertWidget(0, self.commands)
        self.surface.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.surface.setFocusProxy(self.editor)
        self.editor.submitted.connect(self.submitted)
        self.editor.focused.connect(self.highlight)
        self.editor.setPlaceholderText(ui("원하는 작업을 입력하세요"))

        self.controls = frame("composerControls")
        layout.addWidget(self.controls)
        tools = row(self.controls, (EDGE, 0, 0, 0), 4)
        tools.addStretch(1)  # nothing is written here, the choices stand at the right
        self.provider = ChatModel()
        self.model_list = ModelList(self.editor, self.provider)
        layout.insertWidget(0, self.model_list)
        self.provider.activated.connect(self.service_change)
        tools.addWidget(self.provider)
        self.effort = ChatEffort()
        tools.addWidget(self.effort)
        self.access = ChatPermissions()
        self.permission_list = PermissionList(self.editor, self.access)
        layout.insertWidget(0, self.permission_list)
        tools.addWidget(self.access)

        # Reflow after Qt lays out wrapping and IME preedit text, without changing focus.
        self.reflow = QTimer(self)
        self.reflow.setSingleShot(True)
        self.reflow.timeout.connect(self.editor.adapt)
        self.editor.textChanged.connect(self.reflow.start)
        self.editor.layout_changed.connect(self.reflow.start)

    def show_input(self, shown):
        """A question of an AI takes the place of the input. What was typed there stays."""
        self.surface.setVisible(shown)
        for popup in (self.commands, self.model_list, self.permission_list):
            popup.hide()
        if shown:
            self.commands.refresh()

    def highlight(self, focused):
        self.surface.setProperty("active", focused)
        restyle(self.surface)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange and hasattr(self, "mark"):
            self.mark.update()

    def describe(self, phase):
        self.reflow.start()
        self.editor.setPlaceholderText(ui("작업 중 반영할 내용을 입력하세요") if phase == "running" else ui("원하는 작업을 입력하세요"))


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


def typeset(document, spacing, attached=None):
    """Open the Hangul line spacing and set links, code and tables apart. Copy still uses the original text.

    ``attached``: the files in the user's own words, where web addresses stay plain text."""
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
            if attached is not None:
                targets += [(start, size, address) for start, size, address in attached
                            if block.contains(start)]
            else:
                known = [(start, start + size) for start, size, _ in targets]
                for start, end, address in links.addresses(block.text()):
                    first, last = block.position() + start, block.position() + end
                    if not any(first < stop and last > begin for begin, stop in known):
                        targets.append((first, last - first, address))
        for start, size in spans:
            ink = QTextCharFormat()
            ink.setFontFamilies(CODE_FONTS)
            if not code:
                ink.setForeground(QColor(C.code))  # a color of its own, as in the command-line clients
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
            if attached is None:  # an attached file looks as it did in the input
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
        self.faded = False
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

    def fade(self, faded):
        """Only the ink changes. Writing the text again would drop a selection in it."""
        self.faded = faded
        self.paint_text()

    def paint_text(self):
        ink = C.muted if self.faded else C.text
        self.setStyleSheet(f"QTextBrowser {{color:{ink};background:transparent;font-size:{self.pixels}px;border:0;}}")

    def update_text(self, pixels):
        self.pixels = pixels
        self.paint_text()
        font = self.font()
        font.setPixelSize(pixels)
        self.document().setDefaultFont(font)
        self.lit = None
        self.setExtraSelections([])
        if self.user:
            self.setPlainText(images.shown(self.raw))
            typeset(self.document(), 135, list(links.files(self.raw)))
            cursor = QTextCursor(self.document())
            for found in images.marks(self.raw):  # a copied selection keeps its pictures
                start = links.width(images.shown(self.raw[:found.start()]))
                cursor.setPosition(start)
                cursor.setPosition(start + len(f"[Image #{found[1]}]"), QTextCursor.MoveMode.KeepAnchor)
                cursor.mergeCharFormat(picture_ink(found[2]))
        else:
            markdown(self.document(), self.raw)
            typeset(self.document(), 150)
        self.height_for_text()
        self.resized.emit()

    def createMimeDataFromSelection(self):
        cursor = self.textCursor()
        text = written(self.document(), cursor.selectionStart(), cursor.selectionEnd()) if self.user else ""
        return copied(text) if images.marks(text) else super().createMimeDataFromSelection()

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
            if url.host().lower() in links.HERE or Question.ask(
                    self, ui("외부 링크"), ui("브라우저에서 이 주소를 열까요?"), lines=[url.toDisplayString()], action=ui("열기")):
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
        text = answer["text"]
        if images.marks(text):
            QApplication.clipboard().setMimeData(copied(text, images.plain))
        else:
            QApplication.clipboard().setText(text)
        duplicate.setProperty("symbol", "check")
        duplicate.setProperty("symbolColor", "good")
        duplicate.setIcon(symbol_icon(duplicate))
        bind(duplicate, "accessibleName", ui("복사했습니다"))

    duplicate.clicked.connect(copy_message)
    return duplicate


class Request(QFrame):
    """The user's words as a command line shows them: a band across the conversation behind a prompt mark.

    The words are faded until the AI has the message."""
    sending = place = None  # of a message that waits: how storing it goes, and its (turn, number) once that is known

    def __init__(self, answer, size, *, waiting=False):
        super().__init__()
        self.setObjectName("message")
        whole = box(self, spacing=4)
        self.band = frame("request")
        line = row(self.band, (EDGE, 6, 6, 1))  # The last line already carries its leading below.
        self.view = TextView(answer.get("text", ""), size, True)
        mark = PromptMark(self.view)
        self.view.resized.connect(mark.update)
        line.addWidget(mark)
        line.addWidget(self.view, 1)
        line.addSpacing(8)
        line.addWidget(copy_button(answer), 0, Qt.AlignmentFlag.AlignTop)
        whole.addWidget(self.band)
        self.problem = label("", "small")  # below the band, since these aren't the user's words
        self.problem.setContentsMargins(EDGE + GUTTER, 0, 0, 0)
        self.problem.hide()
        whole.addWidget(self.problem)
        self.waiting = False
        if waiting:
            self.set_waiting(True)

    def set_waiting(self, waiting, problem=""):
        """``problem`` is the only thing said in words: what the user has to know about a message that stays behind."""
        bind(self.problem, "text", problem)
        self.problem.setVisible(bool(problem))
        if waiting == self.waiting:
            return
        self.waiting = waiting
        bind(self.view, "accessibleDescription", ui("전달 대기 중") if waiting else "")
        self.view.fade(waiting)


class Queue(QScrollArea):
    """What the user sent and no AI has yet, right above the input in the order it was sent."""

    def __init__(self):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setWidgetResizable(True)
        self.setWidget(QWidget())
        self.items = box(self.widget(), (0, 6, 0, 8), 4)
        self.sent = []  # on their way
        self.held = []  # the window sends these itself once it is their turn, so they come after the others
        self.limit = 180
        bar = self.verticalScrollBar()
        bar.rangeChanged.connect(lambda _, end: bar.setValue(end))
        self.hide()

    def add(self, item):
        self.items.insertWidget(len(self.sent), item)
        self.sent.append(item)
        self.show()

    def hold(self, texts, size):
        kept = []
        for item in self.held:
            if list(texts[len(kept):len(kept) + 1]) == [item.view.raw]:
                kept.append(item)
            else:
                self.discard(item)
        for text in texts[len(kept):]:
            kept.append(Request({"text": text}, size, waiting=True))
            self.items.addWidget(kept[-1])
        self.held = kept
        self.setVisible(bool(self.sent or self.held))

    def take(self, item):
        self.sent.remove(item)
        self.items.removeWidget(item)
        self.setVisible(bool(self.sent or self.held))
        return item

    def discard(self, item):
        self.items.removeWidget(item)
        item.hide()
        item.deleteLater()

    def clear(self):
        for item in (*self.sent, *self.held):
            self.discard(item)
        self.sent, self.held = [], []
        self.hide()

    def sizeHint(self):
        """As tall as its messages. Only a long list scrolls."""
        return QSize(0, min(self.limit, self.items.sizeHint().height()))

    minimumSizeHint = sizeHint

    def eventFilter(self, watched, event):
        done = super().eventFilter(watched, event)
        if event.type() == QEvent.Type.LayoutRequest and watched is self.widget():
            self.updateGeometry()
        return done


class Voice(QFrame):
    """Something an AI says or does. Its name stands above only where somebody else came before (see name_speaker)."""

    def __init__(self, provider, role=""):
        super().__init__()
        self.setObjectName("message")
        self.speaker = provider, role
        self.lay = box(self)
        self.name = None

    def show_name(self, shown):
        if shown and self.name is None:
            provider, role = self.speaker
            self.name = service_label(provider, joined([LABELS.get(provider, "Nexus"), *([ui(role)] if role else [])]), "small")
            self.name.setContentsMargins(EDGE + GUTTER, 0, 0, 2)
            self.lay.insertWidget(0, self.name)
        if self.name is not None:
            self.name.setVisible(shown)


class Reply(Voice):
    """The words of an AI, as its own screen shows them: a dot beside the first line and no heading."""

    def __init__(self, provider, body, role="", *, title="답변 본문"):
        super().__init__(provider, role)
        self.body = body
        bind(body, "accessibleName", joined([LABELS.get(provider, "Nexus"), ui(title)]))
        line = row(margin=(EDGE, 0, 6, 0))
        self.mark = PromptMark(body, provider + "_text" if provider else "muted")
        line.addWidget(self.mark)
        line.addWidget(body, 1)
        self.lay.addLayout(line)


def message(answer, size, user=False, folder=None):
    if user:
        return Request(answer, size)
    words = answer.get("text", "")
    if answer.get("asked") and not answer.get("unanswered") and type(answer.get("shown")) is int:
        words = words[:answer["shown"]]  # a question that was answered
    writer = answer.get("author")
    helped = isinstance(writer, dict) and isinstance(writer.get("provider"), str) and writer["provider"] in PROVIDERS
    if not helped:
        writer = answer
    p = writer.get("provider")
    # Who answers is clear. What else a helper or Nexus itself puts here has to say what it is.
    panel = Reply(p, TextView(words, size), writer.get("role", "") if helped or not p else "")
    panel.complete = bool(answer.get("asked"))  # stays in view when its turn folds, like the user's answer to it
    if answer.get("denials"):
        refused = label(ui("도구 실행이 거부된 기록이 있어요. 해당 요청은 상세에서 확인하세요."), "navWarn", True)
        refused.setContentsMargins(EDGE + GUTTER, 2, 6, 0)
        panel.lay.addWidget(refused)
    details = [str(v) for v in (writer.get("model"), writer.get("effort")) if v]
    elapsed = answer.get("elapsed")
    star = p == "claude" and not helped and elapsed is not None
    if star:
        details.insert(0, phrases.finished(elapsed))
    elif elapsed is not None:
        details.append(duration(elapsed))
    if pair := token_pair([answer]):
        details.append(pair)
    stats = providers.cache_stats(p, answer.get("usage") or {})
    if stats:
        details.append(ui("캐시 {percent:.1f}%", percent=stats["percent"]))
    foot = row(margin=(EDGE, 2, 6, 0))
    sign = Mark()
    sign.show_sign("star" if star else "")
    foot.addWidget(sign)
    foot.addWidget(Elided(joined(details), "small", fit=True))
    foot.addSpacing(4)
    foot.addWidget(copy_button(answer))
    if folder and p in PROVIDERS:
        show = button(ui("상세"), "quiet", "info", ui("단계별 시간과 사용량, 파일 변경 보기"), 15, "muted")
        show.setFixedHeight(28)
        def open_stage():
            dialog = Details(panel, answer, folder)
            dialog.exec()
            dialog.deleteLater()
        show.clicked.connect(open_stage)
        foot.addWidget(show)
    foot.addStretch()
    panel.lay.addLayout(foot)
    return panel
