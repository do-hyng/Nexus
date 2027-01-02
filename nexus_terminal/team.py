"""One main agent does the work. Helpers are configured roles it may hand a part to.

Nothing here reads a request to guess its kind. The main agent decides when a
hand-off helps; this module only turns saved choices into an exact model.
"""
from __future__ import annotations

import re

from . import outbox
from .config import EFFORT_NAME, MODEL_NAME, PROVIDERS
from .planner import CHAT, COMPACT, MAX_REQUEST, Plan, PlanError, Stage
from .providers import LABELS, pick_model, project_files
from .textutil import clip_middle, trim_message

HELPERS = {"code": "코드 작성", "docs": "문서 작성", "research": "조사", "review": "검토"}
READ_ONLY = ("research", "review")
POLICIES = ("auto", "always", "off")
MEETING = (None, "meeting")  # a Nexus picker choice, never a CLI model id
MODES = {(None, None): "Auto", MEETING: "Assemble"}  # their names on the screen, in every language
FIRST = {"code": "claude", "docs": "agy", "research": "agy", "review": None}
# Tried in this order when a role has no service of its own. Only enabled ones count.
PREFERENCE = {"code": ("claude", "codex", "agy"), "docs": ("agy", "claude", "codex"),
              "research": ("agy", "codex", "claude"), "review": ("codex", "claude", "agy")}
# The main agent names a size, not a model: names change, and a list of them would travel with every step.
SIZES = {"small": ("economy", "low"), "standard": ("balanced", "medium"), "top": ("quality", "high")}
EFFORTS = ("low", "medium", "high", "xhigh")
LEVELS = {"light": "small", "normal": "standard", "strong": "top"}  # Codex conversations from before 0.2.2 send these
OWN_WORK = "검토 · 작성에도 참여"
TOOL, COLLECT = TOOLS = ("delegate", "collect")
RECALL = "recall"
REPORT_LIMIT = 8_000
MAX_PARTS = 4
TURN_PARTS = 6  # one request must not turn into a pipeline. It gets one review as well, see ``Crew``.


def _text(value, pattern):
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def _choice(entry):
    entry = entry if isinstance(entry, dict) else {}
    who = entry.get("provider")
    return {"provider": who if who in PROVIDERS else None,
            "model": _text(entry.get("model"), MODEL_NAME), "effort": _text(entry.get("effort"), EFFORT_NAME)}


def main_choice(cfg) -> dict:
    if "main" in cfg:
        return _choice(cfg["main"])
    # Earlier versions kept a default model per service. Carry over the one that would lead.
    who = next((p for p in PROVIDERS if cfg["providers"][p]["enabled"]), None)
    pref = cfg["providers"][who] if who else {}
    fixed = pref.get("model") or pref.get("effort")
    return _choice({"provider": who, "model": pref["model"], "effort": pref["effort"]} if fixed else None)


def helper_choice(cfg, role) -> dict:
    """Unset roles keep a client chosen in an earlier version, then the starting setup."""
    rows = cfg.get("helpers")
    entry = rows.get(role) if isinstance(rows, dict) else None
    out = _choice(entry)
    policy = entry.get("policy") if isinstance(entry, dict) else None
    out["policy"] = policy if policy in POLICIES else "auto"
    if not isinstance(entry, dict) or "provider" not in entry:
        old = cfg.get("roles")
        old = old.get(role) if isinstance(old, dict) else None
        old = old if old in PROVIDERS else None
        out["provider"] = old or FIRST[role]
        # A starting suggestion must not look like a broken setting when the service is off.
        if not old and not cfg["providers"].get(out["provider"] or "", {}).get("enabled"):
            out["provider"] = None
    return out


def parallel(cfg) -> bool:
    """Helpers may work side by side unless the user turned it off."""
    return cfg.get("parallel") is not False


def set_main(cfg, **values):
    cfg["main"] = {**main_choice(cfg), **values}


