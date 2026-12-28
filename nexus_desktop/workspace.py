"""Native workspace layout. No web server or embedded browser."""
from __future__ import annotations

from pathlib import Path
import threading
import time

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QGraphicsOpacityEffect, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QMenu, QSizePolicy, QStackedWidget, QWidget,
)

from nexus_desktop.locales.interface import bind, joined, tagged, ui
from nexus_terminal import team
from nexus_terminal.config import ConfigError
from nexus_terminal.planner import MAX_REQUEST, PlanError
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import PLAN
from nexus_terminal.textutil import one_line
from . import __version__
from .locales.notifications import notice
from . import modes, questions
from .question_ui import ChoicePanel
from .visuals import (C, ActivityRing, Elided, box, button, fit_window, frame, icon, label, line, pic, popup, row, scroll, service_label,
                      set_role, tint_titlebar, tone, wipe)
from .engine import Archive, effort_label, preferences, same_choice, strings
from .recent import RecentList
from .room_ui import RoomDialog
from .timeline import ACTIONS, FEW, Draft, HelperWork, Notes, PlanView, Work
from .widgets import Activity, Composer, Request, message, update_message
from .usage_panel import UsagePanel
from .role_panel import RolePanel

CENTER = Qt.AlignmentFlag.AlignHCenter
HOME = "https://github.com/do-hyng/Nexus"
SAVE_AGAIN = 5_000  # ms until a choice that could not be stored is written once more
_UNREAD_ROOM = object()  # an unknown baseline must stay distinct from a chat without a pin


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
        self.stored = {}  # by chat: what is on disk, as far as this window knows
        self.deferred = {}  # a sealed row for a first open without any known baseline
        self.wanted = {}  # by chat: where it goes, all choices, and a mark for each one not known to be stored
        # A mark is a list. A worker fills it as soon as that pick is stored or given up, before the window hears of it.
        self.failed = set()

    def baseline(self, sid):
        known = self.stored.get(sid) or {}
        if sid in self.deferred:
            previous = self.deferred[sid]()
            if isinstance(previous, dict):
                known = self.stored[sid] = {**previous, **known}
            del self.deferred[sid]
        return known

    def write(self, archive, sid, choices, picked):
        """``picked`` names what was just changed. Earlier ones that are not stored yet go along."""
        prior = self.wanted.get(sid)
        marks = {name: mark for name, mark in prior[2].items() if not mark} if prior else {}
        if marks:
            # Opening with temporary read-only access must not replace a pending permission.
            choices = {**choices, **{k: prior[1][k] for k in marks if k not in picked}}
        marks.update((name, []) for name in picked)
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
                known = self.baseline(sid)
                unread = "room" in left and known.get("room") is _UNREAD_ROOM
                defer = unread and "room" not in picked
                if unread and not defer:
                    # An explicit save can replace the pin. A later retry must compare against
                    # the prior pin, without replacing the baselines of the other pending picks.
                    prior = Archive.choices(archive, sid=sid, fallback=False)
                    if prior is not None and (not prior or "model" in prior or "room" in prior):
                        known = self.stored[sid] = {**known, "room": prior.get("room")}
                saving = choices
                if defer:
                    left.pop("room")
                    saving = {k: v for k, v in choices.items() if k != "room"}
                if left:
                    seen = {name: known.get(name) for name in left if name not in picked}
                    stored = archive.keep_choices(sid, saving, left, seen, defer)
                    self.stored[sid] = {**stored, "room": _UNREAD_ROOM} if defer else stored
                    for mark in left.values():
                        mark.append(True)
                if defer:
                    # Only the pin is still pending, including at shutdown.
                    raise ConfigError(ui("이전 공용 대화 설정을 확인하지 못해 변경 사항을 저장하지 못했습니다. 공용 대화를 열고 설정을 다시 저장하세요."))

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
            found = Archive.choices(session, fallback=False, deferred=None if "model" in known else self.deferred)
            waiting = self.wanted.get(sid)  # only the window changes this, so a worker looks once
            if found is not None and waiting:
                try:
                    known = self.baseline(sid)
                except ConfigError:
                    found = None
            session.choices_unread = found is None
            if found is None:
                # A failed read says nothing about concurrent edits. Leave all pending marks and
                # their baselines intact. Never restore wider permissions from unverified data.
                pending = {k: waiting[1][k] for k, mark in waiting[2].items() if not mark} if waiting else {}
                if "room" not in pending:
                    self.stored[sid] = {**known, "room": _UNREAD_ROOM}
                return {**pending, "access": "read"}
            self.deferred.pop(sid, None)
            self.stored[sid] = found
            if not waiting:
                return found
            left = {name: mark for name, mark in waiting[2].items()
                    if not mark and same_choice(name, found.get(name), known.get(name))}
            mark = waiting[2].get("room")
            if mark == [] and known.get("room") is _UNREAD_ROOM:
                # Learning what is stored now cannot establish what preceded this pending edit.
                self.stored[sid] = {**found, "room": _UNREAD_ROOM}
                left["room"] = mark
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



