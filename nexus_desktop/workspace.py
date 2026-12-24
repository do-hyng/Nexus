"""Native workspace layout. No web server or embedded browser."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QShortcut
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QGraphicsOpacityEffect, QLineEdit, QMainWindow,
    QMenu, QSizePolicy, QWidget,
)

from nexus_desktop.locales.interface import bind, joined, tagged, ui
from nexus_terminal.config import PROVIDERS
from nexus_terminal.providers import LABELS
from nexus_terminal.textutil import one_line
from . import __version__
from .locales.notifications import notice
from . import exports
from .visuals import (box, button, frame, icon, label, line, pic, popup, recolor, row, scroll, set_role,
                      tint_titlebar, tone, wipe)
from .engine import preferences, strings
from .recent import RecentList
from .widgets import Activity, Composer, Request, message, update_message
from .usage_panel import UsagePanel

CENTER = Qt.AlignmentFlag.AlignHCenter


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
        self.effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.effect)
        self.fade = QPropertyAnimation(self.effect, b"opacity", self)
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


class Workspace(QMainWindow):
    titlebar = "nav"

    def showEvent(self, event):
        tint_titlebar(self, tone(self.titlebar))
        super().showEvent(event)

    def build(self):
        self.setWindowTitle("Nexus")
        self.setMinimumSize(935, 630)
        area = self.screen().availableGeometry()
        self.resize(min(1280, area.width() - 40), min(852, area.height() - 62))
        root = frame("page")
        self.setCentralWidget(root)
        whole = row(root)
        self.nav = frame("nav")
        self.nav.setFixedWidth(256)
        self.want_nav = True
        whole.addWidget(self.nav)
        self.sidebar()
        right = box()
        whole.addLayout(right, 1)
        self.header(right)
        center = row()
        right.addLayout(center, 1)
        work = box(margin=(22, 0, 22, 0))
        center.addLayout(work, 1)
        self.activity = Activity()
        self.activity.closeRequested.connect(lambda: self.panel(False))
        self.activity.hide()
        center.addWidget(self.activity)

        self.thread_view = QWidget()
        self.thread_body = box(self.thread_view, (0, 16, 8, 16), 26)
        self.thread_body.addStretch()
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
        self.usage = UsagePanel(self)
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
        status = row(self.progress, (6, 2, 2, 8), 8)
        self.phase_icon = pic("clock", 16, "muted")
        status.addWidget(self.phase_icon)
        self.phase = label("", "accent")
        self.phase.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        status.addWidget(self.phase, 1)
        self.elapsed = label("", "muted")
        status.addWidget(self.elapsed)
        self.end_paused = button(ui("여기서 종료"), "outline", tip=ui("다시 실행하지 않고 이 작업 종료"))
        self.end_paused.clicked.connect(self.finish_paused)
        self.end_paused.hide()
        status.addWidget(self.end_paused)
        self.resume = button(ui("이어서 실행"), "primary", "play", ui("중단된 작업 이어서 실행"), 14)
        self.resume.clicked.connect(self.retry)
        self.resume.hide()
        status.addWidget(self.resume)
        self.progress.hide()
        self.centered(work, self.progress)
        self.prompt = None
        self.stage_updates = {}
        self.live_activity = None
        self.followups = {}
        self.received = set()
        self.permission_grants = {}
        self.composer = Composer()
        self.composer.setMaximumWidth(730)
        self.composer.submitted.connect(self.submit)
        self.composer.stopped.connect(self.stop)
        self.composer.choose.connect(self.attach)
        self.composer.provider.opening.connect(self.refresh_catalogs)
        self.composer.effort.opening.connect(self.refresh_catalogs)
        self.composer.provider.refreshed.connect(self.refresh_efforts)
        self.composer.provider.currentIndexChanged.connect(lambda: self.refresh_efforts(switched=True))
        self.composer.service_change.connect(self.reset_model)
        self.composer.options.clicked.connect(self.request_options)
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
        self.deletion = DeletionNotice()
        self.deletion.dismissed.connect(lambda: self.hint.setVisible(not self.thread_area.isHidden()))
        foot.addWidget(self.deletion)
        self.lower_index = work.count()
        self.centered(work, self.footer, 5)
        self.keys = []
        for key, action in (("Ctrl+N", self.new), ("Ctrl+K", self.focus_search),
                            ("Ctrl+,", lambda: self.open_settings()), ("Ctrl+O", self.pick_project),
                            ("Ctrl+J", self.panel), ("Ctrl+B", self.toggle_nav), ("F1", self.open_guide)):
            sc = QShortcut(key, self)
            sc.activated.connect(action)
            self.keys.append(sc)
        self.update_project()
        self.arrange()

    @staticmethod
    def centered(layout, widget, stretch=0):
        band = row()
        band.addStretch(1)
        band.addWidget(widget, 10000)
        band.addStretch(1)
        layout.addLayout(band, stretch)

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
        bind(self.search, "toolTip", ui("대화와 그룹 검색  Ctrl+K"))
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
        self.models_button = button(ui("  모델 및 역할"), "nav", "layers", ui("AI 모델과 역할 설정"), 17)
        self.models_button.clicked.connect(lambda: self.open_settings(1))
        left.addWidget(self.models_button)
        help_btn = button(ui("  사용 가이드"), "nav", "book", ui("사용 가이드  F1"), 17)
        help_btn.clicked.connect(self.open_guide)
        left.addWidget(help_btn)
        end = row()
        self.settings_button = button(ui("  설정"), "nav", "settings", ui("Nexus 설정  Ctrl+,"), 17)
        for item in (self.models_button, help_btn, self.settings_button):
            item.setFixedHeight(36)
        self.settings_button.clicked.connect(lambda: self.open_settings())
        end.addWidget(self.settings_button, 1)
        end.addWidget(label(f"v{__version__}  ", "navMuted"))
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
        self.access_badge=button(ui("권한"), "flat", "shield", ui("권한 설정 열기"), 15)
        self.access_badge.clicked.connect(lambda:self.open_settings(7))
        h.addWidget(self.access_badge)
        self.refresh_access()
        self.usage_button = button(ui(" 사용량"), "flat", "gauge", ui("사용량과 남은 한도 보기"), 16)
        self.usage_button.clicked.connect(lambda: self.usage.open_usage())
        h.addWidget(self.usage_button)
        self.roles_button = button(ui(" 역할 배정"), "flat", "branch", ui("역할별 담당 서비스 선택"), 16)
        self.roles_button.clicked.connect(lambda: self.open_settings(2))
        h.addWidget(self.roles_button)
        self.status_button = button(ui(" 작업 현황"), "flat", "panel", ui("작업 현황 열기 / 닫기  Ctrl+J"), 16)
        self.status_button.clicked.connect(lambda: self.panel())
        h.addWidget(self.status_button)
        layout.addWidget(header)


    def refresh_access(self):
        mode=exports.mode_for(self)
        self.access_badge.setText(" " + ui(exports.ACCESS_NAMES[mode]))
        self.access_badge.setVisible(mode!="ask")
        set_role(self.access_badge,"fullAccess" if mode=="full" else "flat")
        if hasattr(self, "status_button") and hasattr(self, "composer"):
            self.arrange()
        self.access_badge.setToolTip(ui("전체 허용 중 · 파일 삭제와 명령 실행이 가능합니다. 눌러서 권한 변경") if mode=="full" else ui("권한 설정 열기"))

    def update_project(self):
        self.refresh_access()
        path = Path(self.session.cwd)
        short = self.project.fontMetrics().elidedText(path.name or str(path), Qt.TextElideMode.ElideMiddle, 190)
        self.project.setText(" " + short.replace("&", "&&"))
        self.project.setToolTip(self.session.workdir)
        self.setWindowTitle(f"{path.name or path}  ·  Nexus")

    def project_menu(self):
        if not self.can_navigate():
            return
        menu = popup(QMenu(self))
        current = menu.addAction(str(self.session.cwd).replace("&", "&&"))
        current.setEnabled(False)
        output = None
        if self.session.workdir != self.session.cwd:
            output = menu.addAction(icon("folder"), ui("이 대화의 결과물 폴더 열기"))
            output.setToolTip(self.session.workdir)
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
        if self.can_navigate():
            folder = QFileDialog.getExistingDirectory(self, ui("작업 폴더 선택"), self.session.cwd)
            if folder:
                self.new(folder=folder)

    def attach(self):
        full=exports.mode_for(self)=="full"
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
        self.composer.editor.appendPlainText(ui("참고 파일 경로\n") + "\n".join(paths))
        self.composer.editor.setFocus()

    def draw_list(self):
        query = self.search.text()
        self.recents.repaint_rows(self.entries, self.organization.groups, query, self.active_id)
        self.empty_list.setVisible(self.recents.count() == 0)
        self.empty_list.setText(ui("검색 결과가 없습니다.") if query.strip() else ui("이 폴더에 저장된 대화가\n아직 없습니다."))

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
        if hasattr(self, "composer"):
            self.arrange()

    def arrange(self):
        self.nav.setVisible(self.want_nav and (self.activity.isHidden() or self.width() >= 1170))
        small = self.width() - (self.nav.width() if not self.nav.isHidden() else 0) - (self.activity.width() if not self.activity.isHidden() else 0) < 715
        self.composer.options.setText(ui(" 옵션 적용됨") if self.overrides else ui(" 요청 옵션"))
        self.roles_button.setText(ui(" 역할 배정") if not small else "")
        self.status_button.setText("" if small and not self.access_badge.isHidden() else ui(" 작업 현황"))
        self.fit_header()

    def fit_header(self):
        if not hasattr(self, "footer"):
            return
        room = self.height() - self.composer.minimumSizeHint().height() - 126
        if not self.notice.isHidden():
            room -= min(150, self.notice.sizeHint().height())
        if not self.progress.isHidden():
            room -= 48
        for part in (self.emblem, self.title):
            part.setVisible(room >= 68)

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
        self.hint.setVisible(enabled and self.deletion.isHidden())
        for part in (self.composer, self.notice, self.progress, self.footer):
            part.setMaximumWidth(760 if enabled else 730)
        if not enabled:
            self.clear_permissions()
            self.jump.hide()
            self.follow = True
            wipe(self.thread_body)
            self.thread_body.addStretch()

    def append_message(self, content, user=False):
        return self.append_panel(message(content, preferences(self.cfg)["font_size"], user, self.session.workdir))

    def show_update(self, provider, text):
        self.clear_live_activity()
        return self.append_panel(update_message(provider, text, preferences(self.cfg)["font_size"]))

    def show_live_activity(self, provider, action):
        # A single transient label for clients that sent a tool event but no prose.
        if self.state != "running" or self.prompt or self.stage_updates:
            return
        labels = {"read": "파일 확인 중", "write": "파일 변경", "command": "명령 실행 요청", "web": "웹 검색"}
        if action not in labels:
            return
        text = ui("{client} · {role}", client=LABELS[provider], role=ui(labels[action]))
        if self.live_activity:
            bind(self.live_activity[0], "text", text)
        else:
            note = label(text, "muted")
            self.live_activity = note, self.append_panel(note)

    def clear_live_activity(self):
        if self.live_activity:
            self.remove_panel(self.live_activity[1])
            self.live_activity = None

    def settle_updates(self, keep=()):
        self.clear_live_activity()
        for text, band in self.stage_updates.items():
            if text not in keep:
                self.remove_panel(band)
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
            item.set_delivery(ui("전송 중지됨"))
        else:
            item.set_delivery(ui("추가 요청 접수") if received else ui("전달 대기 중"))

    def stopped_marker(self):
        note = label(ui("응답 중지됨"), "muted")
        bind(note, "toolTip", ui("중지하기 전에 변경된 파일은 그대로 유지됩니다."))
        self.append_panel(note)

    def append_panel(self, panel):
        if self.thread_area.isHidden():
            self.show_chat(True)
        panel.setMaximumWidth(740)
        band = row()
        band.addStretch(1)
        band.addWidget(panel, 10000)
        band.addStretch(1)
        self.thread_body.insertLayout(self.thread_body.count()-1, band)
        if self.follow:
            QTimer.singleShot(0, self.bottom)
        return band

    def undo_submission(self, band, draft):
        """Failed local checks must leave the original request editable and unsent."""
        self.remove_panel(band)
        self.composer.editor.setPlainText(draft)

    def remove_panel(self, band):
        self.thread_body.removeItem(band)
        wipe(band)
        band.deleteLater()
        if self.thread_body.count() == 1 and not self.active_id:
            self.show_chat(False)

    def present(self, card, resolve):
        """A decision is a transient conversation item, never an editor replacement."""
        if self.prompt is not None or self.closing or self.bus.closed:
            card.deleteLater()
            resolve(False)
            return
        self.prompt = card
        self.clear_live_activity()
        self.bottom()
        band = self.append_panel(card)

        def finish(allowed):
            if self.prompt is not card:
                return
            self.prompt = None
            self.remove_panel(band)
            self.refresh_controls()
            resolve(allowed and not self.closing and not self.bus.closed)
            if not self.closing and self.prompt is None:
                self.composer.editor.setFocus()

        card.decided.connect(finish)
        card.show()
        self.refresh_controls()
        if not self.composer.editor.hasFocus():
            card.no.setFocus()

    def keyPressEvent(self, event):
        if self.prompt is not None and event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.prompt.reject()
            return
        if (event.key() == Qt.Key.Key_Escape and not event.isAutoRepeat() and not event.modifiers()
                and not self.composer.editor.composing and self.state == "running"):
            event.accept()
            self.stop()
            return
        super().keyPressEvent(event)

    def clear_permissions(self):
        for revoke in list(self.permission_grants.values()):
            revoke()

    def decision_receipt(self, client, categories, outcome, key=None):
        """Only the current conversation can hold a revocable, in-memory grant."""
        scope = joined(tagged(k) for k in dict.fromkeys(categories)
                       if k in ("command", "read", "write", "network")) or tagged("ask")
        receipt = frame("message")
        bind(receipt, "accessibleName", tagged("ask"))
        line_ = row(receipt, spacing=8)
        line_.addWidget(pic("shield", 16, "muted"))
        def caption(result):
            return tagged("decision", client=client, scope=scope.translated(), result=tagged(result))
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
        for ctrl in (self.settings_button, self.models_button, self.roles_button, self.access_badge,
                     self.fresh, self.project, self.down, self.recents, self.create_group):
            ctrl.setEnabled(allow)
        self.composer.enable_run(self.state, self.accept and not self.adding and self.prompt is None)
        if self.state == "idle" and self.session.pending:
            self.composer.send.setEnabled(False)
            self.composer.editor.setPlaceholderText(ui("이어서 실행하거나 여기서 종료한 뒤 새 메시지를 보내세요"))
        paused = self.state == "idle" and bool(self.session.pending)
        self.end_paused.setVisible(paused)
        self.end_paused.setEnabled(allow)
        self.resume.setVisible(paused)
        recolor(self.phase_icon, "warn" if paused else "muted")
        self.progress.setVisible(self.state != "idle" or bool(self.session.pending))
        locked = self.adding or (self.prompt is None and self.state in ("planning", "loading", "stopping", "organizing"))
        self.composer.editor.setReadOnly(locked)
        self.composer.add.setEnabled(not locked and self.prompt is None)
        if self.prompt is not None:
            self.composer.editor.setPlaceholderText(strings(self.cfg)("draft"))
        self.adjust_hint()
        self.usage.manage.setEnabled(allow)
        self.arrange()

    def refresh_services(self):
        self.usage.sync()
        self.composer.provider.populate(self.cfg, self.catalogs)

    def refresh_efforts(self, *, switched=False, restore=None):
        self.composer.effort.populate(self.cfg, self.catalogs, self.composer.provider.choice(),
                                      switched=switched, restore=restore)

    def adjust_hint(self):
        key = "Enter" if preferences(self.cfg)["send_key"] == "enter" else "Ctrl + Enter"
        if self.prompt is not None:
            tip = strings(self.cfg)("pendingTip")
        elif self.state == "running":
            tip = ui("{key}로 추가 요청 보내기", key=key) if self.accept else ui("다음 단계 준비 중")
        elif self.state == "idle" and self.session.pending:
            tip = ui("이어서 실행하거나 여기서 종료한 뒤 새 메시지를 보내세요")
        else:
            tip = ui("{key}로 전송, Shift + Enter로 줄바꿈", key=key)
        self.hint.setText(tip)

    def show_deletion(self, count):
        self.hint.hide()
        message = ui("대화만 삭제했습니다. 파일은 유지됩니다.")
        if count:
            message = ui("대화를 삭제하고 파일 1개를 휴지통으로 옮겼습니다." if count == 1 else
                         "대화를 삭제하고 파일 {count:,}개를 휴지통으로 옮겼습니다.", count=count)
        self.deletion.display(message)

    def tell(self, text="", error=True, *, sid=None):
        # A sidebar export can belong to a conversation other than the open one.
        self.notice_sid = (sid or self.active_id) if text else None
        if not text:
            self.deletion.dismiss()
        self.notice.setVisible(bool(text))
        self.notice_label.setText(one_line(str(text), 155))
        self.notice_label.setToolTip(str(text))
        set_role(self.notice, "alert" if error else "soft")
        set_role(self.notice_label, "alertText" if error else "noticeText")
        self.fit_header()
