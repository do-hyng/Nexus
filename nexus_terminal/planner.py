"""The durable shape of one request. Records written by earlier versions still load."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from .textutil import clip_middle

CHAT = "대화"
# Names a saved record may contain. Earlier versions split a request into typed steps.
KINDS = ("question", "research", "docs", "code", "review")
LEVELS = ("easy", "normal", "hard")
STRATEGIES = ("auto", "economy", "fast", "balanced", "quality")
FINAL_CHECK = "최종 확인"
MAX_REQUEST = 50_000


class PlanError(Exception):
    pass


@dataclass
class Stage:
    role: str
    kind: str
    provider: str
    model: str | None
    effort: str | None
    write: bool = False
    web: bool = False
    only_if_issues: bool = False
    assigned: bool = False  # the user chose this service for the role
    addition: str = ""  # already-approved writer resumed after a review interruption


def uses_full(stage, granted):
    """Full access follows the work into verification, never into web cross-checks."""
    return bool(granted and (stage.write or (
        getattr(stage, "kind", "") == "review" and not stage.web)))


@dataclass
class Plan:
    request: str
    kind: str
    difficulty: str
    strategy: str
    stages: list[Stage]
    notes: list[str] = field(default_factory=list)
    # Questions do not count as completed stages or grant a new permission.
    dialog: list[dict] = field(default_factory=list)
    stop_reason: str = ""
    spent: list[dict] = field(default_factory=list)  # tokens of attempts that did not finish
    progress: str = ""  # how far an attempt came that did not finish, for another main AI

    @property
    def waiting(self):
        if self.dialog and self.dialog[-1]["answer"] is None:
            return self.dialog[-1]
        return None

    @property
    def writes(self) -> bool:
        return any(s.write for s in self.stages)

    def to_dict(self) -> dict:
        data = asdict(self)
        for optional in ("dialog", "stop_reason", "spent", "progress"):
            if not data[optional]:
                data.pop(optional)
        return data


# Marks inside a saved request or summary. The window shows them in the user's language.
ADDED, REPLIED, RESULT = "[Added during the task]", "[The user's answers]", "[Result]"


def add_requests(plan: Plan, index: int, messages: list[str], *, unsent=False) -> None:
    """Extend the request. ``unsent`` text also goes out first when the client continues the turn."""
    addition = "\n\n".join(messages)
    plan.request += f"\n\n{ADDED}\n{addition}"
    if unsent:
        stage = plan.stages[index]
        stage.addition = "\n\n".join(filter(None, (stage.addition, addition)))


_VERDICT = re.compile(r"(?im)^[ \t*`]*NEXUS_VERDICT:[ \t]*(PASS|CHANGES)\b[^\n]*$")


def show_verdict(text: str) -> str:
    """Reviews written by earlier versions end with a control line."""
    return _VERDICT.sub(lambda m: "판정: 통과" if m[1].upper() == "PASS" else "판정: 수정 필요", text)


def remember(history: list[tuple[str, str]], request: str, answer: str) -> list[tuple[str, str]]:
    return (history + [(clip_middle(request, 1000), clip_middle(answer, 2500))])[-4:]


def remember_turn(history, plan, answer):
    # Keep the user's original request separate from model-suggested text.
    if plan.dialog:
        replies = "\n".join(d["answer"] for d in plan.dialog if d["answer"])
        answer = f"{REPLIED}\n{clip_middle(replies, 700)}\n{RESULT}\n{answer}"
    return remember(history, plan.request, answer)
