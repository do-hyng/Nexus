# Delegation recovery

Do not replay an uncertain writing turn. Preserve partial changes and inspect the actual workspace.

```text
nexus doctor
nexus recover --task <SESSION>
nexus logs --task <SESSION>
nexus reconcile --turn <TURN> --as completed|failed|abandoned --note "<observed reason>"
```

Reconciliation records what happened; it does not approve the code. Resolve unknown outcomes only after inspecting the diff and confirming the writer has stopped. For work the user still wants, preserve the current state and explicitly send only remaining requested implementation to the same Claude conversation, including its own ordinary verification; Codex then handles its own review, tests and necessary defect repairs. Whoever fixes an error also updates the necessary tests. Reconcile each interrupted input separately, even when inputs share a writer. A quota rejection can leave both a paused session and unresolved writes. Do not replay the initial request or automatically resend queued messages. Canceled work stays canceled. There is no automatic retry.

- **Active Claude writer:** ordinary compatible additions may use `delegate code --session <SESSION> --message-file <FILE>` to queue input to that same worker. Queued progress or an acknowledgement is not completion; retain every outstanding command handle until its result is confirmed. Do not start another writer or bypass the guard with a new session/state root.
- **Stopping or uncertain writer:** wait for its process to settle and reconcile unknown outcomes before further code work. Do not treat an unacknowledged message as safe to replay: bytes may already have reached the provider.
- **Quota/model/auth failure:** report the actual gate, preserve work and wait for capacity or an explicit user choice. No automatic fallback, effort downgrade or API credits.
- **Interrupted waiting process:** inspect saved turn state and partial changes; a lost response is not proof that no code was written. The controller owns and stops its worker tree.
- **Paused session:** `nexus resume --task <SESSION>` resumes routing; it does not resend the last request.
- **Cancel:** `nexus cancel --task <SESSION> --reason "<reason>"` requests worker shutdown and preserves files. Confirm workers have stopped before writing manually.
- **Policy violation:** inspect the reported delta; never reset the user's existing work to make a guard pass.

For setup and other workflows see [the optional manuals](manuals.md).

For an explicitly selected audited task or installer conflict, use [audited recovery](audited-recovery.md). Default delegation does not require snapshot/accept/integrate gates. CLI restrictions are not an OS sandbox, and cache reads are not a subscription savings guarantee.
