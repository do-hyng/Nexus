# Nexus development guidelines

This repository contains the explicitly invoked `$nexus` Codex skill (`skill/`) and its Python runtime (`autodispatch/`, `run.py`, `scripts/`). Keep `allow_implicit_invocation: false` in `skill/agents/openai.yaml`.

## Implementation

- Default delegation keeps the user's current Git workspace and ordinary Codex review, test and Git flow. Do not reintroduce mandatory worktrees, snapshots, review JSON or acceptance/integration steps into `delegate`.
- Preserve existing dirty files. Compare writer outputs with the pre-turn baseline and keep one active writer per actual workspace. Do not stash/reset user work automatically.
- Keep actual provider model/effort, subscription authentication, process ownership, session continuity and unknown-outcome recovery checks. No silent fallback or automatic replay.
- Keep the audited commands and existing state recoverable. Scope their exact-SHA gates to audited tasks.
- Preserve `inputs/design-v2.md` and `docs/PERFORMANCE_REVIEW.md` as historical records. Label the completed 2026-12-09 paired benchmark as the PR #4 audited implementation, not the new default flow.

## Verification and documentation

Run relevant tests while developing, then record the final commands and outcomes in the pull request:

```text
python -m compileall -q autodispatch scripts tests run.py
python run.py skill validate
python scripts/sync_readme.py --check
python scripts/check_repository.py
python scripts/run_tests.py
git diff --check
```

Update README when behavior, setup or commands change. After CLI changes run `python scripts/sync_readme.py` to regenerate its managed command table. Keep offline tests free of live provider, GitHub and credential access. Report unrun live checks as unrun rather than assuming a mock pass proves them.

## Git and privacy

Follow [CONTRIBUTING.md](CONTRIBUTING.md). Record work and checks in the PR; create an issue only when explicitly requested. Attribute actual authorship, including preserved contributions, without inventing personal email addresses.

Never commit `.runtime/`, `.state/`, user `config.json`, credentials, account emails, raw session identifiers or personal home paths, including PC account names in tests. Do not modify global PATH, user provider configuration or unrelated skills.

### Publishing from any terminal

- Keep the original history in `do-hyng/Nexus-private`. Publish snapshots to the separate history in `do-hyng/Nexus`. Never push, merge or rebase the private `main` into it.
- Use your GitHub noreply address for local commits and GitHub merges. When Codex, Claude and Gemini co-author a change, include all three trailers from CONTRIBUTING.md in the commit and the final squash. Verify the published trailers.
- Before pushing, confirm that the repository-only `pre-push` hook is active. `.githooks/pre-push` lists the files to copy. It checks new commits for `Nexus-private` and the entire history for other remotes.
- If it blocks, recreate the unpublished commits without the data. Never use `--no-verify`, weaken its rules or print the matched text.

### Public release checks

- Follow the [public release procedure](CONTRIBUTING.md#공개-배포-절차) in every terminal. Verify the public remote, GitHub account, public author and committer names, account noreply address and actual co-author trailers. Check the PR body as well as commits. Never publish workstation account names, home paths or raw verification logs.
- Exercise the downloaded package in temporary Windows paths with spaces and Korean characters. Test PowerShell 5.1 and 7, launcher status, console code page restoration, update and uninstall. Include results or explicit gaps in the PR.
- Review the exact PR head and base and wait for the latest required checks. Prefer one reviewed commit on the current public main. Where protection permits, fast-forward that exact commit only after confirming the squash tree matches. Never force a push or bypass protection. Otherwise use a server squash only with a safe public profile name, explicit verified noreply address and expected head SHA. If these cannot be ensured, leave the PR open. Never rely on REST merge defaults.
- After publication, verify the merged PR, author, committer, co-authors and Actions metadata signed out. Compare the public ZIP with the reviewed Git tree and installed payload, and check main CI. Report any mismatch without disclosing the matched data.
