"""The turns of a native Codex subagent can report their results out of order."""
from __future__ import annotations

from dataclasses import dataclass

from .sessions import digest


def tag(value):
    """Keep identifiers opaque and fixed-size, including when different parents reuse an item ID."""
    return digest(ascii(value)) if value is not None else None


@dataclass(frozen=True, slots=True)
class ChildFact:
    sequence: int
    main: int
    kind: str
    thread: str
    turn: str | None
    item: str | None


class Child:
    """Only the open turn can ask. Files and usage can still arrive after it closes."""

    def __init__(self, new):
        self.total = {}
        self.resumed = not new  # a resumed thread has already used some of its total
        self.counts = {}  # each turn keeps its own reference to the counter that was active then
        self.before_reset = {}
        self.reset_turn = None
        self.begin_main()
        self.busy = self.worked = self.starting = new

    def begin_main(self):
        self.turn = None
        self.completed = None  # only an explicit verdict on this child's latest work
        self.busy = self.worked = self.told = self.starting = False
        self.pending = {}  # original wire IDs and details needed for approval, only while active
        self.current = set()
        self.notices = set()
        self.files = {}  # (turn, item) -> still waiting for its result
        self.reports = {}
        # Only the turn that reset the shared counter can replay an older high above its new baseline.
        if self.reset_turn:
            self.before_reset = {self.reset_turn: self.before_reset[self.reset_turn]}

    def active(self, fact):
        return self.busy and self.turn is not None and fact.turn == tag(self.turn)

    def lifecycle(self, fact, turn, *, completed=None):
        if fact.kind == "active":
            # An idle announcement can precede the first turn. Only the new child
            # can resume this wait. No turn ID means no permission to ask yet.
            if self.starting and turn is None:
                self.busy = True
            return
        if fact.kind == "turn-start":
            if fact.turn in self.counts:
                return  # even a completion received before its start keeps the turn closed
            self.counts[fact.turn] = self.total
            self.current.add(fact.turn)
            self.turn, self.busy, self.worked, self.told = turn, True, True, False
            self.completed = None
        elif fact.kind == "parent-end":
            if fact.item:
                if fact.item in self.notices:
                    return  # both halves of one parent item may announce the same end
                self.notices.add(fact.item)
            self.busy = False
            if self.completed is None:
                self.completed = completed
        elif fact.kind in ("idle", "systemError", "notLoaded") and turn not in (None, self.turn):
            return  # a tagged status cannot end the wait before we know the child's turn
        else:
            if fact.kind == "turn-end" and fact.turn and fact.turn not in self.counts:
                self.counts[fact.turn] = self.total
                if self.worked and not self.turn:
                    self.current.add(fact.turn)
                    self.turn = turn
            if turn and self.turn and turn != self.turn:
                return
            if fact.kind == "turn-end" and turn and completed is not None:
                self.completed = completed  # the child's own verdict takes precedence
            self.busy = False
        if fact.kind != "idle":
            self.starting = False
        self.pending.clear()

    def item(self, fact, item):
        """A late result consumes its own open change once, without touching the current approval."""
        live = self.active(fact)
        key = fact.turn, fact.item
        if fact.kind == "file-end":
            if not self.files.get(key, live):  # live edits sometimes arrive without a start
                return False
            self.files[key] = False
        elif not live:
            return False
        elif fact.kind == "file-start":
            # A revised patch must refresh both the open step and the approval details.
            if key in self.files and (not self.files[key] or self.pending.get(item["id"]) == item):
                return False
            self.files[key] = True
        if live:
            if fact.kind in ("file-start", "command-start"):
                self.pending[item["id"]] = item
            else:
                self.pending.pop(item["id"], None)
        return True

    def usage(self, fact, total, last):
        """Only a new snapshot can reset a live counter. The last part can distinguish equal totals."""
        turn = fact.turn
        if not total or turn not in self.counts:
            return
        report = tuple(part.get(k) for part in (total, last) for k in ("input", "cached", "output"))
        if report in self.before_reset.get(turn, ()) or report in self.reports.get(turn, ()):
            return
        if self.resumed:
            self.total.update({k: max(0, v - last.get(k, v)) for k, v in total.items()})
            self.resumed = False
        known = self.counts[turn]
        if turn == tag(self.turn):
            # Its first reading can arrive after completion. Subsequent late readings cannot reset it.
            if (self.busy or not self.told) and any(v < known.get(k, 0) for k, v in total.items()):
                self.reset_turn = turn
                self.before_reset.setdefault(turn, set()).update(self.reports.pop(turn, ()))
                known = self.counts[turn] = self.total = {}
            self.told = True
        # Earlier prompts can advance their own baseline without charging the current prompt.
        more = {k: max(0, v - known.get(k, 0)) for k, v in total.items()}
        known.update({k: known.get(k, 0) + v for k, v in more.items()})
        if turn in self.current:
            self.reports.setdefault(turn, set()).add(report)
            return more
