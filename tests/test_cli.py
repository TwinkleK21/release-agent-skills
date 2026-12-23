"""CLI smoke tests against examples/fake_step.py (real subprocesses, no network)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from releaseflow.cli import main

from conftest import ROOT


def cli(example_dir, *args):
    return main([args[0], "-c", str(example_dir / "team.json"), *args[1:]])


def test_plan_and_dry_run(example_dir, capsys):
    assert cli(example_dir, "plan", "--release", "9.9.9") == 0
    out = capsys.readouterr().out
    assert "progressive_rollout" in out and "wave 3:" in out

    assert cli(example_dir, "run", "--release", "9.9.9", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert not (example_dir / ".releaseflow").exists()


def test_full_release_through_cli(example_dir, capsys):
    assert cli(example_dir, "status") == 0
    assert "no run yet" in capsys.readouterr().out

    assert cli(example_dir, "run", "--release", "1.2.3") == 3  # waiting for approval
    assert cli(example_dir, "approve", "prod_first", "--by", "alex") == 0
    assert cli(example_dir, "resume") == 3
    assert cli(example_dir, "approve", "progressive_rollout", "--by", "alex") == 0
    assert cli(example_dir, "resume") == 0
    capsys.readouterr()

    assert cli(example_dir, "status", "--json") == 0
    state = json.loads(capsys.readouterr().out)
    assert state["status"] == "succeeded"
    assert len(state["touched_regions"]) == 8

    assert cli(example_dir, "report") == 0
    assert "Outcome: succeeded" in capsys.readouterr().out

    assert cli(example_dir, "rollback", "--by", "alex", "--dry-run") == 0
    assert "fic-apac-1a" in capsys.readouterr().out
    assert cli(example_dir, "rollback", "--by", "alex", "--reason", "drill") == 0
    assert "Status: rolled_back" in capsys.readouterr().out


def test_gate_failure_then_resume(example_dir, capsys, monkeypatch):
    monkeypatch.setenv("FAIL_STEP", "check-p99-under-budget")
    assert cli(example_dir, "run", "--release", "1.2.3") == 1
    assert "perf_test failed" in capsys.readouterr().out
    monkeypatch.delenv("FAIL_STEP")
    assert cli(example_dir, "resume") == 3
    out = capsys.readouterr().out
    assert "[preflight]" not in out  # finished phases are not re-run
    assert "[perf_test] done" in out


def test_bad_requests_exit_2(example_dir, tmp_path, capsys):
    assert main(["status", "-c", str(tmp_path / "missing.json")]) == 2
    assert cli(example_dir, "resume") == 2
    assert cli(example_dir, "approve", "prod_first", "--by", "alex") == 2


def test_module_entry_point_runs():
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    proc = subprocess.run([sys.executable, "-m", "releaseflow", "--help"],
                          capture_output=True, text=True, env=env, timeout=30)
    assert proc.returncode == 0
    for cmd in ("plan", "run", "resume", "status", "rollback"):
        assert cmd in proc.stdout


def test_init_writes_a_valid_ten_phase_config(tmp_path, capsys):
    path = tmp_path / "team.json"
    assert main(["init", str(path), "--team", "demo"]) == 0
    assert main(["init", str(path)]) == 2  # never overwrites
    from releaseflow import load_config
    assert len(load_config(path).enabled_phases) == 10
