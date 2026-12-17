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

- `ranges.py --once .nexus-captures-ID FILE:START-END`는 기존 프로젝트 내 캡처 폴더에 지문과 출력한 줄의 위치만 보관합니다. 기존 캡처 폴더 바로 아래에 `/review` 같은 그룹 하나를 지정해 읽은 범위를 분리할 수 있습니다. 1 MiB 이하의 파일은 처음 표시하는 구간에 마지막 줄 번호를 함께 넣습니다. 내용이 달라지거나 1 MiB를 넘으면 다시 표시합니다. 전체를 다시 볼 때는 옵션을 빼세요.
- `checks.py --inputs app.py test.py -- python test.py`로 명시한 입력과 종료 상태를 기록합니다. 같은 인자 앞에 `--compare DIR`를 붙이면 명령을 실행하지 않고 일치 여부를 알려 줍니다. 파일·명령·실행 파일 정보·선택된 환경·로그와 성공 종료를 대조합니다. 누락된 의존성, 외부 상태와 실제 검사 조건은 별도로 판단합니다. 비교만으로 검증을 통과시키지 않습니다.
- `delegate record --session ID --review-only --context-file LOG`는 문서 작성 전에 로컬에서 검증 누락을 확인합니다. 이전 실패는 관련 결과가 없는 초안에서도 남습니다. 서로 충돌하는 결과는 실패가 우선합니다. 예를 들어 `FAIL [nexus:sync] simultaneous`은 `PASS [nexus:sync] sequential`로 해소되지 않습니다. 테스트 이름의 지문만 작업 상태에 보관합니다. 한 범주의 실패가 64개를 넘으면 해당 이름 묶음을 다시 검사합니다. 로그 위치는 `observed`의 파일과 줄 번호에서 확인합니다.
- 코드 작업 결과의 `delivery_warning`은 해시를 구하는 동안 이미 읽은 일반 텍스트 파일에서 실행별 고정 경로를 찾습니다. 1 MiB 이하, 단순한 상대 경로, 최대 세 파일의 첫 위치만 알립니다. 고정값을 제거할 때는 실행별 출력 경로와 파일을 사용하는 명령을 함께 확인합니다.
- `delivery.py . --files FILE ...`는 초안 요청 전에 지정한 파일의 흔적을 확인합니다. 문서와 ZIP 검사는 마지막에 별도로 수행합니다.

`ranges.py`, `checks.py`, `delivery.py`는 `--help` 또는 `-h`만 넘기면 파일 검사나 명령 실행 없이 사용법을 표시합니다. 여러 범위를 읽다가 끝 행이 맞지 않으면 첫 오류와 함께 작은 파일의 행 수도 대조합니다. 추가로 읽는 양은 총 256 KiB 이내이고 오류는 최대 8개까지 표시합니다. 이때 코드 일부를 반환하지 않습니다. 끝 행을 모르면 `파일:시작행-`을 사용하세요.

Node.js 18 이상에서 [도구](../skill/scripts/probes.cjs)의 [오프라인 테스트](../tests/test_probes.cjs)를 실행할 수 있습니다. 실제 화면 검사는 프로젝트에 맞는 페이지와 예상 동작을 별도로 준비합니다.

```cmd
node --test tests/test_probes.cjs
python skill/scripts/ranges.py --locate "checkKeys|checkRetry" skill/scripts/probes.cjs
python skill/scripts/ranges.py --topic code,wait,receipts
python skill/scripts/ranges.py --topic probes,context
```

