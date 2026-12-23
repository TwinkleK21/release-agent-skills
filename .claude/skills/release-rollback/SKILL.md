---
name: release-rollback
description: Roll back every production region a releaseflow run touched, newest first, after a human asks for it. Use when a release causes a problem in production, during or after the rollout, or to retry a rollback that failed.
---

# Roll back a release

A failure inside a production phase already rolls back automatically when `rollout.rollback`
is set in team.json. This skill covers the manual case: a problem found later, or a rollback
that failed and needs another try. Only a named human can ask for it.

## Steps

1. Look at the current run:
   ```bash
   releaseflow status --config <team.json>
   ```
2. If a process is still driving the run, pause it first and wait for it to stop:
   ```bash
   releaseflow pause --config <team.json>
   ```
   The rollback command refuses to run while another process holds the run.
3. Show exactly what would be rolled back, without executing anything:
   ```bash
   releaseflow rollback --config <team.json> --by "<name>" --dry-run
   ```
4. Tell the user the regions (newest first) and the rollback command from the plan, and ask
   for explicit confirmation and the name of the person who is asking.
5. Only after they confirm in the chat:
   ```bash
   releaseflow rollback --config <team.json> --by "<their name>" --reason "<why>"
   ```
6. Report the result:
   - exit `0`, status `rolled_back`: list the regions rolled back.
   - exit `1`, status `rollback_failed`: list the regions that did not roll back (from the event
     log: `rollback_failed` events) and say a human must act now. Running the same command again
     retries only the regions that are still on the release.
   - exit `2`: nothing to roll back, no rollback command configured, or another process holds the
     run. Show the message.
7. Suggest the `release-postmortem` skill once production is stable.
