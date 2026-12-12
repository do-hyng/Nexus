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
3. 매 PR에서 [README.md](README.md)를 확인하고 기능, 사용자 흐름, 설정, 설치 또는 검증 명령이 바뀌면 관련 설명을 함께 수정합니다. CLI 파서가 바뀌면 `python scripts/sync_readme.py`로 관리 명령 표를 갱신합니다. 자세한 기준은 [README 작성·유지 규칙](docs/README_RULES.md)을 따릅니다.
4. `Files changed`에서 변경 사항을 직접 확인하고 GitHub Actions 필수 검사 `check`의 통과를 확인합니다.
5. `Squash and merge`로 병합합니다. 별도의 외부 승인 인원은 요구하지 않습니다.
6. 병합된 원격 작업 브랜치는 자동 삭제됩니다. 다음 작업은 다시 최신 `main`에서 새 브랜치로 시작합니다.

작업과 검증 기록은 PR에 남깁니다. 별도 Issue는 사용자가 명시적으로 요청한 경우에만 사용합니다.

## 저장소 설정 기준

- 기본 브랜치: `main`
- 병합 방식: `Squash and merge`만 허용 (`merge commit`, `rebase merge` 비활성화)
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