class ConversationView(QWidget):
    """The transcript, editor, permission prompts and progress belong to one chat."""

    def build_chat(self):
        center = row(self)
        work = box(margin=(22, 0, 22, 0))
        center.addLayout(work, 1)
        self.activity = Activity()
        self.activity.closeRequested.connect(lambda: self.host.panel(False))
        self.activity.hide()
        center.addWidget(self.activity)

        self.thread_view = QWidget()
        self.thread_body = box(self.thread_view, (0, 16, 8, 16), 26)
        self.end_thread()
        self.thread_area = scroll(self.thread_view)
        self.thread_area.hide()
        work.addWidget(self.thread_area, 1)
        self.jump = button(ui(" 최신 메시지"), "link", "down", ui("맨 아래로 이동"))
        self.jump.clicked.connect(self.bottom)
        self.jump.hide()
        work.addWidget(self.jump, 0, CENTER)
        bar = self.thread_area.verticalScrollBar()
        self.follow = True
        bar.valueChanged.connect(self.scroll_position)
        bar.rangeChanged.connect(self.track_end)

        self.start = QWidget()
        self.start.setMaximumWidth(730)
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
        self.work = work
        self.start_index = work.count()
        self.centered(work, self.start, 4)
        self.notice = frame("alert")
        self.notice_sid = None
        self.notice.setMaximumWidth(730)
        error = row(self.notice, (15, 7, 7, 7), 6)
        self.notice_label = label("", "alertText", True)
        self.notice_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        error.addWidget(self.notice_label, 1)
        dismiss = button("", "icon", "close", ui("알림 닫기"), 15)
        dismiss.clicked.connect(lambda: self.tell())
        error.addWidget(dismiss)
        self.notice.hide()
        self.centered(work, self.notice)
        work.addSpacing(6)
        self.progress = QWidget()
        self.progress.setMaximumWidth(730)
        live = box(self.progress, (6, 2, 2, 8), 6)
        status = row(spacing=8)
        live.addLayout(status)
        self.plan_view = PlanView()
        self.plan_view.hide()
        live.addWidget(self.plan_view)
        self.helpers = {}
        self.phase_icon = ActivityRing()
        status.addWidget(self.phase_icon)
        self.phase = Elided("", "accent")
        status.addWidget(self.phase, 1)
        self.elapsed = label("", "muted")
        status.addWidget(self.elapsed)
        self.interrupt_hint = label(ui("Esc로 중단"), "muted")
        status.addWidget(self.interrupt_hint)
        self.live_step = None
        self.work_panel = self.plan_step = self.draft_panel = None
        self.works = []
        self.last_event_at = 0.
        self.choices = self.question_body = None
        self.inquiry = None
        self.resume = button(ui("중단된 단계 다시 시도"), "outline", "play", ui("중단된 작업 이어서 실행"), 14)
        self.resume.clicked.connect(self.retry)
        self.resume.hide()
        self.activity.layout().insertWidget(3, self.resume)
        self.progress.hide()
        self.home_slot = self.centered(work, self.progress)
        self.prompt = None
        self.stage_updates = []
        self.kept = self.sent_choice = self.seen_choice = self.waiting = None
        self.retry_target = None
        self.handing_over = False
        self.followups = {}
        self.received = set()
        self.permission_grants = {}
        self.composer = Composer()
        self.composer.setMaximumWidth(730)
        self.composer.submitted.connect(self.host.submit)
        self.composer.editor.hurried.connect(self.host.submit_now)
        self.composer.editor.recalled.connect(self.take_back)
        self.composer.access.activated.connect(self.host.select_session_access)
        self.composer.commands.requested.connect(self.host.run_command)
        self.composer.stopped.connect(self.stop)
        self.composer.choose.connect(self.host.attach)
        self.composer.room.clicked.connect(self.edit_room)
        self.composer.provider.opening.connect(self.host.refresh_catalogs)
        self.composer.effort.opening.connect(self.host.refresh_catalogs)
        self.composer.provider.refreshed.connect(self.refresh_efforts)
        self.composer.provider.currentIndexChanged.connect(lambda: self.refresh_efforts(switched=True))
        self.composer.service_change.connect(self.host.reset_model)
        # Only what the user does counts. Refreshing a list must not replace a choice.
        self.composer.provider.activated.connect(lambda _: self.model_picked())
        self.composer.effort.activated.connect(lambda _: self.model_picked())
        self.composer.editor.document().documentLayout().documentSizeChanged.connect(self.fit_header)
        self.centered(work, self.composer)
        self.footer = QWidget()
        self.footer.setMaximumWidth(730)
        self.footer.setMinimumHeight(58)
        foot = box(self.footer, (0, 8, 0, 10))
        self.hint = label("", "small")
        self.hint.hide()
        foot.addWidget(self.hint, 0, CENTER)
        foot.addStretch()
        self.about = About()
        self.about.setContentsMargins(0, 0, 0, 8)
        foot.addWidget(self.about)
        self.deletion = DeletionNotice()
        self.deletion.dismissed.connect(self.show_footer)
        foot.addWidget(self.deletion)
        self.lower_index = work.count()
        self.centered(work, self.footer, 5)

    @staticmethod
    def centered(layout, widget, stretch=0):
        band = row()
        band.addStretch(1)
        band.addWidget(widget, 10000)
        band.addStretch(1)
        layout.addLayout(band, stretch)
        return band

    def end_thread(self):
        """The live status is always the last entry of a conversation. Only a waiting message comes after it."""
        self.thread_slot = row()
        self.thread_slot.addStretch(1)
        self.thread_slot.addStretch(1)
        end = box(spacing=self.thread_body.spacing())
        self.thread_body.addLayout(end)
        end.addLayout(self.thread_slot)
        self.waiting_slot = row()
        self.waiting_slot.addStretch(1)
        self.waiting_slot.addStretch(1)
        end.addLayout(self.waiting_slot)
        self.waiting = None
        self.thread_body.addStretch()

    def place_progress(self, inside):
        """Without a conversation, such as during an update, the status stays above the composer."""
        source, target = (self.home_slot, self.thread_slot) if inside else (self.thread_slot, self.home_slot)
        if target.indexOf(self.progress) < 0:
            # Explicit removal invalidates PySide's old QWidgetItem before Qt can reuse its address.
            source.removeWidget(self.progress)
            target.insertWidget(1, self.progress, 10000)
        self.progress.setMaximumWidth(740 if inside else 730)

    @property
    def cfg(self):
        return self.host.cfg

    @property
    def closing(self):
        return self.host.closing

    @property
    def foreground(self):
        return self is getattr(self.host, "chat", None)

    def focus_editor(self):
        if self.foreground and not self.closing:
            self.composer.editor.setFocus()

    def arrange(self):
        if self.foreground:
            self.host.arrange()

    def model_choice(self):
        return self.composer.provider.choice(), self.composer.effort.currentData()

    def model_picked(self):
        before, self.seen_choice = self.seen_choice, self.model_choice()
        (service, model), effort = self.seen_choice
        if before and before[0] != (service, model):
            self.note_choice("model", self.composer.provider.currentText() if service else None)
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
        if self.state == "running":
            self.session.chat_events.append((len(self.session.capture), "picked", picked))
        else:
            self.session.picks.append(picked)

    def show_choice(self, picked):
        kind, value = picked.get("kind"), picked.get("value")
        if kind == "access" and value in modes.ACCESS_NAMES:
            text = ui("{value} 권한으로 전환됨", value=ui(modes.ACCESS_NAMES[value]))
        elif kind in ("model", "effort") and (value is None or isinstance(value, str)):
            name = ui("자동") if value is None else value if kind == "model" else effort_label(value)
            text = ui("{value} 모델로 전환됨", value=name) if kind == "model" else ui("{value} 추론으로 전환됨", value=name)
        else:
            return
        self.app_line(text)

    def reserves(self):
        """Another model or permission was picked during the task, so the next message must not join that task."""
        if self.state != "running":
            return False
        # Once a message waits, later ones follow it, also when the user goes back to the first model.
        return self.waiting is not None or self.other_model() or self.session.next_access is not None

    def other_model(self):
        choice = self.model_choice()
        if self.sent_choice not in (None, choice):
            return True
        if self.retry_target is None:
            return False
        # Reuse the planner with the displayed catalog. Never query a CLI on the UI thread.
        (provider, model), effort = choice
        try:
            target = team.main_target(self.cfg, self.session.enabled(self.cfg),
                                      lambda name: self.host.catalogs.get(name, []),
                                      provider=provider, model=model, effort=effort)
        except PlanError:
            return True  # keep it separate until the next plan can verify the selection
        return target != self.retry_target

    def next_client(self):
        return LABELS.get(self.composer.provider.service(), "AI")

    def hold(self, text):
        """Keep a message until the running task ends. A second one joins it."""
        whole = "\n\n".join(filter(None, (self.waiting and self.waiting.text, text)))
        if len(whole) > MAX_REQUEST:
            self.tell(ui("요청은 최대 {limit:,}자까지 입력할 수 있습니다.", limit=MAX_REQUEST))
            return False
        self.release()
        self.waiting = item = Request({"text": whole}, preferences(self.cfg)["font_size"])
        item.text = whole
        item.setMaximumWidth(740)
        self.waiting_slot.insertWidget(1, item, 10000)
        self.composer.editor.clear()
        self.composer.editor.holding = True
        self.show_waiting()
        self.bottom()
        self.adjust_hint()
        self.host.look_ahead(self)
        return True

    def show_waiting(self):
        if self.waiting:
            access = self.session.next_access
            self.waiting.set_delivery(
                ui("{mode} 권한으로 대기 중 · Ctrl+Enter 지금 시작 · ↑ 되돌리기", mode=ui(modes.ACCESS_NAMES[access.override]))
                if access and access.override and not self.other_model() else
                ui("{client} 차례 대기 중 · Ctrl+Enter 지금 넘기기 · ↑ 되돌리기", client=self.next_client()))

    def release(self):
        """Take the waiting message out of the chat and return its text."""
        item, self.waiting = self.waiting, None
        self.composer.editor.holding = False
        if item is None:
            return ""
        self.waiting_slot.removeWidget(item)
        item.hide()
        item.deleteLater()
        return item.text

    def take_back(self):
        if self.inquiry or self.prompt is not None:
            return  # the input is for the answer now
        self.give_back(self.release())
        self.adjust_hint()

    def give_back(self, text):
        """Unsent words return to the input, in front of what was typed since."""
        if text:
            editor = self.composer.editor
            editor.setPlainText("\n\n".join(filter(None, (text, editor.toPlainText()))))
            editor.moveCursor(QTextCursor.MoveOperation.End)

    def hand_over(self):
        """Stop the running task so that the waiting message starts now."""
        self.handing_over = True
        self.stop()

    def edit_room(self):
        if not self.foreground or not self.can_navigate() or self.prompt is not None:
            return
        sid = self.session.journal.sid
        missing = self.session.pin_unread
        dialog = RoomDialog(self.host, self.session.room, preferences(self.cfg)["history"], missing=missing)
        try:
            if not dialog.exec():
                return
            if missing and QMessageBox.question(
                    self.host, ui("공용 대화"),
                    ui("이전 설정을 읽지 못했습니다. 지금 저장하면 기존 고정 지침이 지워지거나 바뀔 수 있습니다. 이전 설정을 대체할까요?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
            if self.foreground and self.can_navigate() and self.prompt is None and self.session.journal.sid == sid:
                self.session.room = dialog.value()
                self.session.pin_unread = False
                self.keep_choices(save_room=True)
                self.refresh_room()
        finally:
            dialog.deleteLater()

    def refresh_room(self):
        ctrl = self.composer.room
        ctrl.setEnabled(self.can_navigate() and self.prompt is None)
        enabled = self.session.room["enabled"]
        style = "active" if enabled else "flat"
        if ctrl.objectName() != style:
            bind(ctrl, "text", ui("공용 대화 켜짐") if enabled else ui("공용 대화"), pad=True)
            bind(ctrl, "accessibleName", ui("공용 대화 켜짐") if enabled else ui("공용 대화 꺼짐"))
            ctrl.setProperty("symbolColor", "accent" if enabled else "muted")
            set_role(ctrl, style)

    def picked_choices(self):
        model, effort = self.model_choice()
        picked = {"model": list(model), "effort": effort, "access": (self.session.next_access or self.session.access).override}
        # Keep older chats untouched. Once edited, an explicit opt-out or deletion must be written too.
        room = self.session.room
        if (room["enabled"] or room["note"] or "room" in self.session.choices
                or self.kept and self.kept[0] == self.session.journal.sid and "room" in self.kept[1]):
            picked["room"] = dict(room)
        return picked

    def opened(self):
        """What the chat was opened with is what is stored. Only a later pick is written."""
        self.kept = self.session.journal.sid, self.picked_choices()
        if self.session.access_lost and not self.session.choices_unread:
            self.kept[1].pop("access")  # repair an invalid permission, but never persist a temporary fallback

    def keep_choices(self, *, save_room=False, save_access=False):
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
        if save_room:
            # Off with an empty pin can be the fallback after a read error. An explicit Save still counts.
            picked["room"] = dict(session.room)
            if "room" not in changed:
                changed.append("room")
        self.kept = sid, picked
        self.host.choice_writer.write(Archive(self.host.store.path, session.cwd), sid,
                                      {**picked, "access": (session.next_access or session.access).stored()}, changed)

    def refresh_access(self):
        self.composer.access.populate(modes.mode_for(self), modes.default_for(self))
        self.show_waiting()
        self.adjust_hint()

    def can_choose_access(self):
        return (not self.closing and not self.host.updating and not self.retired
                and self.state in ("idle", "planning", "queued", "running", "stopping"))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit_header()  # The window resizes first, while this page still has its old height.

    def fit_header(self):
        if not hasattr(self, "about"):
            return
        room = self.height() - self.composer.minimumSizeHint().height() - 126
        if not self.notice.isHidden():
            room -= min(150, self.notice.sizeHint().height())
        if not self.progress.isHidden():
            room -= 48
        for part in (self.emblem, self.title):
            part.setVisible(room >= 68)

        self.about.setVisible(room >= 190 and self.thread_area.isHidden() and self.deletion.isHidden())

    def show_footer(self):
        self.hint.setVisible(not self.thread_area.isHidden() and self.deletion.isHidden())
        self.fit_header()

    def scroll_position(self, value):
        self.follow = self.thread_area.verticalScrollBar().maximum() - value < 55
        self.jump.setVisible(not self.follow and not self.thread_area.isHidden())

    def track_end(self, low, high):
        if self.follow:
            self.thread_area.verticalScrollBar().setValue(high)

    def bottom(self):
        self.follow = True
        self.jump.hide()
        bar = self.thread_area.verticalScrollBar()
        bar.setValue(bar.maximum())

    def show_chat(self, enabled):
        self.work.setStretch(self.start_index, 0 if enabled else 4)
        self.work.setStretch(self.lower_index, 0 if enabled else 5)
        self.start.setVisible(not enabled)
        self.thread_area.setVisible(enabled)
        self.show_footer()
        for part in (self.composer, self.notice, self.footer):
            part.setMaximumWidth(760 if enabled else 730)
        self.place_progress(enabled)
        if not enabled:
            self.clear_question()
            self.clear_permissions()
            self.jump.hide()
            self.follow = True
            self.works.clear()
            self.work_panel = self.draft_panel = None
            wipe(self.thread_body)
            self.end_thread()

    def append_message(self, content, user=False, *, waiting=None):
        panel = message(content, preferences(self.cfg)["font_size"], user, self.session.workdir)
        options = None
        if self.inquiry and waiting:
            q = self.inquiry.request
            if q.labels:
                options = questions.Choices(q.text, q.details, "")
        if options:
            self.clear_question()
            self.choices = ChoicePanel(self.composer.editor, options, waiting["multiple"], self.thread_area,
                                       custom=self.inquiry.request.custom)
            self.choices.submitted.connect(self.submit_choice)
            self.choices.dismissed.connect(self.dismiss_question)
            self.question_body = panel.body
            self.question_body.hide()
            panel.layout().insertWidget(1, self.choices)
        return self.append_panel(panel)

    def submit_choice(self):
        if self.foreground and self.inquiry:
            self.host.submit()

    def dismiss_question(self):
        if self.inquiry:
            self.stop()

    def clear_question(self):
        if self.choices:
            self.choices.detach()
            self.choices.deleteLater()
            self.question_body.show()
            self.choices = self.question_body = None

    def show_step(self, data):
        """Commands, changes and lookups appear in order, between the messages they belong to."""
        step = data["step"]
        if data["helper"]:
            if data["helper"] in self.helpers:
                self.helpers[data["helper"]].add(step)
            return
        if self.state not in ("running", "stopping"):  # stopping still tells how the open steps ended
            return
        self.last_event_at = time.monotonic()
        if step["kind"] == PLAN:
            self.plan_step = data
            self.plan_view.show_items(step["items"])
            self.plan_view.show()
            return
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
                work = Work(data["provider"], folded=folded)
                self.append_work(work)
        work.add(step)

    def append_work(self, work):
        self.clear_draft()
        self.append_panel(work)
        self.works.append(work)
        self.work_panel = work

    def show_draft(self, provider, text):
        """The answer as the client writes it. It is not stored and never replaces a finished message."""
        if self.state != "running" or self.inquiry:
            return
        self.last_event_at = time.monotonic()
        if not self.draft_panel:
            panel = Draft(provider, preferences(self.cfg)["font_size"])
            work = self.work_panel
            self.draft_panel = self.append_panel(panel), panel
            self.work_panel = work  # unfinished text does not split the steps around it
        self.draft_panel[1].show_text(text)

    def clear_draft(self):
        if self.draft_panel:
            band, _ = self.draft_panel
            self.draft_panel = None
            self.remove_panel(band)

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
        self.clear_draft()
        if self.live_step and self.state == "running" and not self.prompt and not self.inquiry:
            self.running_step(self.live_step)
        return self.append_panel(update_message(provider, text, preferences(self.cfg)["font_size"]))

    def show_updates(self, provider, texts):
        """A few stay readable where they were. Many in a row open on request, like in the clients themselves."""
        if len(texts) > FEW:
            size = preferences(self.cfg)["font_size"]
            notes = Notes(provider, texts, lambda text: update_message(provider, text, size))
            notes.head.head.pressed.connect(self.stay)  # what somebody opens keeps its place
            self.append_panel(notes)
        else:
            for text in texts:
                self.show_update(provider, text)

    def stay(self):
        self.follow = False

    def set_phase(self, description):
        self.phase.set_full(description)

    def running_step(self, step):
        self.live_step = step
        self.phase_icon.set_service(step.provider)
        self.last_event_at = time.monotonic()
        self.set_phase(ui("{client} · {role}", client=LABELS[step.provider], role=ui(step.role)))

    def helper_work(self, ident, provider, role, using=""):
        """Each helper has one block in the conversation, from its start to its end."""
        if ident not in self.helpers:
            work = self.helpers[ident] = HelperWork(provider, role, using)
            self.clear_draft()
            work.band = self.append_panel(work)
        return self.helpers[ident]

    def end_helper(self, ident, outcome):
        """The block stays where it is. A helper that never started leaves nothing behind."""
        work = self.helpers.pop(ident, None)
        if not work:
            return
        if outcome:
            work.finish(outcome)
        elif work.steps:
            work.finish({"ok": False, "elapsed": time.monotonic() - (work.since or time.monotonic())})
        else:
            self.remove_panel(work.band)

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

    def show_live_activity(self, provider, action, helper=None):
        """Only a safe tool category is shown. No commands, arguments or internal thoughts."""
        if helper:
            if helper in self.helpers:
                self.helpers[helper].act(action)
            return
        if (self.state != "running" or self.prompt or self.inquiry or not self.live_step
                or provider != self.live_step.provider):
            return
        if action in ACTIONS:
            self.set_phase(ui("{client} · {role}", client=LABELS[provider], role=ui(ACTIONS[action])))
            self.last_event_at = time.monotonic()

    def check_activity(self, now):
        """A quiet client changes only the status line. Never invent chat messages."""
        if (self.state == "running" and self.live_step and not self.prompt and not self.inquiry and not self.helpers
                and now - self.last_event_at >= 60):
            status = ui("{client} · 응답 대기 중", client=LABELS[self.live_step.provider])
            if self.phase.full != status:
                self.set_phase(status)

    def settle_updates(self, *, echo=0):
        """``echo``: how many of the last messages the answer repeats."""
        self.settle_work()
        self.live_step = None
        self.phase_icon.set_service(None)
        for panel in self.stage_updates[-echo:] if echo else ():
            self.remove_panel(panel)
        self.stage_updates.clear()

    def followup(self, number, text, *, received=False):
        # Journal commits and the serial worker can reach the UI in either order.
        if number in self.received:
            return
        if number not in self.followups:
            item = Request({"text": text}, preferences(self.cfg)["font_size"])
            self.followups[number] = item
            self.append_panel(item)
        item = self.followups[number]
        if received:
            self.received.add(number)
        if self.state == "idle":
            item.set_delivery(ui("다음 메시지에 함께 전달"))
        else:
            item.set_delivery(ui("추가 요청 접수") if received else ui("전달 대기 중"))

    def stopped_marker(self, reason=""):
        self.app_line(ui("작업 중단") if reason else ui("응답 중지됨"), reason)

    def unanswered_marker(self):
        self.app_line(ui("답변 없이 끝남"), ui("AI가 답을 남기지 않고 마쳤습니다. 바뀐 파일이 있을 수 있으니 확인한 뒤 다시 물어보세요."))

    def app_line(self, text, detail=""):
        """A line from Nexus itself, not from an AI."""
        panel = frame("message")
        body = box(panel, 0, 6)
        heading = row(spacing=8)
        heading.addWidget(label("Nexus", "strong"))
        heading.addWidget(label(text, "muted"))
        heading.addStretch()
        body.addLayout(heading)
        if detail:
            body.addWidget(label(detail, "desc", True))
        self.append_panel(panel)

    def append_panel(self, panel):
        if self.thread_area.isHidden():
            self.show_chat(True)
        panel.setMaximumWidth(740)
        band = row()
        band.addStretch(1)
        band.addWidget(panel, 10000)
        band.addStretch(1)
        self.thread_body.insertLayout(self.thread_body.count()-2, band)
        self.work_panel = None  # later steps start below this message
        if self.follow:
            QTimer.singleShot(0, self.bottom)
        return band

    def undo_submission(self, band, draft):
        """Failed local checks must leave the original request editable and unsent."""
        self.remove_panel(band)
        self.give_back(draft)

    def remove_panel(self, band):
        self.thread_body.removeItem(band)
        wipe(band)
        band.deleteLater()
        if self.thread_body.count() == 2 and not self.active_id:
            self.show_chat(False)

    def present(self, card, resolve):
        """A decision is a transient conversation item, never an editor replacement."""
        if self.prompt is not None or self.closing or self.bus.closed:
            card.deleteLater()
            resolve(False)
            return
        self.prompt = card
        self.bottom()
        band = self.append_panel(card)

        def finish(allowed):
            if self.prompt is not card:
                return
            self.prompt = None
            self.last_event_at = time.monotonic()
            self.remove_panel(band)
            self.refresh_controls()
            self.host.draw_list()
            resolve(allowed and not self.closing and not self.bus.closed)
            if not self.closing and self.prompt is None:
                self.focus_editor()

        card.decided.connect(finish)
        card.show()
        self.refresh_controls()
        self.host.draw_list()
        if self.foreground and not self.composer.editor.hasFocus():
            card.no.setFocus()

    def clear_permissions(self):
        for revoke in list(self.permission_grants.values()):
            revoke()

    def decision_receipt(self, provider, categories, outcome, key=None):
        """Only the current conversation can hold a revocable, in-memory grant."""
        scope = joined(tagged(k) for k in dict.fromkeys(categories)
                       if k in ("command", "read", "write", "network")) or tagged("ask")
        receipt = frame("message")
        bind(receipt, "accessibleName", tagged("ask"))
        line_ = row(receipt, spacing=8)
        line_.addWidget(pic("shield", 16, "muted"))
        line_.addWidget(service_label(provider, role="muted"))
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
        question = {"question": self.inquiry.question} if self.inquiry and self.state == "running" else None
        client = LABELS[question["question"]["provider"]] if question and self.prompt is None else None
        self.composer.enable_run(self.state, reply_to=client)
        self.refresh_room()
        for ctrl in (self.composer.provider, self.composer.effort, self.composer.access):
            ctrl.setEnabled(self.can_choose_access())  # during a task they are for the message after it
        if self.choices:
            self.choices.set_active(bool(question and self.prompt is None))
            self.question_body.setVisible(not self.choices.active)
        fixed = bool(self.choices and self.choices.active and not self.choices.custom)  # only the listed answers count
        if client:
            tip = ui("{client}에게 답변하기", client=client)
            if self.inquiry.count > 1:
                tip = ui("{client}에게 답변하기 · {number}/{count}", client=client,
                         number=self.inquiry.current, count=self.inquiry.count)
            if fixed:
                part = [f"{self.inquiry.current}/{self.inquiry.count}"] if self.inquiry.count > 1 else []
                tip = joined([ui("위에서 답을 선택하세요"), *part])
            self.composer.editor.setPlaceholderText(tip)
        self.resume.setVisible(bool(allow and self.session.retryable and not question and self.prompt is None))
        self.progress.setVisible(self.state != "idle" and not question)
        self.phase_icon.set_state(self.state in ("planning", "running", "organizing", "loading"),
                                  self.prompt is not None or self.state == "queued")
        self.interrupt_hint.setVisible(self.state in ("running", "planning", "queued") and self.prompt is None)
        locked = self.adding or (self.prompt is None and self.state in ("planning", "loading", "stopping", "organizing", "queued"))
        self.composer.editor.setReadOnly(locked or fixed)
        self.composer.add.setEnabled(not locked and not fixed and self.prompt is None)
        if self.prompt is not None:
            self.composer.editor.setPlaceholderText(strings(self.cfg)("draft"))
        self.adjust_hint()
        self.arrange()

    def refresh_efforts(self, *, switched=False, restore=None):
        self.composer.effort.populate(self.cfg, self.host.catalogs, self.composer.provider.choice(),
                                      switched=switched, restore=restore)

    def adjust_hint(self):
        key = "Enter" if preferences(self.cfg)["send_key"] == "enter" else "Ctrl + Enter"
        upcoming = self.session.next_access
        if self.reserves() and upcoming and upcoming.override and not self.other_model() and not self.inquiry and self.prompt is None:
            mode = ui(modes.ACCESS_NAMES[upcoming.override])
            tip = (ui("다음 메시지는 {mode} 권한으로 이어서 시작해요 · Ctrl+Enter로 지금 시작", mode=mode) if key == "Enter" else
                   ui("다음 메시지는 {mode} 권한으로 이어서 시작해요 · 한 번 더 누르면 지금 시작", mode=mode))
        elif self.reserves() and not self.inquiry and self.prompt is None:
            tip = (ui("Enter로 {client} 차례에 예약 · Ctrl+Enter로 지금 넘기기", client=self.next_client())
                   if key == "Enter" else
                   ui("Ctrl+Enter로 {client} 차례에 예약 · 한 번 더 누르면 지금 넘기기", client=self.next_client()))
        elif self.state in ("planning", "queued", "stopping") and self.other_model():
            tip = (ui("바꾼 모델, 추론, 권한은 이 작업이 끝난 뒤 보내는 메시지부터 적용돼요.") if upcoming else
                   ui("바꾼 모델과 추론은 이 작업이 끝난 뒤 보내는 메시지부터 적용돼요."))
        elif upcoming:
            tip = ui("다음 메시지부터 {mode} 권한을 사용해요. 진행 중인 작업의 권한은 유지돼요.",
                     mode=ui(modes.ACCESS_NAMES[upcoming.override]))
        elif self.prompt is not None:
            tip = strings(self.cfg)("pendingTip")
        elif self.state == "queued":
            tip = ui("이 폴더의 앞 작업이 끝나면 시작합니다.")
        elif self.state == "running" and not self.inquiry:
            tip = ui("{key}로 추가 요청 보내기", key=key) if self.accept else ui("작업을 준비하고 있어요")
        elif self.inquiry:
            if self.choices:
                tip = (ui("↑↓ 이동 · Space 선택 · Enter 전송 · Esc 취소") if self.choices.multiple else
                       ui("↑↓ 또는 숫자로 선택 · Enter 전송 · Esc 취소"))
            else:
                tip = ui("{key}로 답변 보내기 · Esc 취소", key=key)
        else:
            tip = ""
        self.hint.setText(tip)

    def show_deletion(self, count):
        self.hint.hide()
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
    followups = active("followups")
    append_message = active("append_message")
    set_state = active("set_state")
    show_chat = active("show_chat")
    followup = active("followup")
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
        super().showEvent(event)

    def build(self, folder):
        self.setWindowTitle("Nexus")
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
        self.duties.attach(self.roles_button)
        self.chat = self.create_chat(folder)
        self.pages.addWidget(self.chat)
        self.keys = []
        for key, action in (("Ctrl+N", self.from_chat(self.new)), ("Ctrl+K", self.from_chat(self.focus_search)),
                            ("Ctrl+,", lambda: self.settings or self.open_settings()),
                            ("Ctrl+O", self.from_chat(self.pick_project)), ("Ctrl+J", self.from_chat(self.panel)),
                            ("Ctrl+B", self.from_chat(self.toggle_nav)), ("F1", self.open_guide)):
            sc = QShortcut(key, self)
            sc.activated.connect(action)
            self.keys.append(sc)
        self.update_project()
        self.arrange()

    def from_chat(self, action):
        """A shortcut for the chat screen returns there first."""
        def run():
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
        h.addStretch()
        self.usage_button = button(ui(" 사용량"), "flat", "gauge", ui("사용량과 남은 한도 보기"), 16)
        h.addWidget(self.usage_button)
        self.roles_button = button(ui(" 메인 AI"), "flat", "branch", ui("역할 분담 보기"), 16)
        h.addWidget(self.roles_button)
        self.status_button = button(ui(" 작업 현황"), "flat", "panel", ui("작업 현황 열기 / 닫기  Ctrl+J"), 16)
        self.status_button.clicked.connect(lambda: self.panel())
        h.addWidget(self.status_button)
        layout.addWidget(header)

    def update_project(self):
        self.refresh_access()
        path = Path(self.session.cwd)
        short = self.project.fontMetrics().elidedText(path.name or str(path), Qt.TextElideMode.ElideMiddle, 190)
        self.project.setText(" " + short.replace("&", "&&"))
        self.project.setAccessibleDescription(self.session.workdir)
        self.setWindowTitle(f"{path.name or path}  ·  Nexus")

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
        pick = menu.addAction(icon("folder"), ui("다른 폴더 선택…"))
        explore = menu.addAction(icon("open"), ui("탐색기에서 열기"))
        recent = [p for p in preferences(self.cfg)["recent"] if p != self.session.cwd]
        if recent:
            menu.addSeparator()
        old = {menu.addAction(path.replace("&", "&&")): path for path in recent}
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
        if selected in old:
            self.new(folder=old[selected])
        menu.deleteLater()

    def pick_project(self):
        if self.can_switch():
            folder = QFileDialog.getExistingDirectory(self, ui("작업 폴더 선택"), self.session.cwd)
            if folder:
                self.new(folder=folder)

    def attach(self):
        full=modes.mode_for(self)=="full"
        files, _ = QFileDialog.getOpenFileNames(self, ui("참고할 파일 선택") if full else ui("참고할 프로젝트 파일 선택"), self.session.workdir)
        if not files:
            return
        try:
            base = Path(self.session.workdir).resolve()
            paths=[]
            for name in files:
                path=Path(name).resolve(strict=True)
                if not path.is_file():
                    raise ValueError
                if path.is_relative_to(base):
                    paths.append(str(path.relative_to(base)))
                elif full:
                    paths.append(str(path))
                else:
                    self.tell(ui("작업 폴더 안에 있는 파일만 선택해 주세요. 외부 파일은 요청에 경로를 직접 적을 수 있습니다."))
                    return
        except (OSError, ValueError, RuntimeError):
            self.tell(ui("파일이 이동됐거나 읽을 수 없습니다. 작업 폴더와 경로를 확인해 주세요."))
            return
        editor = self.composer.editor
        # Keep new instructions on their own line, even when they end in a
        # filename. A blank line terminates the localized attachment list.
        editor.appendPlainText(ui("참고 파일 경로\n") + "\n".join(paths) + "\n\n")
        editor.moveCursor(QTextCursor.MoveOperation.End)
        editor.setFocus()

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
        if self.want_nav and self.width() < 1170 and not self.activity.isHidden():
            self.panel(False)
        self.arrange()

    def panel(self, show=None):
        if show is None:
            show = self.activity.isHidden()
        self.activity.setVisible(show)
        set_role(self.status_button, "active" if show else "flat")
        self.arrange()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, "chat", None) is not None:
            self.arrange()

    def arrange(self):
        self.nav.setVisible(self.want_nav and (self.activity.isHidden() or self.width() >= 1170))
        small = self.width() - (self.nav.width() if not self.nav.isHidden() else 0) - (self.activity.width() if not self.activity.isHidden() else 0) < 715
        self.roles_button.setText(ui(" 메인 AI") if not small else "")
        self.status_button.setText(ui(" 작업 현황"))
        self.chat.fit_header()

    def keyPressEvent(self, event):
        if self.prompt is not None and event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.prompt.reject()
            return
        if (event.key() == Qt.Key.Key_Escape and not event.isAutoRepeat() and not event.modifiers()
                and not self.composer.editor.composing and self.state in ("running", "queued", "planning")):
            event.accept()
            self.stop()
            return
        super().keyPressEvent(event)

    def refresh_services(self):
        self.usage.sync()
        self.composer.provider.populate(self.cfg, self.catalogs)


    def refresh_navigation(self):
        allow = self.can_navigate()
        free = allow and not self.has_work()
        self.usage.manage.setEnabled(free)
        for ctrl in (self.fresh, self.recents, self.project, self.down):
            ctrl.setEnabled(self.can_switch())
        self.create_group.setEnabled(allow)
        if self.settings:
            self.settings.sync()
