"""The durable shape of one request. Records written by earlier versions still load."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from . import outbox
from .textutil import clip_middle, cut, fair_limit, one_line, trim_message

CHAT = "대화"
# Names a saved record may contain. Earlier versions split a request into typed steps.
KINDS = ("question", "research", "docs", "code", "review")
LEVELS = ("easy", "normal", "hard")
STRATEGIES = ("auto", "economy", "fast", "balanced", "quality")
FINAL_CHECK = "최종 확인"
MAX_REQUEST = 50_000
COMPACT = "/compact"  # makes a client shorten its own conversation. It is no request and no part of the chat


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
    addition: str = ""  # earlier versions kept what the client had not received here
    owed: list[dict] = field(default_factory=list)  # what it still has to receive now, see ``outbox``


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
    added: list[int] = field(default_factory=list)  # for each added message, how many questions came before it
    sizes: list[int] | None = None  # and how long it is, so that a mark the user typed stays part of their text
    completed: str = ""  # public answers from an interrupted attempt, also when full history is off
    completed_at: list[list[int]] = field(default_factory=list)  # exchanges before each answer and its saved length
    meeting: dict | None = None  # resolved participants and completed, public meeting contributions on retry
    full_inputs: list[bool] = field(default_factory=list)  # desktop history setting for the request and each addition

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
        for stage in data["stages"]:
            stage["owed"] = outbox.lasting(stage["owed"])
            if not stage["owed"]:
                stage.pop("owed")
        for optional in ("dialog", "stop_reason", "spent", "progress", "added", "completed", "completed_at", "meeting", "full_inputs"):
            if not data[optional]:
                data.pop(optional)
        if self.sizes is None:
            data.pop("sizes")
        return data


# Marks inside a saved request or summary. The window shows them in the user's language.
ADDED, REPLIED, RESULT = "[Added during the task]", "[The user's answers]", "[Result]"
ASKED = "[Unanswered question]"
EARLIER = "[Earlier answer]"
# Versions before 0.2.5 saved the Korean ones.
OLD_MARKS = {ADDED: "[작업 중 추가 요청]", REPLIED: "[사용자 답변]", RESULT: "[결과]", ASKED: "[답하지 않은 질문]",
             EARLIER: "[앞서 완료한 답변]"}
_MARKS = {new: f"(?:{re.escape(new)}|{re.escape(old)})" for new, old in OLD_MARKS.items()}
_ADDED = re.compile(rf"\n\n{_MARKS[ADDED]}\n")
_EXCHANGE = "|".join(_MARKS[k] for k in (REPLIED, ADDED, ASKED, EARLIER))
_DURING = re.compile(rf"((?:{_EXCHANGE})\n.*?)\n{_MARKS[RESULT]}(?:\n(.*))?", re.S)
_SAID = re.compile(rf"\n({_EXCHANGE})\n")
_LOOKALIKE = re.compile(rf"(?m)^(?= *(?:{'|'.join(_MARKS.values())})$)")
_SET_APART = re.compile(rf"(?m)^ (?= *(?:{'|'.join(_MARKS.values())})$)")


def said(plan: Plan) -> int:
    """How many things the user has said in this turn. The next one gets this number."""
    return len(split_request(plan.request, plan.sizes)) + sum(bool(item["answer"]) for item in plan.dialog)


def add_requests(plan: Plan, index: int, messages: list[str], *, turn=None) -> None:
    """Extend the request. ``turn``: the number of the running turn, whose client still has to receive them."""
    first = said(plan)
    plan.request += "".join(f"\n\n{ADDED}\n{text}" for text in messages)  # each on its own, so that none is cut with another
    plan.added += [len(plan.dialog)] * len(messages)
    if plan.sizes is not None:
        plan.sizes += map(len, messages)
    for number, text in enumerate(messages if turn else (), first):
        outbox.add(plan.stages[index].owed, outbox.MESSAGE, text, outbox.name(number, turn))


_VERDICT = re.compile(r"(?im)^[ \t*`]*NEXUS_VERDICT:[ \t]*(PASS|CHANGES)\b[^\n]*$")


def show_verdict(text: str) -> str:
    """Reviews written by earlier versions end with a control line."""
    return _VERDICT.sub(lambda m: "판정: 통과" if m[1].upper() == "PASS" else "판정: 수정 필요", text)


def split_request(request: str, sizes=None) -> list[str]:
    """What the user asked first, then every message they added during the task. ``sizes`` is missing in older records."""
    if isinstance(sizes, list) and all(type(size) is int and size >= 0 for size in sizes):
        left, added = request, []
        for size in reversed(sizes):
            text = left[len(left) - size:]
            if size > len(left) or not (left := left[:len(left) - size]).endswith(f"\n\n{ADDED}\n"):
                break
            left = left[:-len(f"\n\n{ADDED}\n")]
            added.append(text)
        else:
            return [left, *reversed(added)]
    return _ADDED.split(request)


def placed(count, places, last) -> list[int]:
    """How many questions came before each added message. Earlier versions did not note it: ``last`` stands in."""
    known = [min(p, last) for p in places][-count:] if count else []
    return [min([last, *known])] * (count - len(known)) + known


def _short_request(first, added):
    """Only for the short record. Nothing else notes there what is a mark and what the user typed."""
    return "".join((clip_middle(_plain(first), 1000), *(f"\n\n{ADDED}\n{text}" for text in cut(map(_plain, added), 1000))))


def short_request(request: str) -> str:
    """An instruction that was added later must not disappear in the middle of a long request."""
    first, *added = split_request(request)
    return _short_request(first, added)


def in_order(plan: Plan, *, include_unanswered=False) -> tuple[str, list[str], list[tuple[dict | None, str]]]:
    """The request, early additions, then questions, replies and further additions.
    Only the transcript includes unanswered questions. They have no user message number.
    """
    first, *added = split_request(plan.request, plan.sizes)
    places = placed(len(added), plan.added, len(plan.dialog))
    later = []
    for n, item in enumerate([*plan.dialog, None]):
        if n:
            later += [(None, text) for text, place in zip(added, places) if place == n]
        if item and (item["answer"] or include_unanswered and item["answer"] == ""):
            later.append((item, item["answer"]))
    return first, [text for text, place in zip(added, places) if not place], later


def unheard(plan: Plan, turn: int, rows: list[dict], *, since=None) -> list[dict]:
    """``rows`` of this turn that are still open, and all that the user said there after the first word that is missing.

    The client may have had an answer, but not the message before it. On its own that message would look like the newest word."""
    left = {outbox.place(row)[1]: n for n, row in enumerate(rows) if outbox.place(row)[0] == turn}
    left.pop(None, None)
    # A session returning after another attempt has missed even the words that
    # the other session acknowledged. Include these as context, never as new debt.
    if not left and since is None:
        return rows
    start = min(left) if since is None else min([since, *left])
    first, early, later = in_order(plan)
    out, at = [], 0
    for number, (item, text) in enumerate([(None, first), *((None, text) for text in early), *later]):
        if number in left:
            out, at = out + rows[at:left[number] + 1], left[number] + 1
        elif number >= start:
            text = f"Question: {item['question']['text']}{outbox.ANSWERED}{text}" if item else text
            outbox.add(out, outbox.ANSWER if item else outbox.MESSAGE, text, outbox.name(number, turn), outbox.SENT)
    return out + rows[at:]


def told(plan: Plan) -> tuple[str, list[tuple[dict | None, str]]]:
    """The same, shortened: the request, then every reply and later message."""
    first, early, later = in_order(plan, include_unanswered=True)
    texts = cut([text for _, text in later], 1500)
    return _short_request(first, early), [(item, text) for (item, _), text in zip(later, texts)]


def split_answer(text: str) -> tuple[list[tuple[bool | None, str, str]], str]:
    """What the user said during the task, in order, and what the AI answered in the end.

    Each entry: whether it is a message they added, the AI's words and theirs.
    None marks a completed answer before another user message.
    """
    found = _DURING.fullmatch(text)
    if not found:
        return [], text
    parts = _SAID.split("\n" + found[1])[1:]
    said = []
    for mark, words in zip(parts[::2], parts[1::2]):
        if mark in (EARLIER, OLD_MARKS[EARLIER]):
            said.append((None, words, ""))
            continue
        if mark in (ASKED, OLD_MARKS[ASKED]):
            said.append((False, words, ""))
            continue
        later = mark in (ADDED, OLD_MARKS[ADDED])
        title, arrow, reply = words.partition("\n→ ")
        said.append((later, title, reply) if arrow and not later and "\n" not in title else (later, "", words))
    return said, trim_message(found[2] or "")


def _plain(text):
    """A line that only looks like a mark must not be read as one. ``as_typed`` takes the space out again."""
    return _LOOKALIKE.sub(" ", text)


def as_typed(text):
    """A part of the short record, after its marks were read, in the words that were said."""
    return _SET_APART.sub("", text)


def _during(later, result, earlier=()):
    """What the user said stays apart from the AI's text. Each is cut on its own, so neither pushes the other out."""
    titles = []
    for item, text in later:
        question = item.get("question", {}).get("text", "") if item else ""
        # A reference like "the second option" still needs the choices.
        titles.append(one_line(question.strip().partition("\n")[0], 200) if text else question)
    each = max(40, fair_limit(titles, 800))
    lines = []
    before = {}
    for at, answer in earlier:
        before.setdefault(at, []).append(answer)
    for n, ((item, text), title) in enumerate(zip(later, titles)):
        if n in before:
            lines += [EARLIER, "\n\n".join(before[n])]
        if item and not text:
            lines += [ASKED, _plain(clip_middle(title, each))]
            continue
        lines += [REPLIED if item else ADDED, (f"{_plain(one_line(title, each))}\n→ " if title else "") + _plain(text)]
    if len(later) in before:
        lines += [EARLIER, "\n\n".join(before[len(later)])]
    return "\n".join((*lines, RESULT, result))


