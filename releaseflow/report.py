"""Turn the event log into facts for a release report.

This is deliberately mechanical: counts, durations, failures, approvals,
rollbacks. Interpreting them (what went wrong, what to change) is the job of
the ``release-postmortem`` skill, which reads this output.
"""

from __future__ import annotations

from typing import Any


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    if not events:
        return {"run_id": None, "events": 0}
    run_id = events[-1]["run_id"]
    events = [e for e in events if e["run_id"] == run_id]
    start = next((e for e in events if e["event"] == "run_started"), events[0])
    end_events = {"run_succeeded", "run_failed", "run_halted", "run_rolled_back",
                  "run_rollback_failed", "run_denied", "run_paused", "run_awaiting_approval"}
    last_end = next((e for e in reversed(events) if e["event"] in end_events), None)

    phases: dict[str, dict[str, Any]] = {}
    for e in events:
        name = e.get("phase")
        if not name:
            continue
        p = phases.setdefault(name, {"status": "pending", "seconds": None,
                                     "failed_attempts": 0, "gates_passed": 0})
        kind = e["event"]
        if kind == "phase_started":
            p["status"] = "in_progress"
        elif kind == "phase_finished":
            p["status"] = "succeeded"
            p["seconds"] = e.get("seconds")
        elif kind == "phase_failed":
            p["status"] = "failed"
            p["error"] = e.get("reason")
        elif kind.endswith("_attempt_failed"):
            p["failed_attempts"] += 1
        elif kind == "gate_passed":
            p["gates_passed"] += 1

    def pick(kind: str, *keys: str) -> list[dict[str, Any]]:
        return [{k: e.get(k) for k in keys if e.get(k) is not None}
                for e in events if e["event"] == kind]

    return {
        "run_id": run_id,
        "release": start.get("release"),
        "team": start.get("team"),
        "started": start.get("ts"),
        "last_update": events[-1].get("ts"),
        "wall_seconds": round(events[-1].get("t", 0) - start.get("t", 0), 3),
        "outcome": last_end["event"].removeprefix("run_") if last_end else "running",
        "halt_reason": last_end.get("reason") if last_end else None,
        "phases": phases,
        "regions_healthy": [e["target"] for e in events if e["event"] == "region_healthy"],
        "health_check_failures": pick("health_check_failed", "phase", "target", "reason"),
        "gate_failures": pick("gate_failed", "phase", "gate", "reason"),
        "approvals": pick("approval_granted", "phase", "by", "ts", "note")
                     + pick("approval_denied", "phase", "by", "ts", "note"),
        "rolled_back": [e["target"] for e in events if e["event"] == "region_rolled_back"],
        "rollback_failures": pick("rollback_failed", "target", "reason"),
        "pauses": sum(1 for e in events if e["event"] == "run_paused"),
        "resumes": sum(1 for e in events if e["event"] == "run_resumed"),
        "events": len(events),
    }


def format_summary(s: dict[str, Any]) -> str:
    if not s.get("run_id"):
        return "no events recorded"
    lines = [
        f"Run {s['run_id']}  team {s['team']}  release {s['release']}",
        f"Outcome: {s['outcome']}" + (f"  ({s['halt_reason']})" if s.get("halt_reason") else ""),
        f"Wall time: {s['wall_seconds']}s over {s['events']} events, "
        f"{s['pauses']} pause(s), {s['resumes']} resume(s)",
        "",
        "Phases:",
    ]
    for name, p in s["phases"].items():
        extra = []
        if p.get("seconds") is not None:
            extra.append(f"{p['seconds']}s")
        if p["failed_attempts"]:
            extra.append(f"{p['failed_attempts']} failed attempt(s)")
        if p.get("error"):
            extra.append(p["error"])
        lines.append(f"  {name:<22} {p['status']:<12} {'; '.join(extra)}")
    if s["approvals"]:
        lines.append("Approvals:")
        for a in s["approvals"]:
            lines.append(f"  {a.get('phase')}: by {a.get('by')} at {a.get('ts')}"
                         + (f" ({a['note']})" if a.get("note") else ""))
    lines.append(f"Healthy regions: {', '.join(s['regions_healthy']) or 'none'}")
    for h in s["health_check_failures"]:
        lines.append(f"Health check failed: {h.get('target')} ({h.get('reason')})")
    for g in s["gate_failures"]:
        lines.append(f"Gate failed in {g.get('phase')}: {g.get('gate')} ({g.get('reason')})")
    if s["rolled_back"]:
        lines.append(f"Rolled back: {', '.join(s['rolled_back'])}")
    for r in s["rollback_failures"]:
        lines.append(f"ROLLBACK FAILED: {r.get('target')} ({r.get('reason')})")
    return "\n".join(lines)
