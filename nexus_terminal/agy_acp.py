"""Antigravity's ACP interface for local, per-tool decisions in an interactive host."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext, suppress
import json
import os
from pathlib import Path
import re
import time

from . import __version__, approvals, bridge, images, inquiries, providers, steps, team
from .config import base_dir, file_lock
from .sessions import digest, path_key
from .textutil import trim_message
from .transport import CannotResume, Interrupted, prompt_queued


# Left alone, the client tries several other ways first.
SANDBOX_HINT = ("The sandbox on this computer cannot start programs from the user's own folders, such as Python. Outside the sandbox "
                "they start after the usual approval.")


def _folder(*key):
    return base_dir() / "agy" / digest(json.dumps(key))[:20]


def chat_folders(cwd, chat_id):
    """Where the conversations of one chat are. Nothing is created. The first is in use, whatever the user changes."""
    earlier = ((False, True), (True, True), (True, True, "full"))  # 0.4.1 and 0.4.2 had one for each permission
    return [_folder(path_key(cwd), "chat", chat_id),
            *(_folder(path_key(cwd), *rights, team.RECALL, chat_id) for rights in earlier)]


@contextmanager
def using_home(folder):
    """An idle ACP worker is still using the directory. Other windows may also hold it."""
    marker = folder / (".nexus-active-" + os.urandom(12).hex())
    try:
        with file_lock(marker, 0):
            yield
    finally:
        with suppress(OSError):
            marker.unlink()


def home(stage, cwd, full=False, tools=(), chat_id=None, *, denied=None):
    """A client folder that belongs to Nexus: one for each chat, and for helpers one for each project and rights.

    `agy acp` ignores --settings, --mode, --model and --effort. It reads the rules from the
    settings file of its own folder only. The user's folder keeps the user's own rules.
    """
    folder = (chat_folders(cwd, chat_id)[0] if stage.kind == "chat" else
              _folder(path_key(cwd), stage.write, stage.web, *(["full"] if full else [])))
    settings = providers.agy_settings(cwd, write=stage.write, web=stage.web,
                                      serve=[f"{bridge.SERVER}/{tool['name']}" for tool in tools])
    if stage.write:
        # Commands follow the session mode: reviewed by the client in auto, asked otherwise.
        settings["permissions"]["deny"].remove("command(*)")
    settings["allowNonWorkspaceAccess"] = full  # secrets stay denied all the same
    if full:
        # Otherwise the client asks before it uses these. Now it would not.
        settings["permissions"]["deny"] += [f"mcp({name}/*)" for name in _project_servers(cwd)]
    if denied is not None:
        denied.update(settings["permissions"]["deny"])
    client = folder / "antigravity-cli"
    client.mkdir(parents=True, exist_ok=True, mode=0o700)
    _save(client / "settings.json", json.dumps(settings, ensure_ascii=False, indent=1).encode("utf-8"))
    with suppress(OSError):  # the user's standing instructions still apply
        notes = Path.home() / ".gemini" / "GEMINI.md"
        text = notes.read_bytes() if notes.is_file() else b""
        if stage.write and not full:
            text = b"\n\n".join(filter(None, (text, SANDBOX_HINT.encode())))
        _save(folder / "GEMINI.md", text)
    return folder


def _project_servers(cwd):
    """Tool servers that the project's own files bring along. The client starts them whatever Nexus passes on."""
    names = set()
    for folder in (Path(cwd), *Path(cwd).parents, Path.home()):
        for place in (".agents", ".agent"):
            with suppress(OSError, ValueError, KeyError, TypeError):
                found = json.loads((folder / place / "mcp_config.json").read_text(encoding="utf-8-sig"))
                names.update(name for name in found["mcpServers"] if name != bridge.SERVER)
    return sorted(names)


def _save(path, data):
    old = path.read_bytes() if path.is_file() else b""
    if old != data:
        fresh = path.with_name(f"{path.name}.{os.getpid()}-{os.urandom(4).hex()}")
        try:
            fresh.write_bytes(data)
            os.replace(fresh, path)
        finally:
            fresh.unlink(missing_ok=True)


def arguments(exe, stage, cwd, *, native=False, full=False, folder=None):
    folder = folder or home(stage, cwd, full)
    return [*exe, "acp", "--gemini-dir", str(folder),
            *(["--sandbox"] if native and stage.write else []),
            *(["--dangerously-skip-permissions"] if full else []),
            "--disable-telemetry"]


def _local(path):
    """ACP names a finished file as /C:/folder/file."""
    return path[1:] if isinstance(path, str) and re.match(r"/[A-Za-z]:/", path) else path


# The client ends its turn without a word once a request is declined. The other AIs read the first line,
# the user the second one in the language of the window.
DECLINED = "Antigravity stopped here without an answer because the user did not approve a request."
DECLINED_SHOWN = "승인하지 않은 요청이 있어 여기서 멈췄습니다. 이어서 할 일을 알려 주세요."
BLOCKED = "Antigravity ended here without an answer. One of its rules had blocked an action."
BLOCKED_SHOWN = "답변 없이 끝났습니다. 규칙에 막힌 작업이 있었습니다. 이어서 할 일을 알려 주세요."
NOTICES = {DECLINED: DECLINED_SHOWN, BLOCKED: BLOCKED_SHOWN}


