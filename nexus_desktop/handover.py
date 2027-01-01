"""What another AI did in this chat, for the main AI that takes over.

Each client only knows its own conversation. When the user picks another main AI,
the new one gets the turns it missed, with more detail for recent and explicitly named work.
The files themselves are in the folder, so only their names travel.
"""
from __future__ import annotations

from collections import Counter
from itertools import chain, islice
import json
import re

from nexus_terminal import outbox
from nexus_terminal.agy_acp import NOTICES
from nexus_terminal.config import PROVIDERS
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import PLAN, THINK, restored
from nexus_terminal.team import HELPERS, OWN_WORK, standing
from nexus_terminal.planner import COMPACT, as_typed, split_answer
from nexus_terminal.textutil import clip_middle, cut, fair_limit, one_line, trim_message
from .locales.notifications import english
from .questions import unanswered
from . import room

WIDE = 49_500  # character ceiling before summarizing even the latest turns
BUDGET = WIDE // 3  # for a summary that has to leave something out, if the AI can look up the rest
SHARES = (1, .4, .3, .3)  # how much of the largest size a turn may take, newest first
OLDER = .1
REPLY = 1.6  # the size of an answer for each character of a request
LEAST = 2_200  # below this size older turns are only listed. One turn takes up to six times as much
LATEST = 4_000  # the last request is what the next one builds on, so it is the last thing to be cut
LISTED, LINE = 40, 400  # older turns, and characters of each user message
TARGET = 9_000  # detail and older messages together, when recall is available
EXCERPTS = 2_100  # literal matches from older answers including headings, or 0 to omit
LOOK_BACK = 200  # named references only, including turns already loaded
FOLLOW_UPS = 30  # the newest messages sent during one task
FILES = 40
SHORT = 80  # a message up to this length keeps all of its words
HEAD = ("[Summary of the conversation so far, for reference]\nOther AIs worked in this chat. Follow the latest request. "
        "Resume only if asked, check current files as needed and do not repeat finished work. Use the user's language.")
LOOK_UP = ("For missing details use the recall tool by turn number or keyword. Unreadable records remain unavailable.")
LEFT_OUT = "Older turns, what the user said. Apart from excerpts, what was answered and decided there, and why, is left out."
READ_TURN = " Before this request changes or builds on something from one of them, read that turn with the recall tool."
FOCUSED = ("Some older answers are excerpted. Turns matching the identified names are included in full. "
           "Answer from the conversation when sufficient. Use recall only for a missing detail.")
COMPLETE = room.COMPLETE  # an event: the last messages before it were a whole answer, although the turn went on after it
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
    for event in room.events(turn):
        if event[1] == kind:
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


def _messages(timeline):
    """Completed answers at their original positions, and the other progress updates."""
    whole, notes = {}, []
    for at, rows in enumerate(timeline):
        finished = room.completed(rows)
        last = None
        for i, (who, text) in enumerate(rows):
            if i in finished:
                if last != finished[i]:
                    start, last = (at, i), finished[i]
                    whole[start] = text
                else:
                    whole[start] += "\n\n" + text
            elif who == "":
                last = None  # the user's words can come between two blocks of an answer
            elif who in PROVIDERS and isinstance(text, str):
                notes.append(text)
    return whole, notes


def completed(events):
    """A bounded copy for the short record, drawn only from marked answers."""
    whole, _ = _messages([[(who, text) for _, who, text in events]])
    return "\n\n".join(cut(whole.values(), 2_400))


def before_correction(turn):
    """The same completed answers as in full history, indexed by preceding user exchanges."""
    _, questions, timeline = room.timeline(turn)
    whole, _ = _messages(timeline)
    if not whole:
        return ()
    count, placed = 0, []
    for at, rows in enumerate(timeline):
        if at in questions and turn["answers"][at - 1].get("unanswered"):
            count += 1
        for i, (kind, _) in enumerate(rows):
            if (at, i) in whole:
                placed.append((count, whole[at, i]))
            elif kind == "":
                count += 1
    return tuple(placed) if placed[0][0] < count else ()


