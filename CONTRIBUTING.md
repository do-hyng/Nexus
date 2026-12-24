# Contributing to Nexus

English · [한국어](CONTRIBUTING.ko.md) · [Release procedure](docs/RELEASING.md) · [README rules](docs/README_RULES.md)

Start with one reproducible problem. A pull request is enough. There is no separate issue requirement. Report vulnerabilities [privately](SECURITY.md).

The [Nexus license](LICENSE.md) permits installation and use only. Feedback and bug reports are welcome. The development and release instructions below are for maintainers and contributors with separate authorization from the rights holder. These instructions grant no permission to modify or redistribute Nexus.

## Set up

Use Windows x64 and Python 3.13 x64. Fork the repository if you do not have write access. In a fresh clone, create a branch from current `main` and a virtual environment.

```powershell
git switch main
git pull --ff-only origin main
git switch -c fix/remember-project
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-build.txt
.\.venv\Scripts\python.exe -m nexus_desktop
```

To work without accounts, leave every service off. Unit tests use local doubles. Do not commit files from a real project. See the [architecture](docs/ARCHITECTURE.md) for code ownership boundaries.

## Before your first push

Check your [GitHub email settings](https://github.com/settings/emails) before opening a PR. Enable **Keep my email addresses private** and confirm that your display name is suitable for publication. GitHub can create a temporary merge commit as soon as you open a PR. Its author information comes from GitHub's settings. Changing a local Git email protects only the commits you make locally.

1. Configure a public GitHub name and your verified GitHub noreply address for this checkout. Confirm both values with `git var GIT_AUTHOR_IDENT` and `git var GIT_COMMITTER_IDENT`. Do not publish the terminal output.
2. Inspect `.githooks/pre-push`, `scripts/pre_push_check.py` and `scripts/check_repository.py`. Preview with `python scripts/install_hooks.py`, then use `python scripts/install_hooks.py --install`. The installer refuses a custom hooks directory or different existing files. Back up and review local changes before reconciling them.
3. The hook checks reachable history, filenames, content and commit metadata. Never bypass it. Rebuild unpublished changes from a clean public base if a check fails. Removing private content in a later commit leaves earlier history exposed.

### When a public profile name matches a Windows account

The hook works offline by default. If it flags only the **author name** of an existing upstream merge, first compare the commit with the signed public PR. For the official Nexus checkout, the owner can opt in with `git config --local nexus.verifyPublicMerges true`. Use `git config --local --unset nexus.verifyPublicMerges` to return to offline checks.

On a name match the hook reads the owner's public profile, closed PRs and main history from GitHub without credentials. It sends no local names, paths, commit IDs or file contents. Only the exact author name and GitHub noreply identity of a verified, GitHub-signed owner squash qualify. Files, paths, messages, other identities and unpublished commits still receive all checks. A failed or incomplete lookup blocks the push.

## Development and review

Use `feat/`, `fix/`, `docs/` or `chore/` branches. Keep one purpose per PR. Use an English conventional subject, e.g. `fix: preserve the selected workspace`. Do not guess a PR number. The final squash subject adds the assigned number, e.g. `fix: preserve the selected workspace (#42)`.

```powershell
.\.venv\Scripts\python.exe scripts/check_repository.py
.\.venv\Scripts\python.exe scripts/run_tests.py
git diff --check
git diff --cached --check
```

- Submit the English PR template. Describe the change, exact verification, untested cases with reasons, user impact, and actual contributors. Keep credentials, account names, task transcripts, machine paths and screenshots of real projects out of GitHub.
- Review the two READMEs and linked guides. Use sanitized examples. Credit actual contributors, including assisted work and its scope. Use verified noreply or documented tool attribution, never a guessed email.
- Review the entire file diff and the exact head. Wait for the required `check`. A maintainer performs a squash merge after verifying the PR number, author, head and subject. Do not auto-merge or force-push. Remote topic branches are deleted on merge.
- A published build must come from the [tag and release process](docs/RELEASING.md). A PR or a merge alone does not publish a binary.

Be considerate and follow the [code of conduct](CODE_OF_CONDUCT.md).
