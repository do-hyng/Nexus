# Default delegation commands

Run from the visible Codex terminal. Global options precede the subcommand:

```text
nexus [--state-root <PATH>] <command> ...
nexus delegate code --project <REPO_PATH> --message-file <REQUEST_FILE>
nexus delegate code --session <SESSION> --message-file <ADDITION_FILE>
nexus delegate research --session <SESSION> --message-file <RESEARCH_FILE> [--context-only --from-git-diff]
nexus delegate record --session <SESSION> --context-only --from-git-diff --structured [--diff-exclude <GLOB>|--diff-path <GLOB>|--diff-stat-only] --message-file <INSTRUCTIONS_FILE> --context-file <TEST_LOG_UTF8> --context-file <TARGET_DOC>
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
- Forward additions verbatim with `delegate code --session <SESSION> --message-file <ADDITION_FILE>` before waiting again. Pass an in-scope original file directly. For chat, pipe literal UTF-8 with `--message-file -` in PowerShell 7. Keep the message out of command arguments. With non-UTF-8 pipes, PowerShell 5.1 or a here-string delimiter in the message, use a UTF-8 file in the same host call instead. Keep outstanding handles. Keep host-only timing instructions separate. Nexus preserves the decoded input, including indentation and line endings.
- Check each handle. Confirmed `joined_to` additions share periodic progress with the original turn. Review shared evidence once for each `accounting_turn_id`, including all covered requests. Separate responses and new turns still need coverage. For joined inputs, `delivery_ms` reports `submit_to_send` and `send_to_start`. The latter uses the first matching Claude CLI `started` event observed locally. A missing start is `null`. Never infer an edit, completion or a retry from a delay.
- If `verification_warning` reports early PowerShell output selection, check whether it affected a test. Use valid independent evidence or rerun an affected check if needed. For a full log, redirect a native check to a fresh workspace log, save `$LASTEXITCODE` immediately, then summarize the completed file and return the saved code. A provider gate describes delivery and execution, never test success.
- Works directly in the existing Git workspace without stashing, resetting, creating worktrees or committing. Post-turn delta verification also inspects Git index staging changes (`INDEX_CHANGED`) alongside working-tree edits without reverting the user's index.

## Parallel read-only research (`delegate research`)

- Runs on a dedicated `gemini-research` Antigravity (`agy`) session with read-only permissions (`read_url` + workspace/evidence read + read-only native skills; `write_file`/`command`/`execute_url`/`mcp` remain hard-denied).
- On Windows, Nexus sets `AGY_CLI_DISABLE_AUTO_UPDATE=true` for its own `agy` checks and workers to avoid launching a separate update console. Direct `agy` launches keep the user’s settings.
- Because `workers.max_busy_per_provider.agy` defaults to `2` and `gemini-research` is strictly read-only, launch `delegate research` in a separate concurrent host execution handle alongside active Claude coding (`delegate code`) or Codex verification/Neon documentation, then collect both handles (no polling).
- For broad multi-file or multi-source lookups, Neon may use Antigravity's native read-only research subagent fan-out, keeping verbose web/repo exploration out of Codex and Claude's main context windows and returning one concise cited brief.
- Supports `--context-only` with `--from-git-diff` / `--context-file` when inspecting frozen snapshots independently of live workspace edits.

## Records delegation (`delegate record`) & verified application (`apply-record`)

- **Default (token-efficient, highest accuracy):** After Claude implementation, Codex review/repairs and final verification settle, run ONE `delegate record --session <SESSION> --context-only --from-git-diff --structured` call when repo docs/records are needed (omit `--structured` for non-file prose such as commit/PR text). Skip Neon if no prose/docs update is needed.
- **`--structured`:** Passes `agy --json-schema <record_proposal.schema.json>` so Neon emits schema-validated `record_proposal` JSON directly at decode time, eliminating verbose prose wrappers and JSON-parse retry turns.
- **`--from-git-diff`:** Captures one immutable UTF-8 snapshot of `git status`, `git diff --stat`, unified `git diff` (using literal file names such as `[id].ts` and excluding implicit descendants when a file and directory swap places), and untracked text files directly into the task's read-only `shared/record-context/` directory, automatically excluding protected secret/Git paths (including `credentials.json`, `secrets.json`, `.npmrc`, `.pypirc`) and binary files (including >1 MiB untracked binaries before size checks). Counts as valid evidence for `--context-only`.
  - Long lists are split into literal path batches. Statistics are summed across batches, with renames reported as deletions and additions. Untracked binary detection continues in 64 KiB chunks beyond the text size limit.
  - For `record`, the runtime looks for results such as `exit 0`, `2 passed` or `1 failed` in `.txt`, `.log`, `.out` or `.tap` evidence. This only controls snapshot size. It never proves a pass. With real implementation changes and a recognized log, summaries and role credits retain the log, paths and available statistics. Request test code, procedures, per-case results, styling or specific files to keep those bodies. Explicit diff flags take precedence. Use `--diff-path "**"` only if all eligible bodies are required. For unrelated changes in one file use `--diff-stat-only` with verified evidence. `research` uses the caller’s selection.
  - Attribution such as "Claude wrote the test code and inspected the layout" and exclusions such as "Do not include test code or CSS" leave a result summary compact. Ask for details in a separate instruction or use explicit path filters for exact scope.
  - In automatic summaries a new multiline log entirely present in one attached verification log can be referenced by path, SHA-256 and context-file position. Only CRLF/LF and the final newline may differ. Different results, fragments, single status lines and changes to existing files keep their own bodies. Name a source log to retain its body.
  - **`--diff-exclude <GLOB>` (repeatable):** Omits full diff hunks / untracked bodies for matching relative paths/globs (e.g., `--diff-exclude '*.css' --diff-exclude 'tests/**'`) while keeping them in `## Status`, `## Diff Stat`, and `## Excluded Paths (contents omitted)` so Neon avoids reading non-doc boilerplate.
  - **`--diff-path <GLOB>` (repeatable):** Includes full diff hunks / untracked bodies only for matching relative paths/globs; other changed paths stay listed in `## Status`, `## Diff Stat`, and `## Excluded Paths`.
  - **`--diff-stat-only`:** Emits `## Status`, `## Diff Stat`, and omitted file names/sizes without full diff hunks or untracked bodies (cannot be combined with `--diff-path` or `--diff-exclude`). Best when verified `--context-file` logs already carry the facts needed for docs.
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
