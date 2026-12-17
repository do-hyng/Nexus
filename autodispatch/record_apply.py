"""Deterministic, hash-verified application of reviewed Neon record proposals.

Applies either full-file prose writes (`content`) or targeted exact replacements
(`replacements: [{old_text, new_text}]`) from a completed `delegate record` turn
after Codex reviews the proposal. Validates every path against `policy.gemini_docs`,
checks base-file hashes against live files to preserve intervening edits, rejects
ambiguous or overlapping replacements, and validates all files before writing any.
"""
from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from . import PROTOCOL
from .delegation import turn_context
from .policy import check_paths, normalize_rel, resolves_inside
from .schemas import check as schema_check, extract_json_object
from .tasks import Ctx, is_thin, workspace_writer_conflict
from .util import (
    AutoDispatchError,
    atomic_create_new_text,
    atomic_write_bytes,
    decode_text,
    read_json,
    sha256_bytes,
)

MAX_PROPOSAL_FILES = 50
MAX_FILE_CHARS = 400_000
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


def _turn_manifest_hashes(turn: dict) -> dict[str, dict]:
    """Return normcase(source_path) -> {source_sha256, sha256} for evidence staged on this turn."""
    msg_path = turn.get("message_path")
    if not msg_path or not Path(msg_path).is_file():
        return {}
    text = Path(msg_path).read_text(encoding="utf-8", errors="replace")
    marker = '"schema":"nexus-record-context/1"'
    idx = text.rfind(marker)
    if idx < 0:
        return {}
    start = text.rfind("{", 0, idx)
    if start < 0:
        return {}
    try:
        manifest, _ = json.JSONDecoder().raw_decode(text, start)
    except ValueError:
        return {}
    if not isinstance(manifest, dict) or not isinstance(manifest.get("files"), list):
        return {}
    out: dict[str, dict] = {}
    for item in manifest["files"]:
        if not isinstance(item, dict):
            continue
        if item.get("kind") in ("git_diff", "source_excerpt"):
            continue
        src = item.get("source_path")
        if isinstance(src, str) and src:
            out[os.path.normcase(os.path.abspath(src))] = {
                "source_sha256": item.get("source_sha256"),
                "sha256": item.get("sha256"),
            }
    return out


def _matches_hash(live_raw: bytes, expected: str) -> bool:
    if sha256_bytes(live_raw) == expected:
        return True
    try:
        norm = decode_text(live_raw).encode("utf-8")
    except UnicodeError:
        return False
    return sha256_bytes(norm) == expected


def _apply_replacements(rel: str, live_raw: bytes, replacements: list) -> str:
    try:
        live_text = decode_text(live_raw)
    except UnicodeError as exc:
        raise AutoDispatchError("TARGET_NOT_TEXT", f"target file {rel} is not valid UTF-8/UTF-16 text", path=rel) from exc
    if "\x00" in live_text:
        raise AutoDispatchError("TARGET_NOT_TEXT", f"target file {rel} contains NUL bytes", path=rel)
    newline = "\r\n" if "\r\n" in live_text else "\n"
    live_norm = live_text.replace("\r\n", "\n")

    spans: list[tuple[int, int, str, int]] = []
    for idx, item in enumerate(replacements):
        if not isinstance(item, dict):
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"{rel}: replacement[{idx}] must be an object", path=rel)
        old_text = item.get("old_text")
        new_text = item.get("new_text")
        if not isinstance(old_text, str) or not old_text:
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"{rel}: replacement[{idx}].old_text must be nonempty",
                                    path=rel)
        if not isinstance(new_text, str):
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"{rel}: replacement[{idx}].new_text must be a string",
                                    path=rel)
        if "\x00" in old_text or "\x00" in new_text:
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"{rel}: replacement[{idx}] contains NUL bytes",
                                    path=rel)
        old_norm = old_text.replace("\r\n", "\n")
        new_norm = new_text.replace("\r\n", "\n")
        first = live_norm.find(old_norm)
        if first < 0:
            raise AutoDispatchError("REPLACEMENT_NOT_FOUND",
                                    f"{rel}: replacement[{idx}].old_text was not found in the current file",
                                    path=rel, index=idx)
        second = live_norm.find(old_norm, first + 1)
        if second >= 0:
            raise AutoDispatchError("REPLACEMENT_AMBIGUOUS",
                                    f"{rel}: replacement[{idx}].old_text matched more than once; include more context",
                                    path=rel, index=idx)
        spans.append((first, first + len(old_norm), new_norm, idx))

    spans.sort(key=lambda s: (s[0], s[1]))
    for prev, cur in zip(spans, spans[1:]):
        if prev[1] > cur[0]:
            raise AutoDispatchError("REPLACEMENT_OVERLAP",
                                    f"{rel}: replacements [{prev[3]}] and [{cur[3]}] overlap",
                                    path=rel, indices=[prev[3], cur[3]])

    parts: list[str] = []
    cursor = 0
    for start, end, new_norm, _ in spans:
        parts.append(live_norm[cursor:start])
        parts.append(new_norm)
        cursor = end
    parts.append(live_norm[cursor:])
    merged = "".join(parts)
    if len(merged) > MAX_FILE_CHARS:
        raise AutoDispatchError("PROPOSAL_TOO_LARGE", f"{rel}: resulting file exceeds {MAX_FILE_CHARS} characters",
                                path=rel)
    return merged.replace("\n", newline)


