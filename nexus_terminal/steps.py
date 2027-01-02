"""One shape for what the three clients report while they work.

Codex, Claude Code and Antigravity each name their tools, results and changes
differently. The window only sees a Step, so a command, an edit or a plan looks
the same wherever it ran. Nothing here asks a client for more than it already
sends, and nothing here reaches a model.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from difflib import unified_diff
from itertools import count
import re
import time

from .textutil import clean, public_text, streaming

READ, SEARCH, EDIT, COMMAND, WEB, THINK, PLAN, TOOL = KINDS = (
    "read", "search", "edit", "command", "web", "think", "plan", "tool")
RUNNING, OK, FAILED, DENIED, STOPPED, UNKNOWN = STATES = ("running", "ok", "failed", "denied", "stopped", "unknown")
OUTPUT = 12_000  # characters of a tool's output kept on screen
LINES = 400  # changed lines kept on screen
SAVED = (2_000, 80)  # the same limits for a stored conversation


@dataclass
class Step:
    id: str
    kind: str
    title: str = ""  # a file, a pattern, a command or a tool name
    state: str = RUNNING
    output: str = ""
    diff: list = field(default_factory=list)  # [sign, line number or None, text]
    added: int = 0
    removed: int = 0
    change: str = ""  # add, delete or update
    code: int | None = None
    items: list = field(default_factory=list)  # a plan: [state, text]
    count: int = 0  # lines read. The text itself is neither shown nor stored.
    seconds: float = 0
    tool: str = ""  # the shell, where a client has more than one and names it
    multiple_files = False  # a failed read may mix the contents of one file with errors for another

    def snapshot(self):
        return asdict(self)


def tail(text, limit=OUTPUT, more=0):
    """The end of an output says how it went. Say what is missing above it."""
    text = public_text(str(text)).strip("\n")
    more += max(0, len(text) - limit)
    return f"… {more:,}\n{text[-limit:]}" if more else text


def compact(step):
    """A stored step keeps its story and only the edge of large outputs."""
    size, rows = SAVED
    return {**step, "output": tail(step["output"], size), "diff": step["diff"][:rows]}


def restored(raw):
    """Read a stored step. A record from another version is skipped, never guessed."""
    try:
        step = Step(**raw)
        valid = (step.kind in KINDS and step.state in STATES and isinstance(step.title, str) and isinstance(step.output, str)
                 and isinstance(step.tool, str) and all(len(r) == 3 and isinstance(r[2], str) for r in step.diff)
                 and all(len(r) == 2 and isinstance(r[1], str) for r in step.items))
    except (TypeError, AttributeError):
        return None
    return step.snapshot() if valid else None


_NUMBER = count(1)
_AGY_TOOLS = ((r"web|url", "fetch"), (r"grep|search|find|list", "search"), (r"read|view", "read"),
              (r"write|edit|replace", "edit"), (r"command|bash|shell", "execute"))
# How the clients word a tool that was never run because somebody or a rule said no.
_REFUSED = re.compile(r"(?is)\A(?:permission (?:to use|for this) .{0,200}denied|claude requested permissions|permission check failed|this command requires approval"
                      r"|the user doesn.t want|the user did not approve this action|nexus did not allow this action|사용자가 이 작업을 승인하지)")


def outputs(call):
    """What an Antigravity call returned, as text. It has two fields for that, and one may hold less than the other."""
    return _text(call.get("rawOutput")), _text([c for c in call.get("content") or [] if isinstance(c, dict) and c.get("type") != "diff"])


def outcome(call):
    return next(filter(None, outputs(call)), "")


def blocked(call):
    """Whether a rule of the client itself turned this Antigravity call down. It says so in the call's result."""
    return call.get("status") == "failed" and bool(_REFUSED.match(outcome(call)))


