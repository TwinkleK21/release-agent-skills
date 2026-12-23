---
name: release-postmortem
description: Write a blameless release report or postmortem from the releaseflow event log - timeline, failures, gates, approvals, rollbacks and follow-ups. Use after a release finishes, fails or is rolled back, or when someone asks what happened in a release.
---

# Release postmortem

The facts come from the event log; you add the interpretation. Never invent numbers,
causes or names that are not in the log or given by the user.

## Steps

1. Get the mechanical summary:
   ```bash
   releaseflow report --config <team.json>
   releaseflow report --config <team.json> --json
   ```
   If it prints `no events recorded`, say so and stop.
2. For detail, read the raw log (`.releaseflow/events.jsonl`, or the `state_dir` in team.json).
   Each line is one JSON event with `ts`, `run_id`, `event`, and often `phase`, `target`,
   `reason` and `output`. Use only events for the run id in the summary.
3. Write the report with these sections:
   - **Summary**: release, team, outcome, wall time, regions reached.
   - **Timeline**: phase starts and finishes, approvals (who, when), pauses, resumes, failures,
     rollbacks, with timestamps from the log.
   - **What went wrong**: each failed attempt, gate failure, health check failure or rollback
     failure, with the `reason` and the relevant `output` lines.
   - **What went well**: gates that caught a problem, rollbacks that worked.
   - **Follow-ups**: concrete changes, each tied to an event above (for example a missing gate,
     a timeout that is too short, a flaky step that needed retries). Mark guesses as guesses.
4. Keep it blameless: describe systems and decisions, not people.
5. Offer to save the report as a file; write it only if the user agrees.
