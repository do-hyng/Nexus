"""A clarification is a user message, never an approval or an executed tool."""
from __future__ import annotations

from dataclasses import dataclass

from nexus_terminal.textutil import clip_middle


@dataclass(frozen=True)
class Choices:
    intro: str
    items: tuple[str, ...]
    tail: str


def legacy(pending):
    """Saved by a version with fixed steps, or one that ended a turn to ask. Neither can resume here."""
    if not pending:
        return False
    plan, _, _ = pending
    return len(plan.stages) != 1 or plan.stages[0].kind != "chat" or bool(plan.waiting)


def transcript(plan, results):
    """Rebuild the conversation without adding incomplete steps to the review input."""
    answers, events = [], []
    at = 0
    for item in plan.dialog:
        answers.extend(results[at:item["at"]])
        at = item["at"]
        answers.append(item["question"])
        if "display_events" in item:
            # This is a snapshot through the question, before the user's
            # reply. It is never included in context() or a model handoff.
            events = list(item["display_events"])
        if item["answer"] is not None:
            events.append((len(answers), "", item["answer"]))
    answers.extend(results[at:])
    return answers, events


def original_request(plan):
    return next((d["display_request"] for d in reversed(plan.dialog) if d.get("display_request")), plan.request)


def context(dialog):
    """Restate answers given before an interruption, for a client that may not have saved them."""
    exchanges = [f'질문: {d["question"]["text"]}\n사용자 답변: {d["answer"]}' for d in dialog if d["answer"]]
    return "\n\n[진행 중 확인한 내용]\n" + clip_middle("\n\n".join(exchanges), 8000) + "\n"
