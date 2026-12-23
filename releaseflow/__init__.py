"""releaseflow: a deterministic, resumable release state machine for agents.

The split of work:

* the state machine (this package) enforces order, gates, retries, timeouts,
  approvals, progressive rollout and rollback, and records every step;
* an agent (the Claude Code skills in ``.claude/skills``) decides when to
  start, asks humans at approval gates, explains failures and writes reports.

The agent can call the CLI, but it cannot skip a phase, bypass a gate or
approve on its own: those rules live in code, not in a prompt.
"""

from .actions import Outcome, StepContext
from .config import (
    DEFAULT_PHASES,
    ConfigError,
    PhaseConfig,
    ReleaseConfig,
    RolloutConfig,
    load_config,
    parse_config,
    starter_config,
)
from .engine import PlanStep, ReleaseEngine, ReleaseError
from .report import format_summary, summarize
from .store import RESUMABLE, TERMINAL, EventLog, StateStore

__all__ = [
    "DEFAULT_PHASES",
    "ConfigError",
    "EventLog",
    "Outcome",
    "PhaseConfig",
    "PlanStep",
    "RESUMABLE",
    "ReleaseConfig",
    "ReleaseEngine",
    "ReleaseError",
    "RolloutConfig",
    "StateStore",
    "StepContext",
    "TERMINAL",
    "format_summary",
    "load_config",
    "parse_config",
    "starter_config",
    "summarize",
]

__version__ = "0.1.0"
