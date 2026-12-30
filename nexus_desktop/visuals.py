"""Local vector artwork, widget styling and palette. No external resources."""
from __future__ import annotations

from functools import lru_cache
from math import ceil
import sys

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, QSize, QTimer, QVariantAnimation
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QIcon, QLinearGradient, QPainter, QPalette,
                           QPen, QPixmap, QTextOption)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QDialog, QFrame, QHBoxLayout,
                               QLabel, QMenu, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QStyle,
                               QStyledItemDelegate, QStyleOptionButton, QStyleOptionComboBox, QStylePainter,
                               QTextBrowser, QVBoxLayout, QWidget)

from nexus_terminal.providers import LABELS
from .locales.interface import bind
from .theme import C, sheet, tone

MARK = """<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" viewBox="0 0 96 96">
<rect x="3" y="3" width="90" height="90" rx="25" fill="#000000"/><g transform="translate(13.44 13.08) scale(.72)"><path fill="#ffffff" d="M12 25L44 6Q48 4 52 6L84 25L67 35L48 24L29 35Z"/>
<path fill="#ffffff" d="M9 31L26 41V61L45 72V92L13 73Q9 71 9 66Z"/>
<path fill="#ffffff" d="M87 31V66Q87 71 83 73L51 92V72L70 61V41Z"/>
</g></svg>"""

