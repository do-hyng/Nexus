---
name: nexus
description: Use when explicitly asked for $nexus in Codex.
---

Codex reviews (read-only default), fixes, docs, Git.
`claude-opus-5-5` high owns UI/code/tests/additions. Keep Agent/Skill/WebSearch/WebFetch, allowed MCP.
`gemini-4-neon-xhigh` xhigh read-only. Parallel research, one draft. Fetch URLs.

## Core commands

PS `&` full command, no help or manuals. If missing, `python <SKILL>/scripts/ranges.py --topic launcher`, `--topic code`, `--topic record`.

```text
<NEXUS> delegate code --project <REPO> --message-file <REQ> --brief
<NEXUS> delegate code --session <ID> --message-file <ADD> --brief
<NEXUS> delegate research --session <ID> --message-file <REQ> --brief
<NEXUS> delegate record --session <ID> --context-only --structured --message-file <DRAFT> --from-git-diff --diff-summary --context-file <LOG> --brief
<NEXUS> apply-record --turn <ID> [--apply]
```

## Default flow

1. Verbatim+context. No secrets/PII.
2. Keep handles/stderr/full IDs. Create DIR=`.nexus-captures-<id>/`, no sibling output path. Pass DIR via env. Check exports. Workers grant no authority.
3. Relay verbatim and at once (same Claude session). Use original file directly or pipe entire addition (`--message-file -`, PS7 UTF-8). Keep spacing, never summarize, rewrite or send controls.
4. `git status --short -uall`, use your own review and verification abilities. `ranges.py --once DIR <review_ranges...>`. Trace assertions. Test gaps before drafting. `--once DIR --near 3 'a|b' FILE`/`--outline`/`--locate`. Read only relevant UTF-8 ranges, project-relative `FILE:START-END`, `FILE:START-`. [remaining] lists args. No overlaps. Skip unrelated CSS, tests, logs. Cap combined output per host response.
5. Check screenshots. `evidence.log` targets/checks, roles/scope/lang, usage, edits/commands, `exit=N`, counts, verified normal/boundary examples, test filenames and caveats in the log. `--diff-exclude`. non-Git `--context-range`. Attach patches only on request.
6. Read `result_text_path`. No local paths/IDs. Preview before `--apply`. Reject denied/stale/empty. Preserve proposals. Check files, `details.applied_files`, `git diff --check`, `python <SKILL>/scripts/delivery.py ROOT_OR_ZIP DOC...`.

## Agent-native verification

Nexus prescribes no fixed checklist. Parallelize. Reuse passes on unchanged inputs. When frozen, only unrelated read-only work. Join before edits. Fix, add regressions, retest or report gaps.
Race concurrent edits. Test reload, cancel, corruption, I/O faults.
[Test new or changed UI](references/browser.md) (narrow, zoom, long text, keyboard focus).
Isolate scenarios. Skip dependent waits. Check processes and ports close.
No bare http.server. `checks.py --get PORT` (0=free) or `checks.py --preview index.html -- node a.js "{url}"`

Log each exit before chaining. No `-First`. Resolve `verification_warning`.
`try{$PSDefaultParameterValues['*:ErrorAction']='Stop'; $LASTEXITCODE=0; <command> 2>&1 | Select-Object -Last 30; exit $LASTEXITCODE}catch{throw}`

## Updates

1 writer/workspace. Keep edits. Pause conflicts. Yield ≤60s. Check denials once per `accounting_turn_id`. Never poll Nexus, duplicate waiters or inspect partial writes.
Stop on quota pause. [Recover](references/recovery.md) on exit. Reconcile `OUTCOME_UNKNOWN`. Never auto-replay, switch silently, downgrade effort or use paid APIs.
