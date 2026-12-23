---
name: release-status
description: Report where a releaseflow run stands - status of every phase, production regions done, pending approvals and the next action. Use when someone asks how a release is going, what it is waiting on, or whether it is safe to continue.
---

# Release status

Read-only. This skill never changes the run.

## Steps

1. Get the human-readable status:
   ```bash
   releaseflow status --config <team.json>
   ```
   If it prints `no run yet`, say so and stop.
2. If you need exact fields (timestamps, attempts, approvals), read the JSON form:
   ```bash
   releaseflow status --config <team.json> --json
   ```
3. Reply in a few lines:
   - run id, release and overall status (with the halt reason if any);
   - which phase is current, and which phases are done;
   - production regions on this release out of the total, and any rolled-back regions;
   - who approved what, and when;
   - the `Next:` line, in plain words.
4. If the status is `running` but the user says nothing is driving it, the process probably
   crashed. Suggest `releaseflow resume` (the `release-run` skill); it continues from the first
   unfinished phase or target.
5. If the status is `rollback_failed`, lead with that: a human must act now.
