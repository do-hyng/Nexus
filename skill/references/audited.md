# Audited workflow reference

These procedures apply to explicitly selected audited tasks, not the default `delegate` flow.

# Nexus CLI Command Reference

Every `nexus` command prints one JSON document to stdout. Exit codes: `0` ok, `1` refused/failed (`"ok": false`), `2` usage error.

Global options (placed before the subcommand):

```text
nexus [--state-root <PATH>] [--owner-pid <PID>] [--version] <command> ...
```

Default state root is `%NEXUS_HOME%`, or `%LOCALAPPDATA%\nexus` when `NEXUS_HOME` is unset.

## Setup, Config, Preflight, and Diagnostics

```powershell
nexus bootstrap
nexus config show
nexus config set <DOTTED_KEY> <JSON_OR_STRING_VALUE>
nexus profile
nexus preflight --provider claude       # --provider {all,claude,agy,git} [--profile NAME] [--show]
nexus preflight --provider agy
nexus preflight --show
nexus doctor
nexus controller status                 # start | stop [--force] | status | run
nexus skill validate                    # [--skill-dir PATH]
```

- **Scoped preflight**: preflight only the providers actually used (`--provider claude|agy|git`; reserve `--provider all` for initial setup, not every task). Runtime dispatch checks cached preflight metadata (`preflight.max_age_hours`, default 24h), config/executable binding, and non-inference live metadata (`claude auth status` / `agy models`).
- **Fixed policy**: `claude.model=claude-opus-5-5`, `claude.effort=high`, `agy.effort=xhigh`, and exact `-xhigh` profile slugs cannot be overridden (`FIXED_MODEL_POLICY`). Paid API/routing env vars are blocked (`preflight.api_env_policy: "block"`) and scrubbed from worker subprocesses.

## Project and Task Lifecycle

```powershell
nexus activate --project <REPO_PATH> [--profile default]
nexus deactivate --project <REPO_PATH>

nexus task create --project <REPO_PATH> --request-file <FILE> --title "<TITLE>" [--profile default] [--dirty-policy reject|head] [--idempotency-key <KEY>]
nexus task show --task <TASK_ID>
nexus task list
```

Use `--request-stdin` instead of `--request-file` when piping the raw request. Keep work in one task by default; avoid forced decomposition or mandatory analyze-before-code chains.

## Dispatching Hidden Workers

Prefer `--message-file <FILE>` over `--message "<TEXT>"`. Preserve role sessions (`claude`, `gemini`, `gemini-research`) and send compact work packets or observed deltas instead of whole-history or whole-repo rereads (workers may still inspect additional relevant files when justified for correctness). Pass `--no-autostart` only when managing the controller manually.

### Claude (all code, tests, and post-review fixes)

```powershell
# Before the first draft snapshot
nexus claude implement --task <TASK_ID> --message-file <FILE> [--attach <PATHS...>] [--idempotency-key <KEY>]
nexus claude continue  --task <TASK_ID> --message-file <FILE> [--attach <PATHS...>] [--idempotency-key <KEY>]

# After `nexus decide --decision fix` (same task, same claude role/session, clean worktree at <SHA>)
nexus claude fix       --task <TASK_ID> --sha <SHA> --message-file <FILE> [--attach <PATHS...>] [--idempotency-key <KEY>]
```

- `claude implement` and `claude continue` are refused once a snapshot exists (`ROLE_ROUTING_POLICY`); use `decide --decision fix` and `claude fix --sha <SHA>`. Strictly one active code writer per worktree.

### Gemini (`agy` prose, records, docs, research, and native image support)

```powershell
# Optional requirements organization (writes shared/organized.md; skip when clear)
nexus gemini organize    --task <TASK_ID> --message-file <FILE> [--attach <PATHS...>] [--idempotency-key <KEY>]

# Prose records/docs on separate read-only prose checkout (allowed in QUEUED/RUNNING/REVIEW_TEST/MERGING)
nexus gemini docs        --task <TASK_ID> [--sha <SHA>] --message-file <FILE> [--attach <PATHS...>] [--idempotency-key <KEY>]

# Apply staged docs_export proposal to task worktree (only after code writers settle)
nexus gemini export-docs --task <TASK_ID> --turn <DOCS_TURN_ID>

# Technical research routed from a support request (gemini-research session)
nexus gemini research    --support <SUPPORT_ID> [--task <TASK_ID>] --message-file <FILE> [--attach <PATHS...>] [--idempotency-key <KEY>]

# Native image generation support (gemini-research session, native image-generator only)
nexus gemini image       --support <SUPPORT_ID> --message-file <FILE> [--task <TASK_ID>]
```

