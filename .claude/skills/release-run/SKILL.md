---
name: release-run
description: Start or resume a release with releaseflow, stop at every human approval gate, and explain failures. Use when the user asks to start, continue, resume, approve or deny a release.
---

# Run a release

The state machine enforces phase order, gates, retries and approvals. Your job is to start
it, report what happened, and bring humans in at approval gates. You never approve on
anyone's behalf.

## Steps

1. Check for an existing run first:
   ```bash
   releaseflow status --config <team.json>
   ```
   - `no run yet`, or a finished run (`succeeded`, `rolled_back`, `denied`): go to step 2.
   - `failed`, `halted`, `paused`, `awaiting_approval` or `running`: go to step 4 (resume);
     do not start a new run unless the user explicitly asks to abandon the old one
     (`releaseflow run ... --new`).
2. Show the plan with the `release-plan` skill, or at least
   `releaseflow run --config <team.json> --release <release> --dry-run`,
   and ask the user to confirm before the real run.
3. Start the run:
   ```bash
   releaseflow run --config <team.json> --release <release>
   ```
4. Or continue an existing run:
   ```bash
   releaseflow resume --config <team.json>
   ```
5. Read the exit code and the `Status:` / `Next:` lines:
   - `0` succeeded: report the result and suggest `release-postmortem`.
   - `3` awaiting approval: tell the user which phase is waiting and what it will do
     (from the plan). Ask a named human to decide. Only after they answer in the chat, record it:
     ```bash
     releaseflow approve <phase> --config <team.json> --by "<their name>" --note "<optional>"
     releaseflow deny <phase> --config <team.json> --by "<their name>" --reason "<why>"
     ```
     After an approval, go back to step 4.
   - `4` paused: say so; resume only when the user asks.
   - `1` failed / halted / rolled back / rollback_failed: show the failing phase and its error from
     `releaseflow status`, and the last lines of the event log (`.releaseflow/events.jsonl`, or the
     `state_dir` set in team.json). Explain the likely cause. Do not retry blindly: once the user
     has fixed the cause, go back to step 4. Finished phases are not re-run.
     If the status is `rollback_failed`, say clearly that a human must act now.
   - `2` bad config or request: show the error and stop.
6. To stop a long run at the next safe point (between phases or waves), run
   `releaseflow pause --config <team.json>`.