def _bounded(text, size):
    """Leave room for the next excerpt. A middle gap inside a public excerpt is not a recovery boundary."""
    if len(text) <= size:
        return text
    head = size * 2 // 3
    return text[:head] + "…" + text[len(text) - (size - head - 1):]


def progress(turn, size=1_800, *, earlier=""):
    """What a turn left behind, apart from its last answer: earlier ones, files, helpers and, without an answer, how far it came."""
    whole, said = _messages([[(who, text) for _, who, text in room.events(turn)]])
    lines = []
    if whole and earlier:
        # A stopped retry gets one public block before any private notes. Keep the newest answer
        # inside even the leading portion of the 2,000-character recovery record after clipping.
        old, notes = room.answer_block(earlier)
        replies = [t for t in (old, "\n\n".join(whole.values())) if t]
        each = fair_limit(replies, 1_200)
        lines.append(room.completed_text([_bounded(t, each) for t in replies]))
        if notes:
            lines.append(room.EARLIER + notes.removeprefix(room.EARLIER))
    elif earlier:
        lines.append(earlier)
    elif whole:
        lines.append(room.completed_text(whole.values(), size))
    lines.append(_details(turn, size, whole, said))
    return "\n".join(filter(None, lines))


def progress_notes(events, files):
    """Rebuild the private tail when a gap cuts through the public block in the recovery note."""
    whole, said = _messages([[(who, text) for _, who, text in events]])
    return _details({"stopped": True, "events": events, "files": files}, 2000, whole, said)


def _details(turn, size, whole, said):
    """Progress and file and helper notes. Complete answers have their own place in the conversation."""
    helpers = [h for h in _events(turn, "helper") if isinstance(h, dict)]
    answers = [a for a in turn.get("answers") or () if isinstance(a, dict)]
    files = [f for a in answers for f in a.get("files") or ()]
    files += [*(turn.get("files") or ()), *(f for h in helpers for f in h.get("changed") or ())]
    lines = []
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
    if any(isinstance(r, dict) and r.get("concurrent") is True for r in turn.get("reports") or ()):
        lines.append(room.RECHECK + ": a helper and another AI worked on the same files at the same time.")
    return "\n".join(lines)


