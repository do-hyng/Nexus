"""What another AI did in this chat, for the main AI that takes over.

Each client only knows its own conversation. When the user picks another main AI,
the new one gets the turns it missed: the newest in detail, older ones in short.
The files themselves are in the folder, so only their names travel.
"""
from __future__ import annotations

from nexus_terminal import outbox
from nexus_terminal.agy_acp import NOTICES
from nexus_terminal.config import PROVIDERS
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import PLAN, restored
from nexus_terminal.team import HELPERS, OWN_WORK
from nexus_terminal.planner import as_typed, placed, split_answer, split_request
from nexus_terminal.textutil import clip_middle, cut, fair_limit, one_line
from .locales.notifications import english
from .questions import unanswered

BUDGET = 16_500  # characters for all missed turns together
SIZES = ((2_000, 3_500), *((800, 1_500),) * 3)  # request and answer, newest first
OLDER = (250, 350)
FOLLOW_UPS = 30  # the newest messages sent during one task
FILES = 40
SHORT = 80  # a message up to this length keeps all of its words
HEAD = ("[Summary of the conversation so far, for reference]\nOther AIs did this work in the same conversation. Take it over as if you "
        "had been there from the start. This request may continue the remaining work, correct or redirect it, ask a question or be "
        "about something else entirely: judge what it means in this light. Do not repeat what is done, and read the files you need "
        "again as they are now. Answer in the language of this request, or of the user's earlier messages if it has none.")
COMPLETE = "complete"  # an event: the last messages before it were a whole answer, although the turn went on after it
HELD = "(in full outside this summary)"  # words the client has not received yet travel on their own, uncut
_STATES = {"done": "done", "active": "in progress", "failed": "failed"}
# Records name a role in Korean, the way the window does.
_ROLES = {**{name: kind for kind, name in HELPERS.items()}, OWN_WORK: "review (also wrote some of it)"}


class Held:
    """What an AI gets in full beside the summary of a turn: known by its number there, or by its words if an older version noted none."""
    def __init__(self, rows=()):
        self.numbers, self.texts = set(), []
        for row in rows:
            number = outbox.place(row)[1]
            if number is not None:
                self.numbers.add(number)
            elif row["kind"] != outbox.REPORT:
                self.texts.append(row["text"].rpartition(outbox.ANSWERED)[2] if row["kind"] == outbox.ANSWER else row["text"])

    def shown(self, number, text):
        """What the summary says for these words of the user."""
        if number not in self.numbers:
            if text not in self.texts:
                return text
            self.texts.remove(text)  # the same words may have been said twice
        return HELD


def _events(turn, kind):
    """Records of one kind. A turn from another version may hold anything."""
    for event in turn.get("events") or ():
        if len(event) == 3 and event[1] == kind:
            yield event[2]


def _said(answer):
    """An answer in the AI's own words. The one Nexus writes itself was stored in the language of the window."""
    text = str(answer["text"])
    return next((said for said, shown in NOTICES.items() if text in (shown, english(shown))), text)


def _names(files):
    files = list(dict.fromkeys(f for f in files if isinstance(f, str)))
    return ", ".join(files[:FILES]) + (f" and {len(files) - FILES} more" if len(files) > FILES else "")


def _helper(data):
    who = f"{LABELS.get(data.get('provider'), '')} · {_ROLES.get(data.get('role'), data.get('role', ''))}"
    state = "done, but some actions were blocked" if data.get("state") == "limited" else "done" if data.get("ok") else "not started" if data.get("waiting") else "not finished"
    task = one_line(str(data.get("task") or ""), 200)
    return f"- {who}: {state}" + (f" · {task}" if task else "")


def _messages(turn):
    """What the main AI wrote besides its last answer: (whole answers, notes on the way)."""
    whole, notes = [], []
    for event in turn.get("events") or ():
        if len(event) != 3:
            continue
        if event[1] in PROVIDERS and isinstance(event[2], str):
            notes.append(event[2])
        elif event[1] == COMPLETE and notes:
            count = event[2].get("messages") if isinstance(event[2], dict) else 1
            count = count if type(count) is int and 0 < count <= len(notes) else 1
            whole.append("\n\n".join(notes[-count:]))
            del notes[-count:]
    return whole, notes


