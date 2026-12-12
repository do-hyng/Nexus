"""Local analysis cache (design 8.4 #4-5).

Key = sha256 over: project id, base SHA, artifact type, question scope, tool
scope (role/model/effort/instructions version), config hash, and the content
hash of every source path *as it is on disk now* plus the repo's global
invalidators (lockfiles, instruction files).  Untracked or modified files are
therefore part of the key; with ``allow_dirty=False`` they are rejected
outright.  This caches only our local results - it says nothing about the
providers' server-side prompt caches, which are never guaranteed.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import gitops
from .policy import glob_match, normalize_rel, resolves_inside
from .store import Store
from .util import AutoDispatchError, atomic_write_text, canonical_json, now, sha256_text


def _invalidator_paths(project: str, patterns: list[str]) -> list[str]:
    files = gitops.ls_files(project)
    return sorted(f for f in files if any(glob_match(p, f) or glob_match("**/" + p, f) for p in patterns))


def compute_key(store: Store, project_id: str, project: str, base_sha: str, artifact_type: str,
                scope: str, tool_scope: str, config_hash: str, source_paths: list[str],
                invalidators: list[str], allow_dirty: bool) -> dict:
    rels = []
    for p in source_paths:
        rel = normalize_rel(p)
        if rel is None or not resolves_inside(project, rel):
            raise AutoDispatchError("PATH_ESCAPE", f"cache source path escapes the project: {p}")
        rels.append(rel)
    rels = sorted(set(rels))
    if gitops.head_sha(project) != base_sha:
        raise AutoDispatchError("BASE_MISMATCH", f"tree {project} is not at base {base_sha}")
    expanded_files: set[str] = set()
    dir_members: dict[str, list[str]] = {}
    root_path = Path(project)
    for rel in rels:
        full = root_path / rel
        under = gitops.files_under(project, rel)
        is_dir_scope = full.is_dir() or (not full.exists() and any(u != rel for u in under))
        if is_dir_scope:
            members: list[str] = []
            for child in under:
                cnorm = normalize_rel(child)
                if cnorm is None or not resolves_inside(project, cnorm):
                    raise AutoDispatchError("PATH_ESCAPE", f"cache source path escapes the project: {child}")
                members.append(cnorm)
                expanded_files.add(cnorm)
            dir_members[rel] = sorted(set(members))
        else:
            expanded_files.add(rel)
    inv = _invalidator_paths(project, invalidators)
    disk = gitops.blob_hashes(project, sorted(expanded_files | set(inv)))
    # git status applies line-ending filters, so it is the right dirtiness test on Windows.
    changed = set(gitops.changed_paths(project))
    scope_files = set(disk) | set(rels)
    dirty = sorted(
        c for c in changed
        if c in scope_files or any(c == p or c.startswith(p.rstrip("/") + "/") for p in rels)
    )
    if dirty and not allow_dirty:
        raise AutoDispatchError("DIRTY_SOURCES", "cache sources differ from the base commit "
                                "(modified or untracked); commit them or pass --allow-dirty",
                                files=dirty[:50])
    material = {"project": project_id, "base": base_sha, "type": artifact_type, "scope": scope,
                "tool_scope": tool_scope, "config": config_hash, "paths": rels, "dirs": dir_members,
                "files": disk}
    return {"key": sha256_text(canonical_json(material)), "file_hashes": disk, "dirty": dirty,
            "paths": rels, "dirs": dir_members}


def lookup(store: Store, key: str) -> dict | None:
    row = store.q1("SELECT * FROM context_cache WHERE cache_key=?", (key,))
    if not row:
        return None
    path = Path(row["result_path"])
    if not path.is_file():
        store.ex("DELETE FROM context_cache WHERE cache_key=?", (key,))
        return None
    store.ex("UPDATE context_cache SET hits=hits+1 WHERE cache_key=?", (key,))
    row["content"] = path.read_text(encoding="utf-8")
    return row


def put(store: Store, state_root: Path, project_id: str, base_sha: str, artifact_type: str, scope: str,
        tool_scope: str, config_hash: str, keyinfo: dict, content: str) -> dict:
    path = Path(state_root) / "cache" / project_id / f"{keyinfo['key']}.txt"
    atomic_write_text(path, content)
    with store.tx():
        store.ex("INSERT OR REPLACE INTO context_cache(cache_key, project_id, artifact_type, scope, base_sha, "
                 "file_hashes_json, config_hash, tool_scope, source_paths_json, result_path, dirty, hits, "
                 "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?)",
                 (keyinfo["key"], project_id, artifact_type, scope, base_sha,
                  json.dumps(keyinfo["file_hashes"], sort_keys=True), config_hash, tool_scope,
                  json.dumps(keyinfo["paths"]), str(path), 1 if keyinfo["dirty"] else 0, now()))
    return {"key": keyinfo["key"], "path": str(path), "dirty": keyinfo["dirty"]}


def prune(store: Store, retention_days: float, project_id: str | None = None) -> int:
    cutoff = now() - retention_days * 86400
    if project_id:
        rows = store.q("SELECT cache_key, result_path FROM context_cache WHERE project_id=?", (project_id,))
    else:
        rows = store.q("SELECT cache_key, result_path FROM context_cache WHERE created_at<?", (cutoff,))
    for r in rows:
        try:
            Path(r["result_path"]).unlink()
        except OSError:
            pass
        store.ex("DELETE FROM context_cache WHERE cache_key=?", (r["cache_key"],))
    return len(rows)
