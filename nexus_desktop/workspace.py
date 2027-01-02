"""Native workspace layout. No web server or embedded browser."""
from __future__ import annotations

import ctypes
import math
from pathlib import Path
import threading
import time

from PySide6.QtCore import QEasingCurve, QEvent, QPoint, QPropertyAnimation, Qt, QTimer, QUrl, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter, QPixmap, QRegion, QShortcut
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QGraphicsOpacityEffect, QLabel, QLineEdit, QMainWindow, QMenu, QSizePolicy, QStackedWidget, QWidget,
)

from nexus_desktop.locales.interface import bind, joined, tagged, ui
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.planner import PlanError
from nexus_terminal.providers import LABELS
from nexus_terminal.sessions import InvalidRecord
from nexus_terminal.steps import COMMAND, EDIT, PLAN, READ, RUNNING, SEARCH, THINK, WEB
from nexus_terminal.textutil import one_line, trim_message
from . import __version__, phrases
from .locales.notifications import notice
from . import modes
from .messages import Messages
from .question_ui import ChoicePanel
from .visuals import (C, EDGE, GUTTER, ActivityRing, Elided, Mark, box, button, fit_window, frame, icon, label, line, pic, popup, restyle, row,
                      scroll, service_label, set_role, tint_titlebar, tone, wipe)
from .engine import Archive, effort_label, preferences, same_choice, strings
from .recent import RecentList
from .timeline import Draft, HelperWork, PlanView, TurnFold, Work
from .details import Activity
from .widgets import Composer, Queue, Reply, Request, TextView, Voice, message, typing_in
from .usage_panel import UsagePanel
from .role_panel import RolePanel
from .settings import AGENTS

CENTER = Qt.AlignmentFlag.AlignHCenter
HOME = "https://github.com/do-hyng/Nexus"
SAVE_AGAIN = 5_000  # ms until a choice that could not be stored is written once more
PAD = 16  # the margin of a chat on the left, on the right and below
COLUMN = 730  # the first screen stays in the middle, and a conversation takes the whole page
# What Antigravity names beside its star while a step runs.
DOING = {READ: "read", SEARCH: "read", EDIT: "write", COMMAND: "command", WEB: "web"}


class About(QLabel):
    """Who makes Nexus and where to read more, at the foot of an empty chat."""
    def __init__(self):
        super().__init__()
        self.setObjectName("about")
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setAlignment(CENTER)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard)
        self.linkActivated.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        self.write()

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        self.setSelection(0, 0)  # a clicked link would keep a dashed box; the keyboard still shows one

    def write(self):
        """Again after a change of language or theme: a link keeps the color it was written with."""
        def link(text, page=""):
            return f'<a href="{HOME}{page}" style="color:{C.muted}">{text}</a>'

        about = ("<b>Nexus</b>", ui("버전: {version}", version=__version__), ui("제작: {name}", name="do-hyng"),
                 link(HOME.removeprefix("https://")))
        more = (link(ui("사용 가이드"), "/blob/main/" + ui("nexus_desktop/README.ko.md")), link(ui("변경 내역"), "/releases"),
                link(ui("보안 안내"), "/blob/main/SECURITY.md"), link(ui("라이선스"), "/blob/main/LICENSE.md"))
        self.setText("<br>".join("&nbsp; | &nbsp;".join(line) for line in (about, more)))


class ChoiceWriter:
    """Stores what was picked for a chat, and knows what is not stored yet.

    A failed write is repeated, also when the user has moved on to another chat. It then only replaces
    what this window last saw on disk: a value that differs was picked in another window since.
    """
    def __init__(self, host):
        self.host, self.lock = host, threading.Lock()  # the lock is only for worker threads
        self.stored = {}  # by chat: what this window saw on disk, or None when it could not read it
        self.deferred = {}  # a sealed row for a first open without any known baseline
        self.wanted = {}  # by chat: where it goes, all choices, and a mark for each one not known to be stored
        # A mark is a list. A worker fills it as soon as that pick is stored or given up, before the window hears of it.
        self.failed = set()

    def baseline(self, sid):
        if sid in self.deferred:
            try:
                previous = self.deferred[sid]()
            except InvalidRecord:
                previous = None  # it was damaged as well, so nobody will ever know what it held
            if isinstance(previous, dict):
                self.stored[sid] = {**previous, **(self.stored.get(sid) or {})}
            del self.deferred[sid]

    def expected(self, sid, choices, names):
        """The disk values an older pick may still replace, on retry or on reopening.

        Without any baseline, a delayed permission must not supersede a more restrictive
        choice. Only an explicit read-only pick can safely replace any permission."""
        known = self.stored.get(sid)
        if known is not None:
            return {name: known.get(name) for name in names}
        return {"access": None} if "access" in names and choices["access"] != "read" else {}

    def write(self, archive, sid, choices, picked, repair=()):
        """``picked`` names what was just changed. Earlier ones that are not stored yet go along.

        ``repair`` names what could not be used as it was stored. Whoever has replaced it since was faster."""
        prior = self.wanted.get(sid)
        marks = {name: mark for name, mark in prior[2].items() if not mark} if prior else {}
        if marks:
            # Opening with temporary read-only access must not replace a pending permission.
            choices = {**choices, **{k: prior[1][k] for k in marks if k not in picked}}
        marks.update((name, []) for name in (*picked, *repair))
        if marks:
            self.wanted[sid] = archive, choices, marks
            self.submit(sid, picked)

    def submit(self, sid, picked=(), again=True):
        archive, choices, marks = self.wanted[sid]

        def action():
            with self.lock:
                left = {name: mark for name, mark in marks.items() if not mark}
                if not left:
                    return
                self.baseline(sid)
                if self.stored.get(sid, {}) is None and "access" in picked and choices["access"] not in (None, "read"):
                    # The first read failed. Capture a baseline now, before this write might fail too.
                    previous = Archive.choices(archive, sid=sid, fallback=False)
                    if previous is not None:
                        self.stored[sid] = previous
                seen = self.expected(sid, choices, left.keys() - picked)
                self.stored[sid] = archive.keep_choices(sid, choices, left, seen)
                for mark in left.values():
                    mark.append(True)

        def done(_, error):
            if error:
                self.failed.add(sid)
                self.host.show_error(_, error)
                if again:
                    QTimer.singleShot(SAVE_AGAIN, self.host, lambda: self.repeat(sid))
            elif sid in self.wanted:
                where, latest, left = self.wanted[sid]
                self.settle(sid, where, latest, {name: mark for name, mark in left.items() if marks.get(name) is not mark})

        return self.host.bus.submit(action, done)

    def settle(self, sid, archive, choices, marks):
        if marks:
            self.wanted[sid] = archive, choices, marks
        else:
            self.wanted.pop(sid, None)
            self.failed.discard(sid)

    def repeat(self, sid):
        if sid in self.wanted:
            self.submit(sid, again=False)

    def pending(self):
        # Workers set marks before their Qt callbacks arrive. Those callbacks cannot run
        # while the window is waiting for its final writes.
        return [sid for sid, (_, _, marks) in self.wanted.items() if any(not mark for mark in marks.values())]

    def flush(self):
        """Retry after earlier writes on the same queue. Keep newer choices made elsewhere."""
        return [self.submit(sid, again=False) for sid in self.pending()]

    def read(self, session):
        """The choices of a chat that opens. What was picked here counts, also while it is not stored yet."""
        sid = session.journal.sid
        with self.lock:
            known = self.stored.get(sid) or {}
            waiting = self.wanted.get(sid)  # only the window changes this, so a worker looks once
            # A row seen only after an unsaved change cannot be its original baseline.
            defer = None if waiting or "model" in known else self.deferred
            found = Archive.choices(session, fallback=False, deferred=defer)
            if found is None and not waiting:
                found = Archive.choices(session, fallback=False, deferred=defer)
            if found is not None and waiting:
                try:
                    self.baseline(sid)
                except ConfigError:
                    found = None
            session.choices_unread = found is None
            if found is None:
                # A failed read says nothing about concurrent edits. Leave all pending marks and
                # their baselines intact. Never restore wider permissions from unverified data.
                # An effort belongs to the selected model, which may differ from the last turn's.
                self.stored.setdefault(sid, None)
                source = waiting[1] if waiting and any(not m for m in waiting[2].values()) else known
                return {**source, "access": "read"}
            seen = self.expected(sid, waiting[1], waiting[2]) if waiting else {}
            self.deferred.pop(sid, None)
            self.stored[sid] = found
            if not waiting:
                return found
            left = {name: mark for name, mark in waiting[2].items()
                    if not mark and (name not in seen or same_choice(name, found.get(name), seen[name]))}
            for name in waiting[2].keys() - left.keys():
                waiting[2][name].append(True)  # the window drops it with the next result
            return {**waiting[1], **found, **{name: waiting[1][name] for name in left}} if left else found