- `checked(name, fn)`에는 격리된 함수 배열도 넘길 수 있습니다. 각 함수는 새 사본을 사용하며 단언을 마친 뒤 `true`를 반환합니다. 실패해도 다른 사례를 한 번씩 실행하고 성공과 실패를 따로 기록한 뒤 오류를 전달합니다. 같은 데이터의 변경·삭제·되돌리기는 경로별로 확인하세요.
- `checkKeys`에 `[['Enter', 'Escape', 'Enter']]`를 넘기면 중간 확인 없이 누른 뒤 화면 갱신을 기다립니다. 호출자가 제공한 함수에서 새 창의 버튼과 실제 동작을 대조합니다. 초점이 가려졌는지는 스크롤하기 전에 확인합니다.
- `checkReturn(page, dismiss, expected)`은 닫기와 화면 갱신 후 초점을 확인합니다. `expected`에는 원래 항목의 ID로 찾는 로케이터를 넘기고, 항목을 지웠다면 제목 등 대체 대상을 지정합니다. 비동기 닫기는 `dismiss`에서 기다립니다. `needsReview`가 있으면 실제 화면을 확인합니다.
- `checkBreakpoints(page, widths, expand)`는 각 너비와 앞뒤 1px를 중복 없이 검사한 뒤 원래 크기로 복원합니다. `expand(width)`에서 키보드나 마우스로 내용을 펼치고 배치가 안정되면 텍스트 로케이터를 반환합니다. 버튼 중앙이 다른 조작 대상을 가리키면 `intercepted`, 화면 밖에서 중앙이 다른 버튼과 겹치면 `overlap`을 반환합니다. 실제 클릭은 수행하지 않습니다. 화면 밖 위험은 스크롤한 뒤 다시 확인하세요. 의도한 겹침에서 글자만 보려면 `{checkTargets: false}`를 씁니다.
- `widths`를 `"auto"`로 주면 읽을 수 있는 스타일시트의 px·em·rem 단위 화면 너비를 찾습니다. 소수 경계는 양쪽 정수로 잡습니다. 범위가 2~8192px를 벗어나거나 경계가 12개를 넘을 때, 시트를 읽을 수 없거나 너비를 찾지 못할 때는 직접 좁혀서 지정합니다. 컨테이너·동적 조건은 직접 준비하세요. `{fit: true, after}`로 상태 전후를 봅니다. `review: "overlay"`는 버튼 글자와 절대 위치 가상 요소의 상자가 겹쳤다는 표시입니다. 실제로 가려졌는지 화면을 대조합니다.
- `checkBreakpoints`의 `{fit:true, after}`로 같은 너비에서 동작 전후를 비교합니다. `after(width)`는 동작을 완료하고 결과 화면의 로케이터를 반환합니다. 완료 화면에서 발견한 문제에는 `phase`가 `after`로 기록됩니다.
- `extraWidths`에 뷰포트 너비 배열을 전달하면 전환점과 인접 너비를 검사한 후 나머지 너비를 각 한 번씩 검사합니다. 예를 들어 `{fit:true, extraWidths:[360, 768]}`을 쓸 수 있습니다. 추가한 너비에는 인접 너비를 자동으로 붙이지 않습니다.
- `{fit:true}`에서 두 버튼의 중심이 각각 정상이어도 겹친 영역의 중앙이 한쪽 버튼으로 연결되면 `review: 'edge'`를 표시합니다. 가로와 세로가 모두 2px를 넘고 작은 버튼 면적의 1/8 이상인 겹침만 살핍니다. 첫 번째 쌍의 `index`, `peer`와 해당 쌍의 총수 `count`를 기록합니다. 의도한 배치도 있을 수 있으므로 임시 환경에서 실제 선택 결과를 확인하세요.
- `checkCommit(page, key, {act, read, target, reload, view})`는 격리한 탭에서 해당 키의 쓰기가 성공한 직후 첫 읽기만 실패시킵니다. `target`은 독립적으로 계산한 저장 기대값입니다. 쓰기 거부를 검사하려면 `target`을 빼고 `fail: "write"`를 넣습니다. 이때 기준은 변경 전 값입니다. 두 시나리오는 새 상태에서 따로 준비합니다. `act`는 한 번만 실행하고 안내가 확정될 때까지 기다립니다. `view(expected, phase)`는 `settled`와 `reload`에서 사용자 안내와 데이터를 확인한 뒤 일치할 때만 `true`를 반환합니다.
- `checkRace([a,b], {read,target,settle,reload,maxGap:0})`는 Playwright의 서로 다른 두 페이지에서 **마지막** 제출 버튼에 초점을 맞추고 Enter를 함께 보냅니다. 격리된 테스트에서만 사용합니다. `read()`는 저장값을, `target`은 초기값과 다른 독립적인 기대값을 나타냅니다. `settle()`은 두 결과를 모두 확인한 경우에만 `true`를 반환해야 합니다. `reload()`는 새로고침 뒤 관측한 값을 반환합니다. 명시적 충돌을 허용한다면 기대하는 저장 결과와 충돌 안내를 모두 대조합니다.
  - 클릭 이벤트 시차가 `maxGap`밀리초를 넘거나 신뢰할 수 있는 클릭이 빠지면 동시 실행을 확인할 수 없습니다. 같은 밀리초에 클릭해도 내부 트랜잭션의 중첩은 보장되지 않습니다. 페이지 이동으로 관찰이 끊어지는 경우 `checkWrites`나 앱에 맞는 검증을 사용합니다. 결과가 불확실할 때 자동으로 재전송하지 않습니다.