def meeting_choice(cfg):
    """Materialize independent meeting defaults on the first explicit edit."""
    saved = cfg.get("meeting")
    saved = saved if isinstance(saved, dict) else {}
    main = main_choice(cfg)
    lead = saved.get("lead")
    if lead not in PROVIDERS:
        lead = main["provider"] or next((p for p in PROVIDERS if cfg["providers"][p]["enabled"]), PROVIDERS[0])
    members = saved.get("members")
    members = members if isinstance(members, dict) else {}
    choices = {}
    for name in PROVIDERS:
        default = main if main["provider"] == name else cfg["providers"][name]
        choices[name] = {**_choice(members.get(name, default)), "provider": name}
    return {"lead": lead, "members": choices}


def set_meeting(cfg, *, lead=None, member=None):
    value = meeting_choice(cfg)
    if lead in PROVIDERS:
        value["lead"] = lead
    if member:
        choice = _choice(member)
        if choice["provider"]:
            value["members"][choice["provider"]] = choice
    cfg["meeting"] = value


def set_helper(cfg, role, **values):
    if not isinstance(cfg.get("helpers"), dict):
        cfg["helpers"] = {}
    cfg["helpers"][role] = {**helper_choice(cfg, role), **values}


def main_provider(cfg, enabled, chosen=None) -> str:
    wanted = chosen or main_choice(cfg)["provider"]
    if wanted:
        if wanted not in enabled:
            raise PlanError(f"메인 AI로 고른 {LABELS[wanted]}이(가) 꺼져 있습니다. 서비스를 켜거나 메인 AI를 바꾸세요.")
        return wanted
    if not enabled:
        raise PlanError("켜진 서비스가 없습니다. 설정에서 서비스를 켜 주세요.")
    return next(p for p in PROVIDERS if p in enabled)


def direct_choice(provider, model):
    """A specific picker model runs alone. Legacy service-only choices still use the Nexus team."""
    return bool(provider and model)


def selection(cfg, enabled, provider=None, model=None):
    """The client, fixed model and fixed effort behind a choice that leaves some of them open."""
    if (provider, model) == MEETING:
        meeting = meeting_choice(cfg)
        name = main_provider(cfg, enabled, meeting["lead"])
        member = meeting["members"][name]
        return name, member["model"], member["effort"]
    who = main_provider(cfg, enabled, provider)
    saved = main_choice(cfg)
    if model or saved["provider"] not in (None, who):
        return who, model, None
    return who, saved["model"], saved["effort"]


def _resolve(cfg, provider, catalogs, tier, effort, model, level):
    try:
        return pick_model(provider, catalogs(provider), tier, effort, model, level,
                          allowed=cfg["providers"][provider].get("allowed_models"))
    except ValueError as exc:
        raise PlanError(str(exc)) from exc


def main_target(cfg, enabled, catalogs, *, provider=None, model=None, effort=None):
    """Resolve defaults and service-specific aliases for a new message."""
    who, model, saved = selection(cfg, enabled, provider, model)
    name, level = _resolve(cfg, who, catalogs, "balanced", "medium", model, effort or saved)
    return who, name, level


def main_stage(cfg, enabled, catalogs, access, provider, model, effort):
    who, name, level = main_target(cfg, enabled, catalogs, provider=provider, model=model, effort=effort)
    return Stage(CHAT, "chat", who, name, level, write=access != "read", web=True)


def make_plan(request, cfg, enabled, catalogs, *, access="auto", provider=None, model=None, effort=None) -> Plan:
    """A single step. The client's own agent decides what the request needs."""
    request = COMPACT if request.strip() == COMPACT else trim_message(request)
    if not request:
        raise PlanError("요청 내용이 비어 있습니다.")
    if len(request) > MAX_REQUEST:
        raise PlanError(f"요청이 너무 깁니다 ({len(request)}자, 최대 {MAX_REQUEST}자). 파일로 저장한 뒤 경로를 알려 주세요.")
    stage = main_stage(cfg, enabled, catalogs, access, provider, model, effort)
    return Plan(request, "question", "normal", "auto", [stage], sizes=[])


