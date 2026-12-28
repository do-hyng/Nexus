"""A main AI can finish a file before its turn or its first attempt ends."""
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from nexus_desktop import engine, room
from nexus_desktop.tests import test_finished_answers as cases, test_retry_identity
from nexus_terminal.providers import Collector, LABELS


def edits(*names):
    return [{"method": "item/completed", "params": {"item": {
        "type": "fileChange", "id": f"file-{i}", "status": "completed", "changes": [{"path": name}]}}}
            for i, name in enumerate(names)]


class InterruptedFiles(cases.Answers):
    retry = test_retry_identity.RetryIdentity.retry

    def stop_after_edit(self, w, main, *, retry=False):
        # Hold the real file callback, after it accepts the simulated client's change.
        hit, resume, touch = Event(), Event(), Collector.touch

        def edited(col, path):
            touch(col, path)
            if path == "app.py":
                hit.set()
                resume.wait(12)

        self.state(codex={"events": edits("app.py")})
        with patch.object(Collector, "touch", edited):
            try:
                if retry:
                    w.chat.retry()
                    self.wait(lambda: w.prompt is not None or w.accept)
                    if w.prompt:
                        w.prompt.yes.click()
                else:
                    self.send("Adjust layout", provider=main)
                self.wait(hit.is_set)
                w.stop()
            finally:
                resume.set()
            self.idle()
        self.assertFalse(w.session.pending)
        self.assertIn((main, "app.py"), w.session.written)

    def test_each_main_stops_after_an_edit_then_another_ai_checks_the_file(self):
        for main, other in (("codex", "claude"), ("claude", "agy"), ("agy", "codex")):
            with self.subTest(main=main):
                w = self.begin()
                w.session.room["enabled"] = True
                self.stop_after_edit(w, main)
                w = self.reopen()
                w.session.room["enabled"] = True
                self.assertIn((main, "app.py"), w.session.written)
                review = {"role": "review", "task": "Inspect layout", "files": ["app.py"], "service": main}
                self.state(**{other: {"handoffs": [{"recall": {"turn": 1}}, {"recall": {"query": "app.py"}}, review]}})
                start = len(self.turns())
                self.send("Review that change", provider=other)
                self.idle()
                new = self.turns()[start:]
                self.assertEqual(new[0]["prompt"].count("app.py"), 1)
                self.assertIn(LABELS[main] + " files: app.py", new[0]["prompt"])
                reports = [c["report"] for c in self.calls(other) if "recall" in c]
                self.assertEqual(len(reports), 2)
                for report in reports:
                    self.assertIn("app.py", report)
                self.assertEqual([r["name"] for r in new if "Inspect layout" in r["prompt"]],
                                 [next(p for p in cases.MAINS if p not in (other, main))])
                w.close()

    def test_cancelled_and_idle_sessions_do_not_serve_the_next_turns_recall(self):
        def lookup(session):
            return room.recall({"turn": 1}, engine.Archive.searchable(session, 1))

        w = self.begin()
        w.session.room["enabled"] = True
        self.stop_after_edit(w, "codex")
        self.assertTrue(w.session.cancel.is_set())
        self.assertNotIn("app.py", lookup(w.session))
        stored = engine.Archive.read(w.session)[0][0]
        self.assertIn("app.py", room.recall({"turn": 1}, [(1, stored)]))
        w = self.reopen()
        self.assertFalse(w.session.preserve)
        self.assertNotIn("app.py", lookup(w.session))
        w.session.room["enabled"] = True
        self.state(claude={"handoffs": [{"recall": {"turn": 1}}]})
        self.ask("claude", "Which file changed?")
        self.assertIn("app.py", [c["report"] for c in self.calls("claude") if "recall" in c][-1])

    def interrupted(self, *, history=True):
        w = self.begin(history=history)
        w.session.room["enabled"] = False
        self.state(codex={"mode": "quota", "events": edits("prior.py", "again.py")})
        self.send("Update the app", provider="codex")
        self.idle()
        self.assertTrue(w.session.retryable)
        self.assertIn(("codex", "prior.py"), w.session.written)
        return w

    def test_reopening_then_retrying_keeps_previous_edits_once(self):
        self.interrupted()
        w = self.reopen()
        self.assertIn(("codex", "prior.py"), w.session.written)
        w.session.room["enabled"] = True
        self.state(codex={"handoffs": [{"recall": {"turn": 1}}], "events": edits("again.py", "last.py")})
        self.retry(w)
        self.assertIn("prior.py", [c["report"] for c in self.calls("codex") if "recall" in c][-1])
        w = self.reopen()
        turn = engine.Archive.read(w.session)[0][-1]
        self.assertFalse(turn["stopped"])
        text = room.recall({"turn": 1}, [(1, turn)])
        for name in ("prior.py", "again.py", "last.py"):
            self.assertEqual(text.count(name), 1, text)
            self.assertIn(("codex", name), w.session.written)

    def test_stopping_a_retry_retains_both_attempts(self):
        w = self.interrupted()
        self.stop_after_edit(w, "codex", retry=True)
        turn = engine.Archive.read(w.session)[0][-1]
        text = room.recall({"turn": 1}, [(1, turn)])
        for name in ("prior.py", "again.py", "app.py"):
            self.assertEqual(text.count(name), 1, text)

    def test_a_new_request_instead_of_retry_finishes_the_open_record(self):
        self.interrupted()
        w = self.reopen()
        w.session.room["enabled"] = True
        self.state(claude={"handoffs": [{"recall": {"query": "prior.py"}}]})
        prompt = self.ask("claude", "Which files changed before the failure?")
        self.assertIn("prior.py", prompt)
        self.assertIn("prior.py", [c["report"] for c in self.calls("claude") if "recall" in c][-1])
        self.assertEqual(len(self.turns("codex")), 1)

    def test_enabling_history_on_retry_does_not_publish_earlier_edits(self):
        w = self.interrupted(history=False)
        self.assertFalse(engine.Archive.attempt(w.session))
        w.save(lambda cfg: engine.edit_preferences(cfg, history=True))
        w.session.room["enabled"] = True
        self.state(codex={"events": edits("last.py")})
        self.retry(w)
        turn = engine.Archive.read(w.session)[0][-1]
        text = room.recall({"turn": 1}, [(1, turn)])
        self.assertNotIn("prior.py", text)
        self.assertIn("last.py", text)


class PublicFiles(TestCase):
    def test_interrupted_files_use_the_public_filter_and_never_parse_old_notes(self):
        old = {"request": "Check layout", "provider": "agy", "stopped": True,
               "progress": "Last progress:\nChanged files: private-note.py"}
        self.assertNotIn("private-note.py", room.recall({"turn": 1}, [(1, old)]))
        record = {**old, "files": ["/outside/draft.py", "../elsewhere/button.css", "src/nav.js"]}
        text = room.recall({"turn": 1}, [(1, record)])
        self.assertIn("Antigravity files", text)
        self.assertIn("draft.py, button.css, src/nav.js", text)
        for private in ("private-note.py", "outside", "elsewhere"):
            self.assertNotIn(private, text)
        self.assertNotIn("draft.py", room.recall({"turn": 1}, [(1, {**record, "private": True})]))
