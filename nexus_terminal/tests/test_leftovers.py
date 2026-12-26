"""What Nexus leaves in the official clients: hidden from their lists and tidied up. All in a made-up home."""
from __future__ import annotations

import os
from pathlib import Path
import time
from types import SimpleNamespace
from unittest import mock
import uuid

from nexus_terminal import codex_rpc, leftovers
from nexus_terminal.config import PROVIDERS, ConfigError, base_dir
from nexus_terminal.sessions import Journal
from nexus_terminal.tests.test_nexus_terminal import Base
from nexus_terminal.transport import Refused


class Leftovers(Base):
    def setUp(self):
        super().setUp()
        home = self.tmp / "home"
        self.enterContext(mock.patch.dict(os.environ, {**self.env, "USERPROFILE": str(home), "HOME": str(home)}))
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        self.assertEqual(Path.home(), home)  # nothing below may reach the real one
        self.assertTrue(base_dir().is_relative_to(self.tmp))
        (base_dir() / "made").mkdir(parents=True)
        (base_dir() / "made" / "earlier-codex").touch()
        self.binned = []

    def recycle(self, path):
        self.binned.append(path)
        path.unlink()
        return True

    def age(self, path, hours=7):
        os.utime(path, (time.time() - hours * 3600,) * 2)

    def made(self, provider, hours=7, base=""):
        ident = str(uuid.uuid4())
        leftovers.note(provider, ident, base)
        self.age(leftovers.folder() / f"{provider}-{ident}", hours)
        return ident

    def link(self, provider, ident):
        journal = Journal(self.tmp / "config.json", str(self.tmp))
        journal.links = {f"{provider}-main": {"id": ident, "round": 1, "total": {}}}
        with journal.own():
            journal.save("ready", [], None, {})
        return journal

    def claude(self, ident):
        file = Path.home() / ".claude" / "projects" / "D--Somewhere" / f"{ident}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("{}")
        return file

    def deleted(self):
        return [c["sid"] for c in self.calls() if c.get("tidy") == "thread/delete"]

    def test_only_what_no_chat_continues_is_removed(self):
        base = str(uuid.uuid4())
        gone, kept, new = self.made("codex", base=base), self.made("codex"), self.made("codex", hours=1)
        lost, held = self.made("claude"), self.made("claude")
        files = {i: self.claude(i) for i in (lost, held, str(uuid.uuid4()))}
        self.link("codex", kept)
        self.link("claude", held)
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertEqual(self.deleted(), [gone, base])  # the chat first, then what it hung on
        self.assertEqual(self.binned, [files[lost]])
        self.assertEqual([leftovers.noted("codex", i) for i in (gone, kept, new)], [False, True, True])
        self.assertEqual([leftovers.noted("claude", i) for i in (lost, held)], [False, True])

    def test_a_deleted_chat_does_not_wait(self):
        mine, other = self.made("codex", hours=0), self.made("codex", hours=0)
        leftovers.sweep(self.recycle, PROVIDERS, now=(("codex", mine),))
        self.assertEqual(self.deleted(), [mine])
        self.assertTrue(leftovers.noted("codex", other))

    def test_a_chat_from_before_the_notes_can_still_come_back(self):
        codex, claude, shared = (str(uuid.uuid4()) for _ in range(3))
        file = self.claude(claude)
        self.link("codex", shared)
        leftovers.sweep(self.recycle, PROVIDERS, (("codex", codex), ("claude", claude), ("codex", shared)))
        self.assertEqual([(c["tidy"], c["sid"]) for c in self.calls() if "tidy" in c], [("thread/archive", codex)])
        self.assertEqual(self.binned, [file])

    def test_antigravity_removes_its_own_record(self):
        ident = self.made("agy")
        file = leftovers._agy_file(Path.home() / ".gemini", ident)
        file.parent.mkdir(parents=True)
        file.touch()
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertFalse(file.exists() or leftovers.noted("agy", ident))

    def test_an_unreadable_chat_stops_the_cleanup(self):
        ident = self.made("claude")
        self.claude(ident)
        journal = self.link("claude", ident)
        with journal.connect(True) as db:
            db.execute("UPDATE sessions SET data=?", (b"damaged",))
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertFalse(self.binned)
        self.assertTrue(leftovers.noted("claude", ident))

    def test_a_service_that_is_switched_off_is_left_alone(self):
        codex, claude = self.made("codex"), self.made("claude")
        leftovers.sweep(self.recycle, ["claude"])
        self.assertFalse(self.calls())
        self.assertEqual([leftovers.noted("codex", codex), leftovers.noted("claude", claude)], [True, False])

    def test_a_busy_record_is_tried_again(self):
        ident = self.made("codex")
        self.state(codex={"mode": "busy"})
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertTrue(leftovers.noted("codex", ident))

    def test_a_record_that_is_gone_already_is_forgotten(self):
        client = mock.Mock()
        for reason, result in (("no rollout found for thread id x", True), ("in use", False)):
            client.call.side_effect = ConfigError(reason)
            self.assertEqual(leftovers._deleted(client, "x"), result)

    def test_records_of_earlier_versions_are_archived_once(self):
        (leftovers.folder() / "earlier-codex").unlink()
        linked, old = str(uuid.uuid4()), time.time() - 9 * 3600
        rows = [("mine", "codex-tui", old), ("left", "nexus_terminal", old), (linked, "nexus_desktop", old),
                ("recent", "nexus_desktop", time.time())]
        self.link("codex", linked)
        def saved(rows):
            self.state(codex={"saved": [{"id": i, "title": "t", "at": at, "by": by, "turns": []} for i, by, at in rows]})
        saved(rows)
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertEqual([(c["tidy"], c["sid"]) for c in self.calls() if "tidy" in c], [("thread/archive", "left")])
        self.assertFalse((leftovers.folder() / "earlier-codex").exists())  # one was too new to judge
        saved(rows[:1])
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertTrue((leftovers.folder() / "earlier-codex").exists())

    def test_client_folders_of_nexus_keep_only_linked_conversations(self):
        client = base_dir() / "agy" / "abc" / "antigravity-cli"
        ids = [str(uuid.uuid4()) for _ in range(3)]
        for n, ident in enumerate(ids):
            file = leftovers._agy_file(client.parent, ident)
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"")
            (client / "brain" / ident).mkdir(parents=True)
            self.age(file, 1 if n == 2 else 7)
        self.link("agy", ids[1])
        leftovers.sweep(self.recycle, PROVIDERS)
        self.assertEqual({p.stem for p in (client / "conversations").iterdir()}, set(ids[1:]))
        self.assertEqual({p.name for p in (client / "brain").iterdir()}, set(ids[1:]))

    def test_an_older_codex_still_starts_a_plain_conversation(self):
        for refused in ("thread/start", "thread/inject_items", "thread/fork", ""):
            asked = []
            def call(_, method, params):
                asked.append((method, params))
                if method == refused and (method != "thread/start" or "historyMode" in params):
                    raise Refused("unfinished", "unknown")
                return {"thread": {"id": f"thread-{len(asked)}"}}
            rpc = codex_rpc.Codex(SimpleNamespace())
            rpc.call = call
            result = rpc.begin(None, {"cwd": "x", "developerInstructions": "rules"}, [{"name": "t"}])
            method, params = asked[-1]
            self.assertEqual(method, "thread/start" if refused else "thread/fork")
            self.assertEqual(params["developerInstructions"], "rules")
            self.assertEqual("dynamicTools" in params, bool(refused))
            self.assertTrue(leftovers.noted("codex", result["thread"]["id"]))
        self.assertEqual((leftovers.folder() / f"codex-{result['thread']['id']}").read_text(), "thread-1")
