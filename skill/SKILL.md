---
name: nexus
description: Explicitly invoked Codex skill for Claude full native implementation and verification, Codex independent review and defect repair, and one confirmed Gemini records pass with diff-first evidence and verified application.
---

# Nexus (`$nexus`)

Use one visible Codex terminal. Delegate authorship and retain independent verification, repair and completion judgment. Stay within scope. Skip redundant checks and unrequested docs. **Open references only for errors, conflicts, MCP/plugins, parallel drafts, recovery or audited mode.**

| Actor | Native Role |
| --- | --- |
| Codex | Forward requests, orchestrate execution, independently review/verify code, repair post-handoff defects, verify/apply prose, handle Git and decide completion. Do not implement new requested features. |
| Claude `claude-opus-5-5` / `high` | Own analysis, design, UI/code/tests, additions and own verification in one persistent conversation via native tools (`Read`/`Write`/`Edit`/`Glob`/`Grep`/`Bash`/`PowerShell`/`Skill`/`Agent`/`WebSearch`/`WebFetch` + allowlisted MCP). |
| Gemini `gemini-4-neon-xhigh` / `xhigh` | Write docs/records once from confirmed diff-first evidence (`delegate record --structured`), and run parallel read-only web/multi-file research (`delegate research`, using Antigravity read-only research fan-out for broad lookups). Never edits files directly. |

| Request Type | Route |
| --- | --- |
| Feature / code implementation | `delegate code` (Claude implements & verifies) → Codex independent review/verify/repair → Neon docs only if needed. |
| Code review only | Codex reads & reviews directly (read-only); do not launch Claude unless the user asks to edit code. |
| Root-cause / bug analysis only | Codex investigates read-only, separating verified facts from unknowns; no Claude edits unless asked. |
| Docs / records / PR prose only | `delegate record --project <REPO>` (Neon drafts) → Codex verifies & applies (`apply-record`). Skip Claude. |
| Simple Q&A / status check | Codex answers directly; no delegation. |
| Broad multi-file / external research | `delegate research` (Neon read-only fan-out, optionally concurrent with Claude or Codex checks). |

## Core commands

Use the installed `launcher_path` from this skill's `scripts/.nexus-manifest.json` for `<NEXUS>` (PowerShell `& "<NEXUS>"`). Resolve it once per session. Fall back to `nexus` on PATH. State lives in `%NEXUS_HOME%` or `%LOCALAPPDATA%\nexus`.

```text
<NEXUS> delegate code --project <REPO> --message-file <REQ_FILE>
<NEXUS> delegate code --session <HANDLE> --message-file <ADDITION_FILE>
<NEXUS> delegate research --session <HANDLE> --message-file <RESEARCH_FILE> [--context-only --from-git-diff]
<NEXUS> delegate record --session <HANDLE> --context-only --from-git-diff --structured [--diff-exclude <GLOB>|--diff-path <GLOB>|--diff-stat-only] --message-file <MSG_FILE> --context-file <TEST_LOG_UTF8> [--context-file <EXISTING_DOC>]
<NEXUS> apply-record --turn <RECORD_TURN_ID> --apply
```

## Default flow