def candidates(cfg, role, enabled, main) -> tuple:
    """Who may take a role, the default first. A review may also go to the main agent's service, in a new conversation."""
    chosen = helper_choice(cfg, role)["provider"]
    if chosen:
        return (chosen,) if chosen in enabled else ()
    others = tuple(p for p in PREFERENCE[role] if p in enabled and p != main)
    return (*others, main) if others and role == "review" and main in enabled else others


def _assign(role, order, main, wanted, authors):
    """The service for an automatic role, and whether it reviews work of its own."""
    own = False
    if role == "review":
        # Without a record of who wrote the files, it was most likely the main agent.
        free = [p for p in order if p not in (authors or (main,))]
        own = not free
        # Everyone took part: the one that wrote the least, in a new conversation.
        order = free or sorted((p for p in order if p != main), key=lambda p: authors[p])[:1]
    return (wanted if wanted in order else order[0]), own


def helper_stage(cfg, call, enabled, catalogs, *, main, write, authors=None) -> Stage:
    """A saved choice always wins. What is on automatic follows the main agent's call.

    ``authors`` counts the files each service changed among those to review.
    """
    role = call["role"]
    choice = helper_choice(cfg, role)
    if role not in HELPERS or choice["policy"] == "off":
        raise PlanError("이 역할은 메인 AI가 직접 하도록 설정되어 있습니다.")
    who = choice["provider"]
    if who and who not in enabled:
        raise PlanError(f"이 역할을 맡은 {LABELS[who]}이(가) 꺼져 있습니다.")
    own = False
    if not who:
        order = candidates(cfg, role, enabled, main)
        if not order:
            raise PlanError("이 역할을 맡을 다른 서비스가 없습니다.")
        who, own = _assign(role, order, main, call.get("service"), authors or {})
    tier, effort = SIZES[call.get("model") or "standard"]
    name, strength = _resolve(cfg, who, catalogs, tier, call.get("effort") or effort, choice["model"], choice["effort"])
    return Stage(OWN_WORK if own else HELPERS[role], role, who, name, strength, write=write and role not in READ_ONLY,
                 web=role == "research", assigned=bool(choice["provider"]))


def available(cfg, enabled, main, write=True) -> dict:
    """Roles that can run right now, with the clients that may take each one. A read-only chat has no use for a writer."""
    out = {}
    for role in HELPERS if write else READ_ONLY:
        policy = helper_choice(cfg, role)["policy"]
        order = candidates(cfg, role, enabled, main)
        if policy != "off" and order:
            out[role] = order, policy
    return out


# What the main AI hears is who takes which work and how to hand it over, never how to work.
_USE = {"code": "creating or changing code", "docs": "writing or changing documents",
        "research": "looking something up in many files or on the web, read-only", "review": "checking finished work, read-only"}
_GOOD_AT = {"codex": "tracing, running and checking code", "claude": "intricate code, careful reasoning, polished text",
            "agy": "web lookups, broad reading, documents. Read-only it opens files but cannot search the folder"}


def recall_sender(session, *parts):
    """MCP uses a private connection. Reject any explicit child or conflicting session on that connection."""
    return bool(session) and all(
        not any(part.get(k) for k in ("agent_id", "agentId", "parent_tool_use_id", "parentToolUseId", "claudecode/agentId"))
        and all(part.get(k) in (None, session) for k in ("session_id", "sessionId", "claudecode/sessionId"))
        for part in parts if isinstance(part, dict))


