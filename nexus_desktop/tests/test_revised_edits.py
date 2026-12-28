"""A revised child edit must match the approval card while the decision is still open."""
from nexus_desktop.engine import Archive
from nexus_desktop.permission_ui import ToolPrompt
from nexus_desktop.tests.test_codex_child_turns import SPAWN, child, edit, end, start
from nexus_desktop.tests.test_desktop import DesktopFixture
from nexus_desktop.timeline import HelperWork, StepLine
from nexus_terminal import team


def patch(turn, path, text, status=None):
    event = edit(path, turn, started=not status)
    item = event["params"]["item"]
    item["changes"][0].update(kind={"type": "update"}, diff=f"@@ -1 +1 @@\n-old\n+{text}\n")
    if status:
        item["status"] = status
    return event


def ask(turn):
    return {"id": "ask-" + turn, **child("item/fileChange/requestApproval", turn, itemId="edit")}


class RevisedEdits(DesktopFixture):
    def check_revisions(self, main):
        changed = patch("first", "sample.py", "renamed")
        revised = patch("second", "sample.py", "revised")
        events = [SPAWN, start(), patch("first", "draft.py", "draft"), changed, changed, ask("first"),
                  patch("first", "sample.py", "renamed", "completed"), end(), start("second"),
                  patch("second", "sample.py", "draft"), revised, end(), ask("second"),
                  patch("second", "sample.py", "revised", "declined"), end("second")]
        call = {"role": "code", "files": ["sample.py"], "task": "Update sample.py"}
        self.state(claude={"handoffs": [call]}, agy={"handoffs": [call]}, codex={"events": events})
        w = self.launch("codex", "claude", "agy")
        if main != "codex":
            w.save(lambda d: team.set_helper(d, "code", provider="codex"))
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        self.send("Update sample.py", provider=main)
        if main == "claude":
            self.inline(ToolPrompt).yes.click()  # delegate

        for text in ("renamed", "revised"):
            card = self.inline(ToolPrompt)
            card.more.click()
            self.assertIn("sample.py", card.details.toPlainText())
            self.assertIn(text, card.details.toPlainText())
            self.assertNotIn("+draft", card.details.toPlainText())
            if main != "codex":
                w.findChild(HelperWork).head.expand(True)
            line, = (row for row in w.findChildren(StepLine)
                     if row.step["kind"] == "edit" and row.step["state"] == "running")
            line.expand(True)
            self.wait(lambda: line.code.isVisible())
            with self.subTest(edit=text):
                self.assertEqual(line.title.full, "sample.py")
                self.assertIn(text, line.code.toPlainText())
                self.assertNotIn("draft", line.code.toPlainText())
            (card.yes if text == "renamed" else card.no).click()

        self.idle()
        self.assertEqual([c["approval"] for c in self.calls("codex") if "approval" in c], ["accept", "decline"])
        saved = Archive.read(w.session)[0][-1]["events"]
        edits = [v["step"] for _, kind, v in saved
                 if kind == "step" and v["provider"] == "codex" and v["step"]["kind"] == "edit"]
        self.assertEqual([(s["title"], s["state"], s["diff"][-1][2]) for s in edits],
                         [("sample.py", "ok", "renamed"), ("sample.py", "denied", "revised")])

    def test_codex_as_main(self):
        self.check_revisions("codex")

    def test_codex_helps_claude(self):
        self.check_revisions("claude")

    def test_codex_helps_antigravity(self):
        self.check_revisions("agy")
