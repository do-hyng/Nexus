"""Pictures the user put into a message.

Records and prompts carry one text form: the words as the user sees them, ``[Image #1]``, with the file behind them. Whoever gets the
message itself receives the picture beside the words, labelled the way Codex labels its own attachments. In the record of earlier turns
it is only named, so an AI that needs it again can open the file.
"""
from __future__ import annotations

import base64
from pathlib import Path
import re

MARK = re.compile(r"\[Image #(\d+)\]\(<([^<>\n]+)>\)")
SUFFIXES = frozenset((".png", ".jpg", ".jpeg", ".gif", ".webp"))


def mark(number, path):
    return f"[Image #{number}](<{Path(path).as_posix()}>)"  # a slash stays one character in every format


def shown(text):
    """The same words on the screen."""
    return MARK.sub(r"[Image #\1]", text)


def named(value):
    """The same in a record: the AI learns which file it was, without getting the picture once more."""
    if isinstance(value, str):
        return MARK.sub(r"[Image #\1: \2]", value)
    if isinstance(value, dict):
        return {key: named(item) for key, item in value.items()}
    return [named(item) for item in value] if isinstance(value, list) else value


def kind(path):
    """What the file really holds. A wrong suffix would make the service refuse the whole conversation."""
    try:
        with open(path, "rb") as source:
            start = source.read(12)
    except OSError:
        return None
    if start.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if start.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if start.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "image/webp" if start[:4] == b"RIFF" and start[8:] == b"WEBP" else None


def split(text):
    """The words with the pictures numbered as they are attached, and their files. One that can't be read is only named."""
    files = []

    def number(found):
        path = found[2]
        if path not in files:
            if not kind(path):
                return named(found[0])
            files.append(path)
        return f"[Image #{files.index(path) + 1}]"

    return MARK.sub(number, text), files


def blocks(text, picture):
    """Content blocks with the pictures first. ``picture``: how this client takes the data of one."""
    words, files = split(text)
    out = []
    for number, path in enumerate(files, 1):
        data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        out += [{"type": "text", "text": f'<image name=[Image #{number}] path="{path}">'}, picture(kind(path), data),
                {"type": "text", "text": "</image>"}]
    return [*out, {"type": "text", "text": words}]
