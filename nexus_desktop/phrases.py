"""The words of each client's own screen.

A client tells Nexus what it does and says: commands, files, output, thoughts and tokens. The words around them
it only draws in its own terminal, so they stand here the way Claude Code 2.1, Codex 0.180 and Antigravity 1.6
draw them. Like the commands next to them they are English in every language of the app.
"""
from __future__ import annotations

import random
import re
import time

from nexus_terminal.steps import COMMAND, DENIED, EDIT, FAILED, OK, PLAN, READ, RUNNING, SEARCH, STOPPED, THINK, TOOL, UNKNOWN, WEB

ALONE = frozenset((EDIT, PLAN))  # a line of its own, never part of a group
# Which steps in a row share one line.
GROUPS = {"claude": ((SEARCH, READ, COMMAND, THINK),), "codex": ((SEARCH, READ, COMMAND, WEB, TOOL, THINK),)}
VERBS = ("Actioning", "Baking", "Brewing", "Churning", "Cogitating", "Cooking", "Crafting", "Crunching", "Deliberating", "Forging", "Galloping",
         "Harmonizing", "Ideating", "Infusing", "Noodling", "Orchestrating", "Percolating", "Pondering", "Puzzling", "Reticulating", "Ruminating",
         "Simmering", "Stewing", "Synthesizing", "Tempering", "Whirring", "Working", "Wrangling")
PAST = "Baked", "Brewed", "Churned", "Cogitated", "Cooked", "Crunched", "Sautéed", "Worked"
BUSY = {"read": "Reading file...", "write": "Editing files...", "command": "Running command...", "web": "Searching the web..."}
HINT = 5, 300  # lines and characters of a running command


def count(number, one, many=""):
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def duration(seconds):
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


def together(provider, first, kind):
    """Whether a step joins the line that began with ``first``."""
    return first not in ALONE and kind not in ALONE and (
        first == kind and kind not in (WEB, TOOL) or any(first in group and kind in group for group in GROUPS.get(provider, ())))


def did(step):
    """Only what a client confirmed counts. A command that failed did run."""
    return step["state"] == OK or step["kind"] == COMMAND and step["state"] == FAILED and step["code"] is not None


def names(steps):
    return list(dict.fromkeys(name for step in steps for name in step["title"].split(", ") if name))


def first_line(text):
    line, _, more = text.strip().partition("\n")
    return line + " …" if more else line


def call(name, *about):
    return name, f"({', '.join(filter(None, about))})" if any(about) else ""


# Questions with choices --------------------------------------------------------
POINTER = {"claude": "❯", "codex": "›", "agy": ">"}
BOXES = {"claude": ("[ ]", "[✔]"), "agy": ("[ ]", "[x]")}
OTHER = {"claude": "Type something else", "codex": "None of the above", "agy": "Write-in..."}
NEITHER = {"codex": "None of the above"}  # in this client the last row is an answer of its own
SOON = "You can answer in a moment"  # Claude Code, as long as the user types


def submits(provider, more):
    """Claude Code ends a list with several picks with a row that submits it. In the others Enter does that anywhere."""
    return ("Next" if more else "Submit") if provider == "claude" else ""


def question_keys(provider, row, *, many, count, more, options, enter):
    """The line below a question, without the keys that Nexus has no use for. ``row``: "option", "text" or "submit"."""
    if provider == "claude":
        act = (f"{enter} to {'confirm' if many else 'submit'}" if row != "option" else
               "space to toggle" if many else "enter to select")
        return f"↑/↓ to navigate · {act} · esc to cancel"
    last = count > 1 and not more
    if provider == "codex":
        return f"{enter} to submit {'all' if last else 'answer'} | esc to interrupt"
    done = f"{enter} submit{' all' * last}"
    if row == "text":
        return f"{done} · esc {'back' if options else 'skip'}"
    return f"↑/↓ navigate · {'space toggle · ' * many}{done if many or last else 'enter select'} · esc skip"


# What one step is called -----------------------------------------------------
def _codex(step, live):
    title = first_line(step["title"])
    if step["kind"] == COMMAND and step["state"] == DENIED:
        return "Did not run", title
    if step["kind"] == EDIT:
        many = len(names([step]))
        return {"add": "Added", "delete": "Deleted"}.get(step["change"], "Edited"), title if many < 2 else count(many, "file")
    return {READ: ("Reading" if live else "Read", title), SEARCH: ("Searching" if live else "Searched", title),
            COMMAND: ("Running" if live else "Ran", title), TOOL: ("Calling" if live else "Called", title.replace(" · ", ".")),
            WEB: ("Searching the web" if live else "Searched the web for", "" if live and not title else title)}[step["kind"]]


def shell(step):
    """Claude Code has two, and calls each by its own name."""
    return step.get("tool") or "Bash"


