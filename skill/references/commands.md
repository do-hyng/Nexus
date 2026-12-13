# Default delegation commands

Run from the visible Codex terminal. Global options precede the subcommand:

```text
nexus [--state-root <PATH>] <command> ...
nexus delegate code --project <REPO_PATH> --message-file <REQUEST_FILE>
nexus delegate code --session <SESSION> --message-file <ADDITION_FILE>
nexus delegate research --session <SESSION> --message-file <RESEARCH_FILE> [--context-only --from-git-diff]
nexus delegate record --session <SESSION> --context-only --from-git-diff --diff-summary --structured --message-file <INSTRUCTIONS_FILE> --context-file <TEST_LOG_UTF8> [--context-file <TARGET_DOC>]
nexus apply-record --turn <RECORD_TURN_ID> [--apply]
```

## Coding delegation (`delegate code`)

- Send the original request verbatim with `code --project` (plus at most 1–3 concise factual lines for supplied references, known constraints, target paths or existing test command; no design brief).
- For large scripts or code, use one native Write/Edit per file and short shell commands. Optional scratch checks get fresh paths under the working directory. Use the matching Bash or PowerShell guard after Write succeeds. A failed write blocks the dependent check only. Existing tools, independent subagents and concurrent research remain available.
- Default `claude.delegate_tools`: `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `PowerShell`, `Skill`, `Agent`, `WebSearch`, `WebFetch`.
  - Init verification recognizes `Agent` and the CLI alias `Task` only when either is explicitly enabled; other tool restrictions remain enforced.
  - Nexus pins Claude subagents in the Claude child only (`CLAUDE_CODE_SUBAGENT_MODEL`, `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1`). Claude Code selects the WebSearch background model. Check the receipt's `web_search` for models and counts. Only matching completed searches with first-party usage qualify. Other unexpected models trigger `FAIL_MODEL`, including on assistant, subagent and WebFetch work.
  - With `Skill` enabled, only `enabledPlugins` from `claude.user_settings_path` (`~/.claude/settings.json`) is forwarded; hooks stay disabled (`disableAllHooks: true`).
  - Strict MCP (`--strict-mcp-config`) stays enabled. Optional explicit MCP servers may be allowlisted in `<state_root>/config.json` under `claude.delegate_mcp_servers` (empty `{}` by default); only allowlisted servers and their `mcp__<server>__*` tools are exposed.
  - Audited tasks continue to use file-only `claude.tools` and the audited `nexus` MCP server.
- Send the original file unchanged via `delegate code --session <SESSION> --message-file <FILE>`. For chat, pipe literal UTF-8 via `--message-file -` in PowerShell 7. Use a file for PowerShell 5.1, embedded here-string delimiters or exact line endings. Keep host controls separate. Maximum 4 MiB.
- Check every handle. Confirmed `joined_to` additions share progress and evidence. Review all covered requests once per `accounting_turn_id`. For joined inputs, `delivery_ms` reports `submit_to_send` and `send_to_start` (first matching Claude CLI `started` event observed locally, otherwise `null`). A busy batch may delay start. Never infer completion or resend.
- `PASS_WITH_DENIALS` still exits nonzero. A shared preview may point to `denials_from` and `evidence_path`. Counts and gate stay visible. Use `--include-response` for the bounded preview.
- A gate never proves test success. Resolve `verification_warning` with independent evidence or rerun affected checks. Redirect full output to a fresh workspace log, save `$LASTEXITCODE` immediately, then summarize and return the saved code.
- Works directly in the existing Git workspace without stashing, resetting, creating worktrees or committing. Post-turn delta verification also inspects Git index staging changes (`INDEX_CHANGED`) alongside working-tree edits without reverting the user's index.

## Parallel read-only research (`delegate research`)

- Runs on a dedicated `gemini-research` Antigravity (`agy`) session with read-only permissions (`read_url` + workspace/evidence read + read-only native skills; `write_file`/`command`/`execute_url`/`mcp` remain hard-denied).
- On Windows, Nexus sets `AGY_CLI_DISABLE_AUTO_UPDATE=true` for its own `agy` checks and workers to avoid launching a separate update console. Direct `agy` launches keep the user’s settings.
- Because `workers.max_busy_per_provider.agy` defaults to `2` and `gemini-research` is strictly read-only, launch `delegate research` in a separate concurrent host execution handle alongside active Claude coding (`delegate code`) or Codex verification/Neon documentation, then collect both handles (no polling).
- For broad multi-file or multi-source lookups, Neon may use Antigravity's native read-only research subagent fan-out, keeping verbose web/repo exploration out of Codex and Claude's main context windows and returning one concise cited brief.
- Supports `--context-only` with `--from-git-diff` / `--context-file` when inspecting frozen snapshots independently of live workspace edits.

## Records delegation (`delegate record`) & verified application (`apply-record`)

- **Default:** For needed docs, after final Codex review and verification run one `delegate record --session <SESSION> --context-only --from-git-diff --structured`. Omit `--structured` for PR or commit prose.
- **`--structured`:** Uses `agy --json-schema <record_proposal.schema.json>` for proposals. Switching formats refreshes the contract. Check `record_warning` and omit local paths and session IDs.
- `--from-git-diff` freezes UTF-8 status, stats, hunks and untracked text in the read-only shared `record-context/` folder. Protected Git and secret paths stay out, including `credentials.json`, `secrets.json`, `.npmrc` and `.pypirc`. Untracked binary detection scans 64 KiB chunks beyond the text limit. Large text fails closed. Literal Git batches protect paths like `[id].ts` and file/directory swaps. Counts are summed and renames appear as deletion plus addition.
- **Record summaries.** Supply an observed result such as `exit 0`, `2 passed` or `1 failed` in a `.txt`, `.log`, `.out` or `.tap` attachment. This controls size only. With real implementation evidence, summaries can skip secondary style and test bodies. Role attribution and measurement methods need no source code. Request styling, test code, procedures, per-case results or specific files to retain details.
  - Use `--diff-summary` to retain automatic selection within path filters. Exact included files keep their bodies. Repeat `--diff-path <GLOB>` to restrict scope and `--diff-exclude <GLOB>` to exclude matches. Exclusions win. Summaries keep status for omitted paths and restrict Git line statistics to retained files.
  - Without filters, selection is automatic. For manual control omit `--diff-summary` and set path filters. Use `--diff-path "**"` only for all eligible bodies. Research uses manual selection.
  - Attach results from a fresh project-root `.nexus-captures-<id>/` (letters, digits, hyphens or underscores). Automatic selection counts untracked files there without sending their contents again. Automatic summaries also skip untracked dependency and cache trees, source maps and common binary formats before opening them. Tracked changes stay visible. Explicit attachments remain available.
  - A new multiline log contained in one attached run can be referenced by path, SHA-256 and attachment position. Only CRLF/LF and the final newline may differ. Keep distinct outcomes, fragments, single status lines and tracked edits. Name an individual log to keep its body.
  - Use `--diff-stat-only` alone with verified evidence to omit all hunks and bodies, including unrelated edits in a shared file. It cannot combine with filters or `--diff-summary`.
- **`--context-file` (repeatable):** Attaches explicit UTF-8 or BOM-marked UTF-16 files (e.g., final test log, target doc(s) being updated). Limits across all attached sources (including `--from-git-diff`): 16 files, 1 MiB per file, 4 MiB total UTF-8; oversized/binary/protected inputs fail closed without truncation.
- **`--context-only`:** Confines Neon to its isolated read-only record directory, staged evidence snapshots and read-only native skills (no live project access). A Neon conversation keeps its initial read mode; do not switch modes mid-session.
- **Optional parallel draft:** For large independent docs only, you may start one `--context-only --from-git-diff` draft after Claude finishes (marking Codex checks pending), then reconcile once after verification only if final facts changed. Never attach evidence while any turn or worker in the session is active (`CONTEXT_IN_FLIGHT`).
- Identical attachments share one snapshot per turn with separate source hashes. Read a shared path only once. Newly added documents already attached in full are referenced from automatic diffs. Existing edits still include their hunks.
- **Prose-only tasks:** Run `delegate record --project <REPO_PATH> --message-file <FILE>` directly without Claude.

### Receipt and response size

- Default stdout returns a compact JSON receipt (`result_text_path`, `evidence_path`, `response_included: false`).
- Opt in to `--include-response` only when a 4,000-char preview is useful; for docs, read `result_text_path` once instead of requesting both preview and full file.
- Provider `PASS` proves only response completion, never test success or approval. See [agent-native verification](../SKILL.md#agent-native-verification) and [new messages during work](../SKILL.md#new-messages-during-work).

## Targeted prose corrections

Neon emits ONE `` ```json `` block (`protocol: "nexus/1"`, `kind: "record_proposal"`) listing changed documentation files only:

