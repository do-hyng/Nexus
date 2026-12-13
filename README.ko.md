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
    U["사용자 요청"] --> C["Codex · 작업 배분"]
    M["추가 요청"] -.->|같은 세션| C
    C -->|요청 원문| A["Claude · 설계와 구현"]
    C -.->|독립 조사| N["Neon · 읽기 전용 조사"]
    A --> V["Claude · 자체 검증과 수정"]
    N -.-> S["Neon · 출처별 병렬 조사"]
    V --> H["Codex · 요청별 결과 확인"]
    H --> R["Codex · 독립 검증"]
    S -.->|조사 결과| R
    R -->|결함 발견| X["Codex · 수정과 회귀 테스트"]
    X -->|영향 범위 재검사| R
    R -->|검증 완료| E["Codex · 검증 근거 확정"]
    E -.->|문서 필요| D["Neon · 선별 자료로 초안 작성"]
    D -.-> P["Codex · 대조와 적용"]
    E -->|문서 생략| F(["완료 · 요청 시 Git 반영"])
    P -.-> F
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class C,H,R,X,E,P codex
    class A,V claude
    class N,S,D neon
```

점선은 선택 경로입니다. 질문과 리뷰만 요청하면 Codex가 직접 처리합니다. 문서만 필요하면 곧바로 Neon에 맡깁니다. 독립 조사는 구현·검증과 병행하고, 설계에 영향을 주는 조사 결과는 먼저 확인합니다.

- **작성자는 한 명입니다.** Claude와 Neon은 허용된 범위에서 각자의 하위 에이전트를 쓸 수 있습니다. 추가 요청 원문은 같은 대화로 보냅니다. Codex가 검토 중이면 충돌할 작업을 멈추고 기존 수정을 보존한 뒤 넘깁니다.
- **각자 검증합니다.** 수정한 역할이 재발 여부까지 확인합니다. 화면은 좁은 너비, 큰 글자와 다양한 내용을 함께 확인합니다. 활성 화면의 응답을 기다리고 동시 저장 전후의 값을 대조합니다. 캡처는 프로젝트 안에 둡니다.
- **문서는 필요할 때 작성합니다.** 구현 근거와 검증 로그가 있으면 요약에서 CSS와 테스트 본문을 생략할 수 있습니다. 엔드투엔드 테스트도 포함됩니다. 상세 내용이나 경로를 지정하면 본문을 전달하며 Codex가 문서 제안을 대조해 적용합니다.

### 실행 구조와 소스 위치

| 단계 | 소스 | 처리 내용 |
| --- | --- | --- |
| 진입 | [스킬](skill/SKILL.md) · [CLI](autodispatch/cli.py) | Codex가 `delegate code`, `research`, `record`를 선택합니다. [사전 검사](autodispatch/preflight.py)로 필요한 공급자를 점검합니다. |
| 세션 | [위임](autodispatch/thin.py) · [저장소](autodispatch/store.py) | 작업 전 상태, 작업 단위, 개별 요청과 실행 근거를 로컬에 기록합니다. |
| 실행 | [컨트롤러](autodispatch/controller.py) · [워커](autodispatch/worker.py) | 공급자별 여유에 따라 대기열을 처리하고 [Claude](autodispatch/adapters/claude.py)와 [Antigravity](autodispatch/adapters/agy.py) 세션을 유지합니다. |
| 반영 | [근거 선별](autodispatch/record_context.py) · [문서 반영](autodispatch/record_apply.py) | 같은 근거는 한 번만 전달합니다. 제안 경로와 원본 해시를 확인한 뒤 `apply-record --apply`로 검토한 문서를 씁니다. |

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

같은 Nexus 상태 폴더에서 배포 기본 한도는 **Claude 1개, Neon 2개**입니다. 각 공급자의 하위 에이전트 수는 별도입니다. 두 터미널에서 같은 작업 폴더에 동시에 쓸 수 없습니다.

```mermaid
flowchart TD
    Q["구현 요청 두 건"] -->|같은 폴더| W["현재 작성자 유지"]
    Q -->|다른 폴더| L{"Claude 동시 실행 한도"}
    L -->|기본값 1| A["A 구현 · B 대기"]
    L -->|2로 설정| B["A와 B 동시 구현"]
    A -->|A의 구현 인계| J["두 프로젝트 동시 진행"]
    J --> V["A · Codex 독립 검증"]
    J --> D["B · Claude 자동 시작"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class V codex
    class A,B,D claude
```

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
