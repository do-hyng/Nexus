"""Finite chat decisions, independent of the window and of elapsed time."""
from collections import deque
from copy import copy
from itertools import product
from unittest import TestCase

from nexus_desktop.messages import Messages
from nexus_terminal.planner import MAX_REQUEST


# Entries are Enter, Ctrl+Enter with text, Ctrl+Enter without text.
KEYS = {
    "blocked": ("keep", "keep", "keep"),
    "free": ("start", "start", "keep"),
    "ready": ("add", "add", "keep"),
    "before": ("early", "early", "keep"),
    "later": ("wait", "wait", "keep"),
    "can stop": ("wait", "handover", "keep"),
    "can stop with queue": ("wait", "handover", "handover"),
}


def keys(m):
    if m.phase in ("loading", "stopping", "organizing", "updating") or m.approval or m.closing:
        return KEYS["blocked"]
    if m.phase == "idle" and not m.storing:
        return KEYS["free"]
    if not m.compact and m.same and (not m.waiting or m.early):
        if m.phase == "running" and m.gate == "open" and not m.storing and not m.waiting and not m.question:
            return KEYS["ready"]
        if m.question or m.early or m.gate == "before" or (m.storing and m.gate == "open"):
            return KEYS["before"]
    if m.phase != "running" or m.storing:
        return KEYS["later"]
    return KEYS["can stop with queue" if m.waiting and not m.early else "can stop"]