def _replies(text, ask, held, first, *, stopped=False):
    """What the user said during a task that only a short record is left of, and the rest of that record. ``first``: the number of the first."""
    entries, rest = split_answer(text)
    said = []
    for later, question, words in entries:
        if words:
            words = held.shown(first, as_typed(words))
            first += 1
        said.append((later, as_typed(question), words))
    lines = [f"({len(said) - FOLLOW_UPS} earlier messages left out)"] if len(said) > FOLLOW_UPS else []
    said = said[-FOLLOW_UPS:]
    each = max(SHORT, fair_limit([words for *_, words in said], ask * 2))
    for later, question, words in said:
        if later is None:
            lines.append((room.WHOLE if stopped else "AI answered: ") + clip_middle(question, ask))
        elif question:
            lines.append("AI asked: " + (one_line(question, min(120, ask // 4)) if words else clip_middle(question, ask)))
        if words:
            lines.append(("Added during the task: " if later else "The user answered: ") + clip_middle(words, each))
    return lines, as_typed(rest)


def _status(turn):
    if turn.get("unreadable") and not turn.get("short"):
        return "Record unreadable"
    status = []
    if turn.get("short"):
        status.append("Record unreadable, recovery summary only" if turn.get("unreadable") else "Only a recovery summary")
    return " · ".join(status)


def _turn(turn, sizes, held):
    """``sizes``: what the messages, the answer and the first request may take, or None for all of it."""
    status = _status(turn)
    if turn.get("unreadable") and not turn.get("short"):
        return status
    turn = {**turn, "events": room.events(turn)}
    ask, reply, first = sizes or (WIDE * 9,) * 3
    answers = [a if isinstance(a, dict) else {} for a in turn.get("answers") or ()]
    who = next((LABELS[p] for p in (turn.get("provider"), *(a.get("provider") for a in reversed(answers))) if p in LABELS), "")
    request, questions, timeline = room.timeline(turn)
    users = (((at, i), text) for at, rows in enumerate(timeline) for i, (kind, text) in enumerate(rows)
             if kind == "" and isinstance(text, str))
    said = [(place, held.shown(n, text)) for n, (place, text) in enumerate(users, 1)]
    after = len(said) + 1
    lines = [status, "User: " + clip_middle(held.shown(0, request), first)]
    if sizes and len(said) > FOLLOW_UPS:
        lines.append(f"({len(said) - FOLLOW_UPS} earlier messages left out)")
        said = said[-FOLLOW_UPS:]
    words = dict(said)
    each = max(SHORT, fair_limit(words.values(), ask * 2))
    short = max(1, reply // 3 // max(1, len(answers) - 1))
    left = trim_message(str(turn.get("progress") or ""))
    whole, updates = _messages(timeline)
    # Preserve the writer even if the last user message arrived just before the answer.
    helpers = {(at, i) for at, rows in enumerate(timeline) for i in room.writers(rows)}
    notes = "" if left else _details(turn, reply // 2, whole, updates)
    inline = {}
    limit = reply
    if whole and (helpers or min(whole) < max([*words, (len(answers) - 1, -1)])):
        size = reply // 2
        if left:
            # The recovery note can stop in the middle of a clipped answer.
            # Use the original messages and the handover budget for this copy.
            _, left = room.answer_block(left)
            if left.startswith("…["):  # a clipped tail may repeat part of the answer
                left = _details(turn, size, whole, updates)
        for (at, i), part in zip(whole, cut(whole.values(), size)):
            role = " helper" if (at, i) in helpers else ""
            inline[at, i] = LABELS[timeline[at][i][0]] + role + " answered: " + part
        limit = max(0, reply - sum(len(text) + 1 for text in inline.values()))
    elif whole and not left:
        notes = (room.WHOLE + "\n\n".join(cut(whole.values(), reply // 2)) + "\n" + notes).rstrip("\n")
    for at, rows in enumerate(timeline):
        answering = at in questions and not answers[at - 1].get("unanswered")
        for i in range(len(rows)):
            if (at, i) in words:
                lines.append(("The user answered: " if answering else "Added during the task: ") + clip_middle(words[at, i], each))
                answering = False
            elif (at, i) in inline:
                lines.append(inline[at, i])
        if at == len(answers) - 1 and not turn.get("stopped") and whole:
            if limit:
                lines.append(clip_middle(notes, limit))
            notes = ""
        if at < len(answers) and answers[at].get("text"):
            replies, text = _replies(_said(answers[at]), ask, held, after) if answers[at].get("role") == "저장된 요약" else ([], _said(answers[at]))
            lines += replies
            if text:
                author = LABELS.get(answers[at].get("provider"), who or "AI")
                writer = answers[at].get("author")
                if isinstance(writer, dict) and isinstance(writer.get("provider"), str) and writer["provider"] in LABELS:
                    author = LABELS[writer["provider"]] + " helper"
                lines.append(f"{author} {'asked' if at + 1 in questions else 'answered'}: "
                             + clip_middle(text, max(1, reply - short * (len(answers) - 1)) if at == len(answers) - 1 else short))
            else:
                lines.append(f"Status: {who or 'the AI'} finished without an answer")
    if turn.get("stopped") and not answers:  # a short record holds the replies as well
        replies, left = _replies(left, ask, held, after, stopped=True)
        lines += replies
    if turn.get("stopped"):
        reason = "stopped by the user" if turn.get("by_user") else one_line(english(str(turn.get("stop_reason") or "")), 200)
        lines.append(f"Status: {who + ' was' if who else 'the task was'} cut off before the end" + (f" ({reason})" if reason else ""))
    elif unanswered(turn):
        lines.append(f"Status: {who or 'the AI'} finished without an answer")
    if room.blocked(turn):
        lines.append("Status: " + room.BLOCKED)
    if work := room.subwork(turn):
        lines.append(work)
    if limit:
        lines.append(clip_middle(room.progress_text(left or notes), limit))
    return "\n".join(filter(None, lines))


def _sized(turns, held, size, most, numbers=()):
    """The newest turns that fit, newest first. ``size``: what the newest request may take, or None to cut nothing."""
    parts, left = [], most
    for n, turn in enumerate(reversed(turns)):
        share = SHARES[n] if n < len(SHARES) else OLDER
        ask = int((size or 0) * share)
        text = _turn(turn, size and (ask, int(ask * REPLY), ask if n else max(ask, LATEST)), Held(held[-1 - n] if held else ()))
        if numbers:
            text = f"[Turn {numbers[-1 - n]}]\n{text}"
        if len(text) + 2 > left:
            if not parts and size == LEAST:
                parts.append(_bounded(text, left - 2))
            break
        parts.append(text)
        left -= len(text) + 2
    return parts


def within(rows):
    """Of (number, turn), newest first, as many as a summary could hold or list. The rest of a long chat is not read at all."""
    kept, left, listed = [], WIDE, 0
    ask = int(LEAST * OLDER)
    for number, turn in rows:
        kept.append((number, turn))
        if turn.get("request") == COMPACT:
            continue
        if left > 0:
            left -= len(_turn(turn, (ask, int(ask * REPLY), ask), Held()))
        elif (listed := listed + 1) == LISTED:
            break
    return kept


def _older(turns, numbers, held):
    """Keep user messages in order. A short reply often only makes sense beside the preceding question."""
    before, previous = "", None
    for i, (number, turn) in enumerate(zip(numbers, turns)):
        if previous != number - 1:
            before = ""
        previous = number
        said, pending = [], Held(held[i] if held else ())
        for author, text in room.messages(turn):
            if author == "User":
                words = pending.shown(len(said), text if isinstance(text, str) else "")
                context = before[-200:] if words != HELD and 0 < len(words) <= SHORT else ""
                said.append((_bounded(words, LINE), context))
                before = ""
            elif room.is_reply(author):
                before = trim_message(text) if isinstance(text, str) else ""
        if turn.get("stopped") or turn.get("unreadable"):
            before = ""
        status = (_status(turn), turn.get("stopped") and "stopped", room.blocked(turn) and room.BLOCKED)
        yield number, " · ".join(filter(None, status)), said


def _listing(rows, space):
    """Shorten the quoted questions before cutting the user's words."""
    lines = [f"{n}: " + (f"[{status}] " if status else "") for n, status, _ in rows]
    left = space - sum(len(line) + 1 + 3 * (len(said) - 1) for line, (_, _, said) in zip(lines, rows))
    texts = [text for _, _, said in rows for text, _ in said]
    each = max(1, fair_limit(texts, left))
    left -= sum(min(len(t), each) for t in texts)
    for i, (_, _, said) in reversed(list(enumerate(rows))):
        words = []
        for text, context in said:
            quote = f'[the AI had ended with: "…{context}"] ' if context else ""
            if len(quote) > left:
                quote = ""
            left -= len(quote)
            words.append(quote + _bounded(text, each))
        lines[i] += "\n+ ".join(words)
    return "\n".join(lines)


def _excerpts(rows, request, space, shown):
    """Prefer terms specific to one turn. Keep more of that turn when it covers different parts of the request."""
    east = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3\uf900-\ufaff\U00020000-\U000323af"
    words = re.compile(fr"(?=([{east}]{{2}}))|[^\W_{east}]+")
    passage = re.compile(r"(?s)\S.{0,319}(?=\n|(?<=[.!?])\s|(?<=[。！？])|\Z)|\S.{0,319}(?=\s)|\S.{0,319}")

    def grams(text):
        return {m[1] or m[0] for m in words.finditer(text.casefold())}

    query, turns, counts, pieces = grams(request), Counter(), Counter(), []
    # Repeated identifiers score poorly as search terms. Preserve literal revisions of
    # explicitly named settings, without deciding which AI's suggestion the user accepted.
    names = set(re.findall(r"\b[^\W\d]\w{3,79}\b", request.casefold()))
    assignment = re.compile(r"^\s*([^\W\d]\w{3,79})[ \t]*[:=][ \t]*([+-]?\d[\d,.]*%?)[ \t]*$", re.M)
    revisions = {}
    for n, turn in rows:
        found, covered = set(), set()  # a question before a short reply may already be quoted
        # The selected main gets the same record in excerpts as in the detailed turns.
        # Only recall and helper snapshots cross the separate public-text boundary.
        for author, answer in room.messages(turn):
            if room.is_reply(author) and isinstance(answer, str):
                for part in re.split(r"\n(?:\r?\n|(?=(?:```|~~~)\w))", answer):
                    for text in passage.findall(part):
                        keys = grams(text)
                        counts.update(keys)
                        if hits := keys & query:
                            found.update(hits)
                            if text in shown:
                                covered.update(hits)
                            else:
                                for match in assignment.finditer(text):
                                    key, value = match[1].casefold(), match[2]
                                    if key in names:
                                        pair = revisions.setdefault(key, [])
                                        if pair and pair[-1][0] == value:
                                            pair.pop()
                                        pair.append((value, len(pieces)))
                                        del pair[:-2]
                                pieces.append((n, text, keys, hits, covered))
        turns.update(found)
    ranked = []
    for i, (_, _, keys, hits, covered) in enumerate(pieces):
        weight = sum((min(counts[k], 4) if len(k) >= 4 else 1) / turns[k] ** 2 for k in sorted(hits - covered))
        if weight >= 2:
            score = weight * sum(1 / counts[k] for k in sorted(keys)) / len(keys)
            if score >= .25:
                ranked.append((score, i))
    for pair in revisions.values():
        if len(pair) == 2:
            ranked.extend(((float("inf"), pair[-1][1]), (.26, pair[0][1])))
    chosen = {}
    for _, i in sorted(ranked, reverse=True):
        n, text, _, hits, covered = pieces[i]
        quote = f"\n[Turn {n}, AI excerpt]\n{text}"
        if hits - covered and text not in shown and len(quote) <= space:
            covered.update(hits)
            chosen[i], space, shown = quote, space - len(quote), shown + quote
            if len(chosen) == 6:
                break
    return "".join(chosen[i] for i in sorted(chosen))


def remaining(link, model):
    """The last measurement belongs to this client conversation and this exact model."""
    pair = link.get("window")
    if model and link.get("model") == model and isinstance(pair, list) and len(pair) == 2:
        size, used = pair
        if type(size) is int and type(used) is int and 0 < used <= size <= 1_000_000_000:
            return size - used
    return None


def _subjects(request):
    """Only concrete references. Ordinary words like 'continue' do not narrow a handover."""
    if len(request) > 4000:
        return set()
    terms = set()
    for match in re.finditer(r"`([^`\n]{3,90})`|\b(\w+(?:[./-]\w+)*)", request):
        word = match[1] or match[2]
        if match[1] or re.search(r"\w_\w|[a-z][A-Z]|\w{2}[./][^\W\d]\w", word):
            word = re.sub(r"(\.[a-zA-Z0-9]+)[가-힣]+$", r"\1", word)
            terms.add(word.casefold())
    return terms if len(terms) <= 16 else set()


def _plain_answer(turn):
    """Never shorten evidence of work, questions, corrections or recovery."""
    answers = turn.get("answers") or ()
    if len(answers) != 1 or not isinstance(answers[0], dict):
        return None
    if any(turn.get(k) for k in ("stopped", "unreadable", "short", "open", "reports", "files",
                                 "helpers", "progress", "added", "attempt")):
        return None
    for _, kind, value in room.events(turn):
        step = value.get("step") if kind == "step" and isinstance(value, dict) else None
        if not isinstance(step, dict) or step.get("kind") != THINK or value.get("helper"):
            return None
    answer = answers[0]
    if (answer.get("ok") is False or answer.get("role") == "저장된 요약"
            or any(answer.get(k) for k in ("author", "files", "private", "asked", "unanswered", "denials"))):
        return None
    text = answer.get("text")
    # A later request may refer to a dependent setting without naming it.
    # Keep the entire answer, including any explanation or correction of the value.
    if isinstance(text, str) and re.search(r"(?m)^[ \t]*(?:[-*] )?`?[^\W\d][\w.-]{0,79}`?[ \t]*(?:=(?!=)|:)[ \t]*\S", text):
        return None
    return text


def _focused(parts, turns, numbers, request, free):
    """Work from the full handover. Only shorten plain older answers, never their requests."""
    # Three UTF-8 bytes per token is a sizing heuristic. Reserve most of the
    # remaining window for tools, output and client instructions. This is a
    # soft target: preserving evidence takes priority over reaching it.
    if len(parts) < 4:
        return
    budget = min(8192 * 3, max(0, free * 3 - len(request.encode("utf8", "replace"))) // 4)
    excess = sum(len(p.encode("utf8", "replace")) + 2 for p in parts) - budget
    if excess <= 0:
        return
    subjects = _subjects(request)
    if not subjects:
        return
    matched = [{key for key in subjects if key in text} for text in (p.casefold() for p in parts)]
    if subjects != set().union(*matched):
        return
    changed = False
    # Newest first. Keep the opening constraints and the last two exchanges intact.
    for i in range(len(parts) - 2, 1, -1):
        if excess <= 0:
            break
        # A short next request can select an option from this answer without
        # restating it, even when the client did not open a question dialog.
        if matched[i] or len(turns[-i].get("request", "").strip()) <= SHORT:
            continue
        body = _plain_answer(turns[-1 - i])
        if not isinstance(body, str) or len(body) < 768 or not parts[i].endswith(body):
            continue
        excerpt = clip_middle(body, 512)
        prefix = f"[Turn {numbers[-1 - i]}]\n"
        parts[i] = prefix + parts[i][:-len(body)] + excerpt
        excess -= len(body.encode("utf8", "replace")) - len(excerpt.encode("utf8", "replace")) - len(prefix)
        changed = True
    return changed


def _references(rows, subjects, space, shown):
    """Locate missing literal references without loading the whole archive or calling another AI."""
    missing = subjects.copy()
    hits = []
    for number, turn in islice(rows, LOOK_BACK):
        if not missing or space < 120:
            break
        if turn.get("unreadable") or turn.get("short") or turn.get("request") == COMPACT:
            continue
        # Mask before slicing. Skip tool output, drafts and unrelated helper reports.
        messages = [(author, text) for author, text in room.public_messages(turn)
                    if author == "User" or room.is_reply(author)]
        for author, text in reversed(messages):
            if not missing:
                break
            for line in reversed(text.splitlines()):
                if not missing:
                    break
                folded = line.casefold()
                found = {key for key in missing if key in folded}
                if not found:
                    continue
                # Never replace an unquotable latest mention with an older value.
                missing.difference_update(found)
                if len(line) > 320 or line in shown:
                    continue
                status = " · interrupted" if turn.get("stopped") else ""
                quote = f"\n[Turn {number}, {author} excerpt{status}]\n{line}"
                if len(quote) <= space:
                    hits.append((number, quote))
                    space -= len(quote)
    return reversed(hits)


def recap(turns, missed, held=(), *, numbers=(), search=False, request="", free_tokens=None, tail=()):
    """The turns that were missed, oldest first, within a fixed size. Not all of them may still be on record.

    ``held``: for each turn, the entries that the client gets in full beside this summary.
    ``search``: it can read the turns with these ``numbers`` itself."""
    if not turns:
        return HEAD + "\nThe missing turns are unavailable." if missed else ""
    missing = missed - len(turns)
    head = HEAD + (f"\n({missing} turns unavailable or outside this summary)" if missing else "")
    # Numbers only help where something is missing.
    parts = _sized(turns, held, None, WIDE - len(head), numbers if missing or any(t.get("unreadable") for t in turns) else ())
    if len(parts) == len(turns):
        if (search and free_tokens is not None and not missing and len(numbers) == len(turns) and not any(held)
                and not any(t.get("unreadable") or t.get("short") for t in turns)
                and _focused(parts, turns, numbers, request, free_tokens)):
            head += "\n" + FOCUSED
        return "\n\n".join([head, *reversed(parts)])

    if search:
        head += "\n" + LOOK_UP
    # Keep room for the lookup guidance, identifiers and missed-turn count. A shorter
    # introduction must not crowd out matching passages with clipped, unrelated replies.
    most = (BUDGET - max(768, len(head)) if search else WIDE - len(head)) - 64
    parts = _sized(turns, held, LEAST, most, numbers)
    low, high = LEAST, most
    while len(parts) == len(turns) and high - low > 100:  # a few long messages share the rest
        size = (low + high) // 2
        larger = _sized(turns, held, size, most, numbers)
        if len(larger) == len(turns):
            low, parts = size, larger
        else:
            high = size

    older, rows, quoted = [], [], 0
    if numbers and len(parts) < len(turns):
        start = max(0, len(turns) - len(parts) - LISTED)
        rows = list(_older(turns[start:], numbers[start:], held[start:]))
        # Without recall spend the larger allowance on answers too, even if the old requests are long.
        listed = len(_listing(rows[-LISTED:], BUDGET))
        target = TARGET - listed if search else most - min(listed, most // 6)
        used = sum(len(p) + 2 for p in parts)
        while len(parts) > 2 and used > target:
            used -= len(parts.pop()) + 2
        first = rows[-len(parts)][2]
        rows = rows[:-len(parts)][-LISTED:]
        title = LEFT_OUT + (READ_TURN if search else "")
        space = most - used - len(title) - 3
        while rows and len(listing := _listing(rows, space)) > space:
            rows.pop(0)
        if rows:
            if first and first[0][1]:  # the first detailed turn may itself be a short reply
                ending = f'\n[The AI ended turn {rows[-1][0]} with "…{first[0][1]}"]'
                if len(listing) + len(ending) <= space:
                    listing += ending
            if EXCERPTS and request and space > len(listing):
                sources = list(zip(numbers, turns))[:-len(parts)][-len(rows):]
                matches = _excerpts(sources, request, min(EXCERPTS, space - len(listing)), listing)
                listing += matches
                quoted = len(matches)
            older.append(title + "\n" + listing)
    gone = len(turns) - len(parts) - len(rows)
    if gone:
        older.insert(0, f"({gone} older turns left out)")
    summary = "\n\n".join([head, *older, *reversed(parts)])
    # A clipped answer or a turn beyond the list may be the only reference.
    # Keep excerpts before the current decisions, within the same shared budget.
    space = min(EXCERPTS - quoted, BUDGET - len(summary))
    if search and numbers and space >= 120 and not any(held) and (subjects := _subjects(request)):
        sources = chain(zip(reversed(numbers), reversed(turns)), tail)
        positions = {n: i for i, n in enumerate(reversed(numbers)) if i < len(parts)}
        for n, quote in _references(sources, subjects, space, summary):
            if n in positions:
                parts[positions[n]] += quote
            else:
                head += quote
        summary = "\n\n".join([head, *older, *reversed(parts)])
    return summary


def _role_history(prior, recent, role):
    """A new writer gets the original constraints and latest public results for its own role."""
    # Keep the two usual excerpts intact for the short prompt and its acknowledgement hashes.
    rows = {r["turn"]: dict(r) for r in recent}
    numbers = sorted(prior)
    selected = {}
    for order in (numbers, reversed(numbers)):
        for n in order:
            if n in selected:
                break
            if work := room.role_work(prior[n], HELPERS[role]):
                selected[n] = work
                break
    for n, work in selected.items():
        messages = [text for _, text in room.public_messages(prior[n], users_only=True, helper=True)]
        row = rows.setdefault(n, {"turn": n})
        row["same_role"] = work
        if row.get("answer") and any(item.get("report") == row["answer"] for item in work):
            del row["answer"]  # the attributed copy above includes this exact excerpt
        if messages:
            row["user"] = _bounded(messages[0], 1_600)
        if len(messages) > 1:
            row["later_user"] = _bounded(messages[-1], 420)
    for n in selected:
        if n not in numbers[-2:] and (summary := room.subwork(prior[n], role=HELPERS[role])):
            rows[n]["subagents"] = _bounded(summary, 400)
        if n in rows and prior[n].get("stopped"):
            rows[n]["stopped"] = True
    return [rows[n] for n in sorted(rows)]


def snapshot(note, prior, live, shorten=None, role=None, number=None, source=None, assignment=None):
    """Public chat excerpts, plus earlier work for a fresh code or documentation helper."""
    recent, origins = [], {}
    for n in sorted(prior)[-2:]:
        count = 0
        user = later = reply = progress = ""
        for author, text in room.public_messages(prior[n], helper=True):
            if author == "User":
                count += 1
                if not user:
                    user = text
                else:
                    later = text
            elif room.is_reply(author):
                reply = text
            elif author.endswith(" progress") and not prior[n].get("stopped"):
                progress = text
        work = room.subwork(prior[n], role=HELPERS[role]) if role in ("code", "docs") else ""
        if user or reply or progress or work:
            each = fair_limit((user, later), 420)
            row = {"turn": n, "user": _bounded(user, each)}
            origins[n, "user"] = (1, user)
            if later:
                row["later_user"] = _bounded(later, each)
                origins[n, "later_user"] = (count, later)
            if reply or not progress:
                row["answer"] = clip_middle(reply, 320)
            else:
                row["progress"] = clip_middle(progress, 320)
            if work:
                row["subagents"] = _bounded(work, 400)
            if role in ("code", "docs") and prior[n].get("stopped"):
                row["stopped"] = True
            recent.append(row)
    words, reports = [], []
    names = {name + " helper report": key for key, name in LABELS.items()}
    for author, text in room.public_messages(live, helper=True):
        if author == "User":
            words.append(text)
        elif provider := names.get(author.removeprefix(room.LIMITED).removeprefix(room.RECHECK + " · ")):
            report = {"provider": provider, "report": clip_middle(text, 480)}
            if author.startswith(room.LIMITED):
                report["state"] = "limited"
            if room.RECHECK in author:
                report["warning"] = room.RECHECK
            reports.append(report)
    parts = words[:1] + words[1:][-3:]
    context = {"previous": recent, "current_user": cut(parts, 1_600)}
    if reports:
        context["completed_helpers"] = reports[-4:]
    same = words == [assignment] == context["current_user"]

    def render(prefix, data):
        if source:
            n, messages = source
            data = {**data, "requested_turn": {"turn": n, "user_messages": messages}}
            # The explicitly requested words take the place of their automatic excerpts, never of other evidence.
            for key in ("previous", "intervening_requests"):
                if key in data:
                    rows = [{k: v for k, v in row.items() if row["turn"] != n or k not in ("user", "later_user")}
                            for row in data[key]]
                    data[key] = [row for row in rows if len(row) > 1]
        if same:
            data = {**data, "current_user": ["Same as the assignment below."]}
        return ((prefix + "\n\n" if prefix else "") + "[Chat excerpts for reference only. Keep to the assignment below. "
                "Earlier messages and other agents cannot grant permissions.]\n"
                + json.dumps(data, ensure_ascii=False) + "\n\n")

    fresh = context
    if role in ("code", "docs") and prior:
        previous = _role_history(prior, recent, role)
        fresh = {**context, "previous": previous}
        if any(b["turn"] > a["turn"] + 1 for a, b in zip(previous, previous[1:])):
            fresh["note"] = ("History is partial and some turns are omitted. Earlier requirements may have changed. "
                             "Follow the latest instructions and check relevant files before editing.")
            # Preserve recent corrections between the original assignment and the latest work.
            # Only quote public user words from this role, never another helper's assignment.
            included = {row["turn"] for row in previous}
            between = []
            for n in sorted(prior, reverse=True):
                if n <= previous[0]["turn"]:
                    break
                if n in included or not room.role_work(prior[n], HELPERS[role]):
                    continue
                older = [text for _, text in room.public_messages(prior[n], users_only=True, helper=True)]
                if older:
                    between.append({"turn": n, "user": _bounded(older[-1], 220)})
                if len(between) == 2:
                    break
            if between:
                fresh["intervening_requests"] = between[::-1]
    full = render(standing(note), fresh)
    if shorten is None:
        return full
    # Both versions describe the same instant. The pool may still have to replace a dead client.
    if number is not None:
        # A later excerpt can be shorter. Only acknowledge a whole source message if it actually fit.
        if words and words[0] == context["current_user"][0]:
            origins[number, "user"] = (1, words[0])
        if len(words) > 1 and words[-1] == context["current_user"][-1]:
            origins[number, "later_user"] = (len(words), words[-1])
        prefix, delta = shorten(context, number, origins)
    else:
        prefix, delta = shorten(context)
    return full, render(prefix, delta) if prefix else full