_HUNK = re.compile(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def patch(step, lines):
    """Fill in a unified diff: numbered lines, with a gap between distant places."""
    rows, old, new, added, removed = [], 1, 1, 0, 0
    for line in lines:
        hunk = _HUNK.match(line)
        if hunk:
            old, new = int(hunk[1]), int(hunk[2])
            if rows:
                rows.append(["@", None, ""])
        elif line.startswith(("--- ", "+++ ", "\\")) and not rows:
            continue
        elif line.startswith("+"):
            rows.append(["+", new, line[1:]])
            new, added = new + 1, added + 1
        elif line.startswith("-"):
            rows.append(["-", old, line[1:]])
            old, removed = old + 1, removed + 1
        elif not line.startswith("\\"):
            rows.append([" ", new, line[1:]])
            old, new = old + 1, new + 1
    step.diff = [[sign, number, public_text(text.rstrip("\r\n"))[:400]] for sign, number, text in rows[:LINES]]
    step.added, step.removed = added, removed


def compare(step, before, after):
    step.change = "update" if before and after else "delete" if before else "add"
    patch(step, list(unified_diff(_lines(before), _lines(after), lineterm="", n=2)))


def _lines(text):
    return text.replace("\r\n", "\n").splitlines()


def _text(value):
    """The readable part of a tool result, whichever way it is wrapped."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, (_text(v) for v in value)))
    if isinstance(value, dict):
        for key in ("text", "output", "content"):
            if key in value:
                return _text(value[key])
    return ""


def _argument(args, *names):
    return next((args[n] for n in names if isinstance(args.get(n), str) and args[n].strip()), "")


def _shell(command):
    """Show the command itself, not the shell Codex wraps around it."""
    match = re.match(r'''"?[^"]*?(?:powershell|pwsh|cmd|bash|sh)(?:\.exe)?"?\s+(?:-NoProfile\s+)?(?:-Command|-lc|-c|/c)\s+(.+)\Z''',
                     command, re.S | re.I)
    text = match[1].strip() if match else command
    if len(text) < 2 or text[0] != text[-1] or text[0] not in "'\"":
        return text
    return text[1:-1].replace("'\"'\"'", "'") if text[0] == "'" else text[1:-1]


class Steps:
    """Follow one client during one turn and pass on every step that changed."""

    def __init__(self, provider, emit):
        self.provider, self.emit = provider, emit
        self.open = {}
        self.thought = self.todo = None
        self.heard = ""  # the whole thought so far. Only its redacted form leaves this object.
        self.live = {}  # output that arrives in pieces: [characters let go, text]
        self.shown_at = 0

    def show(self, step):
        step.title = public_text(step.title).strip()[:4000]
        if step.kind == READ:
            # Count the client's full result before clipping. Only a failure message is shown.
            if step.state == OK:
                text = re.sub(r"\AShowing lines .*\n|\n\d+\t\r?\n?\Z", "", step.output)
                told = re.match(r"(\d{1,12}) lines, \d+ bytes\s*\Z", text)  # Antigravity's print mode only counts
                step.count = int(told[1]) if told else len(_lines(text)) or step.count
            else:
                step.count = 0
            step.output = tail(step.output) if step.state == FAILED and not step.multiple_files else ""
        if step.state != RUNNING:
            self.open.pop(step.id, None)
            self.live.pop(step.id, None)
        self.emit(self.provider, step.snapshot())

    def start(self, ident, kind, title="", **values):
        self.rest()
        step = self.open[ident] = Step(ident, kind, title, **values)
        self.show(step)
        return step

    def end(self, ident, *, ok=True, output=None, state=None):
        step = self.open.get(ident)
        if step:
            if output is not None:
                step.output = output if step.kind == READ else tail(output)
            step.state = state or (OK if ok else DENIED if not step.code and _REFUSED.match(step.output) else FAILED)
            self.show(step)

    def think(self, text):
        """Only a summary the client chose to publish. An empty one is not shown."""
        self.heard += text
        if self.thought and time.monotonic() - self.shown_at < .15:
            return
        ready = streaming(self.heard)
        if not ready.strip():
            return
        self.shown_at = time.monotonic()
        self._think(ready)

    def _think(self, text):
        if not self.thought:
            ident = f"think-{next(_NUMBER)}"
            self.thought = self.open[ident] = Step(ident, THINK)
        self.thought.output = public_text(text).strip()[-OUTPUT:]
        self.show(self.thought)

    def rest(self):
        """Anything else the client does ends a thought."""
        heard, self.heard = self.heard, ""
        if heard.strip():
            self._think(heard)
        if self.thought:
            step, self.thought = self.thought, None
            step.state = OK
            self.show(step)

    def plan(self, items):
        done = all(state == "done" for state, _ in items)
        self.rest()
        if items:
            self.todo = Step("plan", PLAN, state=OK if done else RUNNING, items=[[s, public_text(t)[:300]] for s, t in items[:40]])
            self.show(self.todo)

    def close(self, ok=True):
        """A turn can end while a client still owes a result."""
        self.rest()
        plan, self.todo = self.todo, None
        for step in [*self.open.values(), *([plan] if plan and plan.state == RUNNING else [])]:
            # Nobody confirmed how it went, so it must not read as a changed file or as a command that worked.
            step.state = STOPPED if not ok else OK if step.kind == PLAN else UNKNOWN
            self.show(step)

    # --- Codex: items of the app server ---------------------------------------
    def codex(self, method, params):
        if method == "turn/plan/updated":
            names = {"completed": "done", "inProgress": "active"}
            self.plan([(names.get(p.get("status"), "todo"), str(p.get("step", ""))) for p in params.get("plan") or []])
            return
        if method == "item/reasoning/summaryTextDelta":
            self.think(str(params.get("delta") or ""))
            return
        if method == "item/commandExecution/outputDelta":
            step = self.open.get(params.get("itemId"))
            if step:
                gone, text = self.live.get(step.id, (0, ""))
                delta = clean(str(params.get("delta") or ""))
                if step.kind == READ:  # A read can end without aggregatedOutput. Keep only a count and its last character.
                    self.live[step.id] = gone + delta.count("\n"), delta[-1:] or text
                    return
                text += delta
                extra = max(0, len(text) - 2 * OUTPUT)
                self.live[step.id] = gone + extra, text[extra:]
                step.output = tail(text[extra:], more=gone + extra)
                if step.kind == COMMAND and time.monotonic() - self.shown_at >= .15:
                    self.shown_at = time.monotonic()
                    self.show(step)
            return
        item = params.get("item")
        if method not in ("item/started", "item/completed") or not isinstance(item, dict) or not item.get("id"):
            return
        kind, ident = item.get("type"), item["id"]
        if kind == "agentMessage":
            self.rest()
        made = getattr(self, "_codex_" + str(kind), None)
        if not made:
            return
        if ident not in self.open:
            step = made(item)
            if not step:
                return
            self.rest()
            self.open[ident] = step
        elif method == "item/started" and kind == "fileChange" and self.open[ident].kind == EDIT:
            made(item, self.open[ident])
        step = self.open[ident]
        if method == "item/completed":
            made(item, step)
            status = item.get("status")
            step.state = {"declined": DENIED, "failed": FAILED}.get(status, OK)
            if step.state == OK and step.code:
                step.state = FAILED
            if step.kind == SEARCH and step.code == 1 and not step.output:
                step.state = OK  # a search tool's way to say that nothing matched
        self.show(step)

    def _codex_commandExecution(self, item, step=None):
        actions = [a for a in item.get("commandActions") or [] if isinstance(a, dict)]
        kinds = {a.get("type") for a in actions}
        if kinds == {"read"}:
            paths = dict.fromkeys(str(a.get("path") or a.get("name")) for a in actions)
            step = step or Step(item["id"], READ, ", ".join(paths))
            step.multiple_files |= len(paths) > 1
        if not step:
            kind, title = COMMAND, "; ".join(_shell(str(a.get("command") or "")) for a in actions) or _shell(str(item.get("command") or ""))
            if kinds and kinds <= {"search", "listFiles"}:
                kind = SEARCH
                title = ", ".join(str(a.get("query") or a.get("path") or a.get("command")) for a in actions)
            return Step(item["id"], kind, title)
        step.code = item.get("exitCode") if isinstance(item.get("exitCode"), int) else None
        if item.get("aggregatedOutput") is not None:
            output = item["aggregatedOutput"]
            step.output = str(output) if step.kind == READ else tail(output)
        elif step.kind == READ and step.id in self.live:
            lines, last = self.live[step.id]
            step.count = lines + bool(last and last != "\n")
        return step

    def _codex_fileChange(self, item, step=None):
        changes = [c for c in item.get("changes") or [] if isinstance(c, dict)]
        step = step or Step(item["id"], EDIT)
        step.title = ", ".join(str(c.get("path")) for c in changes)
        kinds = {(c.get("kind") or {}).get("type") if isinstance(c.get("kind"), dict) else None for c in changes}
        step.change = next(iter(kinds)) or "update" if len(kinds) == 1 else "update"
        rows, added, removed = [], 0, 0
        for change in changes:
            what = (change.get("kind") or {}).get("type") if isinstance(change.get("kind"), dict) else None
            text = str(change.get("diff") or "")
            sign = {"add": "+", "delete": "-"}.get(what)
            patch(step, [sign + line for line in _lines(text)] if sign and not _HUNK.match(text) else _lines(text))
            if len(changes) > 1:
                rows.append(["@", None, public_text(str(change.get("path")))])
            rows += step.diff
            added, removed = added + step.added, removed + step.removed
        step.diff, step.added, step.removed = rows[:LINES], added, removed
        return step

    def _codex_webSearch(self, item, step=None):
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        title = item.get("query") or action.get("query") or action.get("url") or ", ".join(action.get("queries") or [])
        step = step or Step(item["id"], WEB)
        step.title = str(title or step.title)
        return step

    def _codex_mcpToolCall(self, item, step=None):
        step = step or Step(item["id"], TOOL, f"{item.get('server')} · {item.get('tool')}")
        error = item.get("error")
        step.output = tail(str(error.get("message") or "") if isinstance(error, dict) else _text(item.get("result")))
        return step

    def _codex_imageView(self, item, step=None):
        return step or Step(item["id"], READ, str(item.get("path") or ""))

    def _codex_collabAgentToolCall(self, item, step=None):
        return step or Step(item["id"], TOOL, f"Codex · {item.get('tool')}")

    def _codex_subAgentActivity(self, item, step=None):
        if step or item.get("kind") != "started":
            return step
        return Step(item["id"], TOOL, f"Codex · {str(item.get('agentPath') or '').rpartition('/')[2]}")

    def _codex_contextCompaction(self, item, step=None):
        return step or Step(item["id"], TOOL, "/compact")

    def _codex_reasoning(self, item, step=None):
        self.rest()

    # --- Claude Code: tool_use and tool_result blocks --------------------------
    def claude_call(self, block):
        ident, name = block.get("id"), str(block.get("name") or "")
        args = block.get("input") if isinstance(block.get("input"), dict) else {}
        if not isinstance(ident, str):
            return
        if name == "TodoWrite":
            names = {"completed": "done", "in_progress": "active"}
            self.plan([(names.get(t.get("status"), "todo"), str(t.get("content") or "")) for t in args.get("todos") or []
                       if isinstance(t, dict)])
            return
        if name in ("ToolSearch", "AskUserQuestion") or name.startswith("mcp__nexus__"):
            return  # the client's own bookkeeping, a question card, or a helper with its own line
        if name == "Read":
            self.start(ident, READ, _argument(args, "file_path"))
        elif name in ("Grep", "Glob"):
            self.start(ident, SEARCH, _argument(args, "pattern"))
        elif name in ("Edit", "Write", "NotebookEdit"):
            step = Step(ident, EDIT, _argument(args, "file_path", "notebook_path"))
            compare(step, _argument(args, "old_string"), _argument(args, "new_string", "content", "new_source"))
            for line in step.diff:
                line[1] = None  # the call does not say where in the file it is
            step.change = "update"
            self.rest()
            self.open[ident] = step
            self.show(step)
        elif name in ("Bash", "PowerShell"):
            self.start(ident, COMMAND, _argument(args, "command"), tool=name)
        elif name in ("WebSearch", "WebFetch"):
            self.start(ident, WEB, _argument(args, "query", "url"))
        else:
            about = _argument(args, "description", "query", "file_path", "url", "name", "title")
            self.start(ident, TOOL, " · ".join(filter(None, (name.removeprefix("mcp__").replace("__", " · "), about))))

    def claude_compaction(self, ev):
        """Claude shortens a long conversation by itself. That takes seconds in which nothing else happens."""
        ident = "compaction"
        if ev.get("subtype") == "status" and ev.get("status") == "compacting":
            if ident not in self.open:
                self.start(ident, TOOL, "/compact")
        elif ev.get("subtype") == "compact_boundary" or ev.get("subtype") == "status":
            self.end(ident, ok=ev.get("compact_result") != "failed", output=str(ev.get("compact_error") or ""))

    def claude_result(self, block, detail=None):
        step = self.open.get(block.get("tool_use_id"))
        if not step:
            return
        failed = block.get("is_error") is True
        detail = detail if isinstance(detail, dict) else {}
        output = _text(block.get("content"))
        if step.kind == EDIT and not failed:
            output = ""
            hunks = [h for h in detail.get("structuredPatch") or [] if isinstance(h, dict)]
            if hunks:
                patch(step, [line for h in hunks for line in (
                    f"@@ -{h.get('oldStart', 1)} +{h.get('newStart', 1)} @@", *map(str, h.get("lines") or []))])
            elif detail.get("type") == "create":
                step.change = "add"
        elif step.kind == COMMAND:
            code = re.match(r"Exit code (\d+)\n?", output)
            if code:
                step.code, output = int(code[1]), output[code.end():]
        self.end(step.id, ok=not failed, output=output)

    # --- Antigravity: ACP tool calls ------------------------------------------
    def agy(self, call):
        """``call`` is the merged state of one tool call."""
        ident, kind = call.get("toolCallId"), call.get("kind")
        args = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else {}
        status = call.get("status")
        if isinstance(args.get("steps"), list) and kind in (None, "other"):
            if status != "completed":
                names = {"done": "done", "completed": "done", "in_progress": "active", "failed": "failed"}
                self.plan([(names.get(s.get("status"), "todo"), str(s.get("title") or "")) for s in args["steps"]
                           if isinstance(s, dict)])
            return
        if args.get("ServerName") == "nexus" or re.search(r"[\\/]antigravity-cli[\\/]mcp[\\/]nexus[\\/]", str(args.get("Path") or "")):
            return  # a hand-off has a card of its own, and reading how to call it is no step
        if "ask_question" in (call.get("name"), str(call.get("title")).removeprefix("Run ")):
            return  # the window shows the question itself
        step = self.open.get(ident)
        if not step and (status in ("completed", "failed") or call.get("_refused")) and call.get("_shown"):
            return
        call["_shown"] = True
        paths = dict.fromkeys(str(p["path"]) for p in call.get("locations") or [] if isinstance(p, dict) and p.get("path"))
        path = _argument(args, "Path", "TargetFile", "file_path", "AbsolutePath", "DirectoryPath") or next(iter(paths), "")
        title = str(call.get("title") or call.get("name") or "")
        group = {"read": READ, "search": SEARCH, "edit": EDIT, "delete": EDIT, "move": EDIT, "execute": COMMAND,
                 "fetch": WEB}.get(kind, TOOL)
        if group == COMMAND:
            title = _argument(args, "CommandLine", "command") or title
        elif group in (READ, EDIT):
            title = path or title
        elif group == SEARCH:
            title = _argument(args, "Query", "Pattern", "query", "pattern") or title
        elif group == WEB or "search_web" in str(call.get("name")):
            group, title = WEB, _argument(args, "query", "Query", "Url", "url") or title
        if not step:
            step = self.start(ident, group, title)
        elif group == step.kind and title and public_text(title).strip()[:4000] != step.title:
            step.title = title  # the arguments can arrive after the call itself
            if status not in ("completed", "failed"):
                self.show(step)
        if step.kind == READ:
            step.multiple_files |= len(paths) > 1
        if call.get("_refused"):  # the client may say nothing more about it
            self.end(ident, state=DENIED)
            return
        if status not in ("completed", "failed"):
            return
        raw = call.get("rawOutput")
        output = outcome(call)
        self._agy_changes(step, [c for c in call.get("content") or [] if isinstance(c, dict) and c.get("type") == "diff"])
        if step.kind == COMMAND:
            told = re.match(r"Command exited with code (-?\d+)\.\s*(?:Command output:\n?)?", output)
            if told:
                step.code, output = int(told[1]), output[told.end():]
        if (step.kind == COMMAND or step.multiple_files) and isinstance(raw, dict) and isinstance(raw.get("exit_code"), int):
            step.code = raw["exit_code"]
        self.end(ident, ok=status == "completed" and not step.code, output="" if step.kind == EDIT and status != "failed" else output)

    @staticmethod
    def _agy_changes(step, parts):
        """One call can change several files."""
        rows, added, removed = [], 0, 0
        for part in parts:
            compare(step, part.get("oldText") or "", part.get("newText") or "")
            if len(parts) > 1:
                rows.append(["@", None, public_text(str(part.get("path") or ""))])
            rows += step.diff
            added, removed = added + step.added, removed + step.removed
        if len(parts) > 1:
            step.change = "update"
            step.title = ", ".join(dict.fromkeys(str(p["path"]) for p in parts if p.get("path"))) or step.title
        if parts:
            step.diff, step.added, step.removed = rows[:LINES], added, removed

    def agy_print(self, body):
        """Print mode, which a research helper uses, wraps the same tools in another envelope."""
        info = body.get("tool_info") if isinstance(body.get("tool_info"), dict) else {}
        name = str(info.get("name") or info.get("tool_name") or body.get("tool_name") or "")
        state = str(body.get("state") or "").upper()
        if not name or body.get("subagent_info"):
            return
        kind = next((kind for pattern, kind in _AGY_TOOLS if re.search(pattern, name, re.I)), "other")
        args = next((info[k] for k in ("parameters", "arguments", "input", "args") if isinstance(info.get(k), dict)), {})
        error = info.get("error") or body.get("error")
        reason = _argument(error, "message") if isinstance(error, dict) else str(error or "")
        output = reason or _text(info.get("output") or info.get("result"))
        code = re.match(r"Command exited with code (-?\d+)", output)
        denied = body.get("denied") is True or info.get("denied") is True or "DENIED" in state or "REJECT" in state
        over = "failed" if denied or reason or state == "ERROR" else "completed" if state == "DONE" else "in_progress"
        ident = f"step-{body.get('step_index')}-{name}"
        if ident not in self.open and over != "in_progress":
            self.agy({"toolCallId": ident, "name": name, "kind": kind, "status": "in_progress", "rawInput": args})
        self.agy({"toolCallId": ident, "name": name, "kind": kind, "status": over, "rawInput": args, "_refused": denied,
                  "rawOutput": {"output": output, "exit_code": int(code[1]) if code else None}})
