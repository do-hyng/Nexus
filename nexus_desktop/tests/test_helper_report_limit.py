"""The conversation keeps a helper's first messages only. Its report always follows them, also after a restart."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from nexus_desktop.engine import SAID_KEPT, Archive, DesktopSession, TurnRecord, repeated
from nexus_desktop.tests import test_finished_answers as cases
from nexus_desktop.timeline import HelperWork
from nexus_desktop.widgets import TextView
from nexus_terminal import agy_acp, providers

REPORT = "REPORT-77 Fixed the parser"


class Progress(TestCase):
    def test_acp_boundaries_publish_each_message_once_and_keep_the_final_report(self):
        pool, notes = SimpleNamespace(), TurnRecord()
        stage = SimpleNamespace(provider="agy", role="docs", kind="docs", effort=None)
        job = SimpleNamespace(id="job", records=notes, stage=stage)
        sent = []
        session = SimpleNamespace(tell_of=lambda job, kind, data: sent.append(data["text"]))
        reports = DesktopSession.follow(session, pool, job)
        worker = SimpleNamespace(remote="chat", model="m", bridge=None, stage=stage, pipe=Mock())
        col = providers.Collector("agy", "m", on_message=pool.on_message)
        updates = []

        def update(event, **data):
            updates.append({"method": "session/update", "params": {"sessionId": "chat", "update": {"sessionUpdate": event, **data}}})

        messages = [f"Reading {n}." for n in range(2 * SAID_KEPT)]
        for n, message in enumerate(messages):
            update("agent_message_chunk", content={"type": "text", "text": message})
            update("tool_call", toolCallId=str(n), kind="read", title="Read", status="pending")
            update("tool_call_update", toolCallId=str(n), status="completed")
        update("agent_message_chunk", content={"type": "text", "text": REPORT})
        updates.append({"id": 1, "result": {"stopReason": "end_turn"}})
        clock = SimpleNamespace(receive=Mock(side_effect=updates), poll=lambda: None, nudged=False, crew=None, arrived=lambda _: None)
        agy_acp.Antigravity(worker).turn("Check", clock, col)
        with patch("nexus_desktop.engine.repeated", wraps=repeated) as compare:
            reports(col.text)
            self.assertLessEqual(len(compare.call_args.args[0]), SAID_KEPT)
        self.assertEqual(sent, [*messages[:SAID_KEPT], REPORT])
        self.assertEqual([data["text"] for _, kind, data in notes.events if kind == "said"], sent)
        self.assertEqual(col.text, REPORT)


def talk(provider, count):
    """One message and one look at a file at a time, the way each client reports them."""
    for n in range(count):
        text = f"Reading file {n}"
        if provider == "codex":
            for item in ({"type": "agentMessage", "id": f"say-{n}", "phase": "commentary", "text": text},
                         {"type": "commandExecution", "id": f"run-{n}", "command": f"type {n}.py", "status": "completed", "exitCode": 0,
                          "aggregatedOutput": "1", "commandActions": [{"type": "read", "command": f"type {n}.py", "name": f"{n}.py", "path": f"{n}.py"}]}):
                yield {"method": "item/completed", "params": {"item": item}}
        else:
            yield {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
            yield {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": f"run-{n}", "name": "Read", "input": {"file_path": f"{n}.py"}}]}}
            yield {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"run-{n}", "content": "1"}]}}


class HelperReport(cases.Answers):
    def block(self):
        """Everything inside the helper's block, from top to bottom."""
        block, = self.win.chat.findChildren(HelperWork)
        if not block.head.opened:
            block.head.head.click()
        return [view.toPlainText() for view in block.findChildren(TextView)]

    def check(self, main):
        helper, seen = self.other(main), {}
        w = self.begin()
        w.save(lambda d: cases.team.set_helper(d, "code", provider=helper))
        for count in (SAID_KEPT - 1, SAID_KEPT, SAID_KEPT + 1):
            for plain in (False, True):  # most clients say their report as a message, too. One can leave it to the result.
                w.new()
                self.idle()
                self.state(**{main: {"handoffs": [cases.CODE]},
                              helper: {"events": [*talk(helper, count)], "text": REPORT, "plain_end": plain}})
                self.send("Fix it", provider=main)
                self.idle()
                seen[w.active_id] = [*(f"Reading file {n}" for n in range(min(SAID_KEPT, count))), REPORT]
                with self.subTest(count=count, plain=plain):
                    self.assertEqual(self.block(), seen[w.active_id])
                    self.assertEqual([r["text"] for r in Archive.read(w.session)[0][-1]["reports"]], [REPORT])
        w.close()
        w = self.launch()
        for sid, texts in seen.items():
            w.restore(sid)
            self.idle()
            with self.subTest("reopened", texts=len(texts)):
                self.assertEqual(self.block(), texts)

    def test_claude_as_the_helper(self):
        self.check("codex")

    def test_codex_as_the_helper(self):
        self.check("claude")