def recall_tool() -> dict:
    """Advertised independently of the configured helper roles."""
    return {
        "name": RECALL,
        "description": "Earlier messages of this chat. Without arguments: the recent turns.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 200,
                      "description": "Case-insensitive literal text to find."},
            "turn": {"type": "integer", "minimum": 1, "description": "Read or search this turn only."},
            "offset": {"type": "integer", "minimum": 0, "description": "Start at 0 or use the returned offset."}}}}


def tools(cfg, enabled, main, write=True) -> tuple:
    """Kept short: the main agent carries these definitions through every step."""
    lasting = main == "codex"  # its conversation keeps the tools it starts with, so what the user can change is up to ``rules``
    roles = available(cfg, enabled, main, write or lasting)
    if not roles:
        return ()
    side = parallel(cfg) or lasting
    offer = HELPERS if lasting else roles
    lines = [f"- {role}: {_USE[role]}"
             + ("" if lasting else f" ({' or '.join(roles[role][0]) if len(roles[role][0]) > 1 else LABELS[roles[role][0][0]]})")
             for role in offer]
    choices = [helper_choice(cfg, role) for role in roles]
    several = [p for p in PROVIDERS if any(len(who) > 1 and p in who for who, _ in roles.values())]
    if several:
        lines.append("`service` picks one where a role has several. Default: the first. "
                     + "; ".join(f"{p} ({LABELS[p]}): {_GOOD_AT[p]}" for p in several) + ".")
    pick = {}
    if lasting or several:
        pick["service"] = {"type": "string", "enum": list(PROVIDERS) if lasting else several}
    if lasting or any(not c["model"] for c in choices):
        pick["model"] = {"type": "string", "enum": list(SIZES), "description": "small: routine work. top: hard problems. Default: standard."}
    if lasting or any(not c["effort"] for c in choices):
        pick["effort"] = {"type": "string", "enum": list(EFFORTS), "description": "Default: what fits the model."}
    hand_off = {
        "name": TOOL,
        "description": (
            "Hand parts of the request to other AIs that work in this folder: independent multi-step work or broad lookups.\nRoles:\n"
            + "\n".join(lines) + "\nHelpers get an excerpt of this request, the last two turns and finished reports."
            + (_SIDE if side else "")),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["parts"],
            "properties": {"parts": {"type": "array", "minItems": 1, "maxItems": MAX_PARTS, "items": {
                "type": "object", "additionalProperties": False, "required": ["role", "task"],
                "properties": {
                    "role": {"type": "string", "enum": [*offer]},
                    "task": {"type": "string", "description": "The whole assignment. The helper gets these words as they are."},
                    "request_turn": {"type": "integer", "minimum": 1,
                                     "description": "Number of an earlier turn whose user message the helper also gets word for word."},
                    "files": {"type": "array", "items": {"type": "string"},
                              "description": "Paths to change, to build on or to start from."},
                    **pick,
                }}}}}}
    if main in PROVIDERS:
        hand_off["inputSchema"]["properties"]["final"] = {
            "type": "boolean", "description": "true if one code or docs part is the entire request. Its report then goes to the user as the answer."}
    if main == "claude":
        hand_off["_meta"] = {"anthropic/alwaysLoad": True}
    collect = {
        "name": COLLECT,
        "description": f"Returns the reports of parts started with {TOOL}" + (" in the background" if side else "")
                       + ", and waits for those still working." + (" If one is still working after a few minutes, call it again."
                                                                   if main == "agy" else ""),
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "ids": {"type": "array", "items": {"type": "string"}, "description": "Default: every report not read yet."}}}}
    if not side:
        # Antigravity gives up a long call, so it needs a way to go on waiting.
        return (hand_off, collect) if main == "agy" else (hand_off,)
    hand_off["inputSchema"]["properties"]["background"] = {
        "type": "boolean", "description": f"true returns at once and {COLLECT} brings the reports. Default: wait for them."}
    return hand_off, collect


