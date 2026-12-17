# Default delegation commands

Global flags precede [commands](../SKILL.md#core-commands).

## Coding delegation (`delegate code`)

- `<NEXUS> delegate code --project <REPO> --message-file <REQ> --brief` waits. Keep its handle. Send additions verbatim via `--session <ID>`. Omit controls. Files keep newlines (4 MiB, PS 5.1+). UTF-8 stdin `-` needs PS 7.
- Write/Edit per file. Skip dependent waits. Log `$LASTEXITCODE`, counts and failures. Resolve `verification_warning`.
- Check each `accounting_turn_id` once. For `PASS_WITH_DENIALS` (nonzero) read `evidence_path`. Never resend or assume success. `--context-file` details in `--topic record`.

## Parallel read-only research (`delegate research`)

- Parallel handle, read-only subagents, cited sources. Freeze files/diffs with `--context-only`.
- Read workspace, evidence, URLs (`read_url`) and skills only. Deny `write_file`, `command`, `execute_url` and `mcp`. Windows Nexus checks/workers alone set `AGY_CLI_DISABLE_AUTO_UPDATE=true`.

## Records delegation (`delegate record`) and `apply-record`

- After checks use `--session ID --context-only --structured` once. Standalone uses `--project`. Skip schema for PR and commit text.
- Use fresh snapshots. Git uses `--from-git-diff --diff-summary`. Attach patches only on request. Repeat `--context-file` for logs/targets or use `--context-range`.
- `--review-only` previews gaps locally.
- Check examples, `review_gaps` and `record_warning`. Preview `apply-record --turn ID` before `--apply`. Never apply denied or empty drafts or auto-replay.

## Provider setup

- `workers.max_busy_per_provider` defaults to Claude 1, agy 2. Change on request.
- `claude.delegate_tools` defaults to Read, Write, Edit, Glob, Grep, Bash, PowerShell, Skill, Agent, WebSearch and WebFetch. Init accepts Agent or Task only when enabled.
- Only Claude children receive `CLAUDE_CODE_SUBAGENT_MODEL` and `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1`. Automatic model only for completed WebSearch matching first-party `web_search` usage. Other mismatches including agents and WebFetch trigger `FAIL_MODEL`.
- Skill forwards only `enabledPlugins` from `claude.user_settings_path` (`~/.claude/settings.json`). `disableAllHooks: true`. `--strict-mcp-config` uses `claude.delegate_mcp_servers` in `<state_root>/config.json` (default `{}`). Audited tasks use file-only `claude.tools` and Nexus MCP.

## Receipt and response size

- `--brief` shortens clean results. Incompatible with `--include-response` (4,000 chars). Joined turns share `changed_files_from` or `denials_from`. `delivery_ms` measures submission/start. Evidence retains up to 200 paths.
- Use `ranges.py --once DIR` for `review_ranges`. `delivery_warning` flags fixed scratch paths.
- `checks.py CMD ::: CMD` runs 1–4 independent checks without shell, prompts or shared outputs. Keep raw logs and `evidence.log` exits. [Preview](browser.md).
- `PASS` means completed. Check the index (`INDEX_CHANGED`), [verification](../SKILL.md#agent-native-verification) and [updates](../SKILL.md#updates).

## Evidence options

- `record --context-only` accepts 16 relative `--context-range src/app.js:20-35` spans (32 KiB merged). Attach targets and results separately.
- Mode changes refresh `--structured` schema. Omit local paths/IDs.
- `--from-git-diff` includes status, stats, patches and untracked text. Literal brackets, delete/add renames.
- Code + results (.log/.txt/.tap/.out) omit test/style bodies unless requested. Lists stay lists. Ask for details or one file. `tests/` selects all tests. `./tests/` selects that tree.
- `--diff-summary` applies within `--diff-path` and `--diff-exclude` globs. Exact paths keep bodies. Exclusions win. Omissions in status, stats on retained paths. Excluding only Nexus captures keeps auto selection even with `**`. `--diff-path "**"` alone gets all eligible bodies. Research is manual.
- Skip untracked root captures (8/32 hex ID or selected log). Results filter caches, maps, binaries, dependencies and earlier outputs. Keep tracked edits, attachments, partial and named logs. Reference fully covered new logs.
- `--diff-stat-only` forbids filters and summary. `--context-file` accepts UTF-8 or BOM UTF-16, 16 files including diff, 1 MiB each, 4 MiB total. Reject protected, binary or oversized files.
- `--context-only` snapshots at idle (`CONTEXT_IN_FLIGHT`). Reconcile pending checks in-session, never replay.
- Logs first. `covered_by` includes the log, `mentions` cites it (1-based). Read needed `sections` once (inclusive, `split_before` boundaries) or use `ranges`.

## Targeted prose corrections

- `delivery.py` checks links, scripts and capture IDs. ZIP scans all. Add unlisted files with `--files` in folders. Verify dynamic commands.
- Include `path`. Omit `base_sha256` for attached targets. Else use 64 hex or `"absent"` if new. Use unique disjoint `replacements` (`old_text`, `new_text`) or `content` for new files or shorter rewrites.
- Verify `result_text_path`. Keep it intact (`PROPOSAL_MODIFIED`). Reject duplicate paths, unsafe parents and unresolved writers. Existing targets require a matching hash or snapshot (`BASE_REQUIRED`, `TARGET_MODIFIED`). Never recreate missing targets.
- Recheck each write/retry. External editors share no lock. On conflict or `RECORD_IO_ERROR` check `details.path` and `details.applied_files`. Keep prior writes.

## Waiting and continuation

- Yield each handle within 60s. Never poll `nexus wait/status/result`, start duplicate waiters or inspect partial writes.
- Diagnose via `nexus status --task ID` or `nexus logs --task ID`. Use the session ID. See [recovery](recovery.md).

## Guarded scratch scripts

Prefer project checks. Run your own fresh `<id>` script at project root only after a successful write and guard.

```bash
f='./.nexus-check-<id>.sh'; test -f "$f" && test ! -L "$f" && test -s "$f" && bash "$f"
```

```powershell
$f = Get-Item -LiteralPath './.nexus-check-<id>.ps1' -Force -ErrorAction Stop
if ($f -isnot [IO.FileInfo] -or !$f.Length -or ($f.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Invalid script' }
& $f.FullName
```
