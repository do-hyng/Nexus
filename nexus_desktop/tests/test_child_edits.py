"""Two turns of a Codex subagent can overlap in one main request."""
from nexus_desktop.engine import Archive
from nexus_desktop.tests.test_codex_child_turns import SPAWN, WAIT, child, edit, end, parent, start
from nexus_desktop.tests.test_desktop import DesktopFixture


class ChildEdits(DesktopFixture):
    def check_edits(self, events):
        def approval(turn, command):
            return {"id": "ask-" + turn, **child("item/commandExecution/requestApproval", turn,
                                                  itemId="cmd", command=command, cwd=str(self.project))}

        self.state(codex={"events": [SPAWN, start(), *events, approval("first", "Get-Location"),
                                      approval("second", "Get-Date"), edit("y.py", "second"), end("second")]})
        w = self.launch("codex", "claude")
        w.session.access.select("manual", w.session.cwd)
        w.refresh_access()
        self.send("Update both files", provider="codex")
        self.wait(lambda: w.prompt is not None or w.state == "idle")
        if w.prompt:
            self.assertIn("Get-Date", w.prompt.details.toPlainText())
            w.prompt.yes.click()
        self.idle()
        self.assertEqual([c["approval"] for c in self.calls("codex") if "approval" in c], ["decline", "accept"])
        record = Archive.read(w.session)[0][-1]
        self.assertEqual(record["answers"][-1]["files"], ["x.py", "y.py"])
        edits = [v["step"] for _, kind, v in record["events"] if kind == "step" and v["step"]["kind"] == "edit"]
        self.assertEqual([(s["title"], s["state"]) for s in edits], [("x.py", "ok"), ("y.py", "ok")])

    def test_late_file_completion_after_the_child_reuses_an_item_id(self):
        self.check_edits([edit("x.py", started=True), end(), start("second"),
                          edit("y.py", "second", started=True), edit("x.py"), edit("duplicate.py")])

    def test_repeated_wait_cannot_close_a_new_child_turn(self):
        self.check_edits([edit("x.py", ident="first-edit"), WAIT, end(), start("second"), WAIT])

    def test_repeated_parent_completion_cannot_close_a_new_child_turn(self):
        done = parent(type="subAgentActivity", id="done", kind="completed", agentThreadId="child")
        self.check_edits([edit("x.py", ident="first-edit"), done, end(), start("second"), done])
