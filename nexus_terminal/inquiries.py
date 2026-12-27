"""Translate native clarifying questions without granting tool permissions."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from . import outbox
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


def collect(clock, provider, batch):
    """(answers, their entries in the list of what the client still has to receive), or None if nobody can answer."""
    if not batch or not getattr(clock, "on_input", None):
        return None
    answers, noted = {}, []
    start = time.monotonic()
    try:
        for n, q in enumerate(batch, 1):
            clock.check_cancel()
            known = {row["id"] for row in clock.owed}
            selected = clock.on_input(provider, q, n, len(batch))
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


def _answers(clock, provider, batch, call):
    """For a request the client waits on: the answers go out with the reply. ``call`` is how the client will name it."""
    found = collect(clock, provider, batch)
    if not found:
        return None
    answers, rows = found
    for row in rows:
        row["state"] = outbox.SENT
    clock.replied[call] = rows
    first = next((n for n, row in enumerate(clock.owed) if row["state"] == outbox.WAITING), None)
    if first is not None:
        clock.owed.insert(first, {"id": "before", "kind": outbox.NOTE, "text": BEFORE, "state": outbox.WAITING})
    return answers


def exchange(question, answer):
    return f"Question: {question}{outbox.ANSWERED}{', '.join(answer)}"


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


ALONE = ("Nobody can answer questions during this part. Choose the most reasonable option yourself, "
         "say so in your result and continue.")


ASK_IN_TEXT = ("This question could not be shown. Ask at most 4 short questions with up to 9 options each, "
               "or write the question as your normal reply and end your turn.")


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
