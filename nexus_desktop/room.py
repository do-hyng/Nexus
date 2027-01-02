"""Read public messages from the supplied chat, newest turn first.

With no selector, offset skips recent turns. With a literal query, it skips
matching messages (one excerpt per message, optionally within one turn).
With turn alone, offset counts characters across the public message bodies,
excluding our headings. Use the returned offset with the same selectors.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import PureWindowsPath
import json
import re

from nexus_terminal import images, planner, textutil
from nexus_terminal.providers import LABELS
from nexus_terminal.steps import DENIED
from nexus_terminal.textutil import public_text

BUDGET = 5_000
PAGE = 8
LIMITED = "Limited by permissions · "
BLOCKED = "Some actions were blocked"
RECHECK = "Files changed at the same time by someone else"
COMPLETE = "complete"
# The number of a message that had to wait for the client when the user sent it, and where the client then got it.
QUEUED, DELIVERED = "queued", "delivered"
WHOLE = "Complete answers it had given before that:\n"
EARLIER = "Earlier attempt notes:\n"
_FINISHED = " completed answer"
# A recovery note is not public. Read only its leading block of complete answers.
# A clipped gap may have swallowed a later section heading, so never include its tail.
_HEADING = (r"(?:Last progress:|To-do list:|Changed files:|Helpers:|…\[|"
            + re.escape(EARLIER.rstrip()) + "|" + re.escape(WHOLE.rstrip()) + ")")
_END = re.compile(r"\n" + _HEADING)
_QUOTED = WHOLE.rstrip() + " \n"  # only these records escape heading lines inside a completed answer
_QUOTE = re.compile(r"(?m)^(?= *" + _HEADING + ")")
_UNQUOTE = re.compile(r"(?m)^ (?= *" + _HEADING + ")")
HEAD = "[Earlier messages of this chat]"
INVALID = ("Use only query (1–200 characters of literal text), turn (positive integer) "
           "and offset (nonnegative integer). Omit query and turn to list recent turns.")


def _rows(value):
    return value if isinstance(value, (list, tuple)) else ()


def _visible(row):
    return (isinstance(row, dict) and not any(row.get(k) for k in ("private", "hidden", "internal", "isSecret"))
            and row.get("public") is not False
            and row.get("role") not in ("system", "developer", "tool", "analysis", "reasoning"))


def blocked(turn):
    return (turn.get("blocked") is True
            or any(_visible(a) and a.get("denials") for a in _rows(turn.get("answers")))
            or any(kind == "blocked" and data is True
                   or kind == "step" and _visible(data) and not data.get("helper")
                   and isinstance(data.get("step"), dict) and data["step"].get("state") == DENIED
                   for _, kind, data in events(turn)))


def events(turn):
    """A damaged event must not hide the rest of the turn."""
    return [e for e in _rows(turn.get("events")) if len(_rows(e)) == 3 and type(e[0]) is int and isinstance(e[1], str)]


def _name(value):
    return LABELS.get(value, "AI") if isinstance(value, str) else "AI"


def _files(paths):
    for path in _rows(paths):
        if isinstance(path, str) and path:
            name = PureWindowsPath(path)
            yield name.name if name.anchor or ".." in name.parts else path


def role_work(turn, role):
    """The last two public results for this role in one turn. Internal tasks and errors stay private."""
    if not _visible(turn) or turn.get("short") or turn.get("unreadable"):
        return []
    jobs = [body for at, kind, body in events(turn) if kind == "helper" and isinstance(body, dict)
            and 0 <= at <= len(_rows(turn.get("answers")))]
    matching = [job for job in jobs if _visible(job) and job.get("role") == role
                and isinstance(job.get("provider"), str) and job["provider"] in LABELS]
    work = []
    for job in matching[-2:]:
        state = job.get("state")
        if state not in ("done", "limited", "stopped", "failed"):
            state = "done" if job.get("ok") is True else "not started" if job.get("waiting") else "unfinished"
        entry = {"provider": job["provider"], "state": state}
        work.append(entry)
        files, left = [], 300
        for path in _files(job.get("changed")):
            path = public_text(path, strict=True)
            if len(files) >= 6 or len(path) > left:
                entry["more_files"] = True
                break
            files.append(path)
            left -= len(path)
        if files:
            entry["changed"] = files
        # Identifiers are local to a turn. Never guess a match from the provider alone.
        ident = job.get("helper")
        if (state not in ("done", "limited") or not isinstance(ident, str) or not ident
                or sum(j.get("helper") == ident for j in jobs) != 1):
            continue
        reports = [r for r in _rows(turn.get("reports")) if _visible(r) and r.get("job") == ident
                   and r.get("provider") == job["provider"]]
        if not reports:
            # A direct reply has only one stored body. Recover it for the same
            # role even if it has fallen outside the two most recent exchanges.
            for answer in _rows(turn.get("answers")):
                author = answer.get("author") if _visible(answer) else None
                if _visible(author) and author.get("id") == ident and author.get("provider") == job["provider"]:
                    reports.append(answer)
            for rows in timeline(turn)[2]:
                for i, helper in writers(rows).items():
                    if helper == ident and rows[i][0] == job["provider"]:
                        reports.append({"text": rows[i][1]})
        if len(reports) == 1:
            report = reports[0]
            if report.get("state") == "limited":
                entry["state"] = "limited"
            if report.get("concurrent") is True:
                entry["warning"] = RECHECK
            if isinstance(report.get("text"), str):
                entry["report"] = textutil.clip_middle(public_text(report["text"], strict=True), 400)
    return work


def completed_text(parts, size=None):
    """Quote heading lines before clipping. A real gap or private heading must still end the block."""
    quoted = any(_QUOTE.search(text) for text in parts)
    if quoted:
        parts = [_QUOTE.sub(" ", text) for text in parts]
    if size is not None:
        parts = textutil.cut(parts, size)
    return (_QUOTED if quoted else WHOLE) + "\n\n".join(parts)


def answer_block(text):
    """Only a leading complete answer is public. Never scan private notes for another heading."""
    if not isinstance(text, str) or not text.startswith((WHOLE, _QUOTED)):
        return "", text
    quoted = text.startswith(_QUOTED)
    start = len(_QUOTED if quoted else WHOLE)
    boundary = _END.search(text, start)
    answer = text[start:boundary.start()] if boundary else text[start:]
    if quoted:
        answer = _UNQUOTE.sub("", answer)
    return answer, text[boundary.start() + 1:] if boundary else ""


def progress_text(text):
    """For the main AI, restore the answer and include the rest of the note as well."""
    if not text.startswith(_QUOTED):
        return text
    answer, notes = answer_block(text)
    return WHOLE + answer + ("\n" + notes if notes else "")


def _summary(text, author, stopped=False):
    """Short recovery records combine clarification pairs with the last answer."""
    replies, result = planner.split_answer(text)
    for later, question, words in replies:
        if question:
            yield author + _FINISHED if later is None else author, planner.as_typed(question)
        if words:
            yield "User", planner.as_typed(words)
    if not stopped:
        yield author, planner.as_typed(result)
    elif answer := answer_block(result)[0]:
        yield author + _FINISHED, planner.as_typed(answer)


def is_reply(author):
    return author in LABELS.values() or author == "AI" or author.endswith(_FINISHED)


def completed(rows):
    """A completion marks the preceding public blocks, not intervening helper or user events."""
    pending, finished = [], {}
    for index, (who, body) in enumerate(rows):
        if who in LABELS and isinstance(body, str):
            pending.append(index)
        elif who == COMPLETE and pending:
            count = body.get("messages") if isinstance(body, dict) else 1
            count = count if type(count) is int and 0 < count <= len(pending) else 1
            finished.update(dict.fromkeys(pending[-count:], index))
            pending.clear()
    return finished


def writers(rows):
    """Only an explicit, single-message completion links an earlier answer to a helper."""
    result = {}
    for i, end in completed(rows).items():
        marker = rows[end][1]
        if (_visible(marker) and marker.get("messages") == 1 and isinstance(marker.get("helper"), str)
                and marker["helper"]):
            result[i] = marker["helper"]
    return result


def timeline(turn):
    """The original request, the places after questions, and events before each answer or after the last."""
    answers = _rows(turn.get("answers"))
    rows = [[] for _ in range(len(answers) + 1)]
    for at, who, body in events(turn):
        if 0 <= at <= len(answers):
            rows[at].append((who, body))
        elif who == "" and isinstance(body, str):
            rows[-1].append((who, body))
    raw = turn.get("request")
    request, *added = planner.split_request(raw if isinstance(raw, str) else "", turn.get("sizes"))
    if turn.get("short"):
        request, *added = map(planner.as_typed, (request, *added))
    questions = [i for i, answer in enumerate(answers, 1) if isinstance(answer, dict)
                 and (answer.get("asked") or any(who == "" for who, _ in rows[i]))]
    # A retry folds additions into the request. Their positions can follow complete answers.
    placed, replies = {}, {}
    for at, row in enumerate(rows):
        for i, (who, n) in enumerate(row):
            if who == "":
                replies.setdefault(at, i + 1)
            elif who == "added" and type(n) is int and 0 <= n < len(added) and n not in placed:
                row[i] = ("", added[n])
                placed[n] = (at, i + 1)
    # Inbox messages recovered after a crash may be missing positions. Keep
    # each one behind the last known addition or question reply.
    known = [p for p in _rows(turn.get("added")) if type(p) is int and p >= 0]
    insert = defaultdict(list)
    at, after = 0, 0
    for i, place in enumerate(planner.placed(len(added), known, len(questions))):
        if i in placed:
            at, after = placed[i]
            continue
        if place and questions[place - 1] > at:
            at = questions[place - 1]
            after = replies.get(at, 0)
        insert[at, after].append(("", added[i]))
    for (i, after), additions in reversed(insert.items()):
        rows[i][after:after] = additions
    return request, set(questions), rows


def subwork(turn, *, role=None):
    """Only facts reported by a client. Never read its private child conversations."""
    if not _visible(turn):
        return ""
    rows = []
    for _, kind, event in events(turn):
        if kind not in ("native", "helper") or not _visible(event):
            continue
        if kind == "helper" and role is not None and event.get("role") != role:
            continue
        data = event.get("native")
        if not _visible(data):
            continue
        facts = {key: n for key in ("completed", "unconfirmed")
                 if type(n := data.get(key)) is int and 0 < n < 1_000_000}
        if files := list(dict.fromkeys(public_text(f, strict=True) for f in _files(data.get("files")))):
            facts["files"] = [textutil.one_line(name, 150) for name in files[:10] if name]
        if facts:
            rows.append({"parent": _name(event.get("provider")) + (" helper" if kind == "helper" else ""), **facts})
    if not rows:
        return ""
    return ("Reports of its own subagents, partial. Unconfirmed work may have changed files. "
            + textutil.clip_middle(json.dumps(rows[-6:], ensure_ascii=False), 960))


def messages(turn):
    """Mirror the conversation order, keeping only fields that belong to the chat."""
    if not _visible(turn):
        return
    answers = _rows(turn.get("answers"))
    request, _, timeline_rows = timeline(turn)
    yield "User", request
    for i, rows in enumerate(timeline_rows):
        finished = completed(rows)
        for index, (who, body) in enumerate(rows):
            if who == "":
                yield "User", body
            elif who in LABELS:
                yield LABELS[who] + (_FINISHED if index in finished else " progress"), body
            elif who == "helper" and _visible(body):
                if isinstance(body.get("speech"), str) and body["speech"]:
                    yield _name(body.get("provider")) + " meeting contribution", body["speech"]
                    continue
                state = body.get("state")
                if state not in ("limited", "stopped", "failed"):
                    state = "done" if body.get("ok") else "not started" if body.get("waiting") else "unfinished"
                files = ", ".join(_files(body.get("changed")))
                yield _name(body.get("provider")) + " helper", state + ("\n" + files if files else "")
        if i < len(answers) and _visible(answers[i]):
            answer = answers[i]
            main = _name(answer.get("provider") or turn.get("provider"))
            writer = answer.get("author")
            author = _name(writer["provider"]) if _visible(writer) and isinstance(writer.get("provider"), str) else main
            text = answer.get("text")
            if (turn.get("short") or answer.get("role") == "저장된 요약") and isinstance(text, str):
                yield from _summary(text, author)
            else:
                yield author, text
            yield main + " files", ", ".join(_files(answer.get("files")))
    if turn.get("short") and turn.get("stopped") and isinstance(turn.get("progress"), str):
        yield from _summary(turn["progress"], _name(turn.get("provider")), stopped=True)
    if files := ", ".join(_files(turn.get("files"))):
        label = _name(turn["provider"]) + " files" if turn.get("provider") else "Changed files"
        yield label, files
    if work := subwork(turn):
        yield "Subagent activity", work
    for report in _rows(turn.get("reports")):
        if _visible(report):
            # A search or paged excerpt can omit the separate helper status event.
            prefix = LIMITED if report.get("state") == "limited" else ""
            if report.get("concurrent") is True:
                prefix += RECHECK + " · "
            yield prefix + _name(report.get("provider")) + " helper report", report.get("text")


def public_messages(turn, *, users_only=False, helper=False):
    """Filter search results and helper context. The next main AI uses the original record."""
    for author, text in messages(turn):
        if isinstance(text, str) and text and (not users_only or author == "User"):
            text = public_text(text, strict=helper)
            if text:
                yield author, text


def recent_user(turn):
    """All public user messages in one turn, oldest first, including corrections and replies."""
    return [text for _, text in public_messages(turn, users_only=True)]


def _recorded(turn):
    """The messages as the recall tool quotes them, with pictures only by name."""
    for author, text in public_messages(turn):
        yield author, images.named(text)


def _read(label, turn, offset):
    """Page complete message bodies without skipping characters when a heading wraps to the next page."""
    header = HEAD + ("\n" + BLOCKED if blocked(turn) else "")
    result, position = header, 0
    for author, text in _recorded(turn):
        end = position + len(text)
        if offset < end:
            start = max(offset, position)
            title = f"\n\n[Turn {label} | {author} | text position {start}]\n"
            room = max(0, BUDGET - len(result) - len(title) - 96)
            if room:
                result += title + text[start - position:start - position + room]
            if start + room < end:
                return result + f"\n\nContinue with the same turn and offset={start + room}."
        position = end
    return result if result != header else "No public messages at this turn and offset."


def _recent(turn):
    first = latest = reply = report = progress = ""
    for author, text in _recorded(turn):
        if author == "User":
            if not first:
                first = "User · " + textutil.clip_middle(text, 130)
            else:
                latest = "Later user message · " + textutil.clip_middle(text, 110)
        elif is_reply(author):
            reply = author + " · " + textutil.clip_middle(text, 110)
        elif author.endswith(" progress") and not turn.get("stopped"):
            progress = author + " · " + textutil.clip_middle(text, 110)
        elif author.endswith("helper report"):
            report = author + " · " + textutil.clip_middle(text, 110)
    return "\n".join(filter(None, (first, latest, reply or report or progress))) or "No public messages."


def _matches(turn, pattern):
    position = 0
    for author, text in _recorded(turn):
        if match := pattern.search(text):
            start = max(0, match.start() - 100)
            piece = text[start:start + 400]
            excerpt = ("…" if start else "") + piece + ("…" if start + len(piece) < len(text) else "")
            yield f"{author} | text position {position + start}", excerpt
        position += len(text)


def recall(args, turns):
    """Read only the supplied newest-first (round, turn) pairs. No session or path selectors."""
    if not isinstance(args, dict) or args.keys() - {"query", "turn", "offset"}:
        return INVALID
    query, wanted, skip = args.get("query"), args.get("turn"), args.get("offset", 0)
    if (type(skip) is not int or skip < 0 or "turn" in args and (type(wanted) is not int or wanted <= 0)
            or "query" in args and (not isinstance(query, str) or not query.strip() or len(query) > 200)):
        return INVALID
    pattern = re.compile(re.escape(query), re.IGNORECASE) if query else None
    rows = []
    missing = False
    for number, turn in turns:
        if type(number) is not int or number < 1:
            continue
        if wanted and number < wanted:
            break
        if wanted and number != wanted:
            continue
        if not _visible(turn):
            if wanted:
                break
            continue
        label = f"{number}" + (" | live" if turn.get("live") is True else " | past")
        if turn.get("unreadable"):
            missing = True
            if not turn.get("short"):
                if wanted:
                    return f"Turn {number} could not be read."
                if pattern:
                    continue
                label += " | unreadable"
        if turn.get("short"):
            label += " | recovery summary"
        if turn.get("stopped"):
            label += " | stopped"
        if wanted and not pattern:
            return _read(label, turn, skip)
        if not pattern and skip:
            skip -= 1
            continue
        results = _matches(turn, pattern) if pattern else [("Summary", _recent(turn))]
        status = "\n" + BLOCKED if blocked(turn) else ""
        for author, text in results:
            if skip:
                skip -= 1
                continue
            rows.append(f"[Turn {label} | {author}]{status}\n{text}")
            status = ""
            if len(rows) == PAGE:
                unit = "matching messages" if pattern else "turns"
                rows.append(f"To check for more {unit}, repeat with offset={args.get('offset', 0) + PAGE}.")
                break
        if wanted or len(rows) >= PAGE:
            break
    if missing:
        rows.append("Some turns could not be read in full. Only available messages and recovery summaries are shown.")
    if not rows:
        return "No matching public messages at this offset."
    return "\n\n".join([HEAD, "Read a turn without query. Use its text position as offset to start at an excerpt.", *rows])
