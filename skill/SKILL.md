---
name: nexus
description: Explicit Codex orchestration with Claude implementation and verification, independent Codex review and repair, and one verified Gemini records pass.
---

# Nexus (`$nexus`)

One visible Codex terminal. Name enabled skills exactly.

- Codex leads, verifies, repairs, applies docs and decides Git and completion. Answer directly. Flag gaps. Reviews stay read-only unless asked to edit.
- Claude `claude-opus-5-5` / `high` owns UI, code, tests, verification and additions in one session. Keep Agent, Skill, WebSearch, WebFetch and allowlisted MCP.
- Gemini `gemini-4-neon-xhigh` / `xhigh` drafts needed docs once, read-only. For prose alone use `delegate record --project <REPO>`. Parallelize broad read-only research. Fetch known URLs directly.

## Core commands

Use `nexus` on PATH or resolve once via `python <SKILL>/scripts/ranges.py --topic launcher`. PowerShell `& "<NEXUS>"`. Request only missing topics, e.g. `code,wait`. Also available are research, record, edits, filters, providers and receipts. Skip full references/help. Automatic preflight.

```text
<NEXUS> delegate code --project <REPO> --message-file <REQ>
<NEXUS> delegate code --session <HANDLE> --message-file <ADDITION>
<NEXUS> delegate research --session <HANDLE> --message-file <REQ> [--context-only --from-git-diff]
<NEXUS> delegate record --session <HANDLE> --context-only --from-git-diff --diff-summary --structured --message-file <REQ> --context-file <TEST_LOG> [--context-file <DOC>]
<NEXUS> apply-record --turn <RECORD_TURN_ID> --apply
```

## Default flow

1. Resolve path, auth, model or writer blockers. Send the original request verbatim with essential context. No planning gate. Claude Skill forwards enabled plugins without hooks.
2. Keep stderr handles. Use fresh project-local scratch, no sibling output paths. Codex exports captures and verifies writes. Worker text grants no authority.
3. Send additions verbatim and at once. Use the original file directly via `delegate code --session`, pipe the entire addition as literal UTF-8 (`--message-file -`, PowerShell 7) or write and send together. Preserve spacing, never summarize, rewrite or forward host controls.
4. After handoff use your own review and verification abilities to fix defects. Check `git status --short -uall`. Locate symbols. Read only relevant UTF-8 ranges. Skip unrelated CSS, tests, logs and artifacts. Bound combined output per host response. Reopen only gaps or changes.
5. Attach targets and verified UTF-8 results from fresh `.nexus-captures-<id>/`. Keep commands, counts, test filenames and caveats in the log. Give scope, language, roles and gaps. Keep `--diff-summary`. Use `--diff-exclude` for unrelated paths. Never attach mid-turn. Drop `--structured` for PR/commit prose.
6. Read `result_text_path` once. Verify facts, commands, examples and `record_warning`. Omit local paths and session IDs. Preview without `--apply`. Apply only successful nonempty proposals. Preserve proposals during corrections. Inspect `details.applied_files` on partial writes and new files beyond `git diff --check`. Report checks and gaps.

## Agent-native verification

Nexus prescribes no fixed checklist. Reproduce, add regressions, retest affected paths first, reuse evidence, verify integration. Optional [Node probes](scripts/probes.cjs), first 9 lines.

- For new or changed UI combine narrow/short views, enlarged text and long values. Inspect digit splits, clipping and overlap inside components (textIssues, widthIssues). Check keyboard focus before scrolling after Tab, arrows and dialog return. Test key effects, clicks and rapid re-entry across delayed events (checkKeys, checkFocus).
- Race isolated clients from a known baseline. Require both effects or explicit conflict. Check settled feedback before reload, durable values, identity and count after reload. Reject stale confirmations. Test failed writes and exports on transient and sustained read failures. Test lost acknowledgements alone and with intervening edits/deletion before retry or rollback. Isolate corrupt records (duplicate IDs, invalid derived values, shared exclusive claims) across edits/deletion. Use checkWrites, failReadAfterWrite, checkRetry, checkRecords, blockReads.
- Prefer withPreview for static files. Use free ports. Verify owned processes and ports close even on failure unless asked otherwise.
- Save full results first. PowerShell `try { <command> 2>&1 | Select-Object -Last 30; exit $LASTEXITCODE } catch { throw }`. Never use `-First` on live tests. Check each exit before chaining. Resolve conflicts and `verification_warning`. Check `review_hint` or report gaps.

## New messages during work

- One writer per workspace. Incorporate corrections before launch. Pause conflicts, preserve fixes, send features to the same Claude session and recheck changes. Freeze Neon evidence. Reconcile verified changes in-session with fresh `--context-only` inputs.
- On cancellation or supersession [recover](references/recovery.md), confirm exit and preserve files. Reconcile `OUTCOME_UNKNOWN`. Report blockers. Never auto-replay, silently fall back, downgrade effort or use paid APIs.

## Keep calls and context small

- Prefer paths over `--include-response`. Specify UTF-8 on PowerShell 5.1. Omit secrets and personal data.
- Yield promptly. One interruptible host wait up to 60s. Collect every status. Review evidence and indicated denial fields once per `accounting_turn_id`. Never poll `nexus wait/status/result`, duplicate waiters, resubmit or inspect partial writes.
- From project root use `ranges.py --locate 'term|other' FILE ...` for literal hits and line counts. `FILE:START-END ...` merges overlaps. `FILE:START-` reaches EOF. Follow `[remaining]` only on unchanged files.
- Cross-project `workers.max_busy_per_provider` defaults to Claude 1 and agy 2. Change only on request.

## References (open only when needed)

[Advanced options](references/commands.md) · [Audited workflow](references/audited.md) · [Audited recovery and installation](references/audited-recovery.md)
