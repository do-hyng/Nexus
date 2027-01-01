"""What the main AI still has to receive: messages of the user, answers to its questions and reports of helpers.

One list for all three, in the order they came up, kept with the saved request. An entry leaves it only when the
client showed that it has exactly this entry, so a stop, a crash or a failed write between two steps cannot lose one.
Nothing is sent again by itself: what is left goes out with the user's next message, and whatever may have arrived
all the same is marked as such.

What a task leaves behind is kept twice. The chat's own list goes to whoever takes the next message. The conversation that
worked on the task keeps its own copy with its link, since it counts as knowing that turn: another AI may come in between.
"""
from __future__ import annotations

import re
import uuid

from .textutil import cut

MESSAGE, ANSWER, REPORT, NOTE = KINDS = ("message", "answer", "report", "note")
FINISHED = "[Nexus] This helper finished the request. Preserve the result. Do not run the work again.\n"
# waiting: goes out next. sent: on its way, and nobody knows yet whether it arrived. kept: a report that its helper's caller fetches.
WAITING, SENT, KEPT = STATES = ("waiting", "sent", "kept")

LATE = ("[Nexus] These helper reports arrived after your last message. Check them against the request, finish what is still "
        "open, and add only what is new.")
UNSURE = "[Nexus] It is not certain whether you already have some of the following. Act on it only once."
EARLIER = ("[Nexus] An earlier task ended before the following had reached the AI that worked on it. Whatever comes after it here is "
           "newer and decides what of it still applies.")
ANSWERED = "\nThe user answered: "
REPORTS = 12_000  # characters for reports from an earlier task. Each gets a fair share, so a short one stays whole.


def name(number, turn):
    """The id of something the user said: which of their words in that turn, counted from 0 for the request."""
    return f"{number}@{turn}"


def place(row):
    """(turn, number) of an entry. A report has no number, and versions before 0.3.1 noted neither."""
    found = re.fullmatch(r"(.+)@(\d+)", row["id"])
    return (int(found[2]), int(found[1]) if found[1].isdecimal() else None) if found else (None, None)


def add(rows, kind, text, ident="", state=WAITING):
    """Note something once: an id that is already there is the same entry."""
    ident = ident or uuid.uuid4().hex[:12]
    row = next((r for r in rows if r["id"] == ident), None)
    if row is None:
        row = {"id": ident, "kind": kind, "text": text, "state": state}
        rows.append(row)
    return row


HALTED = "+halted"  # ends the id of a report that Nexus wrote itself, about a helper that ended with its task


def halted(row):
    """Known by its id, never by its words: a report of an AI may quote anything."""
    return row["kind"] == REPORT and row["id"].partition("@")[0].endswith(HALTED)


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


def carried(rows, turn):
    """What the task that ends here leaves for the user's next message."""
    return [{**row, "id": row["id"] if place(row)[0] else name(row["id"], turn),
             "state": SENT if row["state"] == SENT else WAITING, "earlier": True} for row in lasting(rows)]


def dated(rows, links, turn):
    """Versions before 0.3.1 noted neither the turn of an entry nor who lacks it. ``turn``: the last one that ended."""
    old = [row for row in rows if not place(row)[0]]
    for row in old:
        row["id"] = name(row["id"], turn)
    for link in links.values() if old else ():
        if link["round"] == turn:  # it worked on that turn, so it counts as knowing it
            link.setdefault("missed", [dict(row) for row in old])


def holds(link, row):
    """Whether the turn this entry belongs to is part of that conversation. It then lacks only what it has missed."""
    return (place(row)[0] or float("inf")) <= link.get("round", 0)


def due(link, left):
    """What a conversation still has to hear about earlier tasks, oldest first. ``left``: for whoever comes next."""
    missed = link.get("missed", [])
    known = {row["id"] for row in missed}
    return [*missed, *(row for row in left if row["id"] not in known and not holds(link, row))]


def still_unread(rows, links):
    """Whoever took a later turn was told then. Only the old conversation itself still lacks it."""
    latest = max((link["round"] for link in links.values()), default=0)
    return [row for row in rows if (place(row)[0] or latest) >= latest]


def split(rows):
    """(left over from an earlier task, part of this one)"""
    return [row for row in rows if row.get("earlier")], [row for row in rows if not row.get("earlier")]


def unread(rows):
    """Entries of an earlier task. The user's words are never shortened."""
    if not rows:
        return ""
    texts = iter(cut([row["text"] for row in rows if row["kind"] == REPORT], REPORTS))
    lead = {REPORT: "Report of a helper:\n", MESSAGE: "The user wrote:\n"}
    parts = [lead.get(row["kind"], "") + (next(texts) if row["kind"] == REPORT else row["text"]) for row in rows]
    return "\n\n".join((EARLIER, *([UNSURE] if any(row["state"] == SENT for row in rows) else []), *parts))


def words(rows, wrap=lambda text: text):
    """One message for the client. A report is never presented as something the user said."""
    said = "\n\n".join(row["text"] for row in rows if row["kind"] != REPORT)
    late = reports(rows)
    if late and not all(row["text"].startswith(FINISHED) for row in rows if row["kind"] == REPORT):
        late = f"{LATE}\n\n{late}"
    return "\n\n".join(filter(None, (said and wrap(said), late)))


def again(rows):
    """The same after an interruption. What was on its way may have arrived, so the client is told."""
    rows = lasting(rows)
    return "\n\n".join(filter(None, (UNSURE if any(row["state"] == SENT for row in rows) else "", words(rows))))


def valid(rows):
    return isinstance(rows, list) and all(
        isinstance(row, dict) and row.keys() - {"earlier"} == {"id", "kind", "text", "state"} and row.get("earlier", True) is True
        and all(isinstance(row[k], str) for k in ("id", "kind", "text", "state"))
        and row["kind"] in KINDS and row["state"] in STATES for row in rows)
