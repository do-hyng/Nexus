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
LEVELS = {"light": ("economy", "low"), "normal": ("balanced", "medium"), "strong": ("quality", "high")}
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


def helper_stage(cfg, role, level, enabled, catalogs, *, main, write) -> Stage:
    choice = helper_choice(cfg, role)
    if role not in HELPERS or choice["policy"] == "off":
        raise PlanError("이 역할은 메인 AI가 직접 하도록 설정되어 있습니다.")
    who = choice["provider"]
    if who and who not in enabled:
        raise PlanError(f"이 역할을 맡은 {LABELS[who]}이(가) 꺼져 있습니다.")
    if not who:
        order = [p for p in PREFERENCE[role] if p in enabled]
        who = next((p for p in order if p != main), None)
        if not who:
            raise PlanError("이 역할을 맡을 다른 서비스가 없습니다.")
    tier, effort = LEVELS.get(level, LEVELS["normal"])
    name, strength = _resolve(cfg, who, catalogs, tier, effort, choice["model"], choice["effort"])
    return Stage(HELPERS[role], role, who, name, strength, write=write and role not in READ_ONLY,
                 web=role == "research", assigned=bool(choice["provider"]))


def available(cfg, enabled, main) -> dict:
    """Roles that can run right now, with the client that would take each one."""
    out = {}
    for role in HELPERS:
        choice = helper_choice(cfg, role)
        who = choice["provider"]
        if choice["policy"] == "off" or who and who not in enabled:
            continue
        who = who or next((p for p in PREFERENCE[role] if p in enabled and p != main), None)
        if who:
            out[role] = who, choice["policy"]
    return out


_USE = {"code": "a separable piece of implementation", "docs": "sizeable documents and other prose",
        "research": "a read-only lookup across many files or web sources, returned as a short brief",
        "review": "one read-only check of a large or risky change, or when the user asks for it"}


def tools(cfg, enabled, main) -> tuple:
    """Kept short: the main agent carries these definitions through every step."""
    roles = available(cfg, enabled, main) if main in HAND_OFF else {}
    if not roles:
        return ()
    side = parallel(cfg)
    lines = [f"- {role}: {_USE[role]} ({LABELS[who]})"
             + (". It reads files but cannot search them: name the likely ones" if (role, who) == ("research", "agy") else "")
             for role, (who, _) in roles.items()]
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
                              "description": "Paths to start from, or the ones to change."},
                    "level": {"type": "string", "enum": list(LEVELS),
                              "description": "light for routine work, normal by default, strong only for hard problems."},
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
         "needs `files`; leave those alone until its report. One part changes files at a time.")


def offered(tools) -> list:
    """What a conversation can hand over. A Codex conversation keeps what it started with."""
    if not tools:
        return []
    fields = tools[0]["inputSchema"]["properties"]
    return [*fields["parts"]["items"]["properties"]["role"]["enum"], *(["background"] if "background" in fields else [])]


def rules(cfg, enabled, main) -> str:
    """Only a role the user always assigns needs a standing instruction."""
    fixed = [role for role, (_, policy) in (available(cfg, enabled, main) if main in HAND_OFF else {}).items()
             if policy == "always"]
    if not fixed:
        return ""
    return (f"The user's Nexus settings assign this work to a helper: {', '.join(fixed)}. When a request includes it, "
            f"use the {TOOL} tool for that part instead of doing it yourself, however small it is.")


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
    level = raw.get("level") or "normal"
    if not isinstance(level, str) or level not in LEVELS:
        raise PlanError("level must be one of: " + ", ".join(LEVELS))
    return {"role": raw["role"], "task": task.strip(), "files": files, "level": level}