PATHS = {
    "pin": "M14 3l7 7-3 1-4 4v4l-9-9h4l4-4ZM9.5 14.5 3 21",
    "unpin": "M3 3l18 18M14 3l7 7-3 1-2 2M6 10 14 18M10 14 3 21",
    "more": "M4 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0M11 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0M18 12a1 1 0 1 0 2 0a1 1 0 1 0-2 0",
    "trash": "M3 6h18M9 6V3h6v3M5 6l1 14q0 1 1 1h10q1 0 1-1l1-14M10 10v7M14 10v7",
    "folderAdd": "M3 6V5q0-1 1-1h5l2 2h9q1 0 1 1v12q0 1-1 1H4q-1 0-1-1ZM9 13h6M12 10v6",
    "plus": "M12 5v14M5 12h14", "close": "M6 6l12 12M18 6L6 18",
    "check": "M4.5 12.5l5 5L20 6.5", "search": "M18 10a7.5 7.5 0 1 1-15 0a7.5 7.5 0 1 1 15 0M15.5 15.5L21 21",
    "down": "M6 9l6 6 6-6", "up": "M6 15l6-6 6 6", "right": "M9 6l6 6-6 6", "back": "M20 12H4m7 7-7-7 7-7",
    "expand": "M4 10V4h6m4 0h6v6m0 4v6h-6M4 14v6h6",
    "folder": "M3 7V5q0-1 1-1h5l2 2h9q1 0 1 1v11q0 2-2 2H5q-2 0-2-2ZM3 9h18",
    "panel": "M5 4h14q2 0 2 2v12q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM15 4v16",
    "menu": "M4 6h16M4 12h16M4 18h16",
    "settings": "M10 2h4l.6 2.5L17 6l2.5-.7 2.1 3.5-1.9 1.8v2.8l1.9 1.8-2.1 3.5L17 18l-2.4 1.5L14 22h-4l-.6-2.5L7 18l-2.5.7-2.1-3.5 1.9-1.8v-2.8L2.4 8.8l2.1-3.5L7 6l2.4-1.5ZM15.5 12a3.5 3.5 0 1 1-7 0a3.5 3.5 0 1 1 7 0",
    "sliders": "M3 6h4m4 0h10M3 12h10m4 0h4M3 18h3m4 0h11M11 6a2 2 0 1 1-4 0 2 2 0 0 1 4 0M17 12a2 2 0 1 1-4 0 2 2 0 0 1 4 0M10 18a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
    "arrow": "M12 20V4M5 11l7-7 7 7", "stop": "M7 5h10q2 0 2 2v10q0 2-2 2H7q-2 0-2-2V7q0-2 2-2Z",
    "globe": "M22 12a10 10 0 1 0-20 0a10 10 0 1 0 20 0M2 12h20M12 2C6.5 7 6.5 17 12 22C17.5 17 17.5 7 12 2Z",
    "chat": "M20.5 13.5a5 5 0 0 1-5 5H9l-5 3v-4a5 5 0 0 1-1.5-3.5V8a5 5 0 0 1 5-5h8a5 5 0 0 1 5 5ZM7 9h9m-9 4h5",
    "history": "M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v5l3 2",
    "clock": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 6v6l3 2",
    "gauge": "M3.6 18a10 10 0 1 1 16.8 0ZM12 5v2M5.5 8l1.4 1.4M18.5 8l-1.4 1.4M12 14l3-4M13 14a1 1 0 1 1-2 0 1 1 0 0 1 2 0",
    "bolt": "M14 2L4 14h7l-1 8 10-12h-7Z",
    "branch": "M12 8v4M5 16v-4h14v4M15 5a3 3 0 1 1-6 0a3 3 0 0 1 6 0M8 19a3 3 0 1 1-6 0a3 3 0 0 1 6 0M22 19a3 3 0 1 1-6 0a3 3 0 0 1 6 0",
    "info": "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v6M12 7.5v.2",
    "warning": "M10.3 4.1a2 2 0 0 1 3.4 0l8 13.8a2 2 0 0 1-1.7 3H4a2 2 0 0 1-1.7-3ZM12 9v5m0 3v.2",
    "spark": "M10 3L12.3 10 19 12l-6.7 2L10 21l-2.3-7L1 12l6.7-2ZM19 2v6M16 5h6",
    "link": "M9 12l6-6a4 4 0 1 1 6 6l-8 8A6 6 0 1 1 5 12l9-9m3 6-8 8a2 2 0 1 1-3-3l7-7",
    "copy": "M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2ZM15 5V4q0-1-1-1H5q-2 0-2 2v9q0 2 2 2",
    "shield": "M12 2l8 4v6q0 6-8 10-8-4-8-10V6ZM8 12l3 3 5-6",
    "refresh": "M20 10a8 8 0 0 0-14-4L3 9m0-6v6h6M4 14a8 8 0 0 0 14 4l3-3m0 6v-6h-6",
    "update": "M12 3v12m-5-5 5 5 5-5M4 16v3q0 1 2 1h12q2 0 2-1v-3",
    "layers": "M12 3 2 8l10 5 10-5ZM2 12l10 5 10-5M2 16l10 5 10-5",
    "terminal": "M5 6l6 6-6 6m7 0h7",
    "plug": "M9 3v5M15 3v5M5 8h14M7 8v4a5 5 0 0 0 10 0V8M12 17v4",
    "file": "M5 4q0-2 2-2h7l5 5v13q0 2-2 2H7q-2 0-2-2ZM14 2v6h5M9 12h6M9 16h6",
    "open": "M14 3h7v7M20 4l-9 9M10 5H5q-2 0-2 2v12q0 2 2 2h12q2 0 2-2v-5",
    "edit": "M14 5l5 5M4 15 16 3q1-1 2 0l3 3q1 1 0 2L9 20l-6 1Z",
    "monitor": "M5 4h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM9 21h6m-3-4v4",
    "database": "M4 6a8 3 0 1 0 16 0a8 3 0 1 0-16 0v12a8 3 0 1 0 16 0V6M4 12a8 3 0 1 0 16 0",
    "book": "M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14",
    "list": "M9 6h12M9 12h12M9 18h12M4 6h.1M4 12h.1M4 18h.1",
    "circle": "M18 12a6 6 0 1 1-12 0 6 6 0 1 1 12 0",
    "play": "M6 4v16l14-8Z",
}


@lru_cache(maxsize=350)
def art(name, size, color="", ratio=3):
    """Use the screen's own ratio when painting directly, so that thin lines stay sharp."""
    if name == "logo":
        svg = MARK
    else:
        ink = color or "#545C73"
        fill, stroke = (ink, "none") if name == "stop" else ("none", ink)
        svg = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
               f'<path fill="{fill}" stroke="{stroke}" stroke-width="1.8" stroke-linecap="round" '
               f'stroke-linejoin="round" d="{PATHS[name]}"/></svg>')
    side = round(size * ratio)
    out = QPixmap(side, side)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    out.setDevicePixelRatio(ratio)
    return out


