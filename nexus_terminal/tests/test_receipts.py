"""What proves that a client has something: every kind of sign, at every moment, also several at once.

All events are made up. No client is started, and nothing is read or saved."""
from __future__ import annotations

from collections import deque
from itertools import product
import random
from types import SimpleNamespace as NS
import unittest
from unittest import mock

from nexus_terminal import agy_acp, approvals, bridge, codex_rpc, config, crew, lead, outbox, providers, steps, team, transport, workers

MAIN, CHILD, OTHER = "thread-main", "thread-child", "thread-other"


class Client:
    """Stands in for the client process. ``script`` says what it sends back for each packet."""
    child = NS(alone=lambda: False)

    def __init__(self, who, script):
        self.who, self.script = who, script
        self.prompts, self.answers, self.queue = [], [], deque()

    def send(self, packet):
        if packet.get("method") == "turn/start":
            self.prompts.append(packet["params"]["input"][0]["text"])
        elif packet.get("type") == "user":
            self.prompts.append(packet["message"]["content"])
        else:
            self.answers.append(packet)
        self.queue.extend(self.script(packet))

    def receive(self, left):
        event = self.queue.popleft()
        return event() if callable(event) else event


class Turn(unittest.TestCase):
    """One request to a main agent. Its first turn hands reports over or asks; a message then starts a second one."""

    def play(self, who, act):
        """``act(turn, packet)``: what the client sends in that turn before it ends. None: that comes later."""
        self.crew = crew.Crew(".", NS(links={}), None, None, lambda _: None)
        self.stage = NS(provider=who, kind="chat", effort=None, write=True, model=None, web=False, owed=[])
        pool = workers.Pool()
        pool.lead = lead.Lead("auto", tools=({"name": "collect"},), crew=self.crew)
        pool.on_input = lambda *_: ["Bold"]

        def end(turn):
            def last():
                if turn == 1:
                    outbox.add(self.stage.owed, outbox.MESSAGE, "Follow up")
                return ({"method": "turn/completed", "params": {"threadId": MAIN, "turn": {"id": f"t{turn}", "status": "completed"}}}
                        if who == "codex" else {"type": "result", "session_id": MAIN, "subtype": "success", "is_error": False,
                                                "result": "done", "user_message_uuids": [self.uid]})
            return last

        def script(packet):
            turn, began = len(self.client.prompts), []
            if packet.get("method") == "turn/start":
                began = [{"id": packet["id"], "result": {"turn": {"id": f"t{turn}"}}}, {"method": "item/completed", "params": {
                    "threadId": MAIN, "turnId": f"t{turn}", "item": {"type": "userMessage", "id": f"u{turn}",
                                                                     "clientId": packet["params"].get("clientUserMessageId")}}}]
            elif packet.get("type") == "user":
                self.uid = packet["uuid"]
                began = [{"type": "user", "session_id": MAIN, "isReplay": True, "uuid": self.uid}]
            events = act(turn, None if began else packet)
            return began if events is None else [*began, *events] if events and events[-1] is WAIT else [*began, *events, end(turn)]

        self.client = Client(who, script)
        w = lead.LeadWorker.__new__(lead.LeadWorker)
        w.__dict__.update(interactive=True, stage=self.stage, model="test", pipe=self.client, remote=MAIN, name=who, lead=pool.lead,
                          bound=False, started=False, untitled=False, total={}, loose={}, resumed=False, has_tools=True, rpc=None,
                          initialized=True, open=lambda clock: None, close=lambda force: None)
        if who == "codex":
            w.rpc = lead.NativeCodex(w)
            w.rpc.connect = lambda *_: None
        with mock.patch.object(lead, "LeadWorker", return_value=w), mock.patch.object(providers, "command", return_value="fake"):
            return pool.run(self.stage, ".", NS(links={}, accounts={}, rounds=0), NS(identity="fake"), "Start",
                            lambda text: None, 30, lambda close: [], lambda: None)

    def reports(self, who, *calls):
        """Hand one report over with each call. A call is (when, what): when the client shows a sign of it, and which one.

        Returns how often each report went out once more."""
        signs = {"now": [], "next": [], "never": []}

        def ask(n):
            job = self.crew.jobs[f"code-{n}"] = crew.Job(NS(provider="codex", kind="code", write=False), {"task": "check", "files": []},
                                                         id=f"code-{n}", state="done")
            job.finish(calls[n][1] != "failed", f"REPORT-{n}")
            if who == "codex":
                return {"method": "item/tool/call", "id": f"r{n}", "params": {"threadId": MAIN, "turnId": "t1", "callId": f"c{n}",
                                                                              "tool": "collect", "arguments": {}}}
            return {"type": "control_request", "request_id": f"r{n}", "request": {"subtype": "mcp_message", "server_name": "nexus", "message": {
                "jsonrpc": "2.0", "id": n, "method": "tools/call", "params": {
                    "name": "collect", "arguments": {}, "_meta": {"claudecode/toolUseId": f"c{n}"}}}}}

        def sign(n, packet):
            what = calls[n][1]
            if who == "codex":
                result = packet["result"]
                item = {"type": "dynamicToolCall", "id": f"c{n}", "success": result["success"], "contentItems": result["contentItems"]}
                if what in ("replaced", "unclear"):
                    item.update(success=False if what == "replaced" else None, contentItems=[{"type": "inputText", "text": "timed out"}])
                item["status"] = "completed" if item["success"] else "failed"
                return {"method": "item/completed", "params": {
                    "threadId": {"foreign": OTHER, "child": CHILD}.get(what, MAIN), "turnId": "t1", "item": item}}
            result = packet["response"]["response"]["mcp_response"]["result"]
            if what == "notice":
                return {"type": "system", "subtype": "task_notification", "session_id": MAIN, "task_id": "x", "status": "completed",
                        "tool_use_id": f"c{n}"}
            lost = what == "replaced"
            return {"type": "user", "session_id": OTHER if what == "foreign" else MAIN, "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"c{n}", "content": "timed out" if lost else result["content"],
                 "is_error": lost or result["isError"]}]}}

        def act(turn, packet):
            if turn > 1:
                return signs["next"] if turn == 2 else []
            done = len(self.client.answers)
            if packet:
                self.assertIn(f"REPORT-{done - 1}", str(packet))
                signs[calls[done - 1][0]].append(sign(done - 1, packet))
            return [*([] if done or who != "codex" else [BORN]), ask(done), WAIT] if done < len(calls) else signs["now"]

        result = self.play(who, act)
        self.assertTrue(result.ok, result)
        self.assertEqual(self.stage.owed, [])
        self.assertEqual(sum("Follow up" in text for text in self.client.prompts), 1)
        return [sum(text.count(f"REPORT-{n}") for text in self.client.prompts) for n in range(len(calls))]


