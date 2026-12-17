# Nexus

[English](README.md) · **한국어**

**Codex가 한 터미널에서 개발을 총괄합니다.** Claude Code는 구현과 테스트를, Antigravity(Gemini Neon)는 독립 조사와 문서 초안을 맡습니다. Codex가 결과를 검증하고 최종 산출물을 결정합니다.

[빠른 시작](#빠른-시작) · [구조](#구조) · [동시 실행](#동시-실행) · [명령어](#명령어) · [복구](#복구) · [검증](#검증과-비교-결과) · [변경 이력](CHANGELOG.md)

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

Claude는 먼저 실행 가능한 부분을 테스트하고 필요한 회귀 검사를 추가합니다. Neon은 독립적인 질문을 병렬로 조사할 수 있습니다. Codex는 설계에 필요한 조사 결과를 먼저 확보하고 문서 초안을 요청하기 전에 남은 위험을 확인합니다. 점선은 선택 경로입니다.

![Codex가 요청을 분류하면 Claude는 구현하고 Neon은 병렬로 조사합니다. Codex가 결과를 확인하고 결함을 수정하며 요청한 문서를 검토합니다.](docs/nexus-flow.ko.svg)

[흐름도 크게 보기](docs/nexus-flow.ko.svg) · [함수 호출 경로](docs/ARCHITECTURE.md#delegate-code) · [인계 결과 읽기](docs/ARCHITECTURE.md#인계-결과-읽기)

문서만 요청하면 Codex가 바로 `delegate record`를 호출할 수 있습니다. 코드 변경이 있으면 보통 검증 후 초안을 한 번 요청합니다. 배포는 명시적으로 요청할 때만 진행합니다.

### 실행 구조와 소스 위치

| 단계 | 소스 | 처리 내용 |
| --- | --- | --- |
| 1 · 분류 | [스킬](skill/SKILL.md) · [CLI](autodispatch/cli.py) | Codex가 리뷰를 직접 맡습니다. 구현·조사·기록은 각각 `delegate code`, `research`, `record`로 보냅니다. |
| 2 · 세션 | [thin.py](autodispatch/thin.py) · [preflight.py](autodispatch/preflight.py) | `delegate`가 공급자를 확인하고 세션을 열거나 이어 갑니다. `submit`이 쓰기 충돌을 확인합니다. |
| 3 · 배정 | [controller.py](autodispatch/controller.py) · [store.py](autodispatch/store.py) · [gitops.py](autodispatch/gitops.py) | `cmd_turn`이 동시 실행 한도를 확인합니다. 새 구현 작업을 보내기 전에 작업 폴더의 상태를 기록합니다. |
| 4 · 실행 | [worker.py](autodispatch/worker.py) · [procutil.py](autodispatch/procutil.py) · [usage.py](autodispatch/usage.py) · [Claude](autodispatch/adapters/claude.py) · [Neon](autodispatch/adapters/agy.py) | 워커가 요청을 보냅니다. Nexus가 실제 모델, 권한과 실행 결과를 확인합니다. |
| 5 · 검증 | [구현 지침](autodispatch/prompts.py) · [인계](autodispatch/thin.py) · [구간 선별](autodispatch/review.py) | `result_view`가 변경 경로와 추천 구간을 반환합니다. Codex가 실제 동작을 확인하고 결함을 수정한 뒤 영향 범위를 다시 검사합니다. |
| 6 · 기록 | [근거 선별](autodispatch/record_context.py) · [문서 반영](autodispatch/record_apply.py) | Neon은 고정된 근거를 읽습니다. Codex가 최종 로그와 초안을 대조하고 미리보기 후 대상이 그대로일 때만 반영합니다. |

<details>
<summary>구현 경로 · 대기열, 인계와 회귀 검증</summary>

공급자 한도가 차면 대기합니다. 같은 작업 폴더의 쓰기 충돌은 차단합니다. 추가 요청은 `--session`으로 보내고 인계 전에 각 요청의 결과를 확인합니다. 결과가 불명확하면 자동으로 다시 보내지 않고 [복구 절차](skill/references/recovery.md)를 따릅니다.

Claude는 기존 검사를 활용해 한 흐름을 먼저 확인한 뒤 검사 범위를 넓힙니다. Bash에서는 `set -o pipefail`을 켜고 다음 명령 전에 파이프라인 종료 코드를 보존합니다. [PowerShell 예시](skill/SKILL.md#agent-native-verification)는 검사마다 별도 셸에서 실행합니다. 긴 스크립트는 셸 길이 제한을 피하도록 `Write`로 저장합니다. 임시 스크립트는 직접 저장한 뒤 내용이 있고 링크가 아닌 일반 파일인지 확인합니다. Codex는 독립적으로 검토합니다. 재사용할 테스트에는 실행 폴더를 `CAPTURE_DIR` 같은 프로젝트별 환경 변수로 전달합니다. 변수가 없으면 실행 시 새 로컬 폴더를 만듭니다.

[기본 명령](skill/SKILL.md#core-commands)으로 바로 시작합니다. 실행기 경로가 필요하면 `--topic launcher`, 코딩 옵션은 `--topic code`, [Node.js 검사 도구](skill/scripts/probes.cjs)는 `--topic probes`로 조회합니다. 감사 모드와 설치, 전체 명령은 [상세 문서](skill/references/manuals.md)에서 확인합니다.

먼저 `review_ranges`를 [범위 읽기](skill/scripts/ranges.py)에 한 번에 전달합니다. 고정된 ID로 같은 대화상자를 열고 닫는 경우 즉시 다시 연 창이 이전 종료 이벤트의 영향을 받는지 확인합니다. 최대 8개 구간에 저장 함수와 같은 파일 안의 호출 위치 2곳, 잠금 지원 여부를 확인하는 분기가 포함될 수 있습니다. 잠금을 쓸 수 없는 경우도 따로 검증합니다. 겹치는 구간은 합쳐집니다. `[remaining]`부터 이어 읽고, 구간 조회와 `--near`에 같은 `--once DIR`을 씁니다. 텍스트 조회에 `--once`를 쓰면 내장 명령 문서의 줄 범위도 기억합니다. `--outline`과 `--locate`는 매번 색인을 보여 줍니다. 출력 전송을 마친 뒤 같은 폴더를 쓰는 병렬 작업의 읽기 기록을 합칩니다. 변경되지 않은 1MiB 이하 파일에 적용됩니다. 이미 동시에 요청한 구간, 기록이 지연된 경우, 별도 명령으로 읽은 파일은 다시 표시될 수 있습니다. 행 번호는 `--locate "단어|다른 단어" 파일`, 앞뒤 문맥은 `--near 4 "단어|다른 단어" 파일`, 선언은 `--outline 파일`, 끝까지는 `파일:시작행-`으로 조회합니다. `--topic code context`로 해당 명령의 도움말을 읽거나 `--topic checks`로 실행기를 시작하지 않고 사용법을 확인합니다.

선택한 요소와 페이지가 모두 가로로 넘치면 `textIssues`가 첫 번째 화면 경계 오류에 페이지 초과 폭을 픽셀 단위로 표시합니다(`pageOverflow`). 검사 실패 로그가 길면 마지막 부분과 함께 앞쪽에서 찾은 오류를 `first_failure`에 표시합니다. 세부 내용은 전체 로그에서 확인하세요.

문서 요청 전에 검토 제안과 실제 검사 조건을 대조해 빠진 부분을 [브라우저 검사](skill/references/browser.md)로 확인합니다. `checkBreakpoints`의 `'auto'`는 로드한 CSS의 화면 전환점과 인접 너비를 검사합니다. `extraWidths: [360]`을 넣으면 지정한 화면 너비도 중복 없이 한 번 검사합니다. [병렬 실행기](skill/scripts/checks.py)는 독립 명령을 `:::`로 구분해 최대 4개까지 실행하고 로그와 종료 코드를 각각 저장합니다. `evidence.log`는 명령 인자와 원본 출력을 제외하고 `exit=N`을 남깁니다. 검사 건수는 파일 선별을 돕지만 개별 시나리오 수행을 증명하지는 않습니다. 로컬에서 `index.html` 응답만 한 번 확인하려면 `python <SKILL>/scripts/checks.py --get PORT`를 실행합니다. 0은 빈 포트를 고릅니다. 이미 사용 중인 포트는 기존 서버에 접속하지 않고 실패합니다. `--get 0 app.js style.css`처럼 공개 파일을 덧붙이면 같은 포트에서 각 응답과 파일의 바이트가 일치하는지 검사합니다. 실패해도 포트를 닫습니다. 브라우저 검사용 `--preview`는 지정한 파일만 로컬 임시 포트에서 제공하고, 실패해도 검사 종료 시 닫습니다. 모든 결과를 모은 뒤 수정하고, 입력과 환경이 같은 검사만 재사용하며 통합 결과를 다시 확인합니다.

문서 작성 전에 `nexus delegate record --review-only --session ID --context-file LOG`로 모델 호출 없이 누락과 실패를 확인합니다. 다음 문서를 만들어도 확인되지 않은 항목은 남습니다. [검토 도구](docs/DEVELOPMENT.md#선택형-검증-도구)로 지정한 입력을 비교하고, 바뀌지 않은 파일에서 읽은 줄을 생략할 수 있습니다. `delivery.py . --files FILE ...`로 임시 경로를 먼저 검사하고 최종 산출물을 다시 확인합니다.

완료 요약은 캡처 폴더를 묶어 표시합니다. `changed_files_from`은 같은 결과를 공유한 원래 요청을 가리킵니다. [저장된 근거](docs/ARCHITECTURE.md#인계-결과-읽기)에는 경로가 최대 200개 남습니다. 현재 변경은 Git에서 확인하고 작업 시작 상태와 대조하세요.

| 검증 예시 | 바꿔 볼 조건 | 확인할 결과 |
| --- | --- | --- |
| 화면 배치 | `checkBreakpoints`에 조작 대상과 `{fit:true}`를 전달해 배치가 바뀌는 너비와 앞뒤 1px에서 긴 값과 확대된 글자를 확인합니다. | 숫자 잘림, 클릭 대상과 실제 화면 너비를 벗어난 요소를 찾습니다. 의도한 가로 스크롤은 `viewport:false`로 제외합니다. 페이지에서만 넘치면 `index:null`로 구분합니다. 글자 경계와 `review: 'overlay'`는 화면으로도 확인합니다. `review: 'edge'`가 보이면 입력란 양쪽이나 두 조작 요소가 겹친 곳을 눌러 보세요. 중앙이 정상이어도 가장자리에서는 글자나 옆 버튼이 클릭을 가로챌 수 있습니다. |
| 상호작용 | `checkKeys`로 Tab·방향키와 `[['Enter', 'Escape', 'Enter']]` 같은 빠른 재진입을 검사합니다. | 스크롤 전에 초점·조작 결과와 검토 항목을 봅니다. 목록을 다시 그리면 `checkReturn`으로 같은 항목이나 대체 대상으로 초점이 돌아왔는지 확인합니다. |
| 두 탭 | Playwright의 격리된 두 탭에서 최종 저장 버튼에 `checkRace([a,b], {read,target,settle,reload})`를 사용합니다. `settle`에서 양쪽 응답을 확인합니다. | 새로고침 전후의 저장값을 비교합니다. 클릭 간격은 이벤트가 전달된 시차만 보여 줍니다. 확인창을 연 뒤 다른 탭에서 대상을 변경한 경우도 `checkStale`로 따로 검증합니다. |
| 동시 저장 | 두 탭에서 `checkWrites(read,[saveA,saveB],expected,reload)`로 동시 저장을 확인합니다. 저장 순서를 바꾸고 잠금이 없는 환경과 응답 유실 뒤 재시도도 확인합니다. Web Locks가 있으면 `queueWrites(tab, lock, [dispatch], leave)`로 화면을 전환합니다. 로컬 임시 탭에서 `leave`에 `{reload:writer}`를 넘기면 저장 중 새로고침 경고를 검사합니다. | 두 변경 모두 반영되거나 충돌이 명시돼야 합니다. `checkUpdates`로 목록·알림·확인창을 비교하고 새로고침 뒤 ID·건수·값을 확인합니다. 중복 ID도 확인합니다. |
| 복구 | `failReadAfterWrite`에 `1`을 주면 저장 직후 한 번, `{first:2}`는 연속 두 번, `'all'`은 계속 읽기에 실패합니다. | 화면 갱신 후 안내, 재시도 전 다른 탭의 변경 보존, 읽기 실패 시 내보내기를 확인합니다. |
| 화면 대조 | `checkWrites`나 `checkRetry`에 `matchesView(state, phase)`를 전달합니다. 한 탭에서 재시도할 때는 두 번째 인수가 `null`이고 화면 대조가 필수입니다. `checkRetry`에서 콜백 인수 세 개를 `(state, phase, committed)`로 선언하면 처음 저장한 상태와 다른 탭에서 바꾼 상태를 비교할 수 있습니다. 안내 문구가 변경 주체와 결과를 정확히 설명하는지도 확인합니다. | 화면 갱신과 새로고침 후의 상태를 대조합니다. 재시도 전 안내까지 보려면 콜백 뒤에 `{pending:true}`를, 다른 탭이 먼저 변경하는 경우에는 `{queue:[tab, lock], expected:afterPeer}`를 전달합니다. |
| 이력 | `checkRecords`에 행별 고유 키와 독립 계산 함수를 줍니다. | 중복 ID, 자원 충돌, 과거 계산값을 확인합니다. `checkIsolation`은 정상 항목을 배열로 받거나 화면·저장소·새로고침 후의 `{visible,stored,reloaded}`를 각각 대조합니다. |
| 정적 미리보기 | 선택한 파일 내용을 `withPreview`에 전달 | 로컬 전용 임시 포트에서 첫 페이지를 대조하고 테스트가 끝나면 포트를 닫습니다. |

</details>

<details>
<summary>문서 경로 · 파일 선별, 미리보기와 저장</summary>

**어떤 파일 본문이 Neon에 전달되나요?**

구현을 검증하고 세션이 유휴 상태가 되면 `delegate record --context-only`로 한 번 요청합니다. `--context-file`을 반복해 최종 검사 원본 로그, 요약과 기존 대상 문서를 첨부합니다. 명령, 종료 코드, 건수와 한계를 적습니다. 계산 결과를 다룰 때는 일반 조건과 경계 조건에서 검증한 입력값과 결과를 함께 전달합니다. 요약에는 테스트 본문을 싣지 않습니다. 근거가 더 필요하면 `--context-range src/app.js:20-35`로 해당 행을, 넓은 범위는 `--from-git-diff --diff-summary`로 첨부합니다. Codex가 구현과 초안을 검토합니다.

- `--diff-path`로 범위를 좁히고 `--diff-exclude`로 제외합니다. `--diff-summary`를 함께 쓰면 넓은 패턴에서도 자동 선별하며 정확히 지정한 파일은 본문을 유지합니다. 필터가 없거나 Nexus 캡처 폴더만 제외하면 자동 선별합니다. 캡처 폴더 제외와 전체 범위 `**`를 함께 써도 같습니다. 그 밖의 필터를 `--diff-summary` 없이 쓰면 수동 선택입니다.
- 구현 변경과 실행 근거가 있으면 요약에서 일반적인 CSS·테스트 본문을 생략합니다. 세부 내용을 요청하거나 정확한 경로를 지정하면 해당 본문을 유지합니다. CSS만 변경된 경우도 유지합니다. 요약 모드는 첨부한 로그나 8자리 또는 32자리 16진수 실행 ID로 식별한 프로젝트 루트의 캡처 폴더에서 미추적 파일을 제외합니다. [자료 선별 규칙](skill/references/commands.md#evidence-options)
- 검증한 요약 하나와 부족한 근거만 보냅니다. 수동으로 고른 큰 변경 내역이나 여러 파일이 담긴 일반 Git `.diff`·`.patch` 첨부에도 파일별 위치 안내가 붙을 수 있습니다. 첨부 본문은 그대로 보존합니다. 자동 선별이 필요하면 패치 첨부 대신 `--from-git-diff --diff-summary`를 사용합니다. `sections`는 변경과 새 파일의 처음·끝 행을, `split_before`는 큰 구간에서 이어 읽을 시작 행을 표시합니다. 위치가 모호하면 `ranges`를 사용합니다. `covered_by`는 로그 전체가 담긴 첨부를, `mentions`는 참조만 표시합니다. 원본과 해시는 보존합니다. 읽기가 끊기면 다음 줄부터 이어 읽습니다.

**제안이 문서로 반영되는 과정**

파일 제안에는 `--structured`를 씁니다. 작은 변경은 해당 구간만 교체하고, 새 파일이나 전체를 보내는 편이 더 짧은 전면 수정에는 본문을 씁니다. 관련 없는 내용은 그대로 둡니다. 같은 작업 폴더의 쓰기가 끝나면 최신 근거를 첨부합니다. 수집 중 다른 Nexus 쓰기가 시작되거나 끝나면 파일을 확인하고 근거를 다시 수집하세요. 결과가 불확실한 작업은 먼저 정리합니다.

`record_warning`과 예시·명령을 확인하세요. `nexus apply-record --turn <TURN>`으로 미리 보면 프로젝트 파일을 건드리지 않고 제안의 해시(`proposal_sha256`)를 기록합니다. 검토한 뒤에만 `--apply`를 붙이세요. 새 작업에서는 수신 당시의 응답과 대조하므로 응답 파일을 보존하세요. 첨부한 대상 파일의 원본 해시는 자동으로 확인합니다. 최종 내용이 비거나 공백뿐인 문서가 하나라도 있으면 전체 제안을 거부합니다. 일부만 반영됐다면 `details.applied_files`를 확인하세요. 거절된 결과는 적용하지 않습니다.

`delivery_warning`은 변경한 파일에 고정된 캡처 ID가 있으면 위치를 알려 줍니다. [delivery.py](skill/scripts/delivery.py)는 명령을 실행하지 않고 문서 링크와 스크립트 경로, Nexus 캡처 ID를 확인합니다. ZIP은 내부 파일을, 폴더는 지정한 문서와 문서 속 실행 스크립트를 검사합니다. 다른 전달 파일은 폴더에서 `--files 파일 ...`로 추가합니다. [사용 예와 범위](docs/DEVELOPMENT.md#선택형-검증-도구)

</details>

<details>
<summary>추가 요청·전달 시간·모델 검사</summary>

줄바꿈을 유지하려면 `--message-file`로 원본 파일을 보냅니다. 채팅 원문은 PowerShell 7에서 UTF-8로 `--message-file -`에 전달합니다. 호스트 제어 지시는 분리합니다.

합류 요청의 `delivery_ms`는 제출부터 전송까지(`submit_to_send`)와 전송부터 처리 시작까지(`send_to_start`)를 나눕니다. 시작을 관측하지 못하면 `null`입니다. 접수만으로 완료를 판단하지 않습니다. `accounting_turn_id`가 같으면 공유 결과입니다.

출력 수집 시 압축 JSON을, 터미널에서는 들여쓴 JSON을 반환합니다. `delegate`에 `--brief`를 쓰면 정상 성공 시 빈 항목과 중복 경로를 생략합니다. 대신 `--include-response`를 쓰면 최대 4,000자의 미리보기가 붙습니다. 전체 근거는 파일로 보존합니다.

코딩·최종 답변·`Agent`·`WebFetch`에는 Opus를 적용합니다. `WebSearch` 보조 모델만 Claude Code가 선택합니다. Nexus가 검색 ID·완료 기록·사용량을 대조하며, 허용 조건에 맞지 않으면 `FAIL_MODEL`로 중단합니다. 자동 하향은 없습니다.

일반 문서와 `--structured` 제안을 오갈 때는 읽기 권한을 유지하고 출력 형식을 다시 안내합니다. 구조화한 근거 사본에서 프로젝트 내부 출처는 상대 경로로 표시합니다. 실제로 읽는 사본의 위치와 해시는 유지합니다.

</details>

## 동시 실행

같은 Nexus 상태 폴더의 기본 한도는 **Claude 1개, Neon 2개**입니다. 각 공급자의 하위 에이전트 한도는 별도입니다. 터미널을 하나 더 열어도 같은 작업 폴더에 두 번째 Nexus 작성자를 실행할 수 없습니다.

Claude 한 자리로도 A가 Codex 검토로 넘어가면 대기 중인 B의 구현을 시작할 수 있습니다. Neon 두 자리에서는 별개 요청 두 건을 동시에 처리할 수 있습니다. 문서 초안 한 건은 한 자리에서 처리합니다.

<details>
<summary>Neon · 조사와 문서 초안을 두 자리에서 병행하는 경우</summary>

Codex의 검토와 Neon의 독립 조사를 병행할 수 있습니다. 입력이 이미 확정된 대형 문서도 검토와 병행할 수 있습니다. 해당 세션에 진행 중인 작업이 없을 때 근거를 고정합니다.

같은 세션에서는 독립 문서 초안을 먼저 시작하고 별도 읽기 전용 대화에서 조사를 진행합니다. 초안과 무관한 읽기 전용 작업만 병행하고, 수정하거나 근거를 추가하기 전에 결과를 모두 확인합니다. 수치는 최종 로그에서 확인하고 기존 문서는 편집 기준으로 씁니다.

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
| `PASS_WITH_DENIALS` | 종료 코드 1입니다. `evidence_path`에서 `next`가 가리킨 항목과 `denials_from`을 확인하고 영향 범위를 검증합니다. |
| `review_hint` | 취소 후 같은 항목 재선택, 저장 중 화면 이동, 저장 직후 읽기 실패, 초점과 완료 화면까지의 글자 확대 등 관련 위험을 확인합니다. [감지 범위와 한계](docs/TROUBLESHOOTING.md#검토-신호) |
| `review_gaps` | `failed`를 먼저 처리합니다. `missing`은 개별 검사 근거가 부족하다는 뜻입니다. 초안을 반영하기 전에 [실제 검사 조건](docs/DEVELOPMENT.md#선택형-검증-도구)과 동작을 대조합니다. |
| `verification_warning` | 전체 로그에서 출력이 중간에 잘렸는지, 마지막 명령의 성공이 앞선 실패를 가렸는지 확인합니다. [셸 예시](docs/TROUBLESHOOTING.md#셸-종료-코드) |
| `record_warning` | 문서 초안에서 로컬 경로, 임시 캡처 경로와 세션 식별자를 확인합니다. |
| `OUTCOME_UNKNOWN` 또는 `FAIL_MODEL` | 부분 변경을 보존하고 [결과가 불명확한 요청마다 직접 확인](skill/references/recovery.md)합니다. 자동 재전송은 하지 않습니다. |
| `FAIL_QUOTA` | 부분 변경을 확인하고 미확정 요청을 각각 정산합니다. 한도로 일시정지하면 자료 수집과 공급자 사전 검사 전에 새 요청을 막습니다. 한도와 권한을 확인한 뒤 [직접 재개](skill/references/recovery.md)합니다. |

작업 폴더 검사는 외부 편집기를 잠그거나 OS 샌드박스를 제공하지 않습니다. 캐시 적중과 구독량 절감은 보장되지 않습니다. [설치와 사용](LICENSE.md)은 허용되며 재배포에는 사전 허락이 필요합니다.

## 검증과 비교 결과

<details>
<summary>개발 검사와 성능 측정 범위</summary>

```cmd
python -m pip install -r requirements-dev.txt
python -B -m compileall -q autodispatch scripts skill/scripts tests run.py
python -B run.py skill validate
python -B scripts\sync_readme.py --check
python -B scripts\check_repository.py
python -B scripts\run_tests.py
```

선택형 검사 도구는 Node.js 18 이상에서 `node --test tests/test_probes.cjs`로 점검합니다. [개발 가이드](docs/DEVELOPMENT.md#선택형-검증-도구) · [검사 사례](tests/test_probes.cjs)

Nexus 단독 STAGEPASS 실행이 끝나면 `python scripts/stagepass_report.py 실행폴더`로 사후 채점 결과와 고정된 검사 목록을 대조합니다. [입력과 종료 코드](docs/DEVELOPMENT.md#stagepass-사후-채점-확인) · [읽기 전용 보고 도구](scripts/stagepass_report.py)

테스트는 오프라인으로 진행합니다. `preflight`는 모델 호출 없이 메타데이터만 확인합니다. 이전 Windows 실사용 점검에서 검색·페이지 읽기·추가 구현·병렬 조사를 확인했습니다. Claude 라이브 A/B/C 전체 벤치마크는 미실행 상태입니다.

**성능 비교.** 같은 과제를 끝까지 수행한 뒤 품질, 경과 시간, 모델별 사용량을 함께 비교합니다. 보고서의 비교 합계는 캐시 읽기를 제외합니다. 요청문 크기만으로 시간이나 비용을 예측할 수 없습니다. [측정 방법](docs/DEVELOPMENT.md#성능-비교)

**과거 비교 자료** · 12월 9일 보고서는 PR #4의 감사 모드를 다룹니다. 이후 보고서는 각 날짜에 측정한 버전의 기록입니다.

[설계서 v2](inputs/design-v2.md) · [감사 모드](docs/COMPARISON_2026-12-09.md) · [이전 흐름](docs/COMPARISON_FINAL_FLOW_2026-12-10.md) · [추가 요청](docs/COMPARISON_CODEX_ADDITIONS_2026-12-10.md) · [15개 실험](docs/BENCHMARK_REVIEW_2026-12-10.md) · [동결 벤치마크](benchmarks/inventory-reservation/README.md)

[요구사항](docs/REQUIREMENTS.md) · [에이전트 지침](AGENTS.md) · [README 규칙](docs/README_RULES.md) · [템플릿](docs/README_TEMPLATE.md)

</details>

[아키텍처](docs/ARCHITECTURE.md) · [개발](docs/DEVELOPMENT.md) · [문제 해결](docs/TROUBLESHOOTING.md) · [성능 검토](docs/PERFORMANCE_REVIEW.md) · [기여 방법](CONTRIBUTING.md) · [변경 이력](CHANGELOG.md)
