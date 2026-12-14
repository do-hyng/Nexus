# Default delegation commands

Use the [core commands](../SKILL.md#core-commands) from the visible Codex terminal. Put global options first, e.g. `nexus --state-root <PATH> delegate code ...`.

## Coding delegation (`delegate code`)

- Send the request verbatim via `code --project`. Add only essential facts or paths. Use native Write/Edit per file. Keep file bodies out of shell batches. Patch failures in place. Reuse scripts and display only failures and counts. Run the matching scratch guard only after a successful write. Skip dependent checks on failure. Keep independent work parallel. Preserve complete logs.
- Send additions unchanged via `delegate code --session <SESSION> --message-file <FILE>` (4 MiB). For literal UTF-8 chat use `--message-file -` on PowerShell 7. Use files for 5.1, exact newlines or here-string delimiters. Keep host controls separate.
- Collect every handle. Review all shared requests once per `accounting_turn_id`. Inspect only the indicated denial fields in `evidence_path`. `PASS_WITH_DENIALS` exits nonzero. Never assume test success or resend. No stash, reset or commit.
- Resolve `verification_warning` independently. Save full logs and each `$LASTEXITCODE` before chaining. Return the saved code. See `--topic providers` for permissions and `--topic receipts` for timing and previews.

## Parallel read-only research (`delegate research`)

- Dedicated read-only `gemini-research` Antigravity session. Allows `read_url`, workspace/evidence reads and read-only native skills. Hard-denies `write_file`, `command`, `execute_url` and `mcp`.
- On Windows only Nexus checks and workers set `AGY_CLI_DISABLE_AUTO_UPDATE=true` to avoid an update console. Direct launches keep user settings.
- Run alongside Claude, Codex checks or docs in another handle. Collect both without polling. Default agy concurrency is 2.
- Use native read-only subagents for broad lookups. Return one concise cited brief.
- Freeze inputs with `--context-only` plus `--from-git-diff` or `--context-file`.

## Records delegation (`delegate record`) & verified application (`apply-record`)

- After verification use `delegate record --session <SESSION> --context-only --from-git-diff --diff-summary --structured` once. Prose alone uses `delegate record --project <REPO>`. Drop `--structured` for PR/commit prose.
- Attach targets and one fresh `.nexus-captures-<id>/` summary via `--context-file` (UTF-8 or BOM-marked UTF-16). Give commands, exits, pass/failure counts, examples and gaps once. Add missing evidence only. Keep automatic selection (`--topic filters`).
- Wait for idle. Keep the mode. Follow-ups need fresh snapshots. Verify examples, commands and `record_warning`. Preview `apply-record --turn <ID>` before `--apply`. Never apply denied or empty output or auto-replay. See `--topic edits`.

## Provider setup

- Default `claude.delegate_tools`: `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `PowerShell`, `Skill`, `Agent`, `WebSearch`, `WebFetch`.
  - Init accepts `Agent` and its alias `Task` only when explicitly enabled.
  - Only Claude children get `CLAUDE_CODE_SUBAGENT_MODEL` and `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1`. Claude Code selects the WebSearch background model. See `web_search` for counts and models. Only matching completed searches with first-party usage qualify. Other model mismatches (including assistant, subagents and WebFetch) trigger `FAIL_MODEL`.
  - `Skill` forwards only `enabledPlugins` from `claude.user_settings_path` (`~/.claude/settings.json`). Hooks stay disabled (`disableAllHooks: true`).
  - `--strict-mcp-config` permits only servers listed under `claude.delegate_mcp_servers` in `<state_root>/config.json` (default `{}`) and their `mcp__<server>__*` tools.
  - Audited tasks continue to use file-only `claude.tools` and the audited `nexus` MCP server.

## Receipt and response size

- Joined additions share evidence. `delivery_ms` gives `submit_to_send` and `send_to_start` (locally observed CLI start or `null`). Busy batches can delay start.
- `review_hint` suggests rapid reopening or checking notices and focus after peer changes. Report gaps.
- Compact code receipts include `capture_files_count` in `changed_files_count`. Verified joins can point to `changed_files_from` or `denials_from`. In `evidence_path`, `post.changed_files` is the total and `post.changed` lists up to 200 paths. Compare Git with the baseline.
- Working tree and index changes are checked (`INDEX_CHANGED`). No stash, reset, commit or extra worktree.
- JSON receipts default to `response_included: false`. Read `result_text_path` once for docs. Optional previews cap text at 4,000 characters.
- `PASS` confirms response completion only. See [verification](../SKILL.md#agent-native-verification) and [new messages](../SKILL.md#new-messages-during-work).

## Evidence options

- `--structured` uses `agy --json-schema <record_proposal.schema.json>`. Format switches refresh the contract. Resolve `record_warning` and remove local paths and session IDs.
- `--from-git-diff` freezes UTF-8 status, stats, hunks and untracked text in read-only `record-context/`. Excludes Git and secret paths including `credentials.json`, `secrets.json`, `.npmrc` and `.pypirc`. Binary scans continue in 64 KiB chunks beyond text limits. Oversized text fails closed. Literal Git batches handle `[id].ts` and file/directory swaps. Stats sum across batches. Renames count as deletion plus addition.
- For automatic summaries attach actual outcomes (`exit 0`, `2 passed`, `1 failed`) in `.txt`, `.log`, `.out` or `.tap`. This affects size only. With implementation evidence, secondary style and test bodies can be omitted. Roles, metrics and command arguments alone need no source. Request styling, test code, procedures, per-case results or specific files for details.
  - `--diff-summary` retains automatic selection within filters. Repeat `--diff-path <GLOB>` for scope or `--diff-exclude <GLOB>` to exclude. Exact includes retain bodies. Exclusions win. Status includes omissions, line stats cover retained files.
  - Unfiltered records select automatically. For manual scope use filters without `--diff-summary`. Reserve `--diff-path "**"` for **all** eligible bodies. Research is manual.
  - Automatic selection counts untracked files in the attached result's root `.nexus-captures-<id>/` (letters, digits, hyphens, underscores). It skips those bodies, untracked dependency/cache trees, source maps and common binaries before opening. Tracked edits and explicit attachments remain.
  - New multiline logs contained in one attachment may use path, SHA-256 and attachment position. Only CRLF/LF and final newline may differ. Distinct outcomes, fragments, single statuses, tracked edits and explicitly named logs keep bodies.
  - `--diff-stat-only` omits all hunks and bodies. Use with verified evidence, without filters or `--diff-summary`.
- Repeat `--context-file` for logs and targets. Including the diff, attach up to 16 files, 1 MiB each, 4 MiB total UTF-8. Oversized, binary or protected inputs fail closed.
- `--context-only` restricts reads to staged snapshots. Follow up in the same mode and session with fresh input. Never replay automatically.
- For large independent docs, one optional frozen draft after Claude finishes may mark Codex checks pending. Reconcile once if final facts change. No attachments with active turns or workers (`CONTEXT_IN_FLIGHT`).
- `covered_by` includes the whole log (1-based). `mentions` only cites it.
- Identical inputs share a snapshot per turn with distinct source hashes. Diffs reference attached new documents and retain existing edits.
- Read needed inclusive ranges once. Resume at the first unread line. Local manifests keep both hashes. Frozen prompts omit duplicate hashes, synthetic diff origins and labeled capture paths.

## Targeted prose corrections

- In the final folder or ZIP, `python <SKILL>/scripts/delivery.py ROOT_OR_ZIP README.md docs/CHECKS.md` checks inline links and literal script paths without execution. Issues use 1-based document and line numbers. Verify dynamic commands separately.

Neon emits ONE `` ```json `` block (`protocol: "nexus/1"`, `kind: "record_proposal"`) listing changed documentation files only:

- **New file or major rewrite:** `{"path": "docs/WORKLOG.md", "base_sha256": "absent", "content": "..."}`
- **Small edit to an existing file:** `{"path": "README.md", "base_sha256": "<64-hex>", "replacements": [{"old_text": "<unique context>", "new_text": "<replacement>"}]}`

Verify `result_text_path`, examples, fields and values against code and logs. Preserve the proposal. Apply only reviewed safe edits and verify local corrections.

```text
nexus apply-record --turn <RECORD_TURN_ID>           # dry-run validation plan
nexus apply-record --turn <RECORD_TURN_ID> --apply   # atomic verified write
```

`apply-record` enforces `policy.gemini_docs`, rejects duplicates, case collisions, invalid parents, conflicting paths and active or unreconciled writers. Each `old_text` must match once without overlap. Existing targets need `base_sha256` or a staged snapshot (`BASE_REQUIRED`). Attach targets with `--context-file`.

Live SHA-256 must match supplied bases and snapshots (`TARGET_MODIFIED`). A missing snapshotted target cannot use `"absent"`. Rechecks precede each replacement, including Windows lock retries. New files sync locally and publish only while absent. External editors share no lock.

Upfront failure writes nothing. Writes are atomic per file. On conflicts or `RECORD_IO_ERROR` inspect `details.path` and `details.applied_files`. Keep completed writes and reconcile the remainder.

## Waiting and continuation

- Default delegation needs no audited workflow commands.
- Wait on the returned handle in bounded increments up to 60s. Leave headroom (e.g. 60,000 ms yield for a 50,000 ms inner wait). Never poll `nexus wait/status/result`, duplicate waiters or inspect partial writes.
- Diagnose via `nexus status --task <SESSION>`, `nexus logs --task <SESSION>` or [recovery](recovery.md). See [audited routes](audited.md) for exact-SHA, research and native images.