def summary(tools) -> str:
    """All that Codex knows of these tools until it opens them."""
    names = {tool["name"] for tool in tools}
    return " ".join(filter(None, (
        f"Other AIs on this computer can take over independent multi-step parts of the request or broad lookups ({TOOL}, {COLLECT})."
        if TOOL in names else "",
        f"Earlier messages of this chat that you do not see in this conversation ({RECALL})." if RECALL in names else "")))


_SIDE = (" Parts of one call run at the same time. One that changes or builds on `files` of another waits for it. In the background, "
         "a part that changes files needs `files`.")


def offered(tools) -> list:
    """What a conversation can use: roles to hand over to, work in the background and the search of its record."""
    search = [RECALL] if any(t["name"] == RECALL for t in tools) else []
    hand_off = next((t for t in tools if t["name"] == TOOL), None)
    if not hand_off:
        return search
    fields = hand_off["inputSchema"]["properties"]
    part = fields["parts"]["items"]["properties"]
    flexible = (set(part.get("service", {}).get("enum", ())) == set(PROVIDERS) and "model" in part and "effort" in part)
    return [*part["role"]["enum"], *(["background"] if "background" in fields else []),
            *(["choices"] if flexible else []), *search]


def lacks(cfg, enabled, link, write) -> set:
    """What the user has switched on, but this Codex conversation cannot use, because it started without it."""
    known = link.get("tools", True)
    if not isinstance(known, list):
        known = (*HELPERS, "background")  # noted before 0.2.3, without the names
    roles = available(cfg, enabled, "codex", write)
    needed = set(roles)
    if roles and parallel(cfg):
        needed.add("background")
    # Older clients recorded the roles but not the optional fields. Their original schema is immutable.
    for role, (services, _) in roles.items():
        saved = helper_choice(cfg, role)
        if len(services) > 1 or not saved["model"] or not saved["effort"]:
            needed.add("choices")
            break
    return needed.difference(known)


def missing(cfg, enabled, main, write=True) -> dict:
    """Roles the user gave to a service that cannot take them now: {role: (service or None, policy)}."""
    here, out = available(cfg, enabled, main, write), {}
    for role in HELPERS if write else READ_ONLY:
        choice = helper_choice(cfg, role)
        if role not in here and choice["policy"] != "off" and (choice["provider"] or choice["policy"] == "always"):
            out[role] = choice["provider"], choice["policy"]
    return out


def instead(cfg, role) -> str:
    """What the main agent does when a helper cannot take its part. Nobody replaces a fixed choice in silence."""
    choice = helper_choice(cfg, role)
    if choice["policy"] == "always":
        return "The user always gives this work to a helper. Say what went wrong and ask the user before you do it yourself."
    if choice["provider"] or choice["model"]:
        return "Do this part yourself and mention it in your answer."
    return "Do this part yourself."


def instead_of(cfg, roles) -> str:
    """The same for several parts of one call."""
    said = {}
    for role in dict.fromkeys(roles):
        said.setdefault(instead(cfg, role), []).append(role)
    return next(iter(said)) if len(said) == 1 else "\n".join(f"{', '.join(names)}: {text}" for text, names in said.items())


# To take up the work of a stopped helper is the user's decision. Retrying the task is one.
ONLY_IF_ASKED = " Take it up again only if the user asks for it."
ASKED = " The user has asked to continue this task."
_EARLIER = " Take up this work again only if the user asks for it. Then do only what is left of it,"  # in tasks from before 0.7.0


def halted(started, write) -> str:
    """For a helper that ended with its task. It says what may be left, and starts nothing by itself."""
    return (("The task ended early and this helper was stopped before it was done." if started else
             "The task ended early, and this helper never started.")
            + (" It may already have changed some files." if started and write else " It changed no files.") + ONLY_IF_ASKED)


def reopened(rows) -> list:
    """What a retry says about the helpers of this same task. The words of an AI stay as they are."""
    return [{**row, "text": row["text"].replace(_EARLIER if _EARLIER in row["text"] else ONLY_IF_ASKED, ASKED, 1)}
            if outbox.halted(row) else row for row in rows]