WAIT = {}  # the client waits for our reply
BORN = {"method": "item/completed", "params": {"threadId": MAIN, "turnId": "t1", "item": {
    "type": "subAgentActivity", "id": "a", "kind": "interacted", "agentThreadId": CHILD}}}  # a subagent of Codex, not at work now


class Reports(Turn):
    PROOF = {"codex": ("report", "failed"), "claude": ("report", "failed", "notice")}
    NONE = {"codex": ("replaced", "unclear", "foreign", "child"), "claude": ("replaced", "foreign")}

    def test_only_a_sign_with_its_number_counts_whenever_it_comes(self):
        for who in self.PROOF:
            kinds = [(when, what) for when in ("now", "next") for what in (*self.PROOF[who], *self.NONE[who])] + [("never", "report")]
            again = {kind: int(kind[0] == "never" or kind[1] in self.NONE[who]) for kind in kinds}
            for calls in (*product(kinds), *product(kinds, repeat=2)):  # alone, and next to every other one
                with self.subTest(who, calls=calls):
                    self.assertEqual(self.reports(who, *calls), [again[kind] for kind in calls])


class Questions(Turn):
    def ask(self, who, when, sender=MAIN, sign_from=None):
        """How often the answer went out once more, and in how many messages everything was done."""
        resolved = {"method": "serverRequest/resolved", "params": {"threadId": sign_from or sender, "requestId": "q"}}
        shown = {"type": "user", "session_id": MAIN, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "q1", "content": "Bold"}]}}
        sign = resolved if who == "codex" else shown

        def codex(method, **params):
            return {"method": method, "params": {"threadId": CHILD, **params}}

        def act(turn, packet):
            if turn == 2:
                return [sign] if when == "next" else []
            if turn > 2:
                return []
            if packet:
                self.assertIn("Bold", str(packet))
                over = [codex("turn/completed", turn={"id": "k", "status": "completed"})] if sender != MAIN and who == "codex" else []
                return [*([sign] if when == "now" else []), *over]
            if who == "claude":
                return [{"type": "control_request", "request_id": "r", "session_id": MAIN, "request": {
                    "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "tool_use_id": "q1",
                    "input": {"questions": [{"question": "Which style?", "options": [{"label": "Bold"}, {"label": "Plain"}]}]}}}, WAIT]
            return [BORN, *([codex("turn/started", turn={"id": "k"})] if sender != MAIN else []),
                    {"id": "q", "method": "item/tool/requestUserInput", "params": {
                        "threadId": sender, "turnId": "t1" if sender == MAIN else "k", "itemId": "i", "questions": [
                            {"id": "s", "question": "Which style?", "options": [{"label": "Bold"}, {"label": "Plain"}]}]}}, WAIT]

        self.assertTrue(self.play(who, act).ok)
        self.assertEqual(self.stage.owed, [])
        return sum(text.count("Bold") for text in self.client.prompts), len(self.client.prompts)

    def test_an_answer_goes_out_again_only_without_a_sign(self):
        for who, sender in (("codex", MAIN), ("codex", CHILD), ("claude", MAIN)):
            for when, again in (("now", 0), ("next", 1), ("never", 1)):  # with the next message, before the sign comes
                with self.subTest(who, sender=sender, when=when):
                    self.assertEqual(self.ask(who, when, sender), (again, 2))
        for sender, sign_from in ((MAIN, CHILD), (MAIN, OTHER), (CHILD, MAIN), (CHILD, OTHER)):
            with self.subTest("the same number in another thread", sender=sender, sign_from=sign_from):
                self.assertEqual(self.ask("codex", "now", sender, sign_from), (1, 2))


