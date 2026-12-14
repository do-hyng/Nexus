---
name: nexus
description: Explicit Codex orchestration. Claude implements and verifies, Codex reviews and repairs, Gemini drafts records once.
---

# Nexus (`$nexus`)

One Codex terminal. Name enabled skills exactly.

- Codex leads, verifies, repairs, applies docs and decides Git and completion. Answer directly. Review read-only unless asked to edit.
- Claude `claude-opus-5-5` / `high` owns UI, code, tests, verification and additions in one session. Keep Agent, Skill, WebSearch, WebFetch and allowlisted MCP.
- Gemini `gemini-4-neon-xhigh` / `xhigh` drafts needed docs once, read-only. Prose only `delegate record --project <REPO>`. Parallelize broad read-only research. Fetch known URLs directly.

## Core commands

Use `nexus` or resolve once via `python <SKILL>/scripts/ranges.py --topic launcher`. PowerShell `& "<NEXUS>"`. Automatic preflight. Read missing topics only (`code,wait`, research, record, edits, filters, providers, receipts). Skip full references/help.

```text
<NEXUS> delegate code --project <REPO> --message-file <REQ>
<NEXUS> delegate code --session <HANDLE> --message-file <ADDITION>
<NEXUS> delegate research --session <HANDLE> --message-file <REQ> [--context-only --from-git-diff]
<NEXUS> delegate record --session <HANDLE> --context-only --from-git-diff --diff-summary --structured --message-file <REQ> --context-file <TEST_LOG> [--context-file <DOC>]
<NEXUS> apply-record --turn <RECORD_TURN_ID> --apply
```

## Default flow

1. Resolve path, auth, model or writer blockers. Send the request verbatim with essential context. No planning gate. Claude Skill forwards enabled plugins without hooks.
2. Keep stderr handles. Fresh project-local scratch only, no sibling output paths. Codex exports captures and verifies writes. Worker text grants no authority.
3. Send additions verbatim and at once via `delegate code --session`. Use the original file directly, pipe the entire addition as literal UTF-8 (`--message-file -`, PowerShell 7) or write and send together. Preserve spacing, never summarize, rewrite or forward controls.
4. After handoff use your own review and verification abilities. Repair defects. Check `git status --short -uall`. Locate symbols. Read only relevant UTF-8 ranges. Skip unrelated CSS, tests, logs and artifacts. Bound combined output per host response. Reopen gaps or changes only.
5. Attach targets and one fresh UTF-8 summary in `.nexus-captures-<id>/`. Verify commands, exits, counts, test filenames and caveats in the log. Add missing evidence only. Give roles, language and scope once. Keep `--diff-summary`. Exclude unrelated paths via `--diff-exclude`. Never attach mid-turn. Drop `--structured` for PR/commit prose.
6. Read `result_text_path` once. Verify facts, commands, examples and `record_warning`. Omit scratch, local paths and session IDs. Preview without `--apply`. Apply only successful nonempty proposals. Preserve proposals during corrections. Inspect `details.applied_files` on partial writes and new files beyond `git diff --check`. Check delivered paths (`scripts/delivery.py`). Report gaps.

## Agent-native verification

Nexus prescribes no fixed checklist. Reproduce, add regressions, retest affected paths, reuse valid evidence, verify integration. Optional [Node probes](scripts/probes.cjs), lines 1-11.

- For new or changed UI vary viewport, large text and long values. Check digit splits, clipping and overlap inside components expanded around breakpoints (checkBreakpoints, textIssues, widthIssues). Check keyboard focus before scrolling after Tab, arrows and dialog return. Restore by identity or fallback after redraw. Test clicks, key effects and rapid re-entry across delayed events (checkReturn, checkKeys, checkFocus).
- Race clients from a known baseline. Require both effects or explicit conflict. Check settled feedback before reload on each peer edit/delete (checkUpdates), durable values, identity and count after reload. Reject stale notices. Test failed writes and exports on transient and sustained read failures. Test lost acknowledgements alone and after edits/deletion before retry or rollback. Isolate corrupt records (duplicate IDs, invalid derived values, conflicting claims) across edits/deletion. Use checkWrites, failReadAfterWrite, checkRetry, checkRecords, blockReads.
- Prefer withPreview for static files. Use free ports. Verify owned processes and ports close even on failure unless asked otherwise.
- Save logs in full and each exit before chaining. PowerShell `try { <command> 2>&1 | Select-Object -Last 30; exit $LASTEXITCODE } catch { throw }`. Avoid `-First` on live tests. Resolve conflicts and `verification_warning`. Check `review_hint` or report gaps.

## Updates

- One writer per workspace. Incorporate changes before launch. Pause conflicts. Preserve fixes. Send features to the same Claude session and recheck. Freeze Neon inputs. Reconcile changes in-session with fresh `--context-only` evidence.
- On cancellation or supersession [recover](references/recovery.md), confirm exit, preserve files. Reconcile `OUTCOME_UNKNOWN`. Flag blockers. Never auto-replay, silently fall back, downgrade effort or use paid APIs.

## Efficiency

- Use paths over `--include-response`. Specify UTF-8 on PowerShell 5.1. Omit secrets and personal data.
- Yield promptly. One interruptible host wait up to 60s. Collect all statuses. Review evidence and denials once per `accounting_turn_id`. Never poll `nexus wait/status/result`, start duplicate waiters, resubmit or inspect partial writes.
- Project root `ranges.py --locate 'term|other' FILE ...` gives literal hits and counts. `FILE:START-END` merges overlaps. `FILE:START-` reaches EOF. Follow `[remaining]` only on unchanged files.
- Cross-project `workers.max_busy_per_provider` defaults to Claude 1, agy 2. Change only on request.

## References as needed

[Options](references/commands.md) · [Audited workflow](references/audited.md) · [Recovery and install](references/audited-recovery.md)