PERMISSION, QUESTION = "session/request_permission", "elicitation/create"  # what the client asks the user through us


def _outcome(option=None):
    if option is None:
        return {"outcome": {"outcome": "cancelled"}}
    return {"outcome": {"outcome": "selected", "optionId": option}}


def _words(value):
    """Every text in the details of an action, however deep."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, (dict, list, tuple)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _words(item)


# Where a request names the one file it is about. Other searches name a folder, or a pattern for the names of files.
_PLACE = {"read": ("Path", "AbsolutePath", "path", "file_path"), "search": ("SearchPath",)}
# Auto and full access still ask about hidden files. A read-only chat can read ordinary project settings.
_HIDDEN = re.compile(rf"/(?!{providers._SAMPLE.pattern}$)\.", re.I)
_PROGRAM_DATA = re.compile(r"(?:^|/)(?:appdata(?!/local/temp(?:/|$))|programdata)(?:/|$)")
_LOGINS = {".ssh", ".aws", ".gnupg", ".azure", ".kube", ".netrc", "_netrc", ".npmrc", ".pypirc",
           ".git-credentials", "credentials", "credentials.json", ".credentials.json", "auth.json", "token.json", "tokens.json",
           "oauth_creds.json", "application_default_credentials.json", "service-account.json", "service_account.json"}


def _sensitive(path):
    """Windows ignores trailing spaces and dots in names, including names in the middle of a path."""
    parts = [part.rstrip(". ") for part in re.split(r"[\\/:]+", str(path).strip().casefold())]
    return (providers.secret(path) or _PROGRAM_DATA.search("/".join(parts))
            or any(part in _LOGINS or part.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa"))
                   or part.endswith((".p12", ".pfx", ".kdbx", ".ppk")) for part in parts))


def _resolved(path, cwd=None):
    """Resolve a local path. Read-only also accepts relative names and missing files."""
    path = _local(path)
    if not isinstance(path, str) or not path.strip() or _sensitive(path):
        return None
    place = Path(path)
    if ":" in path[len(place.drive):]:
        return None
    if not place.is_absolute():
        if cwd is None or place.anchor:
            return None
        place = Path(cwd) / place
    if place.drive.startswith("\\\\"):
        return None  # even looking up a network file would contact another computer
    try:
        try:
            real = place.resolve(strict=True)
        except FileNotFoundError:
            if cwd is None:
                return None
            real = place.resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    return None if real.drive.startswith("\\\\") or _sensitive(real) else real


def _file(path):
    """The real path of one ordinary file. A folder, a missing file, a secret and another computer are none."""
    try:
        real = _resolved(path)
        return real if real and not _HIDDEN.search(real.as_posix()) and real.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _target(kind, raw, locations):
    """The one ordinary file that a read or a text search is about. None if the request names more or Nexus can't tell."""
    fields, places = _PLACE.get(kind, ()), locations or []
    paths = [raw[k] for k in fields if k in raw]
    # The client can add notes for the user to any action. Every other text or list could name something else.
    texts = ("toolAction", "toolSummary") + (("Query",) if kind == "search" else ())
    other = [v for k, v in raw.items() if k not in fields and not (k in texts and isinstance(v, str))]
    if not paths or any(v and isinstance(v, (str, list, dict)) for v in other) or not isinstance(places, list):
        return None
    if kind == "search" and not (isinstance(raw.get("Query"), str) and raw["Query"].strip()):
        return None  # without words to look for it is no text search
    paths += [p.get("path") if isinstance(p, dict) and p.keys() <= {"path", "line"} else None for p in places]
    files = set(map(_file, paths))
    return files.pop() if len(files) == 1 else None


def _readable(call, cwd):
    """A read-only request can name several files or folders, also through links."""
    raw = call.get("rawInput") or {}
    if not isinstance(raw, dict):
        raw = {"Path": raw}
    if any(k in raw for k in ("command", "CommandLine", "commandLine")):
        return False
    for key, value in (*raw.items(), ("locations", call.get("locations"))):
        if key in ("Query", "Pattern", "Includes", "Excludes", "Reason", "toolAction", "toolSummary"):
            continue  # check names in these fields but don't look up search terms or descriptions on disk
        if key in _PLACE["read"] + _PLACE["search"] and not isinstance(value, str):
            return False
        if any(_resolved(word, cwd) is None for word in _words(value)):
            return False
    return True


# The fields of an ordinary call. With the messages before a request Nexus keeps their type and its own mark for a call on the screen.
# A refused call has another mark, which is not listed here, so the user decides again.
_CALL = {"toolCallId", "title", "name", "kind", "status", "rawInput", "locations"}
_TOLD = _CALL | {"sessionUpdate", "_shown"}


