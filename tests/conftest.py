"""Shared fixtures.

Most engine tests use registered Python callables (``py:step``) so they run
in milliseconds and record exactly what was executed. The CLI tests use
``examples/fake_step.py`` through real subprocesses.
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import pytest

from releaseflow import ReleaseEngine, parse_config

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"

PHASES = ["plan", "branch_cut", "freeze", "build", "perf_test",
          "deploy_dev", "health_check", "canary", "integration_tests", "rollout"]


class Recorder:
    """Python actions that log every call and fail on demand."""

    def __init__(self):
        self.calls: list[tuple[str, str, str | None]] = []
        self.fail: set[tuple[str, str | None]] = set()  # (kind:phase or kind, target)

    def _make(self, kind: str):
        def action(ctx):
            self.calls.append((kind, ctx.phase, ctx.target))
            if (f"{kind}:{ctx.phase}", ctx.target) in self.fail or (kind, ctx.target) in self.fail:
                return False
            return True
        return action

    def actions(self) -> dict:
        return {k: self._make(k) for k in ("step", "gate", "health", "rollback")}

    def steps(self) -> list[tuple[str, str | None]]:
        return [(phase, target) for kind, phase, target in self.calls if kind == "step"]


def make_raw(**overrides) -> dict:
    phases = []
    for name in PHASES:
        p: dict = {"name": name, "command": "py:step"}
        if name == "perf_test":
            p["gates"] = ["py:gate"]
        if name == "canary":
            p["type"] = "prod_first"
            p["approval"] = True
        if name == "rollout":
            p["type"] = "rollout"
            p["approval"] = True
        phases.append(p)
    raw = {
        "team": "demo",
        "defaults": {"timeout_seconds": 10, "retries": 0, "retry_delay_seconds": 0},
        "rollout": {
            "regions": ["r1", "r2", "r3", "r4", "r5", "r6"],
            "waves": [1, 2],
            "health_check": "py:health",
            "health_retries": 0,
            "health_retry_delay_seconds": 0,
            "rollback": "py:rollback",
        },
        "phases": phases,
    }
    raw.update(overrides)
    return raw


@pytest.fixture
def recorder():
    return Recorder()


@pytest.fixture
def make_engine(tmp_path, recorder):
    def factory(raw: dict | None = None) -> ReleaseEngine:
        config = parse_config(raw or make_raw(), base_dir=tmp_path)
        return ReleaseEngine(config, actions=recorder.actions(), sleep=lambda _s: None)
    return factory


@pytest.fixture
def example_dir(tmp_path) -> Path:
    """A copy of examples/ with python3 replaced by this interpreter and no delays."""
    dest = tmp_path / "example"
    dest.mkdir()
    shutil.copy(EXAMPLES / "fake_step.py", dest / "fake_step.py")
    raw = json.loads((EXAMPLES / "team.json").read_text())
    exe = f'"{sys.executable}"'
    raw["defaults"]["retry_delay_seconds"] = 0
    raw["rollout"]["health_retry_delay_seconds"] = 0
    for key in ("health_check", "rollback"):
        raw["rollout"][key] = raw["rollout"][key].replace("python3", exe)
    for p in raw["phases"]:
        p["command"] = p["command"].replace("python3", exe)
        p["gates"] = [g.replace("python3", exe) for g in p.get("gates", [])]
    (dest / "team.json").write_text(json.dumps(raw, indent=2))
    return dest