- `checkStale(read, {begin, peer, confirm, target}, reload, matchesView)`로 확정 직전에 다른 탭이 대상을 바꾸는 상황을 검사합니다. 충돌 시 보존할 값 `target`을 먼저 정합니다. `begin`으로 확정을 보류하고 `peer`로 다른 탭에서 저장한 뒤 `confirm`에서 확정을 시도하거나 이미 차단됐는지 확인합니다. `matchesView(target, phase)`에서는 `settled`와 `reload`의 안내와 표시를 각각 대조합니다. 정상적인 병합을 허용하는 작업은 `checkWrites`로 기대 결과를 직접 지정합니다. 여러 번 바뀌면 `target` 없이 `peer: [[edit, state], [restore, next]]`로 중간 상태까지 대조합니다. 삭제된 키는 `null`처럼 명시적으로 표현합니다. 같은 요청 ID를 다른 내용에 썼을 때는 `checkWrites`에서 저장값과 반환 결과를 모두 확인합니다.
- Web Locks가 있는 로컬 테스트에서 `queueWrites(tab, lock, [dispatch], leave)`로 저장 도중의 이동을 재현합니다. `tab`은 같은 출처의 별도 유휴 탭입니다. `dispatch`는 저장을 시작하고 결과를 기다리지 않습니다. 쓰기가 대기열에 들어가면 `leave`에서 작업 화면을 닫거나 이동합니다. 잠금을 풀고 대기열이 비면 현재 화면과 새로고침 뒤 데이터를 대조합니다. 기존의 `queueWrites(tab, lock, [a, b])`도 그대로 쓸 수 있습니다.
- 저장을 기다리는 동안의 새로고침 경고는 로컬 임시 페이지에서만 `leave` 대신 `{reload:writer}`를 넣어 검사합니다. 같은 브라우저 컨텍스트와 출처를 쓰는 별도 탭 `writer`에서 버튼을 눌러 저장을 시작합니다. 이 검사는 실제로 새로고침을 시도합니다. 별도의 대화상자 처리기가 없어야 하며, `beforeunload` 경고에서 이탈을 취소한 뒤 쓰기가 대기 중인지 확인합니다. 잠금 해제 후 저장된 값과 화면을 따로 확인합니다. 브라우저가 경고를 제한한 경우에는 원인을 분리해 기록합니다.
- `textIssues`의 `fit:true`는 클릭이 통과하는 고정 상태 알림이 조작 대상의 글자와 겹쳐도 `review: 'overlay'`를 표시합니다. 위치를 바탕으로 한 검토 신호입니다. 알림이 나타난 동안의 실제 가림은 화면에서 확인합니다.
- `checkUpdates(read, [[act, target], ...], view, reload)`로 다른 탭에서 정상 변경을 연이어 수행합니다. `read`는 저장값을 새로 읽고 `target`은 작업 전 독립적으로 정합니다. 매 변경 직후와 마지막 새로고침 뒤 `view(target, index, phase)`에서 안내·화면이 일치할 때만 `true`를 반환합니다.
- 여러 항목을 한 시점에 대조하려면 `[act, target, {list, notice, dialog}]`처럼 기대값 객체를 더하고 `view`에서 관측한 객체를 반환합니다. 관련 없는 항목도 함께 확인할 수 있습니다. 마지막 동작만 네 번째 값에 새로고침 뒤의 기대값을 지정할 수 있습니다. 생략하면 직전 기대값을 그대로 씁니다.
- `checkRetry`의 두 번째 인수가 `null`이면 한 탭에서 재시도합니다. 이때 마지막 인수 `matchesView(state, phase)`는 필수입니다. `settled`와 `reload`에서 저장 결과와 화면을 대조합니다. 다른 탭이 개입하는 경우는 별도로 검사합니다.
- `checkRecords`에는 각 행이 차지하는 키 목록과 독립적인 검증 함수를 넘깁니다. 검증 함수 `valid(row, index, previous)`는 첫 행에서 `previous`로 `undefined`를 받습니다. 중복 점유, 잘못된 과거 계산값, 시간 역전, 끊긴 이력, 허용되지 않는 무변경 입력을 도메인 기준에 맞춰 검사합니다.
- `checkHistory(steps, current, validState, {initial, start, end, distinct, keyOf})`는 `{from, to, at}`의 연결과 최종 상태를 대조합니다. 초기 상태와 시작·종료 시각은 알 때만 지정합니다. 시각은 유한한 숫자이며 같은 시각을 허용합니다. 값이 바뀌어야 하는 전환은 `distinct: true`로 동일 상태를 거부합니다. 검증 함수는 전달받은 사본에서 각 상태의 계산값과 제약을 독립적으로 확인한 뒤 참일 때만 `true`를 반환합니다. 작업별 식별자가 고유해야 하면 `keyOf: step => step.operationId`를 지정합니다. 문자열 또는 안전한 정수를 반환해야 합니다. 여러 이력이 공유하는 항목 ID와 구분하세요. 실제 앱의 거부·격리도 따로 확인합니다.
- `checkIsolation(damaged, peers, roundTrip)`은 손상된 항목을 포함한 사본으로 읽기·수정을 시험합니다. 콜백에서 복구한 정상 항목을 반환하면 기준값과 순서까지 대조합니다. 화면·저장·재시작 결과는 `{visible, stored, reloaded}`로 나눌 수 있습니다. 원문 보존도 필요하면 네 번째 인수에 `{retained: expected}`를 지정하고 반환값에 실제 `retained`를 넣습니다. 접두어나 길이가 일치해도 전체 값이 다르면 실패합니다.
- `withTestPage(context, run)`은 처리하지 않은 페이지 예외에 즉시 실패하고 검사 탭만 닫습니다. 세 번째 인수 `{actionTimeout: 3000}`은 그 탭의 기본 동작 대기를 밀리초 단위로 지정합니다. 생략하면 기존 설정을 따릅니다. `checkBreakpoints`는 일반 문장의 줄바꿈을 허용하면서 짧은 숫자나 숫자가 든 식별자가 두 줄이 되는 현상을 찾습니다. 항상 한 줄이어야 하는 식별자는 `{allowWrap: false}`로 검사합니다.
- `--near 4 "term|other" 파일`은 일치하는 각 줄의 앞뒤 4줄을 합쳐 보여줍니다. 반경은 0~40입니다. `[remaining]`이 있으면 파일 변경 여부를 확인한 뒤 남은 범위만 읽습니다.
- `--locate`는 대소문자를 구분하는 문자열과 행 번호를 찾고 본문은 출력하지 않습니다. 전체 길이가 확실하지 않으면 `파일:시작행-` 형식을 사용합니다. 파일 끝을 넘는 명시적 범위는 실패합니다. 설치된 `references/commands.md`는 그 파일의 절대 경로와 양 끝을 지정한 단일 범위도 지원합니다. 보통 `--topic record` 또는 `--topic filters`만 읽으면 됩니다.

