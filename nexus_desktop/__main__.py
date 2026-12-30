"""Start Nexus from source or the Windows launcher."""
from __future__ import annotations

import argparse
import os
import sys
import threading

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QApplication, QMessageBox

from nexus_desktop.locales.interface import activate, ui
from nexus_desktop import __version__
from nexus_desktop.engine import preferences, save_folder, starting_folder, ui_error
from nexus_desktop.single import SHOWN, SILENT, OneWindow
from nexus_desktop.visuals import apply_style, brand_icon
from nexus_desktop.welcome import Welcome
from nexus_desktop.window import CLOSE_TIME, SAVE_TIME, Window
from nexus_terminal import process
from nexus_terminal.config import ConfigError, ConfigStore


def choose_project(store, ask, explicit=None):
    """An explicit project lasts for one launch. Never silently use an entire home directory.

    ``ask(settings, missing)`` lets the user choose. ``missing`` is a remembered folder that is gone.
    """
    data = store.load()
    if explicit is not None:
        return starting_folder(data, explicit)
    missing = ""
    pref = preferences(data)
    if pref["remember_folder"] or pref["folder_chosen"]:
        try:
            return starting_folder(data)
        except ConfigError:
            missing = pref["folder"]
    chosen = ask(data, missing)
    if not chosen:
        return None
    project = starting_folder(data, chosen)
    if pref["remember_folder"] and not store.warnings:
        store.update(lambda cfg: save_folder(cfg, project))
    return project


def run_window(qt, window):
    """Keep the event loop alive behind the closed window while the chats finish stopping."""
    def bound_exit():
        # Python joins executor threads even after shutdown(wait=False). Bound the clients
        # separately so waiting for disk cannot leave their commands running.
        process.clients.close()
        for delay, action in ((CLOSE_TIME, process.clients.kill), (SAVE_TIME + .2, lambda: os._exit(0))):
            timer = threading.Timer(delay, action)
            timer.daemon = True
            timer.start()

    def end_session(manager):
        if not window.close():
            manager.cancel()
        elif not window.bus.closed:
            # Windows may end the process as soon as commitDataRequest returns.
            loop = QEventLoop()
            window.closed.connect(loop.quit)
            loop.exec()

    qt.setQuitOnLastWindowClosed(False)
    qt.commitDataRequest.connect(end_session)
    window.stopping.connect(bound_exit)
    window.closed.connect(qt.quit)
    try:
        return qt.exec()
    finally:
        window.stopping.disconnect(bound_exit)


def main(argv=None):
    arg = argparse.ArgumentParser(description="Nexus")
    arg.add_argument("--config", help=ui("대체 설정 파일"))
    arg.add_argument("--project", help=ui("시작할 작업 폴더"))
    args = arg.parse_args(argv)
    if os.name == "nt":
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Nexus.Desktop")
    qt = QApplication([sys.argv[0]])
    qt.setApplicationName("Nexus")
    qt.setApplicationDisplayName("Nexus")
    qt.setApplicationVersion(__version__)
    qt.setWindowIcon(brand_icon())
    if getattr(sys, "frozen", False) and os.name == "nt":
        # External CLIs must resolve their own runtime dependencies.
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    welcome = window = None

    def come_forward():
        """Nexus was started again. False while there is nothing to show, or not any more."""
        main, dialog = window or welcome, QApplication.activeModalWidget()
        if window and window.closing:
            return False
        for shown in filter(None, (main, dialog)):
            shown.setWindowState(shown.windowState() & ~Qt.WindowState.WindowMinimized | Qt.WindowState.WindowActive)
            shown.show()
            shown.raise_()
            shown.activateWindow()
        return bool(main or dialog)

    def ask(data, missing):
        nonlocal welcome
        welcome = Welcome(data, missing)
        return welcome.choose()

    try:
        store = ConfigStore(args.config)
        opts = preferences(store.load())
        activate(opts["language"])
        apply_style(qt, opts["theme"])
        only = OneWindow(store.path)
        other = only.enter()
        if other == SHOWN:
            return 0
        if other == SILENT:
            QMessageBox.warning(None, "Nexus", ui("Nexus가 이미 실행 중이지만 응답하지 않습니다. 잠시 뒤 다시 여세요. "
                                                  "계속되면 작업 관리자에서 Nexus를 종료한 뒤 다시 여세요."))
            return 1
        only.listen(come_forward)
        project = choose_project(store, ask, args.project)
        if project is None:
            return 0
        window = Window(args.config, project)
    except Exception as exc:
        QMessageBox.critical(None, ui("Nexus 시작 오류"), ui_error(exc))
        return 1
    if welcome:
        window.setGeometry(welcome.geometry())
        if welcome.isMaximized():
            window.setWindowState(Qt.WindowState.WindowMaximized)
    window.show()
    if welcome:
        welcome.close()
    return run_window(qt, window)


if __name__ == "__main__":
    raise SystemExit(main())