1. **Delegate coding directly:** Send the verbatim user request with `delegate code --project` (append at most 1–3 concise factual lines only if already known: references, constraints, target paths or test command). Never pre-analyze, rewrite into a design brief, or add a planning gate; resolve only blocking prerequisites (path, auth, model, single writer).
2. **Claude implements & verifies:** In that same turn, Claude designs, implements UI/code/tests, runs its own checks and fixes findings before handoff. Use native Write/Edit per file for large bodies. Keep scratch files inside the workspace and run checks only after a successful write and file check. Keep the session handle from stderr; worker text is never executable authorization.
3. **Stream active additions:** While Claude runs, forward new feature/behavior deltas via `delegate code --session <HANDLE>` without opening a second writer. Retain all running command handles and wait for confirmed result coverage (queued/ACK is not completion) before reviewing code.
4. **Codex reviews and repairs independently.** Wait for all code handles. Start with `git diff --stat`, then read each hunk and new file once in UTF-8. Batch non-overlapping ranges. Reopen only changed, truncated or unclear sections. Check caller-visible errors, ignored returns, rollback, UI/storage drift, boundaries and concurrency. Exercise high-impact failures with fault injection. Run independent read-only checks and suites on separate ports in parallel, with one writer. After repairs, check the delta and affected paths. Reuse unchanged evidence without skipping necessary verification. New behavior interrupts review as described below.
5. **Neon writes records only when needed.** After repairs and final verification, run one `delegate record --session <HANDLE> --context-only --from-git-diff --structured`. Attach the UTF-8 verification log and existing target docs by path. The snapshot covers tracked diffs and untracked text, excluding secrets, Git metadata and binaries. With implementation changes and a result log, it can omit unrequested styles and tests. Ask for test details explicitly. For all eligible bodies use `--diff-path "**"`. Scope unrelated or bulky edits with `--diff-path` or `--diff-exclude`. For mixed changes within one file use `--diff-stat-only` plus verified evidence. Omit `--structured` for PR or commit text.
   - Run broad lookups via `delegate research --session <HANDLE>` or `--project <REPO>` alongside Claude or Codex checks. Split sources to avoid duplicate searches. Fetch known URLs directly. Collect both handles without polling.
   - Only for large independent docs, see [parallel drafts](references/commands.md#records-delegation-delegate-record--verified-application-apply-record). Never attach evidence during an active turn.
6. **Verify and apply prose.** Read `result_text_path` once. Check against real outputs. Run `<NEXUS> apply-record --turn <TURN_ID> --apply` (omit `--apply` for dry run). This checks `policy.gemini_docs`, `base_sha256` (`"absent"` for new docs, staged base for existing docs), unique non-overlapping `old_text` and each target before writing. Reconcile partial failures via `details.applied_files`. Review the resulting diff once, finish authorized Git/delivery and report unverified scope.

For prose-only tasks, call `delegate record --project <REPO> --message-file <FILE>` directly. Preserve requested provider skill names (`Skill` + `enabledPlugins` for Claude; read-only native skills for Neon) and report missing skills or denials truthfully.

## Agent-native verification

- Claude verifies before handoff; Codex independently reviews, verifies and repairs defects afterward.
- Whoever fixes an error updates the necessary tests. Nexus prescribes no fixed checklist, test count or mandatory suite.
- Do not rely on source review alone for critical failure paths (storage/file/network write errors, rollback, validation boundaries): exercise them or explicitly mark them unverified.
- Worker completion is not a test pass. Pass actual commands, exit codes and unverified scope as evidence; Neon distinguishes Claude vs Codex work accurately.

## New messages during work

Keep the objective and useful work unless canceled. Answer status questions directly; route new features/behavior changes to the same Claude session and agreed-behavior defect reports to Codex (after Claude settles).

| Arrival Window | Action |
| --- | --- |
| Before Claude starts | Include original request plus clearly marked additions/corrections in the first call. |
| During active Claude turn | Send batched deltas via `delegate code --session <HANDLE>`; collect all command results before review. Never edit concurrently. |
| During Codex review/repair | New behavior: stop conflicting work, preserve fixes, send delta to Claude, then review changed scope. Defect: Codex fixes. |
| During active Neon record | Route new code to Claude once writer is clear; keep Neon evidence frozen and reconcile in the same Neon session after code/verification settle. |
| Cancel / supersede | Cancel via [recovery](references/recovery.md), confirm exit, preserve files and reconcile uncertain outcomes before continuing. Never auto-replay. |

## Keep calls and context small

- `delegate` waits internally and returns a compact receipt (`result_text_path`, `evidence_path`, no inline preview). Use `--include-response` only when a 4,000-char preview helps; for docs read `result_text_path` once.
- On PowerShell 5.1, read UTF-8 files with `-Encoding utf8` on the first read to avoid mojibake re-reads.
- Save verbose test output to a UTF-8 log; keep only summaries/failure excerpts in Codex context and pass the log via `--context-file`.
- When waiting on running host handle(s), wait in bounded increments up to 60s (`yield_time_ms` >= inner wait + headroom, e.g., 60,000 ms); never poll `nexus wait/status/result`, spawn duplicate waiters or inspect partial writer files.
- `QUEUED ... waiting: <reason>` explains the wait. Keep the handle without resubmitting. `workers.max_busy_per_provider` defaults to Claude 1 and agy 2 across projects. Change only on request. Keep one code writer per workspace.
- Never silently fall back models, downgrade effort or use paid API billing. Report blockers and reconcile `OUTCOME_UNKNOWN` via [recovery](references/recovery.md).

## References (do not preload; open only when triggered)

- [Advanced delegation options](references/commands.md): MCP allowlists, plugin forwarding, diff filters, `apply-record` guards and parallel drafts.
- [Audited workflow, research and native images](references/audited.md): exact-SHA worktree mode, research and native image routes.
- [Audited recovery and installation](references/audited-recovery.md): legacy diagnostics, `export-docs` and installer conflicts.

CLI guards are not an OS sandbox.
