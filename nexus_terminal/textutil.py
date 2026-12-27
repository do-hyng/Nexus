"""Text safety helpers shared by every module."""
from __future__ import annotations

import re

_ANSI = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)?|[P^_X][^\x1b]*(?:\x1b\\)?|\[[0-?]*[ -/]*[@-~]|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SECRET = re.compile(
    r"\b(?:sk-[\w-]{8,}|ya29\.[\w.-]+|AIza[\w-]{20,}|eyJ[\w-]{10,}\.[\w.-]+)|(?<=[Bb]earer )[\w.~+/=-]{8,}")
_UUID = re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I)


def clean(text: str) -> str:
    """Drop terminal control sequences so model or CLI output cannot drive the console."""
    return _CONTROL.sub("", _ANSI.sub("", text.replace("\r\n", "\n")))


def redact(text: str) -> str:
    """Diagnostics only: hide account details and anything token shaped."""
    return _UUID.sub("<id>", _SECRET.sub("<secret>", _EMAIL.sub("<account>", clean(text))))


def one_line(text: str, limit: int = 160) -> str:
    text = " ".join(clean(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def fair_limit(texts, total: int) -> int:
    """The most each text may keep so that all of them fit. Short ones leave their room to the long ones."""
    left = total
    sizes = sorted(map(len, texts))
    for done, size in enumerate(sizes):
        if size * (len(sizes) - done) > left:
            return left // (len(sizes) - done)
        left -= size
    return total


def clip_middle(text: str, limit: int) -> str:
    """Bound text, keep both ends, and say how much was left out."""
    if len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    return f"{text[:head]}\n…[{len(text) - limit} characters left out]…\n{text[-tail:]}"


def cut(texts, total):
    """Shorten texts so that they share the room. A short one keeps all of its words."""
    texts = list(texts)
    each = max(80, fair_limit(texts, total))
    return [clip_middle(text, each) for text in texts]
