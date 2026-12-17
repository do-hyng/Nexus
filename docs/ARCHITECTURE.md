# Nexus 아키텍처

Nexus는 `$nexus` 호출 시 **원문을 Claude에 바로 전달해 설계·초기·추가 구현과 자체 기본 검증을 같은 대화에서 수행**합니다. Codex는 메인 오케스트레이터로 실행 조건과 요청 전달을 관리하고, 인계된 결과를 자신의 기본 방식으로 검토·검증하며 오류를 수정합니다. 앞단의 Codex 설계 지시서·별도 계획 호출·초기 Neon 호출은 없습니다.

Claude가 작업 중이면 추가 요청을 같은 입력 대기열로 보냅니다. 현재 도구가 끝난 뒤 한 응답에 합류하거나 다음 차례에 이어갈 수 있습니다. 인계 후 Codex가 독립적으로 검토하고 결함을 수정합니다. 독립 조사는 구현·검증과 병행할 수 있습니다. 문서가 필요하면 최종 변경과 검증 로그를 확정한 뒤 Neon에 한 번 요청합니다.

기본 진입점은 `nexus delegate code|record|research`와 `nexus apply-record`입니다. 명령 안에서 필요한 공급자 사전 점검, 워커 기동과 완료 대기를 처리하므로 별도 `activate`, `task create`, `wait`, 스냅샷·합격·통합 순서를 요구하지 않습니다. 기존 고정 SHA 감사 모드는 선택 기능으로 보존합니다.

## 전체 구성도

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

그림의 Codex 노드는 같은 대화의 작업이며 별도 모델·워커 호출을 의미하지 않습니다. Claude와 Codex는 각자 기본 검증 방식과 프로젝트 지침을 사용하며, 오류를 고친 담당자가 필요한 테스트도 함께 보완합니다. Nexus 전용 검증 절차나 검사 목록을 추가하지 않습니다.

Claude 시작 전 요청은 초기 원문과 구분해 함께 전달합니다. 활성 Claude 작업 중에는 `delegate code --session <HANDLE> --message-file <ADDITION_FILE>`로 변경분을 같은 워커에 바로 보냅니다. 추가 명령도 완료 결과까지 기다리며, 큐 접수·입력 ACK만으로 구현 완료를 판단하지 않습니다. 공급자 결과의 `user_message_uuids`로 접수된 입력의 처리 범위를 확인하고 모든 실행 명령의 결과를 수집합니다. 실행 중인 도구나 토큰 생성을 강제로 끊거나 두 번째 작성자를 열지는 않습니다. Codex 검토 중 새 기능 요청은 검토를 중단하고 바로 같은 세션으로 전달하되 현재 파일과 Codex 오류 수정을 보존합니다. 이미 합의한 동작의 오류 제보와 상태 질문은 Codex가 처리합니다. 취소·전면 변경은 소유 작업 종료·부분 결과 정산을 먼저 수행합니다.

인계 뒤 Codex가 필요한 리뷰·검증·수정을 판단합니다. 안정된 코드의 검사는 자원이 충돌하지 않는 범위에서 병행할 수 있으며 단일 코드 작성자를 유지합니다. 변경 전 결과를 변경 후 코드의 검증으로 취급하지 않습니다. Neon에는 실제 결과의 고정 사본을 전달하며 실행 핸들만으로 근거 수집 완료를 판단하지 않습니다.

세 가지 위임 명령은 SQLite 상태 저장소, 컨트롤러와 `PersistentWorker` 구현을 공유합니다. 이는 실행·복구 기록이며, Codex가 별도의 업무 상태 머신을 순회해야 한다는 뜻은 아닙니다. Codex와 호스트 도구가 최종 Neon 기록을 남은 Git 준비와 병행하도록 배치하며, CLI가 Codex 작업을 자동 예약하거나 세 모델의 동시 실행·기능 분할을 강제하지 않습니다. 기록 중 새 요청으로 구현·검증 사실이 달라지면 기존 사본을 보존하고, 활성 턴 종료 뒤 필요한 변경분만 같은 Neon 세션에 전달합니다. [최근 동일 과제 실측](COMPARISON_FINAL_FLOW_2026-12-10.md) 22분 1초는 Neon이 초기 분석·설계를 맡던 이전 흐름의 결과이며 실제 병렬 근거와 검증 한계를 구분해 기록했습니다. 이 측정값은 현재 설치본의 속도와 사용량을 나타내지 않습니다. 과거 비교 보고서는 역사적 측정으로 보존합니다.

