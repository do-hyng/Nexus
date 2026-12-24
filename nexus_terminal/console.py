"""Live input for a real console and explicit /add lines in an interactive script."""
from __future__ import annotations

import contextlib
import io
import os
import queue
import sys
import threading

from .process import WINDOWS


class _Lines:
    """Use a single pipe reader. Never race input() or take the next approval."""
    def __init__(self, stream):
        self.source = stream
        self.pending = queue.Queue()
        self.next_line = None
        threading.Thread(target=self._read, args=(stream.fileno(),), daemon=True).start()

    def _read(self, fd):
        buf = b""
        try:
            while part := os.read(fd, 4096):
                lines = (buf + part).split(b"\n")
                buf = lines.pop()
                for line in lines:
                    self.pending.put(line.rstrip(b"\r").decode("utf-8", "replace") + "\n")
        except OSError:
            pass
        finally:
            if buf:
                self.pending.put(buf.decode("utf-8", "replace") + "\n")
            self.pending.put("")

    def __getattr__(self, name):
        return getattr(self.source, name)

    def readline(self, *args):
        if self.next_line is None:
            self.next_line = self.pending.get()
        line = self.next_line
        if line:
            self.next_line = None
        return line

    def poll(self):
        if self.next_line is None:
            try:
                self.next_line = self.pending.get_nowait()
            except queue.Empty:
                return None
        if self.next_line.strip().partition(" ")[0].lower() in ("/추가", "/add", "/취소", "/cancel"):
            return self.readline()
        return None


@contextlib.contextmanager
def interactive_input():
    source = sys.stdin
    if isinstance(source, io.TextIOWrapper) and not source.isatty():
        with contextlib.suppress(OSError, ValueError):
            sys.stdin = _Lines(source)
    try:
        yield
    finally:
        sys.stdin = source


class LiveInput:
    def __init__(self):
        self.partial = ""

    def _poll(self):
        if isinstance(sys.stdin, _Lines):
            return sys.stdin.poll()
        if not sys.stdin.isatty():
            return None
        if not WINDOWS:
            import select
            if select.select([sys.stdin], [], [], 0)[0]:
                return sys.stdin.readline() or None
            return None
        import msvcrt
        while msvcrt.kbhit():
            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):  # arrows and function keys
                msvcrt.getwch()
            elif ch == "\x03":
                raise KeyboardInterrupt
            elif ch in ("\n", "\r"):
                line, self.partial = self.partial, ""
                print(flush=True)
                return line
            elif ch == "\b" and self.partial:
                import unicodedata
                n = 2 if unicodedata.east_asian_width(self.partial[-1]) in ("W", "F") else 1
                self.partial = self.partial[:-1]
                print("\b \b" * n, end="", flush=True)
            elif ch.isprintable() or 0xD800 <= ord(ch) <= 0xDFFF:
                if not self.partial:
                    print("\n추가> ", end="", flush=True)
                self.partial += ch
                print(ch, end="", flush=True)
        return None

    def read(self, warn):
        for _ in range(24):
            text = self._poll()
            if text is None:
                break
            text = text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").strip()
            if not text:
                continue
            command, _, rest = text.partition(" ")
            if command.lower() in ("/취소", "/cancel"):
                raise KeyboardInterrupt
            if command.lower() in ("/추가", "/add"):
                text = rest.strip()
            elif text.startswith("/"):
                warn("실행 중에는 /추가 또는 /취소만 가능합니다. 해당 명령은 보내지 않았습니다.")
                continue
            if text:
                yield text
            else:
                warn("추가할 내용을 함께 입력하세요.")
