# Nexus 작업 규칙

공개 배포 저장소(`do-hyng/Nexus`) 기준 작업 규칙입니다. 원본 비공개 개발 이력은 `do-hyng/Nexus-private`에 분리해 보관하며, 공개 배포본에는 비공개 커밋 이력·개인 정보·자격증명을 포함하지 않습니다. 기본 브랜치는 `main`이며 별도의 `develop` 브랜치는 사용하지 않습니다.

## 작업 시작

최신 `main`에서 작업마다 새 브랜치를 만듭니다. 아래 `feat/worker-telemetry`는 예시 이름입니다.

```bash
git switch main
git pull --ff-only origin main
git switch -c feat/worker-telemetry
```

| 접두사 | 용도 | 예시 |
| --- | --- | --- |
| `feat/` | 새 기능 | `feat/worker-telemetry` |
| `fix/` | 오류 수정 | `fix/preflight-path-check` |
| `docs/` | 문서 | `docs/performance-review` |
| `chore/` | 개발 환경·CI·설정 | `chore/ci-check-gate` |

## 커밋과 업로드

변경 파일을 확인하고 한 가지 목적의 변경을 커밋합니다. `.runtime/`, `.state/`, `.env`, `config.json`, OAuth 토큰, API 키, 개인 계정 이메일, 개인 홈 절대 경로(`%USERPROFILE%` 실제 확장값)는 커밋하지 않습니다. 설정 예시는 비밀값이 없는 [config.example.json](config.example.json)만 유지합니다.

```bash
git status
git add <변경_파일>
git diff --staged
git commit -m "feat: 워커 상태 진단 항목 추가"
git push -u origin feat/worker-telemetry
```

커밋 메시지는 `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:` 등 목적 중심의 Conventional Commit 형식으로 작성합니다.

### 배포 전 개인정보·이력 차단과 pre-push 훅

- **Git 신원 설정** 로컬 Git 작성자·커미터와 GitHub 웹 병합 신원은 모두 GitHub `noreply` 주소를 사용합니다.
- **차단 항목과 원격 기준** `.githooks/pre-push`와 `scripts/pre_push_check.py`는 푸시 전 비공개 전용 이력, 개인 이메일 주소, 자격증명, 사용자 홈·계정·세션 식별자 유입을 점검하며 민감 값을 출력하지 않고 차단합니다. 비공개 전용 이력 예외는 정확한 `do-hyng/Nexus-private` 원격에만 적용하며, 그 외 모든 원격은 전체 조상 이력을 검사합니다.
- **훅 설치 절차** 새 복제본이나 훅 갱신 시 `.githooks/pre-push`, `scripts/pre_push_check.py`, `scripts/check_repository.py` 내용을 먼저 확인한 뒤 명시적으로 설치합니다. 대상 폴더는 `git rev-parse --git-path hooks`로 확인해 세 파일을 함께 복사하며, 기존 훅이 있으면 덮어쓰지 않고 보존합니다. 전역 Git 설정은 변경하지 않습니다.
- **적용 한계** 이 훅은 로컬 일반 `git push`를 점검하는 보조 안전장치이며 완벽한 비밀정보 탐지를 보장하지 않습니다. GitHub 웹 병합, 훅을 설정하지 않은 복제본, 사용자 지정 훅 경로, `--no-verify` 등 우회 실행은 다루지 못합니다.

### 사실 기반 작성자 표기

- Codex, Claude, Gemini가 함께 작성한 변경은 세 모델을 모두 표기합니다. 커밋 본문과 아래 표기 사이에는 빈 줄을 둡니다. `Squash and merge` 후에도 공동 작성자가 모두 남았는지 확인합니다.

```text
Co-authored-by: Codex <codex@openai.com>
Co-authored-by: Claude <noreply@anthropic.com>
Co-authored-by: Gemini <218312386+gemini-cli[bot]@users.noreply.github.com>
```

- 해당 변경에 실제로 참여한 작성자만 남기고 PR에 역할을 적습니다. Gemini의 주소는 Google Gemini의 공개 CLI 봇 주소입니다. Antigravity CLI에서 Neon을 실행했다면 PR에 사용한 도구와 모델을 명시합니다.

## PR과 병합