class DeletionNotice(QFrame):
    """A single, restartable confirmation. Errors keep their own persistent banner."""
    dismissed = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("deletion")
        self.setFixedHeight(40)
        bar = row(self, (14, 4, 6, 4), 9)
        bar.addWidget(pic("trash", 17, "bad"))
        self.message = label("", "bad")
        bar.addWidget(self.message, 1)
        self.close_button = button("", "icon", "close", ui("삭제 알림 닫기"), 15, "bad")
        self.close_button.setFixedSize(30, 30)
        self.close_button.clicked.connect(self.dismiss)
        bar.addWidget(self.close_button)
        self.effect = None
        self.fade = QPropertyAnimation(self)
        self.fade.setDuration(380)
        self.fade.setEasingCurve(QEasingCurve.Type.InOutSine)
        self.fade.setStartValue(1.0)
        self.fade.setEndValue(0.0)
        self.fade.finished.connect(self.dismiss)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.fade.start)
        self.hide()

    def display(self, text):
        self.fade.stop()
        if self.effect is None:  # not for every chat: Qt has failed while making one
            self.effect = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self.effect)
            self.fade.setTargetObject(self.effect)
            self.fade.setPropertyName(b"opacity")
        self.effect.setOpacity(1)
        self.message.setText(text)
        self.setAccessibleName(text)
        self.show()
        self.timer.start(3500)

    def dismiss(self):
        self.timer.stop()
        self.fade.stop()
        self.hide()
        self.dismissed.emit()



def animated():
    """Windows has a switch for animations."""
    shown = ctypes.c_int(1)
    if hasattr(ctypes, "windll"):
        ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(shown), 0)  # SPI_GETCLIENTAREAANIMATION
    return bool(shown.value)


