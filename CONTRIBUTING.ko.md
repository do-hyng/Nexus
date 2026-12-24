# Nexus 기여 안내

[English](CONTRIBUTING.md) · 한국어 · [배포 절차](docs/RELEASING.md) · [README 작성 규칙](docs/README_RULES.md)

하나의 문제를 한 PR에서 해결합니다. 별도 이슈는 필수가 아닙니다. 보안 문제는 [비공개로 제보](SECURITY.md)합니다.

[Nexus 라이선스](LICENSE.md)는 설치와 사용만 허용합니다. 의견과 오류 제보는 환영합니다. 아래 개발·배포 절차는 유지보수 담당자와 권리자에게 별도로 허락받은 기여자를 위한 안내입니다. 이 문서로 Nexus의 수정이나 재배포 권한이 부여되지는 않습니다.

## 준비

Windows x64와 Python 3.13 x64를 사용합니다. 쓰기 권한이 없으면 포크한 뒤 최신 원본 main을 반영합니다. 새 복제본에서 다음과 같이 시작합니다.

```powershell
git switch main
git pull --ff-only origin main
git switch -c fix/remember-project
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-build.txt
.\.venv\Scripts\python.exe -m nexus_desktop
```

계정 없이 개발하려면 모든 서비스를 끈 상태로 둡니다. 테스트는 모의 CLI를 사용합니다. [구조 설명](docs/ARCHITECTURE.md)에서 코드 구성을 확인합니다.

## 업로드 전 점검

PR을 열기 전에 [GitHub 이메일 설정](https://github.com/settings/emails)에서 **Keep my email addresses private**를 켜고 공개 표시 이름을 확인합니다. GitHub는 PR을 열 때 계정 설정을 사용해 임시 병합 커밋을 만들 수 있습니다. 로컬 Git의 이메일 설정은 로컬에서 만든 커밋에만 적용됩니다.

1. 저장소 전용 Git 작성자와 커미터를 공개용 이름 및 본인 GitHub noreply 주소로 설정합니다. `git var GIT_AUTHOR_IDENT`와 `git var GIT_COMMITTER_IDENT`로 로컬에서만 확인합니다.
2. `.githooks/pre-push`, `scripts/pre_push_check.py`, `scripts/check_repository.py`를 읽습니다. `python scripts/install_hooks.py`로 대상과 해시를 확인하고 `python scripts/install_hooks.py --install`로 설치합니다. 기존 훅과 차이가 있으면 먼저 백업하고 대조합니다.
3. 훅은 전체 이력과 파일명·본문·커밋 정보를 확인합니다. 우회하지 않습니다. 차단되면 공개 저장소의 깨끗한 기준에서 미공개 변경을 다시 준비합니다. 뒤 커밋에서 삭제해도 앞 커밋에는 민감한 정보가 남습니다.

### 공개 이름과 Windows 사용자 이름이 같은 경우

기본 검사는 오프라인으로 실행됩니다. 이미 공개된 병합 커밋의 **작성자 이름**만 감지됐다면 서명된 커밋과 공개 PR을 먼저 대조하세요. 공식 Nexus 저장소의 소유자는 `git config --local nexus.verifyPublicMerges true`로 이 복제본에서만 공개 기록 확인을 켤 수 있습니다. `git config --local --unset nexus.verifyPublicMerges`로 오프라인 검사로 돌아갑니다.

이름이 일치할 때만 인증 정보 없이 GitHub의 공개 프로필, 닫힌 PR, main 이력을 조회합니다. 로컬 이름·경로·커밋 ID·파일 내용은 전송하지 않습니다. GitHub가 서명한 소유자의 공개 스쿼시 병합에서 해당 커밋의 작성자 이름과 GitHub noreply 주소가 정확히 일치해야 합니다. 파일·경로·메시지·다른 작성자 정보·미공개 커밋은 계속 검사하며 조회에 실패하거나 결과가 불완전하면 업로드가 차단됩니다.

## PR과 병합

브랜치는 `feat/`, `fix/`, `docs/`, `chore/`를 사용합니다. 제목은 `fix: preserve the selected workspace`처럼 영문으로 작성합니다. 최종 병합 제목은 실제 번호를 붙여 `fix: preserve the selected workspace (#42)`처럼 만듭니다.

```powershell
.\.venv\Scripts\python.exe scripts/check_repository.py
.\.venv\Scripts\python.exe scripts/run_tests.py
git diff --check
git diff --cached --check
```

- 영어 PR 양식에 변경 이유, 검증 명령과 결과, 미실행 항목과 사유, 배포 영향, 실제 기여자와 역할을 적습니다. 계정명·인증 정보·대화 기록·개인 경로를 올리지 않습니다.
- 두 README와 관련 가이드를 함께 확인합니다. 예시는 가상 데이터로 작성합니다. 실제 작성에 참여한 사람과 도구만 공식 주소로 표시합니다.
- 관리자는 파일 전체와 마지막 커밋을 검토하고 필수 `check` 성공을 확인합니다. PR 번호·작성자·커밋을 대조한 뒤 한 커밋으로 병합합니다. 자동 병합, 강제 푸시, 보호 규칙 우회는 금지합니다. 병합한 작업 브랜치는 자동 삭제합니다.
- [배포 절차](docs/RELEASING.md)에 따라 검증한 버전 태그로만 설치 파일을 공개합니다. [행동 강령](CODE_OF_CONDUCT.md)을 준수합니다.
