# Nexus 개발 가이드

이 문서는 Nexus 소스 환경 구성, 오프라인 테스트 실행, 기본 위임 경로와 선택적 감사 모드의 확장 절차를 정리합니다. 공급자 위임 역할은 사용자가 `$nexus`를 호출한 작업에 적용됩니다.

## 1. 개발 사전 준비

- **지원 Python 최소 버전:** **Python 3.10+** (`scripts/setup.ps1`, `scripts/sync_readme.py`, `scripts/check_repository.py`, `scripts/run_tests.py`에서 `>= 3.10` 강제)
- **런타임 의존성:** Python 표준 라이브러리만 사용(설치·일반 실행 사용자는 외부 패키지가 필요 없음)
- **개발·테스트 전용 의존성:** [requirements-dev.txt](../requirements-dev.txt)에 선언된 `pytest`
  - 이유: 프로토콜 테스트는 `unittest.TestCase` 클래스이고 역할 라우팅·설치기·저장소 테스트는 `pytest` 함수/픽스처로 작성되어 있습니다. `python -m pytest tests`를 사용해야 두 종류의 테스트가 모두 수집됩니다. `unittest discover`만 단독 실행해 역할 테스트를 누락하지 마십시오.
- Git과 Windows PowerShell 5.1 또는 PowerShell 7을 사용합니다. 선택형 검사 도구의 테스트에는 Node.js 18 이상이 필요합니다.

## 2. 로컬 개발 환경 준비

복제한 저장소 루트(`Nexus`)에서 아래 명령을 실행합니다.

```cmd
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup.ps1 -Apply -InstallDevDeps
```

- 기본 실행(플래그 없음 또는 `-DryRun`)은 파일과 설정을 쓰지 않고 계획만 출력합니다.
- `-InstallDevDeps`를 명시한 경우에만 `python -m pip install -r requirements-dev.txt`를 실행합니다(암묵적 자동 설치 없음).
- 소스 체크아웃만 테스트하고 전역 설치를 건너뛰려면 `-SkipInstall`을 함께 전달합니다.

## 3. 오프라인 검증 명령

아래 모든 검증은 오프라인으로 동작하며 공급자 CLI, GitHub API, 개인 자격증명에 접근하지 않습니다.

```cmd
python -B -m compileall -q autodispatch scripts skill/scripts tests run.py
python -B run.py skill validate
python -B scripts\sync_readme.py --check
python -B scripts\check_repository.py
python -B scripts\run_tests.py
```

직접 `pytest`를 실행할 때:

```cmd
python -B -m pytest tests
```

- `scripts/run_tests.py`는 `pytest`를 JUnit XML 출력과 함께 실행해 **테스트 0건**, **실패/오류**, **비예정 skip**이 있으면 실패(종료 코드 1)로 처리합니다.
- 로컬 Windows 머신에 선택적 PowerShell 7(`pwsh`)이 없는 경우 등 허용된 환경 사유 skip만 예외로 허용되며, 그 외 임의 skip은 즉시 실패합니다.

### 선택형 검증 도구

Node.js 18 이상에서 [도구](../skill/scripts/probes.cjs)의 [오프라인 테스트](../tests/test_probes.cjs)를 실행할 수 있습니다. 실제 화면 검사는 프로젝트에 맞는 페이지와 예상 동작을 별도로 준비합니다.

```cmd
node --test tests/test_probes.cjs
python skill/scripts/ranges.py --locate "checkKeys|checkRetry" skill/scripts/probes.cjs
python skill/scripts/ranges.py --topic code,wait,receipts
```