- **Retired routes (`ROLE_ROUTING_POLICY`)**: `nexus gemini review` and `nexus gemini fix` are refused at both submission and controller dispatch; historical rows remain preserved and recoverable.
- **Native image rules**: `gemini image` uses native `image-generator` only (no SDK/API/script fallback); permission denials block the request cleanly. It returns actual artifact paths and keeps the support request `ROUTED` (no auto-fulfill from model text) until Codex inspects native generation evidence and the image file, copies validated asset(s) to shared staging, and runs `nexus support fulfill` with `source`/`license` provenance. Default `image` capability is `UNKNOWN` (provider `agy`) until verified in the session; Gemini may use available native skills read-only within its role, never recursive Nexus orchestration or coding.

## Waiting, Results, Status, and Logs

```powershell
nexus wait --task <TASK_ID> --since 0 --timeout 30
nexus result --turn <TURN_ID> [--max-chars 20000]
nexus status [--task <TASK_ID>]
nexus logs [--task <TASK_ID>] [--tail 40] [--follow]
nexus usage [--task <TASK_ID>] [--refresh-agy]
```

`nexus wait` is capped at `30s` and refreshes the owner heartbeat (`nexus logs` does not). An event gap does not prove a hang or imply cache failure or savings.

## Local Codex Review, Verification, Snapshots, Decisions, and Integration

```powershell
nexus snapshot --task <TASK_ID> [--accept-unattributed "<REASON>"]

# Local Codex code review on an exact clean read-only checkout (no model worker call)
nexus review prepare --task <TASK_ID> --sha <SHA>
nexus review record  --task <TASK_ID> --sha <SHA> --result-file <REVIEW_JSON_FILE>

# Exact-SHA verification (ALL options MUST precede prepare|run|record)
nexus verify --task <TASK_ID> --sha <SHA> prepare
nexus verify --task <TASK_ID> --sha <SHA> [--timeout 900] run -- <COMMAND...>
nexus verify --task <TASK_ID> --sha <SHA> --passed|--failed [--command-text "<CMD>"] [--exit-code 0] [--log-file <FILE>] [--note "<NOTE>"] record

# Explicit Codex decision
nexus decide --task <TASK_ID> --decision <CHOICE> --reason "<REASON>" [--sha <SHA>] [--review-id <REVIEW_ID>]
# Choices: fix, accept, block, unblock, fail, extend_rounds, dispute_review, waive_review, done, complete

# Integration (dry-check by default; --apply runs git merge --ff-only)
nexus integrate --task <TASK_ID> --sha <SHA>
nexus integrate --task <TASK_ID> --sha <SHA> --apply
```

### Parser Note for `nexus verify`

`command` uses `argparse.REMAINDER` after the positional action (`prepare`/`run`/`record`), so place **every** option (`--task`, `--sha`, `--timeout`, `--passed`, `--failed`, etc.) **before** the action. Never run concurrent `verify prepare`/`run` commands for the same task.

### Exact-SHA Codex `review_result` JSON Example

After inspecting the unmodified checkout returned by `nexus review prepare`, write a JSON file matching `nexus/1/review_result` (`additionalProperties: false`) and pass it to `nexus review record`:

```json
{
  "protocol": "nexus/1",
  "kind": "review_result",
  "snapshot_sha": "0123456789abcdef0123456789abcdef01234567",
  "verdict": "changes_requested",
  "summary": "Reviewed exact snapshot checkout; one material error-handling bug blocks acceptance.",
  "findings": [
    {
      "id": "F1",
      "severity": "high",
      "file": "src/example.py",
      "line": 42,
      "title": "Unchecked empty payload raises IndexError",
      "evidence": "parse_payload() indexes items[0] before checking len(items) == 0.",
      "reproduction": "Call parse_payload([]) -> raises IndexError instead of returning a validation error.",
      "suggestion": "Return a structured validation error when items is empty and add a regression test."
    }
  ]
}
```

Enforced validation rules: exact 40-hex `snapshot_sha` match; `verdict` in `"pass"|"changes_requested"|"cannot_review"`; meaningful `summary` (`>= 20` characters after trimming outer whitespace); `verdict: "pass"` with any material (`critical`/`high`/`medium`) finding is rejected (`INVALID_REVIEW`); unmodified checkout at `<SHA>` required (`REVIEW_CHECKOUT_MISSING`, `REVIEW_CHECKOUT_MISMATCH`, `CHECKOUT_MODIFIED`); recorded with `reviewer="codex"` provenance.

