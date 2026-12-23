from __future__ import annotations

import json

import pytest

from releaseflow import ConfigError, ReleaseError, parse_config

from conftest import PHASES, make_raw


def approve_and_resume(engine, phase):
    engine.approve(phase, "alex")
    return engine.resume()


def run_to_end(engine):
    state = engine.start("1.0.0")
    while state["status"] == "awaiting_approval":
        state = approve_and_resume(engine, state["current_phase"])
    return state


# --------------------------------------------------------------- phase order
def test_phases_run_in_config_order(make_engine, recorder):
    engine = make_engine()
    state = run_to_end(engine)
    assert state["status"] == "succeeded"
    seen = []
    for phase, _ in recorder.steps():
        if phase not in seen:
            seen.append(phase)
    assert seen == PHASES
    assert all(state["phases"][p]["status"] == "succeeded" for p in PHASES)


def test_plan_lists_every_phase_and_wave(make_engine):
    text = make_engine().format_plan("1.0.0")
    positions = [text.index(f". {p}") for p in PHASES]
    assert positions == sorted(positions)
    assert "wave 1: r2" in text
    assert "wave 2: r3, r4" in text
    assert "wave 3: r5, r6" in text  # last wave size repeats


def test_disabled_phase_is_skipped(make_engine, recorder):
    raw = make_raw()
    raw["phases"][2]["enabled"] = False  # freeze
    run_to_end(make_engine(raw))
    assert "freeze" not in {p for p, _ in recorder.steps()}


# -------------------------------------------------------------------- gates
def test_gate_failure_stops_the_run(make_engine, recorder):
    recorder.fail.add(("gate:perf_test", None))
    engine = make_engine()
    state = engine.start("1.0.0")
    assert state["status"] == "failed"
    assert state["phases"]["perf_test"]["status"] == "failed"
    assert "gate failed" in state["phases"]["perf_test"]["error"]
    assert "deploy_dev" not in {p for p, _ in recorder.steps()}
    assert state["phases"]["deploy_dev"]["status"] == "pending"


def test_action_failure_respects_retries(make_engine, recorder):
    raw = make_raw()
    raw["phases"][3]["retries"] = 2  # build
    recorder.fail.add(("step:build", None))
    state = make_engine(raw).start("1.0.0")
    assert state["status"] == "failed"
    assert recorder.steps().count(("build", None)) == 3
    assert state["phases"]["build"]["attempts"] == 3


# ------------------------------------------------------------------- resume
def test_resume_continues_from_the_failed_phase(make_engine, recorder):
    recorder.fail.add(("step:build", None))
    engine = make_engine()
    assert engine.start("1.0.0")["status"] == "failed"
    before = list(recorder.steps())

    recorder.fail.clear()
    recorder.calls.clear()
    state = engine.resume()
    assert state["status"] == "awaiting_approval"
    assert state["current_phase"] == "canary"
    rerun = [p for p, _ in recorder.steps()]
    assert rerun[0] == "build"  # the failed phase re-runs ...
    assert not {"plan", "branch_cut", "freeze"} & set(rerun)  # ... finished ones do not
    assert ("plan", None) in before


def test_resume_after_crash_mid_phase(make_engine, recorder):
    class Crash(BaseException):
        pass

    raw = make_raw()
    raw["phases"][5]["targets"] = ["dev", "qa", "stage"]  # deploy_dev
    engine = make_engine(raw)

    def crashing(ctx):
        recorder.calls.append(("step", ctx.phase, ctx.target))
        if ctx.target == "qa":
            raise Crash()
        return True

    engine.actions["step"] = crashing
    with pytest.raises(Crash):
        engine.start("1.0.0")
    assert engine.state()["status"] == "running"
    assert engine.state()["phases"]["deploy_dev"]["done_targets"] == ["dev"]

    engine.actions["step"] = recorder.actions()["step"]
    recorder.calls.clear()
    state = engine.resume()
    assert state["status"] == "awaiting_approval"
    assert [t for p, t in recorder.steps() if p == "deploy_dev"] == ["qa", "stage"]


def test_resume_refuses_finished_or_missing_runs(make_engine):
    engine = make_engine()
    with pytest.raises(ReleaseError):
        engine.resume()
    run_to_end(engine)
    with pytest.raises(ReleaseError):
        engine.resume()


def test_start_refuses_to_clobber_unfinished_run(make_engine):
    engine = make_engine()
    engine.start("1.0.0")  # stops at canary approval
    with pytest.raises(ReleaseError):
        engine.start("1.0.1")
    assert engine.start("1.0.1", new=True)["release"] == "1.0.1"


# ----------------------------------------------------------------- approval
def test_approval_is_required_before_production(make_engine, recorder):
    engine = make_engine()
    state = engine.start("1.0.0")
    assert state["status"] == "awaiting_approval"
    assert state["current_phase"] == "canary"
    assert "canary" not in {p for p, _ in recorder.steps()}
    # resuming without a decision just waits again
    assert engine.resume()["status"] == "awaiting_approval"
    assert "canary" not in {p for p, _ in recorder.steps()}

    state = approve_and_resume(engine, "canary")
    assert ("canary", "r1") in recorder.steps()
    assert state["approvals"]["canary"]["by"] == "alex"
    assert state["current_phase"] == "rollout"


def test_approval_denied_ends_the_run(make_engine, recorder):
    engine = make_engine()
    engine.start("1.0.0")
    state = engine.deny("canary", "sam", "error budget spent")
    assert state["status"] == "denied"
    with pytest.raises(ReleaseError):
        engine.resume()
    assert "canary" not in {p for p, _ in recorder.steps()}


