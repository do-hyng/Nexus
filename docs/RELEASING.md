# Release procedure

Use the public repository `do-hyng/Nexus`. Use **Nexus** for the product name, release title and new downloads. Keep published asset URLs and existing Windows upgrade identifiers stable. The Windows workflow builds one application tree, an MSI, a portable ZIP and two SHA-256 entries. Releases reuse that tested build.

## Before merging

1. Verify both Git URLs, the upstream owner, the public profile and the GitHub noreply identity for local and web commits. Install the reviewed privacy hook using [the contribution guide](../CONTRIBUTING.md). Do not import another repository's commits.
2. Update `nexus_desktop/__init__.py`, both embedded guides (English and Korean), both READMEs as needed, `CHANGELOG.md` and `docs/releases/vX.Y.Z.md`. The terminal has its own version. Keep release notes in English with optional Korean details.
3. Test from a clean Windows x64 environment with Python 3.13. Use a fresh output directory.

```powershell
python -m pip install --only-binary :all: --require-hashes -r requirements-build.txt
python scripts/check_repository.py
python scripts/run_tests.py
python packaging/windows/build.py --out build
python scripts/verify_release.py build/public
powershell.exe -NoProfile -File packaging/windows/test_installer.ps1 -Downloads build/public
pwsh.exe -NoProfile -File packaging/windows/test_installer.ps1 -Downloads build/public
git diff --check
```

4. Review every file and the exact PR head. Require successful `check` for that revision. The package job installs, compares files, launches, repairs and removes the MSI on a fresh hosted runner. It checks that the profile survives. Never run a lifecycle test on a user's installation.
5. Keep the English PR title free of a guessed number. For the final commit append the actual number, such as `feat: release Nexus for Windows (#42)`. Keep the reviewed description and genuine co-author trailers. A maintainer may fast-forward a single reviewed commit only if the rules permit it and its tree equals the isolated squash result. Otherwise use a verified squash with a public noreply identity and an exact head check. Never force-push or bypass protection.
6. Check the merged PR number, author, commit tree, public source ZIP and main CI. Record verification and limitations in the PR. Do not create an additional issue unless requested.

If a signed public merge flags only the owner's display name, follow the [public profile check](../CONTRIBUTING.md#when-a-public-profile-name-matches-a-windows-account). Keep the hook installed. A failed lookup never authorizes a push.

For a first public launch, check the candidate while it is still private. Inspect all refs and the temporary merge commit created by GitHub. If sensitive metadata appears, stop publication. An email setting only applies to new commits. Keep the affected history private and follow [GitHub's guidance](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).

## Publish

After the matching `main` run is green, fetch the latest main branch and verify its commit. Create an annotated tag on that exact commit. Substitute the version in the release PR.

```powershell
git switch main
git pull --ff-only origin main
git tag -a vX.Y.Z -m "Nexus vX.Y.Z"
git push origin refs/tags/vX.Y.Z
```

[Publish Windows release](../.github/workflows/release.yml) checks that the tag, app version, current main, PR and successful CI artifact agree. It downloads the main build, checks the files, creates a draft and compares the uploaded digests before publication. The tag is a deliberate release decision. A branch push alone cannot publish.

If CI failed, resolve the cause before tagging. A retained artifact expires after 14 days. For a missing artifact, rerun the complete main CI run. If publishing stopped, inspect any draft and check its commit and file hashes. The publisher refuses to overwrite an existing release. A manual run on main accepts an existing matching tag. Never reuse a published tag for different code. For a defective release, publish a new patch from a reviewed fix or revert.

## Repository settings

Require a strict `check` on main for administrators as well, linear history, resolved conversations and a PR with zero required external approvals. Allow squash merges only. Enable branch cleanup and disable automatic merging, force pushes and deletion of main. Use read-only default workflow permissions. Grant release write access only in the tag publisher. Keep private vulnerability reporting enabled.

<details>
<summary>한국어</summary>

공개 계정과 저장소 주소, 개인정보 검사 훅을 확인합니다. 서명된 공개 병합의 작성자 이름만 감지되면 [공개 이름 확인 절차](../CONTRIBUTING.ko.md#공개-이름과-windows-사용자-이름이-같은-경우)를 따릅니다. 버전·가이드·변경 기록·영문과 한국어 배포 노트를 한 PR에서 검토합니다. 위 명령으로 오프라인 테스트와 설치 패키지 검증을 실행합니다. MSI 설치·복구·제거는 깨끗한 GitHub Windows 환경에서만 확인합니다.

실제 PR 번호가 들어간 영문 커밋으로 병합하고, 공개 소스와 main 검사가 통과한 뒤 같은 커밋에 버전 태그를 붙입니다. 배포 작업은 검증된 파일만 가져와 해시를 확인하고 초안을 공개합니다. 기존 릴리스는 덮어쓰지 않습니다. 문제가 생기면 새로운 패치 버전을 배포합니다.

</details>
