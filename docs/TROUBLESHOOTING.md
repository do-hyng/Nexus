# Nexus 문제 해결 가이드

사용자가 `$nexus`를 호출한 작업의 기본 경로는 `nexus delegate code|record`입니다. 기존 `task create`·스냅샷·리뷰 등록·`verify`·합격·통합 경로는 선택적 감사 모드입니다. 오류를 해결하려고 두 모드의 명령을 섞지 않습니다.

## 기본 위임: 세션, 대기, 결과 확인

- Claude 작업 중 불필요한 작업이 늘면 별도의 지시 복사·설계 재작성·검증 준비 단계를 추가했는지 확인합니다. 기존 명령의 완료를 기다리며 들어오는 추가·정정·취소 요청을 처리합니다. 작성 중인 부분 코드를 읽거나 수정하지 않고, 인계 뒤 실제 결과를 검토·검증합니다.
- 처음 제작 요청은 원문 그대로 `<REQUEST_FILE>`에 담아 Claude에 바로 전달합니다. Codex의 사전 프로젝트 분석·설계 지시서는 없습니다. Claude가 프로젝트 확인·필요한 설계·초기 구현을 같은 작업에서 수행하며 별도 설계 호출·계획 보고서·승인·초기 Neon 호출을 두지 않습니다. 제공된 참조와 이미 알려진 제약은 원문과 구분해 전달하고 실행 전제는 확인합니다.
- `nexus delegate code --project <GIT_REPO_PATH> --message-file <REQUEST_FILE>`로 원문을 바로 전달합니다. Claude가 필요한 설계·초기 UI/코드/테스트를 작성하고 추가 요구도 반환된 핸들의 `delegate code --session <HANDLE> --message-file <ADDITION_FILE>`로 이어받습니다. 시작 전 요청은 함께 전달하고 활성 구현·검증 중 요청은 같은 Claude 입력 대기열로 바로 전달합니다. 각 명령의 확정 결과를 모두 받은 뒤 인계합니다. 최신 정정·제외 조건과 현재 파일·Codex 오류 수정을 보존하며 새 세션이나 Neon 분석을 거치지 않습니다. 모든 구현을 인계받은 뒤 Codex가 검토·수정·검증을 마치고 필요할 때만 같은 핸들로 `delegate record --session <HANDLE> --context-only --from-git-diff`를 실행합니다. 최종 검증 후 영향 있는 사실만 정정합니다. 기존 권한·인증·고정 모델·단일 작성자 조건은 유지합니다.
- `PROJECT_REQUIRED`, `SESSION_PROJECT_MISMATCH`, `NOT_THIN_SESSION`, `THIN_TASK`는 프로젝트·세션·모드 선택을 확인해야 하는 오류입니다. 기본 위임은 현재 Git 작업 폴더를 사용하며 별도 스냅샷이나 `decide accept`로 해결하지 않습니다.
- `delegate` 자체가 완료까지 기다립니다. stderr 진행 메시지와 최종 stdout JSON을 구분하고, 호스트 도구가 실행 중 상태를 반환하면 기존 실행 핸들을 최대 60초 이내의 적절히 긴 간격으로 기다립니다. 중첩 호스트 대기의 바깥 제한이 안쪽 대기보다 짧으면 불필요한 중간 반환이 생길 수 있으므로 [기본 명령 참조](../skill/references/commands.md)를 확인합니다. 새 `delegate` 호출은 새 요청이므로 대기용으로 반복하지 않습니다.
- 기본 `delegate code`의 추가 요청은 같은 활성 Claude 워커로 전달됩니다. `TURN_IN_FLIGHT` 또는 작성 충돌 오류가 실제 발생하면 모드·현재 작성자·종료 중인 프로세스를 확인하고 불확실한 입력을 재전송하거나 새 세션으로 우회하지 않습니다. Codex 검토 중 새 기능 요청은 검토를 중단하고 충돌 편집·검사를 안전하게 멈춘 직후 같은 Claude에 전달합니다. Codex는 추가 기능 대신 리뷰·테스트·기존 합의 동작의 오류 수정만 맡습니다. 취소·전면 변경은 활성 작업 종료·부분 결과 정산을 먼저 수행합니다.
- 독립 조사는 `delegate research`로 병행합니다. 대규모 독립 문서만 Claude 인계 후 Codex 검토와 초안 작성을 병행할 수 있습니다. `delegate record --session <HANDLE> --context-only --message-file <INSTRUCTIONS_FILE> --context-file <EVIDENCE_COPY>`에는 원본 변경 전 공유 디렉터리 밖에 만든 불변 사본만 첨부하고 수집될 때까지 보존합니다. 실행 핸들은 수집 완료 확인이 아닙니다. 아직 검증하지 않은 사실은 대기로 표시하고 최종 검증 후 필요한 변경분만 같은 Neon 세션에 전달합니다. 매 Claude 턴 초안·활성 기록 턴 중 근거 첨부·변경 없는 재호출은 하지 않습니다.
- `COMPLETED`/`PASS`는 공급자 응답 완료이며 검증 통과나 Codex의 최종 승인을 뜻하지 않습니다. Claude와 Codex는 [각자의 자체 기본 검증](../skill/SKILL.md#agent-native-verification)과 프로젝트 지침을 따르며 오류를 고친 담당자가 필요한 테스트도 보완합니다. Nexus 전용 검증 절차·체크리스트·고정 개수·필수 사용 경로·예제 실행은 없습니다. 실제 명령·결과·미확인 범위를 전달하고 Neon은 실제 작성자·검증자와 확인된 사실을 기록합니다. Codex가 최종 문서와 완료를 판단합니다. 검사를 병행할 때도 자원 충돌과 단일 작성자 조건을 지키며 변경 전 결과를 변경 후 결과로 취급하지 않습니다.
- 기본 JSON에 `response`가 없는 것은 정상입니다. 전체 텍스트는 `result_text_path`, 공급자 결과 JSON은 `evidence_path`로 확인합니다. 필요한 경우에만 `--include-response`로 최대 4,000자 미리보기를 받으며, 잘린 미리보기를 전체 문서로 취급하지 않습니다. 결과 생성 전 실패라면 경로가 없을 수 있으므로 상태·오류를 먼저 확인합니다.
- `record`는 작업 폴더에 파일을 쓰지 않으며 `--context-only`에서는 고정 근거만 읽습니다. 기록 중 새 코드 요청은 같은 Claude가 구현·자체 검증하고 Codex가 검토·수정한 뒤 필요한 문구만 같은 Neon 세션에서 갱신합니다. 활성 기록 턴과 근거 사본을 보호하고 오래된 제안을 최종본으로 적용하지 않습니다. Claude와 Codex가 실제 수행한 구현·수정·검증을 구분하고 문서는 Neon 작성으로 기록합니다. Codex가 최종 문서 확인·반영·Git·완료를 담당하며 이미 완결된 기록은 재호출하지 않습니다.
- `CONTEXT_REQUIRED`이면 `--context-only`에 하나 이상의 `--context-file`을 첨부합니다. 첫 Neon 기록 턴 이후 같은 세션에서 읽기 모드를 바꾸면 `RECORD_CONTEXT_MODE`로 거부됩니다. 새 세션의 자동 재전송으로 우회하지 말고 기존 모드와 근거를 확인합니다.
- 제안 작성 중 대상 문서가 바뀌었다면 기존 사용자 변경을 덮어쓰지 않습니다. 현재 문서와 필요한 사실을 보존해 Neon에 갱신 제안을 요청한 뒤 다시 확인합니다.
- 근거 첨부가 거부되면 선택한 파일을 확인합니다. `--context-file`은 `record` 전용이며 UTF-8 또는 BOM이 있는 UTF-16 텍스트를 받습니다. 최대 16개·원본 파일별 1 MiB·UTF-8 변환 후 합계 4 MiB이고, 초과 파일을 자동으로 자르지 않습니다. 디렉터리·NUL 포함 텍스트·보호된 비밀/Git 경로는 첨부할 수 없습니다. 필요한 실제 로그를 선택해 다시 전달하되 검증 결과를 만들어내지 않습니다.
- `CONTEXT_IN_FLIGHT`는 같은 세션의 턴·워커가 아직 활동 중이라 공유 근거를 바꿀 수 없다는 뜻입니다. 기존 작업이 끝난 뒤 첨부를 제출합니다. 이 오류를 피하려고 새 세션이나 작성자를 만들지 않습니다.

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
  2. 필요 시 `nexus pause --task <HANDLE> --reason "quota exhausted"`로 일시 정지합니다. 작성 중이던 파일과 결과는 보존합니다.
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
