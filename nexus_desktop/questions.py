"""A clarification is a user message, never an approval or an executed tool."""
from __future__ import annotations

import re

from nexus_terminal import planner
from nexus_terminal.agy_acp import NOTICES
from nexus_terminal.config import PROVIDERS
from . import room
from .locales.interface import ui

# Fixed marks inside saved text and what the window shows instead.
_MARKS = {**planner.OLD_MARKS, **NOTICES}
_MARK = re.compile("^(?:" + "|".join(map(re.escape, (*_MARKS, *_MARKS.values()))) + ")$", re.M)
_LEFT_OUT = re.compile(r"^…\[(?:가운데 (\d+)자 생략|(\d+) characters left out)\]…$", re.M)


def legacy(pending):
    """Saved by a version with fixed steps, or one that ended a turn to ask. Neither can resume here."""
    if not pending:
        return False
    plan, _, _ = pending
    return len(plan.stages) != 1 or plan.stages[0].kind != "chat" or bool(plan.waiting)


def transcript(plan, results, kept=()):
    """Rebuild the conversation without adding incomplete steps to the review input."""
    answers, events = [], list(kept)
    # A crash can leave the full record at an earlier answer than the saved plan.
    # Add only replies to later questions. Two different questions can have identical replies.
    replied = {e[0] for e in events if isinstance(e, (list, tuple)) and len(e) == 3 and e[1] == "" and type(e[0]) is int}
    at = 0
    for item in plan.dialog:
        answers.extend(results[at:item["at"]])
        at = item["at"]
        question = item["question"]
        # The next user message can be an addition during a retry, not a reply.
        answers.append(question if item["answer"] else dict(question, unanswered=True))
        if not kept and "display_events" in item:
            # This is a snapshot through the question, before the user's
            # reply. It is never included in context() or a model handoff.
            events = list(item["display_events"])
        if item["answer"] and len(answers) not in replied:
            events.append((len(answers), "", item["answer"]))
    answers.extend(results[at:])
    if len(plan.stages) == 1 and not any(kind == room.COMPLETE for _, kind, _ in room.events({"events": events})):
        if plan.completed_at and (ordered := _recovery_events(plan)):
            # The saved request owns the additions. Insert references to them, never a second copy.
            return answers, [e for e in events if e[1] != "added"] + ordered
        # Older records kept earlier answers only in the recovery note when full history was off.
        if earlier := plan.completed or room.answer_block(plan.progress)[0]:
            events.extend([(len(answers), plan.stages[0].provider, earlier), (len(answers), room.COMPLETE, {"messages": 1})])
    return answers, events


def _recovery_events(plan):
    """Interleave the bounded excerpts and additions without keeping a full transcript."""
    _, early, later = planner.in_order(plan, include_unanswered=True)
    exchanges = [None] * len(early) + [item for item, _ in later]
    completed = {}
    cursor = previous = 0
    for before, size in plan.completed_at:
        if not previous <= before <= len(exchanges) or not size or cursor + size > len(plan.completed):
            return []
        completed.setdefault(before, []).append(plan.completed[cursor:cursor + size])
        previous, cursor = before, cursor + size + 2
    if cursor != len(plan.completed) + 2:
        return []
    events = []
    at = addition = 0
    for n in range(len(exchanges) + 1):
        for text in completed.get(n, ()):
            events.extend([(at, plan.stages[0].provider, text), (at, room.COMPLETE, {"messages": 1})])
        if n == len(exchanges):
            break
        if exchanges[n] is None:
            events.append((at, "added", addition))
            addition += 1
        else:
            at += 1
    return events


def readable(text, *, request=False, sizes=None, short=False):
    """Saved text as the window shows it. The AIs get the original. In a request the other marks are the user's own words. ``short``: from the short record."""
    if request:
        text = f"\n\n{ui(_MARKS[planner.ADDED])}\n".join(planner.split_request(text, sizes))
    else:
        def show(match):
            mark = _MARKS.get(match[0], match[0])
            # End a Markdown list before the next part of a short record.
            if short and match.start() and mark in planner.OLD_MARKS.values():
                return "\n" + ui(mark)
            return ui(mark)

        text = _MARK.sub(show, text)
    if short:
        text = planner.as_typed(text)
    return _LEFT_OUT.sub(lambda m: ui("…[가운데 {count}자 생략]…", count=m[1] or m[2]), text)


def compacted(turn):
    """0.4.3 kept this as a turn. The client shortened its conversation. If it could not, it said why instead."""
    return turn.get("request") == planner.COMPACT and unanswered(turn)


def unanswered(turn):
    """The AI finished properly but said nothing at all. It may still have changed files, so nothing is repeated."""
    answers = [a for a in turn.get("answers") or () if isinstance(a, dict)]
    start = turn.get("attempt") if isinstance(turn.get("attempt"), int) else 0  # what a failed attempt said before is no answer
    return bool(answers and not turn.get("stopped") and not str(answers[-1].get("text") or "").strip()
                and not answers[-1].get("denials")
                and not any(len(e) == 3 and e[1] in PROVIDERS for e in (turn.get("events") or ())[start:]))


def original_request(plan):
    return next((d["display_request"] for d in reversed(plan.dialog) if d.get("display_request")), plan.request)


def restated(plan):
    """The request with everything the user said since, in order, for a client that may not have saved it."""
    first, early, later = planner.in_order(plan, include_unanswered=True)
    request = first + "".join(f"\n\n{planner.ADDED}\n{text}" for text in early)
    if not later:
        return request
    asked = iter(planner.cut([item["question"]["text"] for item, _ in later if item], 3000))
    said = []
    for item, text in later:
        if not item:
            said.append(f"Added during the task: {text}")
        elif text:
            said.append(f"Question: {next(asked)}\nThe user answered: {text}")
        else:
            said.append(f"Unanswered question: {next(asked)}")
    return f"{request}\n\n[Settled during the task]\n" + "\n\n".join(said) + "\n"
