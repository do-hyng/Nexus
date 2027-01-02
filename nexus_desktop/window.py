"""One window owns shared services. Each live conversation owns its editor, events and worker."""
from __future__ import annotations

import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import uuid
import subprocess
import time

from PySide6.QtCore import QEvent, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QDialog

from nexus_desktop.locales.interface import activate, bind, count_ui, duration, joined, retranslate, ui
from nexus_desktop.locales.notifications import notice
from nexus_terminal import app, images, inquiries, leftovers, planner, providers, scratch, team
from nexus_terminal.lead import key_for as main_key
from nexus_terminal.planner import COMPACT
from nexus_terminal.config import EFFORT_NAME, PROVIDERS, ConfigError, ConfigStore
from nexus_terminal.providers import LABELS
from nexus_terminal.sessions import InboxClosed, Journal
from nexus_terminal.steps import READ, RUNNING, SEARCH, THINK, WEB, restored
from nexus_terminal.textutil import one_line, public_text, redact, trim_message
from .engine import (
    ROLE_LOCK,
    UNRECORDED, UNSAVED, Archive, DesktopSession, Dispatch, available_models, edit_preferences, model_used, preferences, save_folder,
    starting_folder, strings, ui_error,
)
from .commands import command_notice, command_word, compact_args, unsupported
from .details import CountUp
from .settings import AGENTS, GUIDE, Settings, change_access_mode
from . import meeting, modes, phrases, questions, room
from .permission_ui import ToolPrompt, RetryPrompt
from .library import Library, SidebarState
from .organize import DeleteDialog, GroupDialog, RenameDialog
from .outputs import Removal, recycle
from .visuals import Question, apply_style, icon
from .timeline import CodeView, HelperWork
from .widgets import TextView, files_in
from .workspace import SAVE_AGAIN, About, ChoiceWriter, ConversationView, Opening, Workspace, animated
from .writers import Writers

SLICE = .012  # seconds of drawing before the window answers again
CLOSE_TIME = 1.0  # seconds for stopping all clients
SAVE_TIME = 4.0  # a write already underway may take longer
SETTLED = 1500  # ms after the start, when the services have been asked first


def saved_words(text, short):
    """A single message has already been separated from any later additions."""
    return questions.readable(text, request=True, sizes=[], short=short)


@contextmanager
def hold_starts(page):
    """A permission dialog can run callbacks. Apply the choice before launching ready work."""
    page.holds += 1
    try:
        yield
    finally:
        page.holds -= 1
        page.start_held()


