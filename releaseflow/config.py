"""Load and validate ``team.json``.

A team adopts releaseflow by writing one config file. Nothing in the engine
is team-specific: phases, commands, gates, approvals, regions and wave sizes
all come from here. Validation is strict (unknown keys are errors) so a typo
like ``"aproval": true`` fails loudly instead of silently skipping a gate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PHASE_TYPES = ("command", "prod_first", "rollout")

#: The default 10-phase release, as written by ``releaseflow init``.
DEFAULT_PHASES = (
    "preflight",
    "branch_cut",
    "code_freeze",
    "build",
    "perf_test",
    "deploy_lower_envs",
    "integration_tests",
    "canary",
    "prod_first",
    "progressive_rollout",
)

_NAME = re.compile(r"^[a-z][a-z0-9_\-]*$")

_TOP_KEYS = {"team", "description", "state_dir", "defaults", "phases", "rollout"}
_DEFAULT_KEYS = {"timeout_seconds", "retries", "retry_delay_seconds"}
_PHASE_KEYS = {
    "name", "type", "description", "enabled", "command", "targets", "gates",
    "approval", "timeout_seconds", "retries", "retry_delay_seconds",
}
_ROLLOUT_KEYS = {
    "regions", "waves", "health_check", "health_retries",
    "health_retry_delay_seconds", "health_timeout_seconds", "rollback",
    "pause_after_each_wave",
}


class ConfigError(ValueError):
    """team.json is invalid. ``errors`` lists every problem found."""

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("invalid team config:\n  - " + "\n  - ".join(self.errors))


@dataclass
class PhaseConfig:
    name: str
    type: str = "command"
    command: str | None = None
    description: str = ""
    enabled: bool = True
    targets: list[str] = field(default_factory=list)
    gates: list[str] = field(default_factory=list)
    approval: bool = False
    timeout_seconds: float = 600.0
    retries: int = 0
    retry_delay_seconds: float = 5.0


@dataclass
class RolloutConfig:
    regions: list[str] = field(default_factory=list)
    waves: list[int] = field(default_factory=lambda: [1])
    health_check: str | None = None
    health_retries: int = 2
    health_retry_delay_seconds: float = 10.0
    health_timeout_seconds: float = 120.0
    rollback: str | None = None
    pause_after_each_wave: bool = False


@dataclass
class ReleaseConfig:
    team: str
    phases: list[PhaseConfig]
    rollout: RolloutConfig = field(default_factory=RolloutConfig)
    description: str = ""
    state_dir: str = ".releaseflow"
    base_dir: Path = field(default_factory=Path.cwd)

    @property
    def enabled_phases(self) -> list[PhaseConfig]:
        return [p for p in self.phases if p.enabled]

    def phase(self, name: str) -> PhaseConfig:
        for p in self.phases:
            if p.name == name:
                return p
        raise KeyError(name)

    @property
    def has_prod_first(self) -> bool:
        return any(p.type == "prod_first" for p in self.enabled_phases)

    @property
    def first_region(self) -> str | None:
        return self.rollout.regions[0] if self.has_prod_first and self.rollout.regions else None

    def wave_plan(self) -> list[list[str]]:
        """Regions left after the first production cell, split into waves.

        ``waves`` lists wave sizes; once the list runs out, the last size
        repeats until every region is covered. ``[1, 2, 4]`` over 7 regions
        gives waves of 1, 2 and 4.
        """
        regions = list(self.rollout.regions)
        if self.has_prod_first:
            regions = regions[1:]
        sizes = self.rollout.waves or [1]
        waves, i = [], 0
        while regions:
            size = sizes[i] if i < len(sizes) else sizes[-1]
            waves.append(regions[:size])
            regions = regions[size:]
            i += 1
        return waves

    def phase_names(self) -> list[str]:
        return [p.name for p in self.enabled_phases]

    def resolve_state_dir(self, override: str | Path | None = None) -> Path:
        path = Path(override) if override else Path(self.state_dir)
        return path if path.is_absolute() else self.base_dir / path


def load_config(path: str | Path) -> ReleaseConfig:
    path = Path(path)
    try:
        raw = json.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError([f"config file not found: {path}"]) from None
    except json.JSONDecodeError as exc:
        raise ConfigError([f"{path} is not valid JSON: {exc}"]) from None
    return parse_config(raw, base_dir=path.resolve().parent)


def _num(errors, where, value, *, minimum, integer=False, strict=False):
    ok_type = isinstance(value, int) if integer else isinstance(value, (int, float))
    if isinstance(value, bool) or not ok_type:
        errors.append(f"{where} must be {'an integer' if integer else 'a number'}")
        return False
    if (value <= minimum) if strict else (value < minimum):
        errors.append(f"{where} must be {'>' if strict else '>='} {minimum}")
        return False
    return True


def _str_list(errors, where, value) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        errors.append(f"{where} must be a list of non-empty strings")
        return []
    return list(value)


def parse_config(raw: Any, base_dir: str | Path | None = None) -> ReleaseConfig:
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise ConfigError(["top level must be a JSON object"])

    for key in sorted(set(raw) - _TOP_KEYS):
        errors.append(f"unknown top-level key {key!r}")

    team = raw.get("team")
    if not isinstance(team, str) or not team.strip():
        errors.append("'team' must be a non-empty string")
        team = ""

    defaults = {"timeout_seconds": 600.0, "retries": 0, "retry_delay_seconds": 5.0}
    raw_defaults = raw.get("defaults", {})
    if not isinstance(raw_defaults, dict):
        errors.append("'defaults' must be an object")
        raw_defaults = {}
    for key in sorted(set(raw_defaults) - _DEFAULT_KEYS):
        errors.append(f"unknown key {key!r} in defaults")
    for key in _DEFAULT_KEYS & set(raw_defaults):
        if _num(errors, f"defaults.{key}", raw_defaults[key],
                minimum=0, integer=(key == "retries"), strict=(key == "timeout_seconds")):
            defaults[key] = raw_defaults[key]

    for key in ("state_dir", "description"):
        if key in raw and not isinstance(raw[key], str):
            errors.append(f"'{key}' must be a string")
    if isinstance(raw.get("state_dir"), str) and not raw["state_dir"].strip():
        errors.append("'state_dir' must not be empty")

    # rollout section
    rollout = RolloutConfig()
    raw_rollout = raw.get("rollout", {})
    if not isinstance(raw_rollout, dict):
        errors.append("'rollout' must be an object")
        raw_rollout = {}
    for key in sorted(set(raw_rollout) - _ROLLOUT_KEYS):
        errors.append(f"unknown key {key!r} in rollout")
    if "regions" in raw_rollout:
        rollout.regions = _str_list(errors, "rollout.regions", raw_rollout["regions"])
        dupes = sorted({r for r in rollout.regions if rollout.regions.count(r) > 1})
        if dupes:
            errors.append(f"rollout.regions has duplicates: {', '.join(dupes)}")
    if "waves" in raw_rollout:
        waves = raw_rollout["waves"]
        if (not isinstance(waves, list) or not waves
                or not all(isinstance(w, int) and not isinstance(w, bool) and w > 0 for w in waves)):
            errors.append("rollout.waves must be a non-empty list of positive integers")
        else:
            rollout.waves = list(waves)
    for key in ("health_check", "rollback"):
        if key in raw_rollout:
            value = raw_rollout[key]
            if value is not None and (not isinstance(value, str) or not value.strip()):
                errors.append(f"rollout.{key} must be a non-empty string or null")
            else:
                setattr(rollout, key, value)
    if "health_retries" in raw_rollout and _num(
            errors, "rollout.health_retries", raw_rollout["health_retries"], minimum=0, integer=True):
        rollout.health_retries = raw_rollout["health_retries"]
    if "health_retry_delay_seconds" in raw_rollout and _num(
            errors, "rollout.health_retry_delay_seconds",
            raw_rollout["health_retry_delay_seconds"], minimum=0):
        rollout.health_retry_delay_seconds = raw_rollout["health_retry_delay_seconds"]
    if "health_timeout_seconds" in raw_rollout and _num(
            errors, "rollout.health_timeout_seconds",
            raw_rollout["health_timeout_seconds"], minimum=0, strict=True):
        rollout.health_timeout_seconds = raw_rollout["health_timeout_seconds"]
    if "pause_after_each_wave" in raw_rollout:
        if not isinstance(raw_rollout["pause_after_each_wave"], bool):
            errors.append("rollout.pause_after_each_wave must be true or false")
        else:
            rollout.pause_after_each_wave = raw_rollout["pause_after_each_wave"]

    # phases
    phases: list[PhaseConfig] = []
    raw_phases = raw.get("phases")
    if not isinstance(raw_phases, list) or not raw_phases:
        errors.append("'phases' must be a non-empty list")
        raw_phases = []
    seen: set[str] = set()
    for i, rp in enumerate(raw_phases):
        where = f"phases[{i}]"
        if not isinstance(rp, dict):
            errors.append(f"{where} must be an object")
            continue
        name = rp.get("name")
        if not isinstance(name, str) or not _NAME.match(name):
            errors.append(f"{where}.name must be lowercase letters, digits, '_' or '-'")
            name = f"<phase {i}>"
        elif name in seen:
            errors.append(f"duplicate phase name {name!r}")
        seen.add(name)
        where = f"phase {name!r}"
        for key in sorted(set(rp) - _PHASE_KEYS):
            errors.append(f"unknown key {key!r} in {where}")

        phase = PhaseConfig(
            name=name,
            timeout_seconds=defaults["timeout_seconds"],
            retries=defaults["retries"],
            retry_delay_seconds=defaults["retry_delay_seconds"],
        )
        ptype = rp.get("type", "command")
        if ptype not in PHASE_TYPES:
            errors.append(f"{where}: type must be one of {', '.join(PHASE_TYPES)}")
        phase.type = ptype
        for key in ("enabled", "approval"):
            if key in rp:
                if not isinstance(rp[key], bool):
                    errors.append(f"{where}: {key} must be true or false")
                else:
                    setattr(phase, key, rp[key])
        if "description" in rp:
            if not isinstance(rp["description"], str):
                errors.append(f"{where}: description must be a string")
            else:
                phase.description = rp["description"]
        command = rp.get("command")
        if command is not None and (not isinstance(command, str) or not command.strip()):
            errors.append(f"{where}: command must be a non-empty string")
            command = None
        phase.command = command
        if phase.enabled and command is None:
            errors.append(f"{where}: command is required for an enabled phase")
        if "targets" in rp:
            phase.targets = _str_list(errors, f"{where}.targets", rp["targets"])
            if phase.targets and ptype != "command":
                errors.append(f"{where}: targets only apply to type 'command' "
                              "(production regions come from rollout.regions)")
        if "gates" in rp:
            phase.gates = _str_list(errors, f"{where}.gates", rp["gates"])
        if "timeout_seconds" in rp and _num(errors, f"{where}.timeout_seconds",
                                            rp["timeout_seconds"], minimum=0, strict=True):
            phase.timeout_seconds = rp["timeout_seconds"]
        if "retries" in rp and _num(errors, f"{where}.retries", rp["retries"],
                                    minimum=0, integer=True):
            phase.retries = rp["retries"]
        if "retry_delay_seconds" in rp and _num(errors, f"{where}.retry_delay_seconds",
                                                rp["retry_delay_seconds"], minimum=0):
            phase.retry_delay_seconds = rp["retry_delay_seconds"]
        phases.append(phase)

    enabled = [p for p in phases if p.enabled]
    if phases and not enabled:
        errors.append("at least one phase must be enabled")
    for ptype in ("prod_first", "rollout"):
        if sum(1 for p in phases if p.type == ptype) > 1:
            errors.append(f"only one phase may have type {ptype!r}")
    types = [p.type for p in enabled]
    if "prod_first" in types and "rollout" in types and types.index("prod_first") > types.index("rollout"):
        errors.append("the prod_first phase must come before the rollout phase")
    if "prod_first" in types or "rollout" in types:
        needed = 2 if ("prod_first" in types and "rollout" in types) else 1
        if len(rollout.regions) < needed:
            errors.append(f"rollout.regions needs at least {needed} region(s) "
                          "for the enabled production phases")

    if errors:
        raise ConfigError(errors)
    return ReleaseConfig(
        team=team,
        phases=phases,
        rollout=rollout,
        description=raw.get("description", ""),
        state_dir=raw.get("state_dir", ".releaseflow"),
        base_dir=Path(base_dir) if base_dir else Path.cwd(),
    )


def starter_config(team: str = "my-team") -> dict:
    """The default 10-phase config written by ``releaseflow init``."""
    phases: list[dict] = []
    for name in DEFAULT_PHASES:
        entry: dict[str, Any] = {"name": name, "command": f"echo TODO {name} {{release}}"}
        if name == "deploy_lower_envs":
            entry["targets"] = ["dev", "test", "stage"]
            entry["command"] = "echo TODO deploy {release} to {target}"
        if name == "prod_first":
            entry.update(type="prod_first", approval=True,
                         command="echo TODO deploy {release} to {region}")
        if name == "progressive_rollout":
            entry.update(type="rollout", approval=True,
                         command="echo TODO deploy {release} to {region}")
        phases.append(entry)
    return {
        "team": team,
        "defaults": {"timeout_seconds": 900, "retries": 1, "retry_delay_seconds": 30},
        "rollout": {
            "regions": ["region-a", "region-b", "region-c", "region-d"],
            "waves": [1, 2],
            "health_check": "echo TODO health check {region}",
            "rollback": "echo TODO roll back {region}",
        },
        "phases": phases,
    }