class ReadOnly(unittest.TestCase):
    """Claude asks before it calls a tool in a read-only chat, also for the tools that Nexus allowed when it started."""

    def setUp(self):
        cfg = config.defaults()
        for provider in ("claude", "codex"):
            cfg["providers"][provider]["enabled"] = True
        for role in team.READ_ONLY:
            team.set_helper(cfg, role, provider="codex", policy="always")
        stage = NS(kind="chat", write=False, provider="claude", model=None, effort=None, web=False)
        tools = tuple(team.tools(cfg, ["claude", "codex"], "claude", write=False))
        with mock.patch.object(lead, "Pipe"):
            self.worker = lead.LeadWorker(stage, ".", ["fake"], {"id": MAIN}, lead.Lead("read", tools=tools), None)
        self.asked = []
        self.clock = NS(ask=lambda request: self.asked.append(request.title))

    def answer(self, name, args, session=MAIN, **more):
        event = {"type": "control_request", "request_id": "r", "session_id": session, "request": {
            "subtype": "can_use_tool", "tool_name": name, "tool_use_id": "u", "input": args, **more}}
        reply = self.worker.control(event, self.clock)["response"]["response"]
        self.assertEqual(reply["toolUseID"], "u")
        return reply

    def test_our_own_tools_go_through_and_nothing_else(self):
        call = {"parts": [{"role": "review", "task": "Check the plan", "files": []}]}
        for name, args in (("mcp__nexus__delegate", call), ("mcp__nexus__collect", {})):
            self.assertEqual(self.answer(name, args), {"behavior": "allow", "updatedInput": args, "toolUseID": "u"})
        for name, args, more in (("Write", {"file_path": "a.txt", "content": "x"}, {}), ("Bash", {"command": "x"}, {}),
                                 ("mcp__other__delegate", call, {}), ("mcp__nexus__else", {}, {}), ("mcp__nexus__delegate", None, {}),
                                 ("mcp__nexus__delegate", call, {"session": OTHER}), ("mcp__nexus__delegate", call, {"agent_id": "a"})):
            with self.subTest(name, **more):
                self.assertEqual(self.answer(name, args, **more)["behavior"], "deny")
        self.assertEqual(self.asked, [])

    def test_nobody_is_said_to_have_declined_what_nobody_was_asked(self):
        said = self.answer("Write", {"file_path": "a.txt", "content": "x"})["message"]
        self.assertNotIn("did not approve", said)
        self.assertIn("read-only", said)
        self.assertTrue(steps._REFUSED.match(said))  # the window still shows the step as declined
        self.worker.stage.write = True
        self.assertEqual(self.answer("Write", {"file_path": "a.txt", "content": "x"})["message"], approvals.DECLINED)
        self.assertEqual(self.asked, ["Write"])


