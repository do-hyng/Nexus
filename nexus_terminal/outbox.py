"""What the main AI still has to receive: messages of the user, answers to its questions and reports of helpers.

One list for all three, in the order they came up, kept with the saved request. An entry leaves it only when the
client showed that it has exactly this entry, so a stop, a crash or a failed write between two steps cannot lose one.
Nothing is sent again by itself: what is left goes out with the user's next message, and whatever may have arrived
all the same is marked as such.
"""
from __future__ import annotations

import uuid

from .textutil import cut

MESSAGE, ANSWER, REPORT, NOTE = KINDS = ("message", "answer", "report", "note")
# waiting: goes out next. sent: on its way, and nobody knows yet whether it arrived. kept: a report that its helper's caller fetches.
WAITING, SENT, KEPT = STATES = ("waiting", "sent", "kept")

LATE = ("[Nexus] These helper reports arrived after your last message. Check them against the request, finish what is still "
        "open, and add only what is new.")
UNSURE = "[Nexus] It is not certain whether you already have some of the following. Act on it only once."
EARLIER = ("[Nexus] The task before this message ended before the following had reached the AI that worked on it. The newest message "
           "decides what of it still applies.")
REPORTS = 12_000  # characters for reports from an earlier task. Each gets a fair share, so a short one stays whole.


def add(rows, kind, text, ident="", state=WAITING):
    """Note something once: an id that is already there is the same entry."""
    ident = ident or uuid.uuid4().hex[:12]
    row = next((r for r in rows if r["id"] == ident), None)
    if row is None:
        row = {"id": ident, "kind": kind, "text": text, "state": state}
        rows.append(row)
    return row


def drop(rows, gone):
    """Take out what arrived. True when something was still there."""
    ids = {row["id"] for row in gone}
    left = [row for row in rows if row["id"] not in ids]
    changed = len(left) != len(rows)
    rows[:] = left
    return changed


def lasting(rows):
    """A note of Nexus belongs to the moment. Everything else must not get lost."""
    return [row for row in rows if row["kind"] != NOTE]


def reports(rows):
    return "\n\n".join(row["text"] for row in rows if row["kind"] == REPORT)


def carried(rows):
    """What the task that ends here leaves for the user's next message."""
    return [{**row, "state": SENT if row["state"] == SENT else WAITING, "earlier": True} for row in lasting(rows)]


def split(rows):
    """(left over from an earlier task, part of this one)"""
    return [row for row in rows if row.get("earlier")], [row for row in rows if not row.get("earlier")]


def unread(rows, known=""):
    """Entries of an earlier task. The user's words are never shortened. ``known``: a summary that goes out with them."""
    known += "\n"
    texts = iter(cut([row["text"] for row in rows if row["kind"] == REPORT], REPORTS))
    parts, unsure = [], False
    for row in rows:
        if row["kind"] == REPORT:
            text = "Report of a helper:\n" + next(texts)
        elif row["kind"] == ANSWER:
            question, _, answer = row["text"].partition("\nThe user answered: ")
            text = "" if question.removeprefix("Question: ") in known and f": {answer}\n" in known else row["text"]
        else:
            text = "" if f": {row['text']}\n" in known else f"The user wrote:\n{row['text']}"
        if text:
            parts.append(text)
            unsure = unsure or row["state"] == SENT
    return "\n\n".join((EARLIER, *([UNSURE] if unsure else []), *parts)) if parts else ""


def words(rows, wrap=lambda text: text):
    """One message for the client. A report is never presented as something the user said."""
    said = "\n\n".join(row["text"] for row in rows if row["kind"] != REPORT)
    late = reports(rows)
    return "\n\n".join(filter(None, (said and wrap(said), late and f"{LATE}\n\n{late}")))


def again(rows):
    """The same after an interruption. What was on its way may have arrived, so the client is told."""
    rows = lasting(rows)
    return "\n\n".join(filter(None, (UNSURE if any(row["state"] == SENT for row in rows) else "", words(rows))))


def valid(rows):
    return isinstance(rows, list) and all(
        isinstance(row, dict) and row.keys() - {"earlier"} == {"id", "kind", "text", "state"} and row.get("earlier", True) is True
        and all(isinstance(row[k], str) for k in ("id", "kind", "text", "state"))
        and row["kind"] in KINDS and row["state"] in STATES for row in rows)