def draw_art(painter, rect, name, size, color, align=Qt.AlignmentFlag.AlignCenter):
    """Align artwork to a rectangle. Unlike drawItemPixmap, this never crops what is larger than it."""
    spot = QStyle.alignedRect(Qt.LayoutDirection.LeftToRight, align, QSize(size, size), rect)
    painter.drawPixmap(spot.topLeft(), art(name, size, color, painter.device().devicePixelRatioF()))


class Picture(QLabel):
    def paintEvent(self, event):
        draw_art(QPainter(self), self.rect(), self.property("artname"), self.width(), tone(self.property("artcolor")))


def icon(name, size=18, color=None):
    result = QIcon(art(name, size, tone(color)))
    if name in PATHS:
        result.addPixmap(art(name, size, C.muted), QIcon.Mode.Disabled)
    return result


ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def brand_icon():
    result = QIcon()
    renderer = QSvgRenderer(MARK.encode())
    for n in ICON_SIZES:
        pm = QPixmap(n, n)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        renderer.render(p, QRectF(0, 0, n, n))
        p.end()
        result.addPixmap(pm)
    return result


def pic(name, size=20, color=None):
    """Artwork label. Pass a palette name as color so it follows theme changes."""
    w = Picture()
    w.setFixedSize(size, size)
    w.setProperty("artname", name)
    recolor(w, color)
    return w


def recolor(w, color=None):
    w.setProperty("artcolor", color)
    w.setPixmap(art(w.property("artname"), w.width(), tone(color)))


def symbol_color(w):
    return w.property("symbolColor") or {"primary": "on_primary", "send": "on_primary", "danger": "#ffffff"}.get(w.objectName())


def symbol_icon(w):
    return icon(w.property("symbol"), w.iconSize().width(), symbol_color(w))


def tint_titlebar(window, color):
    """Continue the page color into the native Windows 11 caption. Other systems keep theirs."""
    if sys.platform != "win32" or QApplication.platformName() != "windows":
        return
    import ctypes
    q = QColor(color)
    value = ctypes.c_uint32(q.red() | q.green() << 8 | q.blue() << 16)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(  # DWMWA_CAPTION_COLOR; unsupported builds return an error code
        ctypes.c_void_p(int(window.winId())), 35, ctypes.byref(value), 4)


def fit_window(w):
    w.setMinimumSize(935, 630)
    area = w.screen().availableGeometry()
    w.resize(min(1280, area.width() - 40), min(852, area.height() - 62))


class Dialog(QDialog):
    titlebar = "page"

    def showEvent(self, event):
        tint_titlebar(self, tone(self.titlebar))
        super().showEvent(event)


def popup(w):
    """Rounded popup surfaces need a transparent native window behind them."""
    w.setWindowFlags(w.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
    w.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    return w


class SubMenu(QMenu):
    """Place a child menu beside its parent, including near the screen edges."""

    GAP = 5

    def showEvent(self, event):
        super().showEvent(event)
        self.fit_screen()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.isVisible():
            self.fit_screen()

    def fit_screen(self):
        parent = self.parentWidget()
        screen = parent.screen()
        bounds = screen.availableGeometry().adjusted(4, 4, -4, -4)
        if self.height() > bounds.height():
            # Keep the last model reachable above the taskbar. Qt already scrolls
            # menus taller than the full screen.
            if self.sizeHint().height() > screen.geometry().height():
                self.setMaximumHeight(bounds.height())
            elif not self.styleSheet():
                self.setStyleSheet("QMenu::item { padding:5px 24px 5px 12px; }")
                self.resize(self.sizeHint())
        anchor = parent.geometry()
        right = bounds.right() - anchor.right() - self.GAP
        left = anchor.left() - bounds.left() - self.GAP
        if self.width() > max(left, right):
            self.setMaximumWidth(max(left, right))
        target = self.geometry()
        if self.width() <= right or right >= left:
            target.moveLeft(anchor.right() + 1 + self.GAP)
        else:
            target.moveRight(anchor.left() - 1 - self.GAP)
        # Align the first child row with the row that opened it when space permits.
        if self.actions():
            y = anchor.top() + parent.actionGeometry(self.menuAction()).top()
            y -= self.actionGeometry(self.actions()[0]).top()
            target.moveTop(max(bounds.top(), min(y, bounds.bottom() - self.height() + 1)))
        self.move(target.topLeft())


class ActivityRing(QWidget):
    """Only animate the visible page. A decision freezes the ring on amber."""
    def __init__(self):
        super().__init__()
        self.setFixedSize(16, 16)
        self.setProperty("artcolor", "muted")
        self.angle = 0
        self.service = None
        self.spinning = self.waiting = False
        self.timer = QTimer(self)
        self.timer.setInterval(80)
        self.timer.timeout.connect(self.advance)

    def set_service(self, provider):
        self.service = provider
        self.update()

    def set_state(self, spinning, waiting):
        self.spinning, self.waiting = spinning, waiting
        self.sync()

    def showEvent(self, event):
        super().showEvent(event)
        self.sync()

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def sync(self):
        if self.isVisible() and self.spinning and not self.waiting:
            if not self.timer.isActive():
                self.timer.start()
        else:
            self.timer.stop()
        self.update()

    def advance(self):
        self.angle = (self.angle + 24) % 360
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(QRectF(self.rect()).center())
        if self.waiting:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(C.waiting))
            painter.drawEllipse(QPointF(), 4, 4)
            return
        ring = QRectF(-5, -5, 10, 10)
        painter.setPen(QPen(QColor(C.line), 1.8))
        painter.drawEllipse(ring)
        arc = QPen(QColor(tone(self.service, "muted")), 1.8)
        arc.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(arc)
        painter.drawArc(ring, -self.angle * 16, 126 * 16 if self.spinning else 360 * 16)


