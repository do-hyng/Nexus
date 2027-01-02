# Nexus engineering rules

Work on the Nexus app and its engine. The repository is a standalone distribution. Keep other repository histories, previous skill installations, and private run data separate.

## Working here

- Read [CONTRIBUTING.md](CONTRIBUTING.md) and [the release procedure](docs/RELEASING.md) before publishing. Use a topic branch off current `main`. Preserve uncommitted changes. Never force-push, skip a hook or bypass branch protection.
- Keep the Windows interface and in-app guide in sync in English and Korean. English is the default. GitHub copy, PRs, releases and commit subjects start in English. Follow [README rules](docs/README_RULES.md). Keep the localized content in sync.
- Write fixed text that Nexus sends to an AI in English: instructions, tool descriptions, hand-over summaries and tool results. Everything the user sees stays localized in English and Korean, and the words of the user or an AI are never translated. The lines that show a client at work keep that client’s own English words in both languages. `nexus_desktop/tests/test_prompts.py` and `test_cli_look.py` check this.
- Pass on the user’s words, the main AI’s assignment and recorded facts. Don’t add sentences that tell an AI how to work. Limits belong in permissions and code.
- Preserve explicit approval, opt-in per-project full access, separate read-only review, verified provider identity, and conservative recovery. Do not silently replay interrupted work. Never test against a real account, desktop, recycle bin or existing install in CI.
- Do not commit credentials, account identifiers, provider conversations, machine paths, settings, installers or traces. Verify the canonical fetch and push URL, the repository owner's public identity, the GitHub noreply address and the installed privacy hooks before publishing.
- Keep a test for every bug you fix. It must fail without the fix, and also cover several conditions at the same time, such as a late sign after a restart. A test double must take the same steps as the real client.
- Run `python scripts/check_repository.py`, `python scripts/run_tests.py` and `git diff --check`. For packaging or release changes, build, verify and exercise both Windows formats. Report actual results and untested cases in the PR. Do not open a separate issue unless explicitly asked.
- Final subjects must carry the actual linked PR number, e.g. `fix: recheck export targets (#42)`. Include only actual contributors. Use the reviewed head, wait for `check`, verify the merged tree, then check main and the published downloads. No automatic merges.

<details>
<summary>한국어</summary>

[한국어 기여 안내](CONTRIBUTING.ko.md)를 따릅니다. 앱과 GitHub 문서는 영어를 기본으로 하고 한국어판을 함께 갱신합니다. Nexus가 AI에게 보내는 고정 지시문은 영어로 쓰고, 사용자에게 보이는 문구는 영어와 한국어를 모두 지원합니다. 개인정보 검사, 실행 승인, 검토 단계의 읽기 전용 권한을 유지합니다. 변경·검증·미실행 내역을 PR에 기록합니다. 병합한 커밋 제목 끝에는 실제 PR 번호를 넣습니다.

</details>