def _claude(step, live):
    title = first_line(step["title"])
    if step["kind"] == EDIT:
        return call("Write" if step["change"] == "add" else "Update", title)
    if step["kind"] == COMMAND and step["state"] == DENIED:
        return call(shell(step), title)
    if step["kind"] == WEB:
        return call("Fetch", title) if re.match(r"https?://", title) else call("Web Search", f'"{title}"' if title else "")
    if step["kind"] == TOOL:
        *name, about = title.split(" · ") if " · " in title else (title, "")
        return call(" - ".join(name), about)
    return _summary([step], live), ""


def _agy(step, live):
    title = first_line(step["title"])
    if step["kind"] == COMMAND and step["state"] == DENIED:
        return "Did not run", f"({title})"
    if step["kind"] == EDIT:
        return "Editing" if live else "Edited", f"{count(len(names([step])), 'file')} ({title})"
    return {READ: ("Exploring" if live else "Explored", f"{count(len(names([step])), 'file')} ({title})"),
            SEARCH: ("Searching" if live else "Searched", f"code for {title}"),
            WEB: ("Searching" if live else "Searched", f"the web for {title}"),
            COMMAND: ("Running" if live else "Ran", f"({title})"), TOOL: ("Running" if live else "Ran", f"({title})")}[step["kind"]]


SINGLE = {"codex": _codex, "claude": _claude, "agy": _agy}


# What several steps are called --------------------------------------------------
def _summary(steps, live):
    """Claude Code's own summary: one sentence with the numbers of each kind."""
    parts = []
    for kind, words, one, many in ((SEARCH, ("searching for", "searched for"), "pattern", ""), (READ, ("reading", "read"), "file", ""),
                                   (EDIT, ("editing", "edited"), "file", ""), (WEB, ("doing", "did"), "web search", "web searches"),
                                   (TOOL, ("calling", "called"), "tool", ""), (COMMAND, ("running", "ran"), "shell command", "")):
        mine = [s for s in steps if s["kind"] == kind]
        if number := len(names(mine)) if kind in (READ, EDIT) else len(mine):
            parts.append(f"{words[not live]} {count(number, one, many)}")
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def _tools(steps, live):
    """Codex counts calls and names the last one."""
    if live or len(steps) == 1:
        return " ".join(filter(None, _codex(steps[-1], live)))
    if all(s["kind"] == COMMAND for s in steps):
        return f"Ran {count(len(steps), 'command')}"
    if all(s["kind"] == EDIT for s in steps):
        return f"Edited {count(len(names(steps)), 'file')}"
    return f"{count(len(steps), 'tool call')} · " + " ".join(filter(None, _codex(steps[-1], False)))


def _explored(steps, live):
    """Antigravity names each kind for itself, and the last command in full."""
    parts = []
    for kind in dict.fromkeys(s["kind"] for s in steps):
        mine = [s for s in steps if s["kind"] == kind]
        if kind in (READ, EDIT):
            files = names(mine)
            word = {READ: ("Exploring", "Explored"), EDIT: ("Editing", "Edited")}[kind][not live]
            parts.append(f"{word} {count(len(files), 'file')} ({', '.join(files[:4])}{', …' * (len(files) > 4)})")
        elif kind == COMMAND and len(mine) > 1 and not live:
            parts.append(f"Ran {count(len(mine), 'command')} (+{len(mine) - 1} · {first_line(mine[-1]['title'])})")
        else:
            parts.append(" ".join(_agy(mine[-1], live)))
    return " · ".join(parts)


TOGETHER = {"codex": _tools, "claude": _summary, "agy": _explored}


def _over(steps):
    """Steps that all came to nothing have no numbers to tell."""
    if any(s["kind"] == THINK for s in steps):
        return f"Thought for {duration(sum(s.get('seconds', 0) for s in steps if s['kind'] == THINK))}"
    states = {s["state"] for s in steps}
    return next(word for state, word in ((FAILED, "Failed"), (STOPPED, "Interrupted"), (UNKNOWN, "No result"), (DENIED, "Denied"),
                                         (OK, "Done"), (RUNNING, "Working")) if state in states)


def tight(provider, title):
    """Only Claude Code writes what a call is about right behind its name: Update(pricing.py)."""
    return provider == "claude" and title.startswith("(")


def one(provider, step, seconds=0):
    """A single step: the word for it and what it is about."""
    if step["kind"] == PLAN:
        return "Updated Plan", next((text for state, text in step["items"] if state == "active"), "")
    if step["kind"] == THINK:
        return ("Thinking" if step["state"] == RUNNING else f"Thought for {duration(step.get('seconds', 0))}"), ""
    if step["state"] == RUNNING and provider == "claude" and step["kind"] in (READ, SEARCH, COMMAND):
        return doing(provider, [step], seconds), ""
    return SINGLE.get(provider, _codex)(step, step["state"] == RUNNING)