class Elided(QLabel):
    """One line that fades out at the edge of its column and slides by to show the rest under the pointer."""
    FADE = 18  # px
    SPEED = 30  # px per second
    WAIT = 400  # ms

    def __init__(self, text="", role="normal", driver=None):
        super().__init__()
        self.offset, self.over = 0.0, False
        self.wait = self.slide = None  # most lines never move
        self.setObjectName(role)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        if driver:  # a row moves its title while the pointer is anywhere on the row
            driver.installEventFilter(self)
        self.driven = bool(driver)
        self.set_full(text)

    def set_full(self, text):
        self.full = text
        self.setAccessibleName(text)
        shown = " ".join(str(text).split("\n"))
        if shown != self.text():
            self.setText(shown)
            self.rewind()

    def hidden_width(self):
        self.ensurePolished()
        return max(0, self.fontMetrics().horizontalAdvance(self.text()) - self.contentsRect().width())

    def rewind(self):
        if self.slide:
            self.slide.stop()
        self.offset = 0.0
        self.update()
        if self.over:
            if not self.wait:
                self.wait = QTimer(self)
                self.wait.setSingleShot(True)
                self.wait.setInterval(self.WAIT)
                self.wait.timeout.connect(self.start)
            self.wait.start()

    def start(self):
        end = self.hidden_width()
        if self.over and end > self.offset:
            if not self.slide:
                self.slide = QVariantAnimation(self)
                self.slide.valueChanged.connect(self.move_text)
            self.slide.setStartValue(float(self.offset))
            self.slide.setEndValue(float(end))
            self.slide.setDuration(round((end - self.offset) / self.SPEED * 1000))
            self.slide.start()

    def move_text(self, value):
        self.offset = value
        self.update()

    def hover(self, over):
        if self.over != over:
            self.over = over
            if self.wait:
                self.wait.stop()
            self.rewind()

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Type.Enter, QEvent.Type.Leave, QEvent.Type.Hide):
            self.hover(event.type() == QEvent.Type.Enter)
        return False

    def enterEvent(self, event):
        super().enterEvent(event)
        if not self.driven:
            self.hover(True)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if not self.driven:
            self.hover(False)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.hover(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.offset = min(self.offset, float(self.hidden_width()))
        if self.slide and self.slide.state() == QVariantAnimation.State.Running:
            self.slide.stop()
            self.start()  # the column became wider or narrower on the way

    def paintEvent(self, event):
        rest = self.hidden_width()
        if not rest:
            super().paintEvent(event)
            return
        area = QRectF(self.contentsRect())
        ink = self.palette().color(self.foregroundRole())
        clear = QColor(ink)
        clear.setAlpha(0)
        edge = min(.5, self.FADE / max(1.0, area.width()))
        shade = QLinearGradient(area.topLeft(), area.topRight())
        shade.setColorAt(0, clear if self.offset else ink)
        shade.setColorAt(edge, ink)
        shade.setColorAt(1 - edge, ink)
        shade.setColorAt(1, clear if self.offset < rest else ink)
        painter = QPainter(self)
        painter.setClipRect(area)
        painter.setPen(QPen(QBrush(shade), 1))
        painter.drawText(area.adjusted(-self.offset, 0, rest + 2, 0),
                         Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextSingleLine, self.text())


def label(text, role="normal", wrap=False):
    w = QLabel()
    w.setObjectName(role)
    w.setTextFormat(Qt.TextFormat.PlainText)
    bind(w, "text", text)
    if wrap:
        w.setWordWrap(True)
        w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
    return w


def service_label(provider, text=None, role="strong", wrap=False):
    """Text about one service, in that service's color."""
    w = label(LABELS.get(provider, "Nexus") if text is None else text, role, wrap)
    w.setProperty("service", provider)
    return w


class PathText(QTextBrowser):
    """Wrap unbroken folder names visually without inserting characters into copies."""
    def __init__(self, path, role="desc"):
        super().__init__()
        self.setObjectName(role)
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.document().setDocumentMargin(0)
        self.document().documentLayout().documentSizeChanged.connect(self.fit)
        self.setPlainText(path)
        self.fit()

    def fit(self):
        self.setFixedHeight(ceil(self.document().size().height()) + 2)

    def wheelEvent(self, event):
        event.ignore()  # Scroll the surrounding page.


def file_label(text, role="normal"):
    """Keep large lists lightweight. A long unbroken name needs true wrapping."""
    metrics = QFontMetricsF(QApplication.font())
    if any(metrics.horizontalAdvance(word) > metrics.averageCharWidth() * 24 for word in text.split()):
        return PathText(text, role)
    return label(text, role, True)


class KeyboardFocus:
    """Keep real focus for shortcuts, but show focus rings only for keyboard navigation."""

    def _show_keyboard_focus(self, show):
        if bool(self.property("keyboardFocus")) != show:
            self.setProperty("keyboardFocus", show)
            restyle(self)

    def focusInEvent(self, event):
        reason = event.reason()
        if reason not in (Qt.FocusReason.PopupFocusReason, Qt.FocusReason.ActiveWindowFocusReason):
            self._show_keyboard_focus(reason in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason,
                                                 Qt.FocusReason.ShortcutFocusReason))
        super().focusInEvent(event)

    def mousePressEvent(self, event):
        # Clicking the already focused control does not send another FocusIn.
        self._show_keyboard_focus(False)
        super().mousePressEvent(event)

    def has_keyboard_focus(self):
        return self.hasFocus() and bool(self.property("keyboardFocus"))