- **New file or major rewrite:** `{"path": "docs/WORKLOG.md", "base_sha256": "absent", "content": "..."}`
- **Small edit to an existing file:** `{"path": "README.md", "base_sha256": "<64-hex>", "replacements": [{"old_text": "<unique context>", "new_text": "<replacement>"}]}`

Review `result_text_path` against final code and logs. Check that examples match required fields and supported values. Preserve the stored proposal. Apply only reviewed, safe edits and verify any minor local factual corrections in the target files.

```text
nexus apply-record --turn <RECORD_TURN_ID>           # dry-run validation plan
nexus apply-record --turn <RECORD_TURN_ID> --apply   # atomic verified write
```

`apply-record` enforces `policy.gemini_docs` allow/deny paths, rejects duplicate/case-colliding paths, checks live file SHA-256 against `base_sha256` and any staged evidence snapshot (`TARGET_MODIFIED`, including rejecting `"absent"` when a snapshotted file was renamed or deleted), verifies each `old_text` matches uniquely once without overlap, and refuses while a code writer is active or unreconciled. An existing target without a base hash or a staged snapshot is rejected (`BASE_REQUIRED`); attach that document using `--context-file`.

Before applying, Nexus rejects invalid parent paths and conflicting file/directory proposals. Existing files are checked against their original base immediately before each replacement attempt, including Windows lock retries. New files are written and synced in the destination directory, then published only if the destination is still absent. External editors do not share a lock with Nexus.

A failed upfront check leaves the batch untouched. During application, inspect `details.path` and `details.applied_files` on conflicts or `RECORD_IO_ERROR`. Keep any completed writes and reconcile only the remaining changes. Each file is published atomically. The batch is not a single filesystem transaction.

## Waiting and continuation

- No routine `activate`, `task create`, `wait`, `snapshot`, `review`, `verify`, `decide` or `integrate` calls are needed in default delegation.
- When a host execution tool returns a running handle/cell, wait in bounded increments up to 60s (`yield_time_ms` >= inner wait + headroom, e.g. 60,000 ms for a 50,000 ms inner wait). Do not poll `nexus wait/status/result`, spawn duplicate waiters or inspect partial writer files while Claude is active.
- Diagnostics: `nexus status --task <SESSION>`, `nexus logs --task <SESSION>`, [recovery](recovery.md). Legacy exact-SHA worktree, research and native image routes remain in [audited reference](audited.md).
