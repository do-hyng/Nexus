# README writing rules

[Template](README_TEMPLATE.md) · [English README](../README.md) · [한국어 README](../README.ko.md)

1. Start in English. Put a visible **한국어** link above the first paragraph and a return link in Korean. Keep both versions in the same PR. For short supporting documents use a collapsed Korean section.
2. Explain the product and supported platform in two sentences. Put a stable release link before the screenshot. Say which language the app actually displays. List future features separately.
3. Show the app with a disposable sample project. Use meaningful alt text. Label simulated data. Never publish account names, real chats, provider identifiers, private file paths or full command logs.
4. Give a first task someone can repeat. Show what ships in the download, which client they must install, how sign-in works and what happens when they approve a change.
5. Distinguish the four permission modes, native tool approvals and full access. Describe what happens to user files during deletion, update and uninstall.
6. Verify commands against the packaged interface or source tree. Link setup, troubleshooting, contribution and release details instead of duplicating them. Document limits and unsigned downloads. Do not claim a measured speedup without a linked reproducible test.
7. Before review run `python scripts/check_repository.py`. Open both READMEs in GitHub, check links and update the changelog, app guide and release notes when affected.
8. Keep the product name **Nexus**. For a new version, update the installer, ZIP and checksum links in both languages and the release badge in `docs/images/version.svg`. Use the same tag as the release title, for example `Nexus v0.1.0`. Run `python scripts/run_tests.py release` to check the examples and download paths.

<details>
<summary>한국어</summary>

영어판에서 한국어판으로, 한국어판에서 영어판으로 이동할 수 있게 합니다. 두 문서는 같은 PR에서 수정합니다. 지원 운영체제와 실제 UI 언어, 다운로드 링크, 모의 데이터로 촬영한 화면, 재현 가능한 첫 작업 순서로 구성합니다. 공식 CLI 설치·로그인, 승인 범위와 삭제 시 파일 처리, 서명 여부를 명시합니다. 검증하지 않은 성능이나 예정 기능을 현재 기능처럼 쓰지 않습니다. 공개 전에 링크·명령·변경 기록·앱 안내·배포 노트를 대조합니다.

제품명은 **Nexus**로 통일합니다. 버전이 바뀌면 두 언어판의 설치판·무설치판·체크섬 링크와 `docs/images/version.svg` 배지를 함께 갱신합니다. 릴리스 제목은 `Nexus v0.1.0`처럼 표기합니다. `python scripts/run_tests.py release`로 실행 예제와 다운로드 경로를 검사합니다.

</details>
