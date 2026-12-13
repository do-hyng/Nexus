# Nexus

**English** · [한국어](README.ko.md)

**Codex orchestrates development in one terminal.** Claude Code implements and tests changes. Antigravity (Gemini Neon) researches questions and drafts documentation.

[Quick start](#quick-start) · [Architecture](#architecture) · [Concurrency](#concurrency) · [Commands](#commands) · [Recovery](#recovery)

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

```mermaid
flowchart TD
    U(["User request"]) --> C["Codex · choose a route"]
    C -->|Q&A or review| Q(["Codex · answer"])
    C -->|Feature request| A["Claude · build"]
    C -.->|Independent lookup| N["Neon · research"]
    A --> T["Claude · test and fix"]
    T -->|Handoff| V["Codex · verify and repair"]
    N -.->|Findings| V
    C -->|Docs only| D["Neon · draft docs"]
    V -->|With docs| D
    V -->|No docs| F(["Codex · report results"])
    D --> P["Codex · review and apply"]
    P --> F
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class C,Q,V,P,F codex
    class A,T claude
    class N,D neon
```

Dotted arrows mark optional research. If a design depends on a finding, Codex gets it **before** implementation. Codex publishes only on request.

### Runtime map

| Stage | Source | What happens |
| --- | --- | --- |
| 1 · Route | [Skill](skill/SKILL.md) · [CLI](autodispatch/cli.py) | Codex handles reviews directly. Route other work through `delegate code`, `research` or `record`. |
| 2 · Session | [thin.py](autodispatch/thin.py) · [preflight.py](autodispatch/preflight.py) | `delegate` checks the provider and opens or resumes a session. `submit` checks for conflicting writers. |
| 3 · Dispatch | [controller.py](autodispatch/controller.py) · [store.py](autodispatch/store.py) | `cmd_turn` checks capacity. Nexus records the workspace baseline before a new code turn. |
| 4 · Run | [worker.py](autodispatch/worker.py) · [Claude](autodispatch/adapters/claude.py) · [Neon](autodispatch/adapters/agy.py) | The worker sends input to the provider. Nexus checks the actual model, permissions and outcome. |
| 5 · Review | [Instructions](autodispatch/prompts.py) · [Handoff](autodispatch/thin.py) | `result_view` returns evidence. Codex compares changes with the baseline, tests fixes and decides when to finish. |
| 6 · Record | [record_context.py](autodispatch/record_context.py) · [record_apply.py](autodispatch/record_apply.py) | `build_git_diff_source` selects evidence. `apply_record` validates the reviewed proposal before writing. |

<details>
<summary>Implementation · queue, handoff and regression checks</summary>

**From a new request to a result** · [Function call graph](docs/ARCHITECTURE.md#delegate-code)

```mermaid
flowchart TD
    C["Codex · delegate code"] --> P["Project and preflight"]
    P --> W{"Writer conflict?"}
    W -->|Yes| B["Reject second writer"]
    W -->|No| Q["QUEUED · wait for capacity"]
    Q -->|Slot available| G["Capture baseline"]
    G --> A["Claude · build and test"]
    M["Codex · verbatim addition"] -.->|Same session| A
    A -->|Completed| H["Compare with baseline"]
    H --> R["Codex · review the changes"]
    A -->|OUTCOME_UNKNOWN| X["Preserve files and inspect"]
    X --> Y["recover → reconcile"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class C,M,R codex
    class A claude
```

A busy provider queues work. A competing writer in the same workspace is blocked. Use `--session` for additions. Check each handle before handoff. [Resolve uncertain outcomes](skill/references/recovery.md) without resending automatically.

**What happens after handoff**

```mermaid
flowchart TD
    R["Codex · inspect paths"] --> T["Codex · select checks"]
    T --> E{"Check results?"}
    E -->|Defect| F["Codex · reproduce and fix"]
    F --> K["Codex · regression test"]
    K --> L["Codex · retest changes"]
    L --> E
    E -->|Missing evidence| U["Codex · inspect gaps"]
    U -->|Can verify| T
    U -->|Blocked| B["Codex · report limits"]
    E -->|Verified| V["Codex · save results"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    class R,T,F,K,L,U,B,V codex
```

Each role chooses its checks. Read relevant ranges first and reuse current evidence. If a new feature arrives, pause conflicting edits, preserve fixes and return to the same Claude session.

| When relevant | Vary | Observe |
| --- | --- | --- |
| Layout | Narrow widths, larger text and longer content together | Clipping and overlap inside components, reachable controls |
| Interaction | Reopen quickly, click or use the keyboard while events settle | Active view, focus and the target of each action |
| Persistence | Competing edits, failed saves and reloads | Compare record IDs, counts and recovered values with the baseline |

</details>

<details>
<summary>Documentation · file selection, preview and safe writes</summary>

**Which file bodies reach Neon?**

For a verified code change, use `delegate record` with `--context-only --from-git-diff --diff-summary`. Attach a UTF-8 result log with `--context-file` after active turns settle. This filter controls the record snapshot. Claude and Codex can still inspect files needed for the task.

```mermaid
flowchart TD
    S["Git status and logs"] --> G["Exclude protected paths"]
    G --> L{"Result in log?"}
    L -->|No| K["Keep eligible text"]
    L -->|Yes| F["Filter untracked artifacts"]
    F --> I{"Code in scope?"}
    I -->|No| K
    I -->|Yes| P["Keep implementation"]
    P --> D{"CSS or test details?"}
    D -->|Yes| A["Include requested bodies"]
    D -->|No| O["Skip secondary bodies"]
    K --> Z["Diff and shared evidence"]
    A --> Z
    O --> Z
    Z --> N["Neon · read-only draft"]
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class N neon
```

- `--diff-path` narrows the set and `--diff-exclude` removes paths. With `--diff-summary`, a broad glob keeps automatic selection. An exact included file keeps its body. Without filters, selection is automatic.
- A result log can show a failure. It controls selection, never approval. CSS-only changes keep their evidence. Automatic summaries skip untracked caches and limit Git line counts to retained paths. A note about who ran tests does not request test code. See [filters and overrides](skill/references/commands.md).

**How a proposal becomes a document**

```mermaid
flowchart TD
    N["Neon · proposal"] --> R["Codex · verify claims"]
    R -->|PR or commit text| T["Codex · review prose only"]
    R -->|Structured files| P["apply-record · preview"]
    P --> H{"Valid targets?"}
    H -->|No| B["Stop and inspect changes"]
    H -->|Approved| A["apply-record --apply"]
    A --> V["Recheck writer and targets"]
    V -->|Clear| W["Write one file at a time"]
    V -->|Conflict| B
    W -->|Partial write| X["Codex · applied_files"]
    W -->|Complete| Y["Codex · verify final diff"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class R,T,A,X,Y codex
    class N neon
```

Use `--structured` for file proposals. Check `record_warning`, figures and commands against actual output. Preview without `--apply`. If a write fails, inspect `details.applied_files` before retrying.

</details>

<details>
<summary>Follow-ups, delivery timing and model checks</summary>

Send the original file with `--message-file` to preserve line endings. Pipe chat as UTF-8 with `--message-file -`. Keep host instructions separate. Claude can accept input before the current tool finishes.

```mermaid
flowchart TD
    C["Codex · file or UTF-8 input"] --> B{"Valid text within 4 MiB?"}
    B -->|No| X["Stop before delegation"]
    B -->|Yes| Q["Nexus · same session queue"]
    Q --> S["Input sent"]
    S --> K["Receipt acknowledged"]
    S --> T["Claude · observed start"]
    T --> J{"Shared response?"}
    J -->|Yes| H["Review evidence once"]
    J -->|No| I["Review the separate result"]
    H --> V["Codex · check every handle"]
    I --> V
    K -.->|Wait for evidence| V
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class C,H,I,V codex
    class T claude
```

For joined requests, `delivery_ms` separates `submit_to_send` from `send_to_start`. A missing start is `null`. An acknowledgement confirms receipt only. The same `accounting_turn_id` identifies shared work.

When captured, `delegate` and `apply-record` return compact JSON with the same fields and exit codes. The terminal keeps indentation.

Opus is required for code, final answers, `Agent` and `WebFetch`. Claude Code chooses the `WebSearch` helper. Nexus checks the call ID, completion and usage before accepting a different search model. A mismatch stops the turn with `FAIL_MODEL`. Automatic fallback is disabled.

```mermaid
flowchart TD
    S["Claude Code · run task"] --> A["Answer · Agent · WebFetch"]
    S -->|Search| W["WebSearch · auto helper"]
    A --> P["Check Opus 5.5"]
    W --> E["Call ID and result"]
    W --> U["Requests and model usage"]
    P --> Q{"Model and evidence match?"}
    E --> Q
    U --> Q
    Q -->|Yes| H["Log model and count"]
    H --> OK(["Continue on Opus"])
    Q -->|Unapproved model| X["FAIL_MODEL · stop"]
    X --> R["Inspect before recovery"]
    classDef model fill:#D97757,stroke:#93432C,color:#081413
    classDef pass fill:#086459,stroke:#40AD99,color:#FFFFFF
    classDef stop fill:#8E293F,stroke:#E7788A,color:#FFFFFF
    class S,A,W model
    class H,OK pass
    class X,R stop
```

A large independent draft can overlap review. Codex reconciles it with the final checks. When a session switches between Markdown prose and `--structured` proposals, Nexus refreshes the output format and preserves the read scope.

</details>

## Concurrency

The default is **one Claude job and two Neon jobs** per shared Nexus state directory. A native subagent uses its provider’s own limits. A second terminal cannot start another Nexus writer in the same workspace.

```mermaid
flowchart TD
    U["Two coding requests"] --> W{"Same workspace?"}
    W -->|Yes| S["One writer only"]
    W -->|No| C{"Claude capacity"}
    C -->|Default 1| A["Claude · A runs, B waits"]
    A -->|A hands off| H["Slot released"]
    H --> R["Codex · verify A"]
    H --> B["Claude · start B"]
    C -->|Set to 2| P["Claude · run A and B"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class R codex
    class A,B,P claude
```

<details>
<summary>Neon · research, independent drafts and two available slots</summary>

Example after Claude hands off. Codex can review while Neon researches an independent question and drafts a large, independent document. Prepare the frozen evidence while the session is idle.

```mermaid
flowchart TD
    A["Claude · handoff"] --> C["Codex · split the work"]
    C --> V["Codex · verify changes"]
    C -.->|Slot 1| D["Neon · delegate record"]
    C -.->|Slot 2| R["Neon · delegate research"]
    R --> S["Neon · source checks"]
    D --> P["Neon · draft from copy"]
    V --> J["Codex · collect results"]
    S --> J
    P --> J
    J --> E{"Draft still accurate?"}
    E -->|No| F["Neon · revise in session"]
    F --> H["Codex · final review"]
    E -->|Yes| H
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class C,V,J,H codex
    class A claude
    class R,D,S,P,F neon
```

Start the draft with the frozen inputs before launching research in the same Nexus session. Research uses its own read-only conversation. Collect every result before adding new evidence. For routine docs, wait for verification and request one draft.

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
| `PASS_WITH_DENIALS` | Exit code 1. Check `evidence_path` and any `denials_from` reference. Use `--include-response` for a bounded preview. |
| `verification_warning` or `record_warning` | Check the original exit code, or remove local paths and session IDs before publishing a document. |
| `OUTCOME_UNKNOWN` or `FAIL_MODEL` | Preserve partial changes and inspect the evidence. [Resolve unknown outcomes manually](skill/references/recovery.md). Never resend automatically. |

Workspace checks cannot lock external editors or provide an OS sandbox. Cache hits and subscription savings vary. [Installation and use are allowed](LICENSE.md). Redistribution requires prior permission.

## Verification

<details>
<summary>Development checks and benchmark scope</summary>

```cmd
python -m pip install -r requirements-dev.txt
python -B -m compileall -q autodispatch scripts tests run.py
python -B run.py skill validate
python -B scripts\sync_readme.py --check
python -B scripts\check_repository.py
python -B scripts\run_tests.py
```

The test suite runs offline. `preflight` checks metadata without model calls. Earlier Windows smoke tests covered search, page reading, follow-up code and parallel research. The full live Claude A/B/C benchmark remains unmeasured.

**Separate web evaluator.** On a machine with at least 20 logical processors, raising the parallel app limit from three to five reduced the time to recheck ten apps by about 49%. This measures evaluator throughput only. Nexus provider limits were unchanged.

```mermaid
flowchart LR
    A["Same 10 apps"] --> B["Earlier · 3 at once"]
    A --> C["Updated · 3 at once"]
    A --> D["Updated · 5 at once"]
    B --> X["155.39 s"]
    C --> Y["155.37 s"]
    D --> Z["79.27 s and 79.31 s"]
```

**Original design and comparison reports**

[Design v2](inputs/design-v2.md) · [Audited workflow](docs/COMPARISON_2026-12-09.md) · [Earlier workflow](docs/COMPARISON_FINAL_FLOW_2026-12-10.md) · [Follow-up requests](docs/COMPARISON_CODEX_ADDITIONS_2026-12-10.md) · [15 experiments](docs/BENCHMARK_REVIEW_2026-12-10.md) · [Frozen benchmark](benchmarks/inventory-reservation/README.md)

[Requirements](docs/REQUIREMENTS.md) · [Agent instructions](AGENTS.md) · [README guide](docs/README_RULES.md) · [Template](docs/README_TEMPLATE.md)

</details>

[Architecture](docs/ARCHITECTURE.md) · [Development](docs/DEVELOPMENT.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Performance review](docs/PERFORMANCE_REVIEW.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md)