### Acceptance Gates and `decide complete`

- `decide --decision accept --sha <SHA>` (and `integrate`) require a fresh local Codex `PASS` (`reviewer='codex'`), fresh exact-SHA passing verification on `<SHA>` (re-run after any fix decision/attempt; never inherit stale evidence automatically even on `docs_only` snapshots), and no unresolved blocking support requests (including `BLOCKED`). Legacy Gemini reviews, `waive_review`, `dispute_review`, and stale pre-fix passes never satisfy the normal acceptance gate.
- `decide --decision complete --reason "<REASON>"` closes a `QUEUED`/`RUNNING` task when completed read-only prose/research output (`organize`/`docs`/`research`) or a Codex-verified `FULFILLED` image support result exists, with no snapshot, sent code-writer turn, worktree change, unreconciled `OUTCOME_UNKNOWN`, active turn/busy worker, or unresolved blocking support request (including `BLOCKED`). A `BLOCKED` blocking support request can only be explicitly canceled with a recorded reason (`nexus support cancel --id <ID> --reason "<REASON>"`), never automatically bypassed.

## Concise Practical Parallel Command Sequence

### Standard Code + Records/Docs Task (One Task, Concurrent Start)

```powershell
# 0. Preflight only used providers if needed (runtime checks cached metadata automatically)
nexus preflight --provider claude
nexus preflight --provider agy

# 1. Activate and create one task
nexus activate --project <REPO_PATH>
nexus task create --project <REPO_PATH> --request-file <REQ_FILE> --title "<TITLE>"

# 2. Start Claude implementation; launch an independent Gemini initial record/doc draft concurrently
#    ONLY when useful independent prose work exists (for simple tasks, batch one final docs call in Step 6)
nexus claude implement --task <TASK_ID> --message-file <CODE_PACKET_FILE>
nexus gemini docs      --task <TASK_ID> --message-file <INITIAL_DOCS_PACKET_FILE>   # optional

# 3. Bounded wait (<=30s) until Claude settles; inspect results
nexus wait   --task <TASK_ID> --since 0 --timeout 30
nexus result --turn <CLAUDE_TURN_ID>

# 4. Freeze snapshot; Codex may review the clean checkout while ONE verify runs asynchronously
#    on its separate checkout (keep bounded wait heartbeats; wait for BOTH before fix/snapshot/accept)
nexus snapshot       --task <TASK_ID>
nexus review prepare --task <TASK_ID> --sha <SHA_1>
nexus verify         --task <TASK_ID> --sha <SHA_1> run -- <TEST_COMMAND...>
# (Codex reads the clean review checkout and writes <REVIEW_JSON_1>)
nexus review record  --task <TASK_ID> --sha <SHA_1> --result-file <REVIEW_JSON_1>

# 5. Optional fix round ONLY when review/verify confirmed findings or user requested code changes (skip if none)
#    New requests stay in the SAME task and route by domain (code->Claude, prose/docs/research/images->Gemini, review/verify/Git->Codex)
nexus decide     --task <TASK_ID> --decision fix --sha <SHA_1> --reason "<CONSOLIDATED_REASON>"
nexus claude fix --task <TASK_ID> --sha <SHA_1> --message-file <FIX_DELTA_FILE>
nexus wait       --task <TASK_ID> --since <CURSOR> --timeout 30
nexus result     --turn <FIX_TURN_ID>
nexus snapshot       --task <TASK_ID>
nexus review prepare --task <TASK_ID> --sha <SHA_2>
nexus verify         --task <TASK_ID> --sha <SHA_2> run -- <TEST_COMMAND...>
nexus review record  --task <TASK_ID> --sha <SHA_2> --result-file <REVIEW_JSON_2>

# 6. Final verified-facts records/docs update & export (cite verified code SHA; avoid chasing docs-only SHAs)
nexus gemini docs        --task <TASK_ID> --sha <VERIFIED_CODE_SHA> --message-file <FINAL_DOCS_FACTS_FILE>
nexus wait               --task <TASK_ID> --since <CURSOR> --timeout 30
nexus result             --turn <FINAL_DOCS_TURN_ID>
nexus gemini export-docs --task <TASK_ID> --turn <FINAL_DOCS_TURN_ID>

# 7. Final snapshot including exported docs: fresh Codex review + appropriate meaningful verification at exact FINAL_SHA
#    (no need to re-read/re-test unchanged verified code, but never inherit stale evidence automatically)
nexus snapshot       --task <TASK_ID>
nexus review prepare --task <TASK_ID> --sha <FINAL_SHA>
nexus verify         --task <TASK_ID> --sha <FINAL_SHA> run -- <DOCS_AND_REPO_CHECKS...>
nexus review record  --task <TASK_ID> --sha <FINAL_SHA> --result-file <FINAL_REVIEW_JSON>
nexus decide         --task <TASK_ID> --decision accept --sha <FINAL_SHA> --reason "<REASON>"
nexus integrate      --task <TASK_ID> --sha <FINAL_SHA>
nexus integrate      --task <TASK_ID> --sha <FINAL_SHA> --apply
```