def progress(turn, size=1_800):
    """What a turn left behind, apart from its last answer: earlier ones, files, helpers and, without an answer, how far it came."""
    helpers = [h for h in _events(turn, "helper") if isinstance(h, dict)]
    files = [f for a in turn.get("answers") or () if isinstance(a, dict) for f in a.get("files") or ()]
    files += [*(turn.get("files") or ()), *(f for h in helpers for f in h.get("changed") or ())]
    lines = []
    answers = [a for a in turn.get("answers") or () if isinstance(a, dict)]
    whole, said = _messages(turn)
    if whole:
        lines.append("Complete answers it had given before that:\n" + "\n\n".join(cut(whole, size)))
    if turn.get("stopped") or answers and not str(answers[-1].get("text") or "").strip():
        if said:
            lines.append("Last progress:\n" + clip_middle("\n".join(said[-3:]), min(size, 1_800) // (2 if whole else 1)))
        plans = [s for d in _events(turn, "step") if isinstance(d, dict) and not d.get("helper")
                 and (s := restored(d.get("step"))) and s["kind"] == PLAN and s["items"]]
        if plans:
            lines.append("To-do list:\n" + "\n".join(f"- [{_STATES.get(state, 'open')}] {one_line(text, 160)}"
                                                    for state, text in plans[-1]["items"][:20]))
    if files:
        lines.append("Changed files: " + _names(files))
    if helpers:
        lines.append("Helpers:\n" + "\n".join(_helper(h) for h in helpers[-8:]))
    return "\n".join(lines)


def _replies(text, ask, held, first):
    """What the user said during a task that only a short record is left of, and the rest of that record. ``first``: the number of the first."""
    said, rest = split_answer(text)
    said, rest = [(later, as_typed(question), held.shown(n, as_typed(words)))
                  for n, (later, question, words) in enumerate(said, first)], as_typed(rest)
    lines = [f"({len(said) - FOLLOW_UPS} earlier messages left out)"] if len(said) > FOLLOW_UPS else []
    said = said[-FOLLOW_UPS:]
    each = max(SHORT, fair_limit([words for *_, words in said], ask * 2))
    for later, question, words in said:
        if question:
            lines.append("AI asked: " + one_line(question, min(120, ask // 4)))
        lines.append(("Added during the task: " if later else "The user answered: ") + clip_middle(words, each))
    return lines, rest


def _turn(turn, sizes, held):
    ask, reply = sizes
    answers = [a if isinstance(a, dict) else {} for a in turn.get("answers") or ()]
    who = next((LABELS[p] for p in (turn.get("provider"), *(a.get("provider") for a in reversed(answers))) if p in LABELS), "")
    events = [(e[0] if e[0] in range(len(answers)) else len(answers), e[2])
              for e in turn.get("events") or () if len(e) == 3 and e[1] == "" and isinstance(e[2], str)]
    # A question from the AI is an answer that the user replied to. The words that follow it are the reply.
    asked = [bool(a.get("asked")) or any(place == at + 1 for place, _ in events) for at, a in enumerate(answers)]
    # The request of a task that failed, or that only a short record is left of, holds later messages as well.
    request, *added = split_request(str(turn.get("request", "")), turn.get("sizes"))
    if turn.get("short"):
        request, *added = map(as_typed, (request, *added))
    known = turn.get("added") if isinstance(turn.get("added"), list) else []
    places = placed(len(added), [p for p in known if type(p) is int], sum(asked))
    said = []
    for at in range(len(answers) + 1):
        words = [text for place, text in events if place == at]
        replies = 1 if at and asked[at - 1] else 0
        said += [(at, text) for text in (*words[:replies], *(t for t, p in zip(added, places) if p == at), *words[replies:])]
    said = [(at, held.shown(n, text)) for n, (at, text) in enumerate(said, 1)]
    after = len(said) + 1
    lines = ["User: " + clip_middle(held.shown(0, request), ask)]
    if len(said) > FOLLOW_UPS:
        lines.append(f"({len(said) - FOLLOW_UPS} earlier messages left out)")
        said = said[-FOLLOW_UPS:]
    each = max(SHORT, fair_limit([text for _, text in said], ask * 2))
    short = reply // 3 // max(1, len(answers) - 1)
    for at in range(len(answers) + 1):
        for n, text in enumerate(text for place, text in said if place == at):
            lines.append(("The user answered: " if at and asked[at - 1] and not n else "Added during the task: ") + clip_middle(text, each))
        if at < len(answers) and answers[at].get("text"):
            replies, text = _replies(_said(answers[at]), ask, held, after) if answers[at].get("role") == "저장된 요약" else ([], _said(answers[at]))
            lines += replies
            if text:
                lines.append(f"{who or 'AI'} {'asked' if asked[at] else 'answered'}: "
                             + clip_middle(text, reply - short * (len(answers) - 1) if at == len(answers) - 1 else short))
            else:
                lines.append(f"Status: {who or 'the AI'} finished without an answer")
    left = str(turn.get("progress") or "")
    if turn.get("stopped") and not answers:  # a short record holds the replies as well
        replies, left = _replies(left, ask, held, after)
        lines += replies
    if turn.get("stopped"):
        reason = "stopped by the user" if turn.get("by_user") else one_line(english(str(turn.get("stop_reason") or "")), 200)
        lines.append(f"Status: {who + ' was' if who else 'the task was'} cut off before the end" + (f" ({reason})" if reason else ""))
    elif unanswered(turn):
        lines.append(f"Status: {who or 'the AI'} finished without an answer")
    lines.append(clip_middle(left.strip() or progress(turn, reply // 2), reply))
    return "\n".join(filter(None, lines))


def recap(turns, missed, held=()):
    """The turns that were missed, oldest first, within a fixed size. Not all of them may still be on record.

    ``held``: for each turn, the entries that the client gets in full beside this summary."""
    parts, left = [], BUDGET
    for n, turn in enumerate(reversed(turns)):
        text = _turn(turn, SIZES[n] if n < len(SIZES) else OLDER, Held(held[-1 - n] if held else ()))
        if parts and len(text) > left:
            break
        parts.append(text)
        left -= len(text)
    if not parts:
        return ""
    gone = missed - len(parts)
    return "\n\n".join([HEAD, *([f"({gone} older turns left out)"] if gone else []), *reversed(parts)])
