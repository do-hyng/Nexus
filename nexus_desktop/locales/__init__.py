"""UI catalogs. Permission decisions, paths and tool input never depend on translations."""
from __future__ import annotations

from PySide6.QtCore import QLocale

from . import en, ko


CATALOGS = {pack.CODE: pack for pack in (en, ko)}
DEFAULT = en.CODE


def resolve(language):
    if language == "auto":
        language = QLocale.system().name()
    key = str(language).replace("_", "-").lower()
    return CATALOGS.get(key) or CATALOGS.get(key.split("-")[0]) or CATALOGS[DEFAULT]


class Strings:
    def __init__(self, language):
        self.catalog = resolve(language)

    def __call__(self, key, **fields):
        return self.catalog.TEXT.get(key, CATALOGS[DEFAULT].TEXT[key]).format(**fields)

    def options(self):
        return [("auto", self("system")), *((k, p.NAME) for k, p in CATALOGS.items())]
