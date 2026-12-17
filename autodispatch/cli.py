"""Nexus operational CLI.  Every command prints one JSON document.

Exit codes: 0 ok, 1 refused/failed (JSON has "error"), 2 usage error.
Codex is the orchestrator: these commands only execute what they are told.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import PROTOCOL, __version__, cache, gitops, preflight, support, tasks, views
from .config import Config, parse_dotted_value, resolve_state_root, write_user_config
from .controller import Controller, controller_status, ensure_controller, start_background
from .policy import LIMITS_NOTE
from .procutil import process_identity
from .store import open_store
from .util import AutoDispatchError, read_text_file, sha256_text

REPO_ROOT = Path(__file__).resolve().parent.parent


def emit(obj, *, compact=False) -> None:
    # Drop only JSON formatting whitespace when a host captures the receipt.
    short = compact and not sys.stdout.isatty()
    style = {"separators": (",", ":")} if short else {"indent": 2}
    try:
        sys.stdout.write(json.dumps(obj, ensure_ascii=False, default=str, **style) + "\n")
    except UnicodeEncodeError:
        sys.stdout.write(json.dumps(obj, ensure_ascii=True, default=str, **style) + "\n")
    sys.stdout.flush()


def _ctx(args, *, touch_owner: bool = True) -> tasks.Ctx:
    root = resolve_state_root(args.state_root)
    root.mkdir(parents=True, exist_ok=True)
    cfg = Config.load(root)
    ctx = tasks.Ctx(root, cfg, open_store(root))
    if touch_owner:
        owner_pid = getattr(args, "owner_pid", None)
        if owner_pid is not None:
            ident = process_identity(owner_pid)
            if ident is None:
                raise AutoDispatchError("INVALID_OWNER_PID", f"owner pid {owner_pid} is not running",
                                        owner_pid=owner_pid)
            ctx.store.touch_owner(pid=owner_pid, identity=ident)
        else:
            ctx.store.touch_owner()
    return ctx


def _read_message(args) -> str:
    if getattr(args, "message_file", None):
        return read_text_file(args.message_file)
    if getattr(args, "message", None):
        return args.message
    raise AutoDispatchError("MESSAGE_REQUIRED", "give --message-file (preferred) or --message")


def _autostart(ctx: tasks.Ctx, args) -> dict | None:
    if getattr(args, "no_autostart", False):
        return None
    return ensure_controller(ctx.state_root, ctx.cfg, ctx.store)


def _delegate_message(args) -> str:
    """Reject broken input before starting a session. Preserve line endings and whitespace."""
    try:
        if args.message_file == "-":
            stream = getattr(sys.stdin, "buffer", None)
            if stream is None or stream.isatty():
                raise AutoDispatchError("MESSAGE_REQUIRED", "pipe UTF-8 text or provide a message file")
            limit = 4 * 1024 * 1024
            raw = stream.read(limit + 1)
            if len(raw) > limit:
                raise AutoDispatchError("INPUT_TOO_LARGE", f"piped message exceeds {limit} bytes")
            message = raw.decode("utf-8-sig")
        else:
            message = _read_message(args)
    except UnicodeDecodeError as exc:
        raise AutoDispatchError("MESSAGE_ENCODING", "use UTF-8 text or a file with a supported BOM") from exc
    except OSError as exc:
        raise AutoDispatchError("MESSAGE_FILE_UNREADABLE", "check the message path and read permissions") from exc
    if not message.strip() or "\x00" in message:
        raise AutoDispatchError("MESSAGE_REQUIRED", "expected a nonempty text message")
    return message


def cmd_delegate(args):
    from . import thin
    if getattr(args, "review_only", False):
        if (args.kind != "record" or not args.session or args.project or args.from_git_diff or args.diff_paths
                or args.diff_excludes or args.diff_stat_only or args.diff_summary or args.context_ranges
                or args.context_only or args.structured or args.include_response or args.owner_pid is not None):
            raise AutoDispatchError("BAD_CONTEXT_KIND", "use delegate record --review-only --session ID "
                                    "with optional --context-file LOG arguments")
        ctx = _ctx(args, touch_owner=False)
        try:
            return thin.preview_review(ctx, args.session, args.context_files)
        finally:
            ctx.store.close()
    message = _delegate_message(args)
    # A thin invocation owns only its own waiter. It must not replace or refresh the
    # global audited-workflow owner (which may belong to another visible session).
    ctx = _ctx(args, touch_owner=False)
    try:
        parent = thin._parent()
        if args.owner_pid is not None:
            ident = process_identity(args.owner_pid)
            if ident is None:
                raise AutoDispatchError("INVALID_OWNER_PID", f"owner pid {args.owner_pid} is not running")
            parent = (args.owner_pid, ident)
        result = thin.delegate(ctx, args.kind, message, project=args.project,
                             session=args.session, progress=sys.stderr, parent=parent,
                             include_response=args.include_response, context_files=args.context_files,
                             context_ranges=args.context_ranges,
                             context_only=args.context_only, from_git_diff=args.from_git_diff,
                             structured=args.structured, diff_paths=args.diff_paths,
                             diff_excludes=args.diff_excludes, diff_stat_only=args.diff_stat_only,
                             diff_summary=args.diff_summary)
        return thin.brief_receipt(result) if args.brief else result
    finally:
        ctx.store.close()


def cmd_apply_record(args):
    from . import record_apply
    ctx = _ctx(args, touch_owner=False)
    try:
        return record_apply.apply_record(ctx, args.turn, apply=args.apply)
    finally:
        ctx.store.close()


# ----------------------------------------------------------------- handlers
def cmd_bootstrap(args):
    ctx = _ctx(args)
    support.ensure_capabilities(ctx.store)
    for d in ("logs", "tasks", "worktrees", "checkouts", "workers", "cache", "benchmarks"):
        (ctx.state_root / d).mkdir(parents=True, exist_ok=True)
    cfg_path = ctx.state_root / "config.json"
    if not cfg_path.exists():
        write_user_config(ctx.state_root, {"version": 1})
    return {"ok": True, "version": __version__, "protocol": PROTOCOL, "state_root": str(ctx.state_root),
            "config": str(cfg_path), "database": str(ctx.store.path),
            "next": ["nexus preflight --provider git",
                     "nexus preflight --provider claude   (before Claude code turns)",
                     "nexus preflight --provider agy      (before Gemini prose/research/image turns)",
                     "nexus activate --project <path>"]}


def cmd_config(args):
    if args.action == "show":
        ctx = _ctx(args)
        return {"ok": True, "state_root": str(ctx.state_root), "config": ctx.cfg.data}
    # Validate the merged candidate before writing. Loading the old configuration
    # first would prevent correcting a previously accepted zero limit.
    merged = write_user_config(resolve_state_root(args.state_root), parse_dotted_value(args.key, args.value))
    return {"ok": True, "written": merged}


def cmd_profile(args):
    ctx = _ctx(args)
    return {"ok": True, "default": ctx.cfg.get("default_profile"), "profiles": ctx.cfg.get("profiles"),
            "note": "hydrogen-test is used only when named explicitly; it never replaces an unavailable default"}


def cmd_preflight(args):
    ctx = _ctx(args)
    if args.show:
        rows = ctx.store.q("SELECT provider, profile, status, report_json, created_at FROM preflight_runs "
                           "WHERE run_id IN (SELECT run_id FROM preflight_runs p WHERE created_at = "
                           "(SELECT MAX(created_at) FROM preflight_runs q WHERE q.provider=p.provider AND "
                           "COALESCE(q.profile,'')=COALESCE(p.profile,'')))")
        return {"ok": True, "latest": [json.loads(r["report_json"]) for r in rows]}
    providers = ["git", "claude", "agy"] if args.provider == "all" else [args.provider]
    return preflight.run_preflight(ctx.store, ctx.cfg, providers, args.profile)


def cmd_doctor(args):
    ctx = _ctx(args)
    integrity = ctx.store.q1("PRAGMA quick_check")
    workers = ctx.store.q("SELECT worker_id, pid, proc_identity, state FROM workers WHERE state!='DEAD'")
    from .procutil import same_process_alive
    stale = [w["worker_id"] for w in workers if not same_process_alive(w["pid"], w["proc_identity"])]
    unknown = ctx.store.q("SELECT turn_id, task_id FROM turns WHERE status='OUTCOME_UNKNOWN' AND reconciled_as IS NULL")
    writable = os.access(ctx.state_root, os.W_OK)
    return {"ok": integrity and list(integrity.values())[0] == "ok" and writable,
            "state_root": str(ctx.state_root), "writable": writable, "db_quick_check": integrity,
            "controller": controller_status(ctx.store), "workers_recorded_alive_but_gone": stale,
            "unreconciled_unknown_turns": unknown, "capabilities": support.capabilities(ctx.store),
            "isolation": LIMITS_NOTE, "python": sys.version.split()[0]}


def cmd_controller(args):
    ctx = _ctx(args, touch_owner=args.action not in ("run", "stop"))
    if args.action == "status":
        return {"ok": True, **controller_status(ctx.store)}
    if args.action == "start":
        return {"ok": True, **start_background(ctx.state_root, ctx.store)}
    if args.action == "run":
        Controller(ctx.state_root, ctx.cfg).run(force=args.force)
        return {"ok": True, "stopped": True}
    if args.action == "stop":
        st = controller_status(ctx.store)
        if not st["running"]:
            return {"ok": True, "running": False}
        inflight = ctx.store.q("SELECT turn_id FROM turns WHERE status IN ('QUEUED','SENT')")
        if inflight and not args.force:
            raise AutoDispatchError("TURNS_IN_FLIGHT", "turns are in flight; wait, cancel the task, or pass --force "
                                    "(in-flight turns are then stopped and recorded CANCELED)",
                                    turns=[t["turn_id"] for t in inflight])
        with ctx.store.tx():
            tasks.queue_command(ctx.store, "controller_stop", None, {"force": bool(args.force)})
        deadline = time.time() + 30
        while time.time() < deadline and controller_status(ctx.store)["running"]:
            time.sleep(0.25)
        return {"ok": True, **controller_status(ctx.store)}
    raise AutoDispatchError("BAD_ACTION", args.action)


def cmd_activate(args):
    return tasks.activate(_ctx(args), args.project, args.profile)


def cmd_deactivate(args):
    return tasks.deactivate(_ctx(args), args.project)


def cmd_task(args):
    ctx = _ctx(args)
    if args.action == "create":
        if args.request_file:
            text = read_text_file(args.request_file)
        elif args.request_stdin:
            text = sys.stdin.buffer.read().decode("utf-8")
        else:
            raise AutoDispatchError("REQUEST_REQUIRED", "give --request-file or --request-stdin")
        return tasks.create_task(ctx, args.project, text, args.title, args.profile, args.dirty_policy,
                                 args.idempotency_key)
    if args.action == "show":
        return tasks.task_view(ctx, args.task)
    rows = ctx.store.q("SELECT task_id, title, status, profile, latest_snapshot_sha, rounds_used FROM tasks "
                       "ORDER BY created_at DESC LIMIT 100")
    return {"ok": True, "tasks": rows}


def _submit(args, role: str, kind: str, sha=None, support_id=None):
    ctx = _ctx(args)
    out = tasks.submit_turn(ctx, args.task, role, kind, _read_message(args), sha=sha, support_id=support_id,
                            attachments=getattr(args, "attach", None), idempotency_key=args.idempotency_key)
    out["controller"] = _autostart(ctx, args)
    return out


def cmd_claude(args):
    if args.kind == "fix":
        if not args.sha:
            raise AutoDispatchError("SHA_REQUIRED", "claude fix needs --sha of the latest snapshot")
        return _submit(args, "claude", "fix", sha=args.sha)
    if args.sha:
        raise AutoDispatchError("BAD_ARGUMENT", "--sha applies only to `claude fix`")
    return _submit(args, "claude", args.kind)


def cmd_gemini(args):
    if args.kind in ("review", "fix"):
        raise tasks.retired_route_error("gemini" if args.kind == "review" else "gemini-fix", args.kind)
    if args.kind == "export-docs":
        if not args.task:
            raise AutoDispatchError("TASK_REQUIRED", "gemini export-docs needs --task ID")
        return tasks.docs_apply(_ctx(args), args.task, args.turn)
    if args.kind in ("research", "image"):
        if not args.support:
            raise AutoDispatchError("SUPPORT_ID_REQUIRED", f"gemini {args.kind} needs --support ID")
        ctx = _ctx(args)
        route = tasks.route_research if args.kind == "research" else tasks.route_image
        out = route(
            ctx, args.support, _read_message(args), task_id=args.task,
            attachments=getattr(args, "attach", None), idempotency_key=args.idempotency_key,
        )
        out["controller"] = _autostart(ctx, args)
        return out
    if not args.task:
        raise AutoDispatchError("TASK_REQUIRED", f"gemini {args.kind} needs --task ID")
    return _submit(args, "gemini", args.kind, sha=getattr(args, "sha", None))


def cmd_review(args):
    if args.action == "prepare":
        return tasks.review_prepare(_ctx(args), args.task, args.sha)
    if not args.result_file:
        raise AutoDispatchError("RESULT_FILE_REQUIRED", "review record needs --result-file <json>")
    try:  # read and parse before any state is opened or touched
        payload = json.loads(read_text_file(args.result_file))
    except OSError as exc:
        raise AutoDispatchError("RESULT_FILE_MISSING", f"cannot read {args.result_file}: {exc}")
    except ValueError as exc:
        raise AutoDispatchError("INVALID_REVIEW", f"review result is not valid JSON: {exc}")
    return tasks.review_record(_ctx(args), args.task, args.sha, payload)


def cmd_wait(args):
    return views.wait(_ctx(args), args.task, args.since, args.timeout)


def cmd_result(args):
    return views.turn_result(_ctx(args), args.turn, args.max_chars)


def cmd_status(args):
    return views.status(_ctx(args), args.task)


def cmd_snapshot(args):
    return tasks.snapshot(_ctx(args), args.task, args.accept_unattributed)


def cmd_verify(args):
    ctx = _ctx(args)
    if args.action == "prepare":
        return tasks.verify_prepare(ctx, args.task, args.sha)
    if args.action == "run":
        argv = list(args.command or [])
        if argv and argv[0] == "--":
            argv = argv[1:]
        return tasks.verify_run(ctx, args.task, args.sha, argv, args.timeout)
    if args.passed == args.failed:
        raise AutoDispatchError("RESULT_REQUIRED", "give exactly one of --passed / --failed")
    return tasks.verify_record(ctx, args.task, args.sha, passed=args.passed, runner="codex",
                               command=[args.command_text] if args.command_text else None,
                               exit_code=args.exit_code, log_path=args.log_file, note=args.note)


def cmd_decide(args):
    return tasks.decide(_ctx(args), args.task, args.decision, args.reason, args.sha, args.review_id)


def cmd_integrate(args):
    return tasks.integrate(_ctx(args), args.task, args.sha, args.apply)


def cmd_pause(args):
    return tasks.pause(_ctx(args), args.task, args.reason)


def cmd_resume(args):
    return tasks.resume(_ctx(args), args.task)


def cmd_cancel(args):
    ctx = _ctx(args)
    out = tasks.cancel(ctx, args.task, args.reason)
    st = controller_status(ctx.store)
    out["controller"] = st
    if st["running"]:
        deadline = time.time() + 20
        while time.time() < deadline:
            row = ctx.store.q1("SELECT status FROM commands WHERE cmd_id=?", (out["command"],))
            if row and row["status"] != "PENDING":
                out["command_status"] = row["status"]
                break
            time.sleep(0.2)
    return out


def cmd_manual(args):
    return tasks.manual(_ctx(args), args.task, args.reason)


def cmd_support(args):
    ctx = _ctx(args)
    a = args.action
    if a == "list":
        return {"ok": True, "requests": support.list_requests(ctx.store, args.task, args.open)}
    if a == "show":
        return {"ok": True, **support.get(ctx.store, args.id)}
    if a == "claim":
        return {"ok": True, **support.claim(ctx.store, args.id, "codex-main")}
    if a == "block":
        return {"ok": True, **support.block(ctx.store, args.id, args.reason)}
    if a == "cancel":
        return {"ok": True, **support.cancel(ctx.store, args.id, args.reason)}
    if a == "request":
        payload = json.loads(read_text_file(args.payload_file))
        return {"ok": True, **support.request(ctx.store, args.task, None, "codex", payload)}
    result = json.loads(read_text_file(args.result_file)) if args.result_file else {}
    return {"ok": True, **support.fulfill(ctx.store, args.id, result, args.path or [], "codex-main")}


def cmd_capability(args):
    ctx = _ctx(args)
    if args.action == "list":
        return {"ok": True, "capabilities": support.capabilities(ctx.store)}
    return {"ok": True, **support.set_capability(ctx.store, args.name, args.status, args.reason, "codex",
                                                 args.evidence)}


def cmd_usage(args):
    ctx = _ctx(args)
    if args.refresh_agy:
        a = ctx.cfg.section("agy")
        exe = preflight.resolve_exe(a["exe"])
        if not exe:
            raise AutoDispatchError("EXE_MISSING", "agy not found")
        code, out, _ = preflight.run(exe + a["usage_args"], timeout=60, provider="agy")
        try:
            parsed = json.loads(out) if code == 0 else None
        except ValueError:
            parsed = None
        leaves = preflight._numeric_leaves(parsed) if isinstance(parsed, (dict, list)) else None
        from .util import canonical_json, new_id, now
        with ctx.store.tx():
            ctx.store.insert("quota_snapshots", {
                "provider": "agy", "source": "agy_usage", "window": None,
                "status": "observed" if leaves else "UNKNOWN", "utilization": None, "resets_at": None,
                "raw_json": canonical_json(leaves), "source_key": new_id("q"), "observed_at": now()})
        return {"ok": True, "agy_usage": leaves, "status": "observed" if leaves else "UNKNOWN"}
    return views.usage_report(ctx, args.task)


def cmd_recover(args):
    return tasks.recover_view(_ctx(args), args.task)


def cmd_reconcile(args):
    return tasks.reconcile(_ctx(args), args.turn, args.as_, args.note)


def cmd_cache(args):
    ctx = _ctx(args)
    if args.action == "prune":
        n = cache.prune(ctx.store, float(ctx.cfg.get("cache.retention_days", 14)), args.project_id)
        return {"ok": True, "removed": n}
    tree = gitops.repo_root(args.tree)
    proj = tasks.project_id_for(args.project or tree)
    base = args.base or gitops.head_sha(tree)
    tool_scope = f"{args.role}:{args.model or ''}:xhigh:{PROTOCOL}"
    keyinfo = cache.compute_key(ctx.store, proj, tree, base, args.type, args.scope, tool_scope,
                                ctx.cfg.hash_for("policy", "profiles"), args.paths or [],
                                ctx.cfg.get("cache.global_invalidators", []), args.allow_dirty)
    if args.action == "get":
        hit = cache.lookup(ctx.store, keyinfo["key"])
        return {"ok": True, "hit": bool(hit), "key": keyinfo["key"], "dirty_sources": keyinfo["dirty"],
                "content": hit["content"] if hit else None}
    if args.from_turn:
        rec = views.turn_result(ctx, args.from_turn, max_chars=10 ** 9)
        if rec["status"] != "COMPLETED" or "text" not in rec:
            raise AutoDispatchError("BAD_TURN", "cache put needs a COMPLETED turn with result text")
        content = rec["text"]
    else:
        content = read_text_file(args.content_file)
    return {"ok": True, **cache.put(ctx.store, ctx.state_root, proj, base, args.type, args.scope, tool_scope,
                                    ctx.cfg.hash_for("policy", "profiles"), keyinfo, content)}


def cmd_logs(args):
    ctx = _ctx(args, touch_owner=False)
    out = {"ok": True}
    if args.task:
        out["notices"] = ctx.store.notices_after(args.task, 0)[-args.tail:]
        ws = ctx.store.q("SELECT worker_id FROM workers WHERE task_id=?", (args.task,))
        out["events"] = ctx.store.q(
            "SELECT worker_id, turn_id, kind, subtype, summary, received_at FROM events WHERE worker_id IN (%s) "
            "ORDER BY event_pk DESC LIMIT ?" % ",".join("?" * len(ws)) if ws else "SELECT 1 WHERE 0",
            tuple(w["worker_id"] for w in ws) + ((args.tail,) if ws else ()))
    log = ctx.state_root / "logs" / "controller.log"
    if log.exists():
        out["controller_log_tail"] = log.read_text(encoding="utf-8", errors="replace").splitlines()[-args.tail:]
    if args.follow:
        cursor = ctx.store.max_notice()
        emit(out)
        try:
            while True:
                for n in ctx.store.notices_after(args.task, cursor):
                    cursor = n["notice_id"]
                    emit({"notice": n})
                time.sleep(1.0)
        except KeyboardInterrupt:
            return None
    return out


def cmd_benchmark(args):
    from . import benchmark
    ctx = _ctx(args)
    return benchmark.run_cli(ctx, args)


def _default_skill_dir() -> Path:
    for cand in (
        REPO_ROOT / "skill",
        REPO_ROOT,
        REPO_ROOT.parent,
        REPO_ROOT.parent.parent,
    ):
        if (cand / "SKILL.md").is_file():
            return cand
    if (REPO_ROOT / "skill").is_dir():
        return REPO_ROOT / "skill"
    return REPO_ROOT / "skill"


def _find_ps_script(name: str) -> Path:
    for cand in (REPO_ROOT / name, REPO_ROOT.parent / name, REPO_ROOT / "scripts" / name):
        if cand.is_file():
            return cand
    return REPO_ROOT / name


def _find_powershell() -> str:
    if os.name == "nt":
        return shutil.which("powershell.exe") or shutil.which("pwsh") or "powershell.exe"
    return shutil.which("pwsh") or "pwsh"


def cmd_skill(args):
    from . import skillcheck
    return skillcheck.validate(Path(args.skill_dir) if args.skill_dir else _default_skill_dir())


def cmd_install(args):
    script = _find_ps_script("install.ps1" if args.action == "install" else "uninstall.ps1")
    argv = [_find_powershell(), "-NoProfile"]
    if os.name == "nt":
        argv += ["-ExecutionPolicy", "Bypass"]
    argv += ["-File", str(script)]
    if args.skills_root:
        argv += ["-SkillsRoot", args.skills_root]
    if args.launcher_dir:
        argv += ["-LauncherDir", args.launcher_dir]
    if args.state_root_target:
        argv += ["-StateRoot", args.state_root_target]
    if args.dry_run:
        argv.append("-DryRun")
    else:
        argv.append("-Apply")
    if not args.execute:
        return {"ok": True, "executed": False, "command": argv,
                "note": "re-run with --execute to perform it; the script backs up before changing anything"}
    if not script.is_file():
        raise AutoDispatchError("INSTALL_SCRIPT_MISSING", f"installer script not found: {script}",
                                script=str(script))
    env = os.environ.copy()
    env.setdefault("NEXUS_INSTALL_PYTHON", sys.executable)
    cp = subprocess.run(argv, capture_output=True, env=env)
    stdout = cp.stdout.decode("utf-8", "replace")
    stderr = cp.stderr.decode("utf-8", "replace")
    parsed = None
    try:
        obj = json.loads(stdout)
        if isinstance(obj, dict):
            parsed = obj
    except ValueError:
        pass
    ok = cp.returncode == 0 and (parsed.get("ok", True) is not False if parsed is not None else True)
    out = {"ok": ok, "executed": True, "exit_code": cp.returncode,
           "stdout": stdout[-6000:], "stderr": stderr[-3000:]}
    if parsed is not None:
        out["result"] = parsed
    return out


def cmd_mcp_serve(args):
    from .mcp_server import main as mcp_main
    root = resolve_state_root(args.state_root)
    mcp_main(str(root), args.task, args.role)
    return None


# ------------------------------------------------------------------- parser
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nexus", description="Codex-orchestrated hidden Claude/Gemini workers")
    p.add_argument("--state-root", default=None, help="state directory (default: %%NEXUS_HOME%% or "
                   "%%LOCALAPPDATA%%\\nexus)")
    p.add_argument("--owner-pid", type=int, default=None,
                   help="optional owner PID for liveness verification alongside CLI heartbeat")
    p.add_argument("--version", action="version", version=f"nexus {__version__} ({PROTOCOL})")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    sp = add("delegate", cmd_delegate, "delegate code to Claude or record/research to Neon; wait automatically")
    sp.add_argument("kind", choices=["code", "record", "research"])
    sp.add_argument("--project", help="existing Git workspace for a new session")
    sp.add_argument("--session", help="continue the same delegation conversation")
    request = sp.add_mutually_exclusive_group(required=True)
    request.add_argument("--message-file", help="request file, or - for piped UTF-8 text")
    request.add_argument("--review-only", action="store_true",
                         help="local record gap preview for --session and optional logs, no provider call")
    size = sp.add_mutually_exclusive_group()
    size.add_argument("--brief", action="store_true", help="omit repeated paths and empty fields on clean success")
    size.add_argument("--include-response", action="store_true", help="include a bounded model-response preview in the completion receipt")
    sp.add_argument("--context-file", action="append", dest="context_files", default=[],
                    help="attach an explicit UTF-8 evidence file to delegate record/research (repeatable)")
    sp.add_argument("--context-range", action="append", dest="context_ranges", default=[], metavar="FILE:START-END",
                    help="attach selected project lines for record --context-only (1-based, inclusive, repeatable)")
    sp.add_argument("--from-git-diff", action="store_true",
                    help="attach a frozen git diff and untracked text-file snapshot to delegate record/research")
    sp.add_argument("--diff-path", action="append", dest="diff_paths", default=[],
                    help="include full diff/body only for matching relative path/glob with --from-git-diff (repeatable)")
    sp.add_argument("--diff-exclude", action="append", dest="diff_excludes", default=[],
                    help="omit full diff/body for matching relative path/glob with --from-git-diff while keeping status/stat (repeatable)")
    sp.add_argument("--diff-summary", action="store_true",
                    help="retain automatic record selection within path filters, keeping exact files and requested details")
    sp.add_argument("--diff-stat-only", action="store_true",
                    help="with --from-git-diff, attach status, diff --stat and file sizes without full diff hunks or file bodies")
    sp.add_argument("--context-only", action="store_true",
                    help="read only the isolated workspace and frozen evidence from files, ranges or Git")
    sp.add_argument("--structured", action="store_true",
                    help="enforce record_proposal JSON schema via agy --json-schema (delegate record only)")

    sp = add("apply-record", cmd_apply_record,
             "validate (and with --apply write) a reviewed Neon record proposal")
    sp.add_argument("--turn", required=True, help="completed delegate record turn id")
    sp.add_argument("--apply", action="store_true", help="write validated prose changes to the workspace")

    add("bootstrap", cmd_bootstrap, "initialise the state root")
    sp = add("config", cmd_config, "show or set configuration")
    sp.add_argument("action", choices=["show", "set"])
    sp.add_argument("key", nargs="?")
    sp.add_argument("value", nargs="?")
    add("profile", cmd_profile, "list model profiles")
    sp = add("preflight", cmd_preflight, "verify providers (no model calls)")
    sp.add_argument("--provider", choices=["all", "claude", "agy", "git"], default="all")
    sp.add_argument("--profile", default=None)
    sp.add_argument("--show", action="store_true")
    add("doctor", cmd_doctor, "check local state health")
    sp = add("controller", cmd_controller, "background controller lifecycle")
    sp.add_argument("action", choices=["start", "stop", "status", "run"])
    sp.add_argument("--force", action="store_true")

    sp = add("activate", cmd_activate, "activate Nexus for a project")
    sp.add_argument("--project", required=True)
    sp.add_argument("--profile", default=None)
    sp = add("deactivate", cmd_deactivate, "deactivate a project (workers stop gracefully)")
    sp.add_argument("--project", required=True)

    sp = add("task", cmd_task, "create/show/list tasks")
    sp.add_argument("action", choices=["create", "show", "list"])
    sp.add_argument("--project")
    sp.add_argument("--task")
    sp.add_argument("--request-file")
    sp.add_argument("--request-stdin", action="store_true")
    sp.add_argument("--title")
    sp.add_argument("--profile")
    sp.add_argument("--dirty-policy", choices=["reject", "head"])
    sp.add_argument("--idempotency-key")

    def turn_args(sp):
        sp.add_argument("--message-file")
        sp.add_argument("--message")
        sp.add_argument("--attach", nargs="*")
        sp.add_argument("--idempotency-key")
        sp.add_argument("--no-autostart", action="store_true")

    sp = add("claude", cmd_claude, "submit a Claude code turn (implement|continue before the first snapshot; "
                                   "fix --sha after `decide fix`)")
    sp.add_argument("kind", choices=["implement", "continue", "fix"])
    sp.add_argument("--task", required=True)
    sp.add_argument("--sha", help="latest snapshot SHA (fix only)")
    turn_args(sp)
    # review/fix stay parseable only to refuse them with routing guidance.
    sp = add("gemini", cmd_gemini, "submit a Gemini prose/research/native-image turn "
                                   "(organize|docs|research|image|export-docs)")
    sp.add_argument("kind", choices=["organize", "review", "fix", "docs", "research", "image", "export-docs"],
                    metavar="{organize,docs,research,image,export-docs}")
    sp.add_argument("--task")
    sp.add_argument("--sha")
    sp.add_argument("--support")
    sp.add_argument("--turn")
    turn_args(sp)

    sp = add("wait", cmd_wait, "bounded wait (<=30s) for task events")
    sp.add_argument("--task", required=True)
    sp.add_argument("--since", type=int, default=0)
    sp.add_argument("--timeout", type=float, default=30.0)
    sp = add("result", cmd_result, "read a finished turn's result")
    sp.add_argument("--turn", required=True)
    sp.add_argument("--max-chars", type=int, default=20000)
    sp = add("status", cmd_status, "overall or per-task status")
    sp.add_argument("--task")

    sp = add("snapshot", cmd_snapshot, "commit worktree changes as a fixed snapshot SHA")
    sp.add_argument("--task", required=True)
    sp.add_argument("--accept-unattributed", metavar="REASON")
    sp = add("verify", cmd_verify, "fixed-snapshot verification")
    sp.add_argument("action", choices=["prepare", "run", "record"])
    sp.add_argument("--task", required=True)
    sp.add_argument("--sha", required=True)
    sp.add_argument("--timeout", type=float, default=900)
    sp.add_argument("--passed", action="store_true")
    sp.add_argument("--failed", action="store_true")
    sp.add_argument("--command-text")
    sp.add_argument("--exit-code", type=int)
    sp.add_argument("--log-file")
    sp.add_argument("--note")
    sp.add_argument("command", nargs=argparse.REMAINDER)

    sp = add("review", cmd_review, "local Codex code review of an exact snapshot SHA (prepare|record)")
    sp.add_argument("action", choices=["prepare", "record"])
    sp.add_argument("--task", required=True)
    sp.add_argument("--sha", required=True)
    sp.add_argument("--result-file", help="review_result JSON (record only)")

    sp = add("decide", cmd_decide, "record an explicit Codex decision")
    sp.add_argument("--task", required=True)
    sp.add_argument("--decision", required=True, choices=["fix", "accept", "block", "unblock", "fail",
                                                           "extend_rounds", "dispute_review", "waive_review", "done",
                                                           "complete"])
    sp.add_argument("--reason", required=True)
    sp.add_argument("--sha")
    sp.add_argument("--review-id")
    sp = add("integrate", cmd_integrate, "check (and with --apply fast-forward) the accepted snapshot")
    sp.add_argument("--task", required=True)
    sp.add_argument("--sha", required=True)
    sp.add_argument("--apply", action="store_true")

    for name, fn, h in (("pause", cmd_pause, "stop sending new turns"), ("resume", cmd_resume, "resume a task"),
                        ("cancel", cmd_cancel, "cancel task, stop owned processes, keep files"),
                        ("manual", cmd_manual, "release automation for manual work")):
        sp = add(name, fn, h)
        sp.add_argument("--task", required=True)
        if name != "resume":
            sp.add_argument("--reason", default=f"{name} requested by Codex")

    sp = add("support", cmd_support, "support request queue")
    sp.add_argument("action", choices=["list", "show", "claim", "fulfill", "block", "cancel", "request"])
    sp.add_argument("--id")
    sp.add_argument("--task")
    sp.add_argument("--open", action="store_true")
    sp.add_argument("--reason", default="blocked by Codex")
    sp.add_argument("--result-file")
    sp.add_argument("--payload-file")
    sp.add_argument("--path", nargs="*")
    sp = add("capability", cmd_capability, "capability registry")
    sp.add_argument("action", choices=["list", "set"])
    sp.add_argument("--name")
    sp.add_argument("--status", choices=["available", "unavailable", "unknown"])
    sp.add_argument("--reason", default="")
    sp.add_argument("--evidence")

    sp = add("usage", cmd_usage, "usage and quota observations")
    sp.add_argument("--task")
    sp.add_argument("--refresh-agy", action="store_true", help="run `agy usage` now and record parsed numbers")
    sp = add("recover", cmd_recover, "inspect unknown-outcome turns")
    sp.add_argument("--task", required=True)
    sp = add("reconcile", cmd_reconcile, "explicitly settle an OUTCOME_UNKNOWN turn")
    sp.add_argument("--turn", required=True)
    sp.add_argument("--as", dest="as_", required=True, choices=["completed", "failed", "abandoned"])
    sp.add_argument("--note", required=True)

    sp = add("cache", cmd_cache, "local analysis cache")
    sp.add_argument("action", choices=["get", "put", "prune"])
    sp.add_argument("--tree", default=".")
    sp.add_argument("--project")
    sp.add_argument("--project-id")
    sp.add_argument("--base")
    sp.add_argument("--type", default="analysis")
    sp.add_argument("--scope", default="")
    sp.add_argument("--role", default="gemini")
    sp.add_argument("--model")
    sp.add_argument("--paths", nargs="*")
    sp.add_argument("--allow-dirty", action="store_true")
    sp.add_argument("--from-turn")
    sp.add_argument("--content-file")

    sp = add("logs", cmd_logs, "log viewer (reads state only; starts no workers)")
    sp.add_argument("--task")
    sp.add_argument("--tail", type=int, default=40)
    sp.add_argument("--follow", action="store_true")

    sp = add("benchmark", cmd_benchmark, "A/B/C persistence benchmark (live only with --live)")
    sp.add_argument("action", choices=["run", "recovery", "support", "show"])
    sp.add_argument("--modes", default="A,B,C")
    sp.add_argument("--live", action="store_true")
    sp.add_argument("--claude-exe", nargs="*")
    sp.add_argument("--kind", choices=["graceful", "forced"], default="forced")
    sp.add_argument("--run-id")
    sp.add_argument("--turn-timeout", type=float, default=1800)

    sp = add("skill", cmd_skill, "validate the skill package")
    sp.add_argument("action", choices=["validate"])
    sp.add_argument("--skill-dir")

    for name in ("install", "uninstall"):
        sp = add(name, cmd_install, f"{name} the skill and launcher (prints the plan unless --execute)")
        sp.set_defaults(action=name)
        sp.add_argument("--skills-root")
        sp.add_argument("--launcher-dir")
        sp.add_argument("--state-root-target")
        sp.add_argument("--dry-run", action="store_true")
        sp.add_argument("--execute", action="store_true")

    sp = add("mcp-serve", cmd_mcp_serve, argparse.SUPPRESS)
    sp.add_argument("--task", required=True)
    sp.add_argument("--role", required=True)
    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    compact = args.fn in (cmd_delegate, cmd_apply_record)
    try:
        out = args.fn(args)
    except AutoDispatchError as exc:
        emit(exc.to_dict(), compact=compact)
        return 1
    except KeyboardInterrupt:
        return 130
    if out is not None:
        emit(out, compact=compact)
        if isinstance(out, dict) and out.get("ok") is False:
            return 1
    return 0
