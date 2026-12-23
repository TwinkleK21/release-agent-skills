# release-agent-skills

A small, dependency-free template for an AI-assisted release agent:

- **`releaseflow`**: a resumable release state machine in pure Python (standard library only).
  It runs phases in a fixed order, checks gates, stops for human approvals, rolls out to
  production in waves of regions, rolls back on failure, saves state after every step and
  writes a JSONL event log.
- **Five Claude Code skills** in `.claude/skills/` that drive the CLI: plan, run, status,
  rollback and postmortem.

The split is deliberate. The state machine owns the rules (order, gates, retries, timeouts,
approvals, rollback), so an agent cannot skip a phase or approve on its own. The agent does
what agents are good at: starting runs, asking the right human at an approval gate,
explaining failures and writing the report.

## Quick start

```bash
git clone <this repo> && cd release-agent-skills
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q

cd examples                        # team.json + a fake step script; nothing real is deployed
releaseflow plan --release 2026.12.1
releaseflow run  --release 2026.12.1 --dry-run
releaseflow run  --release 2026.12.1          # stops at prod_first: needs approval
releaseflow approve prod_first --by alex
releaseflow resume                            # stops at progressive_rollout
releaseflow approve progressive_rollout --by alex
releaseflow resume
releaseflow status
releaseflow report
```

Rehearse failures with the fake step script:

```bash
FAIL_STEP=check-p99-under-budget releaseflow run --release 2026.12.2 --new  # perf_test gate fails
releaseflow resume                        # re-runs perf_test only, then waits for approval
releaseflow approve prod_first --by alex
releaseflow resume
releaseflow approve progressive_rollout --by alex
FAIL_REGION=fic-east-2c releaseflow resume  # health check fails in wave 2: automatic rollback
```

To start your own config: `releaseflow init team.json --team my-team`, then replace the
`TODO` commands with your real build, deploy, health check and rollback commands.

## Phases

The example `team.json` defines ten phases. Names, commands and gates are all config; the
engine only knows three phase types: `command`, `prod_first` and `rollout`.

```mermaid
flowchart LR
    preflight --> branch_cut --> code_freeze --> build --> perf_test
    perf_test --> deploy_lower_envs --> integration_tests --> canary
    canary --> A1{{human approval}} --> prod_first[prod_first: first region]
    prod_first --> A2{{human approval}} --> W1
    subgraph PR [progressive_rollout]
        W1[wave 1] --> W2[wave 2] --> W3[wave 3]
    end
    prod_first -. failure .-> RB[roll back touched regions, newest first]
    PR -. failure .-> RB
```

For each phase, in order, the engine:

1. stops if a pause was requested;
2. stops with `awaiting_approval` if the phase needs an approval that is not recorded;
3. runs the command once, once per `target` (for example dev, test, stage), or once per
   production region (deploy, then health check), with `retries` and `timeout_seconds`;
4. runs every gate; a failing gate fails the phase;
5. saves `state.json` and appends to `events.jsonl`.

`prod_first` deploys the first region in `rollout.regions`. `rollout` deploys the rest in
waves: `"waves": [1, 2, 4]` means waves of 1, 2 and 4 regions, and the last size repeats if
regions remain. A failing region stops the run before the next wave starts.

### Run statuses and exit codes

| Status | Exit | Meaning | Next |
| --- | --- | --- | --- |
| `succeeded` | 0 | every phase finished | `report` |
| `awaiting_approval` | 3 | a phase needs a human | `approve` / `deny`, then `resume` |
| `paused` | 4 | stopped at a safe point | `resume` |
| `failed` | 1 | a non-production phase failed | fix, then `resume` (re-runs that phase only) |
| `halted` | 1 | a production phase failed, no rollback command | fix, then `resume` |
| `rolled_back` | 1 | production failed (or manual rollback) and was reverted | new run |
| `rollback_failed` | 1 | at least one region did not roll back | a human acts now; `rollback` retries |
| `denied` | 1 | an approval was denied | new run |

Bad config or an invalid request exits with 2.

### Resume

