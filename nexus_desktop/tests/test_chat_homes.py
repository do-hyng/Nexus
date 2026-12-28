"""The Antigravity folders of one chat. Real journals, no real client or home."""
import json
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from nexus_desktop.outputs import Removal
from nexus_terminal import agy_acp, config, lead, leftovers, planner, team, workers
from nexus_terminal.sessions import Journal, digest, path_key
from nexus_terminal.tests.test_nexus_terminal import Base


class ChatHomes(Base):
    def setUp(self):
        super().setUp()
        home = self.tmp / "home"
        self.enterContext(patch.dict(os.environ, {**self.env, "HOME": str(home), "USERPROFILE": str(home)}))
        self.assertEqual(Path.home(), home)
        self.assertTrue(config.base_dir().is_relative_to(self.tmp))
        self.stage = planner.Stage("Main", "chat", "agy", "model", None, write=False, web=True)
        self.tools = (team.recall_tool(),)
        self.owner = Journal(self.config, self.project)
        self.removal = Removal(self.config, self.project)

    def before(self, sid, *rights):
        """The name that 0.4.1 and 0.4.2 gave the folder of a chat with these rights."""
        return config.base_dir() / "agy" / digest(json.dumps([path_key(self.project), *rights, "recall", sid]))[:20]

    def client(self, journal=None, *, rights=None):
        """The folder, link and files a client leaves. ``rights``: in one that 0.4.1 or 0.4.2 made for them."""
        journal = journal or self.owner
        ident = str(uuid.uuid4())
        with journal.own():
            path = self.before(journal.sid, *rights) if rights else agy_acp.home(self.stage, self.project, False, self.tools, journal.sid)
            journal.links[digest(json.dumps(["earlier", rights])) if rights else workers.key_for(self.stage)] = {
                "id": ident, "round": 1, "total": {}}
            journal.save("done", [], None, {})
        cli = path / "antigravity-cli"
        for name in (f"conversations/{ident}.db", f"brain/{ident}/record", "conversation_summaries.db", "log/example"):
            file = cli / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"Synthetic message")
        return path, ident

    def delete(self):
        self.removal.commit(self.removal.preview(self.owner.sid))

    def sweep(self, hours=8, enabled=True):
        now = time.time() + hours * 3600
        with patch.object(leftovers.time, "time", return_value=now):
            leftovers.sweep(self.fail, ["agy"] if enabled else [])

    def test_one_folder_whatever_the_rights_are(self):
        homes = set()
        for self.stage.write, full in ((False, False), (True, False), (True, True)):
            for tools in ((), self.tools):
                homes.add(agy_acp.home(self.stage, self.project, full, tools, self.owner.sid))
        self.assertEqual(homes, {agy_acp.chat_folders(self.project, self.owner.sid)[0]})
        self.assertNotIn(agy_acp.home(self.stage, self.project, chat_id="another"), homes)

    def test_delete_all_folders_after_grace_only_for_that_chat(self):
        earlier = (False, True), (True, True), (True, True, "full")
        deleted = [self.client()[0], *(self.client(rights=rights)[0] for rights in earlier)]
        self.assertEqual(deleted, agy_acp.chat_folders(self.project, self.owner.sid))
        peer = Journal(self.config, self.project)
        kept = [self.client(peer)[0], self.client(peer, rights=(True, True))[0]]
        self.stage.kind, self.stage.web = "docs", False
        kept.append(agy_acp.home(self.stage, self.project))
        self.delete()
        self.sweep(2)
        self.sweep(enabled=False)
        for directory in deleted:
            self.assertTrue((directory / "antigravity-cli/log/example").exists())
        self.sweep()
        self.assertFalse(any(folder.exists() for folder in deleted))
        self.assertTrue(all(folder.exists() for folder in kept))
        self.assertTrue((kept[0] / "antigravity-cli/log/example").exists())

    def test_a_chat_that_never_got_an_answer_leaves_no_folder_behind(self):
        """Its limit was used up, for one. The folder then holds settings, but no conversation or link."""
        with self.owner.own():
            self.owner.save("paused", [], None, {})
        homes = [agy_acp.home(self.stage, self.project, chat_id=self.owner.sid),
                 *(self.before(self.owner.sid, *rights) for rights in ((True, True), (False, True)))]
        for home in homes[1:]:
            (home / "antigravity-cli").mkdir(parents=True)
            (home / "antigravity-cli/settings.json").write_text("{}")
        self.assertTrue(all(any(home.iterdir()) for home in homes))
        other = Journal(self.config, self.project)
        with other.own():
            other.save("paused", [], None, {})
        kept = agy_acp.home(self.stage, self.project, False, self.tools, other.sid)
        # A conversation in it that began a moment ago, or that some other chat continues, still protects it.
        _, linked = self.client(other)
        for home, ident in zip(homes, (linked, str(uuid.uuid4()))):
            file = leftovers._agy_file(home, ident)
            file.parent.mkdir(parents=True)
            file.write_text("in use")
        newer = time.time() + 7 * 3600
        os.utime(file, (newer, newer))
        self.delete()
        self.sweep(2)
        self.assertTrue(all(home.exists() for home in homes))
        self.sweep()
        self.assertEqual([home.exists() for home in homes], [True, True, False])
        with other.own():
            other.links = {}
            other.save("done", [], None, {})
        self.sweep(30)
        self.assertFalse(any(home.exists() for home in homes))
        self.assertTrue(kept.exists())

    def test_other_live_link_delays_removal(self):
        home, _ = self.client()
        extra = Journal(self.config, self.project)
        other, live = self.client(extra)
        peer = leftovers._agy_file(home, live)
        peer.write_text("active")
        self.delete()
        self.sweep()
        self.assertTrue(peer.exists())
        with extra.own():
            extra.links = {}
            extra.save("done", [], None, {})
        self.sweep()
        self.assertFalse(home.exists())
        self.assertTrue(other.exists())  # not nominated by a chat deletion

    def test_open_client_delays_cleanup_until_it_exits(self):
        home, _ = self.client()
        link, = self.owner.links.values()
        with patch.object(workers, "Bridge"), patch.object(workers, "Pipe"):
            worker = workers.Worker(self.stage, self.project, ["agy"], link, interactive=True, journal=self.owner,
                                    lead=lead.Lead("read", self.tools))
            try:
                self.delete()
                self.sweep()
                self.assertTrue((home / "antigravity-cli/conversation_summaries.db").exists())
            finally:
                worker.close()
        self.sweep()
        self.assertFalse(home.exists())

    def test_pending_removal_rolls_back_with_chat_deletion(self):
        home, _ = self.client()
        with self.owner.connect(True) as db:
            db.execute("CREATE TRIGGER blocked BEFORE DELETE ON sessions BEGIN SELECT RAISE(ABORT,'busy'); END")
        with self.assertRaises(config.ConfigError):
            self.delete()
        with self.owner.connect(True) as db:
            self.assertFalse(db.execute("SELECT 1 FROM sqlite_master WHERE name='retired_agy'").fetchone())
            db.execute("DROP TRIGGER blocked")
        self.sweep()
        self.assertTrue(home.exists())
        self.delete()
        with closing(sqlite3.connect(self.owner.db)) as db:
            db.execute("PRAGMA user_version=2")
            self.sweep()
            self.assertTrue(home.exists())
            db.execute("PRAGMA user_version=1")
        self.sweep()
        self.assertFalse(home.exists())

    def test_an_unreadable_chat_or_unfinished_write_blocks_a_sweep(self):
        home, _ = self.client()
        other = Journal(self.config, self.project)
        with other.own():
            other.save("done", [], None, {})
        self.delete()
        with other.connect(True) as db:
            saved = db.execute("SELECT data FROM sessions WHERE id=?", (other.sid,)).fetchone()[0]
            db.execute("UPDATE sessions SET data=? WHERE id=?", (b"unreadable", other.sid))
        self.sweep()
        self.assertTrue(home.exists())
        with other.connect(True) as db:
            db.execute("UPDATE sessions SET data=? WHERE id=?", (saved, other.sid))
        recent = leftovers._agy_file(home, str(uuid.uuid4()))
        recent.write_text("recent")
        newer = time.time() + 7 * 3600
        os.utime(recent, (newer, newer))
        self.sweep()
        self.assertTrue(home.exists())
        self.sweep(15)
        self.assertFalse(home.exists())

    def test_failed_launch_releases_lock_and_locked_file_is_retried(self):
        home, _ = self.client()
        link, = self.owner.links.values()
        with patch.object(workers, "Bridge"), patch.object(workers, "Pipe", side_effect=OSError):
            with self.assertRaises(OSError):
                workers.Worker(self.stage, self.project, ["agy"], link, interactive=True, journal=self.owner,
                               lead=lead.Lead("read", self.tools))
        self.assertFalse(list(home.glob(".nexus-active-*")))
        self.delete()
        summary = home / "antigravity-cli/conversation_summaries.db"
        if os.name == "nt":
            with summary.open("rb"):
                self.sweep()
                self.assertTrue(summary.exists())
        self.sweep()
        self.assertFalse(home.exists())

    def test_replacement_directory_is_not_owned(self):
        home, _ = self.client()
        self.delete()
        backup = home.with_name("previous")
        home.rename(backup)
        home.mkdir()
        (home / "foreign").write_text("keep")
        self.sweep()
        self.assertTrue((home / "foreign").exists())
        home.rename(home.with_name("other"))
        backup.rename(home)
        self.sweep()
        self.assertFalse(home.exists())

    def test_shared_file_is_never_removed(self):
        home, _ = self.client()
        source = self.project / "keep.txt"
        source.write_text("keep")
        child = home / "hardlink"
        os.link(source, child)
        self.delete()
        self.sweep()
        self.assertEqual(source.read_text(), "keep")
        self.assertTrue(child.exists())
        self.assertFalse((home / "antigravity-cli/log/example").exists())
