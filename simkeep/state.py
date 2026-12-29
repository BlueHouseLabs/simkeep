"""simkeep's own records: throwaway-simulator owners, runtimes waiting to be
reclaimed, the last run's pending approvals, and the deletion log."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def state_dir() -> Path:
    return Path(os.environ.get("SIMKEEP_STATE", Path.home() / ".local" / "state" / "simkeep"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class State:
    def __init__(self, data: dict | None = None):
        data = data or {}
        # udid -> {"owner": path, "created": iso, "name": str}
        self.ephemeral: dict[str, dict] = data.get("ephemeral", {})
        # returned throwaways, erased and kept for the next `sim new`:
        # udid -> {"returned": iso, "first": iso it was first made}
        self.spares: dict[str, dict] = data.get("spares", {})
        # runtime build -> iso time a delete left its image behind (simctl error 30)
        self.pending_reclaim: dict[str, str] = data.get("pending_reclaim", {})
        # the last plan's actions that wait for an OK: [{"id", "summary", "reason"}]
        self.pending_approval: list[dict] = data.get("pending_approval", [])
        self.xcode_seen: str | None = data.get("xcode_seen")
        self.last_run: str | None = data.get("last_run")
        # project -> {minimum iOS: last built (iso)}, from built apps (projects.py)
        self.projects: dict[str, dict[str, str]] = data.get("projects", {})
        self.watching_since: str | None = data.get("watching_since")  # first project record
        self.min_ios_keep_until: str | None = data.get("min_ios_keep_until")
        self.min_ios_advice: str | None = data.get("min_ios_advice")  # the last run's suggestion
        self.advice_notified: str | None = data.get("advice_notified")
        # Xcode build -> iOS versions its xcodebuild said it does not download
        self.not_offered: dict[str, list[str]] = data.get("not_offered", {})
        self.by_hand: list[str] = data.get("by_hand", [])  # runtimes only Xcode's window installs
        self.by_hand_notified: list[str] = data.get("by_hand_notified", [])

    def to_dict(self) -> dict:
        return {
            "ephemeral": self.ephemeral,
            "spares": self.spares,
            "pending_reclaim": self.pending_reclaim,
            "pending_approval": self.pending_approval,
            "xcode_seen": self.xcode_seen,
            "last_run": self.last_run,
            "projects": self.projects,
            "watching_since": self.watching_since,
            "min_ios_keep_until": self.min_ios_keep_until,
            "min_ios_advice": self.min_ios_advice,
            "advice_notified": self.advice_notified,
            "not_offered": self.not_offered,
            "by_hand": self.by_hand,
            "by_hand_notified": self.by_hand_notified,
        }

    @classmethod
    def load(cls) -> "State":
        path = state_dir() / "state.json"
        if not path.exists():
            return cls()
        return cls(json.loads(path.read_text()))

    def save(self) -> None:
        directory = state_dir()
        directory.mkdir(parents=True, exist_ok=True)
        tmp = directory / "state.json.tmp"
        tmp.write_text(json.dumps(self.to_dict(), indent=2, sort_keys=True) + "\n")
        tmp.replace(directory / "state.json")

    @classmethod
    def update(cls, change) -> "State":
        """Load, change and save under a short lock, so `sim new` during a
        long `apply` and the apply itself never overwrite each other."""
        directory = state_dir()
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "state.lock").open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            state = cls.load()
            change(state)
            state.save()
            return state


def log(event: str, **fields) -> None:
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    line = {"time": _now(), "event": event, **fields}
    with (directory / "simkeep.log").open("a") as handle:
        handle.write(json.dumps(line, sort_keys=True) + "\n")


@contextmanager
def run_lock():
    """One simkeep run at a time (the hook and the daily job can overlap).
    Yields False when another run holds the lock."""
    directory = state_dir()
    directory.mkdir(parents=True, exist_ok=True)
    handle = (directory / "lock").open("w")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        handle.close()
