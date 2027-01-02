"""Windows ignores dots and spaces at the end of a name, so ".env." opens .env. No client or account is used here."""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from nexus_terminal import agy_acp as acp, providers, workers

SECRET = (".env", ".env.local", "app.key", "certs/site.pem", ".git/config")
ORDINARY = (".env.example", "manual.md")


class SecretNames(TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.folder = Path(area.name).resolve() / "other"
        for name in SECRET + ORDINARY:
            file = self.folder / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("The settings are in .env.", encoding="utf-8")

    def spellings(self, names):
        """Every path here opens the file with the plain name."""
        for name in names:
            for end in ("", ".", "..", " ", ". ", " .", " . ."):
                path = f"{self.folder.as_posix()}/{name}{end}"
                self.assertTrue(os.path.samefile(path, self.folder / name), path)
                yield path
                yield path.replace("/", "\\")

    def answer(self, kind, access="read", locations=(), **raw):
        """What Antigravity gets back as the main AI of a window, and how often the user was asked."""
        pool = workers.Pool()
        pool.free_reading, pool.full_access, pool.native_review = access != "manual", access == "full", access == "auto"
        stage = SimpleNamespace(provider="agy", kind="chat", write=access != "read", web=True)
        worker = SimpleNamespace(stage=stage, remote="a", cwd=str(self.folder.parent / "project"), interactive=True,
                                 reads=pool.reads(stage), full=pool.full_access)
        clock = Mock()
        clock.ask.return_value = True
        call = {"toolCallId": "b", "kind": kind, "rawInput": raw, "locations": [{"path": path} for path in locations]}
        options = [{"optionId": name, "kind": name} for name in ("allow_always", "allow_once", "reject_once")]
        reply, _ = acp._permission(worker, clock, {"sessionId": "a", "toolCall": call, "options": options}, {})
        return reply["outcome"]["optionId"], clock.ask.call_count

    def test_a_secret_file_is_known_by_every_name_that_opens_it(self):
        self.assertTrue(os.path.samefile(self.folder / ".git", f"{self.folder}\\.git."))
        for path in (*self.spellings(SECRET), f"{self.folder}\\.git.\\config", ".ENV.", "app.key. ", self.folder / ".env."):
            with self.subTest(path=path):
                self.assertTrue(providers.secret(path))

    def test_samples_and_ordinary_names_are_no_secret(self):
        for path in (*self.spellings(ORDINARY), "environment.", "app.key.txt.", "monkey.", "...", "../.", ""):
            with self.subTest(path=path):
                self.assertFalse(providers.secret(path))

    def test_a_read_only_main_ai_gets_the_ordinary_files_only(self):
        manual = f"{self.folder.as_posix()}/manual.md"
        for names, expected in ((SECRET, "reject_once"), (ORDINARY, "allow_once")):
            for path in self.spellings(names):
                with self.subTest(path=path):
                    self.assertEqual(self.answer("read", Path=path), (expected, 0))
                    self.assertEqual(self.answer("read", Path=manual, locations=[path]), (expected, 0))
                    self.assertEqual(self.answer("search", SearchPath=path, Query="settings"), (expected, 0))

    def test_the_same_words_stay_text_when_they_are_looked_for(self):
        manual = f"{self.folder.as_posix()}/manual.md"
        for words in (".env.", "app.key.", "site.pem .", "The settings are in .env."):
            with self.subTest(words=words):
                self.assertEqual(self.answer("search", SearchPath=manual, Query=words), ("allow_once", 0))

    def test_the_other_modes_still_leave_a_secret_file_to_the_user(self):
        for access in ("auto", "manual", "full"):
            for path in self.spellings(SECRET):
                with self.subTest(access=access, path=path):
                    self.assertEqual(self.answer("read", access, Path=path), ("allow_once", 1))