독립 검사와 범위 조회를 병행하려면 프로젝트 루트에서 아래 형식을 사용할 수 있습니다.

```text
python <SKILL>/scripts/ranges.py --outline src/editor.js src/store.js
python <SKILL>/scripts/checks.py node --test tests/model.js ::: node tests/browser.mjs
python <SKILL>/scripts/checks.py --preview index.html app.js style.css -- node tests/a.js "{url}" ::: node tests/b.js "{url}"
```

- `--outline`은 알려진 선언·테스트 패턴을 파일별로 최대 96곳까지 표시합니다. `lines`는 실제 줄 수이며 `omitted`는 생략된 일치 건수입니다. 전체 구문 분석이 필요한 경우에는 해당 언어의 도구를 사용합니다.
- `checks.py`에는 직접 검토한 독립 실행 파일과 인자만 지정합니다. 입력 대기, 셸 문법, 배치 파일, 같은 포트나 출력 파일을 공유하는 검사에는 사용하지 않습니다. 각 검사에 필요한 제한 시간은 해당 도구에서 설정합니다. 새 `.nexus-captures-*/`의 번호별 원본 로그와 `results.json`을 확인합니다. `evidence.log`에는 번호별 로그 이름, 실행기 종류, 바이트 수와 실제 종료 코드만 남깁니다. 알 수 없는 실행기 이름은 `native`로 표시합니다. 검증 요약에 필요한 명령, 단언 수와 결과는 원본과 대조하세요. 실행 기록만으로 개별 위험 검사가 통과되지는 않습니다. 실패 시 앞 64 KiB에서 찾은 첫 진단과 끝부분을 합쳐 최대 480바이트의 원본을 미리 보여 줍니다. 하나라도 실패하면 묶음도 실패합니다. 중단되면 생략된 검사를 통과로 처리하지 않습니다.
- 정적 사이트는 `--preview`와 `--` 사이에 비어 있지 않은 `index.html`과 필요한 공개 정적 파일을 프로젝트 상대 경로로 지정합니다. 지정한 파일은 시작할 때 읽으며 실행 중의 변경은 반영하지 않습니다. 실행기는 독립 인자 `"{url}"`을 공유 임시 주소로 바꿉니다. 브라우저 상태와 출력 폴더는 분리합니다. 자체 서버나 고정 포트가 필요한 검사는 별도로 실행합니다. 종료 시 실행기가 연 연결과 포트만 닫습니다.
- `checkBreakpoints(page, widths, expand, {fit:true})`의 `expand`에서 글자를 키우고 짧은 버튼의 외곽 요소를 반환합니다. `review` 표시가 있는 경계 이탈은 실제 화면에서 확인합니다. `queueWrites(tab, lock, [edit, confirm])`에는 같은 출처의 별도 탭과 작업 시작만 하는 함수를 넘깁니다. 순서를 뒤집어 다시 검사하고 확정 대상과 버전, 피드백을 검증합니다. 저장 직후 연속 두 번의 읽기 실패는 `failReadAfterWrite(page, key, {first:2}, act)`로 재현합니다.

