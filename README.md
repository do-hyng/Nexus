# Nexus (`$nexus`)

> **한 터미널에서 Codex가 작업을 조율하고, Claude가 코드를 구현하며, Gemini Neon이 조사와 문서 작성을 맡습니다.**

Windows용 Codex 스킬입니다. 프로젝트 폴더에서 Codex를 열고 요청 앞에 `$nexus`를 붙이면 시작합니다. 일반 대화에서는 자동으로 실행되지 않습니다.

[설치](#첫-설치) · [첫 요청](#첫-요청과-사용-확인) · [구현 흐름](#구현-요청과-병렬-조사-흐름) · [검색 모델](#claude-모델-고정과-websearch-검증) · [병렬 실행](#동시-실행-한도와-단일-작성자) · [이용 허락](LICENSE.md)

**본인 계정으로 사용합니다.** 배포본에는 개발자의 로그인 정보, API 키, 구독 이용량이 들어 있지 않습니다. 누구나 자신의 환경에 설치해 사용할 수 있고, 재배포에는 권리자의 사전 허락이 필요합니다.

---

## 설치와 업데이트

### 사전 준비

- **운영체제와 셸** Windows, 기본 Windows PowerShell 5.1 또는 PowerShell 7(`pwsh`)
- **기본 도구** Git, `PATH`에 등록된 Python 3.10+(런타임은 Python 표준 라이브러리만 사용)
- **공급자 CLI와 계정** 각자 직접 설치하고 본인 계정으로 구독 로그인한 Codex, Claude Code(`claude`), Antigravity CLI(`agy`). 별도 유료 API 키는 필요하지 않습니다.

### 첫 설치

쓰기 가능한 새 폴더에서 Windows CMD를 열고 아래 명령을 순서대로 실행합니다. PowerShell 7을 쓰려면 `powershell`을 `pwsh`로 바꾸면 됩니다. 한글·공백·느낌표가 있는 경로를 지원합니다. Windows 실행기는 콘솔이 분리된 환경에서도 설치 폴더와 상태 폴더 경로를 Python에 전달합니다. 별도 지정한 Python 자체가 한글 경로에 있고 콘솔과 PATH가 모두 없는 경우에는 `NEXUS_PYTHON` 환경 변수에 해당 실행 파일의 전체 경로를 지정하세요.

```cmd
git clone https://github.com/do-hyng/Nexus.git
cd Nexus
set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -DryRun -LauncherDir "%NX%"
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\setup.ps1 -Apply -LauncherDir "%NX%"
"%NX%\nexus.cmd" skill validate
"%NX%\nexus.cmd" preflight --provider all
```

- `-LauncherDir "%NX%"`는 기본 런처 경로를 재정의해 특정 드라이브나 전역 `PATH` 변경 없이 설치합니다.
- `setup.ps1`은 도구와 설치 경로를 검사합니다. 표준 위치의 `agy`를 찾으면 전역 `PATH`를 바꾸지 않고 연결합니다. CLI 표 동기화와 설치 파일의 백업·복원도 처리합니다. 개발용 `pytest`가 필요할 때만 `-InstallDevDeps`를 추가합니다.
- `preflight --provider all`은 실행 파일, 버전, 구독 인증, 고정 모델 노출 여부를 메타데이터 수준에서 확인하며 실제 모델 호출은 수행하지 않습니다.
- 새 CMD 창을 열면 `set "NX=%LOCALAPPDATA%\Programs\Nexus\bin"`을 다시 지정합니다. 다른 런처 경로로 설치했다면 업데이트와 제거에도 같은 `-LauncherDir`을 사용합니다.

<details>
<summary>업데이트 또는 제거 방법</summary>

수정하지 않은 `Nexus` 복제 폴더에서 같은 런처 경로(`NX`)로 업데이트하거나 제거합니다.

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

</details>

---

## 첫 요청과 사용 확인

1. 설치와 점검이 끝나면 본인의 Git 프로젝트 폴더에서 **새 Codex 세션**을 엽니다.
2. 설치·점검 명령은 Windows CMD에서 실행하고, 실제 작업 요청은 **Codex 대화창**에 `$nexus`를 명시해 입력합니다.

```text
$nexus 현재 프로젝트에 날짜 포맷 유틸리티와 단위 테스트를 추가하고 검증해 줘.
```

설치된 공급자 스킬을 함께 지정할 수도 있습니다(예 `$nexus Claude의 frontend-design 스킬로 ...`).

### 간단한 성공 확인

- **설치 직후** CMD에서 `"%NX%\nexus.cmd" skill validate`와 `"%NX%\nexus.cmd" preflight --provider all`이 모두 통과하는지 확인합니다.
- **첫 실행 후** Codex가 요청 유형에 맞춰 필요한 워커를 실행하고, 구현 요청이라면 변경 내용·실행한 검증 결과와 함께 완료 요약을 반환하면 정상 동작입니다.
- **상태 진단** 필요하면 CMD에서 `"%NX%\nexus.cmd" status`나 `"%NX%\nexus.cmd" doctor`로 실행 상태와 로컬 상태를 확인합니다.

<details>
<summary>Codex가 내부에서 호출하는 위임 명령</summary>

아래는 명령 구조입니다. 꺾쇠 안의 값은 실제 경로 또는 실행 ID로 바꿔야 합니다.

```text
"%NX%\nexus.cmd" delegate code --project <REPO_PATH> --message-file <REQUEST_FILE>
"%NX%\nexus.cmd" delegate code --session <SESSION> --message-file <ADDITION_FILE>
"%NX%\nexus.cmd" delegate research --session <SESSION> --message-file <RESEARCH_FILE> [--context-only --from-git-diff]
"%NX%\nexus.cmd" delegate record --session <SESSION> --context-only --from-git-diff --structured --message-file <MSG_FILE> --context-file <TEST_LOG_UTF8> [--context-file <TARGET_DOC>]
"%NX%\nexus.cmd" apply-record --turn <RECORD_TURN_ID> --apply
```

</details>

---

## 내부 동작

Codex가 요청에 필요한 단계만 백그라운드 워커로 실행합니다. Claude와 Neon은 각자 허용된 범위에서 자체 하위 에이전트를 사용할 수 있습니다.

| 주체 | 모델 / 추론 강도 | 담당 업무 |
| --- | --- | --- |
| ![Codex](docs/roles/codex.svg) | 사용자 설정 | **메인 오케스트레이터**<br>요청 조율, 독립 검증과 수정, 문서 검토와 적용, 완료 판단과 요청 시 Git 처리 |
| ![Claude](docs/roles/claude.svg) | `claude-opus-5-5`<br>`high` | **Claude Code · 구현과 자체 검증**<br>분석과 설계, UI·코드·테스트 작성, 추가 요청 반영과 오류 수정 |
| ![Antigravity](docs/roles/antigravity.svg) | `gemini-4-neon-xhigh`<br>`xhigh` | **Gemini Neon · 조사와 문서 작성**<br>웹·파일 병렬 조사, 확정된 변경과 검증 기록을 바탕으로 문서 초안 1회 작성 |

Claude와 Neon은 표의 모델과 추론 강도로 실행합니다. Neon은 읽기 전용으로 조사하며 파일 편집과 명령 실행은 할 수 없습니다.

| 요청 유형 | 처리 경로 |
| --- | --- |
| 기능 구현 / 코드 변경 | `delegate code`(Claude) → Codex 독립 리뷰·검증·수정 → 필요 시 Neon 문서 1회 |
| 코드 리뷰 / 원인 분석 전용 | Codex 읽기 전용 직접 수행 (편집 요청 없으면 Claude 미호출) |
| 문서 / 기록 / PR 문구 전용 | `delegate record`(Neon) → Codex 검증 후 `apply-record` (Claude 생략) |
| 단순 질문 / 상태 확인 | Codex 직접 응답 |
| 광범위 다중 파일 / 외부 조사 | `delegate research`(Neon 읽기 전용 병렬 조사) |

### 구현 요청과 병렬 조사 흐름

Codex가 구현과 독립적인 조사를 나눠 보냅니다. 예를 들어 Claude가 화면을 구현하는 동안 Neon은 외부 API 문서를 조사할 수 있습니다. 조사 결과가 설계를 결정한다면 그 결과를 먼저 확인합니다.

```mermaid
flowchart TD
    M["추가 요청"] -.->|같은 대화| A
    C["Codex · 구현과 조사 분리"]
    C -->|요청 원문| A["Claude · 설계와 구현"]
    C -.->|독립 조사| N["Neon · 읽기 전용 조사"]
    A --> V["Claude · 자체 검증"]
    N -.-> S["Neon · 출처별 병렬 조사"]
    V -->|인계| R["Codex · 독립 검증과 수정"]
    S -.-> T["Neon · 근거와 요약 전달"]
    R --> E["Codex · 검증 근거 확정"]
    T -.-> E
    E -.->|문서 필요| D["Neon · 문서 초안 1회"]
    D -.-> P["Codex · 원본 대조와 적용"]
    E -->|문서 생략| F(["완료 · 요청 시 Git 반영"])
    P -.-> F
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    classDef neon fill:#8AB4F8,stroke:#416CAB,color:#081413
    class C,R,E,P codex
    class A,V claude
    class N,S,T,D neon
```

**점선은 선택 단계입니다.** Claude는 `Agent`로 구현을 나누고, Neon은 자체 하위 에이전트로 여러 출처를 조사할 수 있습니다. Codex는 `delegate research`를 별도 실행해 구현 또는 독립 검증과 겹쳐 진행하고, 필요한 결과를 대조한 뒤 문서에 쓸 근거를 확정합니다.

- Codex는 구현 요청 원문을 Claude에 전달합니다. 추가 요청은 다음 대기 전에 같은 Claude 대화로 보냅니다. 허용된 원본 파일이 있으면 그대로 사용합니다. 채팅 원문은 PowerShell 7에서 UTF-8로 `--message-file -`에 직접 전달할 수 있습니다. PowerShell 5.1의 기본 파이프에서는 UTF-8 파일을 사용하세요. Nexus는 입력한 본문의 들여쓰기와 줄바꿈을 유지합니다. 측정 지시와 단계 표시는 Codex에서 따로 처리합니다.
- 합류한 추가 요청에는 `delivery_ms`가 표시됩니다. `submit_to_send`는 Nexus 제출부터 전송 시점까지, `send_to_start`는 전송부터 같은 요청의 Claude CLI 시작 이벤트를 관측하기까지의 밀리초입니다. 시작 기록이 없으면 `null`입니다. 접수 확인만으로 처리 시작이나 코드 반영을 판단하지 않습니다.
- 같은 응답에 합류한 요청은 원래 요청에서 주기적으로 진행 상황을 알립니다. 각 요청의 상태와 완료 여부는 따로 확인하고, `accounting_turn_id`가 같은 검증 자료는 한 번만 읽습니다. 합류하지 않고 별도 차례에 실행된 요청은 각각 확인합니다.
- 각 역할은 변경 내용에 맞춰 검증 방법을 정합니다. Claude가 구현과 자체 검증을 마치면 Codex가 독립적으로 검토하고 결함을 수정합니다. 리뷰 중 새 기능 요청을 받으면 기존 수정은 보존하고 Claude에 추가 요청을 전달합니다. 오류를 고친 담당자가 필요한 테스트도 보완합니다. `git diff --check`가 검사하지 않는 미추적 파일도 확인합니다.
- Neon은 조사와 문서 작성을 맡습니다. Codex는 명령과 수치를 실행 기록과 대조하고, 사용 예시가 실제 형식과 필수 항목을 충족하는지 검토합니다.
- 기존 고정 SHA·worktree 절차와 네이티브 이미지는 [선택적 감사 모드](skill/references/audited.md)로 별도 보존합니다.

### Claude 모델 고정과 WebSearch 검증

Claude의 기본 모델은 `claude-opus-5-5`, 추론 설정은 `high`입니다. 코딩과 최종 답변, `Agent`(`Task`) 하위 작업, `WebFetch` 페이지 읽기에 Opus 모델 검사를 적용합니다. **검색용 보조 모델만 Claude Code가 선택합니다.**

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

Nexus는 Opus가 요청한 검색의 호출 ID와 완료 결과, 검색 횟수를 확인합니다. 다른 모델이 표시되면 해당 요청과 누적 사용량을 대조하고, Claude의 직접 제공 모델인지도 확인합니다. 앞선 요청에 남은 검색량을 다음 코딩 요청의 사용량으로 계산하지 않습니다.

실제 검색 1회의 영수증 예시입니다. `models`는 이번에 관측된 값으로, 향후 Claude Code가 다른 모델을 선택해도 같은 검사를 적용합니다.

```json
{"web_search":{"models":["claude-haiku-5-5"],"requests":1,"tool_calls":1}}
```

### 동시 실행 한도와 단일 작성자

서로 다른 프로젝트 A와 B를 두 터미널에서 시작하는 예입니다. 배포 기본값은 **Claude 1개, Neon 2개**입니다. [Claude 한도를 2개로 변경](#동시-실행-한도-변경과-복원)하면 두 프로젝트의 구현도 동시에 진행할 수 있습니다.

```mermaid
flowchart TD
    Q["두 터미널에서 구현 요청"]
    Q -->|같은 작업 폴더| W["기존 작성자 유지<br/>중복 쓰기 차단"]
    Q -->|서로 다른 작업 폴더| L{"Claude 동시 실행 한도"}
    L -->|기본값 1개| A["A 구현 · B 대기"]
    L -->|2개로 설정| B["A와 B 동시 구현"]
    A -->|A의 구현 인계| J["두 작업 동시 진행"]
    J --> V["A · Codex 독립 검증"]
    J --> D["B · Claude 자동 시작"]
    classDef codex fill:#1E9B7B,stroke:#105D4B,color:#081413
    classDef claude fill:#D97757,stroke:#93432C,color:#081413
    class V codex
    class A,B,D claude
```

| 상황 | Nexus의 동작 |
| --- | --- |
| 서로 다른 폴더의 구현 | Claude 한도가 차면 다음 요청은 `QUEUED`로 대기합니다. 자리가 나면 다시 요청할 필요 없이 시작합니다. |
| 구현과 독립적인 조사 | Claude가 구현하는 동안 Neon이 읽기 전용으로 조사할 수 있습니다. 예를 들어 A의 조사 1건과 B의 문서 작성 1건이 동시에 실행되면 Neon의 기본 한도 2개를 모두 사용합니다. |
| 같은 폴더에 두 터미널로 구현 요청 | Claude 한도를 높여도 같은 작업 폴더에는 작성자 한 명만 허용합니다. 작업 중 추가 요청은 기존 Claude 대화에 전달합니다. |

한도는 같은 Nexus 상태 폴더를 쓰는 세션에서 공급자별로 공유합니다. 공급자 내부의 하위 에이전트 수는 별도로 관리합니다. `waiting_for`에서 `2/2 busy` 같은 대기 이유를 확인할 수 있습니다. 일시 정지한 세션은 먼저 재개해야 합니다.

### Claude의 파일 저장과 검증

Claude는 긴 코드와 테스트를 `Write` 또는 `Edit`로 한 파일씩 저장하고 짧은 명령으로 실행합니다. 추가 요청이 오면 해당 부분을 우선 수정하되, 전체 구조를 바꿔야 한다면 파일을 다시 작성할 수 있습니다. 임시 스크립트가 필요하면 Nexus가 작업 폴더 안의 새 경로와 사용 가능한 셸에 맞는 확인 명령을 제안합니다.

오류를 고치는 동안에는 실패한 검사와 변경의 영향을 받는 검사부터 다시 실행합니다. 결과가 여전히 유효한 검사는 활용하고, 인계 전에 변경 사항이 함께 작동하는지 확인합니다. Codex의 독립 검증도 유지합니다. 화면을 수정할 때는 상태가 겹치거나 내용이 늘어나도 주요 조작이 가능한지 확인합니다. 예를 들어 경고 두 개가 함께 뜰 때도 가려진 버튼이 없는지 직접 눌러 볼 수 있습니다.

PowerShell에서 외부 검사 프로그램의 출력을 `Select-Object -First`로 일찍 끊으면 실패 종료 코드가 사라질 수 있습니다. 전체 근거가 필요하면 별도 로그에 저장하고 종료 코드를 보존한 뒤 요약합니다. 독립 셸에서 마지막 30줄만 보는 예시는 다음과 같습니다. 검사 프로그램이 시작되지 않으면 오류를 그대로 전달합니다.

```powershell
try { node --test 2>&1 | Select-Object -Last 30; exit $LASTEXITCODE } catch { throw }
```

Claude의 PowerShell 호출에서 조기 제한 패턴이 감지되면 `delegate code` 결과에 `verification_warning`이 표시됩니다. `-Skip`과 함께 쓴 `-First`나 `-f`도 확인합니다. 일반적인 폴더 조회, `git log`, `-Wait`는 경고 대상에서 제외합니다. 해당 명령이 검사였다면 실제 결과를 대조하세요. 경고는 실행을 차단하거나 자동으로 재시도하지 않습니다.

저장이 거부되거나 실패하면 해당 파일에 의존하는 검사만 건너뛰고 미검증 범위를 보고하도록 안내합니다. 제공된 Bash·PowerShell 명령은 파일이 없거나 비어 있거나 디렉터리이면 실행을 중단합니다. Claude의 개별 도구 호출을 가로채는 후크는 추가하지 않습니다.

임시 서버를 띄운 담당자는 계속 실행해 달라는 요청이 없으면 자신이 시작한 서버를 정리합니다. 셸이 닫혀도 서버 프로세스가 남을 수 있으므로 실제 종료를 확인한 뒤에만 기록합니다.

### Neon에 전달할 문서 근거 선택

일반적인 문서 요약은 별도 필터 없이 `delegate record --from-git-diff`를 사용합니다. 실행 로그는 `--context-file`로 첨부합니다.

- **선별 조건**  첨부한 `.txt`, `.log`, `.out`, `.tap` 파일에서 `exit 0`, `2 passed`, `1 failed` 같은 실행 결과를 감지하고, 구현 파일의 추가·삭제 본문을 확인하면 요청하지 않은 스타일·테스트 본문을 생략합니다. 변경 목록과 첨부 로그는 유지합니다. 실패도 실행 결과이며, 로그 감지만으로 통과를 판정하지 않습니다.
- **본문 보존**  스타일·테스트만 바뀌었거나 구현 변경에 본문이 없으면 스타일·테스트 본문을 보존합니다. 빈 파일 추가, 이름 변경, 권한 변경이 여기에 해당합니다. 기존 파일을 삭제해 Git diff에 삭제된 코드가 남아 있으면 그 코드도 근거로 사용합니다.
- **결과 요약과 역할 구분**  위 선별 조건을 충족하면 검증을 누가 맡았는지, 어떤 결과가 나왔는지 기록할 때 첨부 로그를 사용합니다. `Claude가 테스트 코드를 작성했다. 결과만 요약해줘.`나 `레이아웃을 점검했다.`처럼 작업자를 밝히거나 완료 사실을 적는 문장만으로 본문을 추가하지 않습니다.
- **제외 요청**  자동 선별에서 ‘테스트 코드와 CSS는 제외’처럼 명시한 항목이나 앱 사용 시나리오 설명만으로는 본문을 추가하지 않습니다. 정확한 파일 범위는 경로 필터로 지정하세요.
- **중복 자료**  같은 요청 안에서 UTF-8 내용이 동일한 첨부는 원본 경로와 해시를 각각 보존하고 사본 하나를 공유합니다. 새 문서를 통째로 첨부하면 자동 변경 내역에는 경로와 해시만 남깁니다. 기존 문서의 변경 전후 내용은 유지합니다.
- **검증 로그**  자동 요약에서는 새 로그 여러 줄이 첨부 로그 하나에 그대로 들어 있으면 원래 경로와 SHA-256, 첨부 순번을 남깁니다. 줄바꿈 형식과 마지막 줄바꿈 하나만 정규화합니다. 실패 내용도 첨부에 남습니다. 한 줄짜리 상태, 수치가 다른 로그, 일부만 겹치는 로그, 기존 파일의 변경 내역은 보존합니다. 특정 로그 본문이 필요하면 파일명을 명시합니다.
- **상세 설명**  `테스트 코드`, `검증 절차`, `항목별 검증 결과`, `테스트가 왜 실패했는지 설명` 또는 `CSS 레이아웃`처럼 필요한 내용을 명시하면 해당 본문을 포함합니다. 특정 테스트나 스타일 파일을 지목하면 그 파일을 보존합니다. 파일명에 들어 있는 `test`나 `css`만으로 같은 종류의 모든 본문을 요청한 것으로 보지 않습니다. 정확한 범위를 지정하려면 아래 필터를 사용하세요.

| 필요한 자료 | 지정 방법 |
| --- | --- |
| 허용된 변경 파일의 전체 본문 | `--diff-path "**"` |
| 특정 경로의 본문만 | `--diff-path "src/**" --diff-path "tests/**"` |
| 특정 경로를 제외한 본문 | `--diff-exclude "tests/**"` |
| 변경 목록과 통계만 | `--diff-stat-only` |

직접 지정한 `--diff-path`, `--diff-exclude`, `--diff-stat-only` 필터가 자동 선택보다 항상 우선합니다. 비밀 파일과 Git 내부 경로는 계속 제외하며, `delegate research`에는 문서용 자동 생략을 적용하지 않습니다.

### 변경 감지와 문서 반영

- **단일 작성자 & Git 인덱스 추적:** 시작 커밋 기준 변경된 인덱스만 경량 추적해 스테이징 변경을 `INDEX_CHANGED`로 감지합니다(자동 되돌림 없음).
- **`--from-git-diff` 스냅샷:** 리터럴 경로(`[id].ts`)와 파일↔폴더 전환 하위 제외, 긴 경로 배치 분할·통계 합산(`GIT_ARGS_TOO_LONG` 구분), 64 KiB 점진 바이너리 판별(1 MiB 초과 바이너리 제외, 초과 텍스트는 거부)을 지원합니다.
- **`apply-record` 검증 반영:** `policy.gemini_docs`·상위 경로/제안 충돌·`old_text` 유일 매칭·원본 SHA-256(잠금 재시도마다 재검증, 이름 변경 첨부 문서 `absent` 재생성 차단)을 검사하고, 신규 파일은 동기화 후 빈 대상일 때만 공개합니다. 오류 시 `RECORD_IO_ERROR`·`TARGET_MODIFIED`와 `details.applied_files`를 반환합니다.
- **경량 영수증 & 대기:** 기본 출력은 본문 없는 JSON 영수증(`--include-response` 선택)이며, 호스트 실행 핸들은 최대 60초 간격으로 대기합니다. 세부 옵션은 [기본 명령 참조](skill/references/commands.md)에 있습니다.

---

## 설정과 기본값

JSON 설정(`<state_root>\config.json`, [config.example.json](config.example.json))을 사용합니다(`nexus config show|set`).

### 동시 실행 한도 변경과 복원

서로 다른 프로젝트에서 동시에 코딩하려면 Windows CMD에서 실행합니다. 이 설정은 현재 사용자의 Nexus 설정에 저장됩니다.

```cmd
"%NX%\nexus.cmd" config set workers.max_busy_per_provider.claude 2
```

기본값으로 되돌릴 때만 아래 명령을 사용합니다. 한도는 양의 정수만 허용합니다. 한도를 낮추면 진행 중인 작업은 마무리하고 새 작업이 시작될 시점만 조정합니다.

```cmd
"%NX%\nexus.cmd" config set workers.max_busy_per_provider.claude 1
```

### 정책과 보호 규칙

- **고정 모델 정책(`FIXED_MODEL_POLICY`, 자동 폴백·하향 금지)** Claude `claude-opus-5-5`/`high`(네이티브 `WebSearch` 자동 선택 모델은 실제 사용 증거 대조 통과 시 허용), `agy` `xhigh`(`default` `gemini-4-neon-xhigh`, `hydrogen-test` 명시 지정 전용)
- **유료 API 환경변수 차단:** `preflight.api_env_policy: "block"` 및 자식 프로세스 환경에서 등록 API 키 제거
- Windows에서 Nexus가 실행하는 `agy` 사전 검사·사용량 조회·작업 프로세스에만 `AGY_CLI_DISABLE_AUTO_UPDATE=true`를 전달합니다. 업데이트 검사용 콘솔이 따로 열리는 현상을 줄이기 위한 설정입니다. 사용자가 직접 실행하는 `agy`와 Windows 전역 환경 변수는 그대로 유지합니다.
- **도구·MCP:** 기본 Claude 도구(`Read/Write/Edit/Glob/Grep/Bash/PowerShell/Skill/Agent(Task)/WebSearch/WebFetch`), 엄격 MCP(`claude.delegate_mcp_servers`, 기본 `{}`)
- **보호 파일 차단:** `.git/**`, `.env*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`, `credentials.json`, `secrets.json`, `.npmrc`, `.pypirc`, `.github/workflows/**`

---

## CLI 명령 목록

`autodispatch/cli.py`에서 자동 생성됩니다(`python scripts/sync_readme.py`로 갱신, `--check`로 CI 검증).

<!-- nexus:cli:start -->

전역 옵션: `nexus [--state-root STATE_ROOT] [--owner-pid OWNER_PID] [--version] <command> ...`

| 명령 | 설명 |
| --- | --- |
| `nexus delegate {code,record,research}` | delegate code to Claude or record/research to Neon; wait automatically |
| `nexus apply-record` | validate (and with --apply write) a reviewed Neon record proposal |
| `nexus bootstrap` | initialise the state root |
| `nexus config {show,set} [key] [value]` | show or set configuration |
| `nexus profile` | list model profiles |
| `nexus preflight` | verify providers (no model calls) |
| `nexus doctor` | check local state health |
| `nexus controller {start,stop,status,run}` | background controller lifecycle |
| `nexus activate` | activate Nexus for a project |
| `nexus deactivate` | deactivate a project (workers stop gracefully) |
| `nexus task {create,show,list}` | create/show/list tasks |
| `nexus claude {implement,continue,fix}` | submit a Claude code turn (implement\|continue before the first snapshot; fix --sha after `decide fix`) |
| `nexus gemini {organize,docs,research,image,export-docs}` | submit a Gemini prose/research/native-image turn (organize\|docs\|research\|image\|export-docs) |
| `nexus wait` | bounded wait (<=30s) for task events |
| `nexus result` | read a finished turn's result |
| `nexus status` | overall or per-task status |
| `nexus snapshot` | commit worktree changes as a fixed snapshot SHA |
| `nexus verify {prepare,run,record}` | fixed-snapshot verification |
| `nexus review {prepare,record}` | local Codex code review of an exact snapshot SHA (prepare\|record) |
| `nexus decide` | record an explicit Codex decision |
| `nexus integrate` | check (and with --apply fast-forward) the accepted snapshot |
| `nexus pause` | stop sending new turns |
| `nexus resume` | resume a task |
| `nexus cancel` | cancel task, stop owned processes, keep files |
| `nexus manual` | release automation for manual work |
| `nexus support {list,show,claim,fulfill,block,cancel,request}` | support request queue |
| `nexus capability {list,set}` | capability registry |
| `nexus usage` | usage and quota observations |
| `nexus recover` | inspect unknown-outcome turns |
| `nexus reconcile` | explicitly settle an OUTCOME_UNKNOWN turn |
| `nexus cache {get,put,prune}` | local analysis cache |
| `nexus logs` | log viewer (reads state only; starts no workers) |
| `nexus benchmark {run,recovery,support,show}` | A/B/C persistence benchmark (live only with --live) |
| `nexus skill {validate}` | validate the skill package |
| `nexus install` | install the skill and launcher (prints the plan unless --execute) |
| `nexus uninstall` | uninstall the skill and launcher (prints the plan unless --execute) |

<!-- nexus:cli:end -->

---

## 개발 및 검증

```cmd
python -m pip install -r requirements-dev.txt
python -B -m compileall -q autodispatch scripts tests run.py
python -B run.py skill validate
python -B scripts\sync_readme.py --check
python -B scripts\check_repository.py
python -B scripts\run_tests.py
```

- `run_tests.py`는 외부 공급자나 GitHub에 접속하지 않습니다. `preflight`는 설치와 인증 상태를 점검합니다. 실제 동작 확인은 두 검사와 별도로 진행합니다.
- Windows에서 검색·페이지 읽기·후속 코딩·Neon 병렬 조사를 실제로 실행했습니다. 검색 모델 비교는 조건당 1회입니다. Claude `--live` A/B/C 전체 벤치마크는 실행하지 않았습니다. 검증 범위와 측정값은 해당 PR에서 확인할 수 있습니다.

<details>
<summary>병렬 처리 측정 예시 · 별도 웹 앱 검사기</summary>

Nexus와 별도로 운영하는 검사기에서 같은 웹 앱 10개를 다시 검사했습니다. 논리 프로세서가 20개 이상인 PC에서는 한 번에 검사할 앱 수를 기본 3개에서 5개로 늘렸습니다. 이 설정은 외부 검사기에만 적용됩니다.

```mermaid
flowchart LR
    A["같은 앱 10개"] --> B["기존 검사기 · 최대 3개"]
    A --> C["새 검사기 · 최대 3개"]
    A --> D["새 검사기 · 최대 5개"]
    B --> X["155.39초"]
    C --> Y["155.37초"]
    D --> Z["79.27초 · 79.31초"]
```

같은 동시 처리 수에서는 소요 시간이 거의 같았습니다. 5개 병렬 실행에서는 일괄 재검사 시간이 약 49% 줄었고, 순간 자원 사용량은 늘 수 있습니다. 이 수치는 앱 10개를 다시 검사한 시간입니다. Nexus의 모델 동시 실행 한도는 그대로이며 실제 코딩 시간과 모델 토큰 사용량은 따로 측정해야 합니다.

</details>

---

## 설치 경로 · 복구 · 한계

- **경로** 스킬·런타임 `%USERPROFILE%\.agents\skills\nexus\` · 런처 `-LauncherDir` 지정 경로(설치 예시 `%LOCALAPPDATA%\Programs\Nexus\bin\nexus.cmd`) · 상태 `%NEXUS_HOME%`(기본 `%LOCALAPPDATA%\nexus`)
- **복구** 중단된 턴은 부분 변경을 보존하고 `OUTCOME_UNKNOWN`은 확인 후 수동 `reconcile`합니다. `FAIL_MODEL` 역시 자동 재시도 없이 원인과 영수증을 확인한 뒤 수동으로 조치합니다([복구 안내](skill/references/recovery.md), 자동 재전송 금지).
- **한계** CLI 권한·변경 검사는 OS 샌드박스나 외부 편집기 강제 잠금이 아니며, 서버 측 캐시 적중률·구독 할당량 절감률을 보장하지 않습니다.

---

## 관련 문서

- [이용 허락](LICENSE.md) · [작업 규칙](CONTRIBUTING.md) · [에이전트 지침](AGENTS.md) · [변경 이력](CHANGELOG.md) · [설정 예시](config.example.json)
- [아키텍처](docs/ARCHITECTURE.md) · [개발 가이드](docs/DEVELOPMENT.md) · [문제 해결](docs/TROUBLESHOOTING.md) · [요구사항](docs/REQUIREMENTS.md) · [README 규칙](docs/README_RULES.md) · [README 템플릿](docs/README_TEMPLATE.md)
- **역사적 기록 및 비교** [원문 설계서 v2.0](inputs/design-v2.md) · [성능 검토](docs/PERFORMANCE_REVIEW.md) · [2026-12-09 감사 모드 비교](docs/COMPARISON_2026-12-09.md) · [2026-12-10 이전 흐름 비교](docs/COMPARISON_FINAL_FLOW_2026-12-10.md) · [추가 요청 4버전 비교](docs/COMPARISON_CODEX_ADDITIONS_2026-12-10.md) · [15실험 검토](docs/BENCHMARK_REVIEW_2026-12-10.md) · [동결 벤치마크](benchmarks/inventory-reservation/README.md)
