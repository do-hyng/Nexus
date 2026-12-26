"""Translate native clarifying questions without granting tool permissions."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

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


def collect(clock, provider, batch):
    if not batch or not getattr(clock, "on_input", None):
        return None
    answers = {}
    start = time.monotonic()
    try:
        for n, q in enumerate(batch, 1):
            clock.check_cancel()
            selected = clock.on_input(provider, q, n, len(batch))
            clock.check_cancel()
            if (not selected or not q.multiple and len(selected) != 1
                    or not all(isinstance(v, str) and v.strip() and (q.custom or v in q.labels)
                               for v in selected)):
                raise Interrupted("permission", "질문에 대한 답변을 확인할 수 없습니다.")
            answers[q.key] = selected
        return answers
    finally:
        elapsed = time.monotonic() - start
        clock.last += elapsed
        clock.deadline += elapsed


def codex_reply(event, worker, turn, pending, clock):
    params = event.get("params")
    if (not isinstance(params, dict) or not turn or not worker.started
            or params.get("threadId") != worker.remote or params.get("turnId") != turn
            or not _plain(params.get("itemId"), 512) or params["itemId"] in pending
            or params.get("permissions") or params.get("approval")):
        return None
    answers = collect(clock, "codex", parse(params.get("questions")))
    if not answers:
        return None
    return {"id": event["id"], "result": {"answers": {k: {"answers": v} for k, v in answers.items()}}}


ALONE = ("Nobody can answer questions during this part. Choose the most reasonable option yourself, "
         "say so in your result and continue.")


ASK_IN_TEXT = ("This question could not be shown. Ask at most 4 short questions with up to 9 options each, "
               "or write the question as your normal reply and end your turn.")


def codex_message(item, clock):
    """Codex may ask in a message and work on, or sleep until the user writes back. Returns that message."""
    rows = item.get("questions")
    if item.get("type") != "agentMessage" or item.get("delivery") != "async" or not isinstance(rows, list):
        return ""
    if not getattr(clock, "on_input", None):
        return ALONE
    batch = parse([{"id": str(n), "question": row.get("title"), "isOther": True,
                    "options": [{"label": name} for name in row["options"]] if isinstance(row.get("options"), list) else []}
                   for n, row in enumerate(rows) if isinstance(row, dict)])
    if len(batch) != len(rows):
        return ""  # shown as an ordinary message, which the user can answer in the chat
    answers = collect(clock, "codex", batch)
    return "\n".join(f"{q.text}\n→ {', '.join(answers[q.key])}" for q in batch)


def claude_reply(event, worker, clock):
    data = event["request"]
    args = data.get("input")
    if (not worker.interactive or not getattr(worker, "started", False) or not worker.remote
            or event.get("session_id") not in (None, worker.remote) or not isinstance(args, dict)
            or not _plain(data.get("tool_use_id"), 512) or data.get("tool_name") != "AskUserQuestion"
            or data.get("subtype") != "can_use_tool"):
        return None
    answers = collect(clock, "claude", parse(args.get("questions"), claude=True))
    if not answers:
        return None
    updated = {"questions": args["questions"], "answers": {k: ", ".join(v) for k, v in answers.items()}}
    return {"type": "control_response", "response": {
        "request_id": event["request_id"], "subtype": "success",
        "response": {"behavior": "allow", "toolUseID": data["tool_use_id"], "updatedInput": updated}}}
