"""What another AI did in this chat, for the main AI that takes over.

Each client only knows its own conversation. When the user picks another main AI,
the new one gets the turns it missed: the newest in detail, older ones in short.
The files themselves are in the folder, so only their names travel.
"""
from __future__ import annotations

from nexus_terminal.agy_acp import DECLINED, DECLINED_SHOWN
from nexus_terminal.config import PROVIDERS
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import PLAN, restored
from nexus_terminal.team import HELPERS, OWN_WORK
from nexus_terminal.textutil import clip_middle, one_line
from .locales.notifications import english
from .questions import unanswered

BUDGET = 16_500  # characters for all missed turns together
SIZES = ((2_000, 3_500), *((800, 1_500),) * 3)  # request and answer, newest first
OLDER = (250, 350)
FOLLOW_UPS = 30  # the newest messages sent during one task
FILES = 40
HEAD = ("[Summary of the conversation so far, for reference]\nOther AIs did this work in the same conversation. Take it over as if you "
        "had been there from the start. This request may continue the remaining work, correct or redirect it, ask a question or be "
        "about something else entirely: judge what it means in this light. Do not repeat what is done, and read the files you need "
        "again as they are now. Answer in the language of this request, or of the user's earlier messages if it has none.")
_STATES = {"done": "done", "active": "in progress", "failed": "failed"}
# Records name a role in Korean, the way the window does.
_ROLES = {**{name: kind for kind, name in HELPERS.items()}, OWN_WORK: "review (also wrote some of it)"}


def _events(turn, kind):
    """Records of one kind. A turn from another version may hold anything."""
    for event in turn.get("events") or ():
        if len(event) == 3 and event[1] == kind:
            yield event[2]


def _said(answer):
    """An answer in the AI's own words. The one Nexus writes itself was stored in the language of the window."""
    text = str(answer["text"])
    return DECLINED if text in (DECLINED_SHOWN, english(DECLINED_SHOWN)) else text


def _names(files):
    files = list(dict.fromkeys(f for f in files if isinstance(f, str)))
    return ", ".join(files[:FILES]) + (f" and {len(files) - FILES} more" if len(files) > FILES else "")


def _helper(data):
    who = f"{LABELS.get(data.get('provider'), '')} · {_ROLES.get(data.get('role'), data.get('role', ''))}"
    state = "done" if data.get("ok") else "not started" if data.get("waiting") else "not finished"
    task = one_line(str(data.get("task") or ""), 200)
    return f"- {who}: {state}" + (f" · {task}" if task else "")


def progress(turn, size=1_800):
    """What a turn left behind, apart from its answer: files, helpers and, without an answer, how far it came."""
    helpers = [h for h in _events(turn, "helper") if isinstance(h, dict)]
    files = [f for a in turn.get("answers") or () if isinstance(a, dict) for f in a.get("files") or ()]
    files += [*(turn.get("files") or ()), *(f for h in helpers for f in h.get("changed") or ())]
    lines = []
    answers = [a for a in turn.get("answers") or () if isinstance(a, dict)]
    if turn.get("stopped") or answers and not str(answers[-1].get("text") or "").strip():
        said = [e[2] for e in turn.get("events") or () if len(e) == 3 and e[1] in PROVIDERS and isinstance(e[2], str)]
        if said:
            lines.append("Last progress:\n" + clip_middle("\n".join(said[-3:]), size))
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


def _turn(turn, sizes):
    ask, reply = sizes
    answers = [a if isinstance(a, dict) else {} for a in turn.get("answers") or ()]
    who = next((LABELS[p] for p in (turn.get("provider"), *(a.get("provider") for a in reversed(answers))) if p in LABELS), "")
    said = [(e[0] if e[0] in range(len(answers)) else len(answers), e[2])
            for e in turn.get("events") or () if len(e) == 3 and e[1] == "" and isinstance(e[2], str)]
    lines = ["User: " + clip_middle(str(turn.get("request", "")), ask)]
    if len(said) > FOLLOW_UPS:
        lines.append(f"({len(said) - FOLLOW_UPS} earlier messages left out)")
        said = said[-FOLLOW_UPS:]
    each = min(ask // 2, ask * 2 // max(1, len(said)))
    # A question from the AI is an answer that the user replied to. The words that follow it are the reply.
    asked = [bool(a.get("asked")) or any(place == at + 1 for place, _ in said) for at, a in enumerate(answers)]
    short = reply // 3 // max(1, len(answers) - 1)
    for at in range(len(answers) + 1):
        for n, text in enumerate(text for place, text in said if place == at):
            lines.append(("The user answered: " if at and asked[at - 1] and not n else "Added during the task: ") + clip_middle(text, each))
        if at < len(answers) and answers[at].get("text"):
            lines.append(f"{who or 'AI'} {'asked' if asked[at] else 'answered'}: "
                         + clip_middle(_said(answers[at]), reply - short * (len(answers) - 1) if at == len(answers) - 1 else short))
    if turn.get("stopped"):
        reason = "stopped by the user" if turn.get("by_user") else one_line(english(str(turn.get("stop_reason") or "")), 200)
        lines.append(f"Status: {who + ' was' if who else 'the task was'} cut off before the end" + (f" ({reason})" if reason else ""))
    elif unanswered(turn):
        lines.append(f"Status: {who or 'the AI'} finished without an answer")
    lines.append(clip_middle(turn.get("progress") or progress(turn, reply // 2), reply))
    return "\n".join(filter(None, lines))


def recap(turns, missed):
    """The turns that were missed, oldest first, within a fixed size. Not all of them may still be on record."""
    parts, left = [], BUDGET
    for n, turn in enumerate(reversed(turns)):
        text = _turn(turn, SIZES[n] if n < len(SIZES) else OLDER)
        if parts and len(text) > left:
            break
        parts.append(text)
        left -= len(text)
    if not parts:
        return ""
    gone = missed - len(parts)
    return "\n\n".join([HEAD, *([f"({gone} older turns left out)"] if gone else []), *reversed(parts), "[This request]\n"])