def doing(provider, steps, seconds=0):
    """The line of a group while one of its steps runs. Side by side, the one that began last can be over first."""
    running = [s for s in steps if s["state"] == RUNNING and s["kind"] != THINK]
    if not running:
        return "Thinking"
    # Claude Code counts the whole group. The others name what runs right now.
    shown = [s for s in steps if s["kind"] != THINK and (s["state"] == RUNNING or did(s))] if provider == "claude" else running[-1:]
    text = TOGETHER.get(provider, _tools)(shown, True)
    return text + (f" · {duration(seconds)}" if seconds >= 2 else "") + "…" * (provider == "claude")


def done(provider, steps):
    """The line of a group, or of a whole piece of work, when nothing runs any more."""
    ran = [s for s in steps if did(s) and s["kind"] not in (THINK, PLAN)]
    return TOGETHER.get(provider, _tools)(ran, False) if ran else _over(steps)


def hint(provider, step):
    """The command, file or pattern beside Claude Code's running count."""
    if provider != "claude" or step["state"] != RUNNING or step["kind"] not in (READ, SEARCH, COMMAND) or not step["title"]:
        return []
    if step["kind"] != COMMAND:
        return [step["title"] if step["kind"] == READ else f'"{step["title"]}"']
    lines, size = HINT
    text = step["title"]
    short = "\n".join(text[:size].split("\n")[:lines])
    return ["$ " + short + "…" * (len(short) < len(text))]


def change(provider, step):
    """How Claude Code words the size of a change. The other two put numbers behind the name."""
    if provider != "claude" or step["kind"] != EDIT or step["state"] != OK:
        return ""
    added, removed = step["added"], step["removed"]
    if step["change"] == "add":
        return f"Wrote {count(added, 'line')} to {first_line(step['title'])}"
    parts = [f"{word} {count(number, 'line')}" for word, number in (("added", added), ("removed", removed)) if number]
    return ", ".join(parts)[:1].upper() + ", ".join(parts)[1:]


def remark(provider, step):
    """The short result behind a line."""
    parts = []
    if step["state"] == FAILED:
        parts.append({"codex": "exit {}", "agy": "exit code: {}"}.get(provider, "exit code {}").format(step["code"]) if step["code"] else "failed")
    elif word := {DENIED: "denied", STOPPED: "interrupted", UNKNOWN: "no result"}.get(step["state"]):
        parts.append(word)
    elif step["kind"] == SEARCH and step["code"] == 1:
        parts.append("no matches")
    if step["kind"] == PLAN:
        parts.append(f"{sum(s == 'done' for s, _ in step['items'])}/{len(step['items'])} complete")
    if step["kind"] == READ and step["state"] == OK and step["count"]:
        parts.append(count(step["count"], "line"))
    if step.get("seconds", 0) >= 1 and step["state"] != RUNNING and step["kind"] != THINK:
        parts.append(duration(step["seconds"]))
    return " · ".join(parts)


def refusals(steps):
    """The commands that did not run. A failed one is marked on its own line: agents often try something
    else afterwards, so a number here would read as if the whole work had failed."""
    refused = sum(s["state"] == DENIED for s in steps)
    return f"{refused} denied" if refused else ""


def worked(seconds, ended=None):
    """How Codex folds a finished turn. ``ended`` is missing in chats of earlier versions."""
    now = time.localtime(ended)
    return f"Worked for {duration(seconds)}" + (f" • {now.tm_hour % 12 or 12}:{now.tm_min:02} {'AP'[now.tm_hour >= 12]}M" if ended else "")


def finished(seconds):
    """How Claude Code ends a turn. The same turn keeps its word when the chat is opened again."""
    return f"{PAST[int(seconds * 100) % len(PAST)]} for {duration(seconds)}"


# The line with the spinner ------------------------------------------------------
def verb():
    return random.choice(VERBS)


def heading(provider, thought):
    """What a client shows of its thoughts in the status line: Codex the last title, Antigravity the last paragraph."""
    if provider == "codex":
        titles = re.findall(r"\*\*([^*\n]+)\*\*", thought)
        return titles[-1].strip() if titles else ""
    if provider == "agy":
        return next((re.sub(r"[*`#]+", "", line).strip() for line in reversed(thought.split("\n")) if line.strip(" *#`")), "")
    return ""


def status(provider, word, title="", action=""):
    if provider == "claude":
        return word + "…"
    if provider == "agy":
        return title or BUSY.get(action, "Generating...")
    return title or "Working"


def interrupt(provider):
    return "esc to cancel" if provider == "agy" else "esc to interrupt"


def stopped(provider):
    return {"claude": "Interrupted · What should Claude do instead?", "codex": "Conversation interrupted",
            "agy": "Interrupted · What should Antigravity CLI do instead?"}.get(provider, "Interrupted")


def compacted(provider):
    return "Context compacted" if provider == "codex" else "Conversation compacted"
