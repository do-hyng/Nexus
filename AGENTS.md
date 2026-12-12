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
