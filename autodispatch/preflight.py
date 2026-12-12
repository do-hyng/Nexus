"""Provider preflight.

Statuses: PASS, DEGRADED (usable with a stated limitation), BLOCKED (do not
start workers).  Raw command output is never echoed: only version numbers,
model-id matches and whitelisted settings keys are reported.  OAuth tokens and
credential files are never read.  Product plan labels are not used to infer
model entitlement - only the exact id in `agy models` output counts.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from .config import API_ENV_VARS, CLAUDE_EFFORT, CLAUDE_MODEL, Config
from .store import Store
from .util import AutoDispatchError, canonical_json, clip, new_id, now, sha256_text

CLAUDE_REQUIRED_FLAGS = ("--input-format", "--output-format", "--resume", "--session-id", "--permission-prompts",
                         "--restricted", "--effort", "--strict-mcp-config", "--mcp-config", "--tools", "--settings",
                         "--append-system-prompt", "--model", "--allowedTools", "--add-dir")
CLAUDE_OPTIONAL_FLAGS = ("--replay-user-messages",)
# --disable-slash-commands is intentionally not required or passed: in print mode it also disables
# native skill expansion, which Gemini workers may use within their existing permissions.
AGY_REQUIRED_FLAGS = ("--input-format", "--output-format", "--conversation", "--model", "--effort", "--settings",
                      "--mode", "--add-dir")
AUTH_KEYS = ("loggedIn", "logged_in", "authMethod", "auth_method", "apiProvider", "subscriptionType",
             "subscription_type", "status")
_VERSION = re.compile(r"\b(\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.]+)?)\b")


def resolve_exe(exe: list) -> list | None:
    if not exe:
        return None
    first = exe[0]
    if os.path.isabs(first) or os.sep in first or (os.altsep and os.altsep in first):
        return list(exe) if os.path.exists(first) else None
    found = shutil.which(first)
    return [found] + list(exe[1:]) if found else None


def run(argv: list, timeout: float = 30, *, provider: str | None = None) -> tuple[int | None, str, str]:
    try:
        kwargs = {"creationflags": 0x08000000} if os.name == "nt" else {}
        cp = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                            shell=False, env=scrubbed_env(provider), **kwargs)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, "", str(exc)
    return cp.returncode, cp.stdout.decode("utf-8", "replace"), cp.stderr.decode("utf-8", "replace")


def scrubbed_env(provider: str | None = None) -> dict:
    env = dict(os.environ)
    for names in API_ENV_VARS.values():
        for n in names:
            env.pop(n, None)
    if provider == "agy" and os.name == "nt":
        # CREATE_NO_WINDOW applies to our child. Its updater could open a
        # separate console. Scope the opt-out to this agy process tree only.
        env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    return env


def api_env_present(provider: str) -> list[str]:
    return [n for n in API_ENV_VARS.get(provider, []) if os.environ.get(n)]


class Report:
    def __init__(self, provider: str, profile: str | None = None):
        self.provider = provider
        self.profile = profile
        self.checks: list[dict] = []
        self.facts: dict = {}

    def add(self, name: str, status: str, detail: str = "", **facts) -> None:
        self.checks.append({"name": name, "status": status, "detail": detail})
        self.facts.update(facts)

    @property
    def status(self) -> str:
        states = {c["status"] for c in self.checks}
        if "BLOCKED" in states:
            return "BLOCKED"
        if "DEGRADED" in states or "UNKNOWN" in states:
            return "DEGRADED"
        return "PASS"

    def to_dict(self) -> dict:
        return {"provider": self.provider, "profile": self.profile, "status": self.status,
                "checks": self.checks, "facts": self.facts}


def _settings_keys(path: str | None, keys: tuple) -> dict | None:
    if not path:
        return None
    p = Path(os.path.expanduser(path))
    if not p.is_file():
        return {"_file": "absent"}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"_file": "unreadable"}
    return {k: data.get(k) for k in keys if isinstance(data, dict) and k in data}


def check_claude(cfg: Config) -> Report:
    c = cfg.section("claude")
    rep = Report("claude")
    exe = resolve_exe(c["exe"])
    if not exe:
        rep.add("executable", "BLOCKED", f"{c['exe'][0]!r} not found")
        return rep
    rep.add("executable", "PASS", exe[0])
    code, out, _ = run(exe + c["version_args"])
    m = _VERSION.search(out or "")
    rep.add("version", "PASS" if m else "UNKNOWN", m.group(1) if m else "version not parsed",
            claude_version=m.group(1) if m else None)
    code, helptext, _ = run(exe + c["help_args"])
    missing = [f for f in CLAUDE_REQUIRED_FLAGS if f not in (helptext or "")]
    rep.add("help_flags", "BLOCKED" if missing else "PASS",
            ("missing: " + ", ".join(missing)) if missing else "all required flags present")
    opt_missing = [f for f in CLAUDE_OPTIONAL_FLAGS if f not in (helptext or "")]
    if opt_missing:
        rep.add("ack_flag", "DEGRADED", "no --replay-user-messages: delivery acknowledgement unavailable")
    effort_offered = bool(re.search(r"\b" + re.escape(CLAUDE_EFFORT) + r"\b", helptext or ""))
    rep.add("effort_choice", "PASS" if effort_offered else "BLOCKED",
            f"{CLAUDE_EFFORT} listed in --effort choices" if effort_offered else f"{CLAUDE_EFFORT} not offered")
    rep.add("pinned_model", "PASS", f"{CLAUDE_MODEL}/{CLAUDE_EFFORT} fixed; no --fallback-model, no --bare")
    env = api_env_present("claude")
    policy = cfg.get("preflight.api_env_policy", "block")
    if env:
        rep.add("api_environment", "BLOCKED" if policy == "block" else "DEGRADED",
                "API/third-party routing variables set: " + ", ".join(env)
                + ("" if policy == "block" else " (scrubbed from worker environment)"))
    else:
        rep.add("api_environment", "PASS", "no API-key or third-party routing variables")
    code, out, _ = run(exe + c["auth_status_args"])
    rep.add(*_auth_check(code, out))
    auth_meta, _ = _safe_auth_meta(code, out)
    if auth_meta is not None:
        rep.facts["auth_meta"] = auth_meta
    keys = _settings_keys(c.get("user_settings_path"), ("model", "fallbackModel", "switchModelsOnFlag",
                                                        "availableModels"))
    rep.add("user_settings", "PASS", "--restricted ignores user settings; only enabledPlugins is forwarded "
            "for default delegation with Skill enabled, with hooks disabled; model keys are reported only",
            user_settings_keys=keys)
    rep.add("runtime_gates", "PASS", "each turn re-verifies init.model, init.apiKeySource=='none', tool set, "
            "cwd, session id, and every model in result usage")
    return rep


def _safe_auth_meta(code, out) -> tuple[dict | None, str | None]:
    """Parse non-secret auth status metadata from `claude auth status`.

    Fails closed on command/parse failure, logged-out state, or API-key auth.
    Never reads credential files, persists secrets, or infers model access from plan labels.
    """
    if code is None or code != 0:
        return None, f"auth status command failed (exit {code})"
    try:
        data = json.loads(out)
    except ValueError:
        return None, "auth status output is not valid JSON"
    if not isinstance(data, dict):
        return None, "unexpected auth status shape"
    logged = data.get("loggedIn") if "loggedIn" in data else data.get("logged_in")
    method = data.get("authMethod") if "authMethod" in data else data.get("auth_method")
    api_provider = data.get("apiProvider")
    if logged is not True:
        return None, "not logged in"
    method_str = str(method or "").lower()
    if "api" in method_str and "key" in method_str:
        return None, "API-key authentication reported; subscription required"
    meta = {
        "loggedIn": True,
        "authMethod": method if isinstance(method, str) else None,
        "apiProvider": api_provider if isinstance(api_provider, str) else None,
    }
    return meta, None


def _exe_fingerprint(exe: list | None) -> dict | None:
    if not exe:
        return None
    first = exe[0]
    try:
        p = Path(first).resolve()
        st = p.stat()
        binary = {"path": str(p), "size": st.st_size, "mtime_ns": st.st_mtime_ns}
    except OSError:
        binary = {"path": str(first), "size": None, "mtime_ns": None}
    return {"argv": list(exe), "binary": binary}


def _scoped_hash(scope: dict) -> str:
    return sha256_text(canonical_json(scope))[:16]


def qualification_binding(cfg: Config, provider: str, profile: str | None) -> dict:
    """Non-secret binding of effective config, pinned model and resolved executable.

    Scoped to the provider's own section, the selected profile and that provider's
    write policies: an unrelated profile entry or the other provider's policy
    (e.g. the Gemini docs allowlist for Claude) does not stale this binding.
    """
    if provider == "claude":
        c = cfg.section("claude")
        exe = resolve_exe(c["exe"])
        return {
            "provider": "claude",
            "profile": None,
            "model": c["model"],
            "effort": c["effort"],
            "exe_cfg": list(c["exe"]),
            "exe": _exe_fingerprint(exe),
            "config_hash": _scoped_hash({"claude": c, "policy": {"claude": cfg.get("policy.claude")},
                                         "preflight": cfg.get("preflight")}),
        }
    if provider == "agy":
        a = cfg.section("agy")
        prof = cfg.profile(profile)
        exe = resolve_exe(a["exe"])
        return {
            "provider": "agy",
            "profile": prof["name"],
            "model": prof["agy_model"],
            "effort": a["effort"],
            "exe_cfg": list(a["exe"]),
            "exe": _exe_fingerprint(exe),
            "config_hash": _scoped_hash({"agy": a, "profile": prof,
                                         "policy": {"gemini_fix": cfg.get("policy.gemini_fix"),
                                                    "gemini_docs": cfg.get("policy.gemini_docs")},
                                         "preflight": cfg.get("preflight")}),
        }
    return {"provider": provider, "profile": profile, "config_hash": cfg.hash_for("preflight")}


# Facts/checks that describe what was qualified.  Quota/usage counters, row ids,
# timestamps and free-text details are deliberately excluded.
_EVIDENCE_FACTS = ("auth_meta", "claude_version", "agy_version", "agy_model")
_EVIDENCE_SKIP_CHECKS = frozenset({"usage_query"})


def qualification_evidence(row) -> str | None:
    """Opaque digest of the semantic qualification recorded by a preflight row.

    Equal digests mean an equivalent re-preflight (same binding, auth metadata,
    versions and check outcomes), so a live worker can keep its PID/session.
    Returns None when the row is missing or carries no binding (unknown evidence).
    Only the digest is kept on workers; auth fields are never copied out.
    """
    if not row:
        return None
    try:
        report = json.loads(row["report_json"] or "{}")
    except (ValueError, TypeError, KeyError, IndexError):
        return None
    if not isinstance(report, dict) or not isinstance(report.get("binding"), dict):
        return None
    facts = report.get("facts") if isinstance(report.get("facts"), dict) else {}
    checks = {
        str(c.get("name")): c.get("status")
        for c in (report.get("checks") or [])
        if isinstance(c, dict) and c.get("name") not in _EVIDENCE_SKIP_CHECKS
    }
    return sha256_text(canonical_json({
        "provider": row["provider"],
        "profile": row["profile"],
        "binding": report["binding"],
        "facts": {k: facts.get(k) for k in _EVIDENCE_FACTS},
        "checks": checks,
    }))


def verify_live_entitlement(cfg: Config, provider: str, profile: str | None,
                            stored_report: dict | None = None) -> str | None:
    """Non-inference live metadata check at dispatch boundary; fails closed on lookup failure."""
    if provider == "agy":
        a = cfg.section("agy")
        prof = cfg.profile(profile)
        exe = resolve_exe(a["exe"])
        if not exe:
            return f"agy executable {a['exe'][0]!r} not found"
        code, out, _ = run(exe + a["models_args"], timeout=30, provider="agy")
        if code is None or code != 0:
            return (f"`agy models` entitlement lookup failed (exit {code}); "
                    "verify authentication and re-run `nexus preflight --provider agy`")
        model = prof["agy_model"]
        if not model_listed(out, model):
            return (f"exact model {model!r} is no longer listed by `agy models`; "
                    "account/entitlement may have changed (no substitute model is used)")
        return None
    if provider == "claude":
        c = cfg.section("claude")
        exe = resolve_exe(c["exe"])
        if not exe:
            return f"claude executable {c['exe'][0]!r} not found"
        code, out, _ = run(exe + c["auth_status_args"], timeout=30)
        meta, err = _safe_auth_meta(code, out)
        if err:
            return f"claude auth metadata check failed ({err}); re-authenticate and re-run `nexus preflight --provider claude`"
        stored_auth = ((stored_report or {}).get("facts") or {}).get("auth_meta")
        if isinstance(stored_auth, dict) and meta != stored_auth:
            return "claude auth metadata changed since preflight; re-run `nexus preflight --provider claude`"
        return None
    return None


def _auth_check(code, out) -> tuple:
    if code is None:
        return ("auth", "UNKNOWN", "auth status command unavailable; enforced at runtime via init.apiKeySource")
    try:
        data = json.loads(out)
    except ValueError:
        return ("auth", "UNKNOWN", "auth status output is not JSON; enforced at runtime via init.apiKeySource")
    if not isinstance(data, dict):
        return ("auth", "UNKNOWN", "unexpected auth status shape")
    facts = {k: data[k] for k in AUTH_KEYS if k in data and isinstance(data[k], (str, bool, int))}
    logged = facts.get("loggedIn", facts.get("logged_in"))
    method = str(facts.get("authMethod", facts.get("auth_method", ""))).lower()
    if logged is False:
        return ("auth", "BLOCKED", "not logged in", )
    if "api" in method and "key" in method:
        return ("auth", "BLOCKED", "API-key authentication reported; subscription required")
    return ("auth", "PASS" if logged else "UNKNOWN",
            "fields: " + ", ".join(f"{k}={v}" for k, v in facts.items()))


def model_listed(text: str, model_id: str) -> bool:
    return bool(re.search(r"(?<![\w.\-/])" + re.escape(model_id) + r"(?![\w.\-])", text or ""))


def check_agy(cfg: Config, profile_name: str | None) -> Report:
    a = cfg.section("agy")
    prof = cfg.profile(profile_name)
    rep = Report("agy", prof["name"])
    exe = resolve_exe(a["exe"])
    if not exe:
        rep.add("executable", "BLOCKED", f"{a['exe'][0]!r} not found")
        return rep
    rep.add("executable", "PASS", exe[0])
    code, out, err = run(exe + a["version_args"], provider="agy")
    m = _VERSION.search((out or "") + " " + (err or "")) if code == 0 else None
    rep.add("version", "PASS" if m else "UNKNOWN", m.group(1) if m else "no parseable version from --version",
            agy_version=m.group(1) if m else None)
    code, out, err = run(exe + a["help_args"], provider="agy")
    helptext = (out or "") + (err or "")
    missing = [f for f in AGY_REQUIRED_FLAGS if f not in helptext]
    rep.add("help_flags", "BLOCKED" if missing else "PASS",
            ("missing: " + ", ".join(missing)) if missing else "all required flags present")
    rep.add("effort_choice", "PASS" if "xhigh" in helptext else "BLOCKED", "xhigh in --effort choices"
            if "xhigh" in helptext else "xhigh not offered")
    code, out, err = run(exe + a["models_args"], timeout=60, provider="agy")
    model = prof["agy_model"]
    if code is None or code != 0:
        rep.add("model_available", "BLOCKED", f"`agy models` failed (exit {code}); cannot verify {model!r}")
    elif model_listed(out, model):
        rep.add("model_available", "PASS", f"exact model id {model!r} listed", agy_model=model)
    else:
        lines = [clip(l.strip(), 120) for l in (out or "").splitlines() if l.strip()][:40]
        rep.add("model_available", "BLOCKED",
                f"exact model id {model!r} ({prof['label']}) is not listed by `agy models`; "
                "no substitute model is used", listed=lines)
    env = api_env_present("agy")
    if env:
        rep.add("api_environment", "BLOCKED" if cfg.get("preflight.api_env_policy") == "block" else "DEGRADED",
                "API/Vertex variables set: " + ", ".join(env))
    else:
        rep.add("api_environment", "PASS", "no API-key or Vertex routing variables")
    keys = _settings_keys(a.get("user_settings_path"), ("useG1Credits", "modelProvider"))
    if keys and keys.get("useG1Credits") is True:
        rep.add("credits", "DEGRADED", "user settings enable useG1Credits; workers override it with "
                "--settings useG1Credits=false", user_settings_keys=keys)
    else:
        rep.add("credits", "PASS", "workers always pass --settings with useG1Credits=false",
                user_settings_keys=keys)
    code, out, _ = run(exe + a["usage_args"], timeout=60, provider="agy")
    quota = None
    try:
        parsed = json.loads(out) if code == 0 and out.strip().startswith(("{", "[")) else None
    except ValueError:
        parsed = None
    if isinstance(parsed, (dict, list)):
        quota = _numeric_leaves(parsed)
    rep.add("usage_query", "PASS" if quota else "UNKNOWN",
            "agy usage returned JSON" if quota else "agy usage not machine-readable; quota UNKNOWN",
            agy_quota=quota)
    return rep


def _numeric_leaves(obj, prefix="") -> dict:
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and any(s in k.lower() for s in ("token", "email", "key", "secret", "account")):
                if not isinstance(v, (int, float)) or isinstance(v, bool):
                    continue
            out.update(_numeric_leaves(v, f"{prefix}{k}."))
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:50]):
            out.update(_numeric_leaves(v, f"{prefix}{i}."))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out[prefix.rstrip(".")] = obj
    elif isinstance(obj, str) and len(obj) <= 40 and prefix.rstrip(".").split(".")[-1].lower() in (
            "status", "reset", "resets_at", "reset_at", "window", "name", "model"):
        out[prefix.rstrip(".")] = obj
    return out


def check_git() -> Report:
    rep = Report("git")
    exe = shutil.which("git")
    if not exe:
        rep.add("executable", "BLOCKED", "git not found")
        return rep
    code, out, _ = run([exe, "--version"])
    m = _VERSION.search(out or "")
    rep.add("version", "PASS" if m else "UNKNOWN", m.group(1) if m else "unparsed", git_version=m.group(1) if m else None)
    return rep


def run_preflight(store: Store, cfg: Config, providers: list[str], profile: str | None) -> dict:
    reports = []
    for p in providers:
        if p == "claude":
            rep = check_claude(cfg)
        elif p == "agy":
            rep = check_agy(cfg, profile)
        elif p == "git":
            rep = check_git()
        else:
            continue
        d = rep.to_dict()
        if p in ("claude", "agy"):
            d["binding"] = qualification_binding(cfg, p, d["profile"])
            d["binding_hash"] = sha256_text(canonical_json(d["binding"]))
        with store.tx():
            store.insert("preflight_runs", {"run_id": new_id("pf"), "provider": p, "profile": d["profile"],
                                            "status": d["status"], "report_json": canonical_json(d),
                                            "created_at": now()})
            if p == "agy":
                from . import support
                support.ensure_capabilities(store)
                cap = "AVAILABLE" if d["status"] != "BLOCKED" else "UNAVAILABLE"
                store.ex("UPDATE capabilities SET status=?, reason=?, updated_at=?, updated_by='preflight' "
                         "WHERE name='research'", (cap, f"agy preflight {d['status']} (profile {d['profile']})",
                                                    now()))
        reports.append(d)
    overall = "BLOCKED" if any(r["status"] == "BLOCKED" for r in reports) else (
        "DEGRADED" if any(r["status"] == "DEGRADED" for r in reports) else "PASS")
    return {"ok": overall != "BLOCKED", "status": overall, "reports": reports}


def latest(store: Store, provider: str, profile: str | None, max_age_hours: float) -> dict | None:
    if provider == "agy":
        row = store.q1(
            "SELECT * FROM preflight_runs WHERE provider=? AND profile=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (provider, profile),
        )
    else:
        row = store.q1(
            "SELECT * FROM preflight_runs WHERE provider=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (provider,),
        )
    if not row or now() - row["created_at"] > max_age_hours * 3600:
        return None
    return row


def require_ok(store: Store, cfg: Config, provider: str, profile: str | None, *,
               live_check: bool = True) -> str | None:
    """None when workers may start, else the blocking reason."""
    eff_profile = profile
    if provider == "agy":
        try:
            eff_profile = cfg.profile(profile)["name"]
        except AutoDispatchError as exc:
            return f"{exc.code}: {exc.message}"
    row = latest(store, provider, eff_profile, cfg.get("preflight.max_age_hours", 24))
    if row is None:
        return f"no recent preflight for {provider}" + (f" profile {eff_profile}" if eff_profile else "") + \
               "; run `nexus preflight`"
    if row["status"] == "BLOCKED":
        return f"latest {provider} preflight is BLOCKED; see `nexus preflight --show`"
    env = api_env_present(provider)
    if env and cfg.get("preflight.api_env_policy", "block") == "block":
        return "API routing variables appeared after preflight: " + ", ".join(env)
    try:
        report = json.loads(row["report_json"] or "{}")
    except ValueError:
        return f"stored {provider} preflight report is corrupt; re-run `nexus preflight --provider {provider}`"
    if not isinstance(report, dict):
        return f"stored {provider} preflight report is invalid; re-run `nexus preflight --provider {provider}`"
    if provider in ("claude", "agy"):
        stored_binding = report.get("binding")
        try:
            current_binding = qualification_binding(cfg, provider, eff_profile)
        except AutoDispatchError as exc:
            return f"{exc.code}: {exc.message}"
        if not isinstance(stored_binding, dict):
            return (f"stored {provider} preflight lacks effective config/executable binding; "
                    f"re-run `nexus preflight --provider {provider}`")
        if current_binding.get("exe") is None:
            return f"{provider} executable is missing; verify installation and re-run `nexus preflight --provider {provider}`"
        diffs = sorted(k for k in set(stored_binding) | set(current_binding)
                       if stored_binding.get(k) != current_binding.get(k))
        if diffs:
            return (f"preflight for {provider} is stale ({', '.join(diffs)} changed); "
                    f"re-run `nexus preflight --provider {provider}`")
        if live_check:
            live_err = verify_live_entitlement(cfg, provider, eff_profile, report)
            if live_err:
                return live_err
    return None