def _validate_proposal_object(proposal) -> list[dict]:
    if not isinstance(proposal, dict):
        raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                "record turn contains no JSON proposal block (`record_proposal` or `docs_export`)")
    if proposal.get("protocol") != PROTOCOL:
        raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                f"proposal protocol must be {PROTOCOL!r}", protocol=proposal.get("protocol"))
    kind = proposal.get("kind")
    if kind not in ("record_proposal", "docs_export"):
        raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                "proposal kind must be 'record_proposal' or 'docs_export'", kind=kind)
    schema_errors = schema_check(kind, proposal)
    if schema_errors:
        raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                f"proposal does not match {kind} schema", errors=schema_errors)
    files = proposal.get("files")
    if not isinstance(files, list) or not files or len(files) > MAX_PROPOSAL_FILES:
        raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                f"proposal files must be a list of 1..{MAX_PROPOSAL_FILES} entries")
    for idx, entry in enumerate(files):
        if not isinstance(entry, dict):
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"files[{idx}] must be an object")
        path = entry.get("path")
        if not isinstance(path, str) or not path.strip() or len(path) > 300:
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"files[{idx}].path must be a nonempty relative path")
        has_content = "content" in entry and entry["content"] is not None
        has_repl = "replacements" in entry and entry["replacements"] is not None
        if has_content == has_repl:
            raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                    f"files[{idx}] must specify exactly one of 'content' or 'replacements'",
                                    path=path)
        if has_content:
            if not isinstance(entry["content"], str) or len(entry["content"]) > MAX_FILE_CHARS:
                raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                        f"files[{idx}].content must be a string <= {MAX_FILE_CHARS} chars", path=path)
            if "\x00" in entry["content"]:
                raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"files[{idx}].content contains NUL bytes",
                                        path=path)
        else:
            if not isinstance(entry["replacements"], list) or not entry["replacements"]:
                raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                        f"files[{idx}].replacements must be a nonempty list", path=path)
    return files


def _check_writer_clear(ctx: Ctx, task: dict) -> None:
    conflict = workspace_writer_conflict(ctx.store, task)
    if conflict:
        code = conflict["conflict"]
        if code == "WRITER_IN_FLIGHT":
            code = "WORKER_STOPPING" if conflict.get("state") == "STOPPING" else "TURN_IN_FLIGHT"
        raise AutoDispatchError(
            code,
            f"cannot apply record while workspace has {conflict['role']} ({conflict.get('state') or conflict.get('status')})",
            conflict=conflict,
        )