State is written atomically after every step. If the process crashes or a phase fails,
`releaseflow resume` skips finished phases and, inside a phase, finished targets and
regions. A lock file stops two processes from driving the same run.

## CLI

```
releaseflow init [path] [--team NAME]
releaseflow plan     [--config team.json] [--release R]
releaseflow run      [--config team.json] --release R [--dry-run] [--new]
releaseflow resume   [--config team.json]
releaseflow status   [--config team.json] [--json]
releaseflow approve  PHASE --by NAME [--note TEXT]
releaseflow deny     PHASE --by NAME [--reason TEXT]
releaseflow pause    [--config team.json]
releaseflow rollback --by NAME [--reason TEXT] [--dry-run]
releaseflow report   [--config team.json] [--json]
```

Every command takes `--config` (default `team.json`) and `--state-dir`.

## Skills

| Skill | What it does | CLI it calls |
| --- | --- | --- |
| `release-plan` | explains a release before it runs | `plan`, `run --dry-run`, `init` |
| `release-run` | starts or resumes, handles approval gates, explains failures | `status`, `run`, `resume`, `approve`, `deny`, `pause` |
| `release-status` | reports where a run stands | `status`, `status --json` |
| `release-rollback` | manual rollback after a human asks | `status`, `pause`, `rollback --dry-run`, `rollback` |
| `release-postmortem` | blameless report from the event log | `report`, `report --json` |

The skills tell the agent to record approvals and rollbacks only after a named human asks
for them in the chat. Open this repo in Claude Code and the skills are picked up from
`.claude/skills/`.

## Configuration (`team.json`)

```json
{
  "team": "my-team",
  "state_dir": ".releaseflow",
  "defaults": { "timeout_seconds": 600, "retries": 1, "retry_delay_seconds": 5 },
  "rollout": {
    "regions": ["region-a", "region-b", "region-c", "region-d"],
    "waves": [1, 2],
    "health_check": "./scripts/health.sh {region}",
    "health_retries": 2,
    "health_retry_delay_seconds": 10,
    "health_timeout_seconds": 120,
    "rollback": "./scripts/rollback.sh {release} {region}",
    "pause_after_each_wave": false
  },
  "phases": [
    { "name": "build", "command": "make build VERSION={release}",
      "gates": ["./scripts/check-artifacts.sh {release}"] },
    { "name": "deploy_lower_envs", "command": "./deploy.sh {release} {target}",
      "targets": ["dev", "test"] },
    { "name": "prod_first", "type": "prod_first", "approval": true,
      "command": "./deploy.sh {release} {region}" },
    { "name": "progressive_rollout", "type": "rollout", "approval": true,
      "command": "./deploy.sh {release} {region}" }
  ]
}
```

- Placeholders: `{release}`, `{team}`, `{phase}`, `{target}`, `{region}`, `{env}`. Other braces
  are left alone, so shell syntax still works. The same values are exported as
  `RELEASEFLOW_RELEASE`, `RELEASEFLOW_REGION` and so on, plus `RELEASEFLOW_ATTEMPT`.
- Commands run with the directory of `team.json` as the working directory.
- Phase keys: `name`, `type`, `command`, `description`, `enabled`, `targets`, `gates`,
  `approval`, `timeout_seconds`, `retries`, `retry_delay_seconds`.
- Validation is strict: unknown keys (such as a misspelled `"aproval"`) are errors.
- From Python you can register callables and reference them as `"py:<name>"` in any command,
  gate, health check or rollback. The tests use this.

## Layout

```
releaseflow/        engine.py (state machine), actions.py (run a step), config.py,
                    store.py (state + event log), report.py, cli.py
.claude/skills/     the five skills
examples/           team.json and fake_step.py
tests/              pytest suite (no network, about a second)
```

## A note on scope

This is a template inspired by the shape of real release processes: branch cut, freeze,
gated testing, canary, approvals and progressive regional rollout. It is not a deployment
tool. It has no integrations of its own; you plug in your own commands. Read the engine,
adapt it, and test it against your own process before trusting it with production.

## License

MIT