def always(cfg, write=True) -> tuple:
    return tuple(role for role in (HELPERS if write else READ_ONLY) if helper_choice(cfg, role)["policy"] == "always")


def unaided(fixed) -> str:
    """For a call that cannot be served at all, whatever it asked for."""
    return "Do this part yourself" + (f", but ask the user before you do what always goes to a helper: {_named(fixed)}."
                                      if fixed else ".")


def not_yours(fixed) -> str:
    """For a subagent of the main agent. Work the user always assigns goes back to the one that may hand it over."""
    return ("Only the main agent may call this tool. Do your work yourself"
            + (f", except for what the user always gives to a helper: {_named(fixed)}. Leave that to the main agent." if fixed else "."))


_ASSIGNED = "The user always gives this work to a helper"
_ASSIGNED_BEFORE = (_ASSIGNED, "The user's Nexus settings assign")  # the second one in conversations from before 0.7.0
LOOK_ONLY = "This chat is read-only now: only research and review can be handed over."


ONE_BY_ONE = "Helpers take their parts one after another now, and `background` has no effect."


_WRITTEN = re.compile(r"<((?:user|deleted)_instructions(?:_\d+)?)>\n(.*?)\n</\1>", re.S)
_QUOTE_LIMIT = 4_000  # one full set of old instructions, in addition to what applies now


def _quote(kind, words):
    """An example in the user's text may itself include the closing tag."""
    base = tag = kind + "_instructions"
    number = 0
    while f"</{tag}>" in words:
        number += 1
        tag = f"{base}_{number}"
    return f"<{tag}>\n{words}\n</{tag}>"


def standing(text) -> str:
    """What the user wrote in the settings for every chat. The words stay as they are."""
    return "The user's own instructions for every chat:\n" + _quote("user", trim_message(text)) if text.strip() else ""


def rules(cfg, enabled, main, write=True) -> str:
    """The user's settings as the main agent has to know them: who takes which work now, and how to hand it over."""
    roles = available(cfg, enabled, main, write)
    fixed = [role for role, (_, policy) in roles.items() if policy == "always"]
    gone = [role for role, (_, policy) in missing(cfg, enabled, main, write).items() if policy == "always"]
    lines = []
    if main == "codex":  # its conversation keeps the tool it started with, so what has changed since is said here
        if not write and any(role not in READ_ONLY for role in available(cfg, enabled, main)):
            lines.append(LOOK_ONLY)
        if roles:
            if not parallel(cfg):
                lines.append(ONE_BY_ONE)
            lines.append("Helpers now: " + "; ".join(f"{role}: {' or '.join(who)}" for role, (who, _) in roles.items()) + ".")
    if fixed:
        lines.append(f"{_ASSIGNED}: {_named(fixed)}. Hand over every part of it with `{TOOL}`, however small, and never do it yourself."
                     + (" Each request that changed files therefore needs a review before your final answer." if "review" in fixed else ""))
    if gone:
        lines.append(f"{_ASSIGNED} whose service is off now: {_named(gone)}. Say so and ask the user before you do it yourself.")
    if roles:
        # Without this the client gives such a part to a subagent of its own, and the user's choice of service is lost.
        sample = '{"parts":[{"role":"' + next(iter(roles)) + '","task":"..."}]}'
        call = (f"text(await tools.nexus__delegate({sample}))" if main == "codex" else
                f"mcp__nexus__delegate with {sample}" if main == "claude" else f"Nexus delegate with {sample}")
        lines.append(f"To hand over work of these roles ({', '.join(roles)}), use `{TOOL}` and not a subagent of your own. Call it "
                     f"directly: {call}."
                     # Codex does not see the other fields of the tool before it looks them up.
                     + (' If one code or docs part is the entire request, add "final":true beside "parts" and its report answers the user.'
                        if main == "codex" and {"code", "docs"} & set(roles) else ""))
    return "\n\n".join(lines)