최종 산출물에서는 [경로 검사](../skill/scripts/delivery.py)를 사용할 수 있습니다.

Python 예시의 `-I`, `-B`, `-u`를 구분해 스크립트 경로를 확인합니다. 스크립트 인수, `-m`으로 지정한 모듈과 `-c`로 전달한 코드는 검사 대상에서 제외합니다.

```text
python skill/scripts/delivery.py release.zip README.md docs/CHECKS.md
```

ZIP은 일반 파일을 추출 없이 확인합니다. 폴더는 지정한 문서와 문서의 명령에서 참조한 스크립트를 검사합니다. 폴더에서만 `--files src/app.js tests/manual.cjs`와 같이 전달할 파일을 더 지정할 수 있습니다. 인라인 링크·이미지는 문서 기준이고 명령의 스크립트 경로는 최상위 폴더 기준입니다. 외부 URL, 문서 안 제목, 변수, 복잡한 셸 문법과 실행 성공 여부는 따로 검증합니다.

실행용 `.nexus-captures-` 뒤에 8자리 또는 32자리 16진수가 붙은 흔적은 `capture`로 표시합니다. 임의 해시나 예시 이름은 대상이 아닙니다. `doc`은 문서 순서, `file`은 ZIP 항목 순서 또는 폴더에서 처음 등장한 스크립트와 추가 파일 순서로 1부터 시작합니다. `line`이 0이면 파일명에서 발견한 경우입니다. `checked`는 링크와 명령 경로 수입니다. 문제는 20개까지 표시하고 나머지 개수는 `omitted`에 남깁니다. 문서당 2 MiB, 전체 32 MiB, ZIP 4,096항목까지 검사합니다. 종료 코드 0은 검사한 범위에서 발견 사항 없음, 1은 문제 발견, 2는 입력 오류나 한도 초과입니다.