def _settled(worker, params, told, current, file):
    """Whether the mode of the chat already answers this request: it reads one file outside the folder and nothing else.

    A hook of the client can insist on the user's own answer, whatever the mode. So a request stays with the user if it
    offers no lasting choice, or if it holds anything that Nexus doesn't know. The same goes for what the client told
    about the call before, because the request can leave that out or replace it."""
    raw = current["rawInput"]
    before = told.get("rawInput") or raw
    parts = (params, {"sessionId", "toolCall", "options"}), (params["toolCall"], _CALL), (told, _TOLD)
    return (not file.is_relative_to(os.path.realpath(worker.cwd))
            and any(option["kind"] == "allow_always" for option in params["options"])
            and all(k in known or v in (None, "", [], {}) for part, known in parts for k, v in part.items())
            and isinstance(before, dict) and _target(current["kind"], before, told.get("locations")) == file
            and not any(value is True for value in (*raw.values(), *before.values())))


def _permission(worker, clock, params, pending) -> tuple[dict, bool | None]:
    """Return the one-shot wire response and the user's decision, if anyone was asked."""
    if not worker.interactive or not worker.remote or params.get("sessionId") != worker.remote:
        return _outcome(), None
    call = params.get("toolCall")
    options = params.get("options")
    if not isinstance(call, dict) or not isinstance(options, list):
        return _outcome(), None
    ident = call.get("toolCallId")
    if not isinstance(ident, str) or not approvals._valid_id(ident):
        return _outcome(), None
    ids, choices = set(), {}
    for opt in options:
        if not isinstance(opt, dict):
            return _outcome(), None
        oid, kind = opt.get("optionId"), opt.get("kind")
        if not isinstance(oid, str) or not approvals._valid_id(oid) or oid in ids or not isinstance(kind, str):
            return _outcome(), None
        ids.add(oid)
        if kind in ("allow_once", "reject_once"):
            if kind in choices:
                return _outcome(), None
            choices[kind] = oid
    denied = _outcome(choices.get("reject_once"))
    old = pending.get(ident, {})
    if ("allow_once" not in choices or old.get("status") in ("completed", "failed")
            or call.get("status") in ("completed", "failed")
            or old.get("kind") and call.get("kind") and old["kind"] != call["kind"]):
        return denied, None
    current = {**old, **{k: v for k, v in call.items() if v is not None}}
    kind, raw = current.get("kind"), current.get("rawInput")
    if not isinstance(raw, dict) or not raw or not isinstance(kind, str):
        return denied, None
    category = {"execute": "command", "read": "read", "search": "read", "edit": "write",
                "delete": "write", "move": "write", "fetch": "network"}.get(kind)
    commands = [raw[k] for k in ("command", "CommandLine", "commandLine") if k in raw]
    if category == "read" and worker.reads:
        file = _target(kind, raw, current.get("locations"))
        # The words to look for in one ordinary file are only text. Anywhere else they can name a file.
        named = {k: v for k, v in raw.items() if not file or k != "Query"}
        refused = commands or any(map(_sensitive, _words([named, current.get("locations")])))
        if not worker.stage.write:
            # The permission request can leave out or replace earlier paths and locations.
            if (refused or not file and not _readable(current, worker.cwd)
                    or old and old != current and not _readable(old, worker.cwd)):
                return denied, None
            return _outcome(choices["allow_once"]), True
        if file and not refused and _settled(worker, params, old, current, file):
            return _outcome(choices["allow_once"]), True
    if not category or not approvals.can_prompt(worker.stage):
        return denied, None
    if category != "read" and not worker.stage.write or category == "network" and not worker.stage.web:
        return denied, None
    if category == "command":
        if len(commands) != 1 or not isinstance(commands[0], str) or not commands[0].strip():
            return denied, None
    elif commands:
        return denied, None
    # Tool IDs change on every call. Scope repeat grants to all action parameters instead.
    payload = {k: current[k] for k in ("kind", "rawInput", "locations", "content") if k in current}
    accepted = approvals._present(clock, "agy", kind, worker.cwd, payload,
                                  current.get("title"), (category,), repeatable=not getattr(worker, "full", False))
    if accepted is True:
        return _outcome(choices["allow_once"]), True
    return denied, False if accepted is False else None


def _model_options(result):
    values = {}
    for option in result.get("configOptions") or ():
        if not isinstance(option, dict) or not isinstance(option.get("id"), str) or option["id"] in values:
            raise Interrupted("unfinished", "Antigravity 설정을 확인하지 못했습니다.")
        values[option["id"]] = option
    return values


def _values(option):
    for item in option.get("options") or []:
        if isinstance(item, dict):
            if isinstance(item.get("value"), str):
                yield item["value"]
            elif "options" in item:
                yield from _values(item)


def _level(value):
    value = str(value or "").lower().replace("_", "").replace("-", "").replace(" ", "")
    return "xhigh" if value in ("extra", "extrahigh") else value


