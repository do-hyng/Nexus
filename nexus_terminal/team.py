"""One main agent does the work. Helpers are configured roles it may hand a part to.

Nothing here reads a request to guess its kind. The main agent decides when a
hand-off helps; this module only turns saved choices into an exact model.
"""
from __future__ import annotations

from .config import EFFORT_NAME, MODEL_NAME, PROVIDERS
from .planner import CHAT, MAX_REQUEST, Plan, PlanError, Stage
from .providers import LABELS, pick_model, project_files
from .textutil import clip_middle

HELPERS = {"code": "코드 작성", "docs": "문서 작성", "research": "조사", "review": "검토"}
READ_ONLY = ("research", "review")
POLICIES = ("auto", "always", "off")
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
REPORT_LIMIT = 8_000
MAX_PARTS = 4
TURN_PARTS, TURN_REVIEWS = 6, 1  # one request must not turn into a pipeline
HAND_OFF = ("codex", "claude")  # clients whose protocol lets the host serve a tool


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


def selection(cfg, enabled, provider=None, model=None):
    """The client, fixed model and fixed effort behind a choice that leaves some of them open."""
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


def make_plan(request, cfg, enabled, catalogs, *, access="auto", provider=None, model=None, effort=None) -> Plan:
    """A single step. The client's own agent decides what the request needs."""
    request = request.strip()
    if not request:
        raise PlanError("요청 내용이 비어 있습니다.")
    if len(request) > MAX_REQUEST:
        raise PlanError(f"요청이 너무 깁니다 ({len(request)}자, 최대 {MAX_REQUEST}자). 파일로 저장한 뒤 경로를 알려 주세요.")
    who, model, saved = selection(cfg, enabled, provider, model)
    name, level = _resolve(cfg, who, catalogs, "balanced", "medium", model, effort or saved)
    stage = Stage(CHAT, "chat", who, name, level, write=access != "read", web=True)
    return Plan(request, "question", "normal", "auto", [stage])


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


def available(cfg, enabled, main) -> dict:
    """Roles that can run right now, with the clients that may take each one."""
    out = {}
    for role in HELPERS:
        policy = helper_choice(cfg, role)["policy"]
        order = candidates(cfg, role, enabled, main)
        if policy != "off" and order:
            out[role] = order, policy
    return out


_USE = {"code": "a separable piece of implementation", "docs": "sizeable documents and other prose",
        "research": "a read-only lookup across many files or web sources, returned as a short brief",
        "review": "one read-only check of a large or risky change, or when the user asks for it. Name the files to check"}
_GOOD_AT = {"codex": "tracing, running and checking code", "claude": "intricate code, careful reasoning and polished text",
            "agy": "web lookups, broad reading and documents. It reads files but cannot search the folder, so name the likely ones"}


