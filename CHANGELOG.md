# Changelog

이 파일은 Nexus의 주요 변경 내역을 기록합니다. 형식은 [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/) 원칙을 따릅니다.

## [Unreleased]

- 저장 중 화면 전환, 저장 뒤 다시 읽기 실패와 고정 알림에 가려진 글자를 점검할 수 있습니다. 미확인 항목과 실제 실패를 구분합니다.
- PowerShell의 이전 종료 코드와 Bash 파이프라인의 숨은 실패를 구분합니다. 구조화 문서 요청에서 프로젝트 내부 출처를 상대 경로로 표시하고 근거 사본은 유지합니다.

- 검토 시작 범위에 닫기 이벤트와 저장 직후 확인을 보강했습니다. 도움말이 공백으로 구분한 주제와 `delegate` 별칭을 인식합니다.
- 요약 시 임시 파일 제외와 검증 자료 판정을 분리했습니다. 실제 검사별 표식과 선택적인 이력 작업 번호 검사를 지원합니다.
- 최종 ZIP과 지정한 폴더의 문서·스크립트·추가 파일에 남은 실행용 캡처 ID를 위치로 보고합니다.
- 구현 첫 요청에서 임시 스크립트 예시를 분리했습니다. 검증 로그와 기존 문서로 충분할 때 코드 변경 자료를 다시 첨부하지 않도록 기록 절차를 조정했습니다.
- `delegate record --context-only`에 `--context-range`를 추가했습니다. 필요한 코드 행만 하나의 자료로 모으고 문서 원본이나 테스트 결과와 구분합니다.
- 범위 읽기에서 여러 파일의 끝 행 오류를 함께 안내합니다. `ranges.py`, `checks.py`, `delivery.py`는 작업을 시작하지 않고 `--help`로 사용법을 보여 줍니다.
- 단독 STAGEPASS 실행의 지표와 사후 채점을 함께 확인하는 읽기 전용 보고 도구를 추가했습니다.

- 작업 중이거나 결과가 불확실한 세션만 대상으로 실제 작업 폴더의 쓰기 충돌을 확인합니다. 문서 근거를 수집하는 동안 같은 폴더에 Nexus 쓰기가 발생하면 오래된 근거의 전달을 중단합니다.
- 문서 미리보기에서 제안 해시를 기록합니다. 미리보기와 달라진 제안이나 최종 내용이 비어 있는 문서는 일괄 반영 전에 차단합니다. 기본 호출 지침을 줄이고 명시적 호출 조건을 분명히 했습니다.

- 선택형 브라우저 검사에서 확정 중 충돌과 완료 화면의 잘림을 확인하고 탭별 대기를 지정할 수 있습니다. 독립 검사 실패 시 종료 코드와 함께 첫 진단을 표시합니다.
- 큰 변경 구간에는 이어 읽을 행을 표시합니다. 검증된 예시는 최종 문서에 재사용합니다.

- Git 변경 자료에서 실제 경로와 설명 문구를 구별합니다. 폴더 단위 포함·제외와 파일별 행 번호를 지원합니다.
- `--brief`로 정상 응답의 반복 항목을 줄이고 `review_ranges`로 변경 파일의 검토 위치를 안내합니다. `--topic probes`와 `--topic context`로 필요한 도움말을 조회할 수 있습니다.
- 확대 화면에서 버튼 중앙의 대상과 식별자 줄바꿈을 확인합니다. 다른 탭의 변경 전후를 비교할 때 목록·알림·확인창을 함께 검사하고, 변경 이력의 바로 앞 항목도 검증할 수 있습니다.

### Changed

- 변경 코드에서 화면 확대와 저장 이력 관련 검토 항목을 선별합니다. 실제 검사 수치가 첨부 로그에 없거나 실패한 경우 `review_gaps`로 확인할 수 있습니다.
- 숫자 줄바꿈, 손상된 항목과 정상 기록 분리, 페이지 예외를 확인하는 선택형 검사를 추가했습니다. 연속 셸 명령에서 앞선 실패가 최종 성공에 가려지는 경우도 안내합니다.
- 본문은 `--near`로 일치 구간을 합쳐 읽고 큰 기록 근거는 `sections`로 찾아볼 수 있습니다. 같은 Claude 세션의 후속 요청에서 첫 실행 예시를 반복하지 않습니다.