def _keep(history, request, answer):
    return (history + [(request, answer)])[-4:]


def remember(history: list[tuple[str, str]], request: str, answer: str) -> list[tuple[str, str]]:
    return _keep(history, short_request(request), clip_middle(_plain(answer), 2500))


def _ordered(plan, earlier, result):
    """Keep completed messages on their side of a correction within the usual summary budgets."""
    first, early, later = in_order(plan, include_unanswered=True)
    exchanges = [(None, text) for text in early] + later
    users = cut((text for _, text in exchanges), 1500)
    answers = cut([*(_plain(text) for _, text in earlier), _plain(result)], 2000)
    positions = [(at, text) for (at, _), text in zip(earlier, answers)]
    return _short_request(first, []), _during([(item, text) for (item, _), text in zip(exchanges, users)], answers[-1], positions)


def remember_turn(history, plan, answer, earlier=()):
    if earlier:
        # On retry the earlier attempt can already be a recovery excerpt.
        texts = [text for _, text in earlier]
        for parts in (texts, cut(texts, 2400)):
            prefix = "\n\n".join(parts)
            if answer == prefix or answer.startswith(prefix + "\n\n"):
                return _keep(history, *_ordered(plan, earlier, answer[len(prefix):].removeprefix("\n\n")))
    request, later = told(plan)
    return _keep(history, request, _during(later, clip_middle(_plain(answer), 2000)) if later else clip_middle(_plain(answer), 2500))


def remember_stopped(history, plan, mark, progress, earlier=()):
    """The same for a turn the user ended."""
    if earlier:
        request, summary = _ordered(plan, earlier, progress)
        return _keep(history, request, mark + "\n" + summary)
    request, later = told(plan)
    progress = clip_middle(_plain(progress), 2000)
    return _keep(history, request, "\n".join(filter(None, (mark, _during(later, progress) if later else progress))))
