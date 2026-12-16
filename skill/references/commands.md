# Default delegation commands

[Core commands](../SKILL.md#core-commands). Global flags precede `delegate`.

## Coding delegation (`delegate code`)

- `<NEXUS> delegate code --project <REPO> --message-file <REQ> --brief`. For verbatim additions swap `--project` for `--session <ID>`. Omit controls. Files keep newlines (4 MiB, PS 5.1+). UTF-8 stdin `-` needs PowerShell 7.
- Write/Edit per file. Skip dependent steps on failure. Log `$LASTEXITCODE`, counts, failures. Resolve `verification_warning`.
- Delegate waits. Keep handle. For `--context-file` see `--topic record`. Check each `accounting_turn_id` once. On `PASS_WITH_DENIALS` (nonzero) read `evidence_path`. Never resend or assume success.

## Parallel read-only research (`delegate research`)

- Run `gemini-research` in parallel on another handle. Use read-only subagents for broad lookups. Cite sources. Freeze via `--context-only` plus `--from-git-diff` or `--context-file`.
- Allow `read_url`, workspace/evidence reads and read-only native skills. Deny `write_file`, `command`, `execute_url` and `mcp`. On Windows only Nexus checks and workers set `AGY_CLI_DISABLE_AUTO_UPDATE=true`.

## Records delegation (`delegate record`) and `apply-record`

- After checks and visual review use `--session <SESSION> --context-only --structured` once. Standalone prose uses `--project`. Omit `--structured` for PR/commit text.
- Use fresh snapshots. Repeat `--context-file` for targets, final logs and notes (UTF-8 or UTF-16 with BOM). Include roles, scope, language, usage, changes, commands, exits, counts, examples and gaps. Add `--context-range` or `--from-git-diff --diff-summary` without paths.
- Check examples, `review_gaps` and `record_warning`. Preview `apply-record --turn <ID>` before `--apply`. Never apply denied or empty results or auto-replay.

## Provider setup

- `workers.max_busy_per_provider` defaults to Claude 1, agy 2. Change only on request.
- `claude.delegate_tools` defaults to Read, Write, Edit, Glob, Grep, Bash, PowerShell, Skill, Agent, WebSearch and WebFetch. Init accepts Agent or Task only when enabled.
- Only Claude children receive `CLAUDE_CODE_SUBAGENT_MODEL` and `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1`. Claude Code picks the WebSearch model. Only matching completed searches with first-party usage qualify (`web_search`). Other model mismatches including subagents and WebFetch trigger `FAIL_MODEL`.
- Skill forwards only `enabledPlugins` from `claude.user_settings_path` (`~/.claude/settings.json`). `disableAllHooks: true`. `--strict-mcp-config` limits servers and tools to `claude.delegate_mcp_servers` in `<state_root>/config.json` (default `{}`). Audited tasks keep file-only `claude.tools` and Nexus MCP.

## Receipt and response size

- `--brief` trims clean receipts. Incompatible with `--include-response` (4,000 chars). Joined edits share `changed_files_from` or `denials_from`. See `capture_files_count` and `delivery_ms` (submission / observed start). Evidence keeps totals and up to 200 paths.
- Batch `review_ranges` first. `ranges.py --locate "a|b" FILE` for gaps. Resume `[remaining]`. `checks.py CMD ::: CMD` runs 1–4 independent native checks. No shell, prompts or shared outputs. See [preview](browser.md). Keep `evidence.log` for exits and raw logs for assertions.
- Check the Git index (`INDEX_CHANGED`). `PASS` means completed. See [verification](../SKILL.md#agent-native-verification) and [updates](../SKILL.md#updates).

## Evidence options

- `record --context-only` accepts 16 relative `--context-range src/app.js:20-35` spans (merged, 32 KiB total). Attach full targets and results separately.
- `--structured` requests a proposal. Mode changes refresh the schema. Omit local paths and session IDs.
- `--from-git-diff` snapshots UTF-8 status, stats, patches and untracked text in `record-context/`. No Git metadata or secrets. Literal brackets, delete/add renames.
- Product code + observed results (.txt/.log/.out/.tap) omit test/style bodies for summaries. “Document a, b” lists files. “Document a” selects one. Ask for styling, test code, cases or procedures for details. `tests/` selects all tests. `./tests/` and subtrees match paths.
- `--diff-summary` filters within repeated `--diff-path <GLOB>` and `--diff-exclude <GLOB>`. Exact paths keep bodies. Exclusions win. Status shows omissions, stats cover retained files. Drop summary for manual selection. `--diff-path "**"` alone gets all eligible bodies. Research is manual.
- Summary skips untracked root capture folders with a selected log or 32-hex ID. Observed results also skip dependencies, caches, maps, binaries and prior runner outputs. Tracked changes and attachments stay. Reference only fully covered new multiline logs. Keep fragments, single statuses and named logs.
- `--diff-stat-only` omits bodies and forbids filters or `--diff-summary`. `--context-file` allows 16 files including diff, 1 MiB each, 4 MiB total. Reject protected, binary or oversized inputs.
- `--context-only` restricts reads to snapshots. Attach at idle (`CONTEXT_IN_FLIGHT`). Mark pending checks in independent drafts. Reconcile in-session with fresh evidence. Never replay.
- Start with summaries. `covered_by` includes the log, `mentions` cites it (1-based). Read each needed `sections` span once (inclusive, split at `split_before`). Otherwise use `ranges`. Local manifests keep hashes.

## Targeted prose corrections

- `python <SKILL>/scripts/delivery.py ROOT_OR_ZIP README.md` checks links, scripts and capture IDs. ZIP scans all files. For folders add `--files FILE ...` for unlisted assets. Verify dynamic commands separately.
- Neon JSON (`protocol: "nexus/1"`, `kind: "record_proposal"`) needs `path` and `base_sha256` (64 hex, `"absent"` if new) per file. Use unique, nonoverlapping `replacements` (`old_text`, `new_text`) or `content` for new files or shorter rewrites.
- Check `result_text_path` against logs/code. Preserve proposals and verify corrections. Reject duplicate paths, unsafe parents and active or unreconciled writers. Existing files need a hash or snapshot (`BASE_REQUIRED`) matching current contents (`TARGET_MODIFIED`). Never create missing snapshot targets.
- Precheck, then recheck each write and Windows retry. External editors share no lock. Create only if absent. On conflict or `RECORD_IO_ERROR` inspect `details.path` and `details.applied_files`. Preserve completed writes.

## Waiting and continuation

- Yield each handle within 60s with headroom. Never poll `nexus wait/status/result`, start duplicate waiters or inspect partial writes.
- Diagnose via `nexus status --task <SESSION>`, `nexus logs --task <SESSION>` or [recovery](recovery.md).

## Guarded scratch scripts

Prefer project checks. Use fresh project-local scratch names. Only after writing your own script successfully, replace `<id>` with its unique suffix in the matching guard. Run from the project root. A failed guard means the script did not run.

```bash
f='./.nexus-check-<id>.sh'; test -f "$f" && test ! -L "$f" && test -s "$f" && bash "$f"
```

```powershell
$f = Get-Item -LiteralPath './.nexus-check-<id>.ps1' -Force -ErrorAction Stop
if ($f -isnot [IO.FileInfo] -or !$f.Length -or ($f.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Invalid script' }
& $f.FullName
```