- 한·영 README와 흐름도, [인계 필드](docs/ARCHITECTURE.md#인계-결과-읽기), [검증 예시](docs/DEVELOPMENT.md#선택형-검증-도구), [경고별 조치](docs/TROUBLESHOOTING.md#검토-신호)를 현재 동작에 맞췄습니다.
- 변경된 앱 소스에서 같은 대화상자의 열기와 닫기 후 처리를 발견하면 인계 시 `review_hint`로 빠른 재진입 검사를 안내합니다. 추가 파일 읽기나 모델 호출은 없습니다.
- Claude에 파일별 편집과 짧은 검사를 분리하고 실패 지점만 수정하도록 안내합니다. 원본 요청과 도구 권한은 유지합니다.
- 소스 검색에 본문 없는 행 위치 조회를 추가했습니다. 기본 명령과 고급 옵션을 분리하고 공유 결과의 중복 요약을 줄였습니다.
- 기록 근거를 만들 때 Git 호출을 합치고 큰 파일의 읽기 구간을 안내합니다. 원본 해시와 합류·거절 판정은 유지합니다.
- 선택형 검사에 방향키·대화상자 연속 입력, 한 탭의 저장 재시도, 중복 점유와 과거 계산값 대조를 추가했습니다.
- 설치본에서 실행기 경로와 필요한 명령 항목을 한 번에 조회할 수 있습니다. 문서 전달 시 실행 예시의 경로와 소스 분석 요청을 구분합니다.
- 선택형 검사 도구가 저장 후 한 번 또는 계속 읽을 수 없는 상황을 재현하고, 화면 갱신과 재시작 뒤 표시값을 대조합니다. 키보드 초점의 가장자리 잘림과 이미지의 가로 넘침도 확인합니다.

- 경로를 좁힌 기록에도 자동 선별을 적용할 수 있는 `--diff-summary`를 추가했습니다. 검증 방법과 자료 요청을 구분하고, 첨부 로그와 같은 폴더의 미추적 임시 파일이 기록에 다시 섞이는 일을 줄였습니다. 자동 요약이 제외한 파일에 줄 수 계산을 요청하지 않고, 미추적 의존성과 캐시도 읽기 전에 거릅니다.
- 구현·리뷰 지침을 줄이고 UI 내부 잘림, 연속 조작과 지연 이벤트, 재시작 후 저장 대상과 개수에 주의하도록 정리했습니다. 문서는 변경 부분을 중심으로 수정합니다.

### Documentation

- 두 README에 구현과 인계, 회귀 검증, 근거 선별, 문서 반영과 병렬 처리 경로를 추가하고 [함수 호출 흐름](docs/ARCHITECTURE.md#delegate-code)을 연결했습니다.
- 공개 커밋은 영어 제목 끝에 실제 PR 번호를 붙이고, 연결된 PR의 제목과 변경·검증 기록은 한국어로 작성합니다.
- [영어 기본 안내](README.md)와 [한국어 안내](README.ko.md)를 분리했습니다. 구현과 병렬 조사, 세션 처리, 검증 후 문서 작성 흐름을 그림으로 설명하고 두 CLI 명령 표를 함께 갱신합니다.

### Fixed

- 원격 주소별 예외를 없앴습니다. 푸시 전 개인정보 검사는 기존 추적 브랜치가 있어도 푸시할 커밋의 전체 조상 이력을 확인합니다.
- 코드 요청 파일과 표준 입력을 위임 전에 검사하고, 프로그램으로 전달하는 JSON의 들여쓰기를 줄였습니다. 같은 문서 세션에서 출력 형식이 바뀔 때 새 형식을 반영합니다.
- 검증 결과 요약과 상세 자료 요청을 구분하고, 경로 순서와 관계없이 같은 이름의 파일에 제외 조건을 일관되게 적용합니다. 엔드투엔드 테스트도 선별합니다.
- 좁은 화면과 확대 글자를 함께 확인하고, 현재 보이는 화면과 동시 쓰기 전후의 저장값을 대조하도록 검증 안내를 정리했습니다.

- 캡처와 테스트 자료 경로를 작업 폴더 안으로 안내하고, 같은 실행에 합류한 요청의 반복 거절 내역은 원본 근거로 연결합니다. 문서 제안에서 로컬 경로나 작업 식별자를 발견하면 검토를 안내합니다.
- 역할 설명과 상세 자료 요청을 구분합니다. 문서 요약에 첨부한 검증 로그와 완전히 겹치는 새 로그는 경로와 해시로 참조합니다.
- 코드 요청의 들여쓰기와 줄바꿈을 유지합니다. 같은 답변에 합류한 추가 요청은 전송과 처리 시작까지의 시간을 나눠 표시하며, 시작이 확인되지 않으면 미확인으로 남깁니다.
- README에서 구현과 읽기 전용 조사가 겹치는 구간, 프로젝트별 대기와 동시 실행, 별도 검사기의 병렬 측정 범위를 그림으로 구분했습니다.
- 콘솔이 없는 Windows 환경의 한글 경로와 CMD 지연 확장 설정에서 느낌표가 포함된 경로를 지원합니다. 설치와 스킬 검사는 같은 링크 판별 함수를 사용합니다.
- 일반 사용 시나리오와 테스트 상세 요청을 구분하고 자동 자료 선택에서 명시적 제외 표현을 처리합니다. 한 번의 요청에서 같은 첨부 내용은 한 번만 저장하며 새 문서 원본을 이미 첨부한 경우 변경 내역에서 그 본문을 되풀이하지 않습니다.
- `delegate --message-file -`로 UTF-8 원문을 바로 전달할 수 있습니다. PowerShell 조기 종료 경고는 `-Skip`, `-f`, 리디렉션, 주석을 처리하고 일반적인 파일 탐색과 `git log`를 제외합니다.
- README 역할 표와 구현 흐름도에 같은 색상을 적용하고, 공개 배포 전후의 작성자 정보와 설치 검증 절차를 명시했습니다.
- PowerShell에서 검사 출력을 줄일 때 외부 프로그램의 종료 코드를 보존하는 방법을 안내합니다. 출력을 일찍 끊을 수 있는 Claude 호출을 감지하면 검증 주의 사항을 전달합니다.
- 추가 요청에서 기존 파일의 부분 수정을 우선하고, 오류 수정 중에는 영향 범위부터 확인하도록 안내합니다. 화면 검증은 여러 상태가 겹칠 때의 실제 조작까지 포함합니다.
- 대기 중 작업과 워커, 제어 프로세스 상태를 한 번에 조회합니다. 같은 응답에 합류한 추가 요청의 반복 알림을 줄이고 미리보기가 필요 없는 코드 응답 본문을 다시 읽지 않습니다.
- 실행 결과가 담긴 로그와 구현 변경이 있으면 검증 담당자나 결과 요약을 언급해도 테스트 본문을 덧붙이지 않습니다. 상세 설명, 지목한 파일과 명시한 diff 필터는 우선합니다.
- 추가 요청을 다음 대기 전에 원문으로 전달하고 문서 예시를 실제 입력 형식과 대조하도록 안내합니다.
- 임시 서버를 정리한 뒤 실제 종료를 확인하도록 안내합니다. 문서 요청에 검증 결과와 한계를 요약하거나 검증 사실을 지어내지 말라는 문구가 있을 때 불필요한 테스트 본문 전달을 줄였습니다. 상세 설명과 개별 파일 요청은 계속 우선합니다.
- 검증 로그가 있어도 구현 변경 본문이 없으면 스타일·테스트 본문을 보존합니다. 결과 요약과 상세 설명 요청을 구분하고, 자동 선별에 쓴 구현 diff와 미추적 파일 내용을 재사용합니다.
- Windows에서 여러 작업이 동시에 시작될 때 Win32 API의 자료형이 섞이던 문제를 수정했습니다. 백그라운드 프로세스의 로그 파일 처리도 정리했습니다.
- Claude에 긴 명령을 파일별 저장과 실행으로 나누도록 안내하고 작업 폴더 안에 임시 스크립트 경로와 저장 후 확인 명령을 제공합니다. 저장이 거부되면 해당 실행을 건너뛰도록 명시했습니다.
- 검증 로그가 있는 `delegate record --from-git-diff`에서 구현 변경과 함께 전달하던 불필요한 스타일·테스트 본문을 줄였습니다. 명시한 필터와 읽기 전용 조사의 동작을 유지했습니다.
- Windows에서 Nexus의 `agy` 사전 검사·사용량 조회·작업 프로세스에만 자동 업데이트 중지 환경 변수를 설정합니다.

- **문서 반영·diff 스냅샷·인덱스 추적 안전성 보강 및 보호 규칙 강화:**
  - `apply-record`는 상위 경로와 제안 간 충돌을 미리 확인하고 기존 문서 교체를 재시도할 때마다 원본 해시를 검사합니다. 새 파일은 임시 파일 저장과 동기화를 마친 뒤 목적지가 비어 있을 때만 공개합니다. 저장 오류는 `RECORD_IO_ERROR`와 실패 경로, `details.applied_files`로 보고합니다.
  - `--context-file`로 근거에 첨부된 기존 문서가 이후 이름 변경·삭제된 상태에서 제안이 `base_sha256: "absent"`로 이전 경로 재생성을 시도하면 `TARGET_MODIFIED`로 거부하도록 수정.
  - `--from-git-diff`는 선택한 파일명을 Git의 리터럴 경로로 지정하고 하위 경로를 별도로 제외합니다. `[id].ts` 같은 이름이 다른 파일과 일치하거나, 파일이 폴더로 바뀔 때 제외한 문서나 보호 파일 내용이 함께 수집되는 문제를 수정했습니다.
  - 긴 경로 목록은 여러 Git 명령으로 나누고 변경 통계를 합산합니다. 운영체제의 명령 길이 초과 오류는 `GIT_ARGS_TOO_LONG`으로 구분합니다.
  - `setup.ps1`의 설정 오류 메시지가 설치 경로 길이에 따라 종료 코드 중간에서 줄바꿈되는 현상을 수정했습니다.
  - `--from-git-diff`의 미추적 파일 처리 시 64 KiB 단위 점진 디코딩으로 바이너리를 크기 제한 검사 전에 먼저 판별해 1 MiB 초과 바이너리가 전체 스냅샷 생성을 `CONTEXT_TOO_LARGE`로 막지 않도록 수정(1 MiB 초과 텍스트 파일은 기존대로 실패 닫힘 유지).
  - `capture_baseline`과 `check_turn_delta`는 시작 커밋과 달라진 인덱스 항목을 비교해 스테이징 변경을 `INDEX_CHANGED`로 표시합니다. 충돌 단계와 이전 기준선 형식을 지원하며 사용자 인덱스를 수정하지 않습니다.
  - 보호 파일 패턴(`SECRET_AND_GIT_PATTERNS`, `policy.claude.deny`, `policy.gemini_fix.deny`)에 `credentials.json`, `secrets.json`, `.npmrc`, `.pypirc`를 추가하고, `skill/SKILL.md`에 요청 유형별 라우팅 표·`D:\Works\nexus.cmd` 명시 호출·기존 미커밋 변경 혼재 시 `--diff-path`/`--diff-exclude` 스코프 안내를 추가.

- **Claude CLI 도구 이름 호환:** 명시적으로 허용한 `Agent`가 CLI 초기 응답에서 `Task`로 표시돼 시작이 차단되는 문제를 수정. 두 이름만 동등하게 인정하며, 위임 도구를 허용하지 않은 설정에서는 계속 차단.

- **문서 반영 시 사용자 수정 보존:** `apply-record`가 기존 문서의 원본 해시와 근거 사본을 모두 받지 못하면 덮어쓰기를 거부. 모든 대상 파일을 실제 쓰기 직전에 다시 확인해 검증 도중 생긴 사용자 변경을 보존하고, 파일별 원자적 반영과 여러 파일 전체의 트랜잭션을 구분해 안내.

### Changed

- 진행 중 추가 요청은 같은 Claude 대화에 원문으로 바로 전달하도록 안내합니다. 각 역할은 검증 방법을 스스로 선택합니다. Codex는 큰 출력을 나눠 읽고, 검증 로그를 재사용하며, 데이터 손실 위험은 직접 확인하거나 미검증으로 표시합니다.
- Claude Code가 검색 보조 모델을 선택합니다. Nexus가 호출과 사용량을 대조해 `web_search`에 기록하며 코딩·하위 에이전트·페이지 읽기는 Opus 5.5를 유지합니다.
- 작업 대기 이유와 제공자별 동시 실행 한도를 표시합니다. 검증 로그 판별을 보완하고 테스트별 설명에 필요한 파일을 빠뜨리지 않도록 했습니다.
- 사용자별 런처 경로와 설치·이용 조건을 안내합니다. 배포 전 개인 이메일·인증정보와 비공개 이력을 확인하는 로컬 Git 훅을 추가했습니다.
- **실패 경로 검증 품질 강화 및 diff 스냅샷·프롬프트·영수증 효율화:**
  - `delegate record|research --from-git-diff`에 `--diff-exclude`, `--diff-path`, `--diff-stat-only` 옵션을 추가해 `Status`/`Diff Stat`/제외 목록은 유지하면서 문서 작성에 불필요한 대용량 CSS·테스트 본문을 생략 가능하게 함.
  - `SKILL.md`를 기본 흐름에 대해 자급자족하도록 핵심 명령·`--from-git-diff`/`apply-record` 규칙·호스트 대기·PowerShell UTF-8 단회 읽기·충돌 없는 검증 병렬화·`delegate code ∥ research` 동시 핸들 패턴을 압축 정리해 `references/commands.md` 중복 로드를 줄이고, 고정 체크리스트 없이도 Claude(모든 상태 변경 호출부의 실패·롤백 일관성 및 작업 폴더 내 임시 검증 아티팩트 저장)와 Codex(단순 `try/catch` 눈검토 대신 핵심 실패 경로·오류 주입 검증 집중)의 네이티브 품질 기준을 강화.
  - `delegate record --structured` 실행 시 Neon 턴 안내에서 충돌하는 마크다운 코드펜스 지시를 제거하고, 진행 출력의 작업 폴더 절대경로 접두 제거·합류 턴 영수증 간소화·Claude CLI `command_lifecycle` 이벤트 정상 인식을 반영.
- **Claude 네이티브 코딩 능력 확장, Google `agy` 병렬 조사·스키마 강제 및 토큰 효율화:** 기본 `delegate code`의 `claude.delegate_tools`에 `Agent`, `WebSearch`, `WebFetch`를 추가하고 Claude 워커 프로세스에 `CLAUDE_CODE_SUBAGENT_MODEL`을 승인 모델로 고정. `claude.delegate_mcp_servers`(기본 `{}`)로 엄격한 MCP 구성을 유지한 채 명시 허용한 MCP 서버만 노출. `delegate research`(읽기 전용 `gemini-research` 병렬 조사, `max_busy_per_provider.agy = 2`, 광범위 탐색 시 Antigravity 내장 읽기 전용 조사 활용)와 `delegate record --structured`(`agy --json-schema` + `record_proposal.schema.json`) 추가. `delegate record --from-git-diff`로 diff·신규 텍스트 파일 고정 스냅샷을 자동 생성하고, `nexus apply-record --turn <TURN> [--apply]`로 `policy.gemini_docs`·원본 SHA-256·`old_text` 유일/비중첩 매칭을 검증한 원자적 문서 반영 추가. 기본 문서 흐름을 Codex 검증 확정 후 Neon 1회 호출로 정리하고 `SKILL.md`·`commands.md`·역할 시스템 프롬프트·결과 안내의 중복을 축소.
- **에이전트 자체 검증:** 기본 `delegate code`에서 Claude가 구현 후 자신의 기본 검증·오류 수정을 수행한 뒤 Codex의 기본 리뷰·검증으로 전달. 별도 회귀 검증 지침 대신 오류를 고친 담당자가 필요한 테스트도 보완하는 공통 기준을 적용. 기본 위임 전용 명령 도구를 허용하며 선택적 감사 모드의 셸 제한은 유지.


- **Claude 작업 중 추가 입력:** 같은 `delegate code --session` 명령으로 진행 중인 Claude 프로세스에 요청을 전달. 도구 호출 뒤 같은 공급자 응답에 합쳐지거나 다음 턴에서 처리되며, 각 명령은 해당 입력까지 처리한 결과를 기다림. 수신 확인과 결과의 요청 UUID를 구분해 추가 요청 누락·조기 완료를 방지하고, 여러 요청이 공유한 응답의 사용량은 한 번만 집계. 최초·추가 요청 결과를 모두 확인한 후 Codex 검토와 Neon 초안을 시작.
- **기본 역할과 병렬 기록 변경:** 같은 원문으로 Neon의 요구사항·완료 기준 정리와 Codex의 코드·환경 조사 및 임시 구현안 준비를 병행. Neon의 범위 확대와 Codex의 요구사항 재작성을 피하고, 결과를 원문·임시안과 대조해 최종 지시를 확정한 뒤 Claude를 시작. `record --project ... --context-only`로 받은 세션에서 `code --session ...`에 원문·검토한 Neon 정리본을 그대로 포함한 메시지와 기술 지시를 전달하며 임의 결과 경로의 읽기 권한을 가정하지 않음. Claude는 초기 코드·테스트를 작성하고 인계 뒤 전체 변경 리뷰·테스트·직접 수정·추가 요청·Git은 Codex가 담당. 수정을 Claude에게 재인계하지 않음. 같은 Neon 세션·읽기 모드는 고정된 근거로 Codex 검증·수정과 문서 초안을 병행하고, 미완료 검증을 표시하며 실제 달라진 사실·새 결과가 있을 때만 최종 정합을 한 번 요청. 실행 배치는 Codex와 호스트 도구의 책임이며 CLI가 Codex 작업을 자동 예약하지 않음.
- **워커 작업량 지침:** Claude의 초기 작성은 요청한 기능과 의미 있는 테스트에 집중하고, 선택 기능·추상화·동등 테스트의 불필요한 확대를 피함. Neon은 전달된 요청·근거로 요청한 분량의 문서를 작성하며, `--context-only`에서 부족한 사실은 변경 중인 소스를 읽는 대신 미확인으로 남김.
- **기본 위임의 응답·문맥 출력 축소:** `delegate` 기본 결과에서 응답 미리보기를 제거하고 전체 `result_text_path`와 공급자 근거 `evidence_path`를 반환. `--include-response`는 최대 4,000자와 잘림 정보를 명시하는 선택 옵션. `record` 전용 반복 `--context-file`로 선택한 UTF-8 근거를 공유 읽기 전용 디렉터리에 복사해 Neon이 직접 읽도록 전달.
- **검토·기록 인계 지침 보완:** 작성 완료 후 이번 변경 전체·새 파일·테스트와 관련 기존 코드를 검토하고, 후속 수정은 변경·영향 중심으로 확인. 검증 범위는 유지하며 전체 로그를 보관하고 간결한 결과만 문맥에 출력. Codex의 인계용 문서 초안·로그 재작성과 미리보기 후 원문 중복 읽기를 피하고, 기존 소프트웨어 대기와 호스트 실행 핸들을 사용. 상세 진행은 stderr로 유지하며 호스트의 대기 동작을 바꾸거나 캐시 적중·모델 무호출을 보장하지 않음.
- **중단·오류 처리 수정:** 컨트롤러 비정상 종료 중인 턴을 `OUTCOME_UNKNOWN`으로 보존하고, 전송 전 검사 오류는 `FAIL_DISPATCH`로 종료해 무한 대기를 방지. 명시적 사용자 취소와 오류 종료를 구분하며, 권한 거부·변경 검사 실패를 정상 성공으로 반환하지 않음.
- **기본 위임 경로 단순화:** `delegate code|record`로 현재 작업 폴더에서 작성자를 위임하고, Codex의 일반 리뷰·직접 테스트·Git 흐름을 유지. 내부 완료 대기, 역할 세션 재사용, 기존 변경 baseline과 workspace 작성자 충돌 검사를 추가. 기록 요청은 묶어서 전달하며 기존 고정 SHA/worktree 절차는 선택적 감사 모드로 보존. `$nexus` 명시 호출 정책 유지. 아래 이전 개편의 역할·snapshot/review/verify 게이트는 감사 모드에 해당.

- **감사 모드의 역할 분담 및 라우팅 개편:** Codex를 유일한 가시 오케스트레이터·계획·로컬 정밀 SHA 코드 리뷰·테스트/도구/Git 실행·최종 결정 주체로, Claude(`claude-opus-5-5` / `high` 고정)를 전체 코드·테스트·수정 담당으로, Gemini(`gemini-4-neon-xhigh` / `xhigh` 기본)를 전체 산문·요구사항·기록·문서·조사·네이티브 이미지 생성 담당으로 재정의.
- **Claude 수정 경로 및 은퇴 경로 차단:** 첫 스냅샷 전 `claude implement`/`continue`, `decide --decision fix` 이후 동일 작업·동일 세션에서 `claude fix --task <ID> --sha <SHA> --message-file <FILE>` 지원(직렬 쓰기). 신규 `gemini review`·`gemini fix`는 제출과 컨트롤러 디스패치 모두에서 `ROLE_ROUTING_POLICY`로 거부하며, 과거 이력 행은 조회·직렬 쓰기 방어·`OUTCOME_UNKNOWN` 복구를 위해 보존.
- **Codex 로컬 코드 리뷰 및 합격 게이트 강화:** `nexus review prepare --task <ID> --sha <SHA>`(깨끗한 읽기 전용 체크아웃 반환)와 `nexus review record --task <ID> --sha <SHA> --result-file <FILE>`(`review_result` 검증, 의미 있는 `summary` 20자 이상, 중대한 지적 포함 `pass` 거부, 체크아웃 무결성 확인, `reviewer='codex'` 출처 기록) 추가. `decide --decision accept` 및 `integrate`는 동일 `<SHA>`의 신선한 Codex `PASS`와 통과 검증을 요구하며 과거 Gemini 리뷰·`waive_review`·`dispute_review`·수정 전 오래된 검증은 정상 게이트로 인정하지 않음.
- **병행 산문 초안, 안전한 문서 반영 및 읽기 전용 완료:** `gemini docs`가 `QUEUED`/`RUNNING` 중에도 별도 읽기 전용 `prose` 체크아웃(`checkouts/<task_id>/prose`)에서 Claude 코딩과 병행해 제안을 스테이징할 수 있으며, 쓰기 정산 후 `gemini export-docs`(`docs_apply`)가 허용 경로·충돌(`DOCS_CONFLICT`)·오래된 기준(`DOCS_STALE_SOURCE`) 가드를 거쳐 반영. 완료된 읽기 전용 산문 작업 전용 `decide --decision complete` 추가.
- **네이티브 이미지 지원 경로 및 차단 가드 완성:** 기존 `gemini-research` 세션에서 네이티브 `image-generator`만 사용하는 `nexus gemini image --support <ID> --message-file <FILE> [--task <ID>]` 지원(실제 아티팩트 경로 반환 후 `ROUTED` 유지, 권한 거부 차단, Codex 검수·공유 스테이징 복사·`support fulfill` 필수, 모델 텍스트 자동 완료 및 SDK/API/스크립트 폴백 금지, 기본 capability `UNKNOWN`/공급자 `agy` 및 명시적 재선언 시 레거시 provider 교정). 미해결 차단 지원 요청(`BLOCKED` 포함) 시 `decide complete`·`decide accept` 차단(명시적 사유 기록 `support cancel`만 허용) 및 이미지 전용 `decide complete` 지원.
- **네이티브 스킬 지원·효율 보완·비교 기록 갱신:** `agy` 호출에서 스킬을 비활성화하는 `--disable-slash-commands` 제거 및 기존 알려진 네이티브 전역 스킬 루트 읽기 전용 허용(정확한 `--add-dir`, 셸·MCP·쓰기·비밀정보 확장 없음, 동일 고정 Neon XHigh/권한 유지). 동등한 `preflight` 갱신 시 동일 워커 PID·세션 유지 및 무관한 Gemini 문서 정책·타 프로파일 변경 시 Claude 워커 비무효화 반영(제품 타임아웃 Claude 5400s / `agy` 3600s 유지; PR #4 병합·CI 통과 완료). 동결 벤치마크(`benchmarks/inventory-reservation/`), 완료된 쌍대 비교 보고서(`docs/COMPARISON_2026-12-09.md`) 및 관련 문서 갱신(역사적 `docs/PERFORMANCE_REVIEW.md`, `0.1.0-baseline` 기록, 불변 `inputs/design-v2.md` 유지).

### Verified & Known Limits

- **이전 기본 위임 흐름의 중간 난도 비교:** Task Board API의 응답·문맥 출력 최적화 전 쌍은 Codex 단독 `503.061초` / Nexus `1027.064초`, 최적화 후 새 쌍은 `525.454초` / `1041.215초`. 각 비교의 양측 최종 독립 검사는 모두 **38/38 통과**이며 초기 독립 평가 포함·최종 평가 제외. 두 쌍 모두 Claude가 수정까지 맡고 Neon은 마지막에 기록한 이전 흐름의 측정으로, 현재 Codex 직접 수정·병렬 기록 흐름의 실제 성능은 미측정. 비용·품질 우위를 뜻하지 않으며 오프라인 검증과 CI 결과는 PR에 기록.
- **PR #4 오프라인 전체 검증 기록:** `pytest` 총 90건 중 89건 통과·예정된 환경 사유(`pwsh`) 1건 생략·실패 0건(104.77초), `compileall`, `run.py skill validate`, 공식 `quick_validate`, `sync_readme.py --check`, `check_repository.py`, `git diff --check` 모두 통과, 설치본과 소스 바이트 일치 확인.
- **라이브 기능 검증 완료:** 격리 프로젝트 네이티브 Gemini 스킬 프로브 34.108초 PASS(참조 파일 읽기 증거 확인·`DONE`·컨트롤러 정상 종료), Nexus `gemini image` 라이브 경로 57.738초 PASS(이전 단독 프로브 47.981초와 별도; 1024×1024 JPEG 네이티브 호출·디코딩·시각 확인·SHA-256 검증·`support fulfill`·이미지 전용 `decide complete` -> `DONE`; 실제 픽셀 생성 모델은 미확인).
- **PR #4 감사 모드의 완료된 쌍대 비교 및 미실행 항목:** `benchmarks/inventory-reservation` 동결 54테스트 쌍대 비교 완료 — 양측 모두 **54/54 통과**, Codex 단독 `623.731초` 대 Nexus `977.477초`(`+353.746초` / `+56.715%` / `1.567배`), 보고 출력 토큰 합계 `25,236` 대 `109,853`(`~4.353배`, 공급자별 단위·추론 포함·요금 아님; 이전 할당량 중단 실행 `104.772초`는 별도 분리, `docs/COMPARISON_2026-12-09.md`). 별개의 실제 Claude `--live` A/B/C 마이크로벤치마크는 미실행이다.

## [0.1.0-baseline] - 역사적 초기 구현 기록 (이전 역할 분담)

> 아래 항목은 역할 분담 개편 이전의 초기 구현 기준선을 보존한 역사적 기록이며, 현재 운영 지침이 아닙니다.

### Added

- **오케스트레이션 런타임 (`autodispatch/`, `run.py`, `nexus.cmd`):**
  - 단일 가시 Codex 터미널과 숨겨진 지속 실행 워커(`claude`, `agy`)를 연결하는 JSON CLI 및 백그라운드 컨트롤러(`SQLite WAL`, 단일 소유권 lease + fencing epoch, Windows Job Object 프로세스 트리 관리).
  - 역할 분리 라우팅 정책: Claude(`claude-opus-5-5` / `high` 고정) 초기 구현(`implement`, `continue`), Gemini(`gemini-4-neon-xhigh` / `xhigh` 기본, `hydrogen-test` 명시 opt-in) 정리·문서·조사(`organize`, `docs`, `research`)·독립 리뷰(`review`)·초안 이후 수정(`gemini fix`, 역할 `gemini-fix`, 자가 승인 금지).
  - 메타데이터 기반 `preflight`(구독 인증·필수 플래그·정확한 `agy models` slug·유료 API 환경변수 차단), 조기 Git Worktree 및 고정 스냅샷 SHA 검증(`snapshot`, `verify`, `decide`, `integrate`), 비동기 지원 큐 및 워커 MCP 서버(`request_support`, `get_support_result`, `report_progress`, `submit_result`), 명시적 로컬 분석 캐시(`cache`), `OUTCOME_UNKNOWN` 명시적 복구(`recover`, `reconcile`), 오프라인 A/B/C·복구·지원 벤치마크(`autodispatch/benchmark.py`, 비라이브 `--claude-exe` 거부, 라이브 `recovery`/`support` `UNSUPPORTED`).
- **스킬 패키지 및 안전 설치 수명주기 (`skill/`, `install.ps1`, `uninstall.ps1`, `autodispatch/installer.py`, `autodispatch/skillcheck.py`):**
  - 명시적 `$nexus` 호출 스킬(`allow_implicit_invocation: false`), 명령·복구 참조 문서, stdlib 전용 스킬 패키지 검증기.
  - 허용 목록 기반 설치·업데이트·제거, 최초 설치 기준선 외부 백업 및 업데이트 시 보존, 트랜잭션 롤백, 충돌·심볼릭 링크 차단.
- **저장소 자동화·CI·문서:**
  - `scripts/setup.ps1`(사전 점검, 비-PATH 표준 CLI 경로의 Nexus 전용 `config.json` 계획/반영, README 명령 표 동기화, `install.ps1` 위임, 명시적 개발 의존성 설치).
  - `scripts/sync_readme.py`, `scripts/check_repository.py`, `scripts/run_tests.py`, `scripts/configure-github.ps1`.
  - `.github/workflows/ci.yml`(읽기 전용 토큰, Windows 러너, 컴파일·스킬 검증·README/저장소 검사·pytest·격리 설치 수명주기·최종 `check` 게이트) 및 `.github/pull_request_template.md`.
  - 한국어 `README.md`, `CONTRIBUTING.md`, `AGENTS.md`, `config.example.json`, `requirements-dev.txt`, `docs/ARCHITECTURE.md`, `docs/DEVELOPMENT.md`, `docs/TROUBLESHOOTING.md`, `docs/README_RULES.md`, `docs/README_TEMPLATE.md`, `docs/PERFORMANCE_REVIEW.md`, 갱신된 `docs/REQUIREMENTS.md`.

### Pending / Known Limitations

- 실제 Claude `--live` A/B/C 벤치마크 및 정상 운영 비교 효과는 Claude 할당량 소진으로 실행되지 않아 미측정 상태이며(자동 라이브 실행을 전제하지 않음), 라이브 `recovery`/`support` 벤치마크는 `UNSUPPORTED`입니다.
- GitHub Actions CI(`check`)의 원격 첫 실행 결과는 초기 PR 생성 후 기록할 예정입니다.
- 초기 비공개 저장소 운영 당시 GitHub 플랜에서는 서버 측 브랜치 보호 API가 `HTTP 403`으로 제한되어 있었으며, PR에서 `check` 통과를 직접 확인하고 `Squash and merge`로 병합했습니다(과거 비공개 운영 기록).
