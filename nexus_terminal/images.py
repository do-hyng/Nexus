"""Pictures the user put into a message.

Records and prompts carry one text form: the words as the user sees them, ``[Image #1]``, with the file behind them and a seal.
Only the input seals a picture, when the user drops or pastes one. The same characters from anybody else stay text, and no file
is opened for them. No AI gets to see a seal. Whoever gets the message itself receives the picture beside the words, labelled the
way Codex labels its own attachments. In the record of earlier turns it is only named, so an AI that needs it again can open the
file.
"""
from __future__ import annotations

import base64
from functools import lru_cache
import hmac
import os
from pathlib import Path
import re

from .config import base_dir, file_lock

MARK = re.compile(r"\[Image #(\d+)\]\(<([^<>\n]+)> '([0-9a-f]{32})'\)")
SUFFIXES = frozenset((".png", ".jpg", ".jpeg", ".gif", ".webp"))
_temporary = {}  # seals made while the user's key was unavailable still work for this run


def _read_key(path, timeout):
    with file_lock(path, timeout) as store:
        store.seek(0)
        key = store.read()
        if len(key) != 32:
            store.seek(0)
            store.truncate()
            store.write(key := os.urandom(32))
            store.flush()
        return key


@lru_cache
def _key(path):
    """Retry a transient error once. Cache only a key that was read or saved successfully."""
    try:
        return _read_key(path, 0)
    except OSError:
        return _read_key(path, 0 if path in _temporary else 2)


def _keys():
    """Make new seals with the durable key again as soon as it is available."""
    path = base_dir() / "pictures.key"
    try:
        yield _key(path)
    except OSError:
        _temporary.setdefault(path, os.urandom(32))
    if path in _temporary:
        yield _temporary[path]


def _seal(path, key):
    return hmac.new(key, path.encode("utf-8", "surrogatepass"), "sha256").hexdigest()[:32]


def mark(number, path):
    """A picture as plain words, for other programs. Here this is only text."""
    return f"[Image #{number}](<{Path(path).as_posix()}>)"  # a slash stays one character in every format


def sealed(number, path):
    """A picture the user has just dropped or pasted."""
    return f"{mark(number, path)[:-1]} '{_seal(Path(path).as_posix(), next(_keys()))}')"


def marks(text):
    """Where the pictures stand that the user put into this text."""
    found = list(MARK.finditer(text))
    keys = tuple(_keys()) if found else ()
    return [item for item in found if any(hmac.compare_digest(item[3], _seal(item[2], key)) for key in keys)]


def pictures(text):
    """(number, file) of each of them."""
    return [(int(found[1]), found[2]) for found in marks(text)]


def _replaced(text, words, matches=None):
    out, at = [], 0
    for found in marks(text) if matches is None else matches:
        out += (text[at:found.start()], words(int(found[1]), found[2]))
        at = found.end()
    return "".join((*out, text[at:]))


def shown(text):
    """The same words on the screen."""
    return _replaced(text, lambda number, path: f"[Image #{number}]")


def plain(text):
    """The same words for another program."""
    return _replaced(text, mark)


def named(value):
    """The same in a record: the AI learns which file it was, without getting the picture once more."""
    if isinstance(value, str):
        return _replaced(value, lambda number, path: f"[Image #{number}: {path}]")
    if isinstance(value, dict):
        return {key: named(item) for key, item in value.items()}
    return [named(item) for item in value] if isinstance(value, list) else value


def numbered(found, *, compact=True):
    """{file: number}, counting from 1. ``found``: (number, file) in the order they stand.

    A file has one number. The editor closes gaps, but an addition delivered alone can keep the number the user saw."""
    given = {}
    for number, path in found:
        if path not in given:
            given[path] = number if number not in given.values() else max(given.values()) + 1
    return {path: number if compact else given[path] for number, path in enumerate(sorted(given, key=given.get), 1)}


def apart(texts):
    """Messages that go out as one. Their pictures count on from one to the next."""
    parts = [(text, marks(text)) for text in texts]
    order = numbered((int(item[1]), item[2]) for _, matches in parts for item in matches)
    return tuple(_replaced(text, lambda _, path: sealed(order[path], path), matches) for text, matches in parts)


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


def split(text, *, counted=False):
    """The words as they go out, and {number: file} of the pictures beside them. One that can't be read is only named.

    ``counted``: this client numbers what it gets by itself, from 1 on, so a missing file moves its count. The user wrote about
    the numbers on the screen. A batch or retry can bring together messages that each started at 1. Keep the number the
    user saw at each occurrence, and add the attachment number where it differs."""
    matches = marks(text)
    order = numbered(((int(item[1]), item[2]) for item in matches), compact=False)
    sent = {path: number for path, number in order.items() if kind(path)}
    given = {path: number for number, path in enumerate(sent, 1)} if counted else sent

    def words(number, path):
        name = f"Image #{number}"
        if path not in sent:
            return f"[{name}, not attached: {path}]" if number in given.values() else f"[{name}: {path}]"
        return f"[{name}]" if given[path] == number else f"[{name}, attached as [Image #{given[path]}]]"

    return _replaced(text, words, matches), {number: path for path, number in given.items()}


def blocks(text, picture):
    """Content blocks with the pictures first. ``picture``: how this client takes the data of one."""
    words, files = split(text)
    out = []
    for number, path in files.items():
        data = base64.b64encode(Path(path).read_bytes()).decode("ascii")
        out += [{"type": "text", "text": f'<image name=[Image #{number}] path="{path}">'}, picture(kind(path), data),
                {"type": "text", "text": "</image>"}]
    return [*out, {"type": "text", "text": words}]