### Docs-Only Task (No Claude Needed)

```powershell
nexus task create        --project <REPO_PATH> --request-file <REQ_FILE> --title "<TITLE>"
nexus gemini docs        --task <TASK_ID> --message-file <DOCS_PACKET_FILE>
nexus wait               --task <TASK_ID> --since 0 --timeout 30
nexus result             --turn <DOCS_TURN_ID>
nexus gemini export-docs --task <TASK_ID> --turn <DOCS_TURN_ID>
nexus snapshot           --task <TASK_ID>
nexus review prepare     --task <TASK_ID> --sha <SHA>
nexus verify             --task <TASK_ID> --sha <SHA> run -- <CHECK_COMMAND...>
nexus review record      --task <TASK_ID> --sha <SHA> --result-file <REVIEW_JSON>
nexus decide             --task <TASK_ID> --decision accept --sha <SHA> --reason "<REASON>"
nexus integrate          --task <TASK_ID> --sha <SHA> --apply
```

### Read-Only Prose-Only Task (No Repo Edits)

```powershell
nexus task create     --project <REPO_PATH> --request-file <REQ_FILE> --title "<TITLE>"
nexus gemini organize --task <TASK_ID> --message-file <PACKET_FILE>
nexus wait            --task <TASK_ID> --since 0 --timeout 30
nexus result          --turn <TURN_ID>
nexus decide          --task <TASK_ID> --decision complete --reason "Completed read-only requirements output"
```

## Task Control, Support Queue, and Local Cache

```powershell
nexus pause  --task <TASK_ID> [--reason "<REASON>"]
nexus resume --task <TASK_ID>
nexus cancel --task <TASK_ID> [--reason "<REASON>"]
nexus manual --task <TASK_ID> [--reason "<REASON>"]

nexus support list [--task <TASK_ID>] [--open]
nexus support show --id <REQ_ID>
nexus support claim --id <REQ_ID>
nexus support fulfill --id <REQ_ID> [--result-file <JSON>] [--path <FILES...>]
nexus support block --id <REQ_ID> --reason "<REASON>"
nexus support cancel --id <REQ_ID> --reason "<REASON>"
nexus support request --task <TASK_ID> --payload-file <JSON>

nexus capability list
nexus capability set --name <NAME> --status available|unavailable|unknown [--reason "<TEXT>"] [--evidence "<TEXT>"]

nexus cache get --tree <PATH> --type analysis [--scope "<SCOPE>"] [--paths <FILES...>]
nexus cache put --tree <PATH> --type analysis --from-turn <TURN_ID>
nexus cache prune [--project-id <ID>]
```

For `type="image"` support requests, `nexus support fulfill` validates each `--path` file (existence, size, SHA-256, PNG/GIF/JPEG dimensions) and requires `"source"` and `"license"` in `--result-file` (`ASSET_PROVENANCE_REQUIRED`).

## Package Install and Uninstall

Default CLI invocation prints the planned PowerShell command without writing anything; `--execute` runs it (use `--execute --dry-run` for a no-write dry run):

```powershell
nexus install   [--skills-root <PATH>] [--launcher-dir <PATH>] [--state-root-target <PATH>] [--dry-run] [--execute]
nexus uninstall [--skills-root <PATH>] [--launcher-dir <PATH>] [--state-root-target <PATH>] [--dry-run] [--execute]
```

When calling PowerShell scripts directly, omit `-Apply` (or pass `-DryRun`) for a no-write plan, and pass `-Apply` to write:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\uninstall.ps1" -DryRun
powershell -NoProfile -ExecutionPolicy Bypass -File "<SKILL_DIR>\scripts\uninstall.ps1" -Apply
```