def test_approve_wrong_phase_or_without_name_is_rejected(make_engine):
    engine = make_engine()
    engine.start("1.0.0")
    with pytest.raises(ReleaseError):
        engine.approve("rollout", "alex")
    with pytest.raises(ReleaseError):
        engine.approve("canary", "  ")


# -------------------------------------------------------------------- waves
def test_waves_run_in_order(make_engine, recorder):
    run_to_end(make_engine())
    prod = [t for p, t in recorder.steps() if p in ("canary", "rollout")]
    assert prod == ["r1", "r2", "r3", "r4", "r5", "r6"]
    health = [t for kind, _, t in recorder.calls if kind == "health"]
    assert health == prod


def test_failing_wave_stops_later_waves_and_rolls_back(make_engine, recorder):
    recorder.fail.add(("health", "r3"))  # wave 2 = r3, r4
    engine = make_engine()
    state = run_to_end(engine)
    deployed = [t for p, t in recorder.steps() if p in ("canary", "rollout")]
    assert deployed == ["r1", "r2", "r3"]  # r4 and wave 3 never start
    assert state["status"] == "rolled_back"
    rolled = [t for kind, _, t in recorder.calls if kind == "rollback"]
    assert rolled == ["r3", "r2", "r1"]  # newest first


def test_failing_wave_without_rollback_halts_and_resumes(make_engine, recorder):
    raw = make_raw()
    raw["rollout"]["rollback"] = None
    recorder.fail.add(("health", "r3"))
    engine = make_engine(raw)
    state = run_to_end(engine)
    assert state["status"] == "halted"
    recorder.fail.clear()
    recorder.calls.clear()
    state = engine.resume()
    assert state["status"] == "succeeded"
    assert [t for p, t in recorder.steps()] == ["r3", "r4", "r5", "r6"]


def test_pause_after_each_wave(make_engine, recorder):
    raw = make_raw()
    raw["rollout"]["pause_after_each_wave"] = True
    engine = make_engine(raw)
    state = run_to_end(engine)
    assert state["status"] == "paused"
    pauses = 0
    while state["status"] == "paused":
        pauses += 1
        state = engine.resume()
    assert state["status"] == "succeeded"
    assert pauses == 2  # 3 waves, pause between each


# ----------------------------------------------------------------- rollback
def test_manual_rollback_after_success(make_engine, recorder):
    engine = make_engine()
    run_to_end(engine)
    assert engine.rollback_targets() == ["r6", "r5", "r4", "r3", "r2", "r1"]
    state = engine.rollback("alex", "bad data found after rollout")
    assert state["status"] == "rolled_back"
    assert state["rolled_back_regions"] == ["r6", "r5", "r4", "r3", "r2", "r1"]
    with pytest.raises(ReleaseError):
        engine.rollback("alex")  # nothing left


def test_manual_rollback_retries_only_failed_regions(make_engine, recorder):
    engine = make_engine()
    run_to_end(engine)
    recorder.fail.add(("rollback", "r2"))
    assert engine.rollback("alex")["status"] == "rollback_failed"
    recorder.fail.clear()
    recorder.calls.clear()
    assert engine.rollback("alex")["status"] == "rolled_back"
    assert [t for kind, _, t in recorder.calls if kind == "rollback"] == ["r2"]


def test_manual_rollback_needs_regions(make_engine):
    engine = make_engine()
    engine.start("1.0.0")  # nothing in production yet
    with pytest.raises(ReleaseError):
        engine.rollback("alex")


# ------------------------------------------------------------------ dry run
def test_dry_run_executes_nothing(make_engine, recorder, tmp_path):
    engine = make_engine()
    text = engine.dry_run("1.0.0")
    assert "DRY RUN" in text
    assert recorder.calls == []
    assert engine.state() is None
    assert not (tmp_path / ".releaseflow").exists()


# ---------------------------------------------------------------- event log
def test_event_log_is_written(make_engine, recorder):
    recorder.fail.add(("gate:perf_test", None))
    engine = make_engine()
    engine.start("1.0.0")
    lines = engine.log.path.read_text().splitlines()
    events = [json.loads(line) for line in lines]
    kinds = [e["event"] for e in events]
    assert kinds[0] == "run_started"
    assert kinds[-1] == "run_failed"
    assert "gate_failed" in kinds
    assert kinds.count("phase_finished") == 4  # plan, branch_cut, freeze, build
    assert len({e["run_id"] for e in events}) == 1
    assert all("ts" in e for e in events)


def test_event_log_survives_torn_line(make_engine):
    engine = make_engine()
    engine.start("1.0.0")
    with open(engine.log.path, "a") as fh:
        fh.write('{"truncated": ')
    assert engine.log.read()[-1]["event"] == "run_awaiting_approval"


# ------------------------------------------------------------------- config
def test_config_rejects_typos_and_bad_values():
    raw = make_raw()
    raw["phases"][0]["aproval"] = True
    raw["rollout"]["waves"] = [0]
    raw["state_dir"] = 5
    with pytest.raises(ConfigError) as info:
        parse_config(raw)
    text = str(info.value)
    assert "aproval" in text and "waves" in text and "state_dir" in text


def test_unregistered_python_action_is_a_config_error(tmp_path):
    from releaseflow import ReleaseEngine
    config = parse_config(make_raw(), base_dir=tmp_path)
    with pytest.raises(ConfigError):
        ReleaseEngine(config, actions={})
