"""Translate native clarifying questions without granting tool permissions."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from . import images, outbox
from .transport import Interrupted


@dataclass(frozen=True)
class Inquiry:
    key: str
    text: str
    labels: tuple[str, ...]
    details: tuple[str, ...]
    multiple: bool
    custom: bool

    def display(self):
        options = [f"{n}. {v}" for n, v in enumerate(self.details, 1)]
        return "\n".join((self.text, *options))


def _plain(value, limit, *, empty=False):
    return (isinstance(value, str) and (empty or value.strip()) and len(value) <= limit
            and not re.search(r"[\x00-\x08\x0b-\x1f\u200b\u202a-\u202e\u2066-\u2069\ufeff]", value))


def parse(raw, *, claude=False):
    """Validate a whole batch before asking. Unknown and secret prompts stay unsupported."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 4:
        return ()
    batch = []
    for item in raw:
        if not isinstance(item, dict) or item.get("isSecret", False) is not False:
            return ()
        text = item.get("question")
        key = text if claude else item.get("id")
        if (not _plain(text, 4000) or not _plain(key, 4000 if claude else 128)
                or any(q.key == key for q in batch)):
            return ()
        options = item.get("options")
        if options is None:
            options = []
        if not isinstance(options, list) or len(options) > 9 or claude and not options:
            return ()
        labels, details = [], []
        for option in options:
            if not isinstance(option, dict):
                return ()
            name = option.get("label")
            detail = option.get("description") or ""
            if (not _plain(name, 512) or "\n" in name or name in labels
                    or not _plain(detail, 2000, empty=True)):
                return ()
            labels.append(name)
            details.append(name + (" — " + detail if detail else ""))
        many = item.get("multiSelect", False) if claude else False
        custom = claude or not labels or item.get("isOther", False)
        if type(many) is not bool or type(custom) is not bool:
            return ()
        batch.append(Inquiry(key, text, tuple(labels), tuple(details), many, custom))
    return tuple(batch)


BEFORE = "[Nexus] The user sent the next message before answering your question. The answer is newer."


SKIPPED = "(skipped)"  # Antigravity's own word for a question that the user leaves out


def collect(clock, provider, batch, *, skip=False):
    """(answers, their entries in the list of what the client still has to receive), or None if nobody can answer.

    ``skip``: the client goes on without an answer that the user leaves out."""
    if not batch or not getattr(clock, "on_input", None):
        return None
    answers, noted = {}, []
    start = time.monotonic()
    try:
        for n, q in enumerate(batch, 1):
            clock.check_cancel()
            known = {row["id"] for row in clock.owed}
            selected = clock.on_input(provider, q, n, len(batch))
            if selected or not skip or selected is None:
                if (not selected or not q.multiple and len(selected) != 1
                        or not all(isinstance(v, str) and v.strip() and (q.custom or v in q.labels)
                                   for v in selected)):
                    raise Interrupted("permission", "질문에 대한 답변을 확인할 수 없습니다.")
                answers[q.key] = selected
            # The client gets all answers at once or none. Until then a stop must not lose one.
            # The window notes an answer together with its own record of it.
            row = next((r for r in clock.owed if r["kind"] == outbox.ANSWER and r["id"] not in known), None)
            noted.append(row or outbox.add(clock.owed, outbox.ANSWER, exchange(q.text, selected)))
            clock.check_cancel()
        return answers, noted
    finally:
        elapsed = time.monotonic() - start
        clock.last += elapsed
        clock.deadline += elapsed


def _answers(clock, provider, batch, call, *, skip=False):
    """For a request the client waits on: the answers go out with the reply. ``call`` is how the client will name it."""
    found = collect(clock, provider, batch, skip=skip)
    if not found:
        return None
    answers, rows = found
    for row in rows:
        row["state"] = outbox.SENT
    clock.replied[call] = rows
    first = next((n for n, row in enumerate(clock.owed) if row["state"] == outbox.WAITING), None)
    if first is not None:
        clock.owed.insert(first, {"id": "before", "kind": outbox.NOTE, "text": BEFORE, "state": outbox.WAITING})
    return images.named(answers)  # such a reply takes words only


def exchange(question, answer):
    return f"Question: {question}{outbox.ANSWERED}{', '.join(answer) or SKIPPED}"