- `checkKeys`에 `[['Enter', 'Escape', 'Enter']]`를 넘기면 중간 확인 없이 누른 뒤 화면 갱신을 기다립니다. 호출자가 제공한 함수에서 새 창의 버튼과 실제 동작을 대조합니다. 초점이 가려졌는지는 스크롤하기 전에 확인합니다.
- `checkReturn(page, dismiss, expected)`은 닫기와 화면 갱신 후 초점을 확인합니다. `expected`에는 원래 항목의 ID로 찾는 로케이터를 넘기고, 항목을 지웠다면 제목 등 대체 대상을 지정합니다. 비동기 닫기는 `dismiss`에서 기다립니다. `needsReview`가 있으면 실제 화면을 확인합니다.
- `checkBreakpoints(page, widths, expand)`는 각 너비와 앞뒤 1px를 중복 없이 검사한 뒤 원래 크기로 복원합니다. `expand(width)`에서 키보드나 마우스로 내용을 펼치고 배치가 안정되면 텍스트 로케이터를 반환합니다. 여러 줄은 허용하되 잘린 글자를 보고합니다. 숫자와 단위처럼 한 줄이어야 하는 부분은 `textIssues`로 따로 확인합니다.
- `checkUpdates(read, [[act, target], ...], view, reload)`로 다른 탭에서 정상 변경을 연이어 수행합니다. `read`는 저장값을 새로 읽고 `target`은 작업 전 독립적으로 정합니다. 매 변경 직후와 마지막 새로고침 뒤 `view(target, index, phase)`에서 안내·화면이 일치할 때만 `true`를 반환합니다.
- `checkRetry`의 두 번째 인수가 `null`이면 한 탭에서 재시도합니다. 이때 마지막 인수 `matchesView(state, phase)`는 필수입니다. `settled`와 `reload`에서 저장 결과와 화면을 대조합니다. 다른 탭이 개입하는 경우는 별도로 검사합니다.
- `checkRecords`에는 각 행이 차지하는 키 목록과 독립적인 검증 함수를 넘깁니다. 중복 키, 한 자원을 동시에 점유한 행, 잘못된 과거 계산값을 정상 사례와 비교합니다.
- `--locate`는 대소문자를 구분하는 문자열과 행 번호를 찾고 본문은 출력하지 않습니다. 전체 길이가 확실하지 않으면 `파일:시작행-` 형식을 사용합니다. 파일 끝을 넘는 명시적 범위는 실패합니다.

최종 산출물에서는 [경로 검사](../skill/scripts/delivery.py)를 사용할 수 있습니다.

```text
python skill/scripts/delivery.py release.zip README.md docs/CHECKS.md
```

ZIP 대신 폴더도 됩니다. 인라인 링크와 이미지는 해당 문서 기준, 코드에 적힌 단순한 Node·Python·셸 스크립트 경로는 최상위 폴더 기준으로 확인합니다. 외부 URL, 문서 안 제목, 변수, 복잡한 셸 문법과 실행 성공 여부는 따로 검증합니다. 파일을 추출하거나 명령을 실행하지 않습니다. `doc`은 입력 순서로 1부터 시작합니다. 종료 코드 0은 확인한 대상에서 누락 없음, 1은 경로 문제, 2는 입력 오류입니다. `checked`가 0이면 확인한 대상이 없습니다. 문제는 20개까지 표시하고 나머지 개수는 `omitted`에 남깁니다.

