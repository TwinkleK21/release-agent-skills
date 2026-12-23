---
name: release-plan
description: Show the release plan for a team.json without executing anything - phases, gates, approvals, production waves and the rollback command. Use when someone asks what a release will do, wants to review a release before starting it, or changed team.json and wants to check it.
---

# Release plan

Explain what a release will do before anything runs. This skill never executes a step.

## Steps

1. Find the config. Use the path the user gives; otherwise look for `team.json` in the
   working directory, then `examples/team.json`. Ask if none exists. To create one,
   run `releaseflow init team.json --team <name>` and tell the user to replace the TODO commands.
2. Print the plan:
   ```bash
   releaseflow plan --config <team.json> --release <release>
   ```
   If the command exits with code 2, the config is invalid. Show the listed errors and
   stop; do not guess fixes for commands you cannot see.
3. Confirm nothing would run:
   ```bash
   releaseflow run --config <team.json> --release <release> --dry-run
   ```
4. Summarize for the user in plain language:
   - the phases in order, and which ones stop for a human approval (marked `APPROVAL`);
   - the gates attached to each phase;
   - the first production region and each rollout wave;
   - what happens on a production failure (automatic rollback, or halt if no rollback command).
5. Point out risks you can see in the plan itself, for example a production phase with
   no approval, no health check, or no rollback command. Do not invent risks the plan does not show.
