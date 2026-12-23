"""The release state machine.

Phases run strictly in config order. For each phase the engine:

1. stops if a pause was requested,
2. stops and waits if the phase needs a human approval that is not recorded,
3. runs the action (once, per target, or per production region in waves),
   retrying on failure up to ``retries`` times, each attempt bounded by
   ``timeout_seconds``,
4. runs every gate; any failing gate fails the phase,
5. saves state and appends to the event log.

State is saved after every step, so ``resume`` after a crash picks up at the
first phase (and the first target inside it) that did not finish. Completed
phases are never run again.

A failure in a production phase (``prod_first`` or ``rollout``) halts the run
and, if ``rollout.rollback`` is set, rolls back every production region that
was touched, newest first. ``rollback()`` does the same on request, for a
problem found later.
"""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from .actions import (
    Outcome,
    StepContext,
    callable_name,
    is_callable_ref,
    render,
    run_callable,
    run_command,
)
from .config import ConfigError, PhaseConfig, ReleaseConfig
from .store import RESUMABLE, TERMINAL, EventLog, StateStore, now_iso

Action = Callable[[StepContext], object]


class ReleaseError(RuntimeError):
    """A request the current run state does not allow (e.g. resume a finished run)."""


class _PhaseFailed(Exception):
    def __init__(self, reason: str, target: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.target = target


@dataclass
class PlanStep:
    index: int
    phase: PhaseConfig
    targets: list[str] | None  # None means "run once"
    waves: list[list[str]] | None = None


class ReleaseEngine:
    """Drive one team's release from ``ReleaseConfig``.

    ``actions`` maps names to Python callables, referenced from config as
    ``"py:<name>"`` in ``command``, ``gates``, ``rollout.health_check`` or
    ``rollout.rollback``. ``sleep`` is injectable so tests never wait.
    """

    def __init__(self, config: ReleaseConfig, *, state_dir: str | Path | None = None,
                 actions: dict[str, Action] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 echo: Callable[[str], None] | None = None):
        self.config = config
        self.actions = dict(actions or {})
        self.sleep = sleep
        self.echo = echo or (lambda _msg: None)
        self.store = StateStore(config.resolve_state_dir(state_dir))
        self.log = EventLog(self.store.dir / "events.jsonl")
        self._check_callable_refs()

    # ------------------------------------------------------------------ plan
    def _check_callable_refs(self) -> None:
        refs = []
        for p in self.config.enabled_phases:
            refs.append(p.command or "")
            refs.extend(p.gates)
        refs.extend([self.config.rollout.health_check or "", self.config.rollout.rollback or ""])
        missing = sorted({callable_name(r) for r in refs
                          if r and is_callable_ref(r) and callable_name(r) not in self.actions})
        if missing:
            raise ConfigError([f"config references unregistered Python action(s): {', '.join(missing)}"])

    def plan(self) -> list[PlanStep]:
        steps = []
        for i, phase in enumerate(self.config.enabled_phases, 1):
            if phase.type == "prod_first":
                steps.append(PlanStep(i, phase, [self.config.rollout.regions[0]]))
            elif phase.type == "rollout":
                waves = self.config.wave_plan()
                steps.append(PlanStep(i, phase, [r for w in waves for r in w], waves))
            else:
                steps.append(PlanStep(i, phase, list(phase.targets) or None))
        return steps

    def format_plan(self, release: str = "<release>") -> str:
        cfg = self.config
        disabled = [p.name for p in cfg.phases if not p.enabled]
        lines = [
            f"Release plan for team '{cfg.team}', release {release}",
            f"{len(cfg.enabled_phases)} phases, {len(cfg.rollout.regions)} production regions"
            + (f", disabled: {', '.join(disabled)}" if disabled else ""),
            "",
        ]
        for step in self.plan():
            p = step.phase
            flags = []
            if p.approval:
                flags.append("APPROVAL")
            flags.append(f"timeout {p.timeout_seconds:g}s")
            flags.append(f"retries {p.retries}")
            lines.append(f"{step.index:>2}. {p.name}  [{', '.join(flags)}]")
            ctx = StepContext(cfg.team, release, p.name)
            lines.append(f"      run:    {self._describe(p.command, ctx)}")
            if step.waves is not None:
                for n, wave in enumerate(step.waves, 1):
                    lines.append(f"      wave {n}: {', '.join(wave)}")
            elif step.targets:
                label = "region:" if p.type == "prod_first" else "targets:"
                lines.append(f"      {label:<7} {', '.join(step.targets)}")
            if p.type in ("prod_first", "rollout"):
                if cfg.rollout.health_check:
                    lines.append(f"      health: {self._describe(cfg.rollout.health_check, ctx)}"
                                 f" (per region, {cfg.rollout.health_retries} retries)")
            for gate in p.gates:
                lines.append(f"      gate:   {self._describe(gate, ctx)}")
        lines.append("")
        rb = cfg.rollout.rollback
        if cfg.has_prod_first or any(p.type == "rollout" for p in cfg.enabled_phases):
            lines.append("On production failure: halt"
                         + (f", then roll back touched regions newest first: {rb}" if rb else
                            " (no rollback command configured)"))
        return "\n".join(lines)

    @staticmethod
    def _describe(spec: str | None, ctx: StepContext) -> str:
        if not spec:
            return "-"
        if is_callable_ref(spec):
            return f"python callable {callable_name(spec)!r}"
        return render(spec, ctx, keep_target=ctx.target is None)

    # ----------------------------------------------------------------- state
    def dry_run(self, release: str) -> str:
        """The plan for ``release``. Executes nothing and writes no state."""
        return self.format_plan(release) + "\n\nDRY RUN: no commands were executed and no state was written."

    def state(self) -> dict[str, Any] | None:
        return self.store.load()

    def _new_state(self, release: str) -> dict[str, Any]:
        return {
            "run_id": f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{uuid.uuid4().hex[:6]}",
            "team": self.config.team,
            "release": release,
            "status": "running",
            "created_at": now_iso(),
            "phase_order": self.config.phase_names(),
            "current_phase": None,
            "phases": {
                name: {"status": "pending", "attempts": 0, "done_targets": []}
                for name in self.config.phase_names()
            },
            "approvals": {},
            "touched_regions": [],
            "rolled_back_regions": [],
            "halt_reason": None,
        }

    def _emit(self, state: dict, event: str, **kw: Any) -> None:
        self.log.append(event, run_id=state["run_id"], **kw)

    def _save(self, state: dict) -> None:
        self.store.save(state)

    # --------------------------------------------------------------- control
    def start(self, release: str, *, new: bool = False) -> dict[str, Any]:
        """Start a new run of ``release``.

        Refuses if an unfinished run exists, unless ``new=True`` (the old
        state is replaced; its events stay in the log).
        """
        if not release or not release.strip():
            raise ReleaseError("a release identifier is required")
        # Take the lock before touching state, so a second process can never
        # overwrite the state of a run that is being driven right now.
        with self._locked():
            existing = self.store.load()
            if existing and existing.get("status") not in TERMINAL and not new:
                raise ReleaseError(
                    f"run {existing['run_id']} is {existing['status']}; "
                    "use 'resume', or start over with --new")
            self.store.clear_pause()
            state = self._new_state(release)
            self._save(state)
            self._emit(state, "run_started", release=release, team=self.config.team,
                       phases=state["phase_order"])
            return self._drive_locked(state)

    def resume(self) -> dict[str, Any]:
        with self._locked():
            return self._resume_locked()

    def _resume_locked(self) -> dict[str, Any]:
        state = self.store.load()
        if state is None:
            raise ReleaseError("no run to resume; start one with 'run'")
        if state["status"] not in RESUMABLE:
            raise ReleaseError(f"run {state['run_id']} is {state['status']} and cannot be resumed")
        if state["phase_order"] != self.config.phase_names():
            raise ReleaseError(
                "the enabled phases in team.json changed since this run started "
                f"({state['phase_order']} -> {self.config.phase_names()}); "
                "finish or abandon the run before changing phases")
        self.store.clear_pause()
        previous = state["status"]
        state["status"] = "running"
        state["halt_reason"] = None
        self._save(state)
        self._emit(state, "run_resumed", previous_status=previous)
        return self._drive_locked(state)

    def pause(self) -> None:
        """Ask the running (or next) drive to stop at the next safe point."""
        self.store.request_pause()
        state = self.store.load()
        if state:
            self._emit(state, "pause_requested")

    def approve(self, phase: str, by: str, note: str | None = None) -> dict[str, Any]:
        return self._decide(phase, by, "approved", note)

    def deny(self, phase: str, by: str, reason: str | None = None) -> dict[str, Any]:
        state = self._decide(phase, by, "denied", reason)
        return self._stop(state, "denied", f"approval for {phase} denied by {by}", phase=phase)

    def _decide(self, phase: str, by: str, decision: str, note: str | None) -> dict[str, Any]:
        if not by or not by.strip():
            raise ReleaseError("an approver name is required (--by)")
        state = self.store.load()
        if state is None:
            raise ReleaseError("no run in progress")
        if state["status"] != "awaiting_approval" or state.get("current_phase") != phase:
            waiting = state.get("current_phase") if state["status"] == "awaiting_approval" else None
            raise ReleaseError(
                f"phase {phase!r} is not waiting for approval"
                + (f" (waiting: {waiting!r})" if waiting else f" (run is {state['status']})"))
        record = {"decision": decision, "by": by, "at": now_iso()}
        if note:
            record["note"] = note
        state["approvals"][phase] = record
        self._save(state)
        self._emit(state, "approval_granted" if decision == "approved" else "approval_denied",
                   phase=phase, by=by, note=note)
        return state

    def rollback_targets(self) -> list[str]:
        """Production regions a manual rollback would revert, newest first."""
        state = self.store.load()
        if state is None:
            return []
        return [r for r in reversed(state["touched_regions"])
                if r not in state["rolled_back_regions"]]

    def rollback(self, by: str, reason: str | None = None) -> dict[str, Any]:
        """Manually roll back every production region this run touched.

        Allowed from any status, including ``succeeded`` (a problem found
        after rollout) and ``rollback_failed`` (retry the regions that did not
        roll back). Refuses while another process is driving the run.
        """
        if not by or not by.strip():
            raise ReleaseError("a name is required for a manual rollback (--by)")
        if not self.config.rollout.rollback:
            raise ReleaseError("rollout.rollback is not set in team.json; nothing can roll back")
        with self._locked():
            state = self.store.load()
            if state is None:
                raise ReleaseError("no run to roll back")
            if not self.rollback_targets():
                raise ReleaseError(f"run {state['run_id']} has no production regions to roll back")
            self._emit(state, "rollback_requested", by=by, reason=reason)
            ok = self._rollback(state, state.get("current_phase"), self._rollback_timeout())
            why = f"manual rollback by {by}" + (f": {reason}" if reason else "")
            return self._stop(state, "rolled_back" if ok else "rollback_failed", why)

    def _rollback_timeout(self) -> float:
        prod = [p for p in self.config.enabled_phases if p.type in ("prod_first", "rollout")]
        return max((p.timeout_seconds for p in prod), default=600.0)

    # ----------------------------------------------------------------- drive
    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.store.acquire_lock()
        try:
            yield
        finally:
            self.store.release_lock()

    def _stop(self, state: dict, status: str, reason: str | None = None, **kw: Any) -> dict:
        state["status"] = status
        state["halt_reason"] = reason
        self._save(state)
        self._emit(state, f"run_{status}", reason=reason, **kw)
        return state

    def _drive_locked(self, state: dict) -> dict[str, Any]:
        for phase in self.config.enabled_phases:
            ps = state["phases"][phase.name]
            if ps["status"] == "succeeded":
                continue
            if self.store.pause_requested():
                return self._stop(state, "paused", "pause requested", phase=phase.name)
            state["current_phase"] = phase.name

            if phase.approval:
                approval = state["approvals"].get(phase.name)
                if approval is None:
                    self.echo(f"[{phase.name}] waiting for human approval")
                    self._emit(state, "approval_requested", phase=phase.name)
                    return self._stop(state, "awaiting_approval",
                                      f"{phase.name} needs approval", phase=phase.name)
                if approval["decision"] != "approved":
                    return self._stop(state, "denied", f"approval for {phase.name} denied")

            ps["status"] = "in_progress"
            ps.setdefault("started_at", now_iso())
            self._save(state)
            self._emit(state, "phase_started", phase=phase.name)
            self.echo(f"[{phase.name}] started")
            t0 = time.monotonic()
            try:
                paused = self._run_phase(state, phase)
                if paused:
                    return self._stop(state, "paused", f"paused after a wave of {phase.name}",
                                      phase=phase.name)
                for gate in phase.gates:
                    self._gate(state, phase, gate)
            except _PhaseFailed as exc:
                return self._fail(state, phase, exc)
            ps["status"] = "succeeded"
            ps["finished_at"] = now_iso()
            ps.pop("error", None)
            self._save(state)
            self._emit(state, "phase_finished", phase=phase.name,
                       seconds=round(time.monotonic() - t0, 3))
            self.echo(f"[{phase.name}] done")

        state["current_phase"] = None
        return self._stop(state, "succeeded")

    def _fail(self, state: dict, phase: PhaseConfig, exc: _PhaseFailed) -> dict:
        ps = state["phases"][phase.name]
        ps["status"] = "failed"
        ps["error"] = exc.reason
        self._save(state)
        self._emit(state, "phase_failed", phase=phase.name, target=exc.target, reason=exc.reason)
        self.echo(f"[{phase.name}] FAILED: {exc.reason}")
        reason = f"{phase.name} failed: {exc.reason}"
        if phase.type not in ("prod_first", "rollout"):
            return self._stop(state, "failed", reason, phase=phase.name)
        if not self.config.rollout.rollback:
            return self._stop(state, "halted", reason, phase=phase.name)
        ok = self._rollback(state, phase.name, phase.timeout_seconds)
        return self._stop(state, "rolled_back" if ok else "rollback_failed", reason,
                          phase=phase.name)

    # ---------------------------------------------------------------- phases
    def _run_phase(self, state: dict, phase: PhaseConfig) -> bool:
        """Run the phase's action. Returns True if the run should pause here."""
        ps = state["phases"][phase.name]
        if phase.type == "command":
            if not phase.targets:
                self._step(state, phase, None)
                return False
            for target in phase.targets:
                if target in ps["done_targets"]:
                    continue
                self._step(state, phase, target)
                ps["done_targets"].append(target)
                self._save(state)
            return False

        if phase.type == "prod_first":
            waves = [[self.config.rollout.regions[0]]]
        else:
            waves = self.config.wave_plan()
        for n, wave in enumerate(waves, 1):
            todo = [r for r in wave if r not in ps["done_targets"]]
            if not todo:
                continue
            if self.store.pause_requested():
                return True
            self._emit(state, "wave_started", phase=phase.name, wave=n, regions=wave)
            for region in todo:
                self._deploy_region(state, phase, region)
            self._emit(state, "wave_finished", phase=phase.name, wave=n, regions=wave)
            last = n == len(waves)
            if phase.type == "rollout" and self.config.rollout.pause_after_each_wave and not last:
                self.store.request_pause()
                return True
        return False

    def _deploy_region(self, state: dict, phase: PhaseConfig, region: str) -> None:
        ps = state["phases"][phase.name]
        if region not in state["touched_regions"]:
            state["touched_regions"].append(region)
            self._save(state)
        self._step(state, phase, region)
        if self.config.rollout.health_check:
            self._health(state, phase, region)
        ps["done_targets"].append(region)
        self._save(state)
        self._emit(state, "region_healthy", phase=phase.name, target=region)
        self.echo(f"[{phase.name}] {region} healthy")

    def _invoke(self, spec: str, ctx: StepContext, timeout: float) -> Outcome:
        if is_callable_ref(spec):
            return run_callable(self.actions[callable_name(spec)], ctx, timeout=timeout)
        return run_command(spec, ctx, timeout=timeout, cwd=self.config.base_dir)

    def _attempts(self, state: dict, phase: PhaseConfig, spec: str, target: str | None, *,
                  kind: str, retries: int, delay: float, timeout: float) -> Outcome:
        outcome = Outcome(False, "not run")
        for attempt in range(1, retries + 2):
            ctx = StepContext(self.config.team, state["release"], phase.name, target, attempt, kind)
            if kind == "action":
                state["phases"][phase.name]["attempts"] += 1
                self._save(state)
            outcome = self._invoke(spec, ctx, timeout)
            if outcome.ok:
                return outcome
            self._emit(state, f"{kind}_attempt_failed", phase=phase.name, target=target,
                       attempt=attempt, reason=outcome.reason, output=outcome.output or None)
            if attempt <= retries and delay:
                self.sleep(delay)
        return outcome

    def _step(self, state: dict, phase: PhaseConfig, target: str | None) -> None:
        assert phase.command is not None
        outcome = self._attempts(state, phase, phase.command, target, kind="action",
                                 retries=phase.retries, delay=phase.retry_delay_seconds,
                                 timeout=phase.timeout_seconds)
        if not outcome.ok:
            where = f" on {target}" if target else ""
            raise _PhaseFailed(f"action{where} failed after {phase.retries + 1} attempt(s): "
                               f"{outcome.reason}", target)
        self._emit(state, "step_succeeded", phase=phase.name, target=target)

    def _health(self, state: dict, phase: PhaseConfig, region: str) -> None:
        r = self.config.rollout
        assert r.health_check is not None
        outcome = self._attempts(state, phase, r.health_check, region, kind="health_check",
                                 retries=r.health_retries, delay=r.health_retry_delay_seconds,
                                 timeout=r.health_timeout_seconds)
        if not outcome.ok:
            self._emit(state, "health_check_failed", phase=phase.name, target=region,
                       reason=outcome.reason)
            raise _PhaseFailed(f"health check failed on {region}: {outcome.reason}", region)

    def _gate(self, state: dict, phase: PhaseConfig, gate: str) -> None:
        ctx = StepContext(self.config.team, state["release"], phase.name, None, 1, "gate")
        outcome = self._invoke(gate, ctx, phase.timeout_seconds)
        label = self._describe(gate, ctx)
        if not outcome.ok:
            self._emit(state, "gate_failed", phase=phase.name, gate=label,
                       reason=outcome.reason, output=outcome.output or None)
            raise _PhaseFailed(f"gate failed ({label}): {outcome.reason}")
        self._emit(state, "gate_passed", phase=phase.name, gate=label)

    def _rollback(self, state: dict, phase_name: str | None, timeout: float) -> bool:
        spec = self.config.rollout.rollback
        assert spec is not None
        regions = [r for r in reversed(state["touched_regions"])
                   if r not in state["rolled_back_regions"]]
        self._emit(state, "rollback_started", phase=phase_name, regions=regions)
        self.echo(f"rolling back {len(regions)} region(s): {', '.join(regions)}")
        all_ok = True
        for region in regions:
            ctx = StepContext(self.config.team, state["release"], phase_name or "rollback",
                              region, 1, "rollback")
            outcome = self._invoke(spec, ctx, timeout)
            if outcome.ok:
                state["rolled_back_regions"].append(region)
                self._save(state)
                self._emit(state, "region_rolled_back", phase=phase_name, target=region)
            else:
                all_ok = False
                self._emit(state, "rollback_failed", phase=phase_name, target=region,
                           reason=outcome.reason, output=outcome.output or None)
        self._emit(state, "rollback_finished", phase=phase_name, ok=all_ok)
        return all_ok