def codex_reply(event, worker, turn, pending, clock, thread):
    params = event.get("params")
    if (not isinstance(params, dict) or not turn or not worker.started
            or params.get("threadId") != thread or params.get("turnId") != turn
            or not _plain(params.get("itemId"), 512) or params["itemId"] in pending
            or params.get("permissions") or params.get("approval")):
        return None
    answers = _answers(clock, "codex", parse(params.get("questions")), ("request", thread, event["id"]))
    if not answers:
        return None
    return {"id": event["id"], "result": {"answers": {k: {"answers": v} for k, v in answers.items()}}}


ALONE = "Nobody can answer questions during this part. Decide yourself."


ASK_IN_TEXT = ("This question could not be shown. At most 4 short questions with up to 9 options each can be. "
               "The user also reads a question in your normal reply.")


def codex_message(item, clock):
    """Codex may ask in a message and work on, or sleep until the user writes back. True once that message is on its way."""
    rows = item.get("questions")
    if item.get("type") != "agentMessage" or item.get("delivery") != "async" or not isinstance(rows, list):
        return False
    if not getattr(clock, "on_input", None):
        outbox.add(clock.owed, outbox.NOTE, ALONE)
        return True
    batch = parse([{"id": str(n), "question": row.get("title"), "isOther": True,
                    "options": [{"label": name} for name in row["options"]] if isinstance(row.get("options"), list) else []}
                   for n, row in enumerate(rows) if isinstance(row, dict)])
    if not batch or len(batch) != len(rows):
        return False  # shown as an ordinary message, which the user can answer in the chat
    collect(clock, "codex", batch)  # the answers travel like messages, in the order they were given
    clock.store()
    return True


def _form(schema):
    """Antigravity asks with a form. For each question: what the user sees, the value behind each option, and the field for other words."""
    fields = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(fields, dict) or not 1 <= len(fields) <= 40:
        return []
    found = []
    for key, field in fields.items():
        if not isinstance(field, dict):
            return []
        if key.endswith("_other") and key.removesuffix("_other") in fields:
            continue
        many = field.get("type") == "array"
        source = field.get("items") if many else field
        text = field.get("title") or field.get("description")
        if field.get("type") not in ("string", "array") or not isinstance(source, dict) or not _plain(text, 4000):
            return []
        rows = source.get("anyOf") or source.get("oneOf") or []
        values = {}
        for option in rows if isinstance(rows, list) else [None]:
            name, value = (option.get("title"), option.get("const")) if isinstance(option, dict) else (None, None)
            if not _plain(name, 4000) or not isinstance(value, str) or " ".join(name.split()) in values:
                return []
            values[" ".join(name.split())] = value
        other = key + "_other" if key + "_other" in fields else None if values else key
        if many and not values or "enum" in source:
            return []
        found.append((Inquiry(key, text, tuple(values), tuple(values), many, other is not None), values, other))
    return found


def agy_reply(params, clock):
    """The client waits for its form. What the user skips, and what nobody can answer, it decides itself."""
    form = _form(params.get("requestedSchema")) if params.get("mode") == "form" and _plain(params.get("toolCallId"), 512) else []
    answers = _answers(clock, "agy", [q for q, _, _ in form], params.get("toolCallId"), skip=True) or {}
    content = {}
    for q, values, other in form:
        picked = [values[v] for v in answers.get(q.key, ()) if v in values]
        if picked:
            content[q.key] = picked if q.multiple else picked[0]
        if own := [v for v in answers.get(q.key, ()) if v not in values]:
            content[other] = own[0]
    return {"action": "accept", "content": content} if content else {"action": "decline"}


def claude_reply(event, worker, clock):
    data = event["request"]
    args = data.get("input")
    if (not worker.interactive or not getattr(worker, "started", False) or not worker.remote
            or event.get("session_id") not in (None, worker.remote) or not isinstance(args, dict)
            or not _plain(data.get("tool_use_id"), 512) or data.get("tool_name") != "AskUserQuestion"
            or data.get("subtype") != "can_use_tool"):
        return None
    answers = _answers(clock, "claude", parse(args.get("questions"), claude=True), data["tool_use_id"])
    if not answers:
        return None
    updated = {"questions": args["questions"], "answers": {k: ", ".join(v) for k, v in answers.items()}}
    return {"type": "control_response", "response": {
        "request_id": event["request_id"], "subtype": "success",
        "response": {"behavior": "allow", "toolUseID": data["tool_use_id"], "updatedInput": updated}}}
