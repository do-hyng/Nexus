"""Display copy for Nexus. Only translate explicit UI strings, never user or provider text."""
from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QLibraryInfo, QTranslator
from PySide6.QtWidgets import QWidget

from . import CATALOGS, DEFAULT, resolve
from .interface_en import TEXT

_LANGUAGE = DEFAULT
# Saved chats keep the label a step had when it ran. Each shows under its present name.
RENAMED = {"회의 · 독립 의견": "Assemble · 독립 의견", "회의 · 상호 검토": "Assemble · 상호 검토",
           "회의 · 재답변": "Assemble · 재답변", "회의 · 결과 검증": "Assemble · 결과 검증"}


def language():
    return _LANGUAGE


def activate(preference):
    """One application language per process. Qt also supplies built-in dialog buttons."""
    global _LANGUAGE
    _LANGUAGE = resolve(preference).CODE
    app = QCoreApplication.instance()
    if not app or getattr(app, "_nexus_language", None) == _LANGUAGE:
        return
    previous = getattr(app, "_nexus_translation", None)
    if previous is not None:
        app.removeTranslator(previous)
        previous.deleteLater()
        app._nexus_translation = None
    app._nexus_language = _LANGUAGE
    if _LANGUAGE == "ko":
        translator = QTranslator(app)
        if translator.load("qtbase_ko", QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(translator)
            app._nexus_translation = translator
        else:
            translator.deleteLater()


class Copy(str):
    """Remember the source only for UI controls that can remain open across a language change."""

    def __new__(cls, source, fields):
        if isinstance(source, tuple):
            template = CATALOGS[_LANGUAGE].TEXT[source[0]]
        else:
            source = RENAMED.get(source, source)
            template = TEXT.get(source, source) if _LANGUAGE == "en" else source
        value = template.format(**fields) if fields else template
        result = super().__new__(cls, value)
        result.source = source
        result.fields = fields
        return result

    def translated(self):
        return Copy(self.source, {key: val.translated() if isinstance(val, Copy) else val
                                  for key, val in self.fields.items()})


def ui(source, **fields):
    if isinstance(source, Copy) and not fields:
        return source.translated()
    return Copy(source, fields)


def tagged(key, **fields):
    """A localized permission label that outlives its prompt."""
    return Copy((key,), fields)


def joined(parts, separator=" · ", around="{}"):
    values = {f"p{i}": part for i, part in enumerate(parts)}
    return ui(around.format(separator.join("{" + key + "}" for key in values)), **values)


def duration(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    return (ui("{minutes}분 {seconds}초", minutes=minutes, seconds=seconds) if minutes else
            ui("{seconds}초", seconds=seconds))


def count_ui(num, one, many):
    return ui(one if num == 1 else many, num=num)


def choices(items):
    return [(key, ui(name)) for key, name in items]


def bind(widget, prop, value, *, pad=False):
    """Register only authored copy. User-supplied labels, titles and paths stay literal."""
    text = str(value)
    if pad and text and not text.startswith(" "):
        text = " " + text
    widget.setProperty(prop, text)
    if isinstance(value, Copy):
        if not hasattr(widget, "_nexus_copy"):
            widget._nexus_copy = {}
        widget._nexus_copy[prop] = (value, text, pad)
    elif hasattr(widget, "_nexus_copy"):
        widget._nexus_copy.pop(prop, None)


def retranslate(root):
    for widget in (root, *root.findChildren(QWidget)):
        if isinstance(getattr(widget, "full", None), Copy):
            widget.set_full(widget.full.translated())
        for prop, (copy, prior, pad) in tuple(getattr(widget, "_nexus_copy", {}).items()):
            if widget.property(prop) == prior:
                bind(widget, prop, copy.translated(), pad=pad)