class Tokens(unittest.TestCase):
    """A subagent of Codex tells its total so far. That may start again at zero, come twice, late, or not at all."""

    def used(self, events):
        rpc, col = codex_rpc.Codex(NS(remote=MAIN)), providers.Collector("codex")
        rpc.children[CHILD] = codex_rpc.Child(True)

        def turn(prompt, clock, col):
            for number, total, last in events:
                turn = f"t{number}"
                if total == "start":
                    method, params = "turn/started", {"turn": {"id": turn}}
                else:
                    method, params = "thread/tokenUsage/updated", {"turnId": turn, "tokenUsage": total and {
                        "total": {"inputTokens": total}, "last": {"inputTokens": last}}}
                rpc.child_event({"method": method, "params": {"threadId": CHILD, **params}}, col)
            rpc.child_event({"method": "turn/completed", "params": {"threadId": CHILD, "turn": {"id": f"t{events[-1][0]}"}}}, col)

        with mock.patch.object(rpc, "_turn", turn):
            rpc.turn("", None, col)
        return col.usage.get("own")

    @staticmethod
    def in_order(events, turn):
        """The turn's own totals keep their order, whatever comes in between."""
        own = iter(sorted((e for e in events if e[0] == turn and e[1]), key=lambda e: e[1]))
        return [next(own) if e[0] == turn and e[1] else e for e in events]

    def test_what_was_counted_is_never_counted_again_and_nothing_is_left_out(self):
        rng = random.Random(1847)
        for case in range(3000):
            events, told, total, heard, expected, held = [], [], 0, 0, 0, None
            for turn in range(rng.randint(1, 5)):
                events.append((turn, "start", None))
                # What came before: repeated, or the last part of the turn before, which nobody had heard yet.
                noise = [*(rng.choices(told, k=rng.randint(0, 2)) if told else ()), *[(turn, None, None)] * rng.randint(0, 1)]
                if held:
                    noise.insert(rng.randint(0, len(noise)), held)
                    expected += held[2]
                # It may count from zero again. That shows only if it is less than what was heard last.
                own, start = [], 0 if heard > 1 and rng.random() < .4 else total
                begin = start
                for part in range(rng.randint(1, 3)):
                    begin += rng.randint(1, min(90, heard - 1) if not start and not part and total else 90)
                    own.append((turn, begin, begin - start))
                total = heard = begin
                expected += begin - start
                told += own
                held = None
                if rng.random() < .3:
                    more = rng.randint(1, 50)
                    held, total = (turn, total + more, more), total + more
                for event in noise:
                    own.insert(rng.randint(0, len(own)), event)
                events += self.in_order(own, turn)
            with self.subTest(case=case):
                self.assertEqual(self.used(events), expected, events)


class Antigravity(unittest.TestCase):
    """It has two fields for what a tool returned, and either one may hold less than the other."""

    def test_a_report_counts_if_one_field_shows_both_of_its_ends(self):
        first, second = "[Report a]\nA\n[End of report a]", "[Report b]\nB\n[End of report b]"
        for raw, content, there in ((first, None, "a"), (None, first, "a"), (first, f"{first}\n{second}", "ab"), (second, first, "ab"),
                                    (first, "[Report b]\nB", "a"), ("", "", "")):
            with self.subTest(raw=raw, content=content):
                made = crew.Crew(".", NS(links={}), None, None, lambda _: None)
                call, rows = bridge.Call("collect", {}, 1), []
                for name in "ab":
                    call.unseen[name] = {f"[Report {name}]", f"[End of report {name}]"}
                    outbox.add(rows, outbox.REPORT, name, name)
                made.handed[call] = list(rows)
                clock = transport.Clock(60, lambda _: None, lambda close: [], owed=rows)
                clock.crew = made
                agy_acp.Antigravity.confirm({"status": "completed", "rawOutput": raw, "content": content and [
                    {"type": "content", "content": {"type": "text", "text": content}}]}, clock)
                self.assertEqual("".join(name for name in "ab" if name not in [row["id"] for row in rows]), there)


if __name__ == "__main__":
    unittest.main()
