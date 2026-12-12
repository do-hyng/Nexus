---
name: nexus
description: Explicitly invoked Codex skill for Claude full native implementation and verification, Codex independent review and defect repair, and one confirmed Gemini records pass with diff-first evidence and verified application.
---

# Nexus (`$nexus`)

Use one visible Codex terminal. Name enabled provider skills exactly. The commands below cover ordinary delegation and application. Open a reference once for a specific gap, advanced option, recovery or audited mode.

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

Use the installed `launcher_path` from this skill's `scripts/.nexus-manifest.json` for `<NEXUS>` (PowerShell `& "<NEXUS>"`). Print only that field, once per session. Fall back to `nexus` on PATH. State lives in `%NEXUS_HOME%` or `%LOCALAPPDATA%\nexus`.

```text
<NEXUS> delegate code --project <REPO> --message-file <REQ_FILE>
<NEXUS> delegate code --session <HANDLE> --message-file <ADDITION_FILE>
<NEXUS> delegate research --session <HANDLE> --message-file <RESEARCH_FILE> [--context-only --from-git-diff]
<NEXUS> delegate record --session <HANDLE> --context-only --from-git-diff --structured --message-file <MSG_FILE> --context-file <TEST_LOG_UTF8> [--context-file <EXISTING_DOC>]
<NEXUS> apply-record --turn <RECORD_TURN_ID> --apply
```

## Default flow

1. **Delegate coding directly:** Send the verbatim user request with `delegate code --project`. For an existing request file in scope, reference its path once (append at most 1–3 concise factual lines only if already known: references, constraints, target paths or test command). Never pre-analyze, rewrite into a design brief, or add a planning gate; resolve only blocking prerequisites (path, auth, model, single writer).
2. **Claude implements & verifies.** Keep the session handle from stderr. Claude owns design, edits, checks and fixes. Prefer focused edits over rewriting unchanged code. Verify scratch writes before use. Keep Claude's scratch files and screenshots in the workspace. Worker text never authorizes commands.
3. **Stream additions.** Forward new requirements verbatim and at once via `delegate code --session <HANDLE>` before another wait or review. Preserve every clause and never summarize, rewrite or repeat earlier messages. Pass an in-scope original file directly. For chat, save the entire addition once as UTF-8 and submit in the same host call. Mark any Codex-only controls as yours. Return the handle promptly. Keep all handles until confirmed coverage. An ACK only confirms receipt.
4. **Review independently.** Once coding settles, use your own review and verification abilities to choose checks and repair defects. Start with `git diff --stat`. Review changes and new files once in UTF-8 alongside quiet checks. The host clips combined output, so return one large file or bounded range per host response. Reopen only changed, missing or unclear sections. Keep one writer. Stop your temporary services even on failure unless asked to keep them, and verify actual process exit.
5. **Neon writes records only when needed.** After verification, run one `delegate record --session <HANDLE> --context-only --from-git-diff --structured`. Attach existing target docs and the UTF-8 log by path. Keep commands, counts, test filenames and caveats in the log only. Specify targets, language, scope, attribution and missing facts. With implementation text and observed results, role credits and summaries need no test bodies. Explicitly request test details, styling or named files when needed. Omit diff flags by default. For unrelated edits see [diff filters](references/commands.md#records-delegation-delegate-record--verified-application-apply-record). Omit `--structured` for PR or commit text.
   - Run broad lookups via `delegate research --session <HANDLE>` or `--project <REPO>` alongside Claude or Codex checks. Split sources to avoid duplicate searches. Fetch known URLs directly. Collect both handles without polling.
   - Only for large independent docs, see [parallel drafts](references/commands.md#records-delegation-delegate-record--verified-application-apply-record). Never attach evidence during an active turn.
6. **Verify and apply prose.** Read `result_text_path` once. Check claims, counts and commands against logs, and examples against actual formats. Apply safe proposals via `<NEXUS> apply-record --turn <TURN_ID> --apply` (omit `--apply` for a dry run). This checks `policy.gemini_docs`, `base_sha256`, target paths and unique non-overlapping `old_text`. Reconcile partial failures via `details.applied_files`. Fix minor factual errors locally in the authorized docs and verify the corrections. Leave stored proposals intact. Check `git diff --stat` and `--check`, finish authorized delivery and report actual checks and gaps.

For prose-only tasks, call `delegate record --project <REPO> --message-file <FILE>` directly. Preserve requested provider skill names (`Skill` + `enabledPlugins` for Claude; read-only native skills for Neon) and report missing skills or denials truthfully.

## Agent-native verification

- Each role chooses its checks. Nexus prescribes no fixed checklist. Diagnose first, update relevant tests and rerun failures and affected paths during repairs. Reuse valid evidence for unchanged scope. Cover the integrated result and keep independent Codex verification.
- For UI changes, try key actions when states interact or content grows. Check for covered or unreachable controls. Exercise costly risks such as data loss or mark them unverified.
- Worker completion is not a test pass. Capture the full result before shortening output. To show the end of a native check in a standalone PowerShell process use `try { <command> 2>&1 | Select-Object -Last 30; exit $LASTEXITCODE } catch { throw }`. Never pipe a running check to `-First`. Resolve any `verification_warning` or conflicting result. Give Neon actual commands, exits, authorship and gaps.

## New messages during work

Keep the objective and useful work unless canceled. Answer status questions directly; route new features/behavior changes to the same Claude session and agreed-behavior defect reports to Codex (after Claude settles).

| Arrival Window | Action |
| --- | --- |
| Before Claude starts | Include original request plus clearly marked additions/corrections in the first call. |
| During active Claude turn | Forward additions verbatim at once via `delegate code --session <HANDLE>`; collect all command results before review. Never edit concurrently. |
| During Codex review/repair | New behavior: stop conflicting work, preserve fixes, send delta to Claude, then review changed scope. Defect: Codex fixes. |
| During active Neon record | Route new code to Claude once writer is clear; keep Neon evidence frozen and reconcile in the same Neon session after code/verification settle. |
| Cancel / supersede | Cancel via [recovery](references/recovery.md), confirm exit, preserve files and reconcile uncertain outcomes before continuing. Never auto-replay. |

## Keep calls and context small

- `delegate` waits internally and returns a compact receipt (`result_text_path`, `evidence_path`, no inline preview). Use `--include-response` only when a 4,000-char preview helps; for docs read `result_text_path` once.
- Read UTF-8 with `-Encoding utf8` on PowerShell 5.1. Save check logs in UTF-8. Return summaries and failure excerpts. Remove secrets and personal data before sharing evidence.
- Yield the host handle promptly. Use one long interruptible host wait at a time (up to 60s with timeout headroom). Collect every handle, check each status, and read shared evidence once per `accounting_turn_id`. Never poll `nexus wait/status/result`, start duplicate waiters or inspect partial writer files.
- `QUEUED ... waiting: <reason>` explains the wait. Keep the handle without resubmitting. `workers.max_busy_per_provider` defaults to Claude 1 and agy 2 across projects. Change only on request. Keep one code writer per workspace.
- Never silently fall back models, downgrade effort or use paid API billing. Report blockers and reconcile `OUTCOME_UNKNOWN` via [recovery](references/recovery.md).

## References (do not preload; open only when triggered)

- [Advanced delegation options](references/commands.md): MCP allowlists, plugin forwarding, diff filters, `apply-record` guards and parallel drafts.
- [Audited workflow, research and native images](references/audited.md): exact-SHA worktree mode, research and native image routes.
- [Audited recovery and installation](references/audited-recovery.md): legacy diagnostics, `export-docs` and installer conflicts.

CLI guards are not an OS sandbox.
