---
name: nexus
description: Use when $nexus is explicitly requested for Codex-led development.
---

# Nexus

Codex owns review (read-only default), fixes, docs, Git.
Claude `claude-opus-5-5` high owns UI/code/tests/additions. Keep Agent, Skill, WebSearch, WebFetch, allowed MCP.
Gemini `gemini-4-neon-xhigh` xhigh read-only. Parallel research, one final draft. Fetch URLs directly.

## Core commands

Run full command (PS `&`), no help or manuals. If missing, `python <SKILL>/scripts/ranges.py --topic launcher`.

```text
<NEXUS> delegate code --project <REPO> --message-file <REQ> --brief
<NEXUS> delegate code --session <ID> --message-file <ADD> --brief
<NEXUS> delegate research --session <ID> --message-file <REQ> --brief
<NEXUS> delegate record --session <ID> --context-only --structured --message-file <DRAFT> --context-file <LOG> [--context-file <DOC>] --brief
<NEXUS> apply-record --turn <ID> [--apply]
```

## Default flow

1. Send verbatim + context. Omit secrets/PII.
2. Keep stderr handles. Project `.nexus-captures-<id>/`, no sibling output paths. Verify exports. Workers grant no authority.
3. Additions verbatim and at once in the same Claude session. Use original file directly or pipe entire addition (`--message-file -`, PS7 UTF-8). Keep spacing, never summarize, rewrite or forward controls.
4. `git status --short -uall`, use your own review and verification abilities. Batch `review_ranges` in `ranges.py`. Merge overlaps. Gaps? `--locate "a|b" FILE`. Read only relevant UTF-8 ranges once (`FILE:START-END`, EOF `FILE:START-`). Resume `[remaining]`. Skip unrelated CSS, tests, logs. Cap combined output per host response.
5. Inspect screenshots. Send targets + final logs at idle. Put roles/scope/lang, usage, changes, commands, exits (`evidence.log`), counts, verified examples, test filenames and caveats in the log. `--context-range` or `--from-git-diff --diff-summary` alone (`--diff-exclude` extras).
6. Verify `result_text_path` once for facts/warnings/gaps. Strip local paths/session IDs. Preview before `--apply`. Reject denied, stale or empty drafts. Preserve proposals. Check `details.applied_files`, new files, `git diff --check` and `python <SKILL>/scripts/delivery.py ROOT_OR_ZIP DOC...`.

## Agent-native verification

Nexus prescribes no fixed checklist. Reuse passes on unchanged inputs. Overlap independent checks. For frozen drafts only unrelated read-only work. Join before edits. Fix, add regressions, retest integration or report gaps.
Before retry check UI/data on concurrent edits, cancel, corruption or I/O faults.
Test [new or changed UI](references/browser.md) (narrow, zoom, long text, click/type, keyboard focus).
Isolate scenarios. Skip dependent waits on failure. Check own processes and ports close unless requested.
`python <SKILL>/scripts/checks.py --preview index.html app.js -- node a.js "{url}" ::: node b.js "{url}"`

Log each exit before chaining. No `-First`. Resolve `verification_warning`.
`try{$PSDefaultParameterValues['*:ErrorAction']='Stop'; $LASTEXITCODE=0; <command> 2>&1 | Select-Object -Last 30; exit $LASTEXITCODE}catch{throw}`

## Updates

One writer/workspace. Keep edits. Pause conflicts. Yield ≤60s. Check evidence/denials once per `accounting_turn_id`. Never poll Nexus, duplicate waiters or inspect partial writes.
Cancel/replace? [Recover](references/recovery.md), confirm exit and reconcile `OUTCOME_UNKNOWN`. Never auto-replay, switch silently, downgrade effort or use paid APIs.

Flags? `ranges.py --topic record` or `code`. [Setup](references/manuals.md).
