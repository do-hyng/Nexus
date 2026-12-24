# Nexus · Terminal guide

English · [한국어](README.ko.md) · [App guide](../nexus_desktop/README.md)

This folder is the shared execution engine and includes a Korean command-line interface for source users. The Windows download launches the app. To use the optional terminal, work from a source checkout with Python 3.13 and at least one installed provider CLI.

```bat
nexus-terminal.cmd --version
nexus-terminal.cmd
python -m nexus_terminal --help
```

On first run select your services, then confirm with Enter. Use `/상태` to check sign-in. The terminal shares project-scoped recovery data with the app. Interactive approval dialogs and export grants are specific to the app.

- Use a dedicated project folder and review the proposed roles before approving a change.
- A compatible native session may be reused. Provider changes, permission changes or unavailable remote records can require a different worker.
- Usage comes from each CLI. Cache accounting and visibility vary by provider. Missing counts are unknown.
- If a process stops unexpectedly, verify existing outputs before retrying. The terminal does not roll back changes already written.

When using the same configuration as the app, the terminal respects each client's approved models for automatic choices, explicit requests and resumed steps. The model list reflects the installed CLI's supported efforts. Claude Code versions come from its initialization response without sending a user message.

The source CLI runs in place by default. Add `--new-folder` to the first `run` that writes files to create a conversation folder after approval. Use `run --session last` from the original workspace to continue in the same location. Use a current engine to reopen a conversation with a dedicated folder.

For the full command reference see the [Korean terminal manual](README.ko.md). To run its offline tests from the repository root use `python scripts/run_tests.py terminal`.
