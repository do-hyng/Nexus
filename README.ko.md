# Nexus

[English](README.md) · **한국어**

**터미널 하나에서 Codex가 개발을 지휘합니다.** Claude Code는 구현과 자체 검증을, Antigravity(Gemini Neon)는 조사와 문서 작성을 맡습니다.

[빠른 시작](#빠른-시작) · [구조](#구조) · [동시 실행](#동시-실행) · [명령어](#명령어) · [복구](#복구)

## 빠른 시작

Windows에서 Git, `PATH`에 등록한 Python 3.10 이상, Windows PowerShell 5.1 또는 PowerShell 7이 필요합니다. Codex, Claude Code(`claude`), Antigravity CLI(`agy`)를 설치하고 각자 구독 계정으로 로그인하세요. 별도 유료 API 키는 필요하지 않습니다.

쓰기 가능한 폴더에서 **명령 프롬프트**(CMD)를 열고 실행합니다. PowerShell 7을 쓰려면 아래 명령의 `powershell`을 `pwsh`로 바꾸세요.

```cmd
git clone https://github.com/do-hyng/Nexus.git
cd Nexus
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Apply -LauncherDir "%NX%"
"%NX%\nexus.cmd" skill validate
"%NX%\nexus.cmd" preflight --provider all
```

Git 프로젝트에서 **새 Codex 세션**을 열고 대화창에 입력합니다. `$nexus`를 명시한 요청에만 스킬이 실행됩니다.

```text
$nexus 이 프로젝트에 날짜 포맷 함수와 단위 테스트를 추가하고 검증해 줘.
```

<details>
<summary>업데이트·제거·설치 진단</summary>

변경 사항이 없는 복제 폴더에서 설치 때와 같은 런처 경로를 사용하세요. 새 CMD 창에서는 `NX`를 다시 지정합니다. 필요한 명령 묶음만 실행하세요.

```cmd
REM 업데이트
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
git pull --ff-only
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Apply -LauncherDir "%NX%"
```

```cmd
REM 제거
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\uninstall.ps1 -Apply -LauncherDir "%NX%"
```

한글·공백·느낌표가 든 경로를 지원합니다. 콘솔이 분리된 환경에서 별도 설치한 Python을 찾지 못하면 `NEXUS_PYTHON`에 실행 파일 전체 경로를 지정하세요. `"%NX%\nexus.cmd" doctor`로 로컬 상태를, `status`로 작업 상태를 확인합니다.

</details>

## 구조

| 역할 | 모델과 추론 강도 | 담당 업무 |
| --- | --- | --- |
| ![Codex](docs/roles/codex.svg) | 사용자 설정 | **메인 오케스트레이터** · 요청 배분, 독립 검증과 오류 수정, 문서 승인, 요청 시 Git 처리 |
| ![Claude](docs/roles/claude.svg) | `claude-opus-5-5` · `high` | UI와 구현 설계, 코드·테스트 작성, 자체 검증, 추가 요청 반영 |
| ![Antigravity](docs/roles/antigravity.svg) | `gemini-4-neon-xhigh` · `xhigh` | 병렬 조사와 검증 근거 기반 문서 작성. 파일 편집과 명령 실행은 차단 |

### 요청 처리 흐름

```mermaid
flowchart TD
    U(["사용자 요청"]) --> C["Codex · 요청 분류"]
    C -->|질문·리뷰| Q(["Codex · 직접 답변"])
    C -->|기능 개발| A["Claude · 설계와 구현"]
    C -.->|독립 조사| N["Neon · 읽기 전용 조사"]
    A --> T["Claude · 자체 검증과 수정"]
    T -->|인계| V["Codex · 독립 검증과 보완"]
    N -.->|조사 결과| V
    C -->|문서만 요청| D["Neon · 근거 기반 초안"]
    V -->|문서 필요| D
    V -->|문서 생략| F(["Codex · 결과 보고"])
    D --> P["Codex · 검토 후 반영"]
    P --> F
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class C,Q,V,P,F codex
    class A,T claude
    class N,D neon
```

점선은 선택적 조사입니다. 설계에 꼭 필요한 조사는 **구현 전**에 끝냅니다. Git 배포는 사용자가 요청한 경우에만 진행합니다.

### 실행 구조와 소스 위치

| 단계 | 소스 | 처리 내용 |
| --- | --- | --- |
| 1 · 분류 | [스킬](skill/SKILL.md) · [CLI](autodispatch/cli.py) | Codex가 리뷰를 직접 맡습니다. 구현·조사·기록은 각각 `delegate code`, `research`, `record`로 보냅니다. |
| 2 · 세션 | [thin.py](autodispatch/thin.py) · [preflight.py](autodispatch/preflight.py) | `delegate`가 공급자를 확인하고 세션을 열거나 이어 갑니다. `submit`이 쓰기 충돌을 확인합니다. |
| 3 · 배정 | [controller.py](autodispatch/controller.py) · [store.py](autodispatch/store.py) | `cmd_turn`이 동시 실행 한도를 확인합니다. 새 구현 작업을 보내기 전에 작업 폴더의 상태를 기록합니다. |
| 4 · 실행 | [worker.py](autodispatch/worker.py) · [Claude](autodispatch/adapters/claude.py) · [Neon](autodispatch/adapters/agy.py) | 워커가 요청을 보냅니다. Nexus가 실제 모델, 권한과 실행 결과를 확인합니다. |
| 5 · 검증 | [구현 지침](autodispatch/prompts.py) · [인계](autodispatch/thin.py) | `result_view`가 근거를 반환합니다. Codex가 변경 전후를 대조하고 수정 결과를 검증해 완료 여부를 판단합니다. |
| 6 · 기록 | [record_context.py](autodispatch/record_context.py) · [record_apply.py](autodispatch/record_apply.py) | `build_git_diff_source`가 근거를 선별합니다. `apply_record`가 검토한 제안을 검사한 뒤 저장합니다. |

<details>
<summary>구현 경로 · 대기열, 인계와 회귀 검증</summary>

**새 요청이 실행되는 과정** · [함수 호출 경로](docs/ARCHITECTURE.md#delegate-code)

```mermaid
flowchart TD
    C["Codex · delegate code"] --> P["프로젝트와 공급자 확인"]
    P --> W{"다른 세션이 쓰는 중?"}
    W -->|예| B["두 번째 쓰기 요청 차단"]
    W -->|아니요| Q["QUEUED · 실행 순서 대기"]
    Q -->|자리 확보| G["변경 전 상태 기록"]
    G --> A["Claude · 구현과 자체 검증"]
    M["Codex · 추가 요청 원문"] -.->|같은 세션| A
    A -->|완료| H["변경 전후 대조"]
    H --> R["Codex · 변경 내용 검토"]
    A -->|OUTCOME_UNKNOWN| X["파일 보존 후 조사"]
    X --> Y["recover → reconcile"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class C,M,R codex
    class A claude
```

공급자 한도가 차면 대기합니다. 같은 작업 폴더의 쓰기 충돌은 차단합니다. 추가 요청은 `--session`으로 보내고 인계 전에 각 요청의 결과를 확인합니다. 결과가 불명확하면 자동으로 다시 보내지 않고 [복구 절차](skill/references/recovery.md)를 따릅니다.

**인계 이후의 검증과 수정**

```mermaid
flowchart TD
    R["Codex · 변경·새 파일 확인"] --> T["Codex · 검사 범위 선택"]
    T --> E{"검증 결과는?"}
    E -->|결함| F["Codex · 재현 후 수정"]
    F --> K["Codex · 회귀 테스트 추가"]
    K --> L["Codex · 영향 범위 재검증"]
    L --> E
    E -->|근거 부족| U["Codex · 누락 원인 확인"]
    U -->|확인 가능| T
    U -->|확인 불가| B["Codex · 미확인 범위 보고"]
    E -->|검증 완료| V["Codex · 결과 보존"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    class R,T,F,K,L,U,B,V codex
```

각자 필요한 검사를 선택합니다. 관련 부분부터 읽고 유효한 결과는 재사용합니다. 새 기능 요청이 들어오면 충돌할 수 있는 작업을 멈추고 기존 수정 사항을 보존한 뒤 같은 Claude 세션으로 보냅니다.

| 검증 예시 | 바꿔 볼 조건 | 확인할 결과 |
| --- | --- | --- |
| 화면 배치 | 좁은 화면, 큰 글자, 긴 내용을 조합 | 요소 안쪽의 잘림과 겹침, 조작 가능 여부 |
| 상호작용 | 지연 이벤트 도중 빠르게 다시 열기, 클릭과 키보드 입력 | 현재 화면, 초점과 실제 입력 대상 |
| 저장과 복구 | 동시 편집, 저장 실패와 새로고침 | 기준 상태와 저장 대상, 개수, 복구된 값 대조 |

</details>

<details>
<summary>문서 경로 · 파일 선별, 미리보기와 저장</summary>

**어떤 파일 본문이 Neon에 전달되나요?**

구현 검증 후 `delegate record`에 `--context-only --from-git-diff --diff-summary`를 사용합니다. 진행 중인 작업이 끝나면 `--context-file`로 UTF-8 결과 로그를 첨부합니다. 이 필터는 기록용 자료를 선별합니다. Claude와 Codex는 작업에 필요한 파일을 직접 확인할 수 있습니다.

```mermaid
flowchart TD
    S["Git 변경 목록과 첨부 자료"] --> G["보호 경로 제외"]
    G --> L{"결과 로그 있음?"}
    L -->|아니요| K["범위 안의 본문 유지"]
    L -->|예| F["미추적 임시 파일 선별"]
    F --> I{"구현 변경 있음?"}
    I -->|아니요| K
    I -->|예| P["구현 변경 유지"]
    P --> D{"CSS·테스트 상세 요청?"}
    D -->|예| A["요청한 본문 포함"]
    D -->|아니요| O["보조 본문 생략"]
    K --> Z["선별한 변경과 공용 근거"]
    A --> Z
    O --> Z
    Z --> N["Neon · 읽기 전용 초안 작성"]
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class N neon
```

- `--diff-path`로 범위를 좁히고 `--diff-exclude`로 제외합니다. `--diff-summary`를 함께 쓰면 넓은 패턴에서도 자동 선별하며 정확히 지정한 파일은 본문을 유지합니다. 경로 필터가 없으면 자동 선별이 기본입니다.
- 실패 로그도 선별 근거가 될 수 있습니다. 통과 여부는 별도로 판단합니다. CSS만 수정했다면 그 내용을 보존합니다. 자동 요약은 미추적 캐시를 건너뛰고 포함한 파일만 Git 줄 수를 계산합니다. 검증 담당자를 적는 것만으로 테스트 코드를 요청한 것으로 보지 않습니다. [필터와 수동 선택](skill/references/commands.md)

**제안이 문서로 반영되는 과정**

```mermaid
flowchart TD
    N["Neon · 문서 제안"] --> R["Codex · 근거와 경고 확인"]
    R -->|PR·커밋 문안| T["Codex · 문안 검토"]
    R -->|구조화된 파일 제안| P["apply-record · 미리보기"]
    P --> H{"경로·해시 유효?"}
    H -->|아니요| B["중단 후 변경 확인"]
    H -->|검토 후 승인| A["apply-record --apply"]
    A --> V["쓰기 충돌과 대상 재확인"]
    V -->|이상 없음| W["파일별 저장"]
    V -->|충돌| B
    W -->|일부 저장| X["Codex · applied_files 확인"]
    W -->|저장 완료| Y["Codex · 최종 변경 확인"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class R,T,A,X,Y codex
    class N neon
```

파일 제안에는 `--structured`를 사용합니다. `record_warning`과 수치·명령을 실제 출력과 대조합니다. `--apply`를 빼면 미리보기만 합니다. 저장 도중 오류가 나면 재시도 전에 `details.applied_files`를 확인합니다.

</details>

<details>
<summary>추가 요청·전달 시간·모델 검사</summary>

줄바꿈을 유지하려면 `--message-file`로 원본 파일을 보냅니다. 채팅은 UTF-8로 `--message-file -`에 넘깁니다. 실행 지시는 분리합니다. Claude는 도구가 실행 중일 때도 추가 요청을 받을 수 있습니다.

```mermaid
flowchart TD
    C["Codex · 파일 또는 UTF-8"] --> B{"유효한 4 MiB 이하 텍스트?"}
    B -->|아니요| X["위임 전 오류 반환"]
    B -->|예| Q["Nexus · 같은 세션의 대기열"]
    Q --> S["입력 전송"]
    S --> K["접수 확인"]
    S --> T["Claude · 처리 시작 관측"]
    T --> J{"한 응답에 합류했나?"}
    J -->|예| H["공유 근거 한 번 확인"]
    J -->|아니요| I["별도 결과 확인"]
    H --> V["Codex · 모든 요청 결과 대조"]
    I --> V
    K -.->|결과 대기| V
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class C,H,I,V codex
    class T claude
```

합류 요청의 `delivery_ms`는 제출부터 전송까지(`submit_to_send`)와 전송부터 처리 시작까지(`send_to_start`)를 나눕니다. 시작을 관측하지 못하면 `null`입니다. 접수만으로 완료를 판단하지 않습니다. `accounting_turn_id`가 같으면 공유 결과입니다.

`delegate`와 `apply-record`의 출력은 터미널에서 들여쓰고, 다른 프로그램으로 넘길 때 한 줄로 줄입니다. JSON 필드와 종료 코드는 같습니다.

코딩·최종 답변·`Agent`·`WebFetch`에는 Opus를 적용합니다. `WebSearch` 보조 모델만 Claude Code가 선택합니다. Nexus가 검색 ID·완료 기록·사용량을 대조하며, 허용 조건에 맞지 않으면 `FAIL_MODEL`로 중단합니다. 자동 하향은 없습니다.

```mermaid
flowchart TD
    S["Claude Code · 작업 실행"] --> A["답변 · Agent · WebFetch"]
    S -->|웹 검색 시| W["WebSearch · 자동 선택"]
    A --> P["Opus 5.5 고정 확인"]
    W --> E["호출 ID와 완료 기록"]
    W --> U["요청 수와 모델별 사용량"]
    P --> Q{"모델과 근거 일치?"}
    E --> Q
    U --> Q
    Q -->|확인| H["검색 모델과 횟수 기록"]
    H --> OK(["Opus로 후속 작업"])
    Q -->|미승인 모델| X["FAIL_MODEL · 중단"]
    X --> R["기록 확인 후 수동 복구"]
    classDef model fill:#D97757,stroke:#93432C,color:#081413
    classDef pass fill:#086459,stroke:#40AD99,color:#FFFFFF
    classDef stop fill:#8E293F,stroke:#E7788A,color:#FFFFFF
    class S,A,W model
    class H,OK pass
    class X,R stop
```

독립적인 대형 문서는 검토와 병행해 초안을 만들고 최종 결과와 대조합니다. 같은 세션에서 일반 문서와 `--structured` 제안을 전환하면 읽기 권한을 유지한 채 출력 형식만 다시 안내합니다.

</details>

## 동시 실행

같은 Nexus 상태 폴더의 기본 한도는 **Claude 1개, Neon 2개**입니다. 각 공급자의 하위 에이전트 한도는 별도입니다. 터미널을 하나 더 열어도 같은 작업 폴더에 두 번째 Nexus 작성자를 실행할 수 없습니다.

```mermaid
flowchart TD
    U["구현 요청 2개"] --> W{"같은 작업 폴더인가?"}
    W -->|예| S["작성자 1개만 허용"]
    W -->|아니요| C{"Claude 동시 실행 한도"}
    C -->|기본값 1| A["Claude · A 실행, B 대기"]
    A -->|A 인계| H["실행 자리 확보"]
    H --> R["Codex · A 검증"]
    H --> B["Claude · B 시작"]
    C -->|2로 설정| P["Claude · A와 B 동시 실행"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class R codex
    class A,B,P claude
```

<details>
<summary>Neon · 조사와 문서 초안을 두 자리에서 병행하는 경우</summary>

Claude가 작업을 인계한 뒤의 예시입니다. Codex가 검토하는 동안 Neon은 독립적인 질문을 조사하고 검증과 독립적인 대규모 문서의 초안을 작성할 수 있습니다. 근거 사본은 해당 세션에 진행 중인 작업이 없을 때 준비합니다.

```mermaid
flowchart TD
    A["Claude · 작업 인계"] --> C["Codex · 작업 분리"]
    C --> V["Codex · 변경 검증"]
    C -.->|첫 번째 자리| D["Neon · delegate record"]
    C -.->|두 번째 자리| R["Neon · delegate research"]
    R --> S["Neon · 출처별 조사"]
    D --> P["Neon · 고정 사본으로 초안"]
    V --> J["Codex · 결과 회수"]
    S --> J
    P --> J
    J --> E{"초안과 결과 일치?"}
    E -->|아니요| F["Neon · 같은 세션 정정"]
    F --> H["Codex · 최종 대조"]
    E -->|예| H
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class C,V,J,H codex
    class A claude
    class R,D,S,P,F neon
```

하나의 Nexus 세션에서는 고정한 근거로 초안을 먼저 시작하고, 별도 읽기 전용 대화에서 조사를 진행합니다. 새 근거를 첨부하기 전에 진행 중인 작업의 결과를 모두 확인합니다. 일반 문서는 검증이 끝난 뒤 한 번만 요청합니다.

</details>

서로 다른 프로젝트에서 Claude를 동시에 쓰려면 다음 명령을 실행하세요. 기본값으로 복원하려면 `2`를 `1`로 바꿉니다. 한도를 낮춰도 진행 중인 작업은 끝까지 실행됩니다.

```cmd
"%NX%\nexus.cmd" config set workers.max_busy_per_provider.claude 2
```

## 명령어

<details>
<summary>전체 CLI 명령 표</summary>

<!-- nexus:cli:start -->

전역 옵션 `nexus [--state-root STATE_ROOT] [--owner-pid OWNER_PID] [--version] <command> ...`

| 명령 | 설명 |
| --- | --- |
| `nexus delegate {code,record,research}` | Claude에 구현, Neon에 기록·조사를 맡기고 결과 대기 |
| `nexus apply-record` | 검토한 문서 제안 확인 및 `--apply`로 반영 |
| `nexus bootstrap` | 상태 폴더 초기화 |
| `nexus config {show,set} [key] [value]` | 설정 조회 및 변경 |
| `nexus profile` | 모델 프로필 목록 조회 |
| `nexus preflight` | 모델 호출 없이 공급자 준비 상태 확인 |
| `nexus doctor` | 로컬 상태 진단 |
| `nexus controller {start,stop,status,run}` | 백그라운드 컨트롤러 관리 |
| `nexus activate` | 프로젝트에 Nexus 활성화 |
| `nexus deactivate` | 프로젝트 비활성화 및 워커 종료 |
| `nexus task {create,show,list}` | 작업 생성·조회·목록 확인 |
| `nexus claude {implement,continue,fix}` | 감사 모드에서 첫 스냅샷 전 구현, 수정 결정 후 지정 SHA 수정 |
| `nexus gemini {organize,docs,research,image,export-docs}` | Gemini에 정리·문서·조사·이미지 작업 요청 |
| `nexus wait` | 작업 이벤트를 최대 30초 대기 |
| `nexus result` | 완료된 요청 결과 조회 |
| `nexus status` | 전체 또는 개별 작업 상태 조회 |
| `nexus snapshot` | 작업 트리 변경을 커밋해 스냅샷 생성 |
| `nexus verify {prepare,run,record}` | 지정한 스냅샷 검증 |
| `nexus review {prepare,record}` | 지정한 스냅샷의 Codex 로컬 리뷰 준비·기록 |
| `nexus decide` | Codex의 명시적 판단 기록 |
| `nexus integrate` | 승인된 스냅샷 확인 및 `--apply`로 빠른 병합 |
| `nexus pause` | 새 요청 전송 일시 정지 |
| `nexus resume` | 작업 재개 |
| `nexus cancel` | 파일을 보존하며 작업과 소유 프로세스 중단 |
| `nexus manual` | 수동 작업으로 전환 |
| `nexus support {list,show,claim,fulfill,block,cancel,request}` | 지원 요청 대기열 관리 |
| `nexus capability {list,set}` | 사용 가능한 기능 조회·설정 |
| `nexus usage` | 사용량과 한도 관측 기록 조회 |
| `nexus recover` | 결과가 불명확한 요청 확인 |
| `nexus reconcile` | `OUTCOME_UNKNOWN` 요청의 처리 결과 확정 |
| `nexus cache {get,put,prune}` | 로컬 분석 캐시 관리 |
| `nexus logs` | 워커 실행 없이 상태 로그 조회 |
| `nexus benchmark {run,recovery,support,show}` | A/B/C 벤치마크 실행·조회. 실제 호출에는 `--live` 필요 |
| `nexus skill {validate}` | 스킬 패키지 검증 |
| `nexus install` | 설치 계획 확인 및 `--execute`로 설치 |
| `nexus uninstall` | 제거 계획 확인 및 `--execute`로 제거 |

<!-- nexus:cli:end -->

</details>

[위임 명령과 필터](skill/references/commands.md) · [설정 예시](config.example.json) · [선택적 감사 모드](skill/references/audited.md)

## 복구

스킬은 `%USERPROFILE%\.agents\skills\nexus`에 설치합니다. 위 예시의 실행기는 `%NX%`에 있습니다. 상태와 `config.json`은 `%NEXUS_HOME%`에 저장하며 기본 경로는 `%LOCALAPPDATA%\nexus`입니다.

| 신호 | 확인할 내용 |
| --- | --- |
| `PASS_WITH_DENIALS` | 종료 코드 1입니다. `evidence_path`와 `denials_from`을 확인하세요. `--include-response`로 상세 일부를 볼 수 있습니다. |
| `verification_warning` 또는 `record_warning` | 원래 검사 종료 코드를 대조하거나 배포 전에 문서의 로컬 경로와 세션 ID를 지우세요. |
| `OUTCOME_UNKNOWN` 또는 `FAIL_MODEL` | 부분 변경을 보존하고 근거를 확인하세요. 결과가 불명확하면 [수동 복구](skill/references/recovery.md)합니다. 자동 재전송은 하지 않습니다. |

작업 폴더 검사는 외부 편집기를 잠그거나 OS 샌드박스를 제공하지 않습니다. 캐시 적중과 구독량 절감은 보장되지 않습니다. [설치와 사용](LICENSE.md)은 허용되며 재배포에는 사전 허락이 필요합니다.

## 검증과 비교 결과

<details>
<summary>개발 검사와 성능 측정 범위</summary>

```cmd
python -m pip install -r requirements-dev.txt
python -B -m compileall -q autodispatch scripts tests run.py
python -B run.py skill validate
python -B scripts\sync_readme.py --check
python -B scripts\check_repository.py
python -B scripts\run_tests.py
```

테스트는 오프라인으로 진행합니다. `preflight`는 모델 호출 없이 메타데이터만 확인합니다. 이전 Windows 실사용 점검에서 검색·페이지 읽기·추가 구현·병렬 조사를 확인했습니다. Claude 라이브 A/B/C 전체 벤치마크는 미실행 상태입니다.

**별도 웹 검사기.** 논리 프로세서가 20개 이상인 환경에서 앱 10개를 재검사할 때 동시 처리 수를 3개에서 5개로 늘리자 소요 시간이 약 49% 줄었습니다. 외부 검사기 처리량을 측정한 결과이며 Nexus 공급자 한도는 그대로입니다.

```mermaid
flowchart LR
    A["같은 앱 10개"] --> B["기존 · 최대 3개"]
    A --> C["변경 · 최대 3개"]
    A --> D["변경 · 최대 5개"]
    B --> X["155.39초"]
    C --> Y["155.37초"]
    D --> Z["79.27초 · 79.31초"]
```

**원문 설계와 이전 비교 보고서**

[설계서 v2](inputs/design-v2.md) · [감사 모드](docs/COMPARISON_2026-12-09.md) · [이전 흐름](docs/COMPARISON_FINAL_FLOW_2026-12-10.md) · [추가 요청](docs/COMPARISON_CODEX_ADDITIONS_2026-12-10.md) · [15개 실험](docs/BENCHMARK_REVIEW_2026-12-10.md) · [동결 벤치마크](benchmarks/inventory-reservation/README.md)

[요구사항](docs/REQUIREMENTS.md) · [에이전트 지침](AGENTS.md) · [README 규칙](docs/README_RULES.md) · [템플릿](docs/README_TEMPLATE.md)

</details>

[아키텍처](docs/ARCHITECTURE.md) · [개발](docs/DEVELOPMENT.md) · [문제 해결](docs/TROUBLESHOOTING.md) · [성능 검토](docs/PERFORMANCE_REVIEW.md) · [기여 방법](CONTRIBUTING.md) · [변경 이력](CHANGELOG.md)