class Decisions(TestCase):
    def test_every_reachable_interleaving(self):
        # Fold identical states, including cycles of changing settings and opening cards.
        todo = deque([(Messages(), 0)])
        seen = set()
        actions = set()
        while todo:
            m, n = todo.popleft()
            key = tuple(vars(m).items()), n
            if key in seen:
                continue
            seen.add(key)
            expected = keys(m)
            actual = tuple(m.route(text, hurry) for text, hurry in (("x", False), ("x", True), ("", True)))
            self.assertEqual(actual, expected, key)
            self.assertEqual(m.can_hurry, "handover" in expected)
            self.assertEqual(m.can_recall, bool(m.waiting and not (m.approval or m.phase == "stopping")))
            self.assertEqual(m.hint() in ("handover", "access"), "handover" in expected)
            if m.phase == "running" and m.approval:
                self.assertEqual(m.hint(permission=True), "permission")
            if m.phase in ("running", "planning", "queued") and not m.closing:
                self.assertEqual(m.route("/permissions", command=True), "command")
            if m.waiting:
                self.assertEqual(m.line() in ("handover", "compact"), expected[2] == "handover")
                self.assertEqual(m.line() in ("pending", "returning"), not m.can_recall)
                self.assertEqual(m.line() == "returning", m.phase == "stopping" and not m.handing_over)
                self.assertEqual(m.for_task, m.early or m.missed)
            self.assertEqual(m.button() == "stop", m.phase in ("planning", "queued", "running", "stopping"))
            before = [s for s in (*m.storing.split("\n\n"), *m.waiting.split("\n\n")) if s]

            def step(event, text="", **changes):
                after = copy(m)
                for k, v in changes.items():
                    setattr(after, k, v)
                sent = []
                if event in ("enter", "ctrl"):
                    action, words = after.enter(text, event == "ctrl")
                    self.assertEqual(action, expected[0 if event == "enter" else 1 if text else 2])
                    if action == "handover":
                        after.phase = "stopping"
                elif event == "end":
                    stopped = m.phase == "stopping"
                    action, words = after.finish(stopped, after.retry, False)
                    if m.waiting and not m.storing:
                        back = (m.closing or stopped and not m.handing_over
                                or (m.early or m.missed) and (after.retry or not after.same))
                        self.assertEqual(action, "return" if back else "start")
                elif event == "checkpoint":
                    after.gate = m.gate
                    action, words = after.checkpoint(changes["gate"] == "open")
                elif event == "recall":
                    action, words = after.recall()
                elif event in ("saved", "closed", "error"):
                    if event == "saved":
                        sent.extend(m.storing.split("\n\n"))
                    action, words = after.stored(event)
                else:
                    action, words = after.advance()
                actions.add(action)
                if action in ("start", "return", "keep"):
                    sent += words.split("\n\n") if words else []
                if action == "add":
                    self.assertEqual(words, after.storing)
                left = [s for s in (*after.storing.split("\n\n"), *after.waiting.split("\n\n")) if s]
                if event == "recall" or text and action == "keep":
                    self.assertEqual(left + sent, before + ([text] if text else []))
                else:
                    self.assertEqual(sent + left, before + ([text] if text else []))
                if after.phase == "idle" and not after.storing:
                    self.assertFalse(left)
                if action == "start":
                    self.assertFalse(after.closing or after.stopped and event not in ("ctrl", "enter"))
                    after.begin()
                    after.same, after.compact, after.phase = True, False, "planning"
                todo.append((after, n + bool(text)))

            if n < 3:
                for event in ("enter", "ctrl"):
                    for token in set("A" + "ABC"[n]):
                        step(event, token)
            step("ctrl")
            if m.can_recall:
                step("recall")
            if m.storing:
                for event in ("saved", "closed", "error"):
                    step(event)
            if m.phase == "idle":
                if not m.storing and not n:
                    for state in ("loading", "organizing", "updating"):
                        step("busy", phase=state)
                    step("compact", compact=True, phase="planning", gate="before")
            elif m.phase in ("planning", "queued", "running"):
                step("settings", same=not m.same)
                step("stop", phase="stopping", stopped=True, question=False, approval=False)
                step("close", phase="stopping", closing=True, question=False, approval=False)
                step("card", approval=not m.approval)
                if m.approval:
                    continue
                if m.phase != "running":
                    step("abort", phase="idle", gate="closed", stopped=True)
                if m.phase == "planning":
                    step("queue", phase="queued")
                if m.phase != "running":
                    step("run", phase="running")
                elif not m.compact:
                    if m.question:
                        step("withdraw", question=False, gate="closed")
                    else:
                        step("question", question=True, gate="before")
                        for gate in ("open", "closed"):
                            step("checkpoint", gate=gate)
            if m.phase in ("running", "stopping"):
                for retry in (False, True):
                    step("end", phase="idle", gate="closed", question=False, approval=False, retry=retry, compact=False)
        self.assertGreater(len(seen), 300)
        self.assertEqual(actions, {"add", "start", "wait", "early", "handover", "keep", "return"})

    def test_the_result_owns_the_decision_in_both_callback_orders(self):
        for event, late, retry, stop, same in product(("closed", "error", "saved"), *[(False, True)] * 4):
            m = Messages(phase="running", gate="open")
            m.enter("same")
            m.enter("same")
            m.gate = "closed"
            m.same = same
            m.stopped = stop
            if late:
                m.phase, m.retry = "idle", retry
                self.assertEqual(m.advance(), ("keep", ""))
            action, words = m.stored(event)
            if not late and action != "return":
                m.phase, m.retry = "idle", retry
                action, words = m.advance()
            back = stop or retry or event == "error" or not same
            self.assertEqual(action, "return" if back else "start")
            self.assertEqual(words, "same" if event == "saved" else "same\n\nsame")

    def test_a_missed_or_early_addition_cannot_be_redirected_by_a_picker(self):
        for early, joined in product((True, False), repeat=2):
            m = Messages(phase="running", gate="before" if early else "open")
            self.assertEqual(m.enter("A")[0], "early" if early else "add")
            if not early:
                self.assertEqual(m.stored("closed"), ("keep", ""))
            m.same = False
            if joined:
                self.assertEqual(m.enter("B")[0], "wait")
            m.phase = "idle"
            self.assertEqual(m.finish(False, False, False),
                             ("start", "A\n\nB") if joined else ("return", "A"))

    def test_protection_length_and_retry(self):
        m = Messages(phase="running")
        for hurry, text in product((False, True), ("", "/permissions")):
            m.question = True
            self.assertEqual(m.hint(), "follow")
            self.assertEqual(m.enter(text, hurry, command=True), ("command", text))
        m.question, m.same = False, False
        self.assertEqual(m.enter("A")[0], "wait")
        self.assertEqual(m.enter("B" * MAX_REQUEST, True)[0], "long")
        self.assertEqual(m.waiting, "A")
        m.phase, m.retry = "idle", True
        self.assertEqual(m.advance(), ("start", "A"))
