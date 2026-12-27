"""One Nexus window per settings file. Starting it again brings the open window forward.

Windows ends these objects together with the process, so a crash never leaves a stale lock. This is only for the
window: the engine locks single chats and folders, so that other front ends can run next to it.
"""
from __future__ import annotations

import os
import time

from PySide6.QtCore import QTimer

from nexus_terminal.sessions import digest, path_key

FIRST, SHOWN, SILENT = "first", "shown", "silent"
WAIT = 20.0  # seconds for a window that is starting, closing or busy
AGAIN = 500  # ms until the open window is asked once more
LOOK = 200  # ms between two looks of the open window
_GONE = 0x80  # the previous owner ended without letting go
_ANY_PROCESS = 0xFFFFFFFF


class OneWindow:
    def __init__(self, config):
        self.name = "Local\\Nexus-" + digest(path_key(config))[:32]
        self.clock = None
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes as w
            self.api = api = ctypes.WinDLL("kernel32")
            api.CreateMutexW.argtypes, api.CreateMutexW.restype = [w.LPVOID, w.BOOL, w.LPCWSTR], w.HANDLE
            api.CreateEventW.argtypes, api.CreateEventW.restype = [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR], w.HANDLE
            api.WaitForMultipleObjects.argtypes = [w.DWORD, ctypes.POINTER(w.HANDLE), w.BOOL, w.DWORD]
            api.WaitForMultipleObjects.restype = w.DWORD
            for call in (api.SetEvent, api.ResetEvent):
                call.argtypes = [w.HANDLE]
            self.owner = api.CreateMutexW(None, False, self.name)
            self.wake = api.CreateEventW(None, False, False, self.name + "-show")
            self.shown = api.CreateEventW(None, False, False, self.name + "-shown")
            self.handles, self.asked = (w.HANDLE * 2)(self.owner, self.shown), (w.HANDLE * 1)(self.wake)

    def enter(self, wait=WAIT):
        """FIRST: go on and open the window. SHOWN: the open one came forward. SILENT: it did not answer."""
        if os.name != "nt" or not (self.owner and self.wake and self.shown):
            return FIRST  # the locks on chats and folders still protect the data
        if self._wait(self.handles, 1, 0) == 0:
            return self._first()
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(ctypes.c_uint32(_ANY_PROCESS))
        self.api.ResetEvent(self.shown)
        end = time.monotonic() + wait
        while time.monotonic() < end:
            self.api.SetEvent(self.wake)
            done = self._wait(self.handles, 2, AGAIN)
            if done == 0:  # the other one has closed meanwhile
                return self._first()
            if done == 1:
                return SHOWN
        return SILENT

    def _wait(self, handles, count, ms):
        """The number of the object that is ready, or None. The first one counts more."""
        done = self.api.WaitForMultipleObjects(count, handles, False, ms)
        done -= _GONE if _GONE <= done < _GONE + count else 0
        return done if 0 <= done < count else None

    def _first(self):
        self.api.ResetEvent(self.wake)
        return FIRST

    def listen(self, show):
        """``show`` returns whether a window came forward. Until it does, the other side asks again."""
        if os.name != "nt" or not self.wake:
            return
        # QWinEventNotifier would need no clock, but deleting it blocked the end of the program (PySide 6.11.3).
        self.clock = QTimer()
        self.clock.timeout.connect(lambda: self._wait(self.asked, 1, 0) == 0 and show() and self.api.SetEvent(self.shown))
        self.clock.start(LOOK)
