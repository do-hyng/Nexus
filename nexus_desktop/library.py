"""Per-project conversation names, groups and pins, shared across desktop windows."""
from __future__ import annotations

import time
import unicodedata
import uuid
from dataclasses import dataclass, field

from nexus_terminal.config import ConfigError
from nexus_terminal.sessions import Journal, seal, unseal


def exists(db, table):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone())


def title_of(value, maximum=70):
    if not isinstance(value, str):
        raise ConfigError("이름을 입력하세요.")
    value = unicodedata.normalize("NFC", " ".join(value.split()))
    if not value or len(value) > maximum or any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise ConfigError(f"이름은 1~{maximum}자로 입력하세요.")
    return value


@dataclass
class SidebarState:
    version: int = 0
    groups: dict = field(default_factory=dict)
    threads: dict = field(default_factory=dict)
    unreadable: bool = False

    @classmethod
    def load(cls, db, scope):
        if not exists(db, "desktop_sidebar"):
            return cls()
        row = db.execute("SELECT version, body FROM desktop_sidebar WHERE idx=1").fetchone()
        if row is None:
            return cls()
        body = unseal(row[1])
        if (not isinstance(body, dict) or body.get("scope") != scope or body.get("v") != 1
                or not isinstance(body.get("groups"), dict) or not isinstance(body.get("threads"), dict)
                or any(not isinstance(g, dict) or not isinstance(g.get("title"), str) for g in body["groups"].values())
                or any(not isinstance(t, dict) or any(t.get(k) is not None and not isinstance(t[k], str) for k in ("auto", "title", "group"))
                       for t in body["threads"].values())
                or any(not isinstance(item.get("pinned", 0), (int, float))
                       for rows in (body["groups"], body["threads"]) for item in rows.values())):
            raise ConfigError("대화 분류 정보를 열 수 없습니다. 기존 기록은 유지됩니다.")
        return cls(row[0], body["groups"], body["threads"])

    def save(self, db, scope):
        body = seal({"v": 1, "scope": scope, "groups": self.groups, "threads": self.threads})
        db.execute("""CREATE TABLE IF NOT EXISTS desktop_sidebar (
                      idx INTEGER PRIMARY KEY, version INTEGER NOT NULL, body BLOB NOT NULL)""")
        db.execute("INSERT OR REPLACE INTO desktop_sidebar VALUES (1,?,?)", (self.version + 1, body))
        self.version += 1

    def check(self, version):
        if version is not None and version != self.version:
            raise ConfigError("다른 창에서 대화 목록을 정리했습니다. 새 목록에서 다시 선택하세요.")

    def decorate(self, rows):
        for row in rows:
            prefs = self.threads.get(row["id"], {})
            if name := prefs.get("title") or prefs.get("auto"):
                row["title"] = name
            row["group"] = prefs.get("group") if prefs.get("group") in self.groups else None
            row["pinned"] = prefs.get("pinned", 0)
        # Preserve chronological order for startup restore, even when pins are older.
        return rows


class Library:
    def __init__(self, config, folder):
        self.journal = Journal(config, folder)

    def _write(self, fn, expected):
        with self.journal.connect(True) as db:
            state = SidebarState.load(db, self.journal.scope)
            state.check(expected)
            sessions = {r[0] for r in db.execute("SELECT id FROM sessions")}
            result = fn(state, sessions)
            state.threads = {sid: label for sid, label in state.threads.items() if sid in sessions and label}
            state.save(db, self.journal.scope)
            return result

    def thread(self, sid, *, version=None, **changes):
        def edit(state, sessions):
            if sid not in sessions:
                raise ConfigError("이 대화는 이미 삭제되었습니다.")
            label = state.threads.setdefault(sid, {})
            if "title" in changes:
                if changes["title"] is None:
                    label.pop("title", None)
                else:
                    label["title"] = title_of(changes["title"])
            if "auto" in changes:  # from the main AI. A name the user typed stays in front of it.
                label["auto"] = title_of(changes["auto"])
            if "pinned" in changes:
                if changes["pinned"]:
                    label["pinned"] = time.time_ns()
                else:
                    label.pop("pinned", None)
            if "group" in changes:
                group = changes["group"]
                if group is None:
                    label.pop("group", None)
                elif group in state.groups:
                    label["group"] = group
                else:
                    raise ConfigError("그룹을 찾지 못했습니다.")
        self._write(edit, version)

    def save_group(self, title, members, gid=None, *, version=None):
        name = title_of(title, 32)
        group = gid or uuid.uuid4().hex
        selected = set(members)

        def edit(state, sessions):
            if gid and gid not in state.groups:
                raise ConfigError("이미 해제된 그룹입니다.")
            if not selected <= sessions:
                raise ConfigError("선택한 대화가 변경되었습니다. 목록을 다시 확인하세요.")
            if any(k != group and v["title"].casefold() == name.casefold() for k,v in state.groups.items()):
                raise ConfigError("이 이름의 그룹이 이미 있습니다. 다른 이름을 입력하세요.")
            state.groups.setdefault(group, {"pinned": 0, "collapsed": False}).update(title=name)
            for sid, data in state.threads.items():
                if data.get("group") == group and sid not in selected:
                    data.pop("group")
            for sid in selected:
                state.threads.setdefault(sid, {})["group"] = group
            return group

        return self._write(edit, version)

    def change_group(self, gid, *, version=None, pinned=None, collapsed=None, dissolve=False):
        def edit(state, sessions):
            if gid not in state.groups:
                raise ConfigError("이미 해제된 그룹입니다.")
            if dissolve:
                state.groups.pop(gid)
                for record in state.threads.values():
                    if record.get("group") == gid:
                        record.pop("group")
                return
            if pinned is not None:
                state.groups[gid]["pinned"] = time.time_ns() if pinned else 0
            if collapsed is not None:
                state.groups[gid]["collapsed"] = bool(collapsed)
        self._write(edit, version)