# Whatever ends a turn early, ACP sends as one last message of its own, and then it reports end_turn.
_NOTICE = re.compile(r"\n⚠\ufe0f? \S.*\n", re.S)
# A limit is told the same way. Match the entire notice, never a reference to quota in an ordinary answer.
_QUOTA_PREFIX = "⚠ Individual quota reached. Please upgrade your subscription to increase your limits. Resets in "
_CLIENT_NOTICES = ("⚠ agent executor error:", _QUOTA_PREFIX)
_QUOTA_NOTICE = re.compile(r"(?:\A|\n)\s*(?P<notice>⚠\ufe0f?" + re.escape(_QUOTA_PREFIX[1:])
                           + r"(?:<1m|(?=\d)(?:\d+d)?(?: ?\d+h)?(?: ?\d+m)?(?: ?\d+s)?)\.)\s*\Z")


def _notice_text(text):
    return text.strip().replace("⚠\ufe0f", "⚠", 1)


def _notice_start(text, chunk, previous):
    """A client message starts at a chunk boundary. Don't search inside an answer quoting an error."""
    if not chunk:
        return previous
    start = len(text) - len(chunk)
    if _NOTICE.fullmatch(chunk):
        return start
    # Fragments may even separate the initial newline, warning sign and variation selector.
    if previous is not None and not chunk.startswith("\n⚠"):
        # If more words follow a complete warning, it was a quote. A content filter notice can
        # have a second line giving the number of attempts.
        more = "Output retries exhausted"
        if (text[start - 1] != "\n" or not _NOTICE.fullmatch(text, previous, start)
                or more.startswith(chunk) or chunk.startswith(more)):
            start = previous
    if text.startswith(("\n", "⚠"), start):
        words = _notice_text(text[start:start + len(_QUOTA_PREFIX) + 2])
        if any(prefix.startswith(words) or words.startswith(prefix) for prefix in _CLIENT_NOTICES):
            return start
    return None


def _usage(result):
    meta = result.get("_meta")
    agy = meta.get("antigravity") if isinstance(meta, dict) else None
    agy = agy if isinstance(agy, dict) else {}
    report = agy.get("turnUsage") or result.get("usage") or agy.get("usage") or {}
    if not isinstance(report, dict):
        return {}
    counters = providers.token_counts("agy", {"usage": report})
    for name, keys in {"input": ("inputTokens", "input"), "output": ("outputTokens", "output"),
                       "cached": ("cacheReadTokens", "cachedReadTokens", "cachedRead"),
                       "write": ("cacheWriteTokens", "cachedWriteTokens", "cachedWrite")}.items():
        for key in keys:
            if type(report.get(key)) is int and report[key] >= 0:
                counters.setdefault(name, report[key])
    return counters


_FIRST = "Later Nexus settings notes replace these rules.\n\n"