def tools(cfg, enabled, main) -> tuple:
    """Kept short: the main agent carries these definitions through every step."""
    roles = available(cfg, enabled, main) if main in HAND_OFF else {}
    if not roles:
        return ()
    side = parallel(cfg)
    lines = [f"- {role}: {_USE[role]} ({' or '.join(who) if len(who) > 1 else LABELS[who[0]]})"
             + (". It reads files but cannot search them: name the likely ones" if (role, who) == ("research", ("agy",)) else "")
             for role, (who, _) in roles.items()]
    choices = [helper_choice(cfg, role) for role in roles]
    several = [p for p in PROVIDERS if any(len(who) > 1 and p in who for who, _ in roles.values())]
    if several:
        lines.append("Where a role lists several services, set `service` to the one that suits the part, or leave it out for the "
                     "first. " + "; ".join(f"{p} ({LABELS[p]}): {_GOOD_AT[p]}" for p in several) + "."
                     + (" A review goes to a service that did not write those files."
                        if len(roles.get("review", ((), ""))[0]) > 1 else ""))
    pick = {}
    if several:
        pick["service"] = {"type": "string", "enum": several}
    if any(not c["model"] for c in choices):
        pick["model"] = {"type": "string", "enum": list(SIZES),
                         "description": "The smallest that does this part well: small for routine work, standard by default, "
                                        "top only for hard problems."}
    if any(not c["effort"] for c in choices):
        pick["effort"] = {"type": "string", "enum": list(EFFORTS),
                          "description": "How much thinking it needs. Default: low, medium or high with the model."}
    hand_off = {
        "name": TOOL,
        "description": (
            "Hand self-contained parts of the user's request to other AIs on this computer. They work in the same folder, "
            "cannot see this conversation and return short reports. You stay responsible for the result.\nRoles:\n"
            + "\n".join(lines) + "\n"
            "Working alone is the normal case. Each helper reads files for itself, so a hand-off must earn its cost: a lookup that would pull many files or "
            "pages into your context, or an independent part that needs many steps. Do questions, small edits and anything "
            "that is long to explain yourself.\n"
            "Send all independent parts in one call" + (", they run at the same time" if side else "") + ". Put what you "
            "already know into each task. A call can take many minutes without any output, also while the user is asked to "
            "approve something: wait with long timeouts, do not poll, and never look for or end a helper's process. Do not repeat what a helper did or read it all again: check the lines your answer "
            "depends on. Verify in proportion to the change, once, when every part is in, and do not build extra checking tools." + (_SIDE if side else "")),
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": ["parts"],
            "properties": {"parts": {"type": "array", "minItems": 1, "maxItems": MAX_PARTS, "items": {
                "type": "object", "additionalProperties": False, "required": ["role", "task"],
                "properties": {
                    "role": {"type": "string", "enum": list(roles)},
                    "task": {"type": "string",
                             "description": "Goal, constraints, known facts and paths, and what done means."},
                    "files": {"type": "array", "items": {"type": "string"},
                              "description": "Paths to change, to build on or to start from."},
                    **pick,
                }}}}}}
    if not side:
        return (hand_off,)
    hand_off["inputSchema"]["properties"]["background"] = {
        "type": "boolean", "description": "true returns at once so you can keep working. Default: wait for the reports."}
    return hand_off, {
        "name": COLLECT,
        "description": f"Wait for parts started with {TOOL} in the background and read their reports. Call it once, when you "
                       "need them.",
        "inputSchema": {"type": "object", "additionalProperties": False, "properties": {
            "ids": {"type": "array", "items": {"type": "string"}, "description": "Default: every report not read yet."}}}}


_SIDE = (f" Use background only if you have other work meanwhile, then call {COLLECT}. A background part that changes files "
         "needs `files`; leave those alone until its report. Parts that change files run together only if their `files` don't "
         "overlap. Name what a part changes and what it builds on, and it waits for the earlier part.")


def offered(tools) -> list:
    """What a conversation can hand over. A Codex conversation keeps what it started with."""
    if not tools:
        return []
    fields = tools[0]["inputSchema"]["properties"]
    return [*fields["parts"]["items"]["properties"]["role"]["enum"], *(["background"] if "background" in fields else [])]


def rules(cfg, enabled, main, among=tuple(HELPERS)) -> str:
    """Only a role the user always assigns needs a standing instruction. ``among`` is what the conversation can hand over."""
    fixed = [role for role, (_, policy) in (available(cfg, enabled, main) if main in HAND_OFF else {}).items()
             if policy == "always" and role in among]
    if not fixed:
        return ""
    return (f"The user's Nexus settings assign this work to a helper: {', '.join(fixed)}. When a request includes it, "
            f"use the {TOOL} tool for that part instead of doing it yourself, however small it is.")


def changed_rules(text) -> str:
    """The standing instruction for a conversation that started with another one."""
    return ("The user changed the Nexus settings. This replaces what they said before and also covers unfinished work. "
            + (text or f"No work is assigned to a helper in advance any more. Decide yourself when to use the {TOOL} tool."))


