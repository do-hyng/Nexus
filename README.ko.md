# Nexus

[English](README.md) · **한국어**

**터미널 하나에서 Codex가 개발을 지휘합니다.** Claude Code는 구현과 자체 검증을, Antigravity(Gemini Neon)는 조사와 문서 작성을 맡습니다.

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

Claude가 구현하고 테스트하는 동안 Neon은 독립적인 질문을 병렬로 조사할 수 있습니다. 설계에 필요한 조사 결과는 Codex가 구현 전에 확보합니다. 점선은 조건에 따라 선택하는 경로입니다.

![Codex가 요청을 분류하면 Claude는 구현하고 Neon은 병렬로 조사합니다. Codex가 결과를 확인하고 결함을 수정하며 요청한 문서를 검토합니다.](docs/nexus-flow.ko.svg)

[흐름도 크게 보기](docs/nexus-flow.ko.svg) · [함수 호출 경로](docs/ARCHITECTURE.md#delegate-code) · [인계 결과 읽기](docs/ARCHITECTURE.md#인계-결과-읽기)

문서만 요청하면 Codex가 바로 `delegate record`를 호출합니다. 문서 초안이 필요할 때만 Neon에 전달할 근거를 선별합니다. 배포는 요청이 있을 때만 진행합니다.

### 실행 구조와 소스 위치

| 단계 | 소스 | 처리 내용 |
| --- | --- | --- |
| 1 · 분류 | [스킬](skill/SKILL.md) · [CLI](autodispatch/cli.py) | Codex가 리뷰를 직접 맡습니다. 구현·조사·기록은 각각 `delegate code`, `research`, `record`로 보냅니다. |
| 2 · 세션 | [thin.py](autodispatch/thin.py) · [preflight.py](autodispatch/preflight.py) | `delegate`가 공급자를 확인하고 세션을 열거나 이어 갑니다. `submit`이 쓰기 충돌을 확인합니다. |
| 3 · 배정 | [controller.py](autodispatch/controller.py) · [store.py](autodispatch/store.py) · [gitops.py](autodispatch/gitops.py) | `cmd_turn`이 동시 실행 한도를 확인합니다. 새 구현 작업을 보내기 전에 작업 폴더의 상태를 기록합니다. |
| 4 · 실행 | [worker.py](autodispatch/worker.py) · [procutil.py](autodispatch/procutil.py) · [usage.py](autodispatch/usage.py) · [Claude](autodispatch/adapters/claude.py) · [Neon](autodispatch/adapters/agy.py) | 워커가 요청을 보냅니다. Nexus가 실제 모델, 권한과 실행 결과를 확인합니다. |
| 5 · 검증 | [구현 지침](autodispatch/prompts.py) · [인계](autodispatch/thin.py) | `result_view`가 변경 목록과 관련 검토 안내를 반환합니다. Codex가 실제 동작을 확인하고 결함을 수정한 뒤 영향 범위를 다시 검사합니다. |
| 6 · 기록 | [record_context.py](autodispatch/record_context.py) · [record_apply.py](autodispatch/record_apply.py) | `build_git_diff_source`가 근거를 선별합니다. `apply_record`가 검토한 제안을 검사한 뒤 저장합니다. |

<details>
<summary>구현 경로 · 대기열, 인계와 회귀 검증</summary>

공급자 한도가 차면 대기합니다. 같은 작업 폴더의 쓰기 충돌은 차단합니다. 추가 요청은 `--session`으로 보내고 인계 전에 각 요청의 결과를 확인합니다. 결과가 불명확하면 자동으로 다시 보내지 않고 [복구 절차](skill/references/recovery.md)를 따릅니다.

Claude는 파일별 편집과 짧은 검사를 분리합니다. 명령이 실패하면 저장된 부분을 확인하고 기존 스크립트를 재사용할 수 있습니다. Codex는 독립적으로 검토합니다. 두 역할 모두 프로젝트에 맞춰 검사를 고릅니다.

[범위 읽기](skill/scripts/ranges.py)는 겹치는 구간을 합칩니다. `--locate "단어|다른 단어" 파일`은 본문 없이 일치 행과 전체 줄 수를 표시합니다. 끝까지 읽으려면 `파일:시작행-`을 씁니다. 설치본의 `--topic launcher`는 실행기 경로만, `--topic launcher,code,wait`는 코딩·대기 안내까지 보여줍니다. [Node.js 검사 도구](skill/scripts/probes.cjs)는 선택 사항입니다.

완료 요약은 캡처 폴더를 묶어 표시합니다. `changed_files_from`은 같은 결과를 공유한 원래 요청을 가리킵니다. [저장된 근거](docs/ARCHITECTURE.md#인계-결과-읽기)에는 경로가 최대 200개 남습니다. 현재 변경은 Git에서 확인하고 작업 시작 상태와 대조하세요.

| 검증 예시 | 바꿔 볼 조건 | 확인할 결과 |
| --- | --- | --- |
| 화면 배치 | `checkBreakpoints`로 배치가 바뀌는 너비와 앞뒤 1px에서 내용을 펼칩니다. 화면 높이와 글자 크기, 내용 길이도 바꿉니다. | `textIssues`로 글자, `widthIssues`로 요소 경계를 확인합니다. 의도한 스크롤 영역은 제외합니다. |
| 상호작용 | `checkKeys`로 Tab·방향키와 `[['Enter', 'Escape', 'Enter']]` 같은 빠른 재진입을 검사합니다. | 스크롤 전에 초점·조작 결과와 검토 항목을 봅니다. 목록을 다시 그리면 `checkReturn`으로 같은 항목이나 대체 대상으로 초점이 돌아왔는지 확인합니다. |
| 동시 저장 | 두 탭에서 동시에 제출합니다. 성공 후 수정·삭제와 중복 ID도 확인합니다. | 둘 다 반영되거나 명시적 충돌이 있어야 합니다. `checkUpdates`로 변경 직후의 안내와 새로고침 후 식별자·개수·계산값을 검증합니다. |
| 복구 | `failReadAfterWrite`에 `1`을 주면 저장 직후 한 번, `'all'`을 주면 저장 후 계속 읽기에 실패합니다. | 화면 갱신 후 안내, 재시도 전 다른 탭의 변경 보존, 읽기 실패 시 내보내기를 확인합니다. |
| 화면 대조 | `checkWrites`와 `checkRetry`의 마지막 인수에 `matchesView(state, phase)`를 전달할 수 있습니다. | 화면 갱신(`settled`)과 새로고침(`reload`) 후 일치할 때만 `true`를 반환합니다. 한 탭에서 재시도하면 두 번째 인수는 `null`이고 화면 대조가 필수입니다. |
| 이력 | `checkRecords`에 행별 고유 키와 독립 계산 함수를 줍니다. | 중복 ID, 여러 기록이 동시에 차지한 같은 자원, 과거 계산값을 검사합니다. |
| 정적 미리보기 | 선택한 파일 내용을 `withPreview`에 전달 | 로컬 전용 임시 포트에서 첫 페이지를 대조하고 테스트가 끝나면 포트를 닫습니다. |

</details>

<details>
<summary>문서 경로 · 파일 선별, 미리보기와 저장</summary>

**어떤 파일 본문이 Neon에 전달되나요?**

구현 검증 후 `delegate record`에 `--context-only --from-git-diff --diff-summary`를 사용합니다. 진행 중인 작업이 끝나면 `--context-file`로 UTF-8 결과 로그를 첨부합니다. 이 필터는 기록용 자료를 선별합니다. Claude와 Codex는 작업에 필요한 파일을 직접 확인할 수 있습니다.

- `--diff-path`로 범위를 좁히고 `--diff-exclude`로 제외합니다. `--diff-summary`를 함께 쓰면 넓은 패턴에서도 자동 선별하며 정확히 지정한 파일은 본문을 유지합니다. 경로 필터가 없으면 자동 선별이 기본입니다.
- 구현 변경과 결과 로그가 있으면 보조 CSS·테스트 본문을 생략할 수 있습니다. 실패 로그도 근거로 인정합니다. 검증 담당자나 실행 명령만으로는 소스를 요청하지 않습니다. CSS만 바뀌었다면 본문을 유지합니다. [자료 선별 규칙](skill/references/commands.md#evidence-options)
- 확인한 요약 하나와 부족한 근거만 보냅니다. `covered_by`는 해당 로그 전체를 포함한 더 큰 첨부의 번호입니다. `mentions`는 이름만 언급한 로그를 가리킵니다. 원본과 해시는 보존합니다. 읽기가 끊기면 다음 줄부터 이어 읽습니다.

**제안이 문서로 반영되는 과정**

파일 제안에는 `--structured`를 쓰고 `--context-only` 요청마다 최신 근거를 첨부합니다. `record_warning`과 예시·명령을 확인하세요. `nexus apply-record --turn <TURN>`으로 미리 본 뒤 승인한 경우에만 `--apply`를 붙입니다. 일부만 반영됐다면 `details.applied_files`를 확인하세요. 거절되거나 빈 결과는 적용하지 않습니다.

최종 폴더나 ZIP에 [delivery.py](skill/scripts/delivery.py)를 사용하면 마크다운의 로컬 링크와 명령에 적힌 스크립트 경로를 확인합니다. 명령은 실행하지 않습니다. [사용 예와 범위](docs/DEVELOPMENT.md#선택형-검증-도구)

</details>

<details>
<summary>추가 요청·전달 시간·모델 검사</summary>

줄바꿈을 유지하려면 `--message-file`로 원본 파일을 보냅니다. 채팅 원문은 PowerShell 7에서 UTF-8로 `--message-file -`에 전달합니다. 호스트 제어 지시는 분리합니다.

합류 요청의 `delivery_ms`는 제출부터 전송까지(`submit_to_send`)와 전송부터 처리 시작까지(`send_to_start`)를 나눕니다. 시작을 관측하지 못하면 `null`입니다. 접수만으로 완료를 판단하지 않습니다. `accounting_turn_id`가 같으면 공유 결과입니다.

`delegate`와 `apply-record`는 출력 수집 시 압축된 JSON을, 터미널에서는 들여쓴 JSON을 반환합니다. `delegate`의 `--include-response`는 최대 4,000자의 미리보기를 추가합니다.

코딩·최종 답변·`Agent`·`WebFetch`에는 Opus를 적용합니다. `WebSearch` 보조 모델만 Claude Code가 선택합니다. Nexus가 검색 ID·완료 기록·사용량을 대조하며, 허용 조건에 맞지 않으면 `FAIL_MODEL`로 중단합니다. 자동 하향은 없습니다.

독립적인 대형 문서는 검토와 병행해 초안을 만들고 최종 결과와 대조합니다. 같은 세션에서 일반 문서와 `--structured` 제안을 전환하면 읽기 권한을 유지한 채 출력 형식만 다시 안내합니다.

</details>

## 동시 실행

같은 Nexus 상태 폴더의 기본 한도는 **Claude 1개, Neon 2개**입니다. 각 공급자의 하위 에이전트 한도는 별도입니다. 터미널을 하나 더 열어도 같은 작업 폴더에 두 번째 Nexus 작성자를 실행할 수 없습니다.

기본값에서는 Claude가 프로젝트 A를 Codex에 인계하면 Codex가 A를 검토하는 동안 Claude가 B를 시작합니다. 구현에 꼭 필요한 조사 결과는 코딩 전에 확보합니다.

<details>
<summary>Neon · 조사와 문서 초안을 두 자리에서 병행하는 경우</summary>

Claude가 작업을 인계한 뒤의 예시입니다. Codex가 검토하는 동안 Neon은 독립적인 질문을 조사하고 검증과 독립적인 대규모 문서의 초안을 작성할 수 있습니다. 근거 사본은 해당 세션에 진행 중인 작업이 없을 때 준비합니다.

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
| `PASS_WITH_DENIALS` | 종료 코드 1입니다. `evidence_path`에서 `next`가 가리킨 항목과 `denials_from`을 확인하고 영향 범위를 검증합니다. |
| `review_hint` | 확인창을 빠르게 다시 열거나 다른 탭에서 수정한 뒤 안내와 초점을 확인합니다. 미확인 범위도 남깁니다. [감지 범위와 한계](docs/TROUBLESHOOTING.md#검토-신호) |
| `verification_warning` | PowerShell 출력이 일찍 끊겼는지 전체 로그와 종료 코드를 확인하세요. |
| `record_warning` | 문서 초안에서 로컬 경로, 임시 캡처 경로와 세션 식별자를 확인합니다. |
| `OUTCOME_UNKNOWN` 또는 `FAIL_MODEL` | 부분 변경을 보존하고 근거를 확인하세요. 결과가 불명확하면 [수동 복구](skill/references/recovery.md)합니다. 자동 재전송은 하지 않습니다. |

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

테스트는 오프라인으로 진행합니다. `preflight`는 모델 호출 없이 메타데이터만 확인합니다. 이전 Windows 실사용 점검에서 검색·페이지 읽기·추가 구현·병렬 조사를 확인했습니다. Claude 라이브 A/B/C 전체 벤치마크는 미실행 상태입니다.

**측정 범위** · 전달 내용을 줄이면 같은 자료를 반복해 읽는 일을 줄일 수 있습니다. 전체 시간과 구독 사용량은 같은 과제를 여러 번 완주한 뒤 비교하세요.

**과거 비교 자료** · 12월 9일 보고서는 PR #4의 감사 모드를 다룹니다. 이후 보고서는 각 날짜에 측정한 버전의 기록입니다.

[설계서 v2](inputs/design-v2.md) · [감사 모드](docs/COMPARISON_2026-12-09.md) · [이전 흐름](docs/COMPARISON_FINAL_FLOW_2026-12-10.md) · [추가 요청](docs/COMPARISON_CODEX_ADDITIONS_2026-12-10.md) · [15개 실험](docs/BENCHMARK_REVIEW_2026-12-10.md) · [동결 벤치마크](benchmarks/inventory-reservation/README.md)

[요구사항](docs/REQUIREMENTS.md) · [에이전트 지침](AGENTS.md) · [README 규칙](docs/README_RULES.md) · [템플릿](docs/README_TEMPLATE.md)

</details>

[아키텍처](docs/ARCHITECTURE.md) · [개발](docs/DEVELOPMENT.md) · [문제 해결](docs/TROUBLESHOOTING.md) · [성능 검토](docs/PERFORMANCE_REVIEW.md) · [기여 방법](CONTRIBUTING.md) · [변경 이력](CHANGELOG.md)