자체 검사의 세부 방법은 프로젝트에 맞춰 고릅니다. [인계 결과](ARCHITECTURE.md#인계-결과-읽기)와 실제 명령 종료 코드를 함께 확인합니다.

### STAGEPASS 사후 채점 확인

단독 실행 폴더에 `metrics.json`이 먼저 저장되면 실제 채점이 끝나도 해당 파일에 대기 상태가 남을 수 있습니다. 채점 후 저장소에서 다음 명령으로 원본을 수정하지 않고 결과를 확인합니다.

```text
python scripts/stagepass_report.py <RUN_DIRECTORY>
```

이 도구는 종료된 Nexus 단독 실행의 지표, 고정된 검사 목록과 `evaluator/results.json` 또는 같은 형식의 `evaluator/nexus-grade.json`을 대조합니다. 입력 검증은 완료 당시 기록과 파일 시각에 의존합니다. 복사한 결과의 출처를 인증하거나 브라우저 검사를 다시 실행하지 않습니다.

- 종료 코드 0은 공통·추가 검사 전체 통과, 1은 실패·미확인·평가 오류·외부 요청, 2는 파일 누락·미종료·모순된 근거를 뜻합니다.
- `comparison_tokens`는 Codex 신규 입력과 출력, Claude 입력·캐시 쓰기·출력, Gemini 보고 합계를 더합니다. 추론 토큰과 캐시 읽기를 따로 더하지 않습니다. 필요한 수치가 빠지면 `null`을 표시합니다.

### 성능 비교

동일한 과제·권한·모델·검사 기준을 맞추고 최종 결과가 같은지 먼저 확인합니다. 구현과 추가 요청, Codex 검토, Neon 초안, 반영 시간을 구분합니다. 겹쳐 실행한 구간은 전체 경과 시간에 한 번만 계산합니다. `accounting_turn_id`가 같은 합류 요청의 사용량도 한 번만 집계합니다.

- [읽기 전용 보고 도구](../scripts/stagepass_report.py)와 [오프라인 검증 사례](../tests/test_stagepass_report.py)에서 계산 규칙을 확인합니다. 요청문 바이트 수와 실제 토큰, 정적 추정과 실측을 구분합니다.
- 파일 경로, 토큰 수, 응답 시간은 작업 환경에 따라 달라집니다. 공개 결과에는 작업 폴더나 세션 식별자를 포함하지 않습니다.
- 현재 자료는 [스킬 작성 안내](https://learn.chatgpt.com/docs/build-skills)와 [Codex App Server](https://learn.chatgpt.com/docs/app-server)를 참고합니다. [초기 설계](../inputs/design-v2.md)와 [기존 성능 기록](PERFORMANCE_REVIEW.md)은 작성 당시의 버전과 조건을 보존합니다.

## 4. 확장 절차

검토 결과를 첨부할 때는 실제로 확인한 항목만 적습니다. 예를 들어 검사를 두 번 통과했다면 `nexus-check scale 2 passed`를 로그에 한 줄로 기록할 수 있습니다. 뒤에 짧은 괄호 설명을 하나 붙이거나 다음 줄에 설명합니다. 예시·추정·누락은 실측 통과 건수로 쓰지 않습니다. 지원 항목은 `reopen`, `sync`, `focus`, `scale`, `history`입니다. `.log`, `.txt`, `.tap`, `.out` 파일에서 같은 항목의 성공과 실패가 섞이면 실패가 우선합니다. 결과는 예시나 코드 블록 밖에 한 줄씩 씁니다. 누락만으로 검사를 실패로 판정하지 않습니다.

자체 검사에서 실제 판정한 항목만 `PASS [nexus:focus] return after success` 또는 `FAIL [nexus:focus] return after success`처럼 출력할 수도 있습니다. TAP에서는 `ok 1 - [nexus:sync] peer edit` 형식을 사용합니다. 개별 실패가 있으면 같은 항목의 성공보다 우선합니다. 건너뛴 검사와 설명용 예시는 근거가 되지 않습니다. 일반 실행 로그는 자료 선별에 쓰이지만, 합계만으로 위험별 검증을 대신하지 않습니다. `missing` 항목은 실제 단언과 대조한 뒤 부족한 조합만 다시 확인하세요.

```js
// 화면이 안정된 뒤 선택한 숫자 레이블을 검사합니다.
await checked('scale', async () => {
  const issues = await labels.evaluateAll(textIssues)
  return issues.length === 0
})
```

`checked`는 콜백이 명시적으로 `true`를 반환할 때만 성공 한 건을 기록합니다. 이 표시는 사용자가 첨부한 검증 기록입니다. Codex는 실제 명령, 종료 코드, 판정 근거를 직접 대조합니다.

### 기본 위임과 감사 모드의 구분

- 처음 제작 요청은 원문 그대로 Claude에 전달합니다. Claude가 프로젝트 확인·설계·구현과 자신의 기본 검증을 같은 코드 작업에서 수행하고 발견한 오류를 수정한 뒤 인계합니다. Codex의 사전 설계 지시서나 별도 지시 보관·검증 준비 단계는 없습니다. Claude 작업 중에는 완료를 기다리며 추가·정정·취소 요청을 처리하고 작업 중인 부분 코드를 읽거나 수정하지 않습니다.
- Neon 기록은 Codex 검증이 끝난 후 필요한 경우 한 번 요청합니다. 대규모 독립 문서만 Claude 인계 뒤 Codex 검토와 병행할 수 있습니다. 공유 디렉터리 밖의 사본을 먼저 완성하고 수집될 때까지 보존합니다. 실행 핸들은 사본 수집 완료 신호가 아니며 활성 기록 턴에 새 근거를 첨부하지 않습니다. 미완료 검증은 대기로 표시하고 최종 결과가 초안에 영향을 줄 때만 같은 Neon 세션에서 정정합니다. 매 Claude 턴 초안이나 변경 없는 재호출은 하지 않습니다.
- 기본 `nexus delegate code|record|research`와 `nexus apply-record`는 [thin.py](../autodispatch/thin.py), [record_context.py](../autodispatch/record_context.py), [record_apply.py](../autodispatch/record_apply.py)에서 기존 컨트롤러·어댑터·`PersistentWorker`를 재사용합니다. `delegate research`는 읽기 전용 `gemini-research` 세션(`max_busy_per_provider.agy = 2`)으로 코드·기록과 병렬 실행되며, `delegate record --structured`는 `agy --json-schema`로 `record_proposal.schema.json` 출력을 강제합니다. 현재 Git 작업 폴더의 미커밋 변경과 역할별 세션을 보존합니다.
- 기본 코드 위임에는 `claude.delegate_tools`(기본 `Read`, `Write`, `Edit`, `Glob`, `Grep`, `Bash`, `PowerShell`, `Skill`, `Agent`, `WebSearch`, `WebFetch`)와 선택적 `claude.delegate_mcp_servers`(기본 `{}`)를 사용하고, Claude 서브에이전트는 `CLAUDE_CODE_SUBAGENT_MODEL`로 동일 승인 모델에 고정합니다. 기존 감사 모드는 `claude.tools`와 셸 없는 정책을 유지합니다. 일반 명령 실행 도구이므로 테스트 전용 OS 샌드박스로 설명하지 않습니다. `restricted`·`acceptEdits`·엄격한 MCP 구성과 역할·작성 범위 규칙은 유지합니다.
- 원문을 담은 `<REQUEST_FILE>`로 첫 `code --project <PATH> --message-file <REQUEST_FILE>`를 실행합니다. 제공된 참조와 이미 알려진 제약은 따로 전달하고, 일반 권한·모델·인증·작업 폴더·단일 작성자 조건을 유지합니다. 초기 분석·설계용 Codex 단계나 Neon 호출을 두지 않습니다. 독립적인 자료 조사는 별도 `delegate research`로 구현과 병행할 수 있습니다. 문서는 검증 결과가 확정된 뒤 코드 세션 핸들로 요청합니다.
- Claude는 설계·초기 UI/코드/테스트와 이후 새 기능을 같은 대화에서 구현합니다. 활성 작업 중 추가 요청은 `delegate code --session <HANDLE> --message-file <ADDITION_FILE>`로 같은 워커 입력 대기열에 바로 전달합니다. 도구 호출 뒤 같은 공급자 턴에서 읽거나 현재 응답이 먼저 끝나면 다음 턴에서 이어 처리하며, 각 명령은 해당 입력의 결과까지 기다립니다. 큐 접수·입력 ACK와 처리 완료를 구분하고 모든 접수 요청의 결과 확인 전 Codex 리뷰를 시작하지 않습니다. Codex 리뷰·테스트 중 새 동작 요청이 오면 검토를 중단하고 충돌하는 자체 편집·검사를 안전하게 멈춘 뒤 같은 Claude에 즉시 전달합니다. 이미 고친 코드와 사용자 변경을 보존하고 반환 뒤 변경·영향 범위를 검토합니다. Codex는 기존 합의 동작의 오류만 수정하며 새 기능을 구현하지 않습니다. 상태 질문은 작업을 중단하지 않습니다. 취소·전면 변경과 불확실 결과 정산을 유지하고 자동 재전송하지 않습니다.
- Claude와 Codex는 각자의 기본 검증 방식과 해당 프로젝트 지침을 사용합니다. Claude든 Codex든 오류를 고친 담당자가 필요한 테스트도 함께 보완합니다. Nexus 전용 검증 절차·체크리스트·고정 개수·필수 사용 경로·예제 실행을 두지 않습니다. 안정된 코드에서 검사를 병행할 수 있으나 자원 충돌과 단일 작성자 조건을 지키며 변경 전 결과를 변경 후 결과로 쓰지 않습니다.
- 대기·진행 확인은 명령 안에서 처리하고, 중간 진행은 stderr와 로그에, 미리보기 없는 간결한 최종 JSON과 `result_text_path`·`evidence_path`는 stdout에 반환합니다. `--include-response`만 최대 4,000자 미리보기와 길이·잘림 정보를 포함합니다. 작업마다 반복 `wait/status/result` 호출이나 호스트의 중간 반환이 전혀 없다는 전제를 두지 않습니다.
- `record --context-only`는 요청마다 최신 검증 로그와 기존 대상 문서를 `--context-file`로 받습니다. 코드 근거가 빠졌다면 `--context-range src/app.js:20-35`처럼 확인한 행만 첨부합니다. 범위가 넓으면 `--from-git-diff --diff-summary`를 사용합니다. 첫 기록 이후 읽기 모드를 유지하고 [자료 선별 규칙](../skill/references/commands.md#evidence-options)을 확인합니다.
- `nexus apply-record --turn <TURN>`으로 먼저 미리 봅니다. Codex가 확인한 제안에만 `--apply`를 붙입니다. 저장된 응답과 원본 해시·경로 정책·유일 매칭을 검사하며, 일부 문서만 저장된 경우 `details.applied_files`와 현재 파일을 대조합니다.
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