class Antigravity:
    pictures = False  # until the client says that it takes them

    def __init__(self, worker):
        self.worker = worker
        self.counter = 0
        self.declined = False
        self.note = ""
        # ACP usage_update is a context size, which can include earlier prompts.
        self.context_used = None if getattr(worker, "resumed", False) else 0
        self.counted = None  # how much text of this turn the client had counted tokens for by its last count
        self.notice = None  # possible start of a client warning, checked once all chunks have arrived

    def modes(self):
        """Session modes this run may use, the wanted one first. Some accounts are not offered auto."""
        w = self.worker
        if not w.stage.write:
            return ("default",)
        auto = w.interactive and getattr(w, "native_review", False) is True
        return (("auto",) if auto else ()) + ("accept-edits", "default")

    def accepts_mode(self, mode):
        return mode in self.modes()

    def call(self, clock, method, params, *, collector=None):
        self.counter += 1
        w = self.worker
        sent = w.pipe.send({"jsonrpc": "2.0", "id": self.counter, "method": method, "params": params})
        if method == "session/prompt":
            prompt_queued(w, sent)
        pending, answered = {}, set()
        def publish():
            # A tool or permission request is an actual boundary in the ACP
            # stream. A period or a pause in the network is not.
            if collector and collector.published < len(collector.text):
                if collector.message(collector.text[collector.published:]):
                    collector.published = len(collector.text)

        while True:
            if collector is not None and w.bridge:
                from .lead import _serve
                w.bridge.pump(lambda call: _serve(w, call.name, call.args, clock, call.reply, call, patience=bridge.PATIENCE),
                              w.lead.crew.drop)
            if collector is not None:
                clock.poll()
                if clock.nudged:
                    clock.nudged = False  # it cannot read them before its turn ends, so its helpers go on
                    clock.progress(f"Antigravity가 추가 요청 {len(clock.waiting())}건을 다음 차례에 처리합니다.")
            msg = clock.receive(w.pipe)
            if not msg:
                continue
            name, rid = msg.get("method"), msg.get("id")
            if name:
                body = msg.get("params") or {}
                if not isinstance(body, dict):
                    raise Interrupted("unfinished", "Antigravity ACP 메시지를 확인하지 못했습니다.")
                if rid is not None:
                    if name in (PERMISSION, QUESTION) and body.get("sessionId") == w.remote:
                        publish()
                    self.reply(rid, name, body, collector, pending, answered, clock)
                elif name == "session/update" and collector is not None and body.get("sessionId") == w.remote:
                    update = body.get("update") or {}
                    kind = update.get("sessionUpdate")
                    if kind in ("tool_call", "agent_thought_chunk"):
                        w.bound, self.notice = True, None
                    if kind in ("tool_call", "tool_call_update", "agent_thought_chunk"):
                        publish()
                    self.update(update, collector, pending)
                    # Clock.watch can persist delivery before the next read. A split
                    # client warning is not evidence that the model saw the prompt.
                    if kind == "agent_message_chunk" and self.notice is None and not w.bound:
                        text = _notice_text(collector.text)
                        if not (_QUOTA_PREFIX.startswith(text) or text.startswith(_QUOTA_PREFIX)):
                            w.bound = True
                    elif kind == "usage_update":
                        # "used" is the size of this conversation. Only explicit turn counters measure work.
                        meta = update.get("_meta")
                        agy = meta.get("antigravity") if isinstance(meta, dict) else None
                        if collector.on_tokens and isinstance(agy, dict) and isinstance(agy.get("turnUsage"), dict):
                            counters = _usage({"usage": agy["turnUsage"]})
                            if counters:
                                collector.tokens(counters)
                        used = update.get("used")
                        collector.context_size(update.get("size"), used)
                        if type(used) is int and used >= 0:
                            if getattr(w, "lead", None):
                                # Only the first count can predate a note in this prompt.
                                if used * 2 < w.last_used and (self.counted is not None or len(params["prompt"]) == 1):
                                    self.shortened()
                                w.last_used = used
                            elif self.context_used is not None and used < self.context_used and w.stage.kind in ("code", "docs"):
                                # A helper has no main-agent rule receipt. Restore its assignment context next time.
                                w.shortened()
                            grown = self.context_used is not None and used > self.context_used
                            if grown:
                                if collector.text:
                                    w.bound = True
                                self.counted, self.notice = len(collector.text), None
                            elif self.counted is None:
                                # A baseline after a restart or compaction may arrive after the client's own
                                # warning. Only an increase shows that the model actually wrote those words.
                                self.counted = self.notice if self.notice is not None else len(collector.text)
                            self.context_used = used
                    tool = pending.get(str(update.get("toolCallId")))
                    self.confirm(tool, clock)
                    if tool and tool.get("status") == "completed":
                        clock.arrived(tool.get("toolCallId"))  # answers to its question
                    end = getattr(clock, "direct", None)
                    if (end and end.turn == self.counter and end.thread == w.remote and end.received and not end.stopped
                            and not collector.delegated and not collector.denials and not collector.fatal
                            and self.notice is None and tool and tool.get("status") == "completed"
                            and all(t.get("status") in ("completed", "failed") for t in pending.values())):
                        clock.fetch()
                        clock.check_cancel()
                        if not clock.added and clock.crew.whole():
                            # Both random receipt marks came back in this ACP prompt. Do not
                            # cancel during MCP, or an unconfirmed report could be lost.
                            end.stopped = True
                            w.pipe.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": w.remote}})
                continue
            if type(rid) is not int or rid != self.counter:
                continue
            if "error" in msg:
                error = msg.get("error") or {}
                if w.remote and not w.started and params.get("sessionId") == w.remote:
                    reason = error.get("message")
                    if (method == "session/resume" and error.get("code") == -32603
                            and reason == f"Failed to read session {w.remote}; retry, or load it with session/load"):
                        return self.call(clock, "session/load", params)
                    if (method == "session/load" and error.get("code") == -32002
                            and reason == f"Session not found: {w.remote}"):
                        raise CannotResume()
                kind = providers.classify_error(str(error.get("message", "")))
                raise Interrupted(kind if kind != "error" else "unfinished",
                                  f"Antigravity ACP {method} 요청에 실패했습니다. ({error.get('code') or 'error'})")
            if not isinstance(msg.get("result"), dict):
                raise Interrupted("unfinished", "Antigravity ACP 응답을 확인하지 못했습니다.")
            if collector is not None and w.bridge:
                w.bridge.lost(w.lead.crew.drop)  # also what went wrong with the last reply
            return msg["result"]

    @staticmethod
    def confirm(tool, clock):
        """A report counts once the client shows its number. Which call that was, and how it ended, says nothing:
        of a long reply the client first gets no more than the name of a file, and reads that with another tool."""
        if not tool or not clock.crew or tool.get("status") not in ("completed", "failed"):
            return
        args = tool.get("rawInput")
        if isinstance(args, dict) and args.get("ServerName") == bridge.SERVER and args.get("ToolName") == team.RECALL:
            return  # quoted history is never a delivery receipt for another tool
        for said in steps.outputs(tool):
            for call in list(clock.crew.handed):
                seen = call.came_back(said)
                end = getattr(clock, "direct", None)
                if end and call is end.ref and end.job.report_id in seen:
                    end.received = True
                else:
                    clock.arrived(call, seen)

    def reply(self, rid, name, body, collector, pending, answered, clock):
        w = self.worker
        reply = {"jsonrpc": "2.0", "id": rid}
        if name == QUESTION:
            reply["result"] = {"action": "decline"}  # the client goes on, as when the user skips it
            if collector is not None and body.get("sessionId") == w.remote and approvals._valid_id(rid) and rid not in answered:
                answered.add(rid)
                try:
                    reply["result"] = inquiries.agy_reply(body, clock)
                except KeyboardInterrupt:
                    w.pipe.send({**reply, "result": {"action": "cancel"}})
                    raise
        elif name != PERMISSION:
            # No host file IO, terminal, external auth or arbitrary client-side tools.
            reply["error"] = {"code": -32601, "message": "Unsupported client request"}
        elif collector is None or body.get("sessionId") != w.remote or not approvals._valid_id(rid) or rid in answered:
            reply["result"] = _outcome()
        else:
            answered.add(rid)
            try:
                reply["result"], decision = _permission(w, clock, body, pending)
            except KeyboardInterrupt:
                w.pipe.send({**reply, "result": _outcome()})
                raise
            if decision is not True:
                call = body.get("toolCall") if isinstance(body.get("toolCall"), dict) else {}
                title = call.get("title") or pending.get(str(call.get("toolCallId")), {}).get("title")
                if approvals._valid_id(call.get("toolCallId")):
                    tool = pending.setdefault(call["toolCallId"], {})
                    tool.update({k: v for k, v in call.items() if v is not None}, _refused=True)
                    collector.steps.agy(tool)
                collector.deny(title if isinstance(title, str) and title.strip() else "Antigravity")
                self.declined = decision is False
        w.pipe.send(reply)

    def switch(self, stage, clock):
        """Try the last confirmed options before sending a prompt. Otherwise resume the same session."""
        w = self.worker
        previous, w.stage = w.stage, stage
        if (previous.model, previous.effort) == (stage.model, stage.effort):
            return True
        if not stage.model:
            return False  # only a fresh start restores the client's default
        deadline = clock.deadline
        try:
            clock.deadline = min(deadline, time.monotonic() + 3)
            self.configure(clock, self.settings)
            return True
        except (Interrupted, OSError, KeyError, TypeError, ValueError, AttributeError):
            return False
        finally:
            clock.deadline = deadline

    def configure(self, clock, result):
        w = self.worker
        wanted, effort = w.stage.model, w.stage.effort
        family = wanted.removesuffix("-" + effort) if wanted and effort else wanted
        options = _model_options(result)
        legacy = result.get("models") or {}
        modes = result.get("modes") or {}
        def set_option(key, value):
            response = self.call(clock, "session/set_config_option",
                                 {"sessionId": w.remote, "configId": key, "value": value})
            return _model_options(response)

        # Every session opens in "default", which asks before each edit.
        mode = options.get("mode", {}).get("currentValue", modes.get("currentModeId"))
        offered = set(_values(options.get("mode", {})))
        pick = next((m for m in self.modes() if m == mode or m in offered), None)
        if pick and pick != mode:
            options = set_option("mode", pick)
        elif not pick and not self.accepts_mode(mode):
            raise Interrupted("permission", "Antigravity의 권한 모드를 확인할 수 없습니다.")
        current = options.get("model", {}).get("currentValue", legacy.get("currentModelId"))
        if wanted and current not in (wanted, family):
            candidates = set(_values(options.get("model", {})))
            pick = next((value for value in (wanted, family) if value in candidates), None)
            if not pick:
                raise Interrupted("switched", "선택한 Antigravity 모델을 사용할 수 없습니다.")
            options = set_option("model", pick)
        if effort and "thought_level" in options:
            setting = options["thought_level"]
            if _level(setting.get("currentValue")) != _level(effort):
                level = next((v for v in _values(setting) if _level(v) == _level(effort)), None)
                if level is None:
                    raise Interrupted("switched", "Antigravity 추론 강도를 사용할 수 없습니다.")
                options = set_option("thought_level", level)

        self.validate(options, legacy, modes)

    def validate(self, options, legacy=None, modes=None):
        w = self.worker
        mode = options.get("mode", {}).get("currentValue", (modes or {}).get("currentModeId"))
        if not self.accepts_mode(mode):
            raise Interrupted("permission", "Antigravity 권한 모드가 일치하지 않습니다.")
        current = options.get("model", {}).get("currentValue", (legacy or {}).get("currentModelId"))
        actual = current
        effort = w.stage.effort
        if effort and "thought_level" in options:
            if _level(options["thought_level"].get("currentValue")) != _level(effort):
                raise Interrupted("switched", "Antigravity 추론 강도가 일치하지 않습니다.")
            if current and current != w.stage.model:
                actual = current + "-" + effort
        if not actual or w.stage.model and actual != w.stage.model:
            raise Interrupted("switched", "Antigravity 실행 모델이 지정한 모델과 다릅니다.")
        w.model = actual
        self.settings = {"configOptions": list(options.values())}

    def connect(self, clock, journal):
        w = self.worker
        if w.initialized:
            return
        # Without this the client writes its questions as text and ends its turn. Nothing else tells it that someone can answer.
        result = self.call(clock, "initialize", {"protocolVersion": 1, "clientCapabilities": {"elicitation": {"form": {}}},
                                                 "clientInfo": {"name": "Nexus", "version": __version__}})
        if type(result.get("protocolVersion")) is not int or result.get("protocolVersion") != 1:
            raise Interrupted("unfinished", "지원하지 않는 Antigravity ACP 버전입니다.")
        caps = result.get("agentCapabilities") or {}
        self.pictures = (caps.get("promptCapabilities") or {}).get("image") is True
        try:
            self._session(clock, caps)
        except CannotResume:
            if w.kept is not None or journal.links.get(w.key, {}).get("id") != w.remote:
                raise
            clock.check_cancel()
            w.remote, w.resumed = None, False
            w.total, w.loose, w.last_used = {}, {}, 0
            w.began, w.told_rules, w.noted = None, "", None
            w.untitled = not journal.rounds
            self.context_used = 0
            self._session(clock, caps)
            w.replace_link(journal)

    def _session(self, clock, caps):
        w = self.worker
        opts = {"cwd": w.cwd, "mcpServers": [w.bridge.entry()] if w.bridge else []}
        if w.lead and not w.remote:
            from .lead import AGY_TITLE
            # Empty is a known baseline. None means an older link with unknown rules.
            w.began = _FIRST + w.lead.rules if w.lead.rules else ""
            if w.untitled:
                # Use the same startup channel as settings, never append to the user's message.
                w.began = AGY_TITLE + "\n\n" + w.began
            w.told_rules, w.noted = w.lead.rules, digest(w.lead.rules)
        if w.lead and w.began:
            opts["_meta"] = {"antigravity": {"systemPrompt": {"append": w.began}}}
        method = "session/new"
        if w.remote:
            opts["sessionId"] = w.remote
            if "resume" in (caps.get("sessionCapabilities") or {}):
                method = "session/resume"
            elif caps.get("loadSession") is True:
                method = "session/load"
            else:
                raise Interrupted("session", "Antigravity가 기존 대화를 이어갈 수 없습니다.")
        result = self.call(clock, method, opts)
        w.bind(result.get("sessionId", w.remote))
        if result.get("cwd") and Path(result["cwd"]) != Path(w.cwd):
            raise Interrupted("permission", "Antigravity 작업 폴더가 일치하지 않습니다.")
        self.configure(clock, result)
        w.initialized = True

    def shortened(self):
        # Only the original system prompt is sure to survive a shorter conversation.
        from .lead import AGY_TITLE
        w = self.worker
        if w.began is None or w.noted != digest(w.began.removeprefix(AGY_TITLE + "\n\n").removeprefix(_FIRST)):
            w.noted = None

    def prepare_rules(self, link, compact):
        w = self.worker
        self.note = ""
        if link:
            # Only the link has a receipt. Even a running client may have refused the previous prompt.
            w.noted = link.get("noted")
            if not w.noted and w.began == w.told_rules == w.lead.rules:  # unchanged since 0.4.3–0.4.5
                w.noted = digest(w.lead.rules)
        if compact:
            self.shortened()
            return
        current = digest(w.lead.rules)
        if w.noted == current:
            return
        before = "\n".join(filter(None, (w.began, w.told_rules)))
        self.note = w.lead.changed_rules(None if w.began is None and not before else before)
        # The checkpoint remembers what might need revoking, even on a crash. Only
        # acceptance writes the worker's new digest back to the conversation.
        link.pop("noted", None)
        link["rules"] = self.note
        w.told_rules, w.noted = self.note, current

    def update(self, update, col, pending):
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text" and isinstance(content.get("text"), str):
                col.text += content["text"]
                self.notice = _notice_start(col.text, content["text"], self.notice)
                # Ignore possible client errors, including a quota notice split across chunks.
                if self.notice is None and content["text"]:
                    col.output_chunk(content["text"])
                col.steps.rest()
                col.draft(col.text[col.published:], fresh=True)
        elif kind == "agent_thought_chunk":
            content = update.get("content") or {}
            if content.get("type") == "text" and isinstance(content.get("text"), str) and content["text"]:
                col.output_chunk(content["text"])
                col.steps.think(content["text"])
        elif kind == "config_option_update":
            self.validate(_model_options(update))
        elif kind == "current_mode_update":
            mode = update.get("currentModeId")
            if not self.accepts_mode(mode):
                raise Interrupted("permission", "Antigravity 권한 모드가 변경됐습니다.")
        elif kind in ("tool_call", "tool_call_update"):
            ident = update.get("toolCallId")
            if not isinstance(ident, str) or not approvals._valid_id(ident):
                return
            tool = pending.setdefault(ident, {})
            tool.update({k: v for k, v in update.items() if v is not None})
            col.steps.agy(tool)
            if not tool.get("_refused") and steps.blocked(tool):
                self.declined = False
                col.deny(tool.get("title") or tool.get("kind"))
            if "invoke_subagent" in str(tool.get("title")):
                col.delegated = True
                # ACP completes the tool call but need not report the outcome of the work it launched.
                if tool.get("kind") in (None, "other") and re.search(r"\binvoke_subagent\b", str(tool["title"])):
                    col.agent(ident)
            if tool.get("status") in (None, "pending", "in_progress") or tool.get("kind") == "execute":
                col.activity(tool.get("kind"))
            if tool.get("status") != "completed" or tool.get("kind") not in ("edit", "move", "delete"):
                return
            for loc in tool.get("locations") or []:
                if isinstance(loc, dict):
                    col.touch(_local(loc.get("path")))
            for part in tool.get("content") or []:
                if isinstance(part, dict) and part.get("type") == "diff":
                    col.touch(_local(part.get("path")))
            args = tool.get("rawInput") or {}
            if isinstance(args, dict):
                for key in ("TargetFile", "file_path", "target_file"):
                    col.touch(_local(args.get(key)))

    def turn(self, prompt, clock, col):
        w = self.worker
        w.bound = False
        col.check_model(w.model)
        if col.fatal:
            return
        self.declined, self.counted = False, None
        self.notice = None  # where the text ends and the client says why it stopped
        blocks = (images.blocks(prompt, lambda kind, data: {"type": "image", "mimeType": kind, "data": data}) if self.pictures
                  else [{"type": "text", "text": images.named(prompt)}])
        if self.note:
            blocks.insert(0, {"type": "text", "text": self.note})
            self.note = ""
        try:
            with w.bridge.prompt(w.remote) if getattr(w, "bridge", None) else nullcontext():
                result = self.call(clock, "session/prompt", {"sessionId": w.remote,
                                   "prompt": blocks}, collector=col)
        except KeyboardInterrupt:
            w.pipe.interrupt({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": w.remote}},
                             lambda e: (e.get("result") or {}).get("stopReason") == "cancelled")
            raise
        if result.get("sessionId", w.remote) != w.remote:
            raise Interrupted("session", "Antigravity 대화가 일치하지 않습니다.")
        if result.get("modelId") and not (w.stage.effort and w.model == str(result["modelId"]) + "-" + w.stage.effort):
            col.check_model(result["modelId"])
        col.done = True
        col.success = result.get("stopReason") == "end_turn"
        usage = _usage(result)
        quota = _QUOTA_NOTICE.search(col.text)
        failed = self.notice is not None and _NOTICE.fullmatch(col.text, self.notice) is not None
        end = getattr(clock, "direct", None)
        if (end and end.stopped and end.received and end.turn == self.counter and end.thread == w.remote
                and result.get("stopReason") == "cancelled" and not result.get("error") and not col.fatal
                and not quota and not failed and not col.delegated and not col.denials):
            clock.check_cancel()
            col.discard_draft()
            end.complete(col)
            col.usage = usage or {"unmeasured": 1}
            col.tokens()
            return
        # A warning sign can also be part of the model's advice, including after a tool call.
        if failed and usage.get("output") and not _notice_text(col.text[self.notice:]).startswith(_CLIENT_NOTICES):
            failed = False
        if col.success and (quota or failed):
            at = quota.start() if quota else self.notice
            before, said = col.text[:at], "Individual quota reached" if quota else _notice_text(col.text[at:])[1:].strip()
            unused = not (w.bound or any(usage.values()) or col.denials or col.delegated or before.strip())
            # During its work the client counts tokens after everything the model writes, but not after its own notice.
            late = failed or self.counted is not None and self.counted <= quota.start("notice")
            if unused or late:
                col.discard_draft()
                col.success, col.error, col.text = False, said, before
                if late:
                    if before[col.published:].strip():
                        col.message(before[col.published:])
                    col.usage = {**usage, **({"unmeasured": 1} if col.delegated else {})}
                    col.tokens()
                return
        # Progress it wrote before somebody or a rule said no is not an answer.
        col.declined = bool(col.success and col.denials and not col.text[col.denied_at:].strip())
        # A failed helper's report must carry its last progress to the lead even if the window showed it.
        seen = 0 if col.declined and getattr(w.stage, "kind", None) in ("code", "docs") else col.published
        if col.success and seen and col.text[seen:].strip():
            # Do not send the same progress text back in a subsequent handoff.
            col.text, seen = col.text[seen:], 0
        col.usage = {**usage, **({"unmeasured": 1} if col.delegated else {})}  # it does not say what they used
        col.tokens()
        if col.declined:
            col.text = "\n\n".join(filter(None, (trim_message(col.text[seen:]), DECLINED if self.declined else BLOCKED)))
        if not col.success:
            col.error = str(result.get("stopReason") or "Antigravity ACP 작업이 끝나지 않았습니다.")