추가 요청은 4 MiB 이내의 원본 파일 또는 UTF-8 표준 입력으로 보냅니다. 잘못된 입력은 세션을 열기 전에 거부합니다. 프로그램이 받는 `delegate`와 `apply-record` 응답은 JSON 필드와 종료 코드를 유지하면서 들여쓰기를 생략합니다. 같은 문서 세션에서 `--structured` 사용 여부가 바뀌면 출력 규칙만 다시 보내고 읽기 범위를 유지합니다.

## delegate code

아래는 한 구현 요청이 실행되는 경로입니다. [전체 역할과 실행 단계](../README.ko.md#실행-구조와-소스-위치)에서 선택한 구현 경로를 함수 단위로 따라갈 수 있습니다.

```mermaid
flowchart TD
    C["Codex · delegate code"] --> I["cli.cmd_delegate"]
    I --> T["thin.delegate"]
    T --> P["thin.ensure_preflight"]
    P --> Q["thin.submit"]
    Q --> D["Controller.cmd_turn"]
    D -->|새 구현 작업| B["thin.capture_baseline"]
    B --> S["PersistentWorker.send"]
    D -->|활성 작업에 합류| M["_append_code_message"]
    M --> A["PersistentWorker.append_message"]
    S --> W["Claude · 구현과 검증"]
    A --> W
    W --> F["Controller._finish_turn"]
    F --> G["thin.check_turn_delta"]
    G --> R["thin.result_view"]
    R --> V["Codex · 독립 검증"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class C,V codex
    class W claude
```

- [CLI](../autodispatch/cli.py)에서 받은 요청을 [세션 코드](../autodispatch/thin.py)가 제출하면 `wait_turn`이 결과를 기다립니다. [컨트롤러](../autodispatch/controller.py)는 등록된 작업을 별도로 처리합니다. 화살표는 처리 순서를 나타냅니다.
- 첫 입력은 [워커](../autodispatch/worker.py)의 `send`를 거칩니다. 실행 중인 작업에 합류할 수 있는 추가 입력은 `append_message`로 전달합니다. 접수와 완료를 구별하고, 응답을 공유한 요청은 `accounting_turn_id`를 대조해 같은 근거를 한 번만 읽습니다.
- 인계 전에는 `_post_process`와 `_thin_writer_report`를 통해 변경분을 계산합니다. 결과가 불명확하면 파일을 보존하고 [복구 절차](../skill/references/recovery.md)를 따릅니다.

### 인계 결과 읽기

[인계 함수](../autodispatch/thin.py)의 `result_view`는 요청별 JSON을 반환합니다. `PASS`는 공급자 응답의 판정입니다. Codex는 실제 결과를 검토해 작업 완료를 판단합니다.

| 확인할 내용 | 확인 방법 |
| --- | --- |
| 작업 범위 | `changed_files`에는 보통 최대 20개 경로가 나옵니다. 같은 결과를 공유한 추가 요청은 최대 3개 경로와 `changed_files_from`을 표시할 수 있습니다. |
| 캡처 폴더 | 정상 완료 또는 권한 거절만 있는 코드 작업의 짧은 요약은 최상위 `.nexus-captures-<id>/` 경로를 `capture_files_count`로 묶습니다. 이 개수는 `changed_files_count`에 포함됩니다. |
| 200개를 넘는 변경 | `evidence_path`의 `post.changed_files`는 전체 개수이며 `post.changed`는 처음 200개 경로입니다. 화면의 개수는 저장한 경로 목록을 기준으로 합니다. `git status --short -uall`로 현재 상태를 확인하고 기존 변경과 대조하세요. |
| 권한 거절 | `next`와 `denials_from`을 따라 같은 근거를 한 번만 읽습니다. 요약을 줄여도 `PASS_WITH_DENIALS`와 실패 상태는 유지합니다. |
| 검증 범위 | 변경 파일의 해시를 구할 때 [검토 구간](../autodispatch/review_web.py)을 함께 고릅니다. `review_ranges`는 최대 8개이며 공백으로 연결한 표현은 512바이트 이내입니다. 해당하는 경우 `review_hint`를 참고해 관련 동작을 직접 확인합니다. 임시 설정보다 실제 쓰기와 저장 직후 재확인을 우선합니다. [검토 신호](TROUBLESHOOTING.md#검토-신호)를 참고하세요. |
| 검증 기록 | 같은 세션에서 직전 기록 요청이 성공한 뒤 완료된 코드 변경과 첨부 로그를 대조합니다. 이전 초안의 미확인·실패 항목을 이어받고 `review_gaps`는 로컬 결과에만 표시합니다. 같은 항목에 성공과 실패가 섞이면 실패를 우선하고 표식이 없으면 미확인으로 남깁니다. 합류한 요청에는 같은 안내를 반복하지 않습니다. |
| 구조화 문서 | `--context-only --structured`에서 프로젝트 내부 출처는 상대 경로로 표시합니다. Neon은 고정한 `files[].path`를 읽습니다. 원본 목록과 SHA-256은 반영 검사를 위해 보존합니다. |

[컨트롤러](../autodispatch/controller.py)는 응답 전후의 해시와 Git 상태를 대조해 인덱스 변경과 기존 수정을 구분합니다. 해시 계산용 바이트에서 같은 대상의 `showModal()`과 `close()` 호출, `onclose` 할당, `close` 이벤트 등록을 찾습니다. `review_ranges`는 너비 분기, 닫기 호출과 지연 처리, 읽기·쓰기 등 검토할 위치를 최대 8구간, 512바이트까지 제안합니다. 후보가 많으면 추가 CSS 분기보다 저장 직후 확인과 지연된 닫기 처리를 우선합니다. 실제 동작과 저장 상태는 별도로 확인합니다. 본문을 추가로 읽지 않으며 같은 근거에 합류한 요청에는 중복 안내를 생략합니다.

- Claude는 파일별 편집과 셸 검사를 분리하고 기존 로컬 스크립트를 재사용합니다. 실패하면 이미 저장된 내용을 확인하고 실패 지점만 수정합니다. 별도 도구를 차단하거나 명령을 자동 재전송하지 않습니다.
- 작업·상태·판정·근거 파일이 모두 일치해야 추가 요청의 미리보기를 줄입니다. `--include-response`를 요청하면 기본 경로 미리보기와 최대 4,000자의 응답이 함께 표시됩니다.
- 기록을 만들 때 Git 루트와 기준 커밋을 한 번에 조회합니다. 큰 스냅샷의 행 번호는 UTF-8 본문을 자르지 않고 읽기 구간을 안내합니다. 동일한 두 해시와 가상 Git 원본 경로의 중복 표시는 고정 자료 전용 기록 요청에서만 줄입니다. 고정 자료로 구조화한 초안을 요청할 때 프로젝트 내부의 원본 이름은 상대 경로로 표시합니다. 읽기는 사본 경로로만 하며 문서 적용은 원래 메시지와 저장된 해시로 검증합니다.
- [범위 도구](../skill/scripts/ranges.py)와 [브라우저 검사 도구](../skill/scripts/probes.cjs)는 선택 사항입니다. 경로와 행 범위는 작업자가 정합니다. 연속 키 입력과 단일 탭 재시도는 실제 표시와 동작을 대조하며, 과거 계산식과 고유 키의 기준은 프로젝트에 맞게 전달합니다.
- [산출물 검사](../skill/scripts/delivery.py)는 ZIP의 일반 파일 또는 폴더에서 지정한 문서·명령 스크립트·추가 파일을 검사합니다. 문서 경로 문제와 실행용 캡처 ID를 위치로만 보고합니다. 명령 실행, ZIP 추출, 작업 폴더 전체 탐색은 하지 않습니다.

## 모듈 맵

### 핵심 런타임 (`autodispatch/` + 루트 진입점)

| 경로 | 책임 |
| --- | --- |
| `run.py`, `nexus.cmd` | 설치·소스 양쪽 레이아웃에서 패키지 경로를 고정해 `autodispatch.cli.main()`을 호출하는 진입점 |
| `autodispatch/__init__.py` | 버전(`__version__`), 제품명(`nexus`), 프로토콜(`nexus/1`), 스키마 버전 상수 |
| [`autodispatch/cli.py`](../autodispatch/cli.py) | 단일 JSON 문서 출력 CLI 파서(`build_parser()`)와 명령 핸들러(종료 코드 `0`/`1`/`2`) |
| [`autodispatch/thin.py`](../autodispatch/thin.py) | `delegate code`, `delegate record`, `delegate research`의 세션 생성·재사용, 공급자별 사전 점검, 자동 대기와 결과 반환 |
| [`autodispatch/delegation.py`](../autodispatch/delegation.py) | 공급자별 역할과 작업 모드, 저장한 턴 정보 해석을 세션·컨트롤러·복구 경로에서 공유합니다. |
| [`autodispatch/workspace_delta.py`](../autodispatch/workspace_delta.py) | 실행 전 파일과 인덱스 상태를 기록합니다. 정상 종료와 중단 복구에서 같은 변경 대조와 쓰기 정책을 사용합니다. |
| [검증 근거](../autodispatch/review.py) · [웹 검토](../autodispatch/review_web.py) | 세션별 미확인·실패 내역은 로그와 대조합니다. 브라우저 관련 검토 제안은 파일 해시 계산이 읽은 바이트에서 얻습니다. |
| [`autodispatch/record_context.py`](../autodispatch/record_context.py) | 읽기 전용 Neon 기록용 고정 근거 스냅샷(`--context-file`, `--from-git-diff`, `--diff-path`/`--diff-exclude`/`--diff-summary`/`--diff-stat-only`) 및 비밀·바이너리 제외 검증 |
| [`autodispatch/record_apply.py`](../autodispatch/record_apply.py) | `nexus apply-record`가 경로와 문서 원본 해시, 치환의 유일성, 최종 본문을 검사합니다. 새 문서 작업은 컨트롤러가 받은 응답의 SHA-256을 턴에 보존합니다. 미리보기와 반영 시 응답이 그대로인지 확인합니다. 미리보기는 응답 바이트의 SHA-256을 `record_previewed`로 기록합니다. 반영 시 같은 턴의 미리보기가 있으면 쓰기 잠금 안에서 마지막 해시와 대조하고 파일별로 원자적으로 저장합니다. |
| `autodispatch/config.py` | JSON 설정 로더(`Config`), `DEFAULT_CONFIG`, 고정 모델/effort 정책(`enforce_fixed_models`), 유료 API 환경변수 목록 |
| [`autodispatch/store.py`](../autodispatch/store.py) | SQLite WAL 스키마, `thin`/`audited` 모드·턴·역할 세션 기록, 트랜잭션(`tx()`), 컨트롤러 lease + monotonic `epoch` fencing(`fenced()`) |
| [`autodispatch/controller.py`](../autodispatch/controller.py) | 상태 루트당 1개 실행되는 백그라운드 컨트롤러: 명령 큐 소비, 은퇴 경로 디스패치 차단, 워커 생명주기, 타임아웃·유휴 종료·크래시 복구 |
| `autodispatch/tasks.py` | 공유 작업·복구·동일 폴더 작성 충돌 검사, 선택적 감사 모드의 worktree·스냅샷·리뷰·검증·문서 반영·판정·통합 |
| [`autodispatch/worker.py`](../autodispatch/worker.py) | `PersistentWorker`: 공급자 지속 연결, 같은 Claude 작업의 추가 입력·결과 범위 추적, 비동기 stdout/stderr 드레인, 완료 게이트(`PASS`, `PASS_WITH_DENIALS`, `FAIL_*`, `OUTCOME_UNKNOWN`) |
| `autodispatch/adapters/__init__.py`, `base.py` | 공급자 중립 타입(`LaunchSpec`, `ParsedEvent`, `TurnResult`), 금지 인자 검사(`FORBIDDEN_ARGS`), 어댑터 레지스트리 |
| `autodispatch/adapters/claude.py` | Claude Code `stream-json` 명령 구성(`--restricted`, `--strict-mcp-config`, `--replay-user-messages`), 이벤트 파싱 및 권한 거부 감지 |
| `autodispatch/adapters/agy.py` | Antigravity CLI(`agy`) `stream-json` 명령 구성(산문 읽기 전용·조사/네이티브 이미지 지원 설정; 레거시 `gemini-fix` 신규 실행은 차단), `step_update` 정책 거부 구분 |
| [`autodispatch/preflight.py`](../autodispatch/preflight.py) | 추론 호출 없는 메타데이터 검증: 실행 파일, 버전, 필수 플래그, 인증 상태, `agy models` 정확한 slug, 유료 API 환경변수 점검(`agy` 상속 훅/플러그인 경로 키는 설정에 정의만 되어 있으며 현재 `preflight`에서 강제하지 않음) |
| `autodispatch/policy.py` | 역할별 allow/deny glob 검사, 상대 경로 정규화, 심볼릭 링크/리파스 탈출 차단, 디렉터리 체크섬 매니페스트, `LIMITS_NOTE` |
| [`autodispatch/prompts.py`](../autodispatch/prompts.py) | 기본 위임용 간결한 역할 접두부와 변경분 메시지, 감사 모드용 기존 스냅샷·문서 스키마 계약 |
| `autodispatch/schemas.py`, `schemas/*.schema.json` | 8종 프로토콜 JSON Schema(`job`, `review_result`, `worker_result`, `test_result`, `decision`, `support_request`, `docs_export`, `record_proposal`)와 경량 stdlib 검증기 |
| `autodispatch/gitops.py` | 안전한 Git 명령 래퍼(컨트롤러 소유 빈 hooks 디렉터리, worktree·스냅샷·검증 체크아웃·fast-forward 통합; 사용자 트리 `stash`/`reset`/`push` 금지) |
| `autodispatch/procutil.py` | OS 프로세스 생성 시각 기반 신원 검증(PID 재사용 방어), Windows kill-on-close Job Object / POSIX 프로세스 그룹 관리 |
| `autodispatch/support.py`, `mcp_server.py` | 선택적 감사 모드의 비동기 지원 요청 큐·워커 MCP와 기능 가용성 레지스트리(`capabilities`); 기본 코드 위임은 MCP 제출을 요구하지 않음 |
| `autodispatch/usage.py` | 공급자 원본 사용량(`raw`) 보존, 누락값 `None` 유지, `turn` / `session_cumulative` / `turn_derived` 구분, 할당량 관측 기록 |
| `autodispatch/views.py` | Codex 루프용 읽기 뷰: `wait`(최대 30초 제한), `result`, `status`, `usage_report` |
| `autodispatch/cache.py` | 명시적 로컬 텍스트 분석 캐시(`get`/`put`/`prune`, 기준 SHA·경로·전역 무효화 파일 해시 키) |
| `autodispatch/skillcheck.py` | stdlib 전용 스킬 패키지 검증기(`SKILL.md` frontmatter, `agents/openai.yaml`, 상대 링크, 금지 아티팩트 검사) |
| `autodispatch/installer.py` | 허용 목록 기반 안전 설치·업데이트·제거, 최초 기준선 외부 백업, 소유권 매니페스트, 트랜잭션 롤백 |
| `autodispatch/benchmark.py` | `nexus benchmark` CLI의 A/B/C·복구·지원 오프라인 벤치마크 및 명시적 `--live` A/B/C 실행기(라이브 `recovery`/`support`는 `UNSUPPORTED`, 비라이브 `--claude-exe` 거부) |
| `autodispatch/util.py` | `AutoDispatchError`, 원자적 파일/JSON 쓰기, SHA-256 해시, 민감 문자열 마스킹 |

### 스킬·설치·저장소 스크립트

| 경로 | 책임 |
| --- | --- |
| `skill/SKILL.md`, `skill/agents/openai.yaml`, `skill/references/*.md` | 명시적 호출(`allow_implicit_invocation: false`) `$nexus` Codex 스킬 정의 및 운영/복구 참조 문서 |
| `install.ps1`, `uninstall.ps1` | 소스 및 설치본 양쪽에서 동작하는 얇은 PowerShell 진입점(`autodispatch/installer.py` 호출) |
| `scripts/setup.ps1` | 사전 준비 점검, 비-PATH 표준 CLI 경로의 Nexus 전용 `config.json` 계획/기록, README 동기화, `install.ps1` 위임 |
| `scripts/sync_readme.py` | `autodispatch.cli.build_parser()`에서 영문·한국어 명령 표 생성 및 `--check` |
| `scripts/check_repository.py` | 필수 파일, 로컬 문서 링크, README 신선도, `config.example.json`, PR 본문·공백, 제한적 비밀정보 제외 검사 |
| `scripts/run_tests.py` | `python -m pytest tests` 실행 및 테스트 0건·비예정 skip 차단 |
| `scripts/configure-github.ps1` | 기존 GitHub 저장소 설정(squash-only, 자동 삭제, auto-merge 비활성화) 및 브랜치 보호 계획/적용·플랜 제한 보고 |

## 상태 및 소유권 경계

### 상태 루트 구조 (`%NEXUS_HOME%` 또는 `%LOCALAPPDATA%\nexus`)

- `state.db` (+ WAL/SHM): 세션·턴·사용량·복구 상태와 감사 모드의 스냅샷·리뷰·검증·지원 큐 기록
- `config.json`: 사용자 설정 덮어쓰기(JSON 전용; `DEFAULT_CONFIG`와 병합 후 고정 모델 정책 검증)
- `logs/controller.log`: 컨트롤러 수명주기 로그
- `tasks/<task_id>/shared/`: 원문 요청(`request.raw.txt`), 매니페스트, 공유 자료와 `record --context-file`로 선택한 UTF-8 근거 사본(워커에게는 읽기 전용)
- `tasks/<task_id>/turns/`: 입력 변경분, 결과 메타데이터와 전체 응답 텍스트. 기본 명령은 미리보기 없는 간결한 결과와 `result_text_path`·`evidence_path`를 반환하며, `--include-response`만 최대 4,000자 미리보기와 잘림 정보를 포함
- 기본 `thin` 코드 작업 폴더는 사용자가 지정한 현재 Git 저장소이며, 별도 worktree·리뷰·검증 체크아웃을 만들지 않음. `record --context-only`는 별도의 안정된 기록 폴더에서 공유 근거 사본만 사용
- `worktrees/<project_id>/<task_id>/`, `checkouts/<task_id>/{review,prose,verify}/`: 선택적 감사 모드에서만 사용하는 격리 작업·고정 SHA 체크아웃
- `workers/`, `cache/`, `benchmarks/`: 워커 임시 설정/로그, 로컬 분석 캐시 파일, 벤치마크 산출물
- `install/{manifests,backups}/`: 설치 소유권 매니페스트와 최초 설치 전 기준선 백업

### 단일 소유권과 Fencing

1. **컨트롤러 Lease:** `controller_lease` 단일 행(`id = 1`)에 `owner_id`, 단조 증가 `epoch`, `pid`, `proc_identity`, `heartbeat_at`을 기록합니다. 컨트롤러가 상태를 변경할 때는 항상 `store.fenced(owner_id, epoch)` 안에서 현재 lease를 재확인하며, 새 컨트롤러가 인수했으면 `LostLease`로 즉시 중단합니다.
2. **호출자 생존과 대기:** 기본 `delegate` 명령은 대기 프로세스와 확인 가능한 호출자 신원을 추적하며 소프트웨어가 완료까지 기다립니다. 진행 정보는 stderr, 최종 결과 JSON은 stdout으로 분리합니다. Claude 작업 중 추가 명령도 같은 연결에 입력을 전달한 뒤 해당 입력의 결과까지 기다립니다. 여러 입력을 한 공급자 응답이 처리할 수 있으므로 입력 ACK와 결과의 처리 범위를 구분하며, Codex는 남아 있는 모든 명령 결과를 확인한 뒤 검토를 시작합니다. Codex가 `nexus wait`를 반복할 필요가 없습니다. 기존 감사 모드는 CLI 하트비트와 선택적 `--owner-pid`를 사용하며, 장시간 워커 실행 중 `wait`로 하트비트를 유지하는 규칙이 그대로 적용됩니다. 어느 모드도 결과가 불확실한 턴을 자동 재전송하지 않습니다.
3. **프로세스 트리 소유권:** Windows에서는 워커마다 `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job Object를 부여하므로 컨트롤러가 종료되거나 작업이 취소되면 하위 MCP 서버를 포함한 자식 프로세스가 함께 정리됩니다. 실행 파일 이름으로 프로세스를 강제 종료하지 않습니다.

## 기본 위임의 세션과 파일 경계

`delegate record --context-only`의 `--context-range 파일:시작-끝`은 프로젝트 루트 기준으로 양 끝을 포함하는 1부터 시작하는 범위입니다. 최대 16개 범위를 받아 파일별로 겹치거나 인접한 구간을 합치고 행 번호와 함께 하나의 `source_excerpt`로 보관합니다. 제목을 포함해 32 KiB를 넘거나 지정한 행이 없으면 전송 전에 중단합니다. 원본은 첨부 파일과 같은 크기·형식·보호 경로 검사를 받습니다. 작업 폴더에 임시 파일을 만들지 않습니다. 발췌문은 테스트 결과나 문서 전체의 기준 해시로 쓰지 않습니다.

- 사용자 원문을 담은 `<REQUEST_FILE>`로 `delegate code --project <PATH> --message-file <REQUEST_FILE>`를 실행합니다. Codex의 사전 프로젝트 분석·설계 지시서 없이 Claude가 실제 프로젝트와 지침을 읽고 필요한 구조·구현 방법·시각 배치·스타일·반응형 UI를 정해 초기 구현까지 수행합니다. 별도 설계 호출·계획 보고서·승인 단계는 없습니다. 일반 권한·인증·모델·작업 폴더·작성자 충돌 검사는 유지합니다. 코드 호출의 논리 세션 핸들을 `record --session <HANDLE> --context-only`에도 사용하며 일반적인 구현 요청에서는 Codex가 최종 검증을 마친 뒤 Neon 기록 세션을 시작합니다. 이후 교정도 같은 Neon 세션·읽기 모드를 이어 씁니다. 관련 설정 변경이나 프로세스 종료 시 재기동·세션 재개가 필요할 수 있으며 캐시 적중을 보장하지 않습니다.
- Claude는 현재 Git 작업 폴더에 최초·추가 기능과 관련 테스트를 작성하고 자체 기본 검증에서 발견한 오류를 고친 뒤 인계합니다. 기본 위임은 `claude.delegate_tools`의 `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `PowerShell`, `Skill`, `Agent`, `WebSearch`, `WebFetch`를 사용하며, Claude 서브에이전트(`Agent`)는 `CLAUDE_CODE_SUBAGENT_MODEL`로 동일 승인 모델에 고정됩니다. `claude.delegate_mcp_servers`(기본 `{}`)에 명시 허용한 MCP 서버만 엄격한 MCP 구성으로 전달합니다. 기존 감사 모드의 `claude.tools`와 셸 없는 정책은 유지합니다. 기존 미커밋 변경을 stash/reset하거나 과거 코드로 복원하지 않으며 같은 폴더의 활성/종료 중 작성자와 미정산 불확실 턴은 겹치지 않습니다. Codex는 인계 뒤 자신의 기본 방식으로 리뷰·검증·오류 수정을 하고, 새 기능 요청은 같은 Claude 세션에 전달합니다.
- `record --context-only`는 하나 이상의 `--context-file` 또는 `--from-git-diff`를 요구합니다. `--from-git-diff`는 현재 작업 폴더의 `git status`, `git diff --stat`, 통합 diff, 추적되지 않은 텍스트 파일(비밀·Git 경로·바이너리 제외)을 읽기 전용 공유 디렉터리의 UTF-8 스냅샷으로 고정하며, `--diff-exclude`/`--diff-path`/`--diff-stat-only`로 비문서 잡음 본문을 선택적으로 생략할 수 있습니다. 첫 기록 턴 이후 같은 세션의 읽기 모드는 바꿀 수 없으며, 기본값은 Codex 검토·수정·최종 검증이 확정된 뒤 Neon을 **1회** 호출해 문서·기록을 작성하고 Codex가 내용을 확인한 뒤 `nexus apply-record --turn <TURN> --apply`로 반영하는 것입니다(대형 독립 문서에만 선택적 병렬 초안 허용).
- `delegate record --from-git-diff --diff-summary`는 먼저 경로 범위를 정한 뒤 그 안에 실제 구현 변경과 결과 로그가 있을 때 보조 스타일·테스트 본문을 선별합니다. 검증 방식·담당자와 실행 명령의 파일 인수는 본문 요청과 구분합니다. 명령과 로그 원문은 보존합니다. Nexus 캡처 폴더만 제외하면 전체 범위 `**`를 함께 써도 결과 로그에 따른 자동 선별을 유지합니다. 구체적인 자료 요청과 범위에 든 개별 파일 지정은 유지합니다. 루트의 `.nexus-captures-<id>/`에 선택한 로그가 있거나 ID가 8자리 또는 32자리 16진수이면 로그 판정 전에도 미추적 임시 파일을 본문에서 빼고 개수로 표시합니다. 직접 지정한 파일과 명시적인 전체 요청은 유지합니다. 미추적 의존성·캐시·소스 맵과 주요 바이너리는 본문을 열기 전 거릅니다. 추적 파일은 상태에 남기고 포함한 파일만 줄 수를 계산합니다. 첨부 근거는 별도로 보냅니다. 기존 수동 경로 선택과 조사는 그대로 동작합니다.
- `record --context-only`에서 검증 로그 전체가 더 큰 캡처 로그에 포함되면 `covered_by`로 그 자료의 번호를 안내합니다. 파일과 해시, 실패 기록은 그대로 보존합니다. 한 줄 결과나 부분 일치에는 적용하지 않습니다. 같은 캡처 폴더의 다른 로그를 이름으로 인용하면 `mentions`로 위치만 표시합니다. 실패·상충·누락은 원본에서 대조합니다.
- `delegate research`는 별도 `gemini-research` 읽기 전용 `agy` 세션(`read_url` 허용, `write_file`/`command`/`execute_url`/`mcp` 차단, `max_busy_per_provider.agy = 2`)으로 Claude 코딩·Codex 검증·Neon 기록과 병렬 실행되며, 광범위 탐색 시 Antigravity 내장 읽기 전용 조사 서브에이전트를 활용해 핵심 요약만 반환합니다. `delegate record --structured`는 `agy --json-schema`로 `record_proposal.schema.json` 출력을 강제해 파싱 실패 재시도와 장황한 출력 토큰을 줄입니다.
- 대규모 독립 문서에 한해 Claude 인계 뒤 Codex 검토와 초안 작성을 병행할 수 있습니다. 공유 디렉터리 밖에서 먼저 만든 변경 불가능한 요청·선택 소스·완료 로그 사본만 첨부하고 수집 전까지 보존합니다. 활성 기록 턴에는 새 근거를 첨부하지 않으며 미완료 검증을 통과로 기록하지 않습니다. 최종 결과가 초안에 영향을 줄 때만 같은 Neon 세션에서 정정합니다. Claude와 Codex가 각각 실제 수행한 구현·수정·검증을 구분해 기록하고, Codex가 문서 확인·적용·Git·완료를 맡습니다. 기본 경로는 자동 문서 반영이나 export-docs를 실행하지 않습니다.
- 공급자 턴의 `COMPLETED`/`PASS`는 응답 완료이며 테스트 통과·승인·커밋 성공을 뜻하지 않습니다. [에이전트 자체 기본 검증](../skill/SKILL.md#agent-native-verification)에 따라 Claude와 Codex가 각자 검증 방법을 판단하고, 오류를 고친 담당자가 필요한 테스트도 보완합니다. 별도 회귀 검증 규칙이나 고정 절차·검사 개수·필수 사용 경로·예제 실행은 두지 않습니다. 실제 명령·결과·미확인 범위를 Neon에 전달하고 Codex가 최종 문서와 완료를 판단합니다.
- 인증·고정 모델·effort·유료 API 차단·프로세스 소유권·할당량·자동 재전송 금지 규칙은 공통으로 유지됩니다.

## 선택적 감사 모드

기존 `task create`와 `claude implement|continue|fix`, `gemini docs|export-docs`, `snapshot`, `review`, `verify`, `decide`, `integrate`는 고정 SHA 검증과 별도 작업 트리가 필요한 경우 사용하는 경로입니다. 이 모드의 Claude 수정 역할·동일 SHA 리뷰·검증·명시적 판정 게이트는 그대로 유지됩니다. 기본 위임의 Codex 직접 수정 흐름과 혼용하지 않습니다.

지원 큐·네이티브 이미지 경로는 감사 모드에 남아 있습니다. 과거 `gemini-fix` 이력은 복구·조회용으로 보존하며 신규 Gemini 코드 작성은 허용하지 않습니다. 자세한 명령은 [감사 모드 참조](../skill/references/audited.md)를 참고합니다.

## 확장 지점

1. **새 공급자 어댑터 추가:** `autodispatch/adapters/<provider>.py`를 구현하고 `adapters/__init__.py`의 `ADAPTERS`에 등록한 뒤 `preflight.py`, `usage.py`, `config.py`를 연결합니다.
2. **새 프로토콜 스키마 추가:** `autodispatch/schemas/<name>.schema.json`을 추가하고 `schemas.py`의 `SCHEMA_NAMES`에 등록합니다(`installer.py`는 `*.schema.json`을 자동 포함).
3. **새 CLI 하위 명령 추가:** `autodispatch/cli.py`의 `build_parser()`에 등록하고 `KO_HELP`에 설명을 추가한 뒤 `python scripts/sync_readme.py`로 두 언어의 표를 동기화합니다.
4. **새 지원 기능(Capability) 추가:** `support.py`의 `DEFAULT_CAPABILITIES`와 `TYPE_TO_CAPABILITY`에 등록하며, 미구현 기능은 `UNAVAILABLE` 또는 `UNKNOWN`으로 유지합니다.

자세한 확장 절차는 [개발 가이드](DEVELOPMENT.md)를 참고합니다.
