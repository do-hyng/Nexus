# Architecture

English · [한국어](#한국어) · [Example run](../README.md#how-it-works)

## From skill to shared engine

The Nexus skill coordinated work inside Codex. It assigned implementation to Claude Code and research and documentation to Antigravity. Codex verified the result, fixed defects and applied the documents.

The app and the command-line interface share the **local Nexus engine**. It selects the clients and coordinates each step. Codex is now one of the selectable clients. The planner can use one, two or three services. In a reviewed plan, the writer owns corrections and the reviewer has read-only access. The documentation step can write files when the plan allows it. The Windows package contains the engine and runs independently of the skill.

## Components

```mermaid
flowchart TD
    UI["App · Qt"] --> P["Local planner"]
    T["Terminal"] --> P
    P --> A["Check plan and permissions"]
    A --> S["Session · run one stage"]
    U["Follow-up"] --> Q["Project inbox"] --> S
    S <--> J[("Project journal")]
    S --> W{"Select one CLI worker"}
    W --> C["Codex · app-server"]
    W --> L["Claude Code · stream-json"]
    W --> G["Antigravity · ACP or stream-json"]
    C --> R["Record result and decide next step"]
    L --> R
    G --> R
    R -->|More work| S
    R -->|Finished or stopped| F["Show results and remaining issues"]
```

The three branches are alternatives. A single execution thread advances the plan in order. A separate pool handles short status and model lookups while Qt stays responsive. A project lock prevents two Nexus writing plans from editing the same folder at once.

When a file task finishes or the user stops it, the app saves the writing role in the encrypted conversation checkpoint. Stopping closes the interrupted client session. The next message carries conversation context without replaying a command or granting permission. A follow-up with an omitted object can continue that role when sent. Explicit task choices, read-only restrictions and model allowlists still apply. The client key includes service, role, model, effort and permissions. A matching native session receives the new request and any missed recent turns. The app does not use a second model to resolve the reference. Local copies use the selected file and verified destination without changing AI history.

### Permission boundaries

Nexus saves one default per project under **Settings → Permissions**. The **Permissions** menu below the message box and `/permissions` both set an in-memory choice for the current session. Neither sends a message to a service. Switching chats, changing projects or closing the app clears this choice. All three clients use the same selection. Changing modes clears repeat approvals and closes the previous workers. Full access requires a separate confirmation for the selected scope. Reviews stay read-only.

With **Approve for me** and all categories enabled, the app requests the client’s own reviewer for file tasks. Codex uses `auto_review` with its workspace sandbox, Claude Code uses `auto` with host prompts and Antigravity uses `auto` with its sandbox and ACP. Clients can resolve requests without prompting. Their policies differ. A service may decline an action outright or ask the user to decide. Nexus never answers a new prompt by guessing whether a command is safe.

Disabling a category switches additional requests back to host review. The app denies disabled categories. It keeps read-only checks, normal writing, native review and full access in separate sessions. Copying a file to a user-selected folder has a separate approval path.

### Decisions during a run

1. **Plan locally.** The planner uses the request, difficulty and strategy to choose stages. It checks readiness and model options through the relevant clients. Choosing a single provider applies to the entire request. Otherwise, per-request role overrides take precedence over saved roles and automatic preferences. A manual assignment must be available.
2. **Run on send.** The app uses the current session’s permissions. Sending a request does not authorize additional access. The app displays supported permission requests, file copy approvals and uncertain retries in the chat. The terminal keeps its own approval flow. A worker talks to the client's own CLI. Later stages can see the request, excerpts of prior results, reported file changes and blocked actions. The client controls its own account and usage reporting.
3. **Review when planned.** A clear pass skips the conditional fix and recheck. A request for changes gives the writer one correction and the reviewer one recheck. A blocked or inconclusive review stops automatic correction. A failed recheck stops subsequent stages, including documentation. A review verdict alone does not prove that tests ran.
4. **Handle follow-ups.** Nexus records additional instructions in the project inbox. Codex and Claude Code can take input during a turn. Antigravity receives pending input after the current response. During review, an approved writer can take over to apply the addition before a fresh review. Read-only requests cannot grant themselves write access.
5. **Resume carefully.** A session can be reused when the project, account, service, role, model, effort and access match. A new worker can receive up to four summarized exchanges. The app displays public assistant updates separately from technical logs and keeps them out of the next worker’s prompt. Stop closes the inbox, retires the interrupted client session and leaves the chat open. An unexpected interruption preserves a recovery checkpoint. The user can inspect the files and retry or end the task.

| Area | Main code | What to preserve |
| --- | --- | --- |
| App and dispatch | [window](../nexus_desktop/window.py), [engine](../nexus_desktop/engine.py) | Keep UI updates on the Qt thread. |
| Routing and execution | [planner](../nexus_terminal/planner.py), [session](../nexus_terminal/app.py), [workers](../nexus_terminal/workers.py) | Keep assignments explicit and serialize writes. |
| Client protocols | [providers](../nexus_terminal/providers.py), [Codex RPC](../nexus_terminal/codex_rpc.py), [Antigravity ACP](../nexus_terminal/agy_acp.py), [approvals](../nexus_terminal/approvals.py) | Match replies to a request and reject unsupported grants. |
| Working directory | [workspace](../nexus_terminal/workspace.py), [worker scratch](../nexus_terminal/scratch.py) | Associate history with the selected workspace, verify the selected output folder and reserve a temporary directory per worker. |
| History | [journal](../nexus_terminal/sessions.py), [library](../nexus_desktop/library.py) | Keep project records separate and recover without implicit replay. |
| Usage | [quota readers](../nexus_desktop/usage.py), [Claude Code](../nexus_desktop/claude_quota.py), [usage panel](../nexus_desktop/usage_panel.py) | Query the three connected clients in the background. Claude Code 2.1.358+ runs its local `/usage` command outside the project. Newer task events take priority over a pending reading. Keep balances separate from token counts. |
| Files | [outputs](../nexus_desktop/outputs.py), [exports](../nexus_desktop/exports.py) | Recheck ownership and content before copying or recycling. |

## 한국어

오른쪽 위 **사용량**은 연결된 세 서비스의 한도를 백그라운드에서 조회합니다. Claude Code 2.1.358 이상은 프로젝트 밖에서 내장 `/usage` 명령을 실행하며, 조회 중 새로 받은 작업별 한도 정보를 우선합니다. 앱에서 집계한 토큰으로 계정 잔량을 추정하지 않습니다.

[캘린더 예제와 실행 순서](../README.ko.md#작동-원리)

기존 Nexus 스킬은 Codex가 작업을 조율했습니다. Claude Code가 구현을, Antigravity가 조사와 문서 초안을 맡고 Codex가 검증·오류 수정·문서 반영을 담당했습니다.

현재는 앱과 터미널이 공유하는 **로컬 Nexus 엔진**이 실행 순서를 관리합니다. Codex도 선택 가능한 서비스 중 하나입니다. 검토자는 읽기 전용으로 확인하고 수정은 작성자가 맡습니다. 문서 담당은 승인된 범위에서 파일을 직접 작성할 수 있습니다. 앱에 실행 엔진이 포함돼 있어 기존 스킬을 설치할 필요가 없습니다.

대화 기록은 선택한 작업 공간에 연결합니다. 첫 파일 작업에서 정한 하위 폴더는 대화에 저장하며 다시 열 때 폴더의 식별 정보까지 대조합니다. 작업 프로세스별 임시 경로는 개별 잠금으로 보호하고 실행이 끝났거나 중단된 것으로 확인된 항목만 정리합니다.

파일 작업을 마치거나 사용자가 직접 중단하면 암호화된 대화 기록에 작성 역할을 남깁니다. 중단된 클라이언트 세션은 닫고 다음 메시지에 필요한 문맥을 전달합니다. 이전 명령을 다시 실행하거나 권한을 물려주지 않습니다. 같은 대화에서 대상을 생략하고 요청해도 해당 역할로 이어갑니다. 직접 지정한 작업 유형, 읽기 전용 권한과 모델 허용 목록은 그대로 적용합니다. 서비스·역할·모델·추론 강도·권한이 맞는 세션에는 새 요청과 중간에 빠진 최근 문답만 전달합니다. 해석을 위한 추가 모델 호출은 없고 파일 복사 기록은 AI 대화에 포함하지 않습니다.

**설정 → 권한**에서 프로젝트별 기본값을 저장합니다. 입력창 아래 **권한** 메뉴와 `/permissions`는 현재 세션의 권한을 메모리에만 보관합니다. 이 선택은 세 서비스에 공통으로 적용되며 AI에 메시지를 보내지 않습니다. 대화나 프로젝트를 바꾸거나 앱을 닫으면 기본값으로 돌아갑니다. 권한 모드를 변경하면 반복 승인과 기존 실행 연결을 해제합니다. 전체 허용은 선택한 범위에 대해 별도 확인을 거칩니다. 검토 단계는 읽기 전용을 유지합니다.

**자동 검토**에서 모든 항목이 켜져 있으면 파일 작업에 서비스 자체 자동 검토를 요청합니다. Codex는 작업 공간 샌드박스와 `auto_review`, Claude Code는 `auto`와 호스트 승인, Antigravity는 `auto`와 샌드박스·ACP를 사용합니다. 서비스에 따라 묻지 않고 실행하거나 차단할 수 있습니다. 직접 확인이 필요한 요청은 대화에 표시합니다.

항목을 하나라도 끄면 추가 권한은 앱에서 확인하며 끈 항목은 거부합니다. 읽기 전용, 일반 작성, 자동 검토, 전체 허용 세션은 분리합니다. 외부 폴더에 사본을 저장할 때는 별도 권한을 확인합니다.

위 구조도에서 세 갈래는 선택 가능한 경로입니다. 작업은 한 단계씩 진행하고, 로그인 상태와 모델 목록 조회는 별도로 처리합니다. 같은 폴더에 파일을 쓰는 두 Nexus 작업이 겹치지 않도록 프로젝트에 잠금을 겁니다.

1. **계획** — 요청·난이도·전략에 맞춰 필요한 단계를 고릅니다. 서비스 하나를 지정하면 전체 요청에 적용합니다. 그 외에는 이번 요청의 역할 설정, 저장한 역할 설정, 자동 배정 순으로 적용합니다. 직접 지정한 서비스를 쓸 수 없으면 실행을 멈춥니다.
2. **전송과 실행** — 앱은 요청을 보내면 현재 세션 권한으로 작업을 시작합니다. 전송만으로 권한을 확대하지 않습니다. 지원되는 추가 권한 요청, 사본 저장 승인과 결과가 불확실한 단계의 재실행 확인은 대화 안에 표시합니다. 터미널은 기존 승인 절차를 유지합니다. 각 단계에서 선택한 공식 CLI를 실행합니다. 다음 담당자에게 요청문, 앞 단계 결과 일부, 변경 파일과 차단된 동작을 전달할 수 있습니다. 계정과 사용량 보고는 각 CLI가 관리합니다.
3. **검토** — 검토가 포함된 계획에서 통과하면 수정과 재검토는 건너뜁니다. 수정이 필요하면 작성자가 한 차례 고치고 검토자가 다시 확인합니다. 검토가 막히거나 판정이 불분명하면 자동 수정은 중단합니다. 재검토를 통과하지 못하면 뒤의 문서 작업도 멈춥니다. 실제 테스트 실행 여부는 검토 판정과 별도로 확인해야 합니다.
4. **추가 요청** — 프로젝트별 대기열에 저장합니다. Codex와 Claude Code는 작업 도중에도 받을 수 있고 Antigravity는 응답이 끝난 뒤 받습니다. 검토 중에는 기존 작성자가 추가 요청을 반영한 뒤 새로 검토합니다. 읽기 전용 요청이 자동으로 쓰기 권한을 얻지는 않습니다.
5. **복구** — 프로젝트·계정·서비스·역할·모델·추론 강도·권한이 맞으면 세션을 재사용할 수 있습니다. 새 담당자에게는 최근 최대 네 차례의 대화 요약을 전달할 수 있습니다. 앱은 공개된 중간 설명을 실행 기록과 구분해 표시하며 다음 담당자에게 별도로 보내지 않습니다. 사용자가 **중단**을 누르면 추가 요청 대기열과 해당 작업의 연결을 닫고 같은 대화에서 다음 메시지를 받습니다. 예기치 않게 연결이 끊기면 복구 기록을 남깁니다. 파일을 확인한 뒤 재시도하거나 작업을 종료할 수 있습니다.
