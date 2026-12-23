"""Run one step: a shell command from config, or a registered Python callable.

Every step returns an :class:`Outcome` instead of raising, so the engine can
retry, log and decide what a failure means in one place.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

#: Placeholders substituted into commands. Any other ``{...}`` is left alone,
#: so shell syntax like ``${HOME}`` or ``awk '{print $1}'`` still works.
PLACEHOLDERS = ("release", "team", "phase", "target", "region", "env")
_PLACEHOLDER = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")

#: Prefix that marks a step as a registered Python callable: ``"py:build"``.
PY_PREFIX = "py:"

OUTPUT_TAIL = 2000


@dataclass
class StepContext:
    """What a step is acting on. Passed to Python callables."""

    team: str
    release: str
    phase: str
    target: str | None = None
    attempt: int = 1
    kind: str = "action"  # action | gate | health_check | rollback

    def variables(self) -> dict[str, str]:
        target = self.target or ""
        return {
            "release": self.release,
            "team": self.team,
            "phase": self.phase,
            "target": target,
            "region": target,
            "env": target,
        }


@dataclass
class Outcome:
    ok: bool
    reason: str = ""  # "", "exit 3", "timeout after 5s", "exception: ...", "returned False"
    output: str = ""
    timed_out: bool = False
    extra: dict = field(default_factory=dict)


def render(command: str, ctx: StepContext, *, keep_target: bool = False) -> str:
    """Substitute placeholders. ``keep_target`` leaves {target}/{region}/{env}
    in place, for showing a per-target command in a plan."""
    values = ctx.variables()
    keep = {"target", "region", "env"} if keep_target else set()
    return _PLACEHOLDER.sub(
        lambda m: m.group(0) if m.group(1) in keep else values[m.group(1)], command)


def is_callable_ref(spec: str) -> bool:
    return spec.startswith(PY_PREFIX)


def callable_name(spec: str) -> str:
    return spec[len(PY_PREFIX):]


def _tail(text: str) -> str:
    text = text or ""
    return text if len(text) <= OUTPUT_TAIL else "..." + text[-OUTPUT_TAIL:]


def run_command(command: str, ctx: StepContext, *, timeout: float, cwd: Path | None = None) -> Outcome:
    rendered = render(command, ctx)
    env = dict(os.environ)
    for key, value in ctx.variables().items():
        env[f"RELEASEFLOW_{key.upper()}"] = value
    env["RELEASEFLOW_ATTEMPT"] = str(ctx.attempt)
    popen_kwargs: dict = {}
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True  # so a timeout can kill the whole tree
    proc = subprocess.Popen(
        rendered, shell=True, cwd=str(cwd) if cwd else None, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
        **popen_kwargs,
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill(proc)
        out, _ = proc.communicate()
        return Outcome(False, f"timeout after {timeout:g}s", _tail(out), timed_out=True,
                       extra={"command": rendered})
    if proc.returncode != 0:
        return Outcome(False, f"exit {proc.returncode}", _tail(out), extra={"command": rendered})
    return Outcome(True, "", _tail(out), extra={"command": rendered})


def _kill(proc: subprocess.Popen) -> None:
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:  # pragma: no cover
            proc.kill()
    except (ProcessLookupError, PermissionError):  # pragma: no cover
        pass


def run_callable(fn: Callable[[StepContext], object], ctx: StepContext, *, timeout: float) -> Outcome:
    """Run ``fn(ctx)`` with a timeout.

    ``None`` or any truthy return is success; ``False`` or an exception is a
    failure. A ``BaseException`` that is not an ``Exception`` (``KeyboardInterrupt``,
    ``SystemExit``, a simulated crash) is re-raised so the process stops the
    way it would without releaseflow, leaving state resumable.

    Python cannot kill a thread, so a callable that times out keeps running in
    the background; the step is still recorded as failed.
    """
    box: dict = {}

    def target():
        try:
            box["value"] = fn(ctx)
        except BaseException as exc:  # noqa: BLE001 - re-raised or reported below
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True, name=f"releaseflow-{ctx.phase}")
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return Outcome(False, f"timeout after {timeout:g}s", timed_out=True)
    if "error" in box:
        exc = box["error"]
        if not isinstance(exc, Exception):
            raise exc
        return Outcome(False, f"exception: {type(exc).__name__}: {exc}")
    if box.get("value") is False:
        return Outcome(False, "returned False")
    return Outcome(True)
