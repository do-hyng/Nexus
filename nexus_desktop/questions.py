"""A clarification is a user message, never an approval or an executed tool."""
from __future__ import annotations

from dataclasses import dataclass
import re

from nexus_terminal import planner
from nexus_terminal.agy_acp import DECLINED, DECLINED_SHOWN
from nexus_terminal.config import PROVIDERS
from nexus_terminal.providers import LABELS
from nexus_terminal.textutil import clip_middle, one_line
from .locales.interface import ui

# Fixed marks inside saved text and what the window shows instead. Versions before 0.2.5 saved the Korean ones.
_MARKS = {planner.ADDED: "[작업 중 추가 요청]", planner.REPLIED: "[사용자 답변]", planner.RESULT: "[결과]",
          DECLINED: DECLINED_SHOWN}
_MARK = re.compile("^(?:" + "|".join(map(re.escape, (*_MARKS, *_MARKS.values()))) + ")$", re.M)
_LEFT_OUT = re.compile(r"^…\[(?:가운데 (\d+)자 생략|(\d+) characters left out)\]…$", re.M)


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


def readable(text, *, request=False):
    """Saved text as the window shows it. The AIs get the original. In a request the other marks are the user's own words."""
    shown = lambda m: m[0] if request and m[0] not in (planner.ADDED, _MARKS[planner.ADDED]) else ui(_MARKS.get(m[0], m[0]))  # noqa: E731
    text = _MARK.sub(shown, text)
    return _LEFT_OUT.sub(lambda m: ui("…[가운데 {count}자 생략]…", count=m[1] or m[2]), text)


def unanswered(turn):
    """The AI finished properly but said nothing at all. It may still have changed files, so nothing is repeated."""
    answers = [a for a in turn.get("answers") or () if isinstance(a, dict)]
    start = turn.get("attempt") if isinstance(turn.get("attempt"), int) else 0  # what a failed attempt said before is no answer
    return bool(answers and not turn.get("stopped") and not str(answers[-1].get("text") or "").strip()
                and not answers[-1].get("denials")
                and not any(len(e) == 3 and e[1] in PROVIDERS for e in (turn.get("events") or ())[start:]))


def settled(dialog):
    """Answers the user gave to an AI's questions, for a record that keeps no conversation."""
    return "\n".join(f'{who_asked(d)} asked: {one_line(d["question"]["text"], 300)}\nThe user answered: {one_line(d["answer"], 300)}'
                     for d in dialog if d["answer"])


def who_asked(item):
    return LABELS.get(item["question"].get("provider"), "AI")


def original_request(plan):
    return next((d["display_request"] for d in reversed(plan.dialog) if d.get("display_request")), plan.request)


def context(dialog):
    """Restate answers given before an interruption, for a client that may not have saved them."""
    exchanges = [f'Question: {d["question"]["text"]}\nThe user answered: {d["answer"]}' for d in dialog if d["answer"]]
    return "\n\n[Settled during the task]\n" + clip_middle("\n\n".join(exchanges), 8000) + "\n"
