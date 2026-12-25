"""GUI controller. Provider work is serialized in a single background lane."""
from __future__ import annotations

import copy
import subprocess
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QTextBrowser

from nexus_desktop.locales.interface import activate, bind, count_ui, language, retranslate, ui
from nexus_desktop.locales.notifications import notice
from nexus_terminal import app, planner, providers, scratch
from nexus_terminal.config import EFFORT_NAME, PROVIDERS, ConfigError, ConfigStore
from nexus_terminal.providers import LABELS
from nexus_terminal.sessions import Journal
from nexus_terminal.textutil import redact
from .engine import (
    Archive, DesktopSession, Dispatch, available_models, effort_routes, model_title, preferences, save_folder,
    starting_folder, strings, ui_error,
)
from .commands import PermissionPicker
from .settings import Settings, change_access_mode
from . import exports
from .permission_ui import ToolPrompt, ExportPrompt, RetryPrompt, DestinationDialog
from .library import Library, SidebarState
from .organize import DeleteDialog, GroupDialog, RenameDialog
from .outputs import Removal
from .visuals import Dialog, apply_style, box, button, icon, label, row
from .widgets import RequestOptions, TextView, typeset
from .workspace import Workspace


class Window(Workspace):
    providerChanged = Signal(str)

    def __init__(self, path=None, project=None):
        super().__init__()
        self.store = ConfigStore(path)
        self.cfg = self.store.load()
        pref = preferences(self.cfg)
        activate(pref["language"])
        folder = starting_folder(self.cfg, project)
        self.bus = Dispatch(self)
        self.bus.submit(scratch.sweep, lambda *_: None, info=True)
        self.bus.event.connect(self.handle, Qt.ConnectionType.QueuedConnection)
        self.session = DesktopSession(ConfigStore(self.store.path), folder, self.bus.event.emit)
        self.state, self.active_id = "idle", None
        self.accept = self.adding = self.updating = self.closing = self.ignore_plan = False
        self.overrides, self.states, self.catalogs = {}, {}, {}
        self.fetching, self.login_procs, self.lookups = set(), {}, {}
        self.catalog_times = {}
        self.entries, self.list_version = [], 0
        self.organization = SidebarState()
        self.launch_time = time.monotonic()
        self.build()
        self.clock = QTimer(self)
        self.clock.setInterval(1000)
        self.clock.timeout.connect(self.tick)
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

    def boot(self):
        for name in PROVIDERS:
            self.refresh_provider(name)
        self.reload_list(preferences(self.cfg)["restore"])

    def apply_theme(self):
        apply_style(QApplication.instance(), preferences(self.cfg)["theme"])
        for view in self.findChildren(TextView):
            view.update_text(preferences(self.cfg)["font_size"])
        self.search_action.setIcon(icon("search", 17))

    def can_navigate(self):
        return self.state == "idle" and not self.adding and not self.updating and not self.closing

    def save(self, change):
        previous = self.cfg
        was=exports.mode_for(self)
        try:
            self.cfg = self.store.update(change)
        except ConfigError as exc:
            QMessageBox.warning(self, ui("설정을 저장하지 못했습니다"), ui_error(exc))
            return False
        old, current = preferences(previous), preferences(self.cfg)
        if old["language"] != current["language"]:
            activate(current["language"])
            retranslate(self)
            self.draw_list()
            self.refresh_controls()
            self.describe_options()
            self.refresh_efforts()
        if (was != exports.mode_for(self)
                or any(old[k] != current[k] for k in old if k.startswith("ask_"))):
            self.access_changed()
        elif previous["providers"] != self.cfg["providers"]:
            self.clear_permissions()
        self.refresh_access()
        self.composer.editor.key = current["send_key"]
        if old["theme"] != current["theme"]:
            self.apply_theme()
        elif old["font_size"] != current["font_size"]:
            for view in self.findChildren(TextView):
                view.update_text(current["font_size"])
        self.adjust_hint()
        self.refresh_services()
        return True

    def access_changed(self):
        self.clear_permissions()
        self.bus.submit(self.session.pool.close, lambda value, error: self.tell(error) if error else None)

    def open_settings(self, page=0, provider=None):
        if not self.can_navigate():
            self.tell(ui("진행 중인 작업이 끝나면 설정을 변경할 수 있습니다."))
            return
        pane = Settings(self, page, provider)
        pane.exec()
        pane.deleteLater()
        self.refresh_services()
        self.composer.editor.setFocus()

    def open_guide(self):
        popup = Dialog(QApplication.activeModalWidget() or self)
        popup.setWindowTitle(ui("Nexus 사용 가이드"))
        size = self.screen().availableGeometry()
        popup.resize(min(756, size.width()-42), min(764, size.height()-66))
        layout = box(popup, (26, 22, 26, 20), 14)
        layout.addWidget(label(ui("사용 가이드"), "title"))
        doc = QTextBrowser()
        doc.setOpenLinks(False)
        doc.setOpenExternalLinks(False)
        try:
            guide = "README.md" if language() == "en" else "README.ko.md"
            doc.setMarkdown(Path(__file__).with_name(guide).read_text(encoding="utf-8"))
        except OSError:
            doc.setPlainText(ui("Ctrl + , 로 설정을 열고 서비스 연결에서 사용할 AI와 로그인 상태를 확인하세요."))
        typeset(doc.document(), 150)
        layout.addWidget(doc, 1)
        buttons = row()
        close = button(ui("닫기"), "primary")
        close.clicked.connect(popup.accept)
        buttons.addStretch()
        buttons.addWidget(close)
        layout.addLayout(buttons)
        popup.exec()
        popup.deleteLater()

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
        self.bus.submit(lambda: self.session.pool.close(name), self.show_error)
        self.refresh_provider(name, True)

    def forget_lookup(self, name):
        self.clear_permissions()
        self.usage.forget(name)
        self.lookups[name] = self.lookups.get(name, 0)+1
        self.fetching.discard(name)
        self.catalogs.pop(name, None)
        self.catalog_times.pop(name, None)
        self.states.pop(name, None)
        self.bus.submit(lambda: self.session._catalogs.pop(name, None), self.show_error)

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
        if not self.can_navigate() or self.isMinimized() or (popup and not isinstance(popup, Settings)):
            return
        for name in PROVIDERS:
            if self.enabled(name) and name not in self.fetching:
                self.refresh_provider(name)

    def refresh_provider(self, name, force=False):
        if not self.enabled(name) or name in self.fetching or name in self.login_procs:
            self.refresh_services()
            self.providerChanged.emit(name)
            return
        if not force and time.monotonic() - self.catalog_times.get(name, float("-inf")) < app.CATALOG_TTL:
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
                self.states[name] = providers.Status(name, "unknown", error)
                self.catalogs.pop(name, None)
            elif data and self.enabled(name):
                state, models, when = data
                self.states[name] = state
                self.catalogs[name] = models
                if models:
                    self.bus.submit(lambda: self.session._catalogs.update({name: (when, models)}), self.show_error)
            if not self.catalogs.get(name):
                self.bus.submit(lambda: self.session._catalogs.pop(name, None), self.show_error)
            self.refresh_services()
            self.providerChanged.emit(name)

        self.bus.submit(lambda: available_models(name, folder, self.store.path), finish, info=True)

    def login(self, name):
        if not self.enabled(name) or name in self.login_procs or self.updating:
            return
        try:
            cmd = providers.command(name) + providers._LOGIN[name]
            self.login_procs[name] = subprocess.Popen(
                cmd, cwd=self.session.cwd, env=providers.child_env(), shell=False,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
        except (OSError, providers.CliMissing) as exc:
            QMessageBox.warning(self, ui("로그인 창을 열지 못했습니다"), ui_error(exc))
            return
        self.forget_lookup(name)
        self.bus.submit(lambda: self.session.pool.close(name), self.show_error)
        self.login_clock.start()
        self.refresh_services()
        self.providerChanged.emit(name)

    def follow_logins(self):
        for name, proc in list(self.login_procs.items()):
            if proc.poll() is not None:
                del self.login_procs[name]
                self.refresh_provider(name, True)
        if not self.login_procs:
            self.login_clock.stop()

    def update_provider(self, name):
        automatic = name == "auto"
        if self.updating or self.state != "idle" or self.login_procs:
            return
        if not automatic:
            if not self.enabled(name):
                return
            if QMessageBox.question(self, ui("CLI 업데이트"), ui("{client} 공식 업데이트를 실행할까요?", client=LABELS[name]),
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
                return
        self.updating = True
        self.set_state("updating", ui("CLI 업데이트 확인 중"))
        for p in PROVIDERS:
            self.providerChanged.emit(p)

        def finished(result, error):
            self.updating = False
            self.set_state("idle")
            if self.closing:
                return
            if automatic:
                if error:
                    self.tell(error)
                self.boot()
            else:
                self.forget_lookup(name)
                self.refresh_provider(name, True)
                if error or not result or result[0] in ("busy", "failed"):
                    QMessageBox.warning(self, ui("업데이트"), error or (notice(result[1]) if result else ui("확인할 수 없습니다.")))
                else:
                    QMessageBox.information(self, ui("업데이트"), notice(result[1]))
            for p in PROVIDERS:
                self.providerChanged.emit(p)

        self.bus.submit(lambda: self.session.maintain(name), finished)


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
            # A late startup lookup must not replace a new chat the user has already configured.
            if (auto and self.can_navigate() and not self.active_id and not self.composer.editor.toPlainText()
                    and self.session.access.override is None
                    and not QApplication.activeModalWidget() and not QApplication.activePopupWidget()):
                if rows and rows[0]["state"] != "running":
                    self.restore(rows[0]["id"])

        self.bus.submit(lambda: Archive(path, folder).index(), complete, info=True)

    def confirm_draft(self):
        if not self.composer.editor.toPlainText().strip():
            return True
        return QMessageBox.question(self, ui("전송하지 않은 요청"), ui("작성 중인 입력을 비우고 이동할까요?"),
                                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                    QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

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

    @Slot(str, str, object)
    def conversation_action(self, action, key, target=None):
        if not self.can_navigate():
            return
        group = self.organization.groups.get(key)
        entry = next((item for item in self.entries if item["id"] == key), None)
        if not group and not entry:
            self.reload_list()
            return
        if group:
            if action == "fold":
                if self.search.text().strip():
                    self.search.clear()
                    return
                folded = not group.get("collapsed")
                self.update_library(lambda lib, v: lib.change_group(key, version=v, collapsed=folded), "")
            elif action == "pin":
                pinned = not group.get("pinned")
                self.update_library(lambda lib, v: lib.change_group(key, version=v, pinned=pinned),
                            ui("그룹을 상단에 고정했습니다.") if pinned else ui("그룹 고정을 해제했습니다."))
            elif action == "edit_group":
                self.edit_group(key)
            elif action == "dissolve":
                prompt = QMessageBox(self)
                prompt.setWindowTitle(ui("그룹 해제"))
                prompt.setTextFormat(Qt.TextFormat.PlainText)
                prompt.setText(ui("‘{title}’ 그룹을 해제할까요?", title=group["title"]))
                prompt.setInformativeText(ui("소속 대화와 고정 상태, 작업 파일은 유지됩니다."))
                prompt.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                prompt.setDefaultButton(QMessageBox.StandardButton.No)
                if prompt.exec() == QMessageBox.StandardButton.Yes:
                    self.update_library(lambda lib, v: lib.change_group(key, version=v, dissolve=True), ui("그룹을 해제했습니다."))
                prompt.deleteLater()
            return
        if action == "open":
            if key != self.active_id:
                self.restore(key)
        elif action == "new_group":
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
        elif action == "export":
            mode = exports.mode_for(self) if key == self.active_id else exports.default_for(self)
            if preferences(self.cfg)["export_mode"]=="block" or mode=="read":
                self.tell(ui("설정 → 권한에서 외부 폴더 저장을 켜 주세요."))
                return
            dialog=DestinationDialog(self)
            if dialog.exec()==QDialog.DialogCode.Accepted and dialog.location.value():
                self.start_export(key,dialog.location.value())
            dialog.deleteLater()
        elif action == "delete":
            self.confirm_removal(entry)

    def saved_message(self, saved):
        t = strings(self.cfg)
        return {"role": t("save"), "text": t("saved", count=len(saved)) + "\n" + "\n".join(saved)}

    def start_export(self, sid, target, names=None, auto=False, *, user_text=""):
        if not self.can_navigate() or not sid or not target:
            return
        config=self.store.path
        source=self.session.cwd
        access = self.session.access if sid == self.active_id else None
        t = strings(self.cfg)
        self.set_state("organizing", t("checkingCopy"))

        def complete(saved,error):
            self.set_state("idle")
            if error:
                self.tell(error, sid=sid)
                if self.active_id == sid:
                    self.activity.logs.appendPlainText(error)
                return
            message = self.saved_message(saved)
            if self.active_id != sid:
                self.tell(message["text"], False, sid=sid)
                return
            if self.notice_sid == sid and self.notice_label.objectName() == "noticeText":
                self.tell()
            self.activity.logs.appendPlainText(message["text"])
            if user_text:
                self.append_message({"text": user_text}, True)
                if self.composer.editor.toPlainText().strip() == user_text:
                    self.clear_task(keep_model=True)
            self.append_message(message)

        def offer(prepared,error):
            if self.closing or error:
                self.set_state("idle")
                if error:
                    self.tell(error, sid=sid)
                return
            try:
                current=self.store.load()
            except ConfigError as exc:
                self.set_state("idle")
                self.tell(ui_error(exc), sid=sid)
                return
            mode=preferences(current)["export_mode"]
            active_mode = access.mode(current, source) if access else exports.access_mode(current, source, prepared.plan.scope)
            if (active_mode=="read" or mode=="block"
                    or mode=="trusted" and not exports.trusted(current,prepared.plan.scope,prepared.destination)):
                self.set_state("idle")
                self.tell(ui("현재 권한으로는 여기에 저장할 수 없습니다. 설정 → 권한을 확인하세요."), sid=sid)
                return
            automatic=auto and exports.can_auto(prepared,current,mode)
            if automatic:
                publish_files(prepared, [prepared.files[0].name], True)
                return
            card = ExportPrompt(self, prepared)
            self.phase.setText(t("checkCopy"))
            self.phase.setToolTip(ui("저장할 파일 확인"))

            def answer(approved):
                selected = card.selected()
                batch = card.prepared
                if not approved or not selected or self.closing:
                    self.set_state("idle")
                    self.tell(t("saveCancelled"), False, sid=sid)
                    return
                if card.remember and not self.save(lambda data: exports.set_grant(
                        data, batch.plan.scope, batch.destination, expected=batch.identity)):
                    self.set_state("idle")
                    return
                publish_files(batch, selected, False)

            self.present(card, answer)

        def publish_files(prepared, selected, automatic):
            self.phase.setText(t("saving"))

            def publish():
                saved = exports.publish(config, source, prepared, selected, automatic=automatic, access=access)
                if user_text and self.session.journal.sid == sid:
                    try:
                        if preferences(self.store.load())["history"]:
                            Archive.record_copy(self.session.journal, prepared.plan.rev, user_text, saved)
                    except (ConfigError, KeyError, AttributeError, TypeError, ValueError):
                        # A saved file must never be retried because of a transcript failure.
                        self.session.send_event("warning", {"text": ui("복사 내역을 대화 기록에 추가하지 못했습니다.")})
                return saved
            self.bus.submit(publish, complete)
        self.bus.submit(lambda:exports.prepare(config,source,sid,target,names),offer)

    def confirm_removal(self, entry):
        if not self.can_navigate():
            return
        sid = entry["id"]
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
            active = self.active_id == sid
            self.phase.setText(ui("파일과 대화 정리 중") if selected else ui("대화 삭제 중"))

            def remove():
                if active:
                    self.session.close()
                count = operation.commit(plan, selected)
                if active:
                    self.session.reset()
                return count

            def done(count, error):
                if not error:
                    self.entries = [r for r in self.entries if r["id"] != sid]
                    if self.notice_sid == sid:
                        self.tell()
                    if active:
                        self.active_id = None
                        self.activity.reset()
                        self.panel(False)
                        self.show_chat(False)
                        self.composer.editor.setFocus()
                self.set_state("idle")
                self.draw_list()
                self.reload_list()
                if error:
                    self.tell(error, sid=sid)
                else:
                    self.show_deletion(count)

            self.bus.submit(remove, done)

        self.bus.submit(lambda: operation.preview(sid), offer)

    def clear_task(self, *, keep_model=False):
        self.overrides.clear()
        self.composer.editor.clear()
        if not keep_model:
            self.composer.effort.pick(None)
            self.composer.provider.populate(self.cfg, self.catalogs, (None, None))
        self.composer.options.setToolTip(ui("유형, 난이도, 실행 전략, 모델과 작업·저장 위치 지정"))
        self.arrange()

    def new(self, _checked=False, *, folder=None):
        if not self.can_navigate() or not self.confirm_draft():
            return
        try:
            path = starting_folder(self.cfg, folder or self.session.cwd)
        except ConfigError as exc:
            self.tell(notice(str(exc)))
            return
        changed = path != self.session.cwd
        self.set_state("loading", ui("새 대화 준비 중"))
        self.list_version += 1

        def ready(result, error):
            self.set_state("idle")
            if error:
                self.tell(error)
                return
            self.active_id = None
            self.show_chat(False)
            self.panel(False)
            self.clear_task()
            self.activity.reset()
            self.search.clear()
            self.tell()
            self.update_project()
            if changed:
                self.entries = []
                self.organization = SidebarState()
                self.draw_list()
                self.save(lambda d: save_folder(d, path))
                for name in PROVIDERS:
                    self.forget_lookup(name)
                    self.refresh_provider(name, True)
            self.reload_list()
            self.composer.editor.setFocus()

        self.bus.submit(lambda: self.session.reset(path), ready)

    def restore(self, sid):
        if not self.can_navigate() or not self.confirm_draft():
            self.draw_list()
            return
        self.set_state("loading", ui("대화 불러오는 중"))

        def finish(data, error):
            if error:
                self.tell(error)
                self.draw_list()
                self.set_state("idle")
                return
            self.tell()
            self.clear_task()
            self.show_chat(False)
            self.panel(False)
            self.activity.reset()
            self.active_id = self.session.journal.sid
            turns, short = data
            if short:
                self.append_message({"role": ui("이전 기록"), "text": ui("저장된 최근 내용만 불러왔습니다.")})
            for turn in turns:
                self.append_message({"text": turn["request"]}, True)
                events = {}
                for index, provider, text in turn.get("events", ()):
                    events.setdefault(index, []).append((provider, text))
                for index in range(len(turn["answers"]) + 1):
                    for provider, text in events.get(index, ()):
                        if provider in PROVIDERS:
                            self.show_update(provider, text)
                        elif not provider:
                            self.append_message({"text": text}, True)
                    if index < len(turn["answers"]):
                        self.append_message(turn["answers"][index])
                if turn.get("stopped"):
                    self.stopped_marker()
                for request, saved in turn.get("copies", []):
                    self.append_message({"text": request}, True)
                    self.append_message(self.saved_message(saved))
            if turns:
                chosen = turns[-1].get("chat_model")
                if (isinstance(chosen, list) and len(chosen) == 2 and chosen[0] in PROVIDERS
                        and (chosen[1] is None or isinstance(chosen[1], str))):
                    self.composer.provider.populate(self.cfg, self.catalogs, tuple(chosen))
                effort = turns[-1].get("chat_effort")
                if isinstance(effort, str) and EFFORT_NAME.fullmatch(effort) and effort != "auto":
                    self.refresh_efforts(restore=effort)
                for answer in turns[-1]["answers"]:
                    if answer.get("usage"):
                        self.activity.count(answer)
            bind(self.activity.phase, "text", ui("저장된 작업"))
            self.activity.logs.appendPlainText(ui("저장된 대화를 열었습니다. 다시 실행한 단계는 없습니다."))
            self.set_state("idle")
            if self.session.journal.state == "issues":
                self.tell(ui("이 작업은 최종 검토를 통과하지 못했습니다. 남은 문제를 확인하세요."))
            self.reload_list()
            self.composer.editor.setFocus()
            self.bottom()

        self.bus.submit(lambda: self.session.open_saved(sid), finish)

    def reset_model(self):
        self.clear_permissions()
        for key in ("model", "effort", "assign"):
            self.overrides.pop(key, None)
        self.arrange()

    def request_options(self):
        if self.can_navigate():
            self.refresh_catalogs()
            popup = RequestOptions(self)
            if popup.exec() == QDialog.DialogCode.Accepted:
                self.overrides = popup.values()
                self.describe_options()
                self.arrange()
            popup.deleteLater()

    def describe_options(self):
        values = self.overrides
        provider = self.composer.provider.currentData()
        labels = [ui(table[values[key]]) for key, table in (
            ("kind", planner.KINDS), ("difficulty", planner.LEVELS), ("strategy", planner.STRATEGY_LABELS)
        ) if values.get(key) in table]
        if provider and values.get("model"):
            labels.append(model_title(provider, self.catalogs.get(provider, []), values["model"]))
        if values.get("effort"):
            labels.append(values["effort"])
        if values.get("layout"):
            labels.append(ui("대화별 결과물 폴더") if values["layout"] == "new" else ui("현재 폴더에서 직접 작업"))
        if "destination" in values:
            labels.append(values["destination"] or ui("작업 폴더만"))
        for kind, client in values.get("assign", {}).items():
            labels.append(f"{ui(planner.KINDS[kind])} · {LABELS.get(client, ui('자동'))}")
        self.composer.options.setToolTip(" / ".join(labels) or ui("요청 옵션"))

    def run_command(self, name):
        if self.prompt is not None or self.composer.editor.composing:
            return
        if not self.can_navigate() or self.session.pending:
            self.tell(ui("진행 중인 작업이 끝나면 설정을 변경할 수 있습니다."))
            return
        if name != "/permissions":
            return
        self.composer.editor.clear()
        self.open_permissions()

    def select_session_access(self, index):
        mode = self.composer.access.itemData(index)
        # Qt selects the row before emitting activated. Keep the old label until confirmed.
        if mode == "full":
            self.composer.access.pick(exports.mode_for(self))
        if self.prompt is not None or self.session.pending or not change_access_mode(self, mode):
            self.refresh_access()
        self.composer.editor.setFocus()

    def open_permissions(self):
        if not self.can_navigate() or self.prompt is not None:
            return
        access = self.session.access
        picker = PermissionPicker(self)
        accepted = picker.exec() == QDialog.DialogCode.Accepted
        choice = picker.mode
        picker.deleteLater()
        if accepted and access is self.session.access:
            if choice == "settings":
                self.open_settings(7)
            else:
                change_access_mode(self, choice)
        self.composer.editor.setFocus()

    def submit(self):
        if self.prompt is not None:
            return
        if command := self.composer.commands.current():
            self.run_command(command)
            return
        text = self.composer.editor.toPlainText().strip()
        if not text:
            self.composer.editor.setFocus()
            return
        if len(text) > planner.MAX_REQUEST:
            self.tell(ui("요청은 최대 {limit:,}자까지 입력할 수 있습니다.", limit=planner.MAX_REQUEST))
            return
        if self.state == "running":
            if self.accept and self.active_id and not self.adding:
                self.add(text)
            else:
                self.tell(ui("현재 단계에서는 추가 요청을 보낼 수 없습니다. 입력은 그대로 두었습니다."))
            return
        if not self.can_navigate() or self.session.pending:
            return
        if (self.active_id and self.session.journal.last_writer and not self.overrides.get("kind")
                and (label := exports.save_only(text))):
            if exports.mode_for(self) == "read" or preferences(self.cfg)["export_mode"] == "block":
                self.tell(ui("외부 저장이 꺼져 있습니다. 설정 → 권한을 확인하세요."))
                return
            if self.overrides.get("destination") == "":
                self.tell(ui("작업 폴더에만 저장하도록 설정했습니다. 요청 옵션에서 저장 위치를 변경하세요."))
                return
            target = self.overrides.get("destination") or exports.places().get(label)
            if not target:
                self.tell(ui("요청한 위치를 찾지 못했습니다. 대화 메뉴의 파일 저장에서 폴더를 선택하세요."))
                return
            self.start_export(self.active_id, target, names=[], user_text=text)
            return
        if not any(self.enabled(p) for p in PROVIDERS):
            self.open_settings()
            return
        if self.login_procs:
            self.tell(ui("공식 로그인 창에서 인증을 마친 뒤 다시 시도해 주세요."))
            return
        opts = self.overrides.copy()
        picker = self.composer.provider
        provider, model = picker.choice()
        if picker.currentData(picker.UNAVAILABLE):
            self.tell(strings(self.cfg)("selectModel"))
            return
        # A one-request model has its own effort or Auto. Do not leak the
        # conversation's strength to a different model.
        effort = self.composer.effort
        if not opts.get("model") and not opts.get("effort") and effort.currentData():
            if effort.currentData() not in effort.routes:
                self.tell(strings(self.cfg)("selectEffort"))
                return
            opts["effort"] = effort.currentData()
        if provider:
            opts["provider"] = provider
            if model:
                opts.setdefault("model", model)
        # Workspace and copy preferences belong to Nexus, not to model routing.
        layout = opts.pop("layout", None)
        destination = opts.pop("destination", None)
        self.plan_and_run(text, opts, layout=layout, destination=destination)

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
            self.reload_list()
            self.composer.editor.setFocus()

        self.bus.submit(self.session.finish_paused, finished)

    def retry(self):
        if self.can_navigate() and self.session.pending and not self.login_procs:
            self.plan_and_run(self.session.pending[0].request, self.session.last_options.copy(), True)

    def plan_and_run(self, text, options, retry=False, *, layout=None, destination=None):
        plan_options = options
        if options.get("effort") and not options.get("provider"):
            # Only the current plan sees the live service set. Never store it
            # in a journal or reuse it after a model or account change.
            eligible = effort_routes(self.cfg, self.catalogs).get(options["effort"], ())
            plan_options = dict(options, effort_providers=eligible)
        self.tell()
        self.ignore_plan = False
        self.set_state("planning", ui("작업 준비 중"))
        first = self.session.pending[1] if retry else 0
        unknown = retry and self.session.journal.state == "uncertain"
        if not retry:
            draft = self.composer.editor.toPlainText()
            self.bottom()
            sent = self.append_message({"text": text}, True)
            self.composer.editor.clear()

        def abort(error=""):
            if not retry:
                self.undo_submission(sent, draft)
            self.set_state("idle")
            if error and not self.ignore_plan:
                self.tell(error)
            self.composer.editor.setFocus()

        def prepare():
            if not retry:
                return self.session.prepare(text, plan_options)
            original = copy.deepcopy(self.session.pending[0])
            if any(s.addition for s in original.stages):
                return original
            try:
                plan = self.session.prepare(text, plan_options)
            except planner.PlanError:
                return original
            if [(s.role, s.web, s.write) for s in original.stages] == [
                    (s.role, s.web, s.write) for s in plan.stages]:
                plan.stages[:first] = original.stages[:first]
                return plan
            original.notes.append("단계 구성이 달라져 원래 작업 순서를 유지합니다.")
            return original

        def ready(plan, error):
            if error or self.ignore_plan or self.closing:
                abort(error)
                return
            mode = exports.mode_for(self)
            if mode == "read" and plan.writes:
                abort(ui("읽기 전용입니다. 파일을 변경하려면 입력창 아래에서 권한을 바꿔 주세요."))
                return
            if unknown:
                self.present(RetryPrompt(self, plan.stages[first]),
                             lambda approved: start(plan, mode, approved))
            else:
                start(plan, mode, True)

        def start(plan, mode, approved):
            if not approved or self.closing or self.ignore_plan:
                abort()
                return
            try:
                target = self.session.run_locations(plan, layout, destination, retry=retry)
            except (ConfigError, OSError) as exc:
                abort(ui_error(exc))
                return
            self.session.manual_stop = False
            self.session.cancel.clear()
            self.received.clear()
            self.followups.clear()
            self.activity.reset()
            for note in plan.notes:
                self.activity.logs.appendPlainText(notice(redact(note)))
            self.bottom()
            if not retry:
                self.session.chat_model = list(self.composer.provider.choice())
                self.session.chat_effort = self.composer.effort.currentData()
                self.clear_task(keep_model=True)
            else:
                self.append_message({"role": ui("이어서 실행"), "text": ui("{step}단계부터 다시 시작합니다.", step=first + 1)})
            self.stopped_reason = ""
            self.accept = False
            self.set_state("running", ui("작업 시작 중"))
            if preferences(self.cfg)["show_activity"] and self.width() >= 1030:
                self.panel(True)
            self.composer.editor.setFocus()
            self.bus.submit(lambda: self.session.execute_gui(
                plan, options, retry, confirmed=unknown, approved_mode=mode, **target), self.finished)

        self.bus.submit(prepare, ready)

    def add(self, text):
        folder, sid = self.session.cwd, self.active_id
        self.adding = True
        self.refresh_controls()

        def added(result, error):
            self.adding = False
            if error:
                self.tell(error)
            else:
                queued_sid, number, role = result
                if self.composer.editor.toPlainText().strip() == text:
                    self.composer.editor.clear()
                if queued_sid == self.active_id:
                    self.followup(number, text)
                self.activity.logs.appendPlainText(ui("추가 요청 {number} · {role} 대기열에 저장", number=number, role=ui(role)))
            self.refresh_controls()
            self.composer.editor.setFocus()
            if self.closing and self.state == "idle":
                self.close()

        self.bus.submit(lambda: Journal(self.store.path, folder).enqueue(text, sid), added, info=True)

    def stop(self):
        if self.state == "planning":
            self.ignore_plan = True
        elif self.state == "running":
            self.session.manual_stop = not self.closing
            self.session.cancel.set()
        else:
            return
        self.set_state("stopping", ui("작업 중단 및 기록 저장 중"))
        self.clear_permissions()
        if self.prompt is not None:
            self.prompt.reject()

    def set_state(self, state, description=""):
        self.state = state
        if state == "idle":
            self.update_project()
            self.clock.stop()
            self.elapsed.clear()
            if self.session.pending:
                plan, first, _ = self.session.pending
                note = ui("결과 확인 필요") if self.session.journal.state == "uncertain" else ui("중단됨")
                description = ui("{note}   ·   {step}단계 {role}", note=note, step=first + 1, role=ui(plan.stages[first].role))
            if self.closing and not self.adding:
                QTimer.singleShot(0, self.close)
        elif state != "stopping":
            self.launch_time = time.monotonic()
            self.tick()
            self.clock.start()
        bind(self.phase, "text", description)
        bind(self.phase, "toolTip", description)
        self.refresh_controls()

    def tick(self):
        seconds = int(time.monotonic() - self.launch_time)
        self.elapsed.setText(f"{seconds // 60:02}:{seconds % 60:02}")


    @Slot(str, object)
    def handle(self, event, data):
        if event=="permission":
            self.request_permission(data)
            return
        if self.bus.closed:
            return
        pane = self.activity
        if event == "checkpoint":
            self.active_id = data["sid"]
            self.accept = bool(data["route"]) and self.state == "running"
            self.refresh_controls()
        elif event == "stage":
            self.settle_updates()
            step = data["stage"]
            total = data["total"]
            n = data["index"]
            title = f"{n+1}/{total}   {LABELS[step.provider]}  ·  {ui(step.role)}"
            pane.phase.setText(title)
            if self.state == "running":
                self.phase.setText(title)
                self.phase.setToolTip(title)
            pane.bar.setRange(0, total)
            pane.bar.setValue(n)
            pane.step(step)
        elif event == "activity":
            self.show_live_activity(data["provider"], data["action"])
        elif event == "message":
            text = data["text"]
            if self.state == "running" and text not in self.stage_updates:
                self.stage_updates[text] = self.show_update(data["provider"], text)
        elif event == "result":
            self.accept = False
            self.refresh_controls()
            answer = data["answer"]
            self.settle_updates(data.get("updates", ()))
            ok = answer["ok"]
            pane.finish_step(ui("{seconds:.1f}초", seconds=answer["elapsed"]) if ok else ui("중단"), "ok" if ok else "warning")
            if answer["text"] or answer["denials"]:
                self.append_message(answer)
            if answer["files"]:
                pane.logs.appendPlainText(ui("변경 파일\n") + "\n".join(redact(f) for f in answer["files"][:40]))
            pane.count(answer)
            self.usage.record(answer, data["result"].limits)
            self.usage.sync()
            if ok:
                pane.bar.setValue(data["index"]+1)
        elif event == "skip":
            pane.step(data["stage"], ui("생략"))
            pane.finish_step(ui("생략"), "muted")
            pane.bar.setValue(data["index"]+1)
        elif event in ("accepted", "redirect"):
            if event == "redirect":
                pane.finish_step(ui("재검토 예정"), "warning")
                pane.logs.appendPlainText(ui("작성자가 추가 요청을 반영한 뒤 다시 검토합니다."))
            for number, msg in zip(data["numbers"], data["messages"]):
                self.followup(number, msg, received=True)
            pane.logs.appendPlainText(count_ui(len(data["messages"]), "추가 요청 1건 반영 시작", "추가 요청 {num}건 반영 시작"))
        elif event == "progress":
            pane.logs.appendPlainText(notice(redact(data["text"])))
        elif event == "warning":
            self.tell(notice(data["text"]))
        elif event == "ended" and data["sid"] == self.active_id:
            self.stopped_marker()
        elif event == "stopped":
            reason = notice(redact(data["reason"]))
            if data["uncertain"]:
                reason += ui("\n완료 여부가 불확실합니다. 변경된 파일을 확인하고 이어서 실행하세요.")
            self.stopped_reason = reason
            self.tell(reason)
            pane.logs.appendPlainText(reason)

    def request_permission(self, ticket):
        if (self.closing or self.bus.closed or self.state != "running" or self.session.cancel.is_set()
                or self.prompt is not None or ticket.event.is_set()):
            if not ticket.event.is_set():
                ticket.finish(False)
            return
        prior = self.phase.text()
        t = strings(self.cfg)
        client = LABELS[ticket.request.provider]
        key = ticket.repeat_key
        if key and key in self.permission_grants:
            ticket.finish(True)
            self.activity.logs.appendPlainText(client + " · " + t("auto"))
            return
        try:
            card = ToolPrompt(self, ticket.request, can_repeat=bool(key))
            self.phase.setText(t("pending"))
            self.phase.setToolTip(self.phase.text())

            def answer(approved):
                granted = (approved and self.state == "running" and not self.session.cancel.is_set()
                           and not self.closing and not self.bus.closed)
                remember = key if granted and card.remember else None
                outcome = "cancelled" if self.state != "running" else "denied"
                if granted:
                    outcome = "remembered" if remember else "acceptedTurn" if ticket.request.for_turn else "accepted"
                ticket.finish(granted)
                if not self.closing and outcome != "cancelled":
                    self.decision_receipt(client, ticket.request.categories, outcome, remember)
                self.activity.logs.appendPlainText(client + " · " + t(outcome))
                if self.state == "running":
                    self.phase.setText(prior)
                    self.phase.setToolTip(prior)

            self.present(card, answer)
        except Exception:
            ticket.finish(False)
            self.tell(t("declineError"))

    def finished(self, code, error):
        if self.prompt is not None:
            self.prompt.reject()
        self.accept = False
        self.settle_updates()
        for number, item in self.followups.items():
            item.set_delivery("" if number in self.received else ui("전송 중지됨"))
        self.followups.clear()
        seconds = time.monotonic()-self.launch_time
        pane = self.activity
        if not error and code == app.CANCELLED and not self.session.pending:
            desc = ui("응답 중지됨")
            pane.finish_step(desc, "muted")
        elif error or code not in (app.OK, app.UNRESOLVED):
            desc = ui("작업 중단")
            pane.finish_step(ui("중단"), "warning")
            if not self.stopped_reason:
                self.tell(error or ui("실행할 수 없습니다. 같은 폴더에서 다른 작업이 진행 중인지 확인해 주세요."))
        elif code == app.UNRESOLVED:
            desc = ui("검토 미통과")
            self.tell(ui("최종 검토를 통과하지 못했습니다. 남은 문제를 확인하세요."))
        elif any(a.get("denials") for a in pane.answers):
            desc = ui("일부 실행 제한")
            self.tell(ui("일부 도구가 제한됐습니다. 답변에서 미확인 항목을 확인하세요."))
        else:
            desc = ui("작업 완료")
        if code in (app.OK, app.UNRESOLVED):
            pane.bar.setValue(pane.bar.maximum())
        summary = ui("{desc}   ·   {seconds:.1f}초", desc=desc, seconds=seconds)
        bind(pane.phase, "text", summary)
        pane.logs.appendPlainText(summary)
        self.set_state("idle")
        self.reload_list()
        self.composer.editor.setFocus()
        if (not error and not self.session.cancel.is_set() and code in (app.OK,app.UNRESOLVED) and self.session.export_to
                and self.active_id and not self.closing):
            self.start_export(self.active_id,self.session.export_to,list(self.session.export_files),
                              auto=code==app.OK and not self.session.confirm_export
                              and not any(a.get("denials") for a in pane.answers))

    def closeEvent(self, event):
        if self.state != "idle" or self.adding:
            event.ignore()
            if not self.closing and self.state == "running":
                answer = QMessageBox.question(self, ui("작업 중단"), ui("진행 중인 작업을 중단하고 Nexus를 닫을까요?\n"
                                              "완료된 단계는 유지됩니다. 실행 중인 단계는 결과 확인이 필요할 수 있습니다."),
                                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                              QMessageBox.StandardButton.No)
                if answer != QMessageBox.StandardButton.Yes:
                    return
            self.closing = True
            self.stop()
            if self.prompt is not None:
                self.prompt.reject()
            if self.state == "idle" and not self.adding:
                QTimer.singleShot(0, self.close)
            return
        self.closing = True
        self.catalog_clock.stop()
        self.usage.clock.stop()
        self.usage.close()
        self.login_clock.stop()
        self.clock.stop()
        QApplication.instance().styleHints().colorSchemeChanged.disconnect(self.theme_change)
        self.bus.shutdown(self.session.close)
        event.accept()