class Button(KeyboardFocus, QPushButton):
    """The style centers the icon and label. Navigation rows set text-align in the sheet."""
    def mouseDoubleClickEvent(self, event):
        # The first click may already have replaced this button or the request it decides.
        event.accept()

    def paintEvent(self, event):
        if self.text().strip() or self.icon().isNull() or not self.property("symbol"):
            super().paintEvent(event)
            return
        # The style places an icon on whole units, which leaves it off center whenever the space around it is odd.
        # Count in pixels of the screen instead, and let the artwork take up the one that cannot be split.
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.icon = QIcon()
        painter = QStylePainter(self)
        painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
        ratio = self.devicePixelRatioF()
        width, height = round(self.width() * ratio), round(self.height() * ratio)
        side = round(self.iconSize().width() * ratio)
        side += (width - side) % 2
        color = tone(symbol_color(self)) if self.isEnabled() else C.muted
        painter.drawPixmap(QPointF((width - side) / 2 / ratio, (height - side) // 2 / ratio),
                           art(self.property("symbol"), side / ratio, color, ratio))


def button(text="", style="soft", symbol=None, name="", size=17, color=None):
    """``name`` is what a screen reader says when the button has no text of its own or needs more of it."""
    w = Button()
    bind(w, "text", text, pad=bool(symbol))
    w.setObjectName(style)
    w.setCursor(Qt.CursorShape.PointingHandCursor)
    w.setAutoDefault(False)
    if symbol:
        w.setProperty("symbol", symbol)
        w.setProperty("symbolColor", color)
        w.setIconSize(QSize(size, size))
        w.setIcon(symbol_icon(w))
    if name:
        bind(w, "accessibleName", name)
    if not text and symbol:
        w.setFixedSize(34, 34)
    elif style in ("outline", "primary", "danger", "deny"):
        w.setMinimumHeight(36)
    elif style in ("flat", "active", "link", "project"):
        w.setMinimumHeight(32)
    return w


def frame(role="card"):
    w = QFrame()
    w.setObjectName(role)
    w.setFrameShape(QFrame.Shape.NoFrame)
    return w


def box(parent=None, margin=0, spacing=0, horizontal=False):
    lay = (QHBoxLayout if horizontal else QVBoxLayout)(parent)
    lay.setContentsMargins(*((margin,) * 4 if isinstance(margin, int) else margin))
    lay.setSpacing(spacing)
    return lay


def row(parent=None, margin=0, spacing=0):
    return box(parent, margin, spacing, True)


class Page(QWidget):
    """Scrolled content. Wrapped labels must report their height at the real width, not a narrow guess."""
    def minimumSizeHint(self):
        return QSize(super().minimumSizeHint().width(), 0)


def scroll(content):
    area = QScrollArea()
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(content)
    return area


class Switch(KeyboardFocus, QAbstractButton):
    def __init__(self, title="", checked=False):
        super().__init__()
        self.setFixedSize(40, 24)
        self.setAccessibleName(title)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if not self.isEnabled():
            p.setOpacity(.45)
        p.setBrush(QColor(C.primary if self.isChecked() else C.switch))
        p.drawRoundedRect(QRectF(3, 3, 34, 18), 9, 9)
        p.setBrush(QColor(C.on_primary if self.isChecked() else "#ffffff"))
        p.drawEllipse(QPointF(26 if self.isChecked() else 14, 12), 7, 7)
        if self.has_keyboard_focus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(C.focus), 1.4))
            p.drawRoundedRect(QRectF(.8, .8, 38.4, 22.4), 11.2, 11.2)


