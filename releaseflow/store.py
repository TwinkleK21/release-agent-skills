"""Durable run state (one JSON file) and the append-only event log (JSONL).

State is rewritten atomically (write to a temp file, then ``os.replace``)
after every step, so a crash at any point leaves either the previous state or
the new one on disk, never half a file. The event log is only ever appended to.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

#: Run statuses. ``resume`` is allowed from RESUMABLE; TERMINAL runs are finished.
RESUMABLE = ("running", "paused", "awaiting_approval", "failed", "halted")
TERMINAL = ("succeeded", "rolled_back", "rollback_failed", "denied")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class StateStore:
    def __init__(self, state_dir: str | Path):
        self.dir = Path(state_dir)
        self.path = self.dir / "state.json"
        self.pause_path = self.dir / "PAUSE"
        self.lock_path = self.dir / "lock"

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text())

    def save(self, state: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        state["updated_at"] = now_iso()
        tmp = self.path.with_suffix(".json.tmp")
        with open(tmp, "w") as fh:
            json.dump(state, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    # pause marker -------------------------------------------------------
    def request_pause(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        self.pause_path.write_text(now_iso())

    def pause_requested(self) -> bool:
        return self.pause_path.exists()

    def clear_pause(self) -> None:
        if self.pause_path.exists():
            self.pause_path.unlink()

    # single-runner lock --------------------------------------------------
    def acquire_lock(self) -> None:
        """Refuse to drive a run another live process is already driving."""
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                pid = int(self.lock_path.read_text().strip() or 0)
            except (ValueError, OSError):
                pid = 0
            if pid and pid != os.getpid() and _alive(pid):
                raise RuntimeError(f"another releaseflow process (pid {pid}) is driving this run")
            self.lock_path.unlink(missing_ok=True)  # stale lock from a crashed run
            fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w") as fh:
            fh.write(str(os.getpid()))

    def release_lock(self) -> None:
        self.lock_path.unlink(missing_ok=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # pragma: no cover
        return True
    return True


class EventLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def append(self, event: str, *, run_id: str, phase: str | None = None,
               target: str | None = None, **detail: Any) -> dict[str, Any]:
        record: dict[str, Any] = {"ts": now_iso(), "t": time.time(), "run_id": run_id, "event": event}
        if phase is not None:
            record["phase"] = phase
        if target is not None:
            record["target"] = target
        record.update({k: v for k, v in detail.items() if v is not None})
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return record

    def read(self, run_id: str | None = None) -> list[dict[str, Any]]:
        return list(self.iter(run_id))

    def iter(self, run_id: str | None = None) -> Iterator[dict[str, Any]]:
        if not self.path.exists():
            return
        with open(self.path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a torn final line after a hard crash
                if run_id is None or record.get("run_id") == run_id:
                    yield record