def _named(roles):
    return "; ".join(f"{role} ({_USE[role].removesuffix(', read-only')})" for role in roles)


def _lines(words):
    return [line.strip() for line in words.splitlines() if line.strip()]


def _one_edit(a, b):
    """A single correction, including a transposition, doesn't revoke the whole instruction."""
    if abs(len(a) - len(b)) > 1:
        return False
    for i, (left, right) in enumerate(zip(a, b)):
        if left != right:
            if len(a) != len(b):
                return a[i + 1:] == b[i:] or b[i + 1:] == a[i:]
            return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])
    return True


def deleted(text, before) -> list:
    """Quote whole lines, newest first for the budget, in their original order for the model."""
    here = [line for _, words in _WRITTEN.findall(text) for line in _lines(words)]
    seen = set(here)
    current = "".join("".join(here).split())
    gone, room = [], _QUOTE_LIMIT
    for _, words in reversed(_WRITTEN.findall(before)):
        lines = _lines(words)
        previous = set(lines)
        # Only new lines can be edits. Check across line breaks as the user may just have rewrapped the text.
        edits = ["".join(line.split()) for line in here if line not in previous]
        if edits and _one_edit("".join(words.split()), current):
            seen.update(lines)
            continue
        joined = "".join(edits)
        for line in reversed(lines):
            if line in seen:
                continue
            seen.add(line)
            old = "".join(line.split())
            if old in joined or any(_one_edit(old, new) for new in edits):
                continue
            if len(line) > room:
                return gone[::-1]
            gone.append(line)
            room -= len(line) + 1
    return gone[::-1]


def changed_rules(text, before=None, *, delegate=True) -> str:
    """The standing instruction for a conversation that started with another one. ``before``: all it may still go by, if known.

    What the user deleted is quoted. Small models that only heard that it is gone went on the way their last answers did."""
    gone = deleted(text, before or "")
    current = "<user_instructions" in text
    own = ""
    if gone:
        own = "Earlier versions of the user's instructions:" if current else "The user deleted these instructions:"
        own += "\n" + _quote("deleted", "\n".join(gone)) + "\nThey no longer apply. "
        own += ("The current ones are below." if current else
                "Do not follow them in your next answer or any later one, although your earlier answers did.")
    elif before is None and not current:
        own = "The user has no instructions for every chat any more."
    helpers = ""
    if _ASSIGNED not in text and (before is None or any(mark in before for mark in _ASSIGNED_BEFORE) or not delegate and TOOL in before):
        helpers = "No work always goes to a helper any more." if delegate else "No Nexus helpers are available for this request."
    return "Current Nexus settings, in place of the earlier ones. " + " ".join(filter(None, (own, text, helpers)))


def arguments(raw) -> tuple[list, bool]:
    """Validate a model-supplied call: its parts, and whether to answer at once. Nothing is guessed."""
    if not isinstance(raw, dict):
        raise PlanError("parts must be a list of hand-offs.")
    if "final" in raw and type(raw["final"]) is not bool:
        raise PlanError("final must be true or false.")
    background = raw.get("background", False)
    if not isinstance(background, bool):
        raise PlanError("background must be true or false.")
    # A Codex conversation keeps the tool it started with, which took a single part.
    parts = raw["parts"] if "parts" in raw else [raw]
    if not isinstance(parts, list) or not 0 < len(parts) <= MAX_PARTS:
        raise PlanError(f"parts must hold 1 to {MAX_PARTS} hand-offs.")
    return _one_review([_part(p) for p in parts]), background


