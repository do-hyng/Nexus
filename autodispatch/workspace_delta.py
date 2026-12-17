"""Dirty workspace attribution shared by delegation, controller checks and recovery."""
from __future__ import annotations

from typing import TYPE_CHECKING

from . import gitops
from .config import Config
from .policy import capture_reference, check_paths, dir_manifest, normcase_collisions, protected_ignored
from .util import atomic_write_json, read_json

if TYPE_CHECKING:
    from .tasks import Ctx


def writer_policy(cfg: Config, role: str) -> dict:
    if role == "gemini-fix":
        return cfg.get("policy.gemini_fix") or cfg.get("policy.claude")
    return cfg.get("policy.claude")


def shared_manifest(t: dict) -> dict:
    return dir_manifest(t["shared_dir"])


def record_shared_manifest(ctx: Ctx, task_id: str) -> None:
    t = ctx.store.task(task_id)
    atomic_write_json(ctx.task_dir(task_id) / "shared.manifest.json", shared_manifest(t))


CONTROLLER_SHARED_PREFIXES = ("attachments/", "reviews/", "support/", "organized.md")


def shared_changes(ctx: Ctx, task_id: str) -> list[str]:
    """Files in the read-only shared dir that a worker changed during its turn.

    Pre-existing files must be byte-identical afterwards; new files are only
    tolerated under the prefixes the controller itself writes concurrently.
    """
    t = ctx.store.task(task_id)
    before = read_json(ctx.task_dir(task_id) / "shared.manifest.json", default=None)
    if before is None:
        return []
    after = shared_manifest(t)
    changed = [k for k in before if before[k] != after.get(k)]
    created = [k for k in after if k not in before and not k.startswith(CONTROLLER_SHARED_PREFIXES)]
    return sorted(changed + created)


# ------------------------------------------------- dirty-workspace attribution
def _head(root: str) -> str | None:
    return gitops.git(["rev-parse", "-q", "--verify", "HEAD"], root, check=False).strip() or None


def capture_baseline(root: str, deny: list[str]) -> dict:
    """Pre-turn state of the user's workspace: content ids of every already-dirty path
    (tracked and untracked), staged index entries, protected ignored files, plus HEAD."""
    changed = gitops.changed_paths(root)
    prot = sorted({v["path"] for v in protected_ignored(gitops.ignored_new_files(root), deny)})
    head = _head(root)
    return {
        "head": head,
        "dirty": gitops.blob_hashes(root, changed),
        "index_base": head,
        "index": gitops.index_entries(root, head),
        "protected_ignored": gitops.blob_hashes(root, prot),
    }


def _review_signals(rel: str, data: bytes) -> tuple[bool, bool]:
    from .review_web import signals
    return signals(rel, data)[:2]


def _dialog_reentry(rel: str, data: bytes) -> bool:
    return _review_signals(rel, data)[0]


def turn_delta(root: str, baseline: dict, deny: list[str], *, review: bool = False) -> dict:
    """Paths this turn changed relative to its baseline (pre-existing dirt is not attributed)."""
    base = baseline.get("dirty") or {}
    now_changed = set(gitops.changed_paths(root))
    anchors = None
    if review:
        from .review_web import ReviewRanges, signals
        anchors = ReviewRanges()
    dialog = sync = layout = persisted = False
    references = []

    def observe(path: str, digest: str, data: bytes) -> None:
        nonlocal dialog, sync, layout, persisted
        if path not in now_changed or digest == base.get(path):
            return
        if len(references) < 3 and (reference := capture_reference(path, data)):
            references.append(reference)
        complete = dialog and sync and layout and persisted
        if not complete or anchors.needs_write(data):
            paired, observed, scaled, stored = signals(path, data, anchors=anchors)
            dialog |= paired
            sync |= observed
            layout |= scaled
            persisted |= stored

    cur = gitops.blob_hashes(root, sorted(now_changed | set(base)), observe=observe if review else None)
    changed = sorted(p for p, digest in cur.items()
                     if p not in base or p not in now_changed or digest != base[p])
    staged_changed: list[str] = []
    if "index" in baseline:
        idx_base = baseline.get("index") or {}
        idx_now = gitops.index_entries(root, baseline.get("index_base"))
        staged_changed = sorted(
            p for p in (set(idx_base) | set(idx_now))
            if idx_base.get(p) != idx_now.get(p)
        )
    pbase = baseline.get("protected_ignored") or {}
    prot_now = {v["path"] for v in protected_ignored(gitops.ignored_new_files(root), deny)}
    pcur = gitops.blob_hashes(root, sorted(prot_now | set(pbase)))
    protected = [{"path": p, "reason": "DENIED_IGNORED_PATH"} for p, digest in sorted(pcur.items())
                 if p not in pbase or digest != pbase[p]]
    return {"changed": changed, "staged_changed": staged_changed, "protected": protected,
            "head": _head(root), "dialog_reentry": dialog, "client_sync": sync,
            **({"capture_refs": references} if references else {}),
            "text_layout": layout, "stored_records": persisted, **({"review_ranges": list(anchors)} if anchors else {})}


def check_turn_delta(ctx: Ctx, t: dict, baseline: dict | None, role: str, *, review: bool = False) -> dict:
    root = t["worktree"]
    pol = writer_policy(ctx.cfg, role)
    d = turn_delta(root, baseline or {}, pol["deny"], review=review)
    all_changed = sorted(set(d["changed"]) | set(d["staged_changed"]))
    rep = check_paths(root, all_changed, pol["allow"], pol["deny"])
    violations = list(rep["violations"]) + d["protected"]
    for p in d["staged_changed"]:
        violations.append({"path": p, "reason": "INDEX_CHANGED"})
    if baseline is None:
        violations.append({"path": "", "reason": "NO_BASELINE (every dirty path is attributed to this turn)"})
    elif baseline.get("head") != d["head"]:
        violations.append({"path": ".git/HEAD", "reason": f"HEAD_MOVED ({(baseline.get('head') or '')[:12]} -> "
                                                          f"{(d['head'] or '')[:12]})"})
    shared = shared_changes(ctx, t["task_id"])
    collisions = normcase_collisions(all_changed)
    return {"ok": not violations and not shared and not collisions, "changed": all_changed,
            "staged_changed": d["staged_changed"],
            "violations": violations, "shared_dir_changes": shared, "review_checkout_changes": [],
            "review_ranges": d.get("review_ranges"), "capture_refs": d.get("capture_refs"),
            "case_collisions": collisions, "dialog_reentry": d["dialog_reentry"],
            "client_sync": d["client_sync"], "text_layout": d["text_layout"], "stored_records": d["stored_records"]}