def _read_target(root: Path, rel: str, *, initial: bool = False) -> bytes | None:
    """Validate the whole path, including parents of a proposed new file."""
    dest = root / rel
    if not resolves_inside(str(root), rel):
        raise AutoDispatchError("DOCS_POLICY_VIOLATION", "target escapes workspace", path=rel)
    current = root
    for part in Path(rel).parts:
        current /= part
        try:
            meta = current.lstat()
        except FileNotFoundError:
            return None
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & _REPARSE_ATTR:
            raise AutoDispatchError("DOCS_POLICY_VIOLATION", "target path contains a link", path=rel)
        if current != dest and not stat.S_ISDIR(meta.st_mode):
            raise AutoDispatchError("TARGET_PARENT_NOT_DIRECTORY", "a parent is not a directory", path=rel)
    if not stat.S_ISREG(meta.st_mode):
        raise AutoDispatchError("TARGET_NOT_FILE" if initial else "TARGET_MODIFIED",
                                "target is not a regular file", path=rel)
    try:
        return dest.read_bytes()
    except FileNotFoundError:
        return None


def _recheck_item(item: dict) -> None:
    current = _read_target(item["root"], item["rel"])
    if (sha256_bytes(current) if current is not None else None) != item["base_sha256"]:
        raise AutoDispatchError("TARGET_MODIFIED", "target changed during validation", path=item["rel"])


def atomic_write_text(dest: Path, item: dict) -> None:
    """Revalidate the original proposal base after staging and on every replace attempt."""
    atomic_write_bytes(dest, item["new_text"].encode("utf-8"), before_replace=lambda: _recheck_item(item))


def _io_error(rel: str, exc: OSError, applied: list[str]) -> AutoDispatchError:
    return AutoDispatchError(
        "RECORD_IO_ERROR", "cannot read or save document; inspect applied_files before retrying",
        path=rel, applied_files=list(applied), reason=type(exc).__name__,
        errno=exc.errno, winerror=getattr(exc, "winerror", None),
    )