def arguments(raw) -> tuple[list, bool]:
    """Validate a model-supplied call: its parts, and whether to answer at once. Nothing is guessed."""
    if not isinstance(raw, dict):
        raise PlanError("parts must be a list of hand-offs.")
    background = raw.get("background", False)
    if not isinstance(background, bool):
        raise PlanError("background must be true or false.")
    # A Codex conversation keeps the tool it started with, which took a single part.
    parts = raw["parts"] if "parts" in raw else [raw]
    if not isinstance(parts, list) or not 0 < len(parts) <= MAX_PARTS:
        raise PlanError(f"parts must hold 1 to {MAX_PARTS} hand-offs.")
    return [_part(p) for p in parts], background


def _part(raw) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("role"), str) or raw["role"] not in HELPERS:
        raise PlanError("role must be one of: " + ", ".join(HELPERS))
    task = raw.get("task")
    if not isinstance(task, str) or not task.strip() or len(task) > MAX_REQUEST:
        raise PlanError("task must describe the work.")
    files = raw.get("files") or []
    if not isinstance(files, list) or len(files) > 200 or not all(isinstance(f, str) and len(f) < 1000 for f in files):
        raise PlanError("files must be a list of paths.")
    out = {"role": raw["role"], "task": task.strip(), "files": files}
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
_DUTY = {"code": "Implement your part so that it really works, and check it with the related tests.",
         "docs": "Write the documents you were given so that they are accurate, read naturally and match the actual files.",
         "research": "Check the relevant files and any web sources you need yourself, and start with the conclusion. Give the file "
                     "path and line number or the source address for each finding, and set apart what you could not confirm. "
                     "Do not change files or run commands.",
         "review": "Read the result yourself and find the problems that matter, with evidence. Do not change files."}


_REPORT = {"code": "When done, briefly report only what you did, the files you changed, how you checked it with what result, and what "
                   "you could not confirm.",
           "research": "Briefly report only the conclusion, where the evidence is, constraints and what you could not confirm. "
                       "Call a guess a guess.",
           "review": "Briefly report only problems you actually confirmed, the most important first, each with file path, line number "
                     "and reason. If there are none, say so."}
_WIDE = ("Only for broad research with 3 or more independent topics, you may use Antigravity's read-only research subagents to look "
         "them up at the same time. Do not use them otherwise. ")


def _listing(folder) -> str:
    """Antigravity's own tools read a file but neither list nor search a folder, unless it may run commands."""
    names, more = project_files(folder)
    if not names:
        return ""
    return ("\n\n[Files in the folder. You cannot list or search it yourself, so choose from these]\n" + "\n".join(names)
            + ("\n(This is only a part. There may be more.)" if more else ""))


def helper_prompt(stage, call, folder) -> str:
    bound = ("Change only files in the working folder that belong to your part. If related files are listed, another helper may be "
             "changing the others: touch those only if you must, and say so in your report."
             ) if stage.write else "You are read-only. Do not change files."
    files = "\n\n[Related files]\n" + "\n".join(call["files"]) if call["files"] else ""
    blind = stage.provider == "agy" and not stage.write
    wide, listing = _WIDE if blind and stage.kind == "research" else "", _listing(folder) if blind else ""
    return (f"You are taking one part of a task that another AI is working on. {_DUTY[stage.kind]} {bound} {wide}"
            "Other work may be going on in the same folder, so do not revert or fix changes that are not yours. "
            "Do not call other AI services, and do not commit, push or deploy. If a permission blocks you, do not work around it. "
            "Verify once, with existing checks that fit the change. Do not build new checking tools or separate verification documents. "
            "Start from the facts and files you were given and read only what you need. Do not read again what is already confirmed or "
            "repeat the same check. "
            f"{_REPORT.get(stage.kind, _REPORT['code'])} Do not copy long file contents or describe every step. "
            "Write the report in the language of the task below.\n\n"
            f"[Your part]\n{call['task']}{files}{listing}\n")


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
    return ("[Summary of the conversation so far, for reference]\n" + "\n\n".join(f"User: {q}\nAnswer: {a}" for q, a in history)
            + "\n\n[This request]\n")
