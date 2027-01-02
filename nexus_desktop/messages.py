"""One chat's unsent messages. The window executes the returned action exactly once."""
from dataclasses import dataclass

from nexus_terminal.planner import MAX_REQUEST


@dataclass
class Messages:
    phase: str = "idle"
    gate: str = "closed"  # before the first checkpoint, open, or closed
    same: bool = True
    compact: bool = False
    question: bool = False  # a set of questions holds delivery until the last reply
    approval: bool = False
    closing: bool = False
    held: tuple[str, ...] = ()  # messages that wait here, in the order they were sent
    early: bool = False
    storing: str = ""
    stopped: bool = False
    retry: bool = False
    missed: bool = False
    handing_over: bool = False

    @property
    def waiting(self):
        """All of them as the one text that starts the next task."""
        return "\n\n".join(self.held)

    @waiting.setter
    def waiting(self, text):
        self.held = (text,) if text else ()

    def begin(self):
        self.gate = "before"
        self.retry = self.stopped = False

    def checkpoint(self, accepting):
        if accepting or self.gate != "before":
            self.gate = "open" if accepting and self.phase == "running" else "closed"
        return self.advance()

    @property
    def for_task(self):
        return self.early or self.missed

    @property
    def can_recall(self):
        return bool(self.waiting and not (self.approval or self.phase == "stopping"))

    @property
    def can_hurry(self):
        return self.route("x", True) == "handover"

    def route(self, text, hurry=False, *, command=False):
        """Also used to describe Enter and Ctrl+Enter without changing anything."""
        if self.closing or self.phase in ("loading", "organizing", "updating", "stopping"):
            return "keep"
        if command:
            return "command"
        if self.approval:
            return "keep"
        interrupt = hurry and self.phase == "running" and not self.storing
        if not text:
            return "handover" if interrupt and self.waiting and not self.early else "keep"
        if self.phase == "idle" and not self.storing:
            return "start"
        if not self.compact and self.same and not self.waiting:
            if self.question:
                return "early"
            if self.gate == "open" and not self.storing:
                return "add"
            if self.gate != "closed":
                return "early"
        if self.early and self.same:
            return "early"
        return "handover" if interrupt else "wait"

    def hint(self, *, changed=False, other=False, permission=False):
        if self.phase == "updating":
            return ""
        route = self.route("x")
        if changed and self.phase in ("planning", "queued"):
            return "reauthorized"
        if permission and self.phase == "running" and self.approval:
            return "permission"
        if route == "keep":
            return "approval" if self.approval else "busy"
        if self.phase in ("planning", "queued"):
            if other:
                return "different"
            if self.phase == "queued":
                return "folder"
        if self.phase == "idle" and self.storing:
            return "queue"
        if route == "wait":
            if not self.can_hurry:
                return "queue"
            if self.compact and self.same and not other:
                return "compact"
            return "access" if permission and not other else "handover"
        return ""

    def enter(self, text, hurry=False, *, command=False):
        action = self.route(text, hurry, command=command)
        if self.phase == "updating" and len(text) > MAX_REQUEST:
            return "long", text
        if action in ("keep", "command"):
            return action, text
        if len(text) > MAX_REQUEST:
            return "long", text
        if action == "add":
            self.storing = text
        if action in ("early", "wait", "handover"):
            before = self.held
            self.held = (*before, text) if text else before
            if len(self.waiting) > MAX_REQUEST:
                self.held = before
                return "long", text
            self.early = action == "early"
            self.missed = False
            self.handing_over = action == "handover"
        return action, text

    def _take(self):
        text, self.waiting, self.early = self.waiting, "", False
        self.missed = False
        return text

    def recall(self, *, abort=False):
        return ("return", self._take()) if abort or self.can_recall else ("keep", "")

    def stored(self, outcome, *, unfinished=False):
        text, self.storing = self.storing, ""
        if outcome != "saved":
            self.held = (text, *self.held) if text else self.held
            if (outcome == "error" or self.closing or self.phase == "stopping"
                    or self.stopped or self.retry or unfinished or not self.same
                    or len(self.waiting) > MAX_REQUEST):
                return "return", self._take()
            # The inbox closed before the insert. Wait for the finish callback if it is still due.
            self.early, self.missed = False, True
            self.gate = "closed"
        return self.advance()

    def finish(self, stopped, retry, lost):
        self.stopped = lost or stopped and not self.handing_over
        self.retry = retry
        return self.advance()

    def advance(self):
        if not self.storing:
            if self.phase == "idle":
                back = self.stopped or self.closing or self.for_task and (self.retry or not self.same)
                self.handing_over = False
                if self.waiting:
                    return ("return" if back else "start"), self._take()
            elif (self.gate == "open" and self.phase == "running" and self.early
                  and not self.question and not self.approval and not self.closing):
                # One at a time, so that each stays a message of its own.
                self.storing, *rest = self.held
                self.held, self.early = tuple(rest), bool(rest)
                return "add", self.storing
        return "keep", ""
