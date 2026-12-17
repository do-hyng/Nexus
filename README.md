# Nexus

**English** · [한국어](README.ko.md)

**Codex leads development in one terminal.** Claude Code implements and tests changes. Antigravity (Gemini Neon) researches independent questions and drafts documentation. Codex verifies the result and decides what to deliver.

[Quick start](#quick-start) · [Architecture](#architecture) · [Concurrency](#concurrency) · [Commands](#commands) · [Recovery](#recovery) · [Verification](#verification) · [Changelog](CHANGELOG.md)

## Quick start

Use Windows, Git, Python 3.10+ on `PATH` and Windows PowerShell 5.1 or PowerShell 7. Install Codex, Claude Code (`claude`) and Antigravity CLI (`agy`) and sign in with your own subscriptions. No separate paid API key is required.

Open **Command Prompt** in a writable folder. For PowerShell 7, replace `powershell` with `pwsh` in these commands.

```cmd
git clone https://github.com/do-hyng/Nexus.git
cd Nexus
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Apply -LauncherDir "%NX%"
"%NX%\nexus.cmd" skill validate
"%NX%\nexus.cmd" preflight --provider all
```

Open a **new Codex session** in your Git project and type the following in Codex. Only an explicit `$nexus` request activates the skill.

```text
$nexus Add a date formatter and unit tests to this project. Verify the result.
```

<details>
<summary>Update, remove or diagnose an installation</summary>

Run these commands from the clean clone, using the same launcher directory. Set `NX` again in each new CMD window. Run only the block you need.

```cmd
REM Update
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
git pull --ff-only
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Apply -LauncherDir "%NX%"
```

```cmd
REM Uninstall
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -Apply -LauncherDir "%NX%"
```

The launcher supports spaces, Korean characters and `!`. If a detached process cannot find a custom Python installation, set `NEXUS_PYTHON` to the full executable path. Use `"%NX%\nexus.cmd" doctor` to check local state and `status` to inspect work.

</details>

## Architecture

| Role | Model and effort | Responsibility |
| --- | --- | --- |
| ![Codex](docs/roles/codex.svg) | Your settings | **Main orchestrator** · Routes requests, verifies and repairs code independently, approves docs and handles Git on request. |
| ![Claude](docs/roles/claude.svg) | `claude-opus-5-5` · `high` | Designs the UI and implementation, writes code and tests, checks its work and handles additions. |
| ![Antigravity](docs/roles/antigravity.svg) | `gemini-4-neon-xhigh` · `xhigh` | Researches in parallel and drafts documentation from verified evidence. Cannot edit files or run commands. |

### Request flow

Claude tests the first working path and adds focused regressions. Neon can research independent questions in parallel. Codex gathers design prerequisites first and checks unresolved risks before drafting. Dotted arrows show optional routes.

![Codex routes the request. Claude implements and Neon researches in parallel. Codex checks both results, fixes defects and reviews any documentation.](docs/nexus-flow.svg)

[Open the full diagram](docs/nexus-flow.svg) · [Function calls](docs/ARCHITECTURE.md#delegate-code) · [Handoff fields](docs/ARCHITECTURE.md#인계-결과-읽기)

For a documentation-only request, Codex can go straight to `delegate record`. For code changes, the usual path is one draft after verification. Publishing requires an explicit request.

### Runtime map

| Stage | Source | What happens |
| --- | --- | --- |
| 1 · Route | [Skill](skill/SKILL.md) · [CLI](autodispatch/cli.py) | Codex handles reviews directly. Route other work through `delegate code`, `research` or `record`. |
| 2 · Session | [thin.py](autodispatch/thin.py) · [preflight.py](autodispatch/preflight.py) | `delegate` checks the provider and opens or resumes a session. `submit` checks for conflicting writers. |
| 3 · Dispatch | [controller.py](autodispatch/controller.py) · [store.py](autodispatch/store.py) · [gitops.py](autodispatch/gitops.py) | `cmd_turn` checks capacity. Nexus records the workspace baseline before a new code turn. |
| 4 · Run | [worker.py](autodispatch/worker.py) · [procutil.py](autodispatch/procutil.py) · [usage.py](autodispatch/usage.py) · [Claude](autodispatch/adapters/claude.py) · [Neon](autodispatch/adapters/agy.py) | The worker sends input to the provider. Nexus checks the actual model, permissions and outcome. |
| 5 · Review | [Instructions](autodispatch/prompts.py) · [Handoff](autodispatch/thin.py) · [Range selection](autodispatch/review.py) | `result_view` reports changed paths and suggested ranges. Codex checks behavior, fixes defects and retests affected paths. |
| 6 · Record | [Evidence](autodispatch/record_context.py) · [Application](autodispatch/record_apply.py) | Neon reads frozen evidence. Codex checks the draft against final logs, previews the proposal and applies it only if the targets still match. |

<details>
<summary>Implementation · queue, handoff and regression checks</summary>

A busy provider queues work. A competing writer in the same workspace is blocked. Use `--session` for additions. Check each handle before handoff. [Resolve uncertain outcomes](skill/references/recovery.md) without resending automatically.

Claude tests one flow before expanding coverage and reuses existing checks. In Bash, use `set -o pipefail` and preserve the pipeline exit code before running another command. Run the [PowerShell example](skill/SKILL.md#agent-native-verification) in a disposable shell for one check at a time. Use `Write` for long scripts to avoid shell length limits. Run scratch scripts only after verifying a successful write to a nonempty regular file without links. Codex reviews independently. For reusable tests, pass the run directory through a project-specific environment variable such as `CAPTURE_DIR`. Generate a fresh local directory if it is unset.

Start from the [core commands](skill/SKILL.md#core-commands). Use `--topic launcher` if the launcher is unknown, `--topic code` for coding options or `--topic probes` for [Node.js helpers](skill/scripts/probes.cjs). [Full manuals](skill/references/manuals.md) cover audits, setup and CLI details.

Start with the suggested `review_ranges` in one [range lookup](skill/scripts/ranges.py). When the same dialog opens and closes via a literal ID, review the close handler for stale events after a synchronous reopen. The eight spans can include a storage helper, up to two calls and a nearby lock availability check. Verify the fallback separately. Overlaps merge within a batch. Resume at `[remaining]`. Reuse `--once DIR` for ranges and searches with `--near`. With `--once`, `--outline` and `--locate` still return their indexes. Line ranges from the bundled command reference share the read history. After output flushes, parallel reviewers sharing a directory merge their read history for each unchanged file up to 1 MiB. Overlapping requests already in flight, a busy cache or separate full-file reads can repeat lines. Use `--locate "term|other" FILE` for line numbers, `--near 4 "term|other" FILE` for context, `--outline FILE` for declarations or `FILE:START-` for the tail. Use `--topic code context` for command sections or `--topic checks` for the runner’s usage without starting it.

Use `textIssues` to distinguish page overflow from control clipping. If both cause horizontal spill, the first viewport issue also reports `pageOverflow` in pixels. A failed check with a long log can show an early error in `first_failure` alongside the tail. Inspect the full log for details.

Use [browser checks](skill/references/browser.md) as needed. Match hints to saved assertions and check uncovered behavior before drafting. Pass `'auto'` to `checkBreakpoints` to test loaded screen widths and their neighbors. Add `extraWidths: [360]` to sample a specific viewport once alongside those widths. The [parallel runner](skill/scripts/checks.py) takes up to four independent native commands separated by `:::` and saves each log and exit code. Its `evidence.log` records `exit=N` without arguments or raw output. Counts help select files and cannot prove scenario coverage. For a single local GET of `index.html`, use `python <SKILL>/scripts/checks.py --get PORT`. Use 0 for a free port. A busy port fails without contacting its owner. Append public assets to check them on the same port, for example `--get 0 app.js style.css`. Each response must match the file bytes. The listener closes on success and failure. For browser tests, `--preview` serves only listed assets on a temporary loopback port and closes it after the batch, even on failure. Wait before editing. Reuse passes only with unchanged inputs and environment. Retest integration after repairs.

To check coverage before drafting, run `nexus delegate record --review-only --session ID --context-file LOG`. It starts no model. Missing results and failures stay visible across drafts until explicitly checked. The [review tools](docs/DEVELOPMENT.md#선택형-검증-도구) can compare declared inputs and skip previously displayed lines of unchanged files. Check for temporary paths before drafting with `delivery.py . --files FILE ...` and check the export again.

A compact handoff groups captures. Follow `changed_files_from` for a shared result. The [saved evidence](docs/ARCHITECTURE.md#인계-결과-읽기) lists up to 200 paths. Check Git for the current workspace and compare it with the starting state.

| When relevant | Vary | Observe |
| --- | --- | --- |
| Layout | Use `checkBreakpoints` with `{fit:true}` on controls at breakpoints and ±1 px with enlarged text and long values. | Check digits, clipping, center targets and spill beyond the layout viewport. Set `viewport:false` for intentional horizontal scrolling. A page-only overflow has `index:null`. Inspect font overhang and `review: 'overlay'` visually. For `review: 'edge'`, click near the sides of an input or where two controls overlap. A label or adjacent action may intercept a tap even when the center works. |
| Interaction | Use `checkKeys` for Tab and arrows or a rapid `[['Enter', 'Escape', 'Enter']]`. | Before scrolling, check focus, actions and review flags. Use `checkReturn` after a redraw to verify the original item or a deliberate fallback. |
| Two tabs | For two final submit controls use `checkRace([a,b], {read,target,settle,reload})` in disposable Playwright pages. Check both replies in `settle`. | Compare stored values before and after reload. The click gap measures dispatch only. Separately, open a confirmation, edit the target in another tab and test the old action with `checkStale`. |
| Concurrent writes | Run both saves together with `checkWrites(read,[saveA,saveB],expected,reload)`. Reverse the order and try without Web Locks. Retry lost acknowledgements. With Web Locks, `queueWrites(tab, lock, [dispatch], leave)` can switch views. On disposable loopback tabs, pass `{reload:writer}` as `leave` to test the pending save warning. | Require both effects or explicit conflict. With `checkUpdates`, compare list, notice and dialog before reload, then verify identity, count and values. Check duplicate IDs. |
| Recovery | Use `failReadAfterWrite` with `1` for the first read, `{first:2}` for consecutive failures or `'all'` for sustained loss. | Check settled feedback before reloading. Preserve intervening changes on retry and check exports when reads fail. |
| View consistency | Give `checkWrites` or `checkRetry` a `matchesView(state, phase)` callback. For a solo retry use `null` as the second argument and supply the callback. With `checkRetry`, declare three parameters `(state, phase, committed)` to compare the original save with later peer changes. Verify who performed the change and what the notice claims. | Compare settled and reloaded views. Pass `{pending:true}` after the callback for initial retry feedback or `{queue:[tab, lock], expected:afterPeer}` for a queued peer change before retry. |
| History | Give `checkRecords` unique keys per row and an independent validator. | Detect duplicate IDs, conflicting claims and stale historical values. `checkIsolation` compares intact peers using rows or `{visible,stored,reloaded}` projections. |
| Static preview | Give `withPreview` selected file contents | It verifies the index on a loopback port and closes the listener when the test settles. |

</details>

<details>
<summary>Documentation · file selection, preview and safe writes</summary>

**Which file bodies reach Neon?**

When checks finish and the session is idle, use `delegate record --context-only` once. Attach actual final logs, concise notes and existing target documents with repeated `--context-file`. Include commands, exits, counts and gaps. For computed results, pass verified inputs and outputs for a typical case and a boundary case. Keep test bodies out of the summary. Add `--context-range src/app.js:20-35` for a missing detail or `--from-git-diff --diff-summary` for broader context. Codex reviews the implementation and draft.

- `--diff-path` narrows the set and `--diff-exclude` removes paths. With `--diff-summary`, a broad glob keeps automatic selection. An exact included file keeps its body. Selection stays automatic with no filters or when the only filter excludes Nexus capture folders, even alongside a catch-all `**`. Other filters alone select bodies manually.
- With product changes and observed results, summaries skip routine style and test bodies. Ask for details or name exact paths to keep them. Style-only changes stay. Summary mode omits untracked root capture folders identified by a selected log or an 8- or 32-digit hexadecimal run ID. [Selection rules](skill/references/commands.md#evidence-options)
- Send one verified summary and only missing evidence. Large record diffs can include file spans in `sections` even with manual filters. Plain multi-file Git `.diff` and `.patch` attachments can use the same index. Their contents stay intact. For automatic filtering, use `--from-git-diff --diff-summary` instead of attaching a saved patch. `split_before` marks continuation lines in large sections. Use `ranges` when mapping is ambiguous. `covered_by` identifies a complete log in another attachment. `mentions` lists references. Keep snapshots and hashes. Resume at the first unread line.

**How a proposal becomes a document**

Use `--structured` for files. Prefer unique replacements for small edits and full content for new files or shorter rewrites. Preserve unrelated text. Attach fresh evidence once the workspace writer has finished. If a Nexus writer starts or finishes during capture, check the current files and collect new evidence. Reconcile unknown outcomes first.

Check `record_warning`, examples and commands. Preview with `nexus apply-record --turn <TURN>` before adding `--apply`. Preview records `proposal_sha256` without writing project files. Keep the saved response intact. New turns verify it from receipt. An attached target supplies its own base hash. A blank final document blocks the entire proposal. Inspect `details.applied_files` if a write stops partway. Never apply denied output.

A `delivery_warning` locates fixed capture IDs in changed text. [delivery.py](skill/scripts/delivery.py) checks Markdown links, script paths and Nexus capture IDs without executing commands. It scans ZIP members or the named documents and their scripts in a folder. Add `--files FILE ...` for other delivered files in a folder. [Example and limits](docs/DEVELOPMENT.md#선택형-검증-도구)

</details>

<details>
<summary>Follow-ups, delivery timing and model checks</summary>

Send the original file with `--message-file` to preserve line endings. For chat, pipe UTF-8 with `--message-file -` in PowerShell 7. Keep host instructions separate.

For joined requests, `delivery_ms` separates `submit_to_send` from `send_to_start`. A missing start is `null`. An acknowledgement confirms receipt only. The same `accounting_turn_id` identifies shared work.

Captured output uses compact JSON. Terminals show indented JSON. On `delegate`, use `--brief` to omit empty fields and duplicate paths on clean success, or `--include-response` for a preview up to 4,000 characters. Full evidence stays on disk.

Opus is required for code, final answers, `Agent` and `WebFetch`. Claude Code chooses the `WebSearch` helper. Nexus checks the call ID, completion and usage before accepting a different search model. A mismatch stops the turn with `FAIL_MODEL`. Automatic fallback is disabled.

Switching between prose and `--structured` proposals refreshes the output format without changing read access. In a structured snapshot, project source names are relative. The frozen paths and hashes remain intact.

</details>

## Concurrency

The default is **one Claude job and two Neon jobs** per shared Nexus state directory. A native subagent uses its provider’s own limits. A second terminal cannot start another Nexus writer in the same workspace.

With one Claude slot, a queued project B can start when Claude hands project A to Codex. Two Neon slots can run separate requests concurrently. A single draft still occupies one slot.

<details>
<summary>Neon · research, independent drafts and two available slots</summary>

Codex can review while Neon researches an independent question. A separate, large document can overlap review if its inputs are already final. Freeze them while the session is idle.

In one session, start the independent draft before research. Research gets its own read-only conversation. Keep parallel work read-only and unrelated to the draft. Collect all results before editing or attaching more evidence. Use final logs for results and existing documents as edit bases.

</details>

To run Claude in two different projects, use the following command. Set `2` back to `1` to restore the default. Lowering the limit preserves running jobs and delays new starts.

```cmd
"%NX%\nexus.cmd" config set workers.max_busy_per_provider.claude 2
```

## Commands

<details>
<summary>All CLI commands</summary>

<!-- nexus:cli:start -->

Global options `nexus [--state-root STATE_ROOT] [--owner-pid OWNER_PID] [--version] <command> ...`

| Command | Description |
| --- | --- |
| `nexus delegate {code,record,research}` | delegate code to Claude or record/research to Neon; wait automatically |
| `nexus apply-record` | validate (and with --apply write) a reviewed Neon record proposal |
| `nexus bootstrap` | initialise the state root |
| `nexus config {show,set} [key] [value]` | show or set configuration |
| `nexus profile` | list model profiles |
| `nexus preflight` | verify providers (no model calls) |
| `nexus doctor` | check local state health |
| `nexus controller {start,stop,status,run}` | background controller lifecycle |
| `nexus activate` | activate Nexus for a project |
| `nexus deactivate` | deactivate a project (workers stop gracefully) |
| `nexus task {create,show,list}` | create/show/list tasks |
| `nexus claude {implement,continue,fix}` | submit a Claude code turn (implement\|continue before the first snapshot; fix --sha after `decide fix`) |
| `nexus gemini {organize,docs,research,image,export-docs}` | submit a Gemini prose/research/native-image turn (organize\|docs\|research\|image\|export-docs) |
| `nexus wait` | bounded wait (<=30s) for task events |
| `nexus result` | read a finished turn's result |
| `nexus status` | overall or per-task status |
| `nexus snapshot` | commit worktree changes as a fixed snapshot SHA |
| `nexus verify {prepare,run,record}` | fixed-snapshot verification |
| `nexus review {prepare,record}` | local Codex code review of an exact snapshot SHA (prepare\|record) |
| `nexus decide` | record an explicit Codex decision |
| `nexus integrate` | check (and with --apply fast-forward) the accepted snapshot |
| `nexus pause` | stop sending new turns |
| `nexus resume` | resume a task |
| `nexus cancel` | cancel task, stop owned processes, keep files |
| `nexus manual` | release automation for manual work |
| `nexus support {list,show,claim,fulfill,block,cancel,request}` | support request queue |
| `nexus capability {list,set}` | capability registry |
| `nexus usage` | usage and quota observations |
| `nexus recover` | inspect unknown-outcome turns |
| `nexus reconcile` | explicitly settle an OUTCOME_UNKNOWN turn |
| `nexus cache {get,put,prune}` | local analysis cache |
| `nexus logs` | log viewer (reads state only; starts no workers) |
| `nexus benchmark {run,recovery,support,show}` | A/B/C persistence benchmark (live only with --live) |
| `nexus skill {validate}` | validate the skill package |
| `nexus install` | install the skill and launcher (prints the plan unless --execute) |
| `nexus uninstall` | uninstall the skill and launcher (prints the plan unless --execute) |

<!-- nexus:cli:end -->

</details>

See [delegation and filters](skill/references/commands.md), [configuration](config.example.json) and the optional [audited workflow](skill/references/audited.md).

## Recovery

The skill lives in `%USERPROFILE%\.agents\skills\nexus`. The quick start places `nexus.cmd` in `%NX%`. State and `config.json` live in `%NEXUS_HOME%`, which defaults to `%LOCALAPPDATA%\nexus`.

| Signal | Action |
| --- | --- |
| `PASS_WITH_DENIALS` | Exit code 1. Inspect the fields named by `next` in `evidence_path`, follow `denials_from` and verify affected work. |
| `review_hint` | Check relevant risks such as switching back after cancel, leaving during a save, failed readback, focus and enlarged text through completion. [Scope and limits](docs/TROUBLESHOOTING.md#검토-신호) |
| `review_gaps` | Resolve `failed` first. `missing` means a specific check could not be confirmed. Compare [the assertions](docs/DEVELOPMENT.md#선택형-검증-도구) with the behavior before accepting the draft. |
| `verification_warning` | Read the full log. Check for early truncation or an earlier nonzero exit masked by a successful final command. [Shell examples](docs/TROUBLESHOOTING.md#셸-종료-코드) |
| `record_warning` | Review local paths, temporary captures and session identifiers in the proposed text. |
| `OUTCOME_UNKNOWN` or `FAIL_MODEL` | Preserve partial changes. [Resolve each unknown input](skill/references/recovery.md) separately. Never resend automatically. |
| `FAIL_QUOTA` | Inspect partial work. Reconcile each unknown input. A quota pause stops new requests before evidence collection and provider checks. [Resume](skill/references/recovery.md) explicitly when authorized and capacity returns. |

Workspace checks cannot lock external editors or provide an OS sandbox. Cache hits and subscription savings vary. [Installation and use are allowed](LICENSE.md). Redistribution requires prior permission.

## Verification

<details>
<summary>Development checks and benchmark scope</summary>

```cmd
python -m pip install -r requirements-dev.txt
python -B -m compileall -q autodispatch scripts skill/scripts tests run.py
python -B run.py skill validate
python -B scripts\sync_readme.py --check
python -B scripts\check_repository.py
python -B scripts\run_tests.py
```

Run `node --test tests/test_probes.cjs` on Node.js 18+ to check the optional helpers. [Development guide](docs/DEVELOPMENT.md#선택형-검증-도구) · [Test cases](tests/test_probes.cjs)

For a completed Stagepass run with Nexus alone, `python scripts/stagepass_report.py RUN_DIRECTORY` compares the offline grade with the frozen case list. [Inputs and exit codes](docs/DEVELOPMENT.md#stagepass-사후-채점-확인) · [Read-only report tool](scripts/stagepass_report.py)

The test suite runs offline. `preflight` checks metadata without model calls. Earlier Windows smoke tests covered search, page reading, follow-up code and parallel research. The full live Claude A/B/C benchmark remains unmeasured.

**Measuring changes.** Compare complete runs of the same task, including quality, elapsed time and each provider’s usage. The report excludes cache reads from its comparison total. A smaller prompt alone cannot predict time or cost. [Measurement guide](docs/DEVELOPMENT.md#성능-비교)

**Historical comparisons** · The December 9 report covers the audited workflow in PR #4. Later reports describe the versions tested on those dates.

[Design v2](inputs/design-v2.md) · [Audited workflow](docs/COMPARISON_2026-12-09.md) · [Earlier workflow](docs/COMPARISON_FINAL_FLOW_2026-12-10.md) · [Follow-up requests](docs/COMPARISON_CODEX_ADDITIONS_2026-12-10.md) · [15 experiments](docs/BENCHMARK_REVIEW_2026-12-10.md) · [Frozen benchmark](benchmarks/inventory-reservation/README.md)

[Requirements](docs/REQUIREMENTS.md) · [Agent instructions](AGENTS.md) · [README guide](docs/README_RULES.md) · [Template](docs/README_TEMPLATE.md)

</details>

[Architecture](docs/ARCHITECTURE.md) · [Development](docs/DEVELOPMENT.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Performance review](docs/PERFORMANCE_REVIEW.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