1. 작업 브랜치에서 `main`으로 PR을 엽니다.
2. PR의 `변경 내용`과 `확인 방법과 결과`에 변경 이유·동작, 실제로 실행한 검증 명령·결과, 실행하지 않은 항목과 사유를 사실대로 적습니다. 미실행 항목을 통과로 적지 않습니다.
3. 매 PR에서 [영어판](README.md)과 [한국어판](README.ko.md)을 확인하고 기능, 사용자 흐름, 설정, 설치 또는 검증 명령이 바뀌면 관련 설명을 함께 수정합니다. CLI 파서가 바뀌면 `KO_HELP`를 확인하고 `python scripts/sync_readme.py`로 두 명령 표를 갱신합니다. 자세한 기준은 [README 작성·유지 규칙](docs/README_RULES.md)을 따릅니다.
4. `Files changed`에서 변경 사항을 직접 확인하고 GitHub Actions 필수 검사 `check`의 통과를 확인합니다.
5. [공개 배포 절차](#공개-배포-절차)에 따라 검토한 변경을 한 커밋으로 병합합니다. 별도의 외부 승인 인원은 요구하지 않습니다.
6. 병합된 원격 작업 브랜치는 자동 삭제됩니다. 다음 작업은 다시 최신 `main`에서 새 브랜치로 시작합니다.

작업과 검증 기록은 PR에 남깁니다. 별도 Issue는 사용자가 명시적으로 요청한 경우에만 사용합니다.

## 공개 배포 절차

1. **공개 저장소 주소를 확인합니다.** 가져오기와 푸시 주소가 모두 `do-hyng/Nexus`를 가리켜야 합니다. 최신 공개 `main`에서 시작해 이번 작업에 필요한 파일만 스테이징합니다. 비공개 저장소의 커밋과 원본 실행 기록은 가져오지 않습니다.
2. **업로드할 내용에 개인정보가 있는지 검사합니다.** 계정과 연결된 GitHub `noreply` 주소와 공개용 이름을 확인합니다. Git 작성자·커미터, 공동 작성자, 변경 파일, 커밋 메시지, PR 본문에서 개인 이메일, PC 계정명, 홈 경로, 세션 식별자와 키를 검사합니다. 실제로 사용할 로컬 훅과 검사 스크립트를 확인합니다. 발견한 값은 출력하지 않습니다.
3. **공백과 한글이 있는 경로에서 설치를 확인합니다.** Windows PowerShell 5.1과 PowerShell 7에서 각각 임시 폴더에 설치합니다. `nexus.cmd skill validate`, 업데이트, 제거와 상태 보존을 확인합니다. `python scripts/run_tests.py`의 실행기 검사는 코드 페이지 437·949·65001에서 경로, 종료 코드와 원래 문자 설정 복원을 확인합니다. 검증 결과와 미실행 범위는 PR에 기록합니다.
4. **검토한 커밋을 그대로 병합합니다.** 공개 `main` 바로 위에 한 커밋으로 준비합니다. PR의 파일과 현재 기준·작업 커밋을 대조하고 해당 커밋의 필수 검사 `check` 성공을 확인합니다. 보호 규칙이 허용하고 격리된 스쿼시 결과와 파일 트리가 같으면 검토한 단일 커밋을 그대로 fast-forward합니다. 강제 푸시와 보호 규칙 우회는 금지합니다.
5. **서버가 병합 커밋을 만들 때는 공개 신원을 별도로 확인합니다.** 로컬 훅은 서버가 붙이는 이름이나 이메일을 검증할 수 없습니다. GitHub 표시 이름도 공개 가능한지 확인합니다. `gh pr merge --squash --author-email <확인한-noreply> --match-head-commit <검토한-SHA>` 또는 GraphQL `mergePullRequest`의 `authorEmail`, `expectedHeadOid`, `mergeMethod: SQUASH`를 명시하고 공동 작성자 정보를 유지합니다. REST 기본 병합과 자동 병합은 사용하지 않습니다. 안전한 신원이나 정확한 커밋을 보장할 수 없으면 PR을 열어 둡니다.
6. **병합 후 공개 결과를 대조합니다.** 로그아웃 상태에서 PR 병합 여부와 새 커밋의 작성자·커미터·공동 작성자, Actions의 커밋 정보를 확인합니다. 공개 ZIP을 내려받아 Git 트리와 설치 대상 파일을 대조하고 한글 경로에서 실행합니다. `main` 검사까지 확인합니다. 이상이 있으면 민감한 값이나 해당 커밋의 공개 링크를 공유하지 않고 보고합니다.

## 저장소 설정 기준

- 기본 브랜치: `main`
- GitHub의 서버 병합 방식은 `Squash and merge`만 활성화합니다. 검토된 단일 커밋을 그대로 반영할 때는 위 공개 배포 절차를 따릅니다.
- 병합 후 원격 작업 브랜치 자동 삭제: 사용
- 자동 병합(Auto-merge): 사용하지 않고 직접 확인 후 병합
- 의도한 브랜치 보호 기준: `main`에 대해 엄격한 필수 상태 검사 `check`, 관리자 적용(`enforce_admins`), 필수 승인 0명
- **브랜치 보호 적용 참고** 초기 비공개 저장소 운영 당시 GitHub 플랜에서는 브랜치 보호 API가 `HTTP 403`으로 거부되었습니다. 현재 공개 배포 저장소의 실제 브랜치 보호 상태는 GitHub 저장소 설정에서 직접 확인하며, 병합 전에는 항상 PR에서 `check` 성공을 확인한 뒤 `Squash and merge`를 진행합니다. 재현 가능한 설정 스크립트는 [configure-github.ps1](scripts/configure-github.ps1)에 있습니다.

## 자동 검사

GitHub Actions [CI 워크플로](.github/workflows/ci.yml)는 `main` 대상 PR, `main` 푸시, 수동 실행(`workflow_dispatch`)에서 읽기 전용 토큰으로 오프라인 검증만 수행합니다(비밀값·라이브 공급자 호출 없음).

1. `repo-and-skill`: Python 바이트코드 컴파일, `run.py skill validate`, `scripts/sync_readme.py --check`, `scripts/check_repository.py`(필수 파일, 로컬 링크, 설정 예시, 비밀정보 제외, PR 본문·공백 검사)
2. `tests`: 개발 전용 `requirements-dev.txt`(`pytest`) 설치 후 `scripts/run_tests.py` 실행(테스트 0건 또는 비예정 skip 시 실패)
3. `installer-lifecycle`: 임시 격리 경로에서 `scripts/setup.ps1 -DryRun` 및 `install.ps1` / `uninstall.ps1` 설치·업데이트·제거 수명주기 확인
4. `check`: 위 세 작업이 모두 `success`일 때만 통과(취소·생략 포함 시 실패)

CI는 README를 자동 수정해 푸시하지 않습니다. 관리 명령 표가 오래되어 CI가 실패하면 로컬에서 `python scripts/sync_readme.py`를 실행해 커밋합니다.
