"""Antigravity CLI (agy) stream-json adapter.

Evidence (root-provided, agy 1.5.26):
* help: --input-format/--output-format stream-json (no --print), --conversation,
  --model, --effort, --settings (inline JSON or file, never saved), --add-dir.
* stdin envelope: {"event":"user","message":{"content":...}}.
* stream events (key "event", nested under event-named payload with legacy flat fallback):
  init {model, permission_mode, cwd, conversation_id?};
  step_update {conversation_id?, step_type, state, step_index, usage?, tool_name?, tool_info?};
  result {conversation_id?, status, response, num_turns, duration_seconds, usage (session cumulative), error?, finished_reason?}.
* a step_update with step_type "user_input" and state "DONE" after a send is
  the delivery acknowledgement.
* a SUCCESS result can hide a denied tool: actual permission/policy denial
  evidence in step_update turns PASS into PASS_WITH_DENIALS, while ordinary
  tool errors (e.g. missing file) are kept separate from denials.
* no separate effort field is emitted; effort is enforced by argv and the exact
  "-xhigh" model slug, and otherwise reported UNKNOWN.
* --disable-slash-commands is NOT passed: per agy 1.5.26 help it disables both
  slash commands and skill expansion in print mode, which would also hide the
  committed task-local skills.  Native skills only add instructions; tool access
  stays bounded by settings_payload below (command/execute_url/mcp denied,
  read_url denied outside research, explicit read/write roots, secret/git/workflow
  denies, allowNonWorkspaceAccess False, useG1Credits False), which is unchanged.
* native_skill_roots(): existing provider-defined user skill dirs are added for
  read-only prose/research workers as read_file(root/**) plus an exact --add-dir
  (workspace scope), with explicit write_file denies; symlink escapes are skipped.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..util import clip
from .base import LaunchSpec, ParsedEvent, TurnResult, check_forbidden

PROVIDER = "agy"
EXPECTED_PERMISSION_MODE = "request-review"
_SUCCESS = {"SUCCESS"}
_QUOTA = re.compile(r"quota|resource[_ ]?exhausted|rate[ _-]?limit|\b429\b", re.IGNORECASE)
_MISSING = object()
_DENIAL_STATES = frozenset({
    "DENIED", "PERMISSION_DENIED", "ACCESS_DENIED", "POLICY_DENIED",
    "REJECTED", "BLOCKED", "DISALLOWED", "FORBIDDEN",
})
_DENIAL_TYPE_RE = re.compile(
    r"(?:permission|access|policy|tool|approval|sandbox|user)[ _-]*"
    r"(?:denied|rejected|blocked|forbidden|disallowed)"
    r"|^(?:denied|rejected|forbidden|disallowed|unauthorized|eacces|eperm)$",
    re.IGNORECASE,
)
_DENIAL_TEXT_RE = re.compile(
    r"permission[ _-]?denied"
    r"|access(?: is)? denied"
    r"|(?:denied|blocked|rejected|forbidden|disallowed)\s+by\s+"
    r"(?:policy|rule|rules|settings|permission|permissions|sandbox|user|config|configuration|review)"
    r"|\b(?:tool|command|action|request|operation|execution|write|read|mcp|url|"
    r"write_file|read_file|edit_file|run_command|execute_url|read_url)\b"
    r"(?:\([^)\n]{0,120}\)|\s+call|\s+execution|\s+access)?"
    r"\s+(?:was\s+|is\s+)?(?:denied|blocked|rejected|forbidden|disallowed)"
    r"|\b(?:user|policy)\s+(?:denied|rejected|blocked)\b"
    r"|\b(?:operation\s+)?not\s+permitted\b"
    r"|\bnot\s+allowed\s+(?:by|in|for|outside|under)\b"
    r"|\b(?:tool|command|action|request|operation|execution|access|write|read|mcp|url|path|file|directory|"
    r"write_file|read_file|run_command|execute_url|read_url)\b[^\n]{0,40}?\bnot\s+allowed\b"
    r"|\bmatched?\s+deny\s+(?:rule|pattern|list)\b"
    r"|\bdeny\s+(?:rule|pattern|list)\b"
    r"|\bdenylist\b"
    r"|\boutside\s+(?:the\s+)?(?:workspace|allowed)\b"
    r"|\bnon[- ]?workspace(?:\s+access)?\b"
    r"|\b(?:requires?|needs?)\s+(?:user\s+)?(?:approval|review|permission)\b"
    r"|\b(?:eacces|eperm)\b",
    re.IGNORECASE,
)
SECRET_AND_GIT_PATTERNS = (
    ".git/**", "**/.git/**",
    ".env", ".env.*", "**/.env", "**/.env.*",
    "**/*.pem", "**/*.key", "**/id_rsa*", "**/id_ed25519*",
    "credentials.json", "**/credentials.json",
    "secrets.json", "**/secrets.json",
    ".npmrc", "**/.npmrc",
    ".pypirc", "**/.pypirc",
)
WORKFLOW_PATTERNS = (".github/workflows/**",)
# Provider-defined user skill directories (relative to the user home).  Task-local
# .agents/skills already lives under the checkout read root; built-in skills ship
# with agy and need no path.  This list is fixed: no manifest-declared roots.
NATIVE_SKILL_DIRS = (".gemini/config/skills", ".gemini/antigravity-cli/skills", ".gemini/skills")


def _user_home() -> Path:
    return Path.home()


def native_skill_roots(home: Path | None = None) -> list[str]:
    """Existing native skill directories as resolved POSIX paths, for READ-ONLY access.

    A candidate is used only if it is a real directory whose fully resolved path is
    exactly home/<candidate>: any symlink/junction on the way below home (which
    could escape to arbitrary locations) excludes it.  Never broadens to home itself.
    """
    try:
        base = Path(home if home is not None else _user_home()).resolve()
    except (OSError, RuntimeError):
        return []
    roots: list[str] = []
    for rel in NATIVE_SKILL_DIRS:
        cand = base.joinpath(*rel.split("/"))
        try:
            if not cand.is_dir():
                continue
            real = cand.resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if os.path.normcase(str(real)) != os.path.normcase(str(cand)):
            continue  # symlink/junction escape somewhere below home
        posix = real.as_posix()
        if posix not in roots:
            roots.append(posix)
    return roots


def settings_payload(
    read_roots: list[str],
    allow_research_urls: bool = False,
    *,
    write_roots: list[str] | None = None,
    deny_write_roots: list[str] | None = None,
    agent_mode: str = "",
) -> dict:
    """Official agy settings for read-only reviewers/researchers and workspace-scoped fixers."""
    writes = list(write_roots or ())
    allow = [f"read_file({r})" for r in read_roots] + [f"write_file({w})" for w in writes]
    deny: list[str] = []
    if not writes:
        deny.append("write_file(*)")
    deny.extend(["command(*)", "execute_url(*)"])
    if not allow_research_urls:
        deny.append("read_url(*)")
    deny.append("mcp(*)")
    for root in deny_write_roots or ():
        clean = root.rstrip("/\\")
        deny.append(f"write_file({clean})")
        deny.append(f"write_file({clean}/**)")
    for pat in SECRET_AND_GIT_PATTERNS:
        deny.append(f"read_file({pat})")
        deny.append(f"write_file({pat})")
    for pat in WORKFLOW_PATTERNS:
        deny.append(f"write_file({pat})")
    return {
        "useG1Credits": False,
        "modelProvider": "",
        "agentMode": agent_mode,
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "permissions": {"allow": allow, "deny": deny},
    }


def build_argv(spec: LaunchSpec) -> list[str]:
    argv = list(spec.exe) + list(spec.stream_args) + [
        "--model", spec.model,
        "--effort", spec.effort,
    ]
    if spec.settings_path:
        argv += ["--settings", spec.settings_path]
    if spec.mode:
        argv += ["--mode", spec.mode]
    if spec.sandbox:
        argv.append("--sandbox")
    if spec.json_schema_path:
        argv += ["--json-schema", spec.json_schema_path]
    for d in spec.add_dirs:
        argv += ["--add-dir", d]
    if spec.resume_session_id:
        argv += ["--conversation", spec.resume_session_id]
    argv += list(spec.extra_args)
    check_forbidden(argv)
    return argv


def encode_user_message(text: str, msg_uuid: str) -> bytes:
    del msg_uuid  # the agy envelope has no id field
    return (json.dumps({"event": "user", "message": {"content": text}}, ensure_ascii=True) + "\n").encode("utf-8")


def _extract_payload(obj: dict, key: str) -> tuple[dict | None, bool]:
    if key in obj:
        sub = obj[key]
        if isinstance(sub, dict):
            return sub, False
        return None, True
    return obj, False


def _resolve_session_id(
    obj: dict, payload: dict | None
) -> tuple[str | None, tuple[str, str] | None, str | None]:
    outer_raw = obj.get("conversation_id", _MISSING)
    inner_raw = (
        payload.get("conversation_id", _MISSING)
        if isinstance(payload, dict) and payload is not obj
        else _MISSING
    )
    if outer_raw is not _MISSING and outer_raw is not None and not isinstance(outer_raw, str):
        return None, None, f"invalid conversation_id type in envelope: {type(outer_raw).__name__}"
    if inner_raw is not _MISSING and inner_raw is not None and not isinstance(inner_raw, str):
        return None, None, f"invalid conversation_id type in payload: {type(inner_raw).__name__}"
    outer = outer_raw.strip() if isinstance(outer_raw, str) and outer_raw.strip() else None
    inner = inner_raw.strip() if isinstance(inner_raw, str) and inner_raw.strip() else None
    if outer and inner and outer != inner:
        return None, (outer, inner), None
    return outer or inner, None, None


def _extract_error_fields(err: object) -> tuple[str | None, str | None]:
    if err is None or err is False:
        return None, None
    if isinstance(err, str):
        s = err.strip()
        return None, s or None
    if isinstance(err, dict):
        err_type: str | None = None
        for k in ("type", "code", "reason", "kind"):
            v = err.get(k)
            if isinstance(v, str) and v.strip():
                err_type = v.strip()
                break
            if isinstance(v, int) and not isinstance(v, bool):
                err_type = str(v)
                break
        err_msg: str | None = None
        for k in ("message", "error", "detail", "description"):
            v = err.get(k)
            if isinstance(v, str) and v.strip():
                err_msg = v.strip()
                break
            if isinstance(v, dict):
                sub_t, sub_m = _extract_error_fields(v)
                if err_type is None and sub_t:
                    err_type = sub_t
                if sub_m:
                    err_msg = sub_m
                    break
        if err_type is None and err_msg is None and err:
            err_msg = json.dumps(err, ensure_ascii=True, sort_keys=True)
        return err_type, err_msg
    return None, str(err).strip() or None


def _format_error(err_type: str | None, err_msg: str | None) -> str | None:
    if err_type and err_msg:
        if err_msg.startswith(err_type):
            return err_msg
        return f"{err_type}: {err_msg}"
    return err_msg or err_type


def _classify_step_denial(
    payload: dict, info: dict | None
) -> tuple[str | None, str | None, str | None, str | None]:
    info_err_type, info_err_msg = _extract_error_fields(info.get("error")) if info else (None, None)
    pay_err_type, pay_err_msg = _extract_error_fields(payload.get("error"))
    err_type = info_err_type or pay_err_type
    err_msg = info_err_msg or pay_err_msg
    err_summary = _format_error(err_type, err_msg)

    stderr_parts: list[str] = []
    for src in (info, payload):
        if src and isinstance(src.get("stderr"), str) and src["stderr"].strip():
            s = src["stderr"].strip()
            if s not in stderr_parts:
                stderr_parts.append(s)
    stderr_text = "\n".join(stderr_parts) if stderr_parts else None

    evidence: str | None = None
    if (info and info.get("denied") is True) or payload.get("denied") is True:
        evidence = "denied=true"
    elif (info and info.get("permission_denied") is True) or payload.get("permission_denied") is True:
        evidence = "permission_denied=true"

    if evidence is None:
        for src in (info, payload):
            if not src:
                continue
            for key in ("decision", "permission_decision", "status", "state"):
                val = src.get(key)
                if isinstance(val, str):
                    norm = val.strip().upper().replace("-", "_").replace(" ", "_")
                    if norm in _DENIAL_STATES:
                        evidence = f"{key}={val.strip()}"
                        break
            if evidence is not None:
                break

    if evidence is None:
        for t in (info_err_type, pay_err_type):
            if t and _DENIAL_TYPE_RE.search(t):
                evidence = f"error_type={t}"
                break

    if evidence is None:
        for m in (info_err_msg, pay_err_msg):
            if m:
                hit = _DENIAL_TEXT_RE.search(m)
                if hit:
                    evidence = f"error_message:{hit.group(0)}"
                    break

    if evidence is None and stderr_text:
        hit = _DENIAL_TEXT_RE.search(stderr_text)
        if hit:
            evidence = f"stderr:{hit.group(0)}"

    if evidence is not None:
        summary = err_summary or stderr_text or evidence
        return evidence, err_type, summary, None
    non_denial = err_summary
    if non_denial is None and stderr_text and payload.get("state") == "ERROR":
        non_denial = stderr_text
    return None, err_type, None, non_denial


def parse_line(line: str) -> ParsedEvent:
    try:
        obj = json.loads(line)
    except ValueError:
        return ParsedEvent(kind="malformed", malformed=True, error_text=clip(line, 300))
    if not isinstance(obj, dict):
        return ParsedEvent(kind="malformed", malformed=True, error_text=clip(line, 300))

    raw_kind = obj.get("event") if isinstance(obj.get("event"), str) else obj.get("type")
    if not isinstance(raw_kind, str) or not raw_kind.strip():
        err_type, err_msg = _extract_error_fields(obj.get("error") or obj.get("message"))
        err_text = _format_error(err_type, err_msg) or f"missing or invalid event kind: {clip(line, 200)}"
        return ParsedEvent(kind="malformed", raw=obj, malformed=True, error_text=clip(err_text, 300))
    kind = raw_kind.strip()

    if kind == "init":
        payload, bad_payload = _extract_payload(obj, "init")
        if bad_payload or payload is None:
            return ParsedEvent(
                kind=kind, raw=obj, malformed=True, fatal_gate="FAIL_INIT",
                error_text=f"malformed init payload: expected object, got {type(obj.get('init')).__name__}",
            )
        conv, conflict, conv_err = _resolve_session_id(obj, payload)
        model_raw = payload.get("model")
        model = model_raw if isinstance(model_raw, str) and model_raw else None
        ev = ParsedEvent(kind=kind, raw=obj, session_id=conv, model=model, is_init=True)
        info: dict = {}
        for k in ("model", "permission_mode", "cwd"):
            if k in payload:
                info[k] = payload[k]
        if "effort" in payload and payload["effort"] is not None:
            info["effort"] = payload["effort"]
        if conv is not None:
            info["conversation_id"] = conv
        if conflict is not None:
            info["conversation_id_conflict"] = conflict
            ev.fatal_gate = "FAIL_INIT"
            ev.error_text = f"conflicting conversation_id: envelope {conflict[0]!r} != payload {conflict[1]!r}"
        elif conv_err is not None:
            info["conversation_id_error"] = conv_err
            ev.fatal_gate = "FAIL_INIT"
            ev.error_text = conv_err
        ev.init_info = info
        return ev

    if kind == "step_update":
        payload, bad_payload = _extract_payload(obj, "step_update")
        if bad_payload or payload is None:
            return ParsedEvent(
                kind=kind, raw=obj, malformed=True,
                error_text=f"malformed step_update payload: expected object, got {type(obj.get('step_update')).__name__}",
            )
        conv, conflict, conv_err = _resolve_session_id(obj, payload)
        if conflict is not None or conv_err is not None:
            msg = (
                f"conflicting conversation_id: envelope {conflict[0]!r} != payload {conflict[1]!r}"
                if conflict is not None
                else conv_err
            )
            return ParsedEvent(kind=kind, raw=obj, malformed=True, fatal_gate="FAIL_INIT", error_text=msg)

        step_type = payload.get("step_type") if isinstance(payload.get("step_type"), str) else None
        state = payload.get("state") if isinstance(payload.get("state"), str) else None
        model_raw = payload.get("model")
        model = model_raw if isinstance(model_raw, str) and model_raw else None
        ev = ParsedEvent(kind=kind, subtype=step_type, raw=obj, session_id=conv, model=model)

        if step_type == "user_input" and state == "DONE":
            ev.is_ack = True

        raw_info = payload.get("tool_info")
        info = raw_info if isinstance(raw_info, dict) else None
        tool_name_raw = (
            (info.get("name") or info.get("tool_name")) if info else None
        ) or payload.get("tool_name")
        tool_name = tool_name_raw if isinstance(tool_name_raw, str) and tool_name_raw else None

        if info is not None or step_type == "tool" or tool_name:
            ev.activity = f"tool:{tool_name}" if tool_name else "tool"

        denial_evidence, denial_err_type, denial_summary, non_denial_err = _classify_step_denial(payload, info)
        if denial_evidence is not None:
            ev.denial = {
                "tool_name": tool_name,
                "error": clip(denial_summary or denial_evidence, 300),
                "evidence": denial_evidence,
            }
            if denial_err_type:
                ev.denial["error_type"] = denial_err_type
            ev.error_text = clip(denial_summary or denial_evidence, 300)
        elif non_denial_err:
            ev.error_text = clip(non_denial_err, 300)
        return ev

    if kind == "result":
        payload, bad_payload = _extract_payload(obj, "result")
        if bad_payload or payload is None:
            conv, _, conv_err = _resolve_session_id(obj, None)
            raw_res = obj.get("result")
            top_err_type, top_err_msg = _extract_error_fields(obj.get("error"))
            if top_err_type is None and top_err_msg is None:
                top_err_type, top_err_msg = _extract_error_fields(obj.get("message"))
            res_err_type, res_err_msg = _extract_error_fields(raw_res if isinstance(raw_res, str) else None)
            blob = " ".join(
                x for x in (
                    str(obj.get("status") or ""),
                    str(obj.get("finished_reason") or ""),
                    top_err_type or "", top_err_msg or "",
                    res_err_type or "", res_err_msg or "",
                ) if x
            )
            is_quota = bool(_QUOTA.search(blob))
            error_kind = "quota" if is_quota else "result_error"
            detail_msg = _format_error(top_err_type or res_err_type, top_err_msg or res_err_msg)
            err_text = f"malformed result payload: expected object, got {type(raw_res).__name__}"
            if detail_msg:
                err_text = f"{err_text} ({detail_msg})"
            if conv_err:
                err_text = f"{err_text}; {conv_err}"
            ev = ParsedEvent(
                kind=kind, raw=obj, session_id=conv, is_result=True,
                quota_rejected=is_quota, error_text=clip(err_text, 300),
                fatal_gate="FAIL_INIT" if conv_err else None,
            )
            ev.result = TurnResult(
                success=False, detail="MALFORMED_RESULT", is_error=True, text=None,
                error_kind=error_kind, models_seen=[], raw_usage=None,
                meta={"malformed_payload": True},
            )
            return ev

        conv, conflict, conv_err = _resolve_session_id(obj, payload)
        model_raw = payload.get("model")
        model = model_raw if isinstance(model_raw, str) and model_raw else None
        status = payload.get("status") if isinstance(payload.get("status"), str) else None
        text = payload.get("response") if isinstance(payload.get("response"), str) else None
        finished_reason = payload.get("finished_reason") if isinstance(payload.get("finished_reason"), str) else None

        err_type, err_msg = _extract_error_fields(payload.get("error"))
        if err_msg is None and err_type is None:
            err_type, err_msg = _extract_error_fields(payload.get("message"))
        if err_msg is None and err_type is None and payload is not obj:
            err_type, err_msg = _extract_error_fields(obj.get("error"))
            if err_msg is None and err_type is None:
                err_type, err_msg = _extract_error_fields(obj.get("message"))
        err_summary = _format_error(err_type, err_msg)

        has_error = (
            bool(err_summary)
            or payload.get("error_present") is True
            or obj.get("error_present") is True
            or (finished_reason is not None and finished_reason.strip().lower() == "error")
        )
        raw_success = status is not None and status.strip().upper() in _SUCCESS and not has_error
        has_session_problem = conflict is not None or conv_err is not None
        success = raw_success and not has_session_problem

        error_kind = None
        is_quota = False
        if not raw_success:
            blob = " ".join(
                x for x in (
                    status or "",
                    finished_reason or "",
                    err_type or "",
                    err_msg or "",
                    text or "",
                ) if x
            )
            is_quota = bool(_QUOTA.search(blob))
            error_kind = "quota" if is_quota else "result_error"
        elif has_session_problem:
            error_kind = "result_error"

        meta = {
            k: payload[k]
            for k in ("num_turns", "duration_seconds", "finished_reason")
            if k in payload
        }
        if err_summary:
            meta["error"] = clip(err_summary, 300)

        if conflict is not None:
            conflict_msg = f"conflicting conversation_id: envelope {conflict[0]!r} != payload {conflict[1]!r}"
            meta["session_id_conflict"] = list(conflict)
            ev_error_text = f"{conflict_msg}; {err_summary}" if err_summary else conflict_msg
            detail = "SESSION_CONFLICT" if raw_success else (status or "SESSION_CONFLICT")
        elif conv_err is not None:
            meta["session_id_error"] = conv_err
            ev_error_text = f"{conv_err}; {err_summary}" if err_summary else conv_err
            detail = "SESSION_CONFLICT" if raw_success else (status or "SESSION_CONFLICT")
        else:
            ev_error_text = err_summary if not success else None
            detail = status

        raw_usage = (
            payload.get("usage")
            if (not has_session_problem and isinstance(payload.get("usage"), dict))
            else None
        )
        ev = ParsedEvent(
            kind=kind, raw=obj, session_id=conv, model=model, is_result=True,
            quota_rejected=is_quota,
            error_text=clip(ev_error_text, 300) if ev_error_text else None,
            fatal_gate="FAIL_INIT" if has_session_problem else None,
        )
        ev.result = TurnResult(
            success=success,
            detail=detail,
            is_error=not success,
            text=None if has_session_problem else text,
            error_kind=error_kind,
            models_seen=[model] if model else [],
            raw_usage=raw_usage,
            meta=meta,
        )
        return ev

    if kind == "error":
        raw_err = obj.get("error")
        payload = raw_err if isinstance(raw_err, dict) else None
        conv, conflict, conv_err = _resolve_session_id(obj, payload)
        err_type, err_msg = _extract_error_fields(raw_err if raw_err is not None else obj.get("message"))
        if err_msg is None and err_type is None and "message" in obj:
            err_type, err_msg = _extract_error_fields(obj.get("message"))
        err_summary = _format_error(err_type, err_msg) or ""
        is_quota = bool(err_summary and _QUOTA.search(err_summary))
        if conflict is not None or conv_err is not None:
            msg = (
                f"conflicting conversation_id: envelope {conflict[0]!r} != payload {conflict[1]!r}"
                if conflict is not None
                else conv_err
            )
            full_err = f"{msg}; {err_summary}" if err_summary else msg
            return ParsedEvent(
                kind=kind, raw=obj, malformed=True, quota_rejected=is_quota,
                fatal_gate="FAIL_INIT", error_text=clip(full_err, 300),
            )
        return ParsedEvent(
            kind=kind, raw=obj, session_id=conv, quota_rejected=is_quota,
            error_text=clip(err_summary, 300),
        )

    nested = obj.get(kind)
    payload = nested if isinstance(nested, dict) else None
    conv, conflict, conv_err = _resolve_session_id(obj, payload)
    if conflict is not None or conv_err is not None:
        msg = (
            f"conflicting conversation_id: envelope {conflict[0]!r} != payload {conflict[1]!r}"
            if conflict is not None
            else conv_err
        )
        return ParsedEvent(kind=kind, raw=obj, malformed=True, fatal_gate="FAIL_INIT", error_text=msg)
    model_raw = (payload.get("model") if payload else None) or obj.get("model")
    model = model_raw if isinstance(model_raw, str) and model_raw else None
    return ParsedEvent(kind=kind, raw=obj, session_id=conv, model=model)


def check_init(info: dict, spec: LaunchSpec, expected_session: str | None, session_seen: str | None) -> list[str]:
    problems: list[str] = []
    model = info.get("model")
    if model is None:
        problems.append("UNVERIFIED_MODEL: init carried no model")
    elif model != spec.model:
        problems.append(f"MODEL_MISMATCH: agy model {model!r} != pinned {spec.model!r}")
    pm = info.get("permission_mode")
    if pm is not None and pm != EXPECTED_PERMISSION_MODE:
        problems.append(f"PERMISSION_MODE: {pm!r} != {EXPECTED_PERMISSION_MODE!r}")
    if "effort" not in info or info["effort"] is None:
        problems.append("UNVERIFIED_EFFORT: agy emits no effort field; enforced via --effort and model slug")
    elif info["effort"] != spec.effort:
        problems.append(f"EFFORT_MISMATCH: {info['effort']!r} != {spec.effort!r}")
    conflict = info.get("conversation_id_conflict")
    if conflict:
        if isinstance(conflict, (tuple, list)) and len(conflict) == 2:
            problems.append(f"SESSION_MISMATCH: conflicting conversation_id {conflict[0]!r} != {conflict[1]!r}")
        else:
            problems.append(f"SESSION_MISMATCH: conflicting conversation_id {conflict!r}")
    elif info.get("conversation_id_error"):
        problems.append(f"SESSION_MISMATCH: {info['conversation_id_error']}")
    else:
        info_conv = info.get("conversation_id")
        if session_seen and isinstance(info_conv, str) and info_conv and info_conv != session_seen:
            problems.append(f"SESSION_MISMATCH: conflicting conversation_id {session_seen!r} != {info_conv!r}")
        effective_session = session_seen if session_seen is not None else (
            info_conv if isinstance(info_conv, str) and info_conv else None
        )
        if expected_session and effective_session and effective_session != expected_session:
            problems.append(f"SESSION_MISMATCH: {effective_session!r} != {expected_session!r}")
    return problems


def is_fatal_init_problem(problem: str) -> bool:
    return not problem.startswith("UNVERIFIED_EFFORT")