def plain_key(event):
    """A key without Ctrl, Alt or Shift. The number pad reports a modifier of its own."""
    return not event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier


class Combo(KeyboardFocus, QComboBox):
    # The chevron occupies the central eight units of the 14-unit artwork.
    ARROW = 8
    GAP = 7
    INSET = 10
    RESERVED = 2 * INSET + GAP + ARROW

    def __init__(self, items=(), selected=None, compact=False):
        super().__init__()
        self.compact = compact
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumHeight(32 if compact else 36)
        self.setObjectName("compact" if compact else "option")
        if compact:
            self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(4)
        self.setMaxVisibleItems(13)
        self.setItemDelegate(QStyledItemDelegate(self))  # The default one ignores item styling.
        popup(self.view().window())
        self.set_items(items, selected)

    def display_text(self):
        return self.currentText()

    def service(self):
        """The service this selection belongs to, if the control is about services."""
        return None

    def warning_width(self):
        return self.fontMetrics().height() + self.GAP if self.property("fullAccess") else 0

    def sizeHint(self):
        if not self.compact:
            return super().sizeHint()
        width = ceil(QFontMetricsF(self.font(), self).horizontalAdvance(self.display_text()))
        return QSize(width + self.RESERVED + self.warning_width(), self.minimumHeight())

    def fit_label(self, limit):
        self.ensurePolished()
        self.setMaximumWidth(limit)
        self.updateGeometry()
        self.adjustSize()

    def set_items(self, items, selected):
        self.blockSignals(True)
        self.clear()
        for key, name in items:
            self.addItem(name, key)
        self.pick(selected)
        self.blockSignals(False)

    def pick(self, key):
        for i in range(self.count()):
            if self.itemData(i) == key:
                self.setCurrentIndex(i)
                return
        self.setCurrentIndex(0 if self.count() else -1)

    def showPopup(self):
        # Compact controls still show whole choices when opened.
        wide = max((self.fontMetrics().horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        self.view().setMinimumWidth(max(self.width(), min(420, wide + 48)))
        super().showPopup()

    def wheelEvent(self, event):
        event.ignore()

    def paintEvent(self, event):
        p = QStylePainter(self)
        opt = QStyleOptionComboBox()
        self.initStyleOption(opt)
        p.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, opt)
        center = Qt.AlignmentFlag.AlignCenter
        middle = Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft
        metrics = self.fontMetrics()
        leading = self.warning_width()
        text = metrics.elidedText(opt.currentText, Qt.TextElideMode.ElideRight,
                                  max(0, self.width() - self.RESERVED - leading))
        group = self.rect().adjusted(self.INSET, 0, -self.INSET, 0)
        if self.compact:
            # The warning, label and chevron are centered as one group.
            width = leading + metrics.horizontalAdvance(text) + self.GAP + self.ARROW
            group = QStyle.alignedRect(self.layoutDirection(), center, QSize(width, self.height()), self.rect())
        active = opt.state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_On)
        color = C.bad if leading else C.sub if self.compact and not active else C.text
        if self.service():
            color = tone(self.service() + "_text")
        if leading:
            draw_art(p, group, "warning", metrics.height(), C.bad, middle)
        p.setPen(QColor(color if self.isEnabled() or leading else C.muted))
        # Center the letters themselves. The font's line box has more room above them and would leave the arrow high.
        letters = QFontMetricsF(self.font(), self).tightBoundingRect("가")
        # Glyphs sit on whole device pixels. Rounding the baseline up instead of down keeps them level with the arrow.
        ratio = self.devicePixelRatioF()
        base = ceil((QRectF(group).center().y() - letters.center().y()) * ratio - .01) / ratio
        p.drawText(QPointF(group.left() + leading, base), text)
        arrow = QStyle.alignedRect(self.layoutDirection(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                                   QSize(self.ARROW, self.height()), group)
        draw_art(p, arrow, "down", 14, C.sub if self.isEnabled() else C.edge)


class Spin(QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        ink = C.sub if self.isEnabled() else C.edge
        side = self.rect().adjusted(self.width() - 21, 0, -9, 0)
        half = self.height() // 2
        draw_art(p, side.adjusted(0, 2, 0, -half), "up", 12, ink)
        draw_art(p, side.adjusted(0, half, 0, -2), "down", 12, ink)


def apply_style(app, theme="light"):
    hints = app.styleHints()
    scheme = {"dark": Qt.ColorScheme.Dark, "light": Qt.ColorScheme.Light}.get(theme, Qt.ColorScheme.Unknown)
    if hasattr(hints, "setColorScheme"):  # Native captions and system dialogs match the chosen theme.
        hints.setColorScheme(scheme)
    dark = theme == "dark" or (theme == "system" and hints.colorScheme() == Qt.ColorScheme.Dark)
    C.set(dark)
    app.setStyle("Fusion")
    font = QFont()
    font.setFamilies(["Segoe UI Variable Text", "Noto Sans KR", "Malgun Gothic"])
    font.setPixelSize(14)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    pal = app.palette()
    for k, color in {"Window": C.page, "Base": C.panel, "AlternateBase": C.alt, "WindowText": C.text,
                     "Text": C.text, "Button": C.panel, "ButtonText": C.text, "PlaceholderText": C.muted,
                     "Highlight": C.select, "HighlightedText": C.text, "Link": C.link}.items():
        pal.setColor(getattr(QPalette.ColorRole, k), QColor(color))
    app.setPalette(pal)
    app.setStyleSheet(sheet())
    for widget in app.allWidgets():
        if isinstance(widget, QLabel) and widget.property("artname"):
            recolor(widget, widget.property("artcolor"))
        if isinstance(widget, QPushButton) and widget.property("symbol") and not widget.icon().isNull():
            widget.setIcon(symbol_icon(widget))
        if hasattr(widget, "titlebar") and widget.isVisible():
            tint_titlebar(widget, tone(widget.titlebar))
        widget.update()


def set_role(w, name):
    w.setObjectName(name)
    if w.property("symbol"):
        w.setIcon(symbol_icon(w))
    restyle(w)


def restyle(w):
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def line(side=False):
    w = frame("navline" if side else "hr")
    w.setFixedHeight(1)
    return w


def wipe(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            wipe(item.layout())