def apply_record(ctx: Ctx, turn_id: str, *, apply: bool = False) -> dict:
    """Validate all targets, then atomically replace each file in a reviewed proposal."""
    turn = ctx.store.q1("SELECT * FROM turns WHERE turn_id=?", (turn_id,))
    if not turn:
        raise AutoDispatchError("UNKNOWN_TURN", f"turn {turn_id} does not exist")
    task = ctx.store.task(turn["task_id"])
    if not is_thin(task):
        raise AutoDispatchError("NOT_THIN_SESSION",
                                f"{task['task_id']} is an audited task; use `nexus gemini export-docs` for it",
                                task_id=task["task_id"])
    proj = ctx.store.q1("SELECT active FROM projects WHERE project_id=?", (task["project_id"],))
    if not proj or not proj["active"]:
        raise AutoDispatchError("NOT_ACTIVE", f"Nexus is not active for {task['worktree']}")
    if turn["kind"] != "record" or turn["role"] != "gemini" or turn["status"] != "COMPLETED" or turn["gate"] != "PASS":
        raise AutoDispatchError("BAD_TURN",
                                "apply-record requires a COMPLETED PASS delegate record turn",
                                turn_id=turn_id, status=turn["status"], gate=turn["gate"])
    _check_writer_clear(ctx, task)

    evidence = read_json(turn["result_path"], default={}) if turn["result_path"] else {}
    outcome = evidence.get("outcome") or {}
    if outcome.get("denials") or (outcome.get("result") or {}).get("permission_denials"):
        raise AutoDispatchError("TURN_HAS_DENIALS",
                                "refusing to apply a record turn that had permission or tool denials",
                                turn_id=turn_id)
    text_path = evidence.get("result_text_path")
    if not text_path or not Path(text_path).is_file():
        raise AutoDispatchError("NO_PROPOSAL", "record turn has no saved response text", turn_id=turn_id)
    try:
        raw = Path(text_path).read_bytes()
        proposal_sha256 = sha256_bytes(raw)
        # Older turns only have the digest saved by the preview step.
        received = turn_context(turn).get("provider_text_sha256")
        if received is not None and received != proposal_sha256:
            raise AutoDispatchError("PROPOSAL_MODIFIED",
                                    "saved proposal changed since receipt. Preserve the provider response "
                                    "and review corrections separately", turn_id=turn_id)
        proposal = extract_json_object(raw.decode("utf-8-sig"))
    except (OSError, UnicodeError) as exc:
        raise AutoDispatchError("INVALID_RECORD_PROPOSAL", "cannot read saved proposal as UTF-8") from exc
    files = _validate_proposal_object(proposal)

    wt = task["worktree"]
    raw_paths = [entry["path"] for entry in files]
    pol = ctx.cfg.get("policy.gemini_docs")
    report = check_paths(wt, raw_paths, pol["allow"], pol["deny"])
    if not report["ok"]:
        raise AutoDispatchError("DOCS_POLICY_VIOLATION",
                                "proposed paths are outside the documentation allowlist",
                                violations=report["violations"])

    rels = [normalize_rel(p) or p for p in raw_paths]
    groups: dict[str, list[str]] = {}
    for raw, rel in zip(raw_paths, rels):
        groups.setdefault(rel.lower(), []).append(raw)
    dups = [g for g in groups.values() if len(g) > 1]
    if dups:
        raise AutoDispatchError("DOCS_DUPLICATE_PATH",
                                "proposal names the same file more than once (exact or case/separator collision)",
                                collisions=dups[:20])

    manifest_hashes = _turn_manifest_hashes(turn)
    planned: list[dict] = []

    root = Path(wt)
    for entry, rel in zip(files, rels):
        dest = root / rel
        for parent in Path(rel).parents:
            if parent.as_posix().lower() in groups:
                raise AutoDispatchError("DOCS_PATH_CONFLICT", "a proposed file is also a parent directory",
                                        path=rel, parent=parent.as_posix())
        try:
            live_raw = _read_target(root, rel, initial=True)
        except OSError as exc:
            raise _io_error(rel, exc, []) from exc
        existed = live_raw is not None

        expected = entry.get("base_sha256")
        if expected is None:
            expected = entry.get("expected_sha256")
        if expected is not None:
            if not isinstance(expected, str):
                raise AutoDispatchError("INVALID_RECORD_PROPOSAL", f"{rel}: base_sha256 must be a string", path=rel)
            exp = expected.strip().lower()
            if exp == "absent":
                if existed:
                    raise AutoDispatchError("TARGET_MODIFIED",
                                            f"{rel}: expected target to be absent, but file already exists", path=rel)
            else:
                if not _HEX64_RE.match(exp):
                    raise AutoDispatchError("INVALID_RECORD_PROPOSAL",
                                            f"{rel}: base_sha256 must be 64-hex sha256 or 'absent'", path=rel)
                if not existed:
                    raise AutoDispatchError("TARGET_MODIFIED", f"{rel}: base file is missing", path=rel)
                if not _matches_hash(live_raw, exp):
                    raise AutoDispatchError("TARGET_MODIFIED",
                                            f"{rel}: live file hash does not match proposal base_sha256", path=rel)

        # If this target file was snapshotted into this turn's record-context, verify it did not drift.
        snap_key = os.path.normcase(os.path.abspath(str(dest)))
        snap_info = manifest_hashes.get(snap_key)
        candidates = []
        if snap_info:
            if expected is not None and str(expected).strip().lower() == "absent":
                raise AutoDispatchError(
                    "TARGET_MODIFIED",
                    f"{rel}: file was present in record evidence and cannot be proposed as absent",
                    path=rel,
                )
            if not existed:
                raise AutoDispatchError("TARGET_MODIFIED",
                                        f"{rel}: file was present in record evidence but is now missing", path=rel)
            candidates = [h for h in (snap_info.get("source_sha256"), snap_info.get("sha256")) if isinstance(h, str)]
            if candidates and not any(_matches_hash(live_raw, h) for h in candidates):
                raise AutoDispatchError("TARGET_MODIFIED",
                                        f"{rel}: live file changed since this record turn's evidence snapshot",
                                        path=rel)

        if existed and expected is None and not candidates:
            raise AutoDispatchError(
                "BASE_REQUIRED", f"{rel}: existing document needs a base_sha256 or a staged file snapshot; "
                "attach the target document with --context-file and reconcile the proposal", path=rel,
            )
        if "replacements" in entry and entry["replacements"] is not None:
            if not existed:
                raise AutoDispatchError("TARGET_MISSING",
                                        f"{rel}: targeted replacements require an existing file", path=rel)
            final_text = _apply_replacements(rel, live_raw, entry["replacements"])
            mode = "replace"
            repl_count = len(entry["replacements"])
        else:
            content = entry["content"]
            if existed:
                if b"\r\n" in live_raw and "\r\n" not in content:
                    content = content.replace("\n", "\r\n")
            final_text = content
            mode = "write"
            repl_count = 0

        if not final_text.replace("\ufeff", "").strip():
            raise AutoDispatchError("EMPTY_RECORD_DOCUMENT",
                                    f"{rel}: proposal would leave an empty document", path=rel)
        planned.append({
            "rel": rel,
            "dest": dest,
            "root": root,
            "mode": mode,
            "existed": existed,
            "base_sha256": sha256_bytes(live_raw) if existed else None,
            "replacements": repl_count,
            "new_text": final_text,
            "sha256": sha256_bytes(final_text.encode("utf-8")),
        })

    summary = [
        {"path": item["rel"], "mode": item["mode"], "existed": item["existed"],
         "replacements": item["replacements"], "sha256": item["sha256"]}
        for item in planned
    ]

    if not apply:
        # Keep the latest reviewed response fingerprint outside the workspace.
        with ctx.store.tx():
            ctx.store.notice(task["task_id"], "record_previewed", turn_id, proposal_sha256=proposal_sha256)
        return {
            "ok": True,
            "applied": False,
            "proposal_sha256": proposal_sha256,
            "turn_id": turn_id,
            "session": task["task_id"],
            "workspace": wt,
            "files": summary,
            "next": f"re-run `nexus apply-record --turn {turn_id} --apply` after reviewing the proposal",
        }

    with ctx.store.tx():
        _check_writer_clear(ctx, task)
        preview = ctx.store.q1(
            "SELECT payload_json FROM notices WHERE task_id=? AND turn_id=? "
            "AND kind='record_previewed' ORDER BY notice_id DESC LIMIT 1", (task["task_id"], turn_id))
        if preview and json.loads(preview["payload_json"]).get("proposal_sha256") != proposal_sha256:
            raise AutoDispatchError("PROPOSAL_MODIFIED", "proposal changed after preview; review and preview again",
                                    turn_id=turn_id)
        applied_paths: list[str] = []
        try:
            # Validate the whole batch again after waiting for the writer lock.
            for item in planned:
                _recheck_item(item)
            for item in planned:
                _recheck_item(item)
                if item["existed"]:
                    atomic_write_text(item["dest"], item)
                else:
                    try:
                        atomic_create_new_text(item["dest"], item["new_text"])
                    except FileExistsError as exc:
                        raise AutoDispatchError("TARGET_MODIFIED", "target was created during apply",
                                                path=item["rel"]) from exc
                applied_paths.append(item["rel"])
        except OSError as exc:
            raise _io_error(item["rel"], exc, applied_paths) from exc
        except AutoDispatchError as exc:
            exc.details["applied_files"] = list(applied_paths)
            raise
        ctx.store.notice(task["task_id"], "record_applied", turn_id, files=applied_paths)

    return {
        "ok": True,
        "applied": True,
        "proposal_sha256": proposal_sha256,
        "turn_id": turn_id,
        "session": task["task_id"],
        "workspace": wt,
        "files": summary,
    }