def _one_review(calls):
    """A request gets one review, so several in one call become one that covers them all."""
    found = [c for c in calls if c["role"] == "review"]
    if len(found) < 2:
        return calls
    whole = {**found[0], "files": list(dict.fromkeys(f for c in found for f in c["files"])) if all(c["files"] for c in found) else [],
             "task": "\n\n".join(f"{n}. {c['task']}" + (f"\nFiles: {', '.join(c['files'])}" if c["files"] else "")
                                 for n, c in enumerate(found, 1))}
    sources = {c["request_turn"] for c in found if "request_turn" in c}
    if len(sources) > 1:
        raise PlanError("A combined review can refer to one earlier user request. Include other details in the task.")
    if sources:
        whole["request_turn"] = sources.pop()
    for key, order in (("model", tuple(SIZES)), ("effort", EFFORTS)):
        named = [c[key] for c in found if c.get(key)]
        if named:
            whole[key] = max(named, key=order.index)
    return [whole if c is found[0] else c for c in calls if c["role"] != "review" or c is found[0]]


def _part(raw) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("role"), str) or raw["role"] not in HELPERS:
        raise PlanError("role must be one of: " + ", ".join(HELPERS))
    task = raw.get("task")
    if not isinstance(task, str) or not task.strip() or len(task) > MAX_REQUEST:
        raise PlanError("task must describe the work.")
    files = raw.get("files") or []
    if not isinstance(files, list) or len(files) > 200 or not all(isinstance(f, str) and len(f) < 1000 for f in files):
        raise PlanError("files must be a list of paths.")
    out = {"role": raw["role"], "task": trim_message(task), "files": files}
    if "request_turn" in raw:
        number = raw["request_turn"]
        if type(number) is not int or number < 1:
            raise PlanError("request_turn must be a positive turn number.")
        out["request_turn"] = number
    for key, known in (("service", PROVIDERS), ("model", SIZES), ("effort", EFFORTS), ("level", LEVELS)):
        value = raw.get(key)
        if value and (not isinstance(value, str) or value not in known):
            raise PlanError(f"{key} must be one of: " + ", ".join(known))
        if value:
            out[key] = value
    level = out.pop("level", None)
    if level:
        out.setdefault("model", LEVELS[level])
    return out


# Fixed text for an AI is in English. What the user or another AI wrote goes along unchanged.
def listing(folder) -> str:
    """Antigravity's own tools open a file but neither list nor search a folder, and without a right to change files it runs nothing."""
    names, more = project_files(folder)
    if not names:
        return ""
    return ("[Files in the folder. Nothing can be run here, and the folder cannot be listed or searched]\n" + "\n".join(names)
            + ("\n(This is only a part. There may be more.)" if more else ""))


def helper_prompt(stage, call, folder) -> str:
    """The main agent's words as they are. What a helper may do is up to its permissions, not to a sentence here."""
    answer = "Your answer goes straight to the user." if call.get("final") else ""
    place = listing(folder) if stage.provider == "agy" and not stage.write else ""
    files = "[Related files]\n" + "\n".join(call["files"]) if call["files"] else ""
    return "\n\n".join(filter(None, (answer, place, f"[Your part]\n{call['task']}", files))) + "\n"


def report(stage, result, elapsed) -> str:
    head = " · ".join(filter(None, (LABELS[stage.provider], result.model or stage.model, stage.effort, f"{elapsed:.0f}s")))
    lines = [f"[{head}]"]
    if result.files:
        lines.append("Changed files: " + ", ".join(result.files[:50]))
    if stage.role == OWN_WORK:
        lines.append("Every other service was unavailable or took part as well, so this reviewer had also changed some of these files.")
    if result.denials:
        lines.append("Blocked by permissions: " + ", ".join(result.denials[:10]))
    return "\n".join(lines) + "\n\n" + clip_middle(result.text, REPORT_LIMIT)


def recap(history) -> str:
    """Only for a client that has not seen these messages in its own conversation."""
    if not history:
        return ""
    return ("[Summary of the conversation so far, for reference]\n" + "\n\n".join(f"User: {q}\nAnswer: {a}" for q, a in history))