자체 검사의 세부 방법은 프로젝트에 맞춰 고릅니다. [인계 결과](ARCHITECTURE.md#인계-결과-읽기)와 실제 명령 종료 코드를 함께 확인합니다.

## 4. 확장 절차

### 기본 위임과 감사 모드의 구분

- 처음 제작 요청은 원문 그대로 Claude에 전달합니다. Claude가 프로젝트 확인·설계·구현과 자신의 기본 검증을 같은 코드 작업에서 수행하고 발견한 오류를 수정한 뒤 인계합니다. Codex의 사전 설계 지시서나 별도 지시 보관·검증 준비 단계는 없습니다. Claude 작업 중에는 완료를 기다리며 추가·정정·취소 요청을 처리하고 작업 중인 부분 코드를 읽거나 수정하지 않습니다.
- Neon 기록은 Codex 검증이 끝난 후 필요한 경우 한 번 요청합니다. 대규모 독립 문서만 Claude 인계 뒤 Codex 검토와 병행할 수 있습니다. 공유 디렉터리 밖의 사본을 먼저 완성하고 수집될 때까지 보존합니다. 실행 핸들은 사본 수집 완료 신호가 아니며 활성 기록 턴에 새 근거를 첨부하지 않습니다. 미완료 검증은 대기로 표시하고 최종 결과가 초안에 영향을 줄 때만 같은 Neon 세션에서 정정합니다. 매 Claude 턴 초안이나 변경 없는 재호출은 하지 않습니다.
- 기본 `nexus delegate code|record|research`와 `nexus apply-record`는 [thin.py](../autodispatch/thin.py), [record_context.py](../autodispatch/record_context.py), [record_apply.py](../autodispatch/record_apply.py)에서 기존 컨트롤러·어댑터·`PersistentWorker`를 재사용합니다. `delegate research`는 읽기 전용 `gemini-research` 세션(`max_busy_per_provider.agy = 2`)으로 코드·기록과 병렬 실행되며, `delegate record --structured`는 `agy --json-schema`로 `record_proposal.schema.json` 출력을 강제합니다. 현재 Git 작업 폴더의 미커밋 변경과 역할별 세션을 보존합니다.
- 기본 코드 위임에는 `claude.delegate_tools`(기본 `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `PowerShell`, `Skill`, `Agent`, `WebSearch`, `WebFetch`)와 선택적 `claude.delegate_mcp_servers`(기본 `{}`)를 사용하고, Claude 서브에이전트는 `CLAUDE_CODE_SUBAGENT_MODEL`로 동일 승인 모델에 고정합니다. 기존 감사 모드는 `claude.tools`와 셸 없는 정책을 유지합니다. 일반 명령 실행 도구이므로 테스트 전용 OS 샌드박스로 설명하지 않습니다. `restricted`·`acceptEdits`·엄격한 MCP 구성과 역할·작성 범위 규칙은 유지합니다.
- 원문을 담은 `<REQUEST_FILE>`로 첫 `code --project <PATH> --message-file <REQUEST_FILE>`를 실행합니다. 제공된 참조와 이미 알려진 제약은 따로 전달하고, 일반 권한·모델·인증·작업 폴더·단일 작성자 조건을 유지합니다. 초기 분석·설계용 Codex 단계나 Neon 호출을 두지 않습니다. 독립적인 자료 조사는 별도 `delegate research`로 구현과 병행할 수 있습니다. 문서는 검증 결과가 확정된 뒤 코드 세션 핸들로 요청합니다.
- Claude는 설계·초기 UI/코드/테스트와 이후 새 기능을 같은 대화에서 구현합니다. 활성 작업 중 추가 요청은 `delegate code --session <HANDLE> --message-file <ADDITION_FILE>`로 같은 워커 입력 대기열에 바로 전달합니다. 도구 호출 뒤 같은 공급자 턴에서 읽거나 현재 응답이 먼저 끝나면 다음 턴에서 이어 처리하며, 각 명령은 해당 입력의 결과까지 기다립니다. 큐 접수·입력 ACK와 처리 완료를 구분하고 모든 접수 요청의 결과 확인 전 Codex 리뷰를 시작하지 않습니다. Codex 리뷰·테스트 중 새 동작 요청이 오면 검토를 중단하고 충돌하는 자체 편집·검사를 안전하게 멈춘 뒤 같은 Claude에 즉시 전달합니다. 이미 고친 코드와 사용자 변경을 보존하고 반환 뒤 변경·영향 범위를 검토합니다. Codex는 기존 합의 동작의 오류만 수정하며 새 기능을 구현하지 않습니다. 상태 질문은 작업을 중단하지 않습니다. 취소·전면 변경과 불확실 결과 정산을 유지하고 자동 재전송하지 않습니다.
- Claude와 Codex는 각자의 기본 검증 방식과 해당 프로젝트 지침을 사용합니다. Claude든 Codex든 오류를 고친 담당자가 필요한 테스트도 함께 보완합니다. Nexus 전용 검증 절차·체크리스트·고정 개수·필수 사용 경로·예제 실행을 두지 않습니다. 안정된 코드에서 검사를 병행할 수 있으나 자원 충돌과 단일 작성자 조건을 지키며 변경 전 결과를 변경 후 결과로 쓰지 않습니다.
- 대기·진행 확인은 명령 안에서 처리하고, 중간 진행은 stderr와 로그에, 미리보기 없는 간결한 최종 JSON과 `result_text_path`·`evidence_path`는 stdout에 반환합니다. `--include-response`만 최대 4,000자 미리보기와 길이·잘림 정보를 포함합니다. 작업마다 반복 `wait/status/result` 호출이나 호스트의 중간 반환이 전혀 없다는 전제를 두지 않습니다.
- `record --context-only`는 요청마다 `--context-file` 또는 `--from-git-diff`로 새 근거를 받습니다. 일반적인 기록에는 `--from-git-diff --diff-summary`와 검증 로그, 대상 문서를 사용합니다. 첫 기록 이후 읽기 모드를 유지하고 [자료 선별 규칙](../skill/references/commands.md#evidence-options)을 확인합니다.
- `nexus apply-record --turn <TURN>`으로 먼저 미리 봅니다. Codex가 확인한 제안에만 `--apply`를 붙입니다. 원본 해시·경로 정책·유일 매칭을 검사하며, 일부 문서만 저장된 경우 `details.applied_files`와 현재 파일을 대조합니다.
- 최종 Neon 기록 중 새 코드 요청은 같은 Claude 세션으로 전달하며 기존 고정 근거를 보호합니다. Claude 추가 구현·자체 검증과 Codex 검토·수정 뒤 결과가 문서에 영향을 줄 때만 활성 기록 턴 종료 후 같은 Neon 세션·읽기 모드로 필요한 부분을 갱신합니다. Neon은 실제 명령·관찰 결과를 사용하며 확인하지 않은 사실은 미확인으로 남깁니다. Claude와 Codex가 실제 수행한 구현·수정·검증을 구분하고 문서는 Neon 작성으로 기록합니다. Codex가 문서와 최종 상태의 일치를 확인하며, 대상 문서의 기존 변경을 보존하고 오래된 제안을 최종본으로 적용하지 않습니다.
- 기존 `tasks.py`의 감사 모드는 별도로 보존합니다. 두 모드의 명령 혼용 거부, 같은 폴더의 작성 충돌, 호출자 종료·불확실 결과의 자동 재전송 금지를 회귀 검증합니다.
- 기본 동작 테스트에는 가짜 공급자 CLI를 사용합니다. 기존 미커밋 변경, Claude 초기 작성과 같은 워커·공급자 세션의 추가 구현, 중간 Codex 오류 수정 보존, 이후 Neon 기록과 고정 근거 보호, 호출자 종료·복구·불확실 결과 정산을 확인합니다. 출력 크기 제한·근거 선택·읽기 전용 경계·활성 턴 중 첨부 거부·읽기 모드 고정도 검증합니다. 호스트가 새 요청을 전달한 뒤 Codex가 리뷰를 중단하는 판단은 스킬 규칙이며 CLI 자체의 자동 메시지 주입 기능이 아닙니다. 라이브 공급자 테스트는 명시된 요청 범위에서만 실행합니다. [이전 흐름 비교](COMPARISON_FINAL_FLOW_2026-12-10.md)는 역사적 결과이며 현재 Claude 추가 구현 흐름의 성능으로 사용하지 않습니다.

### 설계 참고: Oh My OpenAgent

아래는 Oh My OpenAgent의 커밋 `1f5faccb540c6e805c1477a4bf622703d89dba3f`에서 확인한 설계 참고입니다. 코드 복사나 설치는 하지 않았으며, Nexus의 선택된 모델·역할, 자동 대체 금지, 기존 단일 작업 흐름을 유지합니다. 새 DAG 작업 절차를 도입하는 근거로 사용하지 않습니다.

- [completion/notification.ts](https://github.com/code-yeongyu/oh-my-openagent/blob/1f5faccb540c6e805c1477a4bf622703d89dba3f/packages/senpi-task/src/completion/notification.ts): 짧은 완료 알림과 별도 전체 결과 파일을 연결하는 방식.
- [runners/in-process.ts](https://github.com/code-yeongyu/oh-my-openagent/blob/1f5faccb540c6e805c1477a4bf622703d89dba3f/packages/senpi-task/src/runners/in-process.ts): 저장된 세션을 열어 원래 요청을 자동 재전송하지 않고 재개하는 방식.
- [dag/results.ts](https://github.com/code-yeongyu/oh-my-openagent/blob/1f5faccb540c6e805c1477a4bf622703d89dba3f/packages/senpi-task/src/dag/results.ts): 결과 아티팩트와 해시를 보관해 재사용 근거를 남기는 방식.
- [task/parent-notifier.ts](https://github.com/code-yeongyu/oh-my-openagent/blob/1f5faccb540c6e805c1477a4bf622703d89dba3f/packages/omo-senpi/src/components/task/parent-notifier.ts): 호스트 내부 `pi.sendMessage`의 `triggerTurn`·`steer`로 부모에게 알리는 방식. 이 호스트 통합 기능을 일반 Nexus CLI에 그대로 적용할 수는 없습니다. 이번 변경은 기존 소프트웨어 대기를 유지하고 호스트 대기 사용 지침만 보완합니다.

참고 구현의 존재는 Nexus의 시간·토큰 절감 증거가 아닙니다. 효과는 변경 후 별도 측정해야 합니다.

### 4.1 공급자 어댑터 추가

1. `autodispatch/adapters/<provider>.py`에 아래 인터페이스를 구현합니다([base.py](../autodispatch/adapters/base.py) 참고):
   - `build_argv(spec: LaunchSpec) -> list[str]`: 마지막에 반드시 `check_forbidden(argv)`를 호출해 금지 인자(`--bare`, `--fallback-model`, `bypassPermissions` 등)를 차단합니다.
   - `encode_user_message(...) -> bytes`: 줄바꿈 구분 `stream-json` 입력 인코딩.
   - `parse_line(line: str) -> ParsedEvent`: 초기화, 배달 확인(`is_ack`), 활동, 권한 거부(`denial`), 할당량(`quota`), 결과(`TurnResult`), malformed JSON 파싱.
   - `settings_payload(...) -> dict`: 허용/거부 도구 권한과 폴백 비활성화 설정 생성.
2. `autodispatch/adapters/__init__.py`의 `ADAPTERS` 사전에 어댑터를 등록합니다.
3. `autodispatch/config.py`의 `DEFAULT_CONFIG`와 `API_ENV_VARS`에 기본값과 유료 API 차단 환경변수를 추가하고, [config.example.json](../config.example.json)을 동일 스키마로 맞춥니다.
4. `autodispatch/preflight.py`에 추론 호출 없는 메타데이터 검증(실행 파일, 버전, 필수 플래그, 인증 상태, 정확한 모델 목록)을 추가합니다.
5. `autodispatch/usage.py`에 원본 필드(`raw`) 보존 및 누락값 `None` 규칙을 지키는 정규화 함수를 추가합니다(토큰을 구독 할당량으로 임의 환산 금지).
6. 가짜/모의 CLI 스크립트를 사용한 오프라인 테스트를 `tests/`에 추가합니다.

### 4.2 CLI 하위 명령 추가 또는 변경

1. `autodispatch/cli.py`에 핸들러 함수(`cmd_<name>`)와 `build_parser()` 하위 파서 정의를 추가합니다. 최종 stdout에는 단일 JSON 문서를 출력하고 종료 코드 `0`(성공), `1`(거부/실패), `2`(사용법 오류)를 유지합니다. 대기 중 진행 메시지는 stderr로 분리합니다.
2. 기본 위임 명령은 `skill/references/commands.md`, 감사 모드 명령은 `skill/references/audited.md`를 함께 갱신합니다. 복구 동작은 각각 `recovery.md`와 `audited-recovery.md`에 반영합니다.
3. `scripts/sync_readme.py`의 `KO_HELP`에 한국어 설명을 추가하고 아래 명령으로 영문·한국어 명령 표를 함께 갱신합니다.

```cmd
python scripts\sync_readme.py
python scripts\sync_readme.py --check
```

4. `scripts/check_repository.py`와 `tests/test_repository.py`를 포함해 전체 테스트를 실행합니다.

### 4.3 프로토콜 JSON Schema 추가 또는 변경

1. `autodispatch/schemas/<name>.schema.json`을 작성합니다. `autodispatch/schemas.py`의 경량 stdlib 검증기가 지원하는 키워드만 사용합니다:
   - `type`, `required`, `properties`, `additionalProperties` (`bool`), `enum`, `const`, `items`, `minLength`, `maxLength`, `minimum`, `maximum`, `maxItems`, `pattern`.
2. `autodispatch/schemas.py`의 `SCHEMA_NAMES` 튜플에 스키마 이름을 등록합니다.
3. `autodispatch/installer.py`의 허용 목록(`_SCHEMA_FILE_RE`)이 `*.schema.json` 파일을 패키징하는지 확인합니다.
4. 정상/오류 케이스 검증 테스트를 추가합니다.

### 4.4 스킬 패키지 및 설치기 변경

- 스킬 문서(`skill/SKILL.md`, `skill/agents/openai.yaml`, `skill/references/*.md`)를 수정한 뒤 `python run.py skill validate`를 실행합니다.
- 설치·제거 테스트는 반드시 임시 디렉터리(`-SkillsRoot`, `-LauncherDir`, `-StateRoot`)로 격리해 실행하며, 전역 설치 위치나 사용자 홈을 건드리지 않습니다.

## 5. 라이브 공급자 점검 및 벤치마크 Opt-In 규칙

- **오프라인 테스트 기본 원칙:** `pytest` 스위트와 GitHub Actions CI는 절대 실제 Claude/agy/GitHub API를 호출하거나 저장된 자격증명을 요구하지 않습니다.
- **메타데이터 사전 점검(추론 호출 없음):** 기본 `delegate`는 필요한 공급자의 유효한 사전 점검이 없으면 자동으로 메타데이터를 확인합니다. 초기 환경 전체 점검이나 실패 진단 때는 아래 명령을 사용할 수 있습니다. 매 작업마다 수동 전체 점검을 추가하지 않습니다.

```cmd
nexus preflight --provider claude
nexus preflight --provider agy
```

- **벤치마크 (`autodispatch/benchmark.py`) 오프라인 vs 라이브 opt-in:**
  - 최종 소스에 오프라인 A/B/C·복구(`recovery`)·지원(`support`) 벤치마크가 포함되어 있으며, 실제 Claude 없이 동작합니다(비라이브 실행에서 `--claude-exe`는 무조건 거부).
  - 라이브 `recovery`/`support` 벤치마크는 `UNSUPPORTED`이며, 실제 공급자 호출은 `nexus benchmark run --live`처럼 `--live`를 명시할 때만 허용됩니다.
  - 실제 Claude `--live` A/B/C 실행은 Claude 할당량 소진으로 수행되지 않았으며(자동 후속 라이브 실행을 전제하지 않음), 향후 사용자가 할당량이 있는 상태에서 명시적으로 `--live`를 실행할 때만 측정합니다. 실행 전 Claude 대상 `nexus preflight --provider claude`가 `PASS` 또는 허용된 `DEGRADED`여야 하며(`--provider all` 불필요), 문서·PR에는 세션 ID·PID·개인 경로를 제거한 요약만 기록합니다.

### 5.1 소규모 실측 비교 규칙 (Codex 단독 기준선 vs Nexus)

- **기존 A/B/C와의 구분:** `autodispatch/benchmark.py`의 A/B/C 벤치마크는 Claude 세션 지속성만 비교하며, Codex 단독과 Nexus의 종단 간 비교가 아닙니다.
- **요청된 비교 범위:** 라이브 비교는 사용자가 요청한 범위에서 수행합니다. Codex 단독 기준선과 `$nexus`를 호출한 위임 작업을 구분하고, 실제 실행한 모델·effort와 역할을 기록합니다. 비교를 위해 암묵적으로 공급자를 바꾸거나 effort를 낮추지 않습니다.
- **동일 조건·격리·예산:** 동일한 작업 명세, 동일한 시작 파일, 동일한 고정 수용 검사 명령을 서로 격리된 디렉터리에서 실행합니다. 타이머 범위(구간·전체)를 사전에 명시하고, 모든 공급자 호출을 빠짐없이 집계하며, 수정 라운드는 작업에서 사전 합의된 상한 이내로 제한합니다.
- **경로와 도구 정책 공개:** 기본 위임에서는 Claude가 현재 작업 폴더에서 자체 검증을 수행한 뒤 Codex가 자신의 기본 검증을 진행합니다. 감사 모드에서는 별도 고정 SHA 체크아웃의 `verify`를 사용합니다. 어느 모드를 측정했는지와 숨겨진 워커의 명령 도구 허용 범위 등 실제 도구 정책 차이를 결과에 명시합니다. [2026-12-09 비교 보고서](COMPARISON_2026-12-09.md)의 PR #4 측정값을 새 기본 위임 경로의 성능으로 재사용하지 않습니다.
- **정직한 기록 및 과장 금지:** 작업 결과(고정 수용 검사 통과 여부), 소요 시간, 수정 라운드 수, 전체 공급자 호출 수, 관측된 공급자 사용량(`nexus usage` 등; 세션 ID·PID·개인 경로 제외)을 기록합니다. Codex 측 사용량이 관측되지 않으면 추정하지 않고 `unknown`(미관측)으로 유지하며, 단일 소규모 작업 결과만으로 절감 효과나 일반적 우위를 추론하지 않습니다.

## 6. GitHub 저장소 설정 재현

저장소 설정(기본 브랜치 `main`, squash-only, 병합 후 브랜치 삭제, auto-merge 비활성화)과 브랜치 보호 시도는 [scripts/configure-github.ps1](../scripts/configure-github.ps1)로 계획 확인 및 재현할 수 있습니다.

```cmd
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\configure-github.ps1 -Repository do-hyng/Nexus
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\configure-github.ps1 -Repository do-hyng/Nexus -Apply
```

- 기본 실행은 계획 JSON만 출력하며 GitHub에 쓰지 않습니다.
- 저장소를 새로 만들거나 공개 설정(`private`)을 변경하지 않으며 토큰을 출력·저장하지 않습니다.
- 브랜치 보호 API가 플랜 제약으로 `HTTP 403`을 반환하는 환경(예 초기 비공개 운영 플랜)에서도 스크립트는 이를 성공으로 위장하지 않고 `UNAVAILABLE_ON_CURRENT_PLAN`으로 사실대로 보고합니다.
