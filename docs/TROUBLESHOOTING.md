# Nexus 문제 해결 가이드

사용자가 `$nexus`를 호출하면 Codex는 작업에 따라 `delegate code`, `delegate research`, `delegate record`를 선택합니다. `task create`로 시작하는 감사 모드는 별도 경로입니다. [복구 절차](../skill/references/recovery.md)를 따를 때 두 모드의 명령을 섞지 마세요.

## 기본 위임: 세션, 대기, 결과 확인

- 처음 제작 요청은 `nexus delegate code --project <GIT_REPO_PATH> --message-file <REQUEST_FILE>`로 원문 그대로 전달합니다. Claude가 설계·구현·자체 검증을 진행합니다. 독립 조사는 `delegate research`로 병행할 수 있습니다.
- 추가 요청은 같은 핸들의 `delegate code --session <HANDLE> --message-file <ADDITION_FILE>`로 바로 전달합니다. 취소나 전면 변경 시에는 실행 중인 작업과 남은 파일부터 확인합니다. 충돌하는 편집을 멈추고 기존 수정과 사용자의 변경을 보존합니다.
- `delegate`는 완료까지 기다립니다. 진행 메시지는 stderr, 최종 JSON은 stdout에 나타납니다. 호스트가 중간에 반환하면 기존 실행 핸들을 기다립니다. 새 `delegate` 호출은 새 요청입니다. [대기와 재개](../skill/references/commands.md#waiting-and-continuation)를 참고하세요.
- `PROJECT_REQUIRED`, `SESSION_PROJECT_MISMATCH`, `NOT_THIN_SESSION`, `THIN_TASK`에서는 프로젝트와 세션의 모드를 확인합니다. `TURN_IN_FLIGHT`나 작성 충돌이 발생하면 활성 작성자와 종료 중인 프로세스를 확인하세요.
- `COMPLETED`와 `PASS`는 응답이 끝났다는 뜻입니다. [역할별 검증](../skill/SKILL.md#agent-native-verification) 후 Codex가 실제 결과와 미검증 범위를 확인합니다. `response`는 기본으로 생략됩니다. `--include-response`는 최대 4,000자만 보여 주므로 전체 문서는 `result_text_path`에서 확인합니다.
- `record`는 초안을 반환합니다. 일반 문서는 마지막 검증 뒤 요청합니다. 큰 독립 초안은 인계 뒤 고정한 사본으로 병행할 수 있습니다. 최종 확인과 문서 반영, 요청받은 Git 작업은 Codex가 담당합니다.

### 검토 신호

| 신호 | 다음 확인 |
| --- | --- |
| `review_hint` | 빠른 재진입 뒤 확인창의 버튼과 초점을 확인합니다. 다른 탭에서 수정·삭제한 경우에는 새로고침 전 안내, 목록 교체 뒤 초점과 Enter 키를 눌렀을 때 초안 보존 여부를 확인합니다. 검증하지 못한 부분은 명시합니다. |
| `review_gaps` | 첨부 로그에서 개별 검사 수치나 명시한 검사 표식을 찾지 못하면 `missing`, 실패 기록이 있으면 `failed`입니다. 원본 검사가 같은 동작과 시점을 확인했는지 대조하고 미확인 범위를 밝힙니다. 이름을 붙인 실패는 같은 이름의 명시적 통과가 필요합니다. 예를 들어 순차 저장의 통과가 동시 저장의 실패를 지우지 않습니다. `--review-only`의 `observed`에서 첨부 번호와 줄을 확인하세요. |
| `verification_warning` | 조기 출력 제한이나 셸 명령 중간의 실패 여부를 확인합니다. 검사에 `Select-Object -First`를 피하고 각 종료 코드를 바로 보존합니다. |
| `record_warning` | 문서 초안의 로컬 경로와 세션 식별자를 확인합니다. 임시 파일에 의존하는 링크와 명령은 최종 폴더나 ZIP에서도 검사합니다. |
| `PASS_WITH_DENIALS` | 종료 코드는 1입니다. `next`가 가리키는 거절 내역을 `evidence_path`에서 확인하고 `denials_from`이 있으면 원래 결과를 따라갑니다. 자동 재전송하지 않습니다. |

`review_ranges`는 검토를 시작할 파일과 줄 번호입니다. 작은 스크립트에서 저장을 감싼 함수는 같은 파일의 이름이 분명한 직접 호출 위치까지 최대 두 곳을 제안합니다. 모호한 이름이나 동적 호출은 놓칠 수 있습니다. 이 정보만으로 잠금이나 동시 저장의 안전성을 판정할 수 없습니다. 서로 다른 값을 동시에 저장한 뒤 성공으로 안내한 값이 새로고침 후에도 각각 남는지 확인하세요. 같은 입력에서 이미 확인한 부분은 건너뜁니다. 범위는 한 번에 전달하고 끝 행이 불명확하면 `파일:시작행-`을 씁니다. 공백이 있는 경로 등 자동 제안에서 빠진 파일은 `--locate`로 직접 찾으세요. 브라우저 도우미는 `--topic probes`, 명령 옵션은 `--topic code,context`로 조회합니다. 공백으로도 구분할 수 있고 `delegate`는 `code`와 같습니다. 각 명령의 종료 상태를 다음 명령 전에 기록합니다.

추천 구간은 파일당 128 KiB 이하의 소스에서 찾고 전체 8구간·512바이트로 제한합니다. 저장 직후 다시 읽는 구간을 우선해도 동적으로 만든 저장 함수 등은 빠질 수 있습니다. `review_gaps.failed`를 먼저 확인한 다음 `missing`은 실제 검사 조건과 대조하세요. 클릭을 통과시키는 고정 알림도 글자를 가릴 수 있으므로 `review: 'overlay'`가 나오면 화면으로 확인합니다.

`review_hint`는 검토 제안입니다. 같은 앱 파일에서 같은 대상의 `showModal()`과 닫기 처리, 또는 `storage` 이벤트 수신이나 `BroadcastChannel` 생성이 보이면 해당 항목을 안내합니다. 반응형 배치나 글자 크기 선언, 브라우저 저장소를 읽어 JSON을 해석하는 코드도 참고합니다. 여러 파일로 나뉜 코드, 프레임워크 내부 처리, 1 MiB를 넘는 파일은 놓칠 수 있습니다. 안내 유무만으로 결함이나 통과를 판정하지 않습니다.

### 셸 종료 코드

- PowerShell 5.1·7에서는 [검사 예시](../skill/SKILL.md#agent-native-verification)를 검사당 새 셸에서 사용합니다. 이전 종료 코드를 초기화하고 그 프로세스에서만 명령 오류를 중단 처리합니다. 여러 파일의 해시를 확인할 때는 `Get-FileHash -LiteralPath a.js,b.js`처럼 배열을 전달합니다.
- Bash에서는 `set -o pipefail`을 먼저 켜고 파이프라인 직후 종료 코드를 보존합니다. 다음 명령은 `$?`와 `PIPESTATUS`를 덮어씁니다. `tee`로 전체 로그를 남기는 경우에도 원래 검사 결과를 확인하세요.
- 경고는 진단용입니다. 선행 단계가 실패하면 그 단계에 의존하는 대기만 생략하고 독립 검사는 계속합니다.

셸 경고는 Bash나 PowerShell에서 출력한 종료 코드와 같은 도구 호출의 결과를 대조합니다. Bash가 출력한 `exit=${PIPESTATUS[0]}`도 첫 명령의 상태로 대조합니다. 상태를 출력하지 않은 명령은 놓칠 수 있습니다. [검사 예시](DEVELOPMENT.md#선택형-검증-도구)와 [인계 필드](ARCHITECTURE.md#인계-결과-읽기)를 참고하세요.

### 기록 자료와 문서 복구

- `CONTEXT_REQUIRED`가 나오면 `--context-only` 요청에 `--context-file` 또는 `--from-git-diff`를 붙입니다. `record`와 `research` 모두 고정 자료를 받을 수 있습니다. `--diff-summary`는 `record`에서 `--from-git-diff`와 함께 사용합니다.
- `RECORD_CONTEXT_MODE`가 나오면 첫 기록 요청의 읽기 모드를 유지합니다. `CONTEXT_IN_FLIGHT`이면 진행 중인 요청을 먼저 마칩니다. 입력을 자동으로 다시 보내지 않습니다.
- `CONTEXT_STALE`은 근거를 읽는 동안 같은 작업 폴더에서 Nexus 쓰기가 감지됐다는 뜻입니다. 최종 변경을 확인하고 영향을 받은 검사만 다시 실행하세요. 최신 로그와 변경 내역으로 새 기록을 요청합니다. 편집기에서 직접 바꾼 파일은 별도로 대조하세요.
- `EMPTY_RECORD_DOCUMENT`가 나오면 오류에 나온 파일의 전체 내용과 치환 결과를 확인하세요. 빈 문서가 하나라도 있으면 첫 파일을 쓰기 전에 중단합니다. 문단을 지우고 다른 본문을 남기는 치환은 허용합니다.
- `PROPOSAL_MODIFIED`는 응답이 수신 시점이나 마지막 미리보기와 달라졌다는 뜻입니다. 저장된 응답을 고치지 마세요. 원본을 복구할 수 없다면 자동 반영을 중단하고 문서 수정 사항을 별도로 검토하세요. 수신 해시가 없는 이전 기록에는 미리보기 해시(`proposal_sha256`)가 적용됩니다. `TARGET_MODIFIED`는 제안의 기준값과 현재 파일이 맞지 않을 때 발생합니다. 첨부한 원본과 현재 파일을 먼저 대조하세요.
- 자료는 UTF-8 또는 BOM이 있는 UTF-16 텍스트를 사용합니다. 변경 자료를 포함해 최대 16개, 파일별 원본 1 MiB, UTF-8 기준 합계 4 MiB입니다. 초과한 본문은 자르지 않고 거부합니다. [자료 선별과 보호 경로](../skill/references/commands.md#evidence-options)를 확인하세요.
- CSS나 테스트 본문이 필요하면 원하는 파일을 정확히 지정합니다. `--diff-exclude`에 해당하는 경로는 제외됩니다. 실행 명령이나 담당자만 언급해도 테스트 본문 전체를 요청한 것으로 처리하지 않습니다.
- 제안 작성 중 원본이 바뀌면 사용자 수정을 보존하고 필요한 문서만 다시 검토합니다. 적용이 중단되면 `details.applied_files`와 실제 저장 내용을 대조하세요. 오래된 제안이나 일부 반영된 제안을 그대로 재실행하지 않습니다.

## 1. `agy` 또는 `claude` 실행 파일을 찾지 못함 (`EXE_MISSING` / `preflight BLOCKED`)

- **원인:** `agy`가 `%LOCALAPPDATA%\agy\bin\agy.exe` 등 표준 위치에 설치되어 있으나 시스템 `PATH`에 등록되지 않았을 수 있습니다.
- **해결:** 시스템 `PATH`를 임의로 수정하지 말고 Nexus 전용 `config.json`에만 실행 파일 배열을 기록합니다.
  1. 자동 감지 및 적용:
     ```cmd
     powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 -Apply
     ```
  2. 또는 직접 설정:
     ```cmd
     nexus config set agy.exe "[\"<실제_agy.exe_경로>\"]"
     nexus preflight --provider agy
     ```

## 2. 구독 인증 불일치, 유료 API 키 충돌, 상속 설정 (`preflight BLOCKED`)

- **유료 API 키·라우팅 환경변수 충돌:** `preflight`는 공급자별 API·라우팅 환경변수(`claude`: `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_BASE_URL`, Bedrock/Vertex/Foundry 관련 변수 / `agy`: `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `GOOGLE_GENAI_USE_VERTEXAI`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_APPLICATION_CREDENTIALS`)가 설정되어 있으면 `api_env_policy: block` 정책으로 해당 공급자를 차단합니다. `OPENAI_API_KEY` 단독 설정은 `preflight`를 차단하지 않으나, 자식 워커 실행 시 `scrubbed_env`가 `OPENAI_API_KEY`를 포함한 모든 등록 API 환경변수를 제거합니다. 충돌한 공급자 환경변수를 세션에서 제거하고 구독 로그인 상태를 확인한 뒤 해당 공급자만 `nexus preflight --provider claude|agy`로 다시 실행합니다(초기 전체 확인 시 `--provider all`).
- **모델 slug 미노출:** 기본 프로파일(`default`)은 `agy models` 출력에 정확한 `gemini-4-neon-xhigh`가 존재해야 합니다. 다른 모델로 자동 폴백하지 않습니다. 테스트 전용 `hydrogen-test`는 사용자가 명시적으로 선택한 경우에만 사용하며, 각 명령이 지원하는 프로파일 선택 방식은 `--help`로 확인합니다.
- **상속 훅·플러그인 설정 안내:** `config.json` 기본값의 `agy.inherited_config_paths`, `agy.repo_config_paths`, `agy.allow_inherited` 키는 현재 `preflight`에서 검사·차단으로 강제되지 않습니다. 전역 공급자 설정은 수정하지 않으며, 실제 런타임 경계는 CLI 도구 제한(`--restricted`, `agy` deny 설정)과 턴 종료 후 diff·경로·체크섬 검증으로 확인합니다.

## 3. 할당량 소진 (`FAIL_QUOTA` / `rate_limit_event`)

- **원칙:** 할당량이 소진되어도 다른 공급자/모델로 자동 폴백하거나 요청된 effort(`high` / `xhigh`)를 낮추지 않습니다.
- **조치:**
  1. `nexus usage --task <HANDLE>`로 관측된 사용량·할당량을 확인합니다. 기본 세션 핸들도 진단 명령의 `--task`에 전달할 수 있습니다. 미제공 값은 `UNKNOWN`입니다.
  2. 한도 거절로 실행이 실패하면 일반 실행 세션을 일시 정지합니다. 한도 때문에 일시정지된 세션에서 새 요청을 보내면 `BAD_TASK_STATE`와 함께 `FAIL_QUOTA` 사유를 안내합니다. 한도 관측 이벤트만으로 성공한 작업을 실패로 바꾸지 않습니다. 원래 요청과 추가 입력이 함께 중단되면 원인은 `FAIL_QUOTA`, 각 결과는 `OUTCOME_UNKNOWN`입니다. 작업자 종료를 확인하고 변경 파일을 보존한 뒤 각 입력의 결과를 개별적으로 확인합니다. 마지막 미확정 입력을 처리할 때까지 같은 폴더에 새 쓰기가 차단됩니다.
  3. 할당량 회복과 부분 변경을 확인합니다. 기본 세션이 `PAUSED`·`BLOCKED`이면 `nexus resume --task <HANDLE>`로 재개한 뒤 같은 `--session`에 필요한 변경분을 명시적으로 요청합니다. 불확실 종료 턴은 아래 정산을 먼저 수행합니다.
  4. 감사 모드에서 의도적으로 재시도할 때는 기존 결과를 재사용하지 않도록 새 `--idempotency-key`를 지정합니다. 기본 `delegate`에는 이 옵션을 붙이지 않습니다.

## 4. 불확실 종료 턴 복구 (`OUTCOME_UNKNOWN`)

- **발생 상황:** 워커 크래시, 파이프 EOF, 타임아웃, malformed JSON 한도 초과, 컨트롤러 비정상 종료 등으로 결과를 확정하지 못하면 `OUTCOME_UNKNOWN`으로 기록합니다. 기본 위임의 대기·호출자 프로세스가 사라진 경우에도 진행 중 작업의 부분 변경을 보존하고 **자동 재실행하지 않습니다**.
- **복구 절차:**
  ```cmd
  nexus doctor
  nexus recover --task <HANDLE>
  nexus logs --task <HANDLE> --tail 60
  ```
  1. 기본 위임은 현재 프로젝트, 감사 모드는 해당 task worktree에서 `git status`와 `git diff`로 실제 파일 변경을 확인합니다. 기존 사용자 변경과 이번 작성자의 부분 변경을 구분합니다.
  2. 관측 결과에 따라 명시적으로 정산합니다:
     ```cmd
     nexus reconcile --turn <TURN_ID> --as completed --note "<관측_요약>"
     ```
     (`--as`는 `completed`, `failed`, `abandoned` 중 실제 상태와 일치하는 값 선택)
  3. 정산은 완료·검증 성공을 새로 만드는 절차가 아닙니다. 기본 위임은 활성 작성 종료와 정산을 확인한 뒤 Codex가 기본 지침·프로젝트 지침에 따라 검토·테스트하고, 오류 수정과 보관한 추가 요청 구현을 직접 수행합니다. 불확실했던 요청을 자동 재전송하거나 추가 기능을 Claude에 다시 위임하지 않습니다. 취소된 작업은 재개하지 않습니다. 기록 정합에는 같은 Neon 세션으로 최종 구현·검증 사실만 전달합니다. 감사 모드는 정산 후 기존 스냅샷·검증 절차를 따릅니다.

`OWNER_EXITED`·`CONTROLLER_DOWN`이 나오면 기존 실행과 로그부터 확인합니다. 컨트롤러를 다시 시작하더라도 전송했던 요청을 자동으로 재전송하지 않으며, 프로세스 이름을 기준으로 다른 작업까지 강제 종료하지 않습니다.

## 5. 선택적 감사 모드의 역할·리뷰·문서·완료 가드

아래 스냅샷·리뷰 등록·검증·통합 명령은 `task create`로 만든 감사 태스크에만 해당합니다. 기본 `delegate` 세션에는 적용하지 않습니다. 전체 명령은 [감사 모드 참조](../skill/references/audited.md), 상세 복구는 [감사 모드 복구](../skill/references/audited-recovery.md)를 참고합니다.

- **`gemini review` / `gemini fix` 거부 (`ROLE_ROUTING_POLICY`):** 은퇴된 경로이며 제출·디스패치 모두 거부됩니다(과거 행은 복구·조회에 유지). 코드 리뷰는 Codex가 `nexus review prepare --task <ID> --sha <SHA>` -> 깨끗한 체크아웃 직접 읽기 -> `nexus review record --task <ID> --sha <SHA> --result-file <FILE>`로 수행하고, 코드 수정은 `nexus decide --decision fix` 후 `nexus claude fix --task <ID> --sha <SHA> --message-file <FILE>`로 실행합니다.
- **스냅샷 이후 `claude implement`/`continue` 거부 (`ROLE_ROUTING_POLICY`):** 첫 초안 스냅샷 이후에는 동일 작업·동일 세션에서 `decide --decision fix` + `claude fix --sha <SHA>`를 사용합니다.
- **리뷰·합격 게이트 오류 (`INVALID_REVIEW`, `REVIEW_CHECKOUT_MISSING`, `CHECKOUT_MODIFIED`, `ACCEPT_GATES_FAILED`):** `review prepare` 체크아웃을 수정하지 말고 리뷰하며 `summary`는 앞뒤 공백 제거 후 20자 이상, 중대한 지적(`critical`/`high`/`medium`)이 있으면 `changes_requested`를 사용합니다. `accept`는 동일 `<SHA>`의 신선한 Codex `PASS`, 통과 검증(`nexus verify --task <ID> --sha <SHA> run|record`), 미해결 차단 지원 요청(`BLOCKED` 포함) 없음을 모두 요구하며 과거 Gemini 리뷰·`waive_review`·`dispute_review`·오래된 검증은 정상 게이트를 통과하지 못합니다.
- **문서 반영·읽기 전용 완료 가드 (`DOCS_CONFLICT`, `DOCS_STALE_SOURCE`, `DOCS_POLICY_VIOLATION`, `decide complete` 거부):** `gemini export-docs`는 활성 쓰기 정산 후에만 실행하며, 제안 기준 `source_sha` 이후 파일이 변경되었거나 다른 역할의 미커밋 변경과 충돌하면 덮어쓰지 않고 차단됩니다(최신 기준으로 새 `gemini docs` 제안 요청). `decide --decision complete`는 완료된 읽기 전용 산문·조사 출력 또는 Codex가 검증·`FULFILLED` 처리한 이미지 산출물이 있을 때 허용되며 스냅샷·코드 턴·작업트리 변경·미정산 `OUTCOME_UNKNOWN`·활성 턴·미해결 차단 지원 요청(`BLOCKED` 포함)이 있으면 거부됩니다(`BLOCKED` 지원은 사유를 기록한 명시적 `nexus support cancel --id <ID> --reason "<사유>"`로만 해제하며 자동 우회 금지).
- **작업 중 새 사용자 요청:** Codex가 접수해 **동일 작업** 안에서 도메인별로 라우팅합니다(코드·테스트·수정은 활성 쓰기 정산 후 다음 안전한 Claude 턴, 산문·기록·문서·조사·이미지는 Gemini, 오케스트레이션·리뷰·검증·Git은 Codex; 강제 작업 분해 금지).
- **네이티브 이미지 지원 (`gemini image`):** 기존 `gemini-research` 세션에서 네이티브 `image-generator`만 사용합니다(SDK/API/스크립트 폴백·모델 텍스트 자동 완료 금지). 권한 거부 시 차단되며, 요청은 Codex가 생성 증거·이미지를 검수하고 공유 스테이징에 복사한 뒤 `support fulfill`로 `source`/`license`를 기록할 때까지 `ROUTED`로 유지됩니다. 기본 `image` capability는 세션 검증 전까지 `UNKNOWN`(공급자 `agy`, 명시적 `capability set` 시 레거시 provider 교정)입니다.
- **동일 `--idempotency-key` 재사용:** 실패·거부된 이전 턴이라도 같은 키를 다시 보내면 기존 턴 결과를 반환합니다. `recover`/`reconcile`로 부작용이 없음을 확인한 뒤 새 키를 발급해 재시도합니다.

## 6. 설치·업데이트·제거 충돌

- **`CONFLICT_MODIFIED_FILES` / `CONFLICT_UNOWNED_TARGET`:** 설치된 소유 파일을 로컬에서 직접 수정했거나 매니페스트에 없는 기존 파일이 대상 경로에 존재하면 덮어쓰지 않고 중단합니다. `-DryRun`으로 충돌 목록을 확인해 정리한 뒤 `-Apply`를 다시 실행합니다.
- **`EXISTING_NON_SKILL_DIR`:** 대상 `skills\nexus` 디렉터리에 `SKILL.md`도 매니페스트도 없는 임의 파일이 있으면 덮어쓰기를 거부합니다.
- **`BACKUP_RESTORE_UNAVAILABLE`:** 제거 시 최초 기준선 백업(`<state_root>\install\backups\`)의 체크섬 검증에 실패하면 기존 설치 파일과 매니페스트를 건드리지 않고 중단합니다.
- **안전한 제거:** `uninstall.ps1 -Apply`는 수정되지 않은 소유 파일과 런타임 `__pycache__`만 제거하고, 사용자 수정 파일과 `<state_root>` 데이터베이스·작업 상태는 보존합니다.

## 7. GitHub 비공개 저장소 플랜의 브랜치 보호 `HTTP 403`

- **원인** 브랜치 보호 API를 지원하지 않는 비공개 저장소 플랜(초기 비공개 운영 당시 확인)에서는 GitHub 브랜치 보호 설정 API가 `HTTP 403`(`Upgrade to GitHub Pro or make this repository public to enable this feature.`)을 반환합니다.
- **대응** 해당 제약이 있는 환경에서도 `.github/workflows/ci.yml`의 `check` 작업과 PR 워크플로는 정상 동작하므로, PR에서 `check` 성공을 직접 확인한 뒤 `Squash and merge`로 병합합니다. 공개 저장소의 실제 브랜치 보호 상태는 GitHub 저장소 설정에서 확인합니다.