class Conversation(ConversationView):
    """No callback in this page can change the target of a different conversation."""

    received_event = Signal(str, object)

    def __init__(self, host, folder):
        super().__init__(host.pages)
        self.host = host
        self.bus, self.store = host.bus, host.store
        self.holds, self.held_starts = 0, []
        self.lane = None
        self.retired = False
        self.saver = QTimer(self)
        self.saver.setSingleShot(True)
        self.saver.timeout.connect(self.save_again)
        self.parked_draft = False
        self.received_event.connect(self.handle, Qt.ConnectionType.QueuedConnection)
        self.session = DesktopSession(ConfigStore(self.store.path), folder, self.received_event.emit, closing=lambda: host.closing)
        self.session.leases = host.writers.leases
        self.local_id = "local-" + uuid.uuid4().hex
        self.active_id = None
        self.state = "idle"
        self.ignore_plan = self.compacting = False
        self.awaiting_stage = False
        self.caption = ""
        self.unread = False
        self.started_at = time.time()
        self.launch_time = time.monotonic()
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick)
        self.input_preview = None
        self.token_timer = QTimer(self, singleShot=True, interval=65)
        self.token_timer.timeout.connect(self.paint_stream_counts)
        self.build_chat()
        self.composer.editor.key = preferences(self.cfg)["send_key"]
        # The list closes just before its choice is applied. What was ready starts after that.
        self.composer.permission_list.closed.connect(self.start_held, Qt.ConnectionType.QueuedConnection)
        self.typing = False
        self.prepare_choice = QTimer(self, singleShot=True, interval=250)
        self.prepare_choice.timeout.connect(lambda: self.check_login(selected=True))
        self.composer.provider.activated.connect(self.prepare_after_choice)
        # A paste submitted in the same event has already taken the ordinary login path.
        self.composer.editor.content_changed.connect(self.check_login, Qt.ConnectionType.QueuedConnection)
        self.host.providerChanged.connect(self.forget_login)

    def forget_login(self, name):
        if (checking := self.session.checking) and checking[0] == name:
            self.session.checking = None

    def prepare_after_choice(self):
        # Arrow keys can pass several services before the user settles on one.
        if self.typing and self.state == "idle":
            self.prepare_choice.start()

    def typing_message(self):
        editor = self.composer.editor
        return editor.has_text and not command_word(editor.toPlainText())

    def check_login(self, *, selected=False):
        if self.closing or self.state in ("loading", "organizing"):
            return  # wait for the destination's folder and model
        was, self.typing = self.typing, self.typing_message()
        if not self.typing or self.bus.closed or self.inquiry or self.host.login_procs:
            return
        name = self.composer.provider.service()
        if was and not selected:
            return
        if selected and (not self.foreground or self.state != "idle"
                         or self.session.checking and self.session.checking[0] == name):
            return
        if name and self.host.enabled(name):
            folder = self.session.workdir

            def check():
                status = providers.probe(name, folder)
                return status if status.ready else None

            def ready(job):
                if not self.retired and not self.bus.closed and not job.cancelled() and not job.exception() and job.result():
                    self.received_event.emit("checked", job)

            self.session.checking = name, time.monotonic(), folder, self.bus.info.submit(check)
            self.session.checking[-1].add_done_callback(ready)

    @property
    def choosing_access(self):
        return bool(self.holds) or not self.composer.permission_list.isHidden()

    def defer_start(self, start):
        """Work that is ready waits for a permission choice that is open, in a dialog or in the list."""
        if not self.choosing_access:
            return False
        self.held_starts.append(start)
        return True

    def start_held(self):
        if not self.choosing_access:
            held, self.held_starts = self.held_starts, []
            for start in held:
                start()

    def start_early(self, job):
        if self.defer_start(lambda: self.start_early(job)):
            return
        session, checking = self.session, self.session.checking
        if (not checking or checking[-1] is not job or not self.foreground or not self.can_navigate()
                or not self.typing_message() or session.pending or checking[0] in session.pool.hot or self.host.login_procs
                or self.composer.provider.service() != checking[0] or not self.host.enabled(checking[0])):
            return
        choice, catalog = self.model_choice(), self.host.shared.get(checking[0])
        if choice[0] == team.MEETING:
            return
        self.run_job(lambda: session.start_early(checking, choice, catalog), lambda *_: None)

    @property
    def key(self):
        return self.active_id or self.local_id

    @property
    def busy(self):
        return self.state != "idle" or self.adding

    def can_navigate(self):
        return not self.busy and not self.host.updating and not self.closing

    def has_draft(self):
        return self.composer.editor.has_text

    def run_job(self, action, done):
        if self.retired:
            return
        if self.lane is None:
            self.lane = ThreadPoolExecutor(1, thread_name_prefix="nexus-chat")
        self.bus.submit(action, done, lane=self.lane)

    def park(self):
        """Keep the transcript and editor, without an idle provider or worker thread."""
        if self.busy or self.foreground or self.lane is None or self.retired:
            return
        lane = self.lane

        def release(*_):
            if not self.retired and not self.busy and not self.foreground and self.lane is lane:
                lane.shutdown(wait=False)
                self.lane = None

        self.run_job(self.session.close, release)

    def retire(self):
        if self.retired:
            return
        self.retired = True
        self.session.checking = None
        self.clock.stop()
        self.token_timer.stop()
        self.prepare_choice.stop()
        self.saver.stop()
        self.clear_permissions()
        if self.messages.held:
            self.take_back(abort=True)  # never sent, so this is a draft as well
        for editor in (self.composer.editor, self.choices.editor if self.choices else None):
            if editor:
                editor.forget(editor.captures)  # a draft ends with its page
        if self.lane is None and self.session.unstored:  # a parked chat has no thread, but still something to store
            self.lane = ThreadPoolExecutor(1, thread_name_prefix="nexus-chat")
        if self.lane is not None:
            self.lane.submit(self.session.close)
            self.lane.shutdown(wait=False)

    def clear_task(self):
        self.composer.effort.pick(None)
        self.composer.provider.populate(self.cfg, self.host.catalogs, (None, None))
        self.arrange()

    def finish_paused(self):
        if not self.can_navigate() or not self.session.pending:
            return
        self.clear_permissions()
        self.tell()
        self.set_state("stopping", ui("작업 중단 및 기록 저장 중"))

        def finished(_, error):
            if error:
                self.tell(error)
            self.set_state("idle")
            if self.session.unstored:
                self.save_later()
            self.host.reload_list()
            self.focus_editor()

        self.run_job(self.session.finish_paused, finished)

    def accepts_message(self, text):
        if unsupported(text):
            self.tell(command_notice())
            return False
        if self.notice_label.text() and self.notice_label.text() == command_notice():
            self.tell()
        return True

    def retry(self):
        if self.can_navigate() and self.session.retryable and not self.host.login_procs:
            text = self.session.pending[0].request
            if self.accepts_message(text):
                self.plan_and_run(text, self.session.last_options.copy(), True)

    def begin_plan(self, options):
        if self.session.checking and self.session.checking[0] != self.composer.provider.service():
            self.session.checking = None
        for name, entry in self.host.shared.items():
            self.session._catalogs.setdefault(name, entry)  # a new or reopened chat need not read the lists again
        self.tell()
        self.ignore_plan = False
        self.messages.begin()
        # What this task runs with. A later pick is for the next message, and a retry keeps the first choice.
        self.sent_choice = (options.get("provider"), options.get("model")), options.get("effort")
        self.sent_roles = self.session.pin_roles(self.cfg)
        # Automatic can denote a different main AI by the time the user retries.
        self.retry_target = None

    def compact(self, options, focus=""):
        """The chosen AI shortens its own conversation, the way its client does.

        Nothing is said in this chat meanwhile: a task that was cut short keeps its retry, and no other AI hears of it."""
        session, pane = self.session, self.activity
        draft = self.composer.editor.take()
        remaining = draft if focus else ""
        self.begin_plan(options)
        self.compacting = True
        picks, session.picks = session.picks, []
        self.set_state("planning", ui("작업 준비 중"))

        follow = focus if self.composer.provider.service() == "agy" else ""
        access = modes.mode_for(self)

        def sent():
            nonlocal remaining
            remaining = follow  # Antigravity only received the bare command.

        def over(waiting, *, compacted=False):
            session.picks = [*waiting, *session.picks]
            self.compacting = False
            self.set_state("idle")
            if remaining and self.handing_over:
                # Ctrl+Enter starts the newly queued request. Keep the interrupted follow-up as a draft.
                self.give_back(remaining)
                goes_on = self.finish_messages()
            elif remaining:
                # ACP reliably accepts the bare command. Only start the requested work after it succeeds,
                # in the same chat and under the original selection. A retry retries the work alone.
                if (compacted and not session.cancel.is_set() and self.can_navigate() and not session.unsaved
                        and modes.mode_for(self) == access and self.composer.provider.service() == "agy"
                        and self.host.shown_choice(self) == options and not self.changed_roles()):
                    self.plan_and_run(remaining, options, waited=True)
                    return True
                self.take_back(abort=True)
                self.give_back(remaining)
                goes_on = False
            else:
                goes_on = self.finish_messages()
            self.focus_editor()
            if session.unsaved and not goes_on:
                self.tell(ui(UNSAVED))
            if session.unstored:
                self.save_later()
            return goes_on

        def ready(plan, error):
            if self.defer_start(lambda: ready(plan, error)):
                return
            if error or self.ignore_plan or self.closing:
                self.take_back(abort=True)
                over(picks)
                if error and not self.ignore_plan:
                    self.tell(error)
                return
            mode = modes.mode_for(self)
            if mode != session.planned_mode:
                self.run_job(lambda: session.reauthorize(plan), ready)
                return
            stage = plan.stages[0]
            session.cancel.clear()
            pane.reset()
            self.set_state("running", ui("{client} · 대화 압축 중", client=LABELS[stage.provider]))
            self.run_job(lambda: session.compact(plan, picks, mode, focus="" if follow else focus, on_sent=sent),
                         lambda result, error: finished(stage, result, error))

        def finished(stage, result, error):
            answer, limits, reason, waiting = (None, {}, error, picks) if error else result
            if answer:
                pane.count(answer)
                self.host.usage.record(answer, limits, session.journal.accounts.get(stage.provider))
                self.host.usage.sync()
            seconds = time.monotonic() - self.launch_time
            if reason:
                desc, reason = ui("압축하지 못했습니다"), notice(redact(reason))
                self.app_line(desc, reason)
                pane.notes.append(reason)
            else:
                desc = ui("대화를 압축했습니다")
                self.compacted_marker(stage.provider)
            pane.summary = joined((desc, duration(seconds)), "   ·   ")
            pane.live.clear()
            goes_on = over(waiting, compacted=not reason)
            self.host.task_finished(self, not reason and not goes_on)

        self.run_job(lambda: session.prepare(COMPACT, options), ready)

    def plan_and_run(self, text, options, retry=False, waited=False):
        """``waited``: the message was held back until now, so the input may hold something newer."""
        self.begin_plan(options)
        if not self.active_id:
            self.caption = one_line(public_text(images.shown(text)), 100)
            self.parked_draft = False
        self.started_at = time.time()
        client = self.composer.provider.service()
        if retry:
            stage = self.session.pending[0].stages[0]
            self.retry_target = stage.provider, stage.model, stage.effort
            client = stage.provider
        picks, self.session.picks = self.session.picks, []
        # Only the new typed message is known here. A retry can send a different prompt.
        self.input_preview = CountUp((len(text.encode("utf-8", "replace")) + 3) // 4) if text and not retry else None
        self.new_status(turn=True)
        opening = Opening(self) if not retry and self.thread_area.isHidden() and self.isVisible() and animated() else None
        self.set_state("planning", client=client)
        unknown = retry and self.session.journal.state == "uncertain"
        if not retry:
            if not waited:
                self.bottom()
            sent = self.turn_start = self.append_message({"text": text}, True)
            # A paused task ends first, and counts as a turn of its own.
            self.starts[self.session.journal.rounds + 1 + bool(self.session.pending)] = sent
            if not waited:
                draft = self.composer.editor.take()
            if opening:
                opening.begin()

        def abort(error=""):
            self.session.picks = picks + self.session.picks
            self.take_back(abort=True)
            if waited:
                self.remove_panel(sent)
                self.give_back(text)
            elif not retry:
                self.undo_submission(sent, draft)
                if not self.active_id:
                    self.caption = ""
                    self.parked_draft = not self.foreground
            self.set_state("idle")
            if error and not self.ignore_plan:
                self.tell(error)
            if self.session.unstored:
                self.save_later()
            self.focus_editor()

        def prepare():
            if self.ignore_plan:
                return
            # Finish placing a held answer in the previous plan before copying or closing that turn.
            if self.session.held:
                self.session.save_again()
                if self.session.held:
                    raise ConfigError(UNSAVED)
            if not retry:
                return self.session.prepare(text, options)
            if not self.session.retryable:
                raise ConfigError("이어갈 단계가 없습니다.")  # it was stored as ended meanwhile
            original = copy.deepcopy(self.session.pending[0])
            return self.session.prepare(text, options, retry=original)

        def ready(plan, error):
            if error or self.ignore_plan or self.closing:
                abort(error)
                return
            mode = modes.mode_for(self)
            if mode != self.session.planned_mode:
                self.run_job(lambda: self.session.reauthorize(plan), ready)
                return
            if unknown:
                self.present(RetryPrompt(self, plan.stages[0]),
                             lambda approved: start(plan, mode, approved))
            else:
                start(plan, mode, True)

        def renewed(plan, error):
            # The user already agreed to continue. Only the permission is new.
            if error or self.ignore_plan or self.closing:
                abort(error)
            else:
                start(plan, self.session.planned_mode, True)

        def start(plan, mode, approved):
            if not approved or self.closing or self.ignore_plan:
                abort()
                return
            def begin():
                if self.defer_start(begin):
                    return
                if self.closing or self.ignore_plan or self.session.access is not access:
                    self.host.writers.finish(self, closing=self.closing)
                    abort()
                    return
                selected = modes.mode_for(self)
                if selected != mode:
                    self.host.writers.finish(self, closing=self.closing)
                    self.set_state("planning", client=client)
                    self.run_job(lambda: self.session.reauthorize(plan), renewed)
                    return
                execute(plan, selected)

            access = self.session.access
            if not plan.writes:
                begin()
                return
            # Direct chats can share a project. Legacy private output folders stay exclusive.
            shared = self.session.journal.output is None
            if not self.host.writers.submit(self, self.session.workdir, begin, shared=shared):
                self.unsend = abort
                self.set_state("queued", ui("폴더 사용 대기 중"))

        def execute(plan, mode):
            def completed(code, error):
                if retry and self.awaiting_stage:
                    self.take_back(abort=True)
                if not retry and self.session.unclaimed is plan:
                    # The lease or a local check failed. Nothing was sent or queued for a retry.
                    self.session.unclaimed = None
                    if self.messages.waiting:
                        self.take_back(abort=True)
                    self.undo_submission(sent, text if waited else draft)
                elif not retry:
                    self.composer.editor.settle(text)
                self.finished(code, error)

            self.session.queued_picks, self.session.picks = self.session.picks, []
            self.session.cancel.clear()
            self.received.clear()
            self.awaiting_stage = True
            self.activity.reset()
            for note in plan.notes:
                self.activity.notes.append(notice(redact(note)))
            if not waited:
                self.bottom()
            if not retry:
                self.arrange()  # the input was cleared before, and may hold the next message by now
            else:
                self.append_message({"role": ui("이어서 실행"), "text": ui("중단된 작업을 같은 대화에서 이어갑니다.")})
            self.stopped_reason = ""
            self.set_state("running", client=plan.stages[0].provider)
            self.focus_editor()
            self.run_job(lambda: self.session.execute_gui(
                plan, options, retry, confirmed=unknown, approved_mode=mode, picks=picks), completed)

        self.run_job(prepare, ready)

    def apply_message(self, action, text, *, entered=False):
        """Only carry out the decision. The editor may already contain a newer draft."""
        if action == "keep":
            return False
        if action == "long":
            self.tell(ui("요청은 최대 {limit:,}자까지 입력할 수 있습니다.", limit=planner.MAX_REQUEST))
        elif action == "command":
            self.host.run_command(text)
        elif action == "start":
            if entered:
                if self.can_navigate():
                    if not any(self.host.enabled(p) for p in PROVIDERS):
                        self.host.open_settings()
                    else:
                        return self.host.launch(self, text)
            else:
                self.show_waiting()
                if self.host.launch(self, text, waited=True):
                    return True
                self.give_back(text)
        elif action == "return":
            self.show_waiting()
            self.give_back(text)
        elif action == "add":
            self.show_waiting()
            self.add(text, held=not entered)
        else:
            if text:
                self.composer.editor.take()
            self.show_waiting()
            self.bottom()
            if action == "handover":
                self.stop()
            elif action == "wait":
                self.host.look_ahead(self)
        return False

    def add(self, text, *, held=False):
        folder, sid = self.session.cwd, self.active_id
        sending = self.session.submitting()
        if not held:
            self.composer.editor.take()
        item = self.enqueue(text, sending=sending)
        self.refresh_controls()

        def store():
            def noted(number):
                if self.closing:
                    raise InboxClosed()  # roll back an addition still being stored when the window closed
                sending.noted(number)

            receipt = None
            try:
                receipt = Journal(self.store.path, folder).enqueue(text, sid, noted)
                return receipt
            except InboxClosed:
                return None  # the turn closed between Enter and the insert
            finally:
                if not receipt:
                    sending.number = None  # the insert may have rolled back after noted()
                sending.set()

        def added(result, error):
            if error or result is None:
                self.queue.discard(self.queue.take(item))
            else:
                self.composer.editor.settle(text)
                _, number, role = result
                self.activity.notes.append(ui("추가 요청 {number} · {role} 대기열에 저장", number=number, role=ui(role)))
            outcome = "error" if error else "closed" if result is None else "saved"
            self.apply_message(*self.routing().stored(outcome, unfinished=self.session.turn.unfinished))
            if error:
                self.tell(error)
            self.refresh_controls()
            self.focus_editor()
            if self.state == "idle" and not self.closing:
                self.park()
                self.host.page_changed(self)

        self.bus.submit(store, added, info=True)

    def end_inquiry(self, *, answered=False, more=False):
        if self.inquiry:
            # Return the question to its original place in the transcript. Without an answer its options still matter.
            question, self.asked_in = self.asked_in, None
            self.question_slot.removeWidget(question)
            if self.inquiry.request.labels and not answered:
                question.body.raw = self.inquiry.question["text"]
                question.body.update_text(preferences(self.cfg)["font_size"])
            self.append_panel(question, self.question_at)
        if more:
            self.choices.between()
            self.focus_editor(asking=True)
        else:
            self.clear_question()

    def stop(self):
        self.session.checking = None
        self.composer.permission_list.hide()
        if self.state == "queued":
            self.ignore_plan = True
            self.held_starts.clear()
            self.host.writers.finish(self, closing=self.closing)
            self.unsend()  # nothing was sent yet, so the words go back to the input
            return
        if self.state == "planning":
            self.ignore_plan = True
        elif self.state == "running":
            self.session.cancel.set()
            if self.inquiry:
                self.inquiry.reply(None)
            self.end_inquiry()
        else:
            return
        self.set_state("stopping", ui("작업 중단 및 기록 저장 중"))
        self.clear_permissions()
        if self.prompt is not None:
            self.prompt.reject()

    def set_state(self, state, description="", *, client=""):
        """``client``: this one has the turn, so its own words say what goes on."""
        opening = self.state in ("loading", "organizing")
        self.state = state
        if state in ("loading", "updating"):
            self.session.checking = None
        if state in ("idle", "planning"):
            self.seen_choice = self.model_choice()
        if state != "running":
            self.live_step = None
        if state in ("idle", "stopping"):
            self.token_timer.stop()
            self.input_preview = None
            self.elapsed.setToolTip("")
            self.elapsed.setAccessibleDescription("")
        if state == "idle":
            self.accept = False
            self.settle_work()
            if self.session.apply_next_access():
                self.clear_permissions()
                self.run_job(self.session.close_clients, lambda _, error: self.tell(error) if error else None)
            self.refresh_access()
            if self.foreground:
                self.host.update_project()
            self.clock.stop()
            self.elapsed.clear()
            self.end_inquiry()
        elif state == "stopping":
            self.display_elapsed(time.monotonic())
        else:
            self.launch_time = time.monotonic()
            self.tick()
            self.clock.start()
            if self.host.live_tokens and self.input_preview and state in ("planning", "running"):
                self.update_tokens()
                if not self.token_timer.isActive():
                    self.token_timer.start()
        if client:
            self.client_phase(client)
        else:
            self.set_phase(description)
        self.refresh_controls()
        self.host.page_changed(self)
        if opening and state == "idle" and not self.closing:
            self.check_login(selected=True)

    def refresh_live_tokens(self):
        """Toggle only the live display, leaving the current request and completed reports intact."""
        self.token_timer.stop()
        if self.input_preview:
            self.input_preview.shown = self.input_preview.target
        for key, preview in self.activity.live.items():
            if counter := preview.get("counter"):
                counter.shown = counter.target
            if key in self.helpers:
                self.helpers[key].show_tokens(preview if self.host.live_tokens else {})
        if self.state in ("planning", "running", "stopping"):
            self.elapsed.setToolTip("")
            self.elapsed.setAccessibleDescription("")
            if self.host.live_tokens and (self.input_preview or self.state == "running"):
                self.update_tokens()
            else:
                self.display_elapsed(time.monotonic())

    def paint_stream_counts(self):
        # A single timer follows the latest known target of each participant. A completed
        # stream drops its cursor immediately, even with a timer callback still queued.
        if self.bus.closed or not self.host.live_tokens or self.state not in ("planning", "running"):
            return
        more = self.input_preview and self.input_preview.advance()
        if self.state != "planning":
            for key, preview in self.activity.live.items():
                if counter := preview.get("counter"):
                    more = counter.advance() or more
                    if key in self.helpers:
                        self.helpers[key].show_tokens(preview)
        self.update_tokens()
        if more:
            self.token_timer.start()

    def update_tokens(self):
        if not self.host.live_tokens:
            return
        report = (ui("≈ 표시는 입력한 메시지 길이로 추정한 값입니다. CLI가 사용량을 보내면 교체됩니다.")
                  if self.input_preview else self.activity.report(self.activity.direction))
        self.elapsed.setToolTip(report)
        self.elapsed.setAccessibleDescription(report)
        self.display_elapsed(time.monotonic())

    def token_direction(self, direction, helper=None):
        """A file read can begin before the CLI reports its cost. Never invent a count."""
        if self.state != "running" or (helper and helper not in self.helpers):
            return
        if direction == "output":
            self.input_preview = None
        preview = self.activity.live.get(helper or None)
        if preview and preview["direction"] != direction:
            preview["direction"] = direction
            if helper and self.host.live_tokens:
                self.helpers[helper].show_tokens(preview)
        if self.activity.direction != direction:
            self.activity.direction = direction
            self.update_tokens()

    def display_elapsed(self, now):
        """What stands behind the words of the status line: in the client's own words while those are up."""
        provider, seconds = self.client, now - self.launch_time
        own = bool(provider)
        parts = [phrases.duration(seconds) if own else duration(seconds)]
        if self.host.live_tokens:
            if self.input_preview and self.state in ("planning", "running"):
                number = f"≈{self.input_preview.shown:,}"
                parts.append(f"↑ {number} tokens" if own else ui("↑ {incoming} 토큰", incoming=number))
            elif self.state in ("running", "stopping") and not self.ignore_plan and (tokens := self.activity.running_tokens(own)):
                parts.append(tokens)
        if provider == "claude" and self.thought:
            parts.append(self.thought)
        if self.state in ("running", "planning", "queued") and self.prompt is None:
            parts.append(phrases.interrupt(provider) if own else ui("Esc로 중단"))
        bind(self.elapsed, "text", joined(parts, " • " if provider == "codex" else " · ", "({})"))

    def tick(self):
        now = time.monotonic()
        self.display_elapsed(now)
        for work in (*self.works, *self.helpers.values()):
            work.tick(now)

    @Slot(str, object)
    def handle(self, event, data):
        if event=="permission":
            self.request_permission(data)
            return
        if event == "withdrawn":  # the helper that asked has stopped
            if self.prompt is not None and self.asked is data:
                self.prompt.reject()
            return
        if self.bus.closed:
            return
        if event == "identity":
            self.host.usage.observe(*data)
            return
        if event == "checked":
            self.start_early(data)
            return
        if event == "catalog":
            name, entry = data["name"], data["entry"]
            status = self.host.states.get(name)
            if (status and self.host.enabled(name) and
                    (status.fingerprint != entry.fingerprint
                     or entry.client_version and entry.client_version != status.version
                     or providers.reported(entry.models) and not self.host.listed(name))):
                self.host.refresh_provider(name, recent=entry)
            return
        if isinstance(data, dict) and "turn" in data:
            # A queued update can outlive its crew. Keep it until the next task resets this view.
            if self.awaiting_stage or data["turn"] is not self.session.turn:
                return
        pane = self.activity
        if event == "access":
            self.clear_permissions()
            self.refresh_access()
            pane.notes.append(ui("권한 변경 · {mode}", mode=ui(modes.ACCESS_NAMES[data["mode"]])))
        elif event == "account":
            self.show_choice(data)
        elif event == "inquiry":
            if self.closing or self.session.cancel.is_set() or self.state != "running" or self.inquiry is not None:
                data.reply(None)
                return
            self.clear_draft()
            self.stage_updates.clear()
            self.messages.gate = "before"
            if self.prompt is None:
                self.bottom()
            self.question_at = self.thread_body.count() - 2
            self.show_question(data)
            self.refresh_controls()
            self.host.draw_list()
        elif event == "checkpoint":
            self.deliver(data["undelivered"], data["positions"])
            first = not self.active_id
            self.active_id = data["sid"]
            if first:
                self.host.page_changed(self)
            self.keep_choices()
            self.apply_message(*self.routing().checkpoint(data["route"]))
            self.refresh_controls()
        elif event == "stage":
            self.awaiting_stage = False
            self.settle_updates()
            self.new_status()
            step = data["stage"]
            if self.state == "running":
                self.running_step(step)
                self.token_direction("input")
        elif event == "helper":
            self.show_helper(data)
        elif event == "tokens":
            if self.state in ("running", "stopping"):
                key = data.get("helper")
                if key is not None and key not in self.helpers:
                    return  # a late preview must never be added to the helper's final usage
                self.input_preview = None
                streaming = ("counter" in pane.live.get(key, {}) and pane.direction == "output"
                             and pane.live[key]["direction"] == "output")
                pane.preview(data)
                if not self.host.live_tokens:
                    return  # keep the latest snapshot ready for /tokens, without repainting
                if "counter" in pane.live[key] and self.state == "running":
                    if not self.token_timer.isActive():
                        self.token_timer.start()
                    if streaming and pane.direction == "output":
                        return
                if key is not None:
                    self.helpers[key].show_tokens(pane.live[key])
                self.update_tokens()
        elif event == "activity":
            if data["action"] in ("read", "web"):
                self.token_direction("input", data.get("helper"))
            elif data["action"] in ("compose_command", "compose_file"):
                self.token_direction("output", data.get("helper"))
            if data.get("helper") in self.helpers:
                self.helpers[data["helper"]].act(data["action"])
        elif event == "waiting":
            self.wait_for_helpers(data["idle"])
        elif event == "step":
            step = data["step"]
            if step["kind"] in (READ, SEARCH, WEB):
                self.token_direction("input", data.get("helper"))
            elif step["kind"] == THINK and step.get("state") == RUNNING:
                self.token_direction("output", data.get("helper"))
            self.show_step(data)
        elif event == "draft":
            if data["text"]:
                self.token_direction("output", data.get("helper"))
            if not data.get("helper"):
                self.show_draft(data["provider"], data["text"])
            elif data["helper"] in self.helpers:
                self.helpers[data["helper"]].show_draft(data["text"])
        elif event == "said":
            if data["helper"] in self.helpers:
                self.helpers[data["helper"]].say(data["text"])
        elif event == "message":
            text = data["text"]
            if self.state in ("running", "stopping"):  # also the last words of an interrupted answer
                self.stage_updates.append(self.show_update(data["provider"], text))
        elif event == room.COMPLETE:
            for panel in self.stage_updates[-data["messages"]:]:
                self.complete_update(panel)
        elif event == "result":
            self.input_preview = None
            self.accept = False
            self.refresh_controls()
            answer = data["answer"]
            self.settle_updates(echo=data.get("echo", 0))
            if answer["text"] or answer["denials"]:
                if answer["provider"] == "codex" and answer["ok"]:
                    self.fold_turn(answer["elapsed"], answer.get("ended"))
                self.append_message(answer)
            if answer["files"]:
                pane.notes.append(ui("변경 파일\n") + "\n".join(public_text(f) for f in answer["files"][:40]))
            pane.count(answer)
            self.update_tokens()
            self.host.usage.record(answer, data["result"].limits, self.session.journal.accounts.get(answer["provider"]))
            self.host.usage.sync()
        elif event == "accepted":
            self.token_direction("input")
            self.received.update(data["numbers"])
            pane.notes.append(count_ui(len(data["messages"]), "추가 요청 1건 반영 시작", "추가 요청 {num}건 반영 시작"))
        elif event == "progress":
            who = LABELS[data["provider"]] + " · " if data.get("provider") else ""
            pane.notes.append(who + notice(redact(data["text"])))
        elif event == "titled":
            if data["sid"] == self.active_id or not self.active_id:
                self.caption = data["title"]
            self.host.reload_list()
        elif event == "warning":
            self.tell(notice(data["text"]))
        elif event == "verification":
            self.app_line(ui(data["text"]))
        elif event == "ended" and data["sid"] == self.active_id:
            self.stopped_marker(provider=data["provider"])
        elif event == "stopped":
            reason = notice(redact(data["reason"]))
            if data["uncertain"]:
                reason += ui("\n일부 파일은 변경되었을 수 있어요. 이전 명령은 자동으로 다시 실행하지 않아요.")
            self.stopped_reason = reason
            self.stopped_marker(reason)
            pane.notes.append(reason)

    def show_helper(self, data):
        """Helpers work inside the main agent's turn, side by side. Follow each one on its own line."""
        pane, step, key = self.activity, data["stage"], data["id"]
        if data["state"] != "done":
            if self.state == "running":
                self.helper_work(key, step.provider, step.role, model_used(step.model, step.effort)).show_state(data["state"])
            return
        answer = data.get("answer")
        self.end_helper(key, answer and {**answer, "files": len(answer["files"])}, data.get("echo", 0))
        if not answer:
            pane.live.pop(key, None)
            self.update_tokens()
            return
        if answer["files"]:
            pane.notes.append(ui("변경 파일\n") + "\n".join(public_text(f) for f in answer["files"][:40]))
        pane.count(answer, key)
        self.update_tokens()
        self.host.usage.record(answer, data["limits"], data.get("identity"))
        self.host.usage.sync()

    def answer_inquiry(self, values):
        ticket = self.inquiry
        if not ticket or self.prompt or self.closing:
            return
        if sum(map(len, values)) > planner.MAX_REQUEST:
            self.tell(ui("요청은 최대 {limit:,}자까지 입력할 수 있습니다.", limit=planner.MAX_REQUEST))
            return
        if not ticket.reply(values, self.session.sending):
            return
        self.tell()
        answer = "\n".join(values)
        if ticket.request.custom:  # else they wait for the next question that takes them
            editor = self.choices.editor
            editor.take(sent=False)
            editor.captures -= files_in(answer)  # only the pictures in the submitted answer stay
            editor.forget(editor.captures)
        self.end_inquiry(answered=True, more=ticket.current < ticket.count)
        self.show_answer(answer or inquiries.SKIPPED)
        self.bottom()
        if self.live_step:
            self.running_step(self.live_step)
        self.refresh_controls()
        self.host.draw_list()

    def show_answer(self, text):
        if text == inquiries.SKIPPED:
            self.app_line(text)
        else:
            self.append_message({"text": text}, True)

    def request_permission(self, ticket):
        if (self.closing or self.bus.closed or self.state != "running" or self.session.cancel.is_set()
                or self.prompt is not None or ticket.event.is_set() or ticket.expired()):
            if not ticket.event.is_set():
                ticket.finish(False)
            return
        prior, whose = self.phase.full, self.client
        t = strings(self.cfg)
        client = LABELS[ticket.request.provider]
        key = ticket.repeat_key
        if key and key in self.permission_grants:
            ticket.finish(True)
            self.activity.notes.append(client + " · " + t("auto"))
            return
        try:
            card = ToolPrompt(self, ticket.request, can_repeat=bool(key))
            self.asked = ticket
            self.set_phase(t("pending"))

            def answer(approved):
                granted = (approved and self.state == "running" and not self.session.cancel.is_set()
                           and not self.closing and not self.bus.closed)
                remember = key if granted and card.remember and not self.session.access_change else None
                outcome = "cancelled" if self.state != "running" else "denied"
                if granted:
                    outcome = "remembered" if remember else "acceptedTurn" if ticket.request.for_turn else "accepted"
                elif outcome == "denied" and not approved and not ticket.expired():
                    if not any(kind == "blocked" for _, kind, _ in self.session.chat_events):
                        self.session.chat_events.append((len(self.session.capture), "blocked", True))
                ticket.finish(granted)
                if not self.closing and outcome != "cancelled":
                    self.decision_receipt(ticket.request.provider, ticket.request.categories, outcome, remember)
                self.activity.notes.append(client + " · " + t(outcome))
                if self.state == "running":
                    self.set_phase(prior, client=whose)

            self.present(card, answer)
        except Exception:
            ticket.finish(False)
            self.tell(t("declineError"))

    def finished(self, code, error):
        self.host.writers.finish(self, closing=self.closing)
        if self.inquiry is not None:
            self.inquiry.reply(None)
        self.end_inquiry()
        if self.prompt is not None:
            self.prompt.reject()
        self.accept = False
        if stopped := leftovers.take_spent():
            self.host.tidy_records(stopped)
        self.settle_updates()
        lost = self.active_id != self.session.journal.sid
        if not lost:
            self.deliver(self.session.undelivered(), self.session.turn.positions)
        for item in list(self.queue.sent):
            # One that is still being stored is decided there. Any other goes out with the next message.
            if lost or error and not item.place and item.sending.is_set():
                self.stay_behind(item)
        self.drop_helpers()
        seconds = time.monotonic()-self.launch_time
        pane = self.activity
        if not error and code == app.CANCELLED and not self.session.pending:
            desc = ui("응답 중지됨")
        elif error or code != app.OK:
            desc = ui("작업 중단")
            if not self.stopped_reason:
                self.stopped_marker(error or ui("실행할 수 없습니다. 같은 폴더에서 다른 작업이 진행 중인지 확인해 주세요."))
        elif any(a.get("denials") for a in pane.answers):
            desc = ui("일부 실행 제한")
        elif questions.unanswered(self.session.turn_body(False)):
            desc = ui("답변 없이 끝남")
            self.unanswered_marker()
        else:
            desc = ui("작업 완료")
        pane.summary = joined((desc, duration(seconds)), "   ·   ")
        pane.live.clear()
        self.set_state("idle")
        goes_on = self.finish_messages()
        self.focus_editor()
        self.host.task_finished(self, not error and code == app.OK and not goes_on)
        if self.session.unsaved and not goes_on:
            self.tell(ui(UNSAVED))
        if self.session.unstored:
            self.save_later()

    def save_later(self):
        self.saver.start(SAVE_AGAIN)

    def save_again(self):
        """What could not be stored. No AI is asked again. The next message and closing store it as well."""
        if self.retired or self.closing:
            return
        if self.busy:
            self.save_later()
            return

        def done(stored, error):
            if error or not stored:
                self.save_later()
                return
            if self.state == "idle":
                if self.notice_label.text() in (ui(UNSAVED), notice(UNRECORDED)):
                    self.tell()
                self.refresh_controls()
            self.host.reload_list()
            if not self.foreground and not self.has_draft() and not self.messages.waiting:
                self.host.forget_chat(self)

        if self.session.unstored:
            self.run_job(self.session.save_again, done)
        else:
            done(True, None)  # another way was faster

    def finish_messages(self):
        return self.apply_message(*self.routing().finish(
            self.session.cancel.is_set(), self.session.retryable,
            self.active_id != self.session.journal.sid))


class Window(Workspace):
    providerChanged = Signal(str)
    stopping = Signal()
    closed = Signal()

    def __init__(self, path=None, project=None):
        super().__init__()
        self.store = ConfigStore(path)
        self.cfg = self.store.load()
        pref = preferences(self.cfg)
        self.live_tokens = pref["live_tokens"]
        activate(pref["language"])
        folder = starting_folder(self.cfg, project)
        self.bus = Dispatch(self)
        self.bus.submit(scratch.sweep, lambda *_: None, info=True)
        self.writers = Writers()
        self.choice_writer = ChoiceWriter(self)
        self.updating, self.closing = "", False  # which official client is being installed or updated
        self.states, self.catalogs = {}, {}
        self.fetching, self.login_procs, self.lookups = set(), {}, {}
        self.catalog_times = {}
        self.shared = {}  # what planners start with: each list together with the client it came from
        self.outdated = set()  # services whose last look-up failed: an earlier list, assumed names or nothing is in use
        self.entries, self.list_version = [], 0
        self.organization = SidebarState()
        self.build(folder)
        self.login_clock = QTimer(self)
        self.login_clock.setInterval(700)
        self.login_clock.timeout.connect(self.follow_logins)
        self.catalog_clock = QTimer(self)
        self.catalog_clock.timeout.connect(self.refresh_catalogs)
        self.catalog_clock.start(60_000)
        self.theme_change = lambda *_: self.apply_theme() if preferences(self.cfg)["theme"] == "system" else None
        QApplication.instance().styleHints().colorSchemeChanged.connect(self.theme_change)
        self.composer.editor.key = pref["send_key"]
        self.refresh_services()
        self.refresh_controls()
        if self.store.warnings:
            self.tell(notice("\n".join(self.store.warnings)))
        self.composer.editor.setFocus()
        if self.cfg.get("updates") == "auto" and any(self.enabled(p) for p in PROVIDERS):
            self.update_provider("auto")
        else:
            self.boot()
        QTimer.singleShot(SETTLED, self.tidy_records)

    def create_chat(self, folder):
        chat = Conversation(self, folder)
        chat.session._catalogs.update(self.shared)
        return chat

    def conversations(self):
        return tuple(self.pages.widget(i) for i in range(self.pages.count()))

    def has_work(self):
        return any(chat.busy for chat in self.conversations())

    def can_switch(self):
        return (not self.closing and not self.updating and
                self.state in ("idle", "planning", "queued", "running", "stopping"))

    def page_changed(self, page):
        if self.closing:
            return
        if not page.foreground:
            self.refresh_navigation()
        self.draw_list()

    def task_finished(self, page, notify):
        if self.closing:
            return
        page.unread = notify and (not page.foreground or self.isMinimized())
        if page.unread and page.active_id:
            self.remember_status(page, True)
        page.park()
        self.draw_list()
        self.reload_list()

    def remember_status(self, page, unread):
        journal = page.session.journal
        if journal.sid and journal.rev:
            archive = Archive(self.store.path, page.session.cwd)
            sid, rev = journal.sid, journal.rev
            self.bus.submit(lambda: archive.mark_unread(sid, rev, unread), self.show_error)

    def seen(self):
        page = self.chat
        if not page.unread:
            return
        page.unread = False
        self.remember_status(page, False)
        for row in self.entries:
            if row["id"] == page.active_id:
                row.pop("unread", None)
        self.draw_list()

    def visible_entries(self):
        """Merge live and on-disk rows. Queued requests have no journal yet."""
        rows = {row["id"]: row for row in self.entries}
        for page in self.conversations():
            same = page.session.cwd == self.session.cwd
            if page.active_id and same and page.active_id in rows:
                entry = dict(rows[page.active_id])
            elif page.caption or page.active_id or page.parked_draft:
                title = page.caption or ui("작성 중인 메시지")
                entry = dict(id=page.key, title=title, group=None, pinned=0, updated=page.started_at,
                             state="ready", temporary=True)
            else:
                continue
            # A saved question can still be answered, but no process is
            # waiting on it. Only a live operation can have an amber dot.
            if page.prompt is not None and page.busy and page.state != "stopping":
                entry.update(state="waiting", live_wait=True, status=strings(self.cfg)("pending"))
            elif page.inquiry and page.state == "running":
                entry.update(state="waiting", live_wait=True)
            elif page.state in ("planning", "running"):
                entry["state"] = "running"
            elif page.state == "stopping":
                entry["state"] = "paused"
            elif page.state == "queued":
                entry.update(state="ready", status=ui("폴더 사용 대기 중"))
            elif entry["state"] == "waiting":
                entry["state"] = page.session.journal.state
            elif entry["state"] == "running":
                entry["state"] = "done"
            elif entry.get("temporary") and page.active_id and page.state == "idle":
                entry["state"] = page.session.journal.state  # finished in another folder
            entry["unread"] = page.unread
            if not same:
                entry["temporary"] = True
            rows[page.key] = entry
        return sorted(rows.values(), key=lambda r: r["updated"], reverse=True)

    def forget_chat(self, chat):
        if chat is self.chat or chat.busy:
            return
        chat.retire()
        self.pages.removeWidget(chat)
        chat.deleteLater()

    def switch_chat(self, chat):
        if chat is self.chat:
            self.seen()
            return
        previous = self.chat
        previous.session.checking = None
        if not previous.busy and not previous.active_id:
            previous.parked_draft = previous.has_draft()
        changed = previous.session.cwd != chat.session.cwd
        self.list_version += 1
        self.chat = chat
        if self.pages.indexOf(chat) < 0:
            self.pages.addWidget(chat)
        self.pages.setCurrentWidget(chat)
        if changed:
            self.entries, self.organization = [], SidebarState()
            self.save(lambda d: save_folder(d, chat.session.cwd))
            self.recheck_services()
        self.search.clear()
        self.update_project()
        self.seen()
        self.refresh_access()
        self.refresh_services()
        self.refresh_controls()
        self.draw_list()
        self.reload_list()
        if not previous.busy and (previous.has_draft() or previous.session.unstored):
            previous.park()
        elif not previous.busy:
            self.forget_chat(previous)
        if self.prompt is not None:
            self.chat.bottom()
        self.chat.focus_editor(navigate=True)

    def boot(self):
        for name in PROVIDERS:
            self.refresh_provider(name)
        self.reload_list(preferences(self.cfg)["restore"])

    def apply_theme(self):
        apply_style(QApplication.instance(), preferences(self.cfg)["theme"])
        for view in self.findChildren(TextView):
            view.update_text(preferences(self.cfg)["font_size"])
        for view in self.findChildren(CodeView):
            view.repaint_colors()
        for page in self.findChildren(About):
            page.write()
        self.search_action.setIcon(icon("search", 17))

    def can_navigate(self):
        return self.chat.can_navigate()

    def save(self, change):
        previous = self.cfg
        was = modes.mode_for(self)
        old_roles = DesktopSession.assignments(previous)
        local = False

        def update(data):
            nonlocal local
            # An outside edit is not a choice made here for the next task.
            local = DesktopSession.assignments(data) == old_roles
            change(data)

        try:
            with ROLE_LOCK:
                self.cfg = self.store.update(update)
                changed = old_roles != DesktopSession.assignments(self.cfg)
                if changed and local:
                    for chat in self.conversations():
                        if chat.busy:
                            chat.session.allow_roles(self.cfg)
        except ConfigError as exc:
            Question.tell(self, ui("설정을 저장하지 못했습니다"), ui_error(exc))
            return False
        old, current = preferences(previous), preferences(self.cfg)
        if self.live_tokens != current["live_tokens"]:
            self.live_tokens = current["live_tokens"]
            for chat in self.conversations():
                chat.refresh_live_tokens()
        providers_changed = previous["providers"] != self.cfg["providers"]
        if old["language"] != current["language"]:
            activate(current["language"])
            retranslate(self)
            for page in self.findChildren(About):
                page.write()
            for work in self.findChildren(HelperWork):
                work.describe()  # its line is put together from several texts
            self.draw_list()
            self.refresh_controls()
            self.refresh_efforts()
        if was != modes.mode_for(self):
            self.access_changed()
        elif any(previous.get(k) != self.cfg.get(k) for k in ("providers", "main", "helpers", "meeting")):
            for chat in self.conversations():
                chat.clear_permissions()
        self.refresh_access()
        for chat in self.conversations():
            chat.composer.editor.key = current["send_key"]
            if changed or providers_changed or previous.get("meeting") != self.cfg.get("meeting"):
                chat.session.evict_helpers(self.cfg)
                if not chat.foreground:
                    chat.composer.provider.populate(self.cfg, self.catalogs)
            if chat.choices:
                chat.refresh_controls()
        if old["theme"] != current["theme"]:
            self.apply_theme()
        elif old["font_size"] != current["font_size"]:
            for view in self.findChildren(TextView):
                view.update_text(current["font_size"])
        self.refresh_services()
        if changed:
            for chat in self.conversations():
                chat.show_waiting()
        return True

    def access_changed(self):
        self.session.checking = None
        self.clear_permissions()
        self.chat.run_job(self.session.close_clients, lambda value, error: self.tell(error) if error else None)

    def open_settings(self, page=0, provider=None):
        if self.has_work():
            page = GUIDE if page == GUIDE or self.updating else AGENTS
        elif not self.can_navigate():
            return
        if self.settings:
            self.settings.go(page)
            return
        self.settings = Settings(self, page, provider)
        self.settings.left.connect(self.close_settings)
        self.screens.addWidget(self.settings)
        self.screens.setCurrentWidget(self.settings)
        if not provider:
            self.settings.tabs[page].setFocus()

    def close_settings(self):
        if not self.settings:
            return
        pane, self.settings = self.settings, None
        self.screens.setCurrentIndex(0)
        self.screens.removeWidget(pane)
        pane.deleteLater()
        self.refresh_services()
        self.arrange()
        self.chat.focus_editor(navigate=True)

    def open_guide(self):
        self.open_settings(GUIDE)

    def waiting(self):
        """Whether any chat has stopped for an answer or an approval."""
        return any(page.prompt is not None and page.busy or page.inquiry and page.state == "running"
                   for page in self.conversations())

    def enabled(self, name):
        return bool(self.cfg["providers"][name]["enabled"])

    def status_text(self, name):
        if not self.enabled(name):
            return ui("꺼짐")
        if name in self.login_procs:
            return ui("공식 로그인 창에서 인증을 마쳐 주세요.")
        if name in self.fetching:
            return ui("연결 확인 중…")
        state = self.states.get(name)
        return notice(state.detail) if state else ui("확인 대기 중")

    def set_service(self, name, enabled):
        if not self.can_navigate() or not self.save(lambda d: d["providers"][name].update(enabled=enabled)):
            self.refresh_services()
            self.providerChanged.emit(name)
            return
        self.forget_lookup(name)
        self.chat.run_job(lambda session=self.session: session.close_clients(name), self.show_error)
        self.refresh_provider(name)

    def recheck_services(self):
        """Check the connections for another folder. Models belong to the account: keep them usable meanwhile."""
        for name in PROVIDERS:
            self.lookups[name] = self.lookups.get(name, 0) + 1
            self.fetching.discard(name)
            self.catalog_times.pop(name, None)
            self.refresh_provider(name)

    def forget_lookup(self, name):
        self.clear_permissions()
        self.usage.forget(name)
        self.states.pop(name, None)
        self.forget_catalog(name)

    def forget_catalog(self, name):
        # A lookup already in flight may still describe the previous account.
        self.lookups[name] = self.lookups.get(name, 0) + 1
        self.fetching.discard(name)
        self.catalogs.pop(name, None)
        self.catalog_times.pop(name, None)
        self.share_catalog(name, None)

    def share_catalog(self, name, entry):
        """Keep each chat's planner in sync with the shared model picker."""
        if entry is None:
            self.shared.pop(name, None)
        else:
            self.shared[name] = entry

        def update(session):
            if entry is None:
                session._catalogs.pop(name, None)
            else:
                session._catalogs[name] = entry

        for chat in self.conversations():
            if chat.lane is None:
                update(chat.session)  # parked chats have no worker to wait for
            else:
                chat.run_job(lambda session=chat.session: update(session), self.show_error)

    def show_error(self, result, error):
        if error:
            self.tell(error)

    def refresh_catalogs(self):
        """Refresh metadata only for connected clients. Keep open editors stable."""
        popup = QApplication.activeModalWidget()
        active = QApplication.activePopupWidget()
        picker = self.composer.provider.menu
        if active and (not picker or (active is not picker and active.parentWidget() is not picker)):
            return
        if not self.can_navigate() or self.isMinimized() or popup:
            return
        for name in PROVIDERS:
            if self.enabled(name) and name not in self.fetching:
                self.refresh_provider(name)

    def listed(self, name):
        """Whether the client reported its models. Without that list only the planner can check a choice."""
        return providers.reported(self.catalogs.get(name, ()))

    def take_catalog(self, name, state, models, when):
        self.states[name] = state
        if state.unanswered or state.ready and not providers.reported(models):
            # A failed look-up takes nothing away: neither the models in use nor a list that a chat read by itself.
            self.outdated.add(name)
            if not self.listed(name):
                self.catalogs[name] = models
        else:
            self.outdated.discard(name)
            self.catalogs[name] = models
            self.share_catalog(name, app.Catalog(when, models, state.fingerprint, state.version)
                               if models and state.fingerprint else None)
        if name in self.outdated or state.detail == providers.compatibility.CHANGED:
            del self.catalog_times[name]  # look again at the next chance, not after ten minutes

    def refresh_provider(self, name, force=False, *, recent=None):
        if not self.enabled(name) or name in self.fetching or name in self.login_procs:
            self.refresh_services()
            self.providerChanged.emit(name)
            return
        if not force and not recent and time.monotonic() - self.catalog_times.get(name, float("-inf")) < app.CATALOG_TTL:
            return
        generation = self.lookups.get(name, 0)
        folder = self.session.cwd
        self.fetching.add(name)
        self.refresh_services()
        self.providerChanged.emit(name)

        def finish(data, error):
            if self.lookups.get(name, 0) != generation:
                return
            self.fetching.discard(name)
            self.catalog_times[name] = time.monotonic()
            if error:
                data = providers.Status(name, "unknown", error), [], 0
            if data and self.enabled(name):
                self.take_catalog(name, *data)
            else:
                self.share_catalog(name, None)
            self.refresh_services()
            self.providerChanged.emit(name)

        self.bus.submit(lambda: available_models(name, folder, self.store.path, force, recent), finish, info=True)

    def login(self, name):
        if self.closing or not self.enabled(name) or name in self.login_procs or self.updating:
            return
        try:
            cmd = providers.command(name) + providers._LOGIN[name]
            # The login console and any browser it opens belong to the user.
            self.login_procs[name] = subprocess.Popen(
                cmd, cwd=self.session.cwd, env=providers.child_env(), shell=False,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except (OSError, providers.CliMissing) as exc:
            Question.tell(self, ui("로그인 창을 열지 못했습니다"), ui_error(exc))
            return
        self.forget_lookup(name)
        self.chat.run_job(lambda session=self.session: session.close_clients(name), self.show_error)
        self.login_clock.start()
        self.refresh_services()
        self.providerChanged.emit(name)

    def follow_logins(self):
        for name, proc in list(self.login_procs.items()):
            if proc.poll() is not None:
                del self.login_procs[name]
                self.refresh_provider(name)
        if not self.login_procs:
            self.login_clock.stop()

    def update_provider(self, name):
        """Bring one official client up to date, or install it on a PC that has none. ``auto``: the daily update."""
        automatic = name == "auto"
        if self.updating or self.has_work() or self.login_procs:
            return
        install = not automatic and not providers.installed(name)
        title = ui("CLI 설치") if install else ui("CLI 업데이트")
        if install:
            if not Question.ask(self, title, ui("{client} CLI를 설치할까요?", client=LABELS[name]),
                                ui("공식 설치 명령을 새 PowerShell 창에서 실행합니다."),
                                lines=[providers.INSTALL[name][0]], action=ui("설치")):
                return
        elif not automatic:
            state = self.states.get(name)
            version = ui("현재 버전 {version}", version=state.version) if state and state.version else ""
            if not Question.ask(self, title, ui("{client} CLI를 업데이트할까요?", client=LABELS[name]),
                                " · ".join(filter(None, (version, ui("공식 업데이트를 새 창에서 실행합니다.")))), action=ui("업데이트")):
                return
        self.updating = name
        self.set_state("updating", ui("CLI 설치 중") if install else ui("CLI 업데이트 확인 중"))
        for p in PROVIDERS:
            self.providerChanged.emit(p)

        def finished(result, error):
            self.updating = ""
            self.set_state("idle")
            if self.closing:
                return
            if automatic:
                if error:
                    self.tell(error)
                self.boot()
            else:
                self.forget_lookup(name)
                self.refresh_provider(name)
                Question.tell(self, title, error or (notice(result[1]) if result else ui("확인할 수 없습니다.")), head=LABELS[name] + " CLI")
            for p in PROVIDERS:
                self.providerChanged.emit(p)

        self.chat.run_job(lambda: self.session.maintain(name, install=install), finished)


    def reload_list(self, auto=False):
        folder, path = self.session.cwd, self.store.path
        self.list_version += 1
        version = self.list_version

        def complete(result, error):
            if version != self.list_version or folder != self.session.cwd or self.closing:
                return
            if error:
                self.tell(error)
                return
            rows, self.organization = result
            self.entries = rows
            self.draw_list()
            warning = ui("그룹과 고정 정보를 읽지 못해 대화를 그룹 없이 표시합니다.")
            if self.organization.unreadable and not self.notice_label.text():
                self.tell(warning)
            elif not self.organization.unreadable and self.notice_label.text() == warning:
                self.tell()
            # A late startup lookup must not replace a new chat the user has already configured.
            if (auto and self.can_navigate() and not self.active_id and not self.composer.editor.has_text
                    and self.chat.model_choice() == ((None, None), None)
                    and self.session.access.override is None
                    and not QApplication.activeModalWidget() and not QApplication.activePopupWidget()):
                if rows and rows[0]["state"] != "running":
                    self.restore(rows[0]["id"], auto=True)

        # Read the index after any already queued changes to unread markers.
        self.bus.submit(lambda: Archive(path, folder).index(), complete)

    def confirm_draft(self):
        if self.has_work() or not self.chat.has_draft():
            return True
        return Question.ask(self, ui("전송하지 않은 요청"), ui("작성 중인 입력을 비우고 이동할까요?"),
                            action=ui("비우고 이동"), danger=True)

    def update_library(self, change, message):
        if not self.can_navigate():
            return
        version, folder = self.organization.version, self.session.cwd
        self.list_version += 1
        self.set_state("organizing", ui("대화 목록 저장 중"))

        def action():
            change(Library(self.store.path, folder), version)
            return Archive(self.store.path, folder).index()

        def finish(data, error):
            self.set_state("idle")
            if error:
                self.tell(error)
                self.reload_list()
                return
            self.entries, self.organization = data
            self.draw_list()
            self.tell(message, False)

        self.bus.submit(action, finish)

    def edit_group(self, gid=None, selected=None):
        if not self.can_navigate():
            return
        dialog = GroupDialog(self, gid, selected)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            title, members = dialog.name.text(), dialog.members()
            self.update_library(lambda lib, ver: lib.save_group(title, members, gid, version=ver), ui("그룹을 저장했습니다."))
        dialog.deleteLater()

    def tidy_records(self, deleted=()):
        """Remove what Nexus itself left in the connected AIs, once per start and with a deleted chat."""
        names = [name for name in PROVIDERS if self.enabled(name)]
        if names and not self.closing:
            self.bus.submit(lambda: leftovers.sweep(recycle, names, deleted), lambda *_: None, info=True)

    @Slot(str, str, object)
    def conversation_action(self, action, key, target=None):
        if action == "open":
            if key != self.chat.key:
                self.restore(key)
            else:
                self.seen()
            return
        if action == "fold" and self.can_switch():
            self.fold_group(key)
            return
        if not self.can_navigate():
            return
        if action == "delete" and any(p.key == key and p.busy for p in self.conversations()):
            self.tell(ui("이 대화의 작업이 끝나면 다시 시도하세요."))
            return
        group = self.organization.groups.get(key)
        entry = next((item for item in self.entries if item["id"] == key), None)
        if not group and not entry:
            self.reload_list()
            return
        if group:
            if action == "pin":
                pinned = not group.get("pinned")
                self.update_library(lambda lib, v: lib.change_group(key, version=v, pinned=pinned),
                            ui("그룹을 상단에 고정했습니다.") if pinned else ui("그룹 고정을 해제했습니다."))
            elif action == "edit_group":
                self.edit_group(key)
            elif action == "dissolve":
                if Question.ask(self, ui("그룹 해제"), ui("‘{title}’ 그룹을 해제할까요?", title=group["title"]),
                                ui("소속 대화와 고정 상태, 작업 파일은 유지됩니다."), action=ui("그룹 해제")):
                    self.update_library(lambda lib, v: lib.change_group(key, version=v, dissolve=True), ui("그룹을 해제했습니다."))
            return
        if action == "new_group":
            self.edit_group(selected=key)
        elif action == "rename":
            dialog = RenameDialog(self, entry["title"])
            if dialog.exec() == QDialog.DialogCode.Accepted:
                title = dialog.name.text().strip() or None
                self.update_library(lambda lib, v: lib.thread(key, version=v, title=title), ui("대화 이름을 변경했습니다."))
            dialog.deleteLater()
        elif action == "move":
            self.update_library(lambda lib, v: lib.thread(key, version=v, group=target),
                        ui("대화를 이동했습니다.") if target else ui("그룹에서 꺼냈습니다."))
        elif action == "pin":
            pinned = not entry["pinned"]
            self.update_library(lambda lib, v: lib.thread(key, version=v, pinned=pinned),
                        ui("대화를 상단에 고정했습니다.") if pinned else ui("대화 고정을 해제했습니다."))
        elif action == "delete":
            self.confirm_removal(entry)

    def fold_group(self, key):
        # Folding is navigation. It must never change a running chat's phase.
        if self.search.text().strip():
            self.search.clear()
            return
        group = self.organization.groups.get(key)
        if not group:
            return
        folder = self.session.cwd
        library = Library(self.store.path, folder)
        folded = not group.get("collapsed")
        group["collapsed"] = folded
        self.draw_list()

        def saved(_, error):
            if folder == self.session.cwd and not self.closing:
                if error:
                    self.tell(error)
                self.reload_list()

        self.bus.submit(lambda: library.change_group(key, collapsed=folded), saved)

    def confirm_removal(self, entry):
        if not self.can_navigate():
            return
        sid = entry["id"]
        if any(page.key == sid and page.busy for page in self.conversations()):
            self.tell(ui("이 대화의 작업이 끝나면 다시 시도하세요."))
            return
        operation = Removal(self.store.path, self.session.cwd)
        version = self.organization.version
        self.list_version += 1
        self.set_state("organizing", ui("생성 파일 확인 중"))

        def offer(plan, error):
            if self.closing or error or plan.version != version:
                self.set_state("idle")
                if not self.closing:
                    self.tell(error or ui("목록이 변경되었습니다. 다시 선택해 주세요."), sid=sid)
                    self.reload_list()
                return
            dialog = DeleteDialog(self, entry["title"], plan)
            approved = dialog.exec() == QDialog.DialogCode.Accepted
            selected = dialog.selected()
            dialog.deleteLater()
            if not approved or self.closing:
                self.set_state("idle")
                self.draw_list()
                return
            if selected and not self.writers.claim(operation, operation.folder):
                self.set_state("idle")
                self.tell(ui("이 폴더나 하위 폴더에서 다른 대화가 작업 중입니다. 끝난 뒤 다시 시도하세요."), sid=sid)
                self.draw_list()
                return
            active = self.active_id == sid
            if active:
                self.chat.focus_editor(navigate=True)
            self.chat.set_phase(ui("파일과 대화 정리 중") if selected else ui("대화 삭제 중"))

            def remove():
                if active:
                    self.session.close()
                count = operation.commit(plan, selected)
                if active:
                    self.session.reset()
                return count

            def done(count, error):
                self.writers.finish(operation)
                if not error:
                    self.entries = [r for r in self.entries if r["id"] != sid]
                    if self.notice_sid == sid:
                        self.tell()
                    for page in self.conversations():
                        if page.key == sid:
                            self.forget_chat(page)
                    if active:
                        self.chat.caption = ""
                        self.active_id = None
                        self.activity.reset()
                        self.show_chat(False)
                        self.clear_task()
                        self.chat.focus_editor()
                self.set_state("idle")
                self.draw_list()
                self.reload_list()
                if error:
                    self.tell(error, sid=sid)
                else:
                    self.show_deletion(count)
                    if plan.links:
                        self.tidy_records(plan.links)

            self.chat.run_job(remove, done)

        self.bus.submit(lambda: operation.preview(sid), offer)

    def new(self, _checked=False, *, folder=None):
        if not self.can_switch() or not self.confirm_draft():
            return
        try:
            path = starting_folder(self.cfg, folder or self.session.cwd)
        except ConfigError as exc:
            self.tell(notice(str(exc)))
            return
        if self.chat.busy or self.session.unstored or (self.has_work() and self.chat.has_draft()):
            self.switch_chat(self.create_chat(path))
            return
        changed = path != self.session.cwd
        draft = self.begin_open(ui("새 대화 준비 중"))
        self.search.clear()
        self.list_version += 1

        def ready(result, error):
            if error:
                self.chat.give_back(draft)
                self.set_state("idle")
                self.tell(error)
                return
            self.composer.editor.forget(files_in(draft))
            self.active_id = None
            self.chat.caption = ""
            self.chat.parked_draft = False
            self.chat.unread = False
            self.show_chat(False)
            self.clear_task()
            self.activity.reset()
            self.tell()
            self.update_project()
            if changed:
                self.entries = []
                self.organization = SidebarState()
                self.draw_list()
                self.save(lambda d: save_folder(d, path))
                self.clear_permissions()
                self.recheck_services()
            self.set_state("idle")
            self.reload_list()
            self.chat.focus_editor()

        self.chat.run_job(lambda: self.session.reset(path), ready)

    def begin_open(self, description, *, auto=False):
        """From this click onward the editor belongs to the destination chat."""
        self.set_state("loading", description)
        self.chat.typing = False
        draft = self.composer.editor.take(sent=False)
        if not auto:
            self.chat.focus_editor(navigate=True)
        return draft

    def restore(self, sid, *, auto=False):
        if not self.can_switch():
            self.draw_list()
            return
        for page in self.conversations():
            if sid == page.key:
                self.switch_chat(page)
                return
        if not self.confirm_draft():
            self.draw_list()
            return
        if self.chat.busy or self.session.unstored or (self.has_work() and self.chat.has_draft()):
            self.switch_chat(self.create_chat(self.session.cwd))
        draft = self.begin_open(ui("대화 불러오는 중"), auto=auto)

        def finish(data, error):
            if error:
                self.chat.give_back(draft)
                self.tell(error)
                self.draw_list()
                self.set_state("idle")
                return
            self.composer.editor.forget(files_in(draft))
            self.tell()
            self.clear_task()
            self.show_chat(False)
            self.activity.reset()
            self.active_id = self.session.journal.sid
            self.chat.parked_draft = False
            self.chat.caption = next((e["title"] for e in self.entries if e["id"] == sid), "")
            self.chat.unread = True
            self.seen()
            turns, short = data
            if short:
                self.append_message({"role": ui("이전 기록"), "text": ui("저장된 최근 내용만 불러왔습니다.")})
            self.chat.thread_area.setUpdatesEnabled(False)
            draw(self.draw_turns(turns), lambda: complete(turns))

        def draw(parts, done):
            """A long conversation takes a while. In between, the window keeps answering."""
            if self.closing:
                self.set_state("idle")
                return
            until = time.monotonic() + SLICE
            try:
                for _ in parts:
                    if time.monotonic() > until:
                        QTimer.singleShot(0, lambda: draw(parts, done))
                        return
            except BaseException:
                self.chat.thread_area.setUpdatesEnabled(True)
                self.set_state("idle")
                raise
            done()

        def complete(turns):
            self.chat.thread_area.setUpdatesEnabled(True)
            stored = self.session.choices
            last = stored if "model" in stored else (
                {"model": turns[-1].get("chat_model"), "effort": turns[-1].get("chat_effort")} if turns else {})
            if last:
                chosen = last.get("model")
                if chosen == list(team.MEETING) or (isinstance(chosen, list) and len(chosen) == 2
                        and chosen[0] in PROVIDERS and (chosen[1] is None or isinstance(chosen[1], str))):
                    self.composer.provider.populate(self.cfg, self.catalogs, tuple(chosen))
                effort = last.get("effort")
                if isinstance(effort, str) and EFFORT_NAME.fullmatch(effort) and effort != "auto":
                    self.refresh_efforts(restore=effort)
            if turns:
                for answer in (*turns[-1]["answers"], *turns[-1].get("helpers", ())):
                    if answer.get("usage"):
                        self.activity.count(answer)
            if self.session.pending:
                reason = self.session.pending[0].stop_reason
                self.chat.stopped_marker(notice(reason) if reason else ui("이전 작업이 중단됐어요. 새 메시지를 보낼 수 있어요."))
            self.activity.summary = ui("저장된 작업")
            self.activity.notes.append(ui("저장된 대화를 열었습니다. 다시 실행한 단계는 없습니다."))
            self.chat.opened()
            self.set_state("idle")
            if self.session.journal.state == "issues":
                self.tell(ui("이 작업은 최종 검토를 통과하지 못했습니다. 남은 문제를 확인하세요."))
            if self.session.choices_lost:
                self.tell(ui("이 대화의 저장된 설정이 손상되어 읽기 전용으로 열었습니다. 모델과 권한을 확인하세요."))
            elif self.session.choices_unread:
                self.tell(ui("저장된 설정을 읽지 못해 읽기 전용으로 열었습니다. 모델과 추론 강도를 확인하세요."))
            elif self.session.access_lost:
                self.tell(ui("저장된 권한을 사용할 수 없어 읽기 전용으로 열었습니다."))
            self.reload_list()
            self.chat.focus_editor()
            self.bottom()

        self.session.read_choices = self.choice_writer.read
        self.chat.run_job(lambda: self.session.open_saved(sid), finish)

    def draw_turns(self, turns):
        """One step per exchange, so that the caller can pause in between."""
        waiting = self.session.undelivered()
        late = []  # what the client of one task never got went out in front of the next request
        for turn in turns:
            request, _, events = room.timeline(turn)
            queued, delivered = ({n for rows in events for kind, n in rows if kind == mark and type(n) is int}
                                 for mark in (room.QUEUED, room.DELIVERED))
            number, coming = 0, {}

            def followup(text):
                nonlocal number
                number += 1  # replies to questions have positions too
                place = turn.get("number"), number
                if number in delivered:
                    coming[number] = text
                elif place in waiting:
                    self.chat.enqueue(text, place=place)
                elif number in queued:
                    late.append(text)
                else:
                    self.chat.show_answer(text)

            for picked in turn.get("picked") or ():
                self.draw_event("picked", picked)
            for text in late:
                self.append_message({"text": text}, True)
            late.clear()
            self.chat.turn_start = self.append_message({"text": saved_words(request, False)}, True)
            self.chat.starts[turn.get("number")] = self.chat.turn_start
            for index, rows in enumerate(events):
                finished = room.completed(rows)
                for i, (provider, text) in enumerate(rows):
                    if provider in PROVIDERS:
                        panel = self.chat.show_update(provider, public_text(text))
                        if i in finished:
                            self.chat.complete_update(panel)
                        yield
                    elif provider == room.DELIVERED and type(text) is int:
                        delivered.discard(text)
                        if text in coming:
                            self.append_message({"text": coming.pop(text)}, True)
                    elif provider:
                        self.draw_event(provider, text)
                    else:
                        followup(saved_words(text, False))
                if index < len(turn["answers"]):
                    answer = turn["answers"][index]
                    if answer.get("role") == "저장된 요약":
                        # A recovery summary may include completed answers from before the final one.
                        answer = {**answer, "text": public_text(questions.readable(answer["text"], short=True))}
                    if answer.get("text") or answer.get("denials"):
                        if (index == len(turn["answers"]) - 1 and answer.get("provider") == "codex" and not turn.get("stopped")
                                and answer.get("elapsed") is not None):
                            self.chat.fold_turn(answer["elapsed"], answer.get("ended"))
                        self.append_message(answer)
            for work in self.chat.works:
                work.unfold()
            self.chat.works.clear()
            self.chat.drop_helpers()
            if turn.get("stopped"):
                if turn.get("short"):
                    # Only the structured exchange belongs here. The rest is a note for the next AI.
                    replies, progress = planner.split_answer(turn.get("progress", ""))
                    for later, question, words in replies:
                        if question:
                            text = public_text(planner.as_typed(question)) if later is None else saved_words(question, short=True)
                            self.append_message({"role": ui("저장된 요약"), "text": text})
                        if words:
                            followup(saved_words(words, short=True))
                    if answer := room.answer_block(progress)[0]:
                        self.append_message({"role": ui("저장된 요약"), "text": public_text(planner.as_typed(answer))})
                self.chat.stopped_marker(notice(turn.get("stop_reason", "")), turn.get("provider"))
            elif questions.compacted(turn):
                self.chat.compacted_marker(turn["answers"][-1].get("provider"))
            elif questions.unanswered(turn):
                self.chat.unanswered_marker()
            for request, saved in turn.get("copies", []):  # written by versions before 0.2.0
                saved = saved if isinstance(saved, list) else [saved]
                self.append_message({"text": str(request)}, True)
                self.append_message({"role": ui("파일 저장"), "text": "\n".join(map(str, saved))})
            for line in turn.get("after") or ():
                self.draw_event("picked", line)
            yield
        for text in late:
            self.append_message({"text": text}, True)

    def draw_event(self, provider, text):
        if provider == "verification" and isinstance(text, str):
            self.chat.app_line(ui(text))
        elif provider == "picked" and isinstance(text, dict):
            self.chat.show_choice(text)
        elif (provider == "step" and isinstance(text, dict) and text.get("provider") in PROVIDERS
              and (step := restored(text.get("step")))):
            self.chat.add_step({"provider": text.get("provider"), "role": str(text.get("role", "")),
                                "helper": str(text.get("helper", "")), "step": step}, folded=True)
        elif provider in ("begun", "said") and isinstance(text, dict) and text.get("provider") in PROVIDERS:
            work = self.chat.helper_work(str(text.get("helper", "")), text["provider"], str(text.get("role", "")))
            if isinstance(words := text.get("text"), str):
                work.say(words)
        elif provider == "helper" and isinstance(text, dict) and text.get("provider") in PROVIDERS:
            ident = str(text.get("helper", ""))
            self.chat.helper_work(ident, text["provider"], str(text.get("role", "")),
                                  model_used(text.get("model"), text.get("effort")))
            self.chat.end_helper(ident, text)

    def reset_model(self):
        self.clear_permissions()
        self.arrange()

    def run_command(self, name):
        if self.composer.editor.composing or self.chat.routing().route("", command=True) != "command":
            return
        if name == "/tokens":
            enabled = not self.live_tokens
            if self.save(lambda cfg: edit_preferences(cfg, live_tokens=enabled)):
                self.composer.editor.take()
                self.chat.app_line(ui("실시간 토큰 표시를 켰습니다.") if enabled else ui("실시간 토큰 표시를 껐습니다."))
                self.chat.bottom()
            return
        if name == COMPACT and self.state in ("running", "planning", "queued"):
            self.tell(ui("진행 중인 작업이 끝나면 대화를 압축할 수 있습니다."))
            return
        if not self.chat.can_choose_access():
            self.tell(ui("진행 중인 작업이 끝나면 설정을 변경할 수 있습니다."))
            return
        if name == COMPACT:
            self.compact()
            return
        if name == "/model":
            self.composer.editor.take()
            self.composer.model_list.open()
            return
        if name != "/permissions":
            return
        self.composer.editor.take()
        self.open_permissions()

    def compact(self):
        """The chosen AI shortens its own conversation, the way its client does."""
        if self.prompt is not None or not self.can_navigate():
            return
        name = self.composer.provider.service()
        focus = compact_args(self.composer.editor.committed())
        if len(focus) + len(COMPACT) + 1 > planner.MAX_REQUEST:
            self.tell(ui("요청은 최대 {limit:,}자까지 입력할 수 있습니다.", limit=planner.MAX_REQUEST))
            return
        if focus and name == "codex":
            self.tell(ui("Codex에서는 /compact만 입력하세요. 추가 지시는 압축이 끝난 뒤 보내세요."))
            return
        if focus and name == "agy":
            # Antigravity answers the text following the command. It can edit files, so use the normal task path.
            if self.session.pending:
                self.tell(ui("Antigravity는 /compact 뒤의 지시도 실행합니다. 다시 시도를 유지하려면 /compact만 입력하세요."))
                return
            if main_key(name) not in self.session.journal.links:
                self.launch(self.chat, focus)
                return
        if not name or main_key(name) not in self.session.journal.links:
            self.tell(ui("{client}에는 압축할 대화가 아직 없습니다.", client=LABELS[name]) if name else ui("압축할 대화가 아직 없습니다."))
            return
        options = self.shown_choice(self.chat)
        if options is not None:
            self.chat.compact(options, focus)

    def select_session_access(self, index):
        mode = self.composer.access.itemData(index)
        if mode == "full":
            # Qt selects the row before emitting activated. Keep the old label until confirmed.
            self.composer.access.pick(modes.mode_for(self))
            self.composer.permission_list.open(self.session.cwd, full=True)
        else:
            self.set_session_access(mode)

    def set_session_access(self, mode, approved=None):
        with hold_starts(self.chat):
            if not self.chat.can_choose_access() or not change_access_mode(self, mode, approved=approved):
                self.refresh_access()
        self.chat.field.setFocus()

    def open_permissions(self):
        if self.chat.can_choose_access():
            self.composer.permission_list.open(self.session.cwd)

    def submit(self, *, hurry=False):
        page = self.chat
        text = trim_message(page.composer.editor.committed())
        # A visible menu completes the name. After Esc only an exact command counts.
        command = page.composer.commands.current()
        # What follows /compact may become a separate request.
        if not page.accepts_message(compact_args(text) if command else text):
            return
        action = page.routing().enter(command or text, hurry, command=command)
        page.apply_message(*action, entered=True)

    def submit_now(self):
        self.submit(hurry=True)

    def shown_choice(self, page):
        """The model and effort shown on that page. None, and the reason on the page, if they can't be used."""
        if self.login_procs:
            page.tell(ui("공식 로그인 창에서 인증을 마친 뒤 다시 시도해 주세요."))
            return None
        picker, effort = page.composer.provider, page.composer.effort
        provider, model = picker.choice()
        name = picker.service()
        if (provider, model) == team.MEETING:
            if not all(self.enabled(p) for p in PROVIDERS):
                page.tell(ui(meeting.REQUIRED))
                return None
            return {"model": model}
        # Without a list nothing speaks against the choice. The planner reads one and checks it.
        known = not name or not self.enabled(name) or self.listed(name)
        if known and picker.currentData(picker.UNAVAILABLE):
            page.tell(strings(self.cfg)("selectModel"))
            return None
        if known and effort.currentData() and effort.currentData() not in effort.routes:
            page.tell(strings(self.cfg)("selectEffort"))
            return None
        choice = {"provider": provider, "model": model, "effort": effort.currentData()}
        return {k: v for k, v in choice.items() if v}

    def launch(self, page, text, waited=False):
        """Send with the model and effort shown on that page. False leaves the words with the user."""
        options = self.shown_choice(page)
        if options is None:
            return False
        page.plan_and_run(text, options, waited=waited)
        return True

    def look_ahead(self, page):
        """List the models of the AI that waits for its turn. That takes seconds and asks no model."""
        name, session, folder, path = page.composer.provider.service(), page.session, page.session.cwd, self.store.path
        known = session._catalogs.get(name)
        if not name or not self.enabled(name):
            return
        if isinstance(known, app.Catalog) and time.monotonic() - known.when < app.CATALOG_TTL / 2:
            return
        status = self.states.get(name)
        checked = self.catalog_times.get(name)

        def done(found, error):
            if (page.retired or session.cwd != folder or self.states.get(name) is not status
                    or self.catalog_times.get(name) != checked):
                return  # a more recent connection check supersedes this speculative lookup
            if not error and found and providers.reported(found[1]) and found[0].fingerprint and self.enabled(name):
                session._catalogs[name] = app.Catalog(found[2], found[1], found[0].fingerprint, found[0].version)

        self.bus.submit(lambda: available_models(name, folder, path), done, info=True)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and not self.isMinimized() and hasattr(self, "chat"):
            self.seen()

    def closeEvent(self, event):
        if self.closing:
            event.accept()
            return
        if self.settings and not self.settings.discard():
            event.ignore()
            return
        self.closing = True  # shared by every chat and helper, including packets waiting for the writer
        self.close_by = time.monotonic() + CLOSE_TIME
        self.stopping.emit()
        event.accept()
        self.hide()
        self.stops = {chat.session: self.bus.lane.submit(chat.session.save_stop) for chat in self.conversations()
                      if chat.state in ("running", "stopping") and not chat.compacting}
        self.writes = list(self.stops.values())
        self.catalog_clock.stop()
        self.usage.clock.stop()
        self.usage.close()
        self.login_clock.stop()
        for chat in self.conversations():
            if crew := chat.session.crew:
                crew.stop_by = self.close_by - .2  # leave time to store the main turn
            chat.stop()
            chat.saver.stop()
            if chat.prompt is not None:
                chat.prompt.reject()
        self.finish_close()

    def finish_close(self):
        """Retry failed saves while stopping, and give outstanding writes time to finish."""
        now = time.monotonic()
        if now < self.close_by:
            if all(f.done() for f in self.writes):
                self.stops = {s: self.bus.lane.submit(s.save_stop) for s, job in self.stops.items()
                              if isinstance(job.exception(), ConfigError)}
                self.writes = [*self.stops.values(), *self.choice_writer.flush()]
                for chat in self.conversations():
                    if not chat.busy and chat.session.unstored:
                        if chat.lane is None:  # a parked chat
                            chat.lane = ThreadPoolExecutor(1, thread_name_prefix="nexus-chat")
                        self.writes.append(chat.lane.submit(chat.session.save_again))
            if self.writes or self.has_work():
                QTimer.singleShot(40, self, self.finish_close)
                return
        elif now < self.close_by + SAVE_TIME - CLOSE_TIME and any(not f.done() for f in self.writes):
            QTimer.singleShot(40, self, self.finish_close)
            return
        for chat in self.conversations():
            chat.retire()
        QApplication.instance().styleHints().colorSchemeChanged.disconnect(self.theme_change)
        self.bus.shutdown()
        self.closed.emit()