_DUTY = {"code": "맡은 부분을 실제로 동작하게 구현하고 관련 테스트로 확인한다.",
         "docs": "맡은 문서를 실제 파일과 대조해 정확하고 자연스럽게 작성한다.",
         "research": "관련 파일과 필요한 웹 자료를 직접 확인해 결론부터 정리한다. 근거마다 파일 경로와 줄 번호나 출처 주소를 "
                     "붙이고, 확인하지 못한 점을 구분한다. 파일을 바꾸거나 명령을 실행하지 않는다.",
         "review": "결과를 직접 읽고 중요한 문제를 근거와 함께 찾는다. 파일을 바꾸지 않는다."}


_REPORT = {"code": "끝나면 한 일, 바꾼 파일, 확인한 방법과 결과, 확인하지 못한 점만 짧게 보고한다.",
           "research": "결론, 근거 위치, 제약, 확인하지 못한 점만 짧게 보고한다. 추측은 추측이라고 쓴다.",
           "review": "실제로 확인한 문제만 중요한 순서로 파일 경로와 줄 번호, 이유와 함께 짧게 보고한다. 문제가 없으면 그렇게 쓴다."}
_WIDE = ("서로 독립된 주제가 3개 이상인 넓은 조사에서만 Antigravity의 읽기 전용 조사 서브에이전트로 "
         "나눠 동시에 찾아도 된다. 그 밖에는 쓰지 않는다. ")


def _listing(folder) -> str:
    """Antigravity's own tools read a file but neither list nor search a folder, unless it may run commands."""
    names, more = project_files(folder)
    if not names:
        return ""
    return ("\n\n[폴더의 파일 · 직접 목록을 보거나 검색할 수 없으니 여기서 골라 읽는다]\n" + "\n".join(names)
            + ("\n(일부만 적었다. 더 있을 수 있다.)" if more else ""))


def helper_prompt(stage, call, folder) -> str:
    bound = "작업 폴더 안에서 맡은 일과 관련된 파일만 바꾼다." if stage.write else "읽기 전용이다. 파일을 바꾸지 않는다."
    files = "\n\n[관련 파일]\n" + "\n".join(call["files"]) if call["files"] else ""
    lookup = stage.kind == "research" and stage.provider == "agy"
    wide, listing = (_WIDE, _listing(folder)) if lookup else ("", "")
    return (f"다른 AI가 진행 중인 작업에서 한 부분을 맡았다. {_DUTY[stage.kind]} {bound} {wide}"
            "같은 폴더에서 다른 작업이 함께 진행될 수 있으니 맡지 않은 변경은 되돌리거나 고치지 않는다. "
            "다른 AI 서비스를 부르거나 커밋·푸시·배포를 하지 않는다. 권한이 막히면 우회하지 않는다. "
            "검증은 바뀐 부분에 맞는 기존 검사로 한 번만 하고, 새 검사 도구나 별도 검증 문서를 만들지 않는다. "
            "알려 준 사실과 파일에서 시작해 필요한 범위만 읽고, 이미 확인한 내용을 다시 읽거나 같은 검사를 반복하지 않는다. "
            f"{_REPORT.get(stage.kind, _REPORT['code'])} 파일 내용이나 과정을 길게 옮기지 않는다.\n\n"
            f"[맡은 일]\n{call['task']}{files}{listing}\n")


def report(stage, result, elapsed) -> str:
    head = " · ".join(filter(None, (LABELS[stage.provider], result.model or stage.model, stage.effort, f"{elapsed:.0f}s")))
    lines = [f"[{head}]"]
    if result.files:
        lines.append("Changed files: " + ", ".join(result.files[:50]))
    if result.denials:
        lines.append("Blocked by permissions: " + ", ".join(result.denials[:10]))
    return "\n".join(lines) + "\n\n" + clip_middle(result.text, REPORT_LIMIT)


def recap(history) -> str:
    """Only for a client that has not seen these messages in its own conversation."""
    if not history:
        return ""
    return ("[이전 대화 요약 · 참고용]\n" + "\n\n".join(f"사용자: {q}\n답변: {a}" for q, a in history)
            + "\n\n[이번 요청]\n")
