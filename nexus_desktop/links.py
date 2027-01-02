"""Links in answers: which words are one, where a file link points and what may be done with the file."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

from PySide6.QtCore import QUrl

from nexus_terminal import images

# Markdown leaves out addresses without a dot, such as http://localhost:3000, and those set as code.
# Hangul can start a path or query part. After a host or page name it often belongs to the sentence.
ADDRESS = re.compile(r"https?://(?:(?<=[가-힣])\d+[가-힣]|[^\s<>()\[\]\"'`|가-힣]|(?<=[/=?&#_+~가-힣-])[가-힣])+", re.I)
_PLACE = re.compile(r"(#[^\\/]*|:\d+(:\d+)?(-\d+)?)$")  # app.py#L12, app.py:12


# A path the user typed or dropped. One with a space stands in quotation marks.
PATH = re.compile(r'"[A-Za-z]:[\\/][^"\n]+"|(?<![\w/\\])[A-Za-z]:[\\/][^\s"<>|*?]+')


# Only these are offered to open. Everything else, such as programs and scripts, is just shown in its folder.
READABLE = frozenset("""
    .pdf .txt .md .log .csv .tsv .json .xml .yaml .yml .toml .css .html .htm
    .png .jpg .jpeg .gif .webp .bmp .svg .mp3 .wav .m4a .mp4 .mov .mkv .webm
    .docx .xlsx .pptx .hwp .hwpx .odt .ods .odp .zip""".split())
_AFTER = re.compile(r"(?:[.,;:!?*_]|(?<!/)~)+$")  # what follows an address in a sentence. A page may be named ~
HERE = ("localhost", "127.0.0.1", "::1")


def trimmed(address):
    return _AFTER.sub("", address)


def width(text):
    """Qt counts a character such as an emoji as two."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def addresses(text):
    """Every web address in a line, without the punctuation after it, and where Qt finds it."""
    for found in ADDRESS.finditer(text):
        address = trimmed(found.group())
        if len(address) > len("https://"):
            start = width(text[:found.start()])
            yield start, start + width(address), address


def files(text):
    """Every picture and path in the user's own words as they are shown: where Qt finds it, and the address of the file."""
    at, out = 0, []
    for found in images.MARK.finditer(text):
        before, name = text[at:found.start()], images.shown(found[0])
        out.append((before, None))
        out.append((name, found[2]))
        at = found.end()
    out.append((text[at:], None))
    start = 0
    for words, path in out:
        if path:
            yield start, width(words), QUrl.fromLocalFile(path).toString(QUrl.ComponentFormattingOption.FullyEncoded)
        else:
            for found in PATH.finditer(words):
                yield (start + width(words[:found.start()]), width(found[0]),
                       QUrl.fromLocalFile(found[0].strip('"')).toString(QUrl.ComponentFormattingOption.FullyEncoded))
        start += width(words)


def _fixed(path):
    """Looking at a network path would already contact that computer."""
    if not re.match(r"[A-Za-z]:[\\/]", path):
        return False
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(path[:2] + "\\") == 3


def is_web(href):
    return bool(re.match(r"https?://", href, re.I))


def place_removed(href):
    """Qt drops an address like ``my%20app.py:12`` because it reads the colon as a scheme."""
    return href if is_web(href) else _PLACE.sub("", href)


def can_open(path):
    return path.suffix.lower() in READABLE and path.is_file() and not path.is_symlink()


def local_file(href, folders):
    """The existing file or folder on this PC that a link names, or None."""
    text = unquote(href)
    text = re.sub(r"^file:(///|/(?=[A-Za-z]:))?", "", text, flags=re.I)
    text = re.sub(r"^/(?=[A-Za-z]:)", "", text)
    if not text or "\0" in text:
        return None
    for name in dict.fromkeys((text, _PLACE.sub("", text))):
        for folder in dict.fromkeys(folders):
            path = os.path.normpath(os.path.join(folder, name))
            if name and _fixed(path) and os.path.lexists(path):
                return Path(path)
    return None


def reveal(path):
    """Select the file in Explorer. The file itself is not opened, since an answer chose it."""
    explorer = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "explorer.exe")
    subprocess.Popen(f'"{explorer}" /select,"{path}"')
