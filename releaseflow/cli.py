"""releaseflow: a deterministic, resumable release state machine.

Commands: init, plan, run, resume, status, approve, deny, pause, rollback, report.

Exit codes: 0 succeeded (or plan / dry run), 1 failed / halted / rolled back /
denied, 2 bad config or request, 3 waiting for approval, 4 paused.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import ConfigError, load_config, starter_config
from .engine import ReleaseEngine, ReleaseError
from .report import format_summary, summarize

EXIT = {"succeeded": 0, "awaiting_approval": 3, "paused": 4}


def _exit_code(status: str) -> int:
    return EXIT.get(status, 1)


def _next_step(state: dict) -> str:
    status = state["status"]
    phase = state.get("current_phase")
    if status == "awaiting_approval":
        return (f"phase '{phase}' needs a human decision: "
                f"releaseflow approve {phase} --by <name>  (or deny), then releaseflow resume")
    if status == "paused":
        return "paused: releaseflow resume when ready"
    if status in ("failed", "halted"):
        return "fix the cause, then releaseflow resume (the failed phase re-runs; finished phases do not)"
    if status == "rolled_back":
        return "production was rolled back; investigate, then start a new run"
    if status == "denied":
        return "approval was denied; the run is over. Start a new run when ready"
    if status == "rollback_failed":
        return "ROLLBACK FAILED for at least one region: a human must intervene now"
    if status == "running":
        return "a process is driving this run, or it crashed: releaseflow resume to continue"
    return "done"


def format_status(state: dict, config) -> str:
    lines = [
        f"Run {state['run_id']}  team {state['team']}  release {state['release']}",
        f"Status: {state['status']}"
        + (f"  ({state['halt_reason']})" if state.get("halt_reason") else ""),
        "",
    ]
    total_regions = len(config.rollout.regions)
    for name in state["phase_order"]:
        ps = state["phases"][name]
        extra = []
        if ps["done_targets"]:
            extra.append(f"done: {', '.join(ps['done_targets'])}")
        if ps.get("attempts"):
            extra.append(f"attempts {ps['attempts']}")
        if ps.get("error"):
            extra.append(f"error: {ps['error']}")
        appr = state["approvals"].get(name)
        if appr:
            extra.append(f"{appr['decision']} by {appr['by']} at {appr['at']}")
        lines.append(f"  {name:<22} {ps['status']:<12} {'; '.join(extra)}")
    healthy = [r for name in state["phase_order"]
               for r in state["phases"][name]["done_targets"]
               if r in config.rollout.regions and r not in state["rolled_back_regions"]]
    lines.append("")
    lines.append(f"Production regions on this release and healthy: {len(healthy)}/{total_regions}")
    if state["rolled_back_regions"]:
        lines.append(f"Rolled back: {', '.join(state['rolled_back_regions'])}")
    lines.append(f"Next: {_next_step(state)}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="releaseflow", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default="team.json", help="path to team.json")
    common.add_argument("--state-dir", default=None,
                        help="where state.json and events.jsonl live "
                             "(default: state_dir in team.json, relative to it)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_init = sub.add_parser("init", help="write a starter team.json with the default 10 phases")
    p_init.add_argument("path", nargs="?", default="team.json")
    p_init.add_argument("--team", default="my-team")

    p_plan = sub.add_parser("plan", parents=[common], help="print the release plan")
    p_plan.add_argument("--release", default="<release>")

    p_run = sub.add_parser("run", parents=[common], help="start a release run")
    p_run.add_argument("--release", required=True, help="release identifier, e.g. 2026.12.1")
    p_run.add_argument("--dry-run", action="store_true", help="print the plan, execute nothing")
    p_run.add_argument("--new", action="store_true",
                       help="replace an unfinished run instead of refusing")

    sub.add_parser("resume", parents=[common], help="continue a paused, waiting, failed or crashed run")

    p_status = sub.add_parser("status", parents=[common], help="show where the run is")
    p_status.add_argument("--json", action="store_true")

    p_approve = sub.add_parser("approve", parents=[common], help="record a human approval")
    p_approve.add_argument("phase")
    p_approve.add_argument("--by", required=True, help="name of the human who approved")
    p_approve.add_argument("--note", default=None)

    p_deny = sub.add_parser("deny", parents=[common], help="record a human denial (ends the run)")
    p_deny.add_argument("phase")
    p_deny.add_argument("--by", required=True)
    p_deny.add_argument("--reason", default=None)

    sub.add_parser("pause", parents=[common], help="stop at the next safe point (between phases or waves)")

    p_rb = sub.add_parser("rollback", parents=[common],
                          help="roll back every production region this run touched")
    p_rb.add_argument("--by", required=True, help="name of the human who asked for the rollback")
    p_rb.add_argument("--reason", default=None)
    p_rb.add_argument("--dry-run", action="store_true",
                      help="list the regions that would be rolled back, execute nothing")

    p_report = sub.add_parser("report", parents=[common], help="summarize the event log")
    p_report.add_argument("--json", action="store_true")

    args = parser.parse_args(argv)

    if args.cmd == "init":
        path = Path(args.path)
        if path.exists():
            print(f"{path} already exists; not overwriting", file=sys.stderr)
            return 2
        path.write_text(json.dumps(starter_config(args.team), indent=2) + "\n")
        print(f"wrote {path} with the default 10 phases; replace the TODO commands")
        return 0

    try:
        config = load_config(args.config)
        engine = ReleaseEngine(config, state_dir=args.state_dir,
                               echo=lambda m: print(m, flush=True))
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        if args.cmd == "plan":
            print(engine.format_plan(args.release))
            return 0
        if args.cmd == "run" and args.dry_run:
            print(engine.dry_run(args.release))
            return 0
        if args.cmd in ("run", "resume"):
            state = engine.start(args.release, new=args.new) if args.cmd == "run" else engine.resume()
            print()
            print(format_status(state, config))
            return _exit_code(state["status"])
        if args.cmd == "status":
            state = engine.state()
            if state is None:
                print("no run yet")
                return 0
            print(json.dumps(state, indent=2) if args.json else format_status(state, config))
            return 0
        if args.cmd == "approve":
            engine.approve(args.phase, args.by, args.note)
            print(f"recorded approval of {args.phase} by {args.by}; run 'releaseflow resume' to continue")
            return 0
        if args.cmd == "deny":
            engine.deny(args.phase, args.by, args.reason)
            print(f"recorded denial of {args.phase} by {args.by}; the run is over")
            return 0
        if args.cmd == "pause":
            engine.pause()
            print("pause requested; the run stops at the next phase or wave boundary")
            return 0
        if args.cmd == "rollback":
            if args.dry_run:
                regions = engine.rollback_targets()
                print("would roll back (newest first): " + (", ".join(regions) or "nothing"))
                print("DRY RUN: no commands were executed and no state was written.")
                return 0
            state = engine.rollback(args.by, args.reason)
            print()
            print(format_status(state, config))
            return 0 if state["status"] == "rolled_back" else 1
        if args.cmd == "report":
            summary = summarize(engine.log.read())
            print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
            return 0
    except (ReleaseError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 2  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
