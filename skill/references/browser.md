# Browser review on demand

For `review_hint` use native checks or [probes.cjs](../scripts/probes.cjs) (`ranges.py --topic probes`). Check `review_gaps`. Log `PASS [nexus:focus] return` only on pass or use `checked`.

- At breakpoints ±1 test clicks, 200% text, long values, digit splits, clipping and overlap inside components. Check overlays on open/done (checkBreakpoints 'auto', {fit:true,after}, textIssues).
- Test rapid re-entry, cancel then switch back unchanged, delayed events, keyboard focus before scrolling after Tab, arrows and dialog return across redraw on OK/cancel (checkKeys, checkReturn, checkFocus).
- Race peer edits/deletion both ways from a known baseline. Include reset, edit then revert mid-confirm (checkStale), go back mid-save (queueWrites(tab,lock,[dispatch],leave)). Recheck revisions under lock. Expect effects or explicit conflict. Check settled feedback before reload, identity and count after reload (checkUpdates, checkWrites).
- Test rejection vs readback failure (checkCommit), transient and sustained faults (failReadAfterWrite, blockReads), lost acknowledgements alone or after edits before retry or rollback (checkRetry). Try missing key, same ID + changed payload.
- Isolate corrupt records, duplicate IDs and invalid derived values beside intact peers (checkRecords, checkIsolation, exact retained data). Validate links, time bounds and distinct revisions (checkHistory, keyOf for operation IDs).
- List `--preview` assets. Isolate clients/outputs. withPreview serves memory. withTestPage traps page errors ({actionTimeout:3000} locally).