class Opening(QWidget):
    """The first message opens the conversation. The input slides from the middle down to its place and widens on the way,
    and above it the conversation comes up through the greeting. Made before anything moves."""
    TIME = 450

    def __init__(self, page):
        super().__init__(page)
        self.page = page
        place, scale = page.composer.geometry(), self.devicePixelRatioF()
        self.side, self.below = place.x(), page.height() - PAD - place.y() - place.height()
        self.corner = page.start.pos()
        self.greeting = QPixmap(page.start.size() * scale)
        self.greeting.setDevicePixelRatio(scale)
        self.greeting.fill(Qt.GlobalColor.transparent)
        page.start.render(self.greeting, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.hide()
        self.way = QVariantAnimation(self)
        self.way.setDuration(self.TIME)
        self.way.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.way.setStartValue(0.0)
        self.way.setEndValue(1.0)
        self.way.valueChanged.connect(self.move_on)
        self.way.finished.connect(self.finish)

    def begin(self):
        self.page.opening = self
        self.move_on(0.0)
        self.show()
        self.raise_()
        self.way.start()

    def move_on(self, done):
        page = self.page
        page.set_side(round(PAD + (self.side - PAD) * (1 - done)))
        page.footer.setFixedHeight(round(self.below * (1 - done)))
        page.layout().activate()
        self.setGeometry(page.thread_area.geometry())
        self.update()

    def paintEvent(self, event):
        painter, done = QPainter(self), self.way.currentValue()
        painter.setOpacity(1 - done)
        painter.fillRect(self.rect(), QColor(C.page))
        painter.setOpacity(max(0, 1 - 2 * done))  # gone before the conversation can be read through it
        painter.drawPixmap(self.corner - self.pos(), self.greeting)

    def finish(self):
        """At the end, or earlier when the message comes back."""
        self.way.stop()
        self.page.opening = None
        self.page.fit_width()
        self.page.footer.setMinimumHeight(0)
        self.page.footer.setMaximumHeight(16_777_215)
        self.hide()
        self.deleteLater()


class Transcript(QWidget):
    pressed = Signal()

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        if self.hasHeightForWidth():
            size.setHeight(0)  # The scroll area measures wrapped labels at the actual width.
        return size

    def mousePressEvent(self, event):
        self.pressed.emit()
        event.accept()


class ConversationView(QWidget):
    """The transcript, editor, permission prompts and progress belong to one chat."""

    def build_chat(self):
        whole = box(self)
        self.activity = Activity()

        self.thread_view = Transcript()
        self.thread_body = box(self.thread_view, PAD, 14)
        self.end_thread()
        self.thread_area = scroll(self.thread_view)
        # Only a press that reached the background should focus the scroll area.
        self.thread_area.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.thread_view.pressed.connect(self.thread_area.setFocus)
        self.thread_area.hide()
        whole.addWidget(self.thread_area, 1)
        self.work = work = box(margin=(PAD, 0, PAD, PAD))
        whole.addLayout(work)
        self.jump = button(ui(" 최신 메시지"), "link", "down", ui("맨 아래로 이동"))
        self.jump.hide()
        work.addWidget(self.jump, 0, CENTER)
        bar = self.thread_area.verticalScrollBar()
        self.jump.clicked.connect(self.jump_to_end)
        # Showing the button changes the layout that just set the scrollbar range.
        self.jump_timer = QTimer(self, singleShot=True, interval=0)
        self.jump_timer.timeout.connect(self.show_jump)
        self.follow = True
        self.inside = 0  # How far the user scrolled into the open request.
        self.placing = False
        bar.valueChanged.connect(self.scroll_position)
        bar.rangeChanged.connect(self.keep_place)
        bar.installEventFilter(self)

        self.start = QWidget()
        self.start.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        intro = box(self.start)
        intro.addStretch()
        heading = row(spacing=13)
        heading.addStretch()
        self.emblem = pic("logo", 32)
        heading.addWidget(self.emblem)
        self.title = label(ui("어떤 작업을 시작할까요?"), "hero")
        heading.addWidget(self.title)
        heading.addStretch()
        intro.addLayout(heading)
        intro.addSpacing(18)
        self.opening = None
        self.start_index = work.count()
        work.addWidget(self.start, 4)
        self.notice = frame("alert")
        self.notice_sid = None
        error = row(self.notice, (15, 7, 7, 7), 6)
        self.notice_label = label("", "alertText", True)
        self.notice_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        error.addWidget(self.notice_label, 1)
        dismiss = button("", "icon", "close", ui("알림 닫기"), 15)
        dismiss.clicked.connect(lambda: self.tell())
        error.addWidget(dismiss)
        self.notice.hide()
        work.addWidget(self.notice)
        work.addSpacing(6)
        self.progress = QWidget()
        live = box(self.progress, (EDGE, 0, 6, 0), 4)
        status = row()
        live.addLayout(status)
        self.plan_view = PlanView()
        self.plan_view.hide()
        live.addWidget(self.plan_view)
        self.helpers = {}
        self.phase_icon = ActivityRing()
        status.addWidget(self.phase_icon)
        self.phase = Elided("", "accent", fit=True)
        status.addWidget(self.phase)
        self.elapsed = label("", "muted")
        self.elapsed.setContentsMargins(5, 0, 0, 0)
        status.addWidget(self.elapsed)
        status.addStretch()
        self.live_step = self.turn_start = None
        self.client = ""
        self.new_status(turn=True)
        self.work_panel = self.plan_step = self.draft_panel = None
        self.works = []
        self.choices = None
        self.resume = button(ui("중단된 단계 다시 시도"), "outline", "play", ui("중단된 작업 이어서 실행"), 14)
        self.resume.clicked.connect(self.retry)
        self.resume.hide()
        work.addWidget(self.resume, 0, CENTER)
        self.progress.hide()
        self.home_slot = box()
        self.home_slot.addWidget(self.progress)
        work.addLayout(self.home_slot)
        self.prompt = None
        self.stage_updates = []
        self.kept = self.sent_choice = self.seen_choice = None
        self.sent_roles = None
        self.repair = ()
        self.retry_target = None
        self.messages = Messages()
        self.received = set()  # follow-ups that the running task has taken, by their number in the inbox
        self.starts = {}  # the request of each turn
        self.permission_grants = {}
        self.composer = Composer()
        self.hint = self.composer.hint
        self.composer.submitted.connect(self.host.submit)
        self.composer.editor.hurried.connect(self.host.submit_now)
        self.composer.editor.recalled.connect(self.take_back)
        self.composer.access.activated.connect(self.host.select_session_access)
        self.composer.permission_list.picked.connect(self.host.set_session_access)
        self.composer.commands.requested.connect(self.host.run_command)
        self.composer.provider.opening.connect(self.host.refresh_catalogs)
        self.composer.effort.opening.connect(self.host.refresh_catalogs)
        self.composer.provider.refreshed.connect(self.refresh_efforts)
        self.composer.provider.currentIndexChanged.connect(lambda: self.refresh_efforts(switched=True))
        self.composer.service_change.connect(self.host.reset_model)
        # Only what the user does counts. Refreshing a list must not replace a choice.
        self.composer.provider.activated.connect(lambda _: self.model_picked())
        self.composer.effort.activated.connect(lambda _: self.model_picked())
        self.composer.editor.layout_changed.connect(self.fit_header)
        for popup in (self.composer.model_list, self.composer.permission_list):  # they are used from the input
            popup.opened.connect(self.show_input)
            popup.closed.connect(self.swap_input)
        self.swap = QTimer(self)
        self.swap.setSingleShot(True)
        self.swap.timeout.connect(self.swap_input)
        self.answer_slot = box()
        work.addLayout(self.answer_slot)
        self.queue = Queue()
        work.addWidget(self.queue)
        work.addWidget(self.composer)
        self.footer = QWidget()
        foot = box(self.footer)
        foot.addStretch()
        self.about = About()
        foot.addWidget(self.about)
        self.deletion = DeletionNotice()
        self.deletion.dismissed.connect(self.show_footer)
        foot.addWidget(self.deletion)
        self.lower_index = work.count()
        work.addWidget(self.footer, 5)

    def eventFilter(self, watched, event):
        """The scroll bar lies in the right margin. Text keeps its width when it comes and goes."""
        if event.type() in (QEvent.Type.Show, QEvent.Type.Hide):
            shown = watched.isVisibleTo(self.thread_area)  # also true while another chat is open
            self.thread_body.setContentsMargins(PAD, PAD, PAD - min(PAD, watched.sizeHint().width()) * shown, PAD)
        return False

    def end_thread(self):
        """A decision always comes last, even if more messages arrive while it is open."""
        end = box(spacing=self.thread_body.spacing())
        self.thread_body.addLayout(end)
        self.thread_slot, self.question_slot, self.card_slot = slots = [box() for _ in range(3)]
        for slot in slots:
            end.addLayout(slot)
        self.thread_body.addStretch()

    def place_progress(self, inside):
        """Without a conversation, such as during an update, the status stays above the composer."""
        source, target = (self.home_slot, self.thread_slot) if inside else (self.thread_slot, self.home_slot)
        if target.indexOf(self.progress) < 0:
            # Explicit removal invalidates PySide's old QWidgetItem before Qt can reuse its address.
            source.removeWidget(self.progress)
            target.addWidget(self.progress)

    @property
    def cfg(self):
        return self.host.cfg

    @property
    def closing(self):
        return self.host.closing

    @property
    def foreground(self):
        return self is getattr(self.host, "chat", None)

    def focus_editor(self, fallback=None, *, navigate=False, asking=False):
        """Navigation takes focus now. A later callback respects where the user has moved since."""
        if (not self.foreground or self.closing or QApplication.activePopupWidget()
                or QApplication.activeModalWidget() or self.host.screens.currentIndex() != 0):
            return
        field = self.host.focusWidget()
        if not navigate and typing_in(field) and not (asking and field is self.composer.editor):
            return
        (fallback or self.field).setFocus()

    @property
    def field(self):
        """Where the keys belong: to the input, or to the question in its place."""
        return self.choices.target() if self.choices and self.composer.surface.isHidden() else self.composer.editor

    def arrange(self):
        if self.foreground:
            self.host.arrange()

    def model_choice(self):
        return self.composer.provider.choice(), self.composer.effort.currentData()

    def model_picked(self):
        before, self.seen_choice = self.seen_choice, self.model_choice()
        (service, model), effort = self.seen_choice
        if before and before[0] != (service, model):
            self.note_choice("model", self.composer.provider.currentText() if service or model else None)
        elif before and before[1] != effort:
            self.note_choice("effort", effort)
        self.keep_choices()
        self.show_waiting()
        self.adjust_hint()

    def note_choice(self, kind, value):
        """Leave a line about a changed setting. It is stored with the chat and never sent."""
        if not self.active_id:
            return  # before the first message nothing has changed yet
        picked = {"kind": kind, "value": value}
        self.show_choice(picked)
        if self.state == "running" and not self.compacting:
            self.session.chat_events.append((len(self.session.capture), "picked", picked))
        else:
            self.session.picks.append(picked)

    def show_choice(self, picked):
        kind, value = picked.get("kind"), picked.get("value")
        if kind == "access" and value in modes.ACCESS_NAMES:
            text = ui("{value} 권한으로 전환됨", value=ui(modes.ACCESS_NAMES[value]))
        elif kind == "model" and (value is None or isinstance(value, str)):
            text = ui("Nexus 모드로 전환됨") if value is None else ui("{value} 모델로 전환됨", value=value)
        elif kind == "effort" and (value is None or isinstance(value, str)):
            text = ui("{value} 추론으로 전환됨", value=ui("자동") if value is None else effort_label(value))
        elif kind == "account":
            text = ui("로그인한 계정이 바뀌어 지금 계정으로 이어 갑니다.")
        elif kind == "compact":
            self.compacted_marker(value)
            return
        else:
            return
        self.app_line(text)

    def routing(self):
        m = self.messages
        m.phase, m.compact, m.closing = self.state, self.compacting, self.closing
        m.approval = self.prompt is not None
        m.question = self.choices is not None
        # Before launch a changed permission reauthorizes this very task. Afterwards it is for the next turn.
        access = self.session.next_access or self.session.access
        planned = self.session.planned_mode
        # A new message cannot reach three independent participants at the same instant.
        meeting = self.sent_choice and self.sent_choice[0] == team.MEETING
        m.same = not meeting and not self.other_model() and (self.state in ("planning", "queued") or planned is None
                                             or access.mode(self.cfg, self.session.cwd) == planned)
        return m

    @property
    def adding(self):
        return bool(self.messages.storing)

    @property
    def accept(self):
        return self.messages.gate == "open"

    @accept.setter
    def accept(self, value):
        self.messages.gate = "open" if value else "closed"

    @property
    def handing_over(self):
        return self.messages.handing_over

    def reserves(self):
        return self.routing().route("x") in ("early", "wait")

    def changed_roles(self):
        return (self.sent_roles is not None and not team.direct_choice(*self.sent_choice[0])
                and self.session.assignments(self.cfg) != self.sent_roles)

    def other_model(self):
        choice = self.model_choice()
        if self.sent_choice not in (None, choice) or self.changed_roles():
            return True
        if self.retry_target is None:
            return False
        # Reuse the planner with the displayed catalog. Never query a CLI on the UI thread.
        (provider, model), effort = choice
        try:
            target = team.main_target(self.cfg, self.session.enabled(self.cfg),
                                      lambda name: self.host.catalogs.get(name) or getattr(
                                          self.session._catalogs.get(name), "models", []),
                                      provider=provider, model=model, effort=effort)
        except PlanError:
            return True  # keep it separate until the next plan can verify the selection
        return target != self.retry_target

    def next_client(self):
        access = self.session.next_access or self.session.access
        name = self.composer.provider.service()
        mode = access.override or self.composer.access.currentData() or "auto"
        return joined([LABELS.get(name, ui("자동")), ui(modes.ACCESS_NAMES[mode])])

    def show_waiting(self):
        m = self.routing()
        self.queue.hold(m.held, preferences(self.cfg)["font_size"])
        self.composer.editor.holding = m.can_recall

    def take_back(self, *, abort=False):
        self.apply_message(*self.routing().recall(abort=abort))

    def give_back(self, text):
        """Unsent words return to the input, in front of what was typed since."""
        if text:
            self.typing = True  # Returning a draft after Stop must not start the client again.
            self.composer.editor.give_back(text)

    def picked_choices(self):
        model, effort = self.model_choice()
        return {"model": list(model), "effort": effort, "access": (self.session.next_access or self.session.access).override}

    def opened(self):
        """What the chat was opened with is what is stored. Only a later pick is written."""
        self.kept = self.session.journal.sid, self.picked_choices()
        # Replace a damaged or invalid permission, but never store a temporary fallback.
        self.repair = ("access",) if self.session.access_lost and not self.session.choices_unread else ()

    def keep_choices(self, *, save_access=False):
        """Reopening a chat brings back its model, effort and permission, also when no message followed."""
        session = self.session
        sid = session.journal.sid
        if not self.active_id or self.active_id != sid or self.state == "loading":
            return
        picked = self.picked_choices()
        known = self.kept[1] if self.kept and self.kept[0] == sid else {}
        changed = [name for name, value in picked.items() if name not in known or known[name] != value]
        if save_access and "access" not in changed:
            changed.append("access")
        repair, self.repair = [name for name in self.repair if name not in changed], ()
        self.kept = sid, picked
        self.host.choice_writer.write(Archive(self.host.store.path, session.cwd), sid,
                                      {**picked, "access": (session.next_access or session.access).stored()}, changed, repair)

    def refresh_access(self):
        self.composer.access.populate(modes.mode_for(self), modes.default_for(self))
        self.show_waiting()
        self.adjust_hint()

    def can_choose_access(self):
        return (not self.closing and not self.host.updating and not self.retired
                and self.state in ("idle", "planning", "queued", "running", "stopping"))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self.opening:
            self.fit_width()
        self.fit_editors()
        self.fit_header()  # The window resizes first, while this page still has its old height.

    def fit_header(self):
        if not hasattr(self, "about"):
            return
        room = self.height() - self.composer.minimumSizeHint().height() - 84
        if not self.notice.isHidden():
            room -= min(150, self.notice.sizeHint().height())
        if not self.progress.isHidden():
            room -= 48
        for part in (self.emblem, self.title):
            part.setVisible(room >= 68)

        self.about.setVisible(room >= 190 and self.thread_area.isHidden() and self.deletion.isHidden())

    def show_footer(self):
        self.hint.setVisible(not self.thread_area.isHidden())
        self.fit_header()

    def chat_end(self):
        """The end of the conversation, or the start of a request too tall to fit."""
        end = self.thread_area.verticalScrollBar().maximum()
        if self.prompt and self.thread_view.isAncestorOf(self.prompt):
            # A new message can briefly squeeze the card below its required height.
            height = self.prompt.heightForWidth(self.prompt.width())
            space = self.thread_area.viewport().height() - self.thread_body.contentsMargins().bottom() - 8
            end = max(0, end - max(0, height - space))
        return end

    def scroll_position(self, value):
        if self.placing:
            return
        start = self.chat_end()
        self.inside = max(0, value - start)
        target = self.thread_area.verticalScrollBar().maximum() if self.inside else start
        self.follow = target - value < 55
        self.jump_timer.start()

    def show_jump(self):
        bar = self.thread_area.verticalScrollBar()
        self.jump.setVisible((not self.follow or bar.maximum() - bar.value() >= 55) and not self.thread_area.isHidden())

    def keep_place(self):
        """A layout change can move the scrollbar without changing where the user was reading."""
        bar = self.thread_area.verticalScrollBar()
        start = self.chat_end()
        if self.inside:
            target = bar.maximum()
            position = start + self.inside
        else:
            target = start
            position = bar.value()
        self.placing = True
        bar.setValue(target if self.follow else min(position, target))
        self.placing = False
        if bar.value() == target:
            # A resize can briefly fit the whole request between layout passes.
            self.inside, self.follow = target - start or self.inside, True
        self.jump_timer.start()

    def bottom(self):
        self.inside, self.follow = 0, True
        self.keep_place()

    def jump_to_end(self):
        self.inside = self.thread_area.verticalScrollBar().maximum() - self.chat_end()
        self.follow = True
        self.keep_place()

    def set_side(self, margin):
        self.work.setContentsMargins(margin, 0, margin, PAD)

    def fit_width(self):
        self.set_side(max(PAD, (self.width() - COLUMN) // 2) if self.thread_area.isHidden() else PAD)

    def show_chat(self, enabled):
        if self.opening:
            self.opening.finish()
        self.work.setStretch(self.start_index, 0 if enabled else 4)
        self.work.setStretch(self.lower_index, 0 if enabled else 5)
        self.start.setVisible(not enabled)
        self.thread_area.setVisible(enabled)
        self.fit_width()
        self.show_footer()
        self.place_progress(enabled)
        if not enabled:
            self.clear_question()
            self.clear_permissions()
            self.jump.hide()
            self.inside, self.follow = 0, True
            self.works.clear()
            self.queue.clear()
            self.starts.clear()
            self.work_panel = self.draft_panel = self.turn_start = None
            wipe(self.thread_body)
            self.end_thread()

    def append_message(self, content, user=False):
        return self.append_panel(message(content, preferences(self.cfg)["font_size"], user, self.session.workdir))

    @property
    def inquiry(self):
        return self.choices.ticket if self.choices else None

    def fit_editors(self):
        # Share the space left after the conversation, choices and controls.
        limit, options, waiting = 180, 16_777_215, self.height() // 4
        if self.prompt:
            # Give the request priority, keeping room for one option and the editors.
            extra = max(0, self.height() - 580)
            options = 60 + extra // 2
            limit = min(180, 48 + extra // 4)
            waiting = extra // 4
        elif self.choices:
            limit = min(180, max(48, (self.height() - 470) // 2))
        self.queue.limit = max(60, waiting)
        self.queue.updateGeometry()
        if self.choices:
            self.choices.options.setMaximumHeight(options)
        for editor in (self.composer.editor, self.choices.editor if self.choices else None):
            if editor and editor.height_limit != limit:
                editor.height_limit = limit
                editor.adapt()

    def show_input(self):
        if self.composer.surface.isHidden():
            self.composer.show_input(True)
            self.refresh_controls()

    def swap_input(self, *, now=False):
        """The list of answers takes the place of the input once nobody writes there. A key on its way must not answer."""
        composer = self.composer
        if (not self.choices or composer.surface.isHidden()
                or any(not popup.isHidden() for popup in (composer.model_list, composer.permission_list))):
            return
        wait = 0 if now else composer.editor.resting() or not composer.commands.isHidden()
        if wait:
            self.swap.start(math.ceil(wait * 1000))
            return
        focused = self.host.focusWidget() is composer.editor
        if focused:
            self.choices.target().setFocus()  # before the input goes, or Qt would look for a place of its own
        composer.show_input(False)
        self.refresh_controls()
        self.keep_place()
        self.focus_editor(asking=True)

    def show_question(self, ticket):
        size = preferences(self.cfg)["font_size"]
        question = message(ticket.question, size, folder=self.session.workdir)
        if self.thread_area.isHidden():
            self.show_chat(True)
        self.question_slot.addWidget(question)
        self.name_speaker(question, self.thread_body.count() - 2)
        self.work_panel = None
        self.asked_in = question
        if self.choices is None:
            self.choices = ChoicePanel()
            self.choices.submitted.connect(self.answer_inquiry)
            self.choices.wanted.connect(lambda: self.swap_input(now=True))
            self.answer_slot.addWidget(self.choices)
            self.fit_editors()
        self.choices.ask(ticket)
        self.choices.show()
        if self.composer.surface.isHidden():
            self.focus_editor(asking=True)
        else:
            self.swap_input()

    def clear_question(self):
        panel, self.choices = self.choices, None
        if panel:
            self.swap.stop()
            self.composer.show_input(True)
            if not self.closing:
                focused = self.host.focusWidget() in (panel, panel.editor)
                self.composer.editor.append_reply(panel.editor.take(), focused)
                if focused:
                    self.composer.editor.setFocus()
            panel.hide()
            panel.deleteLater()
            self.thread_area.setMinimumHeight(0)
            self.fit_editors()
            self.focus_editor()

    def show_step(self, data):
        """Commands, changes and lookups appear in order, between the messages they belong to."""
        step = data["step"]
        if data["helper"]:
            if data["helper"] in self.helpers:
                self.helpers[data["helper"]].add(step)
            return
        if self.state not in ("running", "stopping"):  # stopping still tells how the open steps ended
            return
        if step["kind"] == PLAN:
            self.plan_step = data
            self.plan_view.show_items(step["items"])
            self.plan_view.show()
            return
        self.follow_step(step)
        if step["kind"] != THINK or step["state"] != RUNNING:  # the line with the star says that it thinks
            self.add_step(data)

    def add_step(self, data, *, folded=False):
        step = data["step"]
        if data["helper"]:
            self.helper_work(data["helper"], data["provider"], data["role"]).add(step)
            return
        work = next((w for w in self.works if step["id"] in w.steps), None)
        if not work:
            work = self.work_panel
            if not work or work.provider != data["provider"]:
                work = Work(data["provider"], folded=folded, size=preferences(self.cfg)["font_size"])
                self.append_work(work)
        work.add(step)

    def append_work(self, work):
        self.clear_draft()
        self.append_panel(work)
        self.works.append(work)
        self.work_panel = work

    def show_draft(self, provider, text):
        """The answer as the client writes it. A replacement can withdraw the draft."""
        if not text:
            self.clear_draft()
            return
        if self.state != "running" or self.inquiry:
            return
        if not self.draft_panel:
            work = self.work_panel
            self.draft_panel = self.append_panel(Draft(provider, preferences(self.cfg)["font_size"]))
            self.work_panel = work  # unfinished text does not split the steps around it
        self.draft_panel.show_text(text)

    def clear_draft(self):
        if self.draft_panel:
            panel, self.draft_panel = self.draft_panel, None
            self.remove_panel(panel)

    def settle_work(self):
        """The turn is over: put its plan with its steps and fold what is long."""
        self.clear_draft()
        self.plan_view.hide()
        if self.plan_step:
            self.add_step(self.plan_step)
            self.plan_step = None
        for work in self.works:
            work.fold()
        self.works.clear()
        self.work_panel = None

    def show_update(self, provider, text):
        if self.live_step and self.state == "running" and not self.prompt and not self.inquiry:
            self.running_step(self.live_step)
        panel = Reply(provider, TextView(trim_message(text), preferences(self.cfg)["font_size"]), title="진행 상황")
        draft, self.draft_panel = self.draft_panel, None
        self.append_panel(panel, self.thread_body.indexOf(draft) if draft else None)
        if draft:
            self.remove_panel(draft)
        return panel

    def complete_update(self, panel):
        """A whole answer, although the turn goes on after it. It stays in view when the turn folds."""
        panel.complete = True
        bind(panel.body, "accessibleName", joined([LABELS[panel.speaker[0]], ui("답변 본문")]))

    def fold_turn(self, seconds, ended=None):
        """Codex ends a turn with one line for everything on the way to its answer. Nobody's reading place moves."""
        start, self.turn_start = self.turn_start, None
        at = self.thread_body.indexOf(start) + 1 if start else 0
        if not at or not self.follow:
            return
        panels = [self.thread_body.itemAt(i).widget() for i in range(at, self.thread_body.count() - 2)]
        panels = [p for p in panels if isinstance(p, Voice) and p.speaker == ("codex", "") and not getattr(p, "complete", False)]
        if panels:
            first = self.thread_body.indexOf(panels[0])
            line, fold = TurnFold("codex", panels, seconds, ended), Voice("codex")
            line.head.pressed.connect(self.stay)  # what somebody opens keeps its place
            fold.lay.addWidget(line)
            self.append_panel(fold, first)
            self.name_speaker(panels[0], first + 1)

    def stay(self):
        self.follow = False

    # The line with the star ------------------------------------------------
    def new_status(self, *, turn=False):
        """Claude Code picks one word for a turn. Codex and Antigravity name their last thought or step."""
        if turn:
            self.verb = phrases.verb()
        self.heading = self.doing = self.thought = ""

    def set_phase(self, description, *, client=""):
        """``client``: whose words these are. Time and tokens beside them are in its words too."""
        before, self.client = self.client, client
        service = "claude" if client == "claude" else None
        if self.phase.property("service") != service:
            self.phase.setProperty("service", service)
            restyle(self.phase)
        self.phase.set_full(description)
        if client != before and self.clock.isActive():
            self.display_elapsed(time.monotonic())  # both halves of the line change together

    def client_phase(self, provider):
        """A client says this from the moment it has a message."""
        self.phase_icon.set_service(provider)
        self.set_phase(phrases.status(provider, self.verb, self.heading, self.doing), client=provider)

    def running_step(self, step):
        self.live_step = step
        self.client_phase(step.provider)

    def follow_step(self, step):
        """A thought or a step of the main AI changes the words beside the star."""
        if not self.live_step:
            return
        provider, running = self.live_step.provider, step["state"] == RUNNING
        if step["kind"] == THINK:
            title = phrases.heading(provider, step["output"])
            self.heading = title or self.heading if provider == "codex" else title if running else ""
            self.thought = "thinking" if running else f"thought for {phrases.duration(step['seconds'])}"
            self.doing = ""
        else:
            self.thought, self.doing = "", DOING.get(step["kind"], "") if running else ""
            if provider != "codex":
                self.heading = ""
        if self.state == "running" and not self.prompt and not self.inquiry:
            self.running_step(self.live_step)
            self.display_elapsed(time.monotonic())

    def helper_work(self, ident, provider, role, using=""):
        """Each helper has one block in the conversation, from its start to its end."""
        if ident not in self.helpers:
            self.clear_draft()
            self.helpers[ident] = self.append_panel(HelperWork(provider, role, preferences(self.cfg)["font_size"]))
        if using:  # the main AI may have picked it, so say what works here
            self.helpers[ident].works_with(using)
        return self.helpers[ident]

    def end_helper(self, ident, outcome, echo=0):
        """The block stays where it is. A helper that never started leaves nothing behind."""
        work = self.helpers.pop(ident, None)
        if not work:
            return
        if outcome:
            work.finish(outcome, echo)
        elif work.items:
            work.finish({"ok": False, "elapsed": time.monotonic() - (work.since or time.monotonic())})
        else:
            self.remove_panel(work)

    def drop_helpers(self):
        for ident in tuple(self.helpers):
            self.end_helper(ident, None)

    def wait_for_helpers(self, idle):
        if self.state != "running" or not self.live_step or self.prompt or self.inquiry:
            return
        if idle:
            self.set_phase(ui("{client} · 도우미 결과 대기 중", client=LABELS[self.live_step.provider]))
        else:
            self.running_step(self.live_step)

    def settle_updates(self, *, echo=0):
        """``echo``: how many of the last messages the answer repeats."""
        self.settle_work()
        self.live_step = None
        self.phase_icon.set_service(None)
        for panel in self.stage_updates[-echo:] if echo else ():
            self.remove_panel(panel)
        self.stage_updates.clear()

    def enqueue(self, text, *, sending=None, place=None):
        """A message the user has sent stays at the input until the AI has it."""
        item = Request({"text": text}, preferences(self.cfg)["font_size"], waiting=True)
        item.sending, item.place = sending, place
        self.queue.add(item)
        return item

    def deliver(self, waiting, positions):
        """Move what the AI has by now into the conversation. ``waiting``: the places it still lacks."""
        for item in list(self.queue.sent):
            item.place = item.place or positions.get(item.sending.number)
            if item.place and item.place not in waiting:
                self.queue.take(item).set_waiting(False)
                # What an earlier task left behind went out in front of the next request.
                after, work = self.starts.get(item.place[0] + 1), self.work_panel
                self.append_panel(item, self.thread_body.indexOf(after) if after else None)
                if after:
                    self.work_panel = work

    def stay_behind(self, item):
        """This message will not reach an AI any more."""
        self.queue.take(item).set_waiting(True, ui("전송 중지됨"))
        self.append_panel(item)

    def stopped_marker(self, reason="", provider=None):
        """A stop is worded by the client that worked. Only an interruption of another kind needs its reason."""
        if reason:
            self.app_line(ui("작업 중단"), reason, color="warn")
        else:
            self.app_line(phrases.stopped(provider), color="bad")

    def compacted_marker(self, provider):
        self.app_line(phrases.compacted(provider), ui("AI가 지금까지의 대화를 요약해 기억합니다. 화면의 기록은 그대로입니다."))

    def unanswered_marker(self):
        self.app_line(ui("답변 없이 끝남"), ui("AI가 답을 남기지 않고 마쳤습니다. 바뀐 파일이 있을 수 있으니 확인한 뒤 다시 물어보세요."), color="warn")

    def app_line(self, text, detail="", *, color="muted"):
        """A line about the conversation, not from an AI."""
        panel = frame("message")
        body = box(panel, spacing=1)
        for words, sign in ((text, "dot"), (detail, "")):
            if words:
                line = row(margin=(EDGE, 0, 6, 0))
                mark = Mark()
                mark.show_sign(sign, color)
                mark.setFixedHeight(18)
                line.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
                line.addWidget(label(words, "muted" if sign else "small", True), 1)
                body.addLayout(line)
        self.append_panel(panel)

    def append_panel(self, panel, at=None):
        if self.thread_area.isHidden():
            self.show_chat(True)
        at = self.thread_body.count() - 2 if at is None else at
        self.thread_body.insertWidget(at, panel)
        self.name_speaker(panel, at)
        self.work_panel = None  # later steps start below this message
        if self.follow:
            QTimer.singleShot(0, self.keep_place)
        return panel

    def name_speaker(self, panel, at):
        """Name an AI only where somebody else spoke before it. ``at``: the place of the panel in the conversation."""
        if not isinstance(panel, Voice) or panel.speaker is None:
            return
        earlier = (self.thread_body.itemAt(i).widget() for i in range(at - 1, -1, -1))
        before = next((p.speaker for p in earlier if isinstance(p, Voice) and p.speaker), None)
        panel.show_name(before != panel.speaker)

    def undo_submission(self, panel, draft):
        """Failed local checks must leave the original request editable and unsent."""
        self.remove_panel(panel)
        self.give_back(draft)

    def remove_panel(self, panel):
        at = self.thread_body.indexOf(panel)
        self.thread_body.removeWidget(panel)
        panel.hide()
        panel.deleteLater()
        for i in range(at, self.thread_body.count() - 2):  # the next one may have to say its name now
            later = self.thread_body.itemAt(i).widget()
            if isinstance(later, Voice) and later.speaker:
                self.name_speaker(later, i)
                break
        if self.thread_body.count() == 2 and not self.active_id:
            self.show_chat(False)

    def present(self, card, resolve):
        """A decision is a transient conversation item, never an editor replacement."""
        if self.prompt is not None or self.closing or self.bus.closed:
            card.deleteLater()
            resolve(False)
            return
        self.prompt = card
        if self.thread_area.isHidden():
            self.show_chat(True)
        self.bottom()
        self.card_slot.addWidget(card)

        def finish(allowed):
            if self.prompt is not card:
                return
            self.prompt = None
            self.inside = 0
            self.card_slot.removeWidget(card)
            card.hide()
            card.deleteLater()
            self.refresh_controls()
            self.host.draw_list()
            resolve(allowed and not self.closing and not self.bus.closed)
            if not self.closing and self.prompt is None:
                self.apply_message(*self.routing().advance())
                self.focus_editor()

        card.decided.connect(finish)
        card.details_changed.connect(self.bottom)
        card.reveal.connect(self.thread_area.ensureWidgetVisible)
        card.show()
        self.refresh_controls()
        self.host.draw_list()
        self.focus_editor(card.no)

    def clear_permissions(self):
        for revoke in list(self.permission_grants.values()):
            revoke()

    def decision_receipt(self, provider, categories, outcome, key=None):
        """Only the current conversation can hold a revocable, in-memory grant."""
        scope = joined(tagged(k) for k in dict.fromkeys(categories)
                       if k in ("command", "read", "write", "network")) or tagged("ask")
        receipt = frame("message")
        bind(receipt, "accessibleName", tagged("ask"))
        line_ = row(receipt, (EDGE, 0, 6, 0))
        line_.addWidget(pic("shield", 14, "muted"))
        line_.addSpacing(GUTTER - 14)
        line_.addWidget(service_label(provider, role="muted"))
        line_.addSpacing(8)
        def caption(result):
            return tagged("decision", scope=scope.translated(), result=tagged(result))
        status = label(caption(outcome), "muted", True)
        line_.addWidget(status, 1)
        if key:
            revoke = button(tagged("revoke"), "link")
            def forget():
                self.permission_grants.pop(key, None)
                revoke.hide()
                bind(status, "text", caption("expired"))
            revoke.clicked.connect(forget)
            line_.addWidget(revoke)
            self.permission_grants[key] = forget
        self.append_panel(receipt)


    def refresh_controls(self):
        allow = self.can_navigate()
        if self.foreground:
            self.host.refresh_navigation()
        self.composer.describe(self.state)
        for ctrl in (self.composer.provider, self.composer.effort, self.composer.access):
            ctrl.setEnabled(self.can_choose_access())  # during a task they are for the message after it
        self.fit_editors()
        if self.choices:
            # Keep the decision buttons and the question above the fixed panel.
            self.thread_area.setMinimumHeight(170 if self.prompt else 100)
            self.choices.active = self.prompt is None and self.state == "running"
            self.choices.waits = not self.composer.surface.isHidden()
            self.choices.editor.key = self.composer.editor.key
            pixels = preferences(self.cfg)["font_size"]
            if self.choices.editor.font().pixelSize() != pixels:
                self.choices.editor.setStyleSheet(f"font-size:{pixels}px")
                self.choices.editor.adapt()
            self.choices.refresh()
        self.resume.setVisible(bool(allow and self.session.retryable and self.prompt is None))
        self.progress.setVisible(self.state != "idle" and self.choices is None)
        self.phase_icon.set_state(self.state in ("planning", "running", "organizing", "loading"),
                                  self.prompt is not None or self.state == "queued")
        if self.state != "idle":
            self.display_elapsed(time.monotonic())
        self.show_waiting()
        if self.prompt is not None:
            self.composer.editor.setPlaceholderText(strings(self.cfg)("draft"))
        self.adjust_hint()
        self.arrange()

    def refresh_efforts(self, *, switched=False, restore=None):
        """What depends on the model shown below the message box."""
        self.composer.effort.populate(self.cfg, self.host.catalogs, self.composer.provider.choice(),
                                      switched=switched, restore=restore)
        self.arrange()

    def adjust_hint(self):
        key = "Enter" if preferences(self.cfg)["send_key"] == "enter" else "Ctrl + Enter"
        upcoming = self.session.access_change
        kind = self.routing().hint(changed=self.permission_changed, other=self.other_model(),
                                   permission=bool(upcoming))
        if kind == "busy":
            tip = ui("지금 입력하고 잠시 후에 보내세요.")
        elif kind == "reauthorized":
            tip = ui("이 권한은 아직 시작하지 않은 요청에도 적용돼요.")
        elif kind == "permission":
            tip = ui("다음 메시지부터 {mode} 권한을 사용해요. 진행 중인 작업의 권한은 유지돼요.",
                     mode=ui(modes.ACCESS_NAMES[upcoming.override]))
        elif kind == "approval":
            tip = strings(self.cfg)("pendingTip")
        elif kind == "different":
            tip = (ui("메인 AI와 도우미 설정은 다음 작업부터 적용됩니다.") if self.changed_roles() else
                   ui("바꾼 모델과 추론은 이 작업이 끝난 뒤 보내는 메시지부터 적용돼요."))
        elif kind == "folder":
            tip = ui("이 폴더의 앞 작업이 끝나면 시작합니다.")
        elif kind == "access":
            mode = ui(modes.ACCESS_NAMES[upcoming.override])
            tip = (ui("다음 메시지는 {mode} 권한으로 이어서 시작해요 · Ctrl+Enter로 지금 시작", mode=mode) if key == "Enter" else
                   ui("다음 메시지는 {mode} 권한으로 이어서 시작해요 · 한 번 더 누르면 지금 시작", mode=mode))
        elif kind == "compact":
            tip = (ui("Enter로 압축이 끝나면 보내기 · Ctrl+Enter로 지금 시작") if key == "Enter" else
                   ui("Ctrl+Enter로 압축이 끝나면 보내기 · 한 번 더 누르면 지금 시작"))
        elif kind == "queue":
            tip = ui("{key}로 {client} 차례에 예약", key=key, client=self.next_client())
        elif kind == "handover":
            tip = (ui("Enter로 {client} 차례에 예약 · Ctrl+Enter로 지금 넘기기", client=self.next_client())
                   if key == "Enter" else
                   ui("Ctrl+Enter로 {client} 차례에 예약 · 한 번 더 누르면 지금 넘기기", client=self.next_client()))
        else:
            tip = ""
        if self.composer.surface.isHidden():  # only what is about the choices below
            tip = tip * (kind in ("permission", "approval", "different"))
        elif self.routing().can_recall:
            tip = joined([part for part in (tip, ui("↑로 대기 중인 메시지 되돌리기")) if part])
        self.hint.set_full(tip)

    def show_deletion(self, count):
        # Only the first screen has room below the input. In a conversation the input must not move for it.
        (self.footer.layout() if self.thread_area.isHidden() else self.answer_slot).addWidget(self.deletion)
        self.about.hide()
        message = ui("대화만 삭제했습니다. 파일은 유지됩니다.")
        if count:
            message = ui("대화를 삭제하고 파일 1개를 휴지통으로 옮겼습니다." if count == 1 else
                         "대화를 삭제하고 파일 {count:,}개를 휴지통으로 옮겼습니다.", count=count)
        self.deletion.display(message)

    def tell(self, text="", error=True, *, sid=None):
        # A sidebar action can belong to a conversation other than the open one.
        self.notice_sid = (sid or self.active_id) if text else None
        if not text:
            self.deletion.dismiss()
        self.notice.setVisible(bool(text))
        self.notice_label.setText(one_line(str(text), 320))  # more would push the input out of a small window
        set_role(self.notice, "alert" if error else "soft")
        set_role(self.notice_label, "alertText" if error else "noticeText")
        if text and self.foreground and self.host.settings:
            self.host.settings.note(one_line(str(text), 155), error)
        self.fit_header()

def active(name):
    """Expose the visible page to window actions and settings, never to worker callbacks."""
    return property(lambda window: getattr(window.chat, name), lambda window, value: setattr(window.chat, name, value))


class Workspace(QMainWindow):
    titlebar = "nav"

    composer = active("composer")
    session = active("session")
    active_id = active("active_id")
    state = active("state")
    accept = active("accept")
    adding = active("adding")
    activity = active("activity")
    notice_label = active("notice_label")
    notice = active("notice")
    notice_sid = active("notice_sid")
    deletion = active("deletion")
    prompt = active("prompt")
    thread_view = active("thread_view")
    resume = active("resume")
    thread_area = active("thread_area")
    permission_grants = active("permission_grants")
    start = active("start")
    hint = active("hint")
    received = active("received")
    thread_body = active("thread_body")
    footer = active("footer")
    stage_updates = active("stage_updates")
    phase_icon = active("phase_icon")
    emblem = active("emblem")
    title = active("title")
    phase = active("phase")
    elapsed = active("elapsed")
    progress = active("progress")
    append_message = active("append_message")
    set_state = active("set_state")
    show_chat = active("show_chat")
    tell = active("tell")
    refresh_controls = active("refresh_controls")
    show_deletion = active("show_deletion")
    refresh_access = active("refresh_access")
    refresh_efforts = active("refresh_efforts")
    adjust_hint = active("adjust_hint")
    request_permission = active("request_permission")
    clear_permissions = active("clear_permissions")
    clear_task = active("clear_task")
    bottom = active("bottom")
    show_update = active("show_update")
    plan_and_run = active("plan_and_run")
    stop = active("stop")
    present = active("present")

    def showEvent(self, event):
        tint_titlebar(self, tone(self.titlebar))
        self.click_target = self.ignore_release = None
        self.windowHandle().installEventFilter(self)
        super().showEvent(event)

    def eventFilter(self, watched, event):
        # A double click belongs to the widget under the first press, even if it has gone.
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            # Qt precedes MouseButtonDblClick with a second, flagged press.
            if not event.flags() & Qt.MouseEventFlag.MouseEventCreatedDoubleClick:
                self.click_target = self.childAt(event.position().toPoint())
                self.ignore_release = None
        elif kind == QEvent.Type.MouseButtonDblClick:
            if self.childAt(event.position().toPoint()) is not self.click_target:
                self.ignore_release = event.button()
                return True
        elif kind == QEvent.Type.MouseButtonRelease and event.button() == self.ignore_release:
            self.ignore_release = None
            return True
        return super().eventFilter(watched, event)

    def build(self, folder):
        self.setWindowTitle("Nexus")
        self.setAcceptDrops(True)
        fit_window(self)
        root = frame("page")
        self.screens = QStackedWidget()  # The chat screen, with the settings above it while they are open.
        self.screens.addWidget(root)
        self.settings = None
        self.setCentralWidget(self.screens)
        whole = row(root)
        self.nav = frame("nav")
        self.nav.setFixedWidth(256)
        self.want_nav = True
        whole.addWidget(self.nav)
        self.sidebar()
        right = box()
        whole.addLayout(right, 1)
        self.header(right)
        self.pages = QStackedWidget()
        right.addWidget(self.pages, 1)
        self.usage, self.duties = UsagePanel(self), RolePanel(self)
        self.usage.attach(self.usage_button)
        self.duties.attach(self.roles_button, lambda: self.open_settings(AGENTS))
        self.chat = self.create_chat(folder)
        self.pages.addWidget(self.chat)
        self.keys = []
        for key, action in (("Ctrl+N", self.from_chat(self.new)), ("Ctrl+K", self.from_chat(self.focus_search)),
                            ("Ctrl+,", lambda: self.settings or self.open_settings()),
                            ("Ctrl+O", self.from_chat(self.pick_project)),
                            ("Ctrl+B", self.from_chat(self.toggle_nav)), ("F1", self.open_guide)):
            sc = QShortcut(key, self)
            sc.activated.connect(action)
            self.keys.append(sc)
        self.update_project()
        self.arrange()

    def from_chat(self, action):
        """A shortcut for the chat screen returns there first, unless words in the settings would be lost."""
        def run():
            if not self.settings or self.settings.discard():
                self.close_settings()
                action()
        return run

    def sidebar(self):
        left = box(self.nav, (10, 12, 10, 10), 2)
        brand = row(margin=(8, 0, 0, 12), spacing=9)
        brand.addWidget(pic("logo", 26))
        brand.addWidget(label("Nexus", "brand"))
        brand.addStretch()
        left.addLayout(brand)
        self.fresh = button(ui("  새 대화"), "nav", "edit", ui("새 대화 열기  Ctrl+N"), 17)
        self.fresh.setFixedHeight(36)
        self.fresh.clicked.connect(self.new)
        left.addWidget(self.fresh)
        self.search = QLineEdit()
        self.search.setObjectName("finder")
        bind(self.search, "placeholderText", ui("대화와 그룹 검색"))
        self.search.setClearButtonEnabled(True)
        bind(self.search, "accessibleName", ui("현재 프로젝트의 대화 찾기"))
        self.search.setFixedHeight(36)
        self.search_action = self.search.addAction(icon("search", 17), QLineEdit.ActionPosition.LeadingPosition)
        self.search.textChanged.connect(self.draw_list)
        left.addWidget(self.search)
        top = row(margin=(9, 14, 2, 2))
        top.addWidget(label(ui("최근 대화"), "navLabel"))
        top.addStretch()
        self.create_group = button("", "navIcon", "folderAdd", ui("새 그룹 만들기"), 16)
        self.create_group.setFixedSize(29, 29)
        self.create_group.clicked.connect(lambda: self.edit_group())
        top.addWidget(self.create_group)
        refresh = button("", "navIcon", "refresh", ui("이 폴더의 대화 목록 새로고침"), 14)
        refresh.setFixedSize(29, 29)
        refresh.clicked.connect(lambda: self.reload_list())
        top.addWidget(refresh)
        left.addLayout(top)
        self.empty_list = label(ui("이 폴더에 저장된 대화가\n아직 없습니다."), "navMuted", True)
        self.empty_list.setContentsMargins(10, 5, 0, 5)
        left.addWidget(self.empty_list)
        self.recents = RecentList()
        self.recents.action.connect(self.conversation_action)
        left.addWidget(self.recents, 1)
        left.addSpacing(4)
        left.addWidget(line(True))
        left.addSpacing(4)
        end = row()
        self.settings_button = button(ui("  설정"), "nav", "settings", ui("Nexus 설정  Ctrl+,"), 17)
        self.settings_button.setFixedHeight(36)
        self.settings_button.clicked.connect(lambda: self.open_settings())
        end.addWidget(self.settings_button, 1)
        left.addLayout(end)

    def header(self, layout):
        header = frame("bar")
        header.setFixedHeight(50)
        h = row(header, (12, 7, 12, 7), 4)
        collapse = button("", "icon", "menu", ui("사이드바 열기 / 닫기  Ctrl+B"), 17)
        collapse.clicked.connect(self.toggle_nav)
        h.addWidget(collapse)
        self.project = button(ui("폴더"), "project", "folder", ui("작업 폴더 변경  Ctrl+O"), 16)
        self.project.clicked.connect(self.project_menu)
        h.addWidget(self.project)
        self.down = button("", "icon", "down", ui("최근 작업 폴더"), 14)
        self.down.setFixedSize(22, 26)
        self.down.clicked.connect(self.project_menu)
        h.addWidget(self.down)
        self.sharing = Elided("", "muted")
        h.addWidget(self.sharing, 1)
        self.usage_button = button(ui(" 사용량"), "flat", "gauge", ui("사용량과 남은 한도 보기"), 16)
        h.addWidget(self.usage_button)
        self.roles_button = button(ui(" AI 세팅"), "flat", "branch", ui("AI 세팅 변경"), 16)
        h.addWidget(self.roles_button)
        layout.addWidget(header)

    def update_project(self):
        self.refresh_access()
        path = Path(self.session.cwd)
        short = self.project.fontMetrics().elidedText(path.name or str(path), Qt.TextElideMode.ElideMiddle, 190)
        self.project.setText(" " + short.replace("&", "&&"))
        self.project.setAccessibleDescription(self.session.workdir)

    def project_menu(self):
        if not self.can_switch():
            return
        menu = popup(QMenu(self))
        current = menu.addAction(str(self.session.cwd).replace("&", "&&"))
        current.setEnabled(False)
        output = None
        if self.session.workdir != self.session.cwd:
            output = menu.addAction(icon("folder"), ui("이 대화의 결과물 폴더 열기"))
        menu.addSeparator()
        pick = menu.addAction(icon("folder"), ui("다른 폴더 또는 Git 워크트리 선택…"))
        explore = menu.addAction(icon("open"), ui("탐색기에서 열기"))
        selected = menu.exec(self.project.mapToGlobal(self.project.rect().bottomLeft()))
        if output is not None and selected is output:
            from nexus_terminal.workspace import check
            from nexus_terminal.config import ConfigError
            try:
                where = check(Path(self.session.cwd), self.session.journal.output)
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(where)))
            except ConfigError as exc:
                self.tell(notice(str(exc)))
        if selected is pick:
            self.pick_project()
        if selected is explore:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.session.cwd))
        menu.deleteLater()

    def pick_project(self):
        if self.can_switch():
            folder = QFileDialog.getExistingDirectory(self, ui("작업 폴더 선택"), self.session.cwd)
            if folder:
                self.new(folder=folder)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() or event.mimeData().hasImage():
            event.acceptProposedAction()
            self.composer.highlight(True)

    def dragLeaveEvent(self, event):
        self.composer.highlight(self.composer.editor.hasFocus())

    def dropEvent(self, event):
        event.acceptProposedAction()
        self.activateWindow()
        field = self.chat.field
        (field if typing_in(field) else self.composer.editor).insertFromMimeData(event.mimeData())
        field.setFocus()

    def draw_list(self):
        query = self.search.text()
        self.recents.repaint_rows(self.visible_entries(), self.organization.groups, query, self.chat.key)
        self.empty_list.setVisible(self.recents.count() == 0)
        self.empty_list.setText(ui("검색 결과가 없습니다.") if query.strip() else ui("이 폴더에 저장된 대화가\n아직 없습니다."))
        if self.settings:
            self.settings.sync()

    def focus_search(self):
        if self.nav.isHidden():
            self.toggle_nav()
        self.search.setFocus()
        self.search.selectAll()

    def toggle_nav(self):
        self.want_nav = self.nav.isHidden()
        self.arrange()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "chat", None) is not None:
            self.arrange()

    def arrange(self):
        self.nav.setVisible(self.want_nav)
        small = self.width() - (self.nav.width() if not self.nav.isHidden() else 0) < 715
        self.roles_button.setText(ui(" AI 세팅") if not small else "")
        # These settings say who works in the Nexus modes. A model picked directly works alone.
        self.roles_button.setVisible(not team.direct_choice(*self.chat.composer.provider.choice()))
        self.chat.fit_header()

    def keyPressEvent(self, event):
        if self.prompt is not None and event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.prompt.reject()
            return
        if (event.key() == Qt.Key.Key_Escape and not event.isAutoRepeat() and not event.modifiers()
                and not getattr(self.focusWidget(), "composing", False) and self.state in ("running", "queued", "planning")):
            event.accept()
            if not (self.chat.choices and self.chat.composer.surface.isHidden() and self.chat.choices.leave()):
                self.stop()
            return
        super().keyPressEvent(event)

    def refresh_services(self):
        self.usage.sync()
        self.composer.provider.populate(self.cfg, self.catalogs)


    def refresh_navigation(self):
        allow = self.can_navigate()
        self.sharing.set_full(ui("같은 폴더에서 병렬 작업 중 · 같은 파일 편집 주의")
                              if self.writers.sharing(self.chat) else "")
        free = allow and not self.has_work()
        self.usage.manage.setEnabled(free)
        for ctrl in (self.fresh, self.recents, self.project, self.down):
            ctrl.setEnabled(self.can_switch())
        self.create_group.setEnabled(allow)
        if self.settings:
            self.settings.sync()
