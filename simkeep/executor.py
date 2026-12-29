"""Carry out a plan. Every destructive step re-checks, right before it runs,
that no simulator it touches is booted or named by a running process: a plan
can be minutes old by the time a runtime delete comes up."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import inventory, spares
from .planner import Action, Plan
from .state import State, log, state_dir


@dataclass
class Result:
    done: list[tuple[Action, str]] = field(default_factory=list)
    skipped: list[tuple[Action, str]] = field(default_factory=list)
    failed: list[tuple[Action, str]] = field(default_factory=list)
    waiting: list[Action] = field(default_factory=list)  # need an OK
    reclaim: dict[str, str] = field(default_factory=dict)  # build -> when
    forgotten: set[str] = field(default_factory=set)
    deleted: set[str] = field(default_factory=set)
    created: dict[str, str] = field(default_factory=dict)  # name -> udid


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def free_bytes() -> int:
    return shutil.disk_usage(Path.home()).free


class _Snapshot:
    """Booted states and running-process ids, refreshed when older than 15 s
    (hundreds of clone deletes would otherwise list every set each time)."""

    def __init__(self):
        self.taken = 0.0
        self.devices = []
        self.busy: set[str] = set()

    def get(self):
        if time.monotonic() - self.taken > 15:
            self.busy = inventory.busy_udids()
            self.devices = [d for name in inventory.SETS for d in inventory.devices(name)]
            self.taken = time.monotonic()
        return self.devices, self.busy

    def invalidate(self):
        self.taken = 0.0


_snapshot = _Snapshot()


def _in_use(udids: set[str]) -> str | None:
    devices, busy = _snapshot.get()
    for device in devices:
        if device.udid in udids and (device.booted or device.udid in busy):
            return f"{device.name} is {'booted' if device.booted else 'used by a running process'}"
    hit = udids & busy
    return f"{sorted(hit)[0]} is used by a running process" if hit else None


def _runtime_in_use(identifier: str) -> str | None:
    _snapshot.invalidate()
    devices, busy = _snapshot.get()
    for device in devices:
        if device.runtime_id == identifier and (device.booted or device.udid in busy):
            return f"{device.name} on it is in use"
    return None


def _create(args: dict) -> str:
    return inventory.simctl("create", args["name"], args["type"], args["runtime"]).stdout.strip()


def _delete(udid: str, device_set: str) -> None:
    inventory.simctl("delete", udid, device_set=device_set)


NOT_OFFERED = "is not available for download"


def start_download(versions: list[str], by_version: bool, xcodes: list[tuple[str | None, str]],
                   command=None, wait_seconds: float = 60, poll=0.5) -> str:
    """Start the first of `versions` (newest first) that an installed Xcode downloads,
    in its own process (several GB; a session hook has a time limit). Each Xcode has
    its own downloader: xcodebuild says within seconds whether it offers a version.
    `xcodes` is [(developer dir or None for the selected one, Xcode build)]; a refusal
    is recorded per Xcode build and never asked of that Xcode again."""
    known = State.load().not_offered
    refused: dict[str, list[str]] = {}
    try:
        for version in versions:
            for developer_dir, build in xcodes:
                if version in known.get(build, []):
                    continue
                argv = (command or _download_command)(version, by_version)
                env = dict(os.environ, DEVELOPER_DIR=developer_dir) if developer_dir else None
                log_path = state_dir() / f"download-{version}.log"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_bytes(b"")
                with log_path.open("ab") as log_file:
                    process = subprocess.Popen(argv, stdout=log_file, stderr=subprocess.STDOUT,
                                               stdin=subprocess.DEVNULL, start_new_session=True, env=env)
                deadline = time.monotonic() + wait_seconds
                while time.monotonic() < deadline:
                    text = log_path.read_text(errors="replace")
                    if NOT_OFFERED in text:
                        refused.setdefault(build, []).append(version)
                        break
                    if "Downloading" in text or "Downloaded" in text:
                        return f"started iOS {version} with Xcode {build} (log {log_path})"
                    if process.poll() is not None:
                        raise RuntimeError(f"xcodebuild (Xcode {build}) stopped: {text.strip()[-300:]}")
                    time.sleep(poll)
                else:
                    return f"started iOS {version} with Xcode {build}, no progress yet (log {log_path})"
        raise SkipAction("no installed Xcode downloads " + ", ".join(f"iOS {v}" for v in versions))
    finally:
        if refused:
            def note(state: State) -> None:
                for build, versions_refused in refused.items():
                    seen = state.not_offered.setdefault(build, [])
                    seen.extend(v for v in versions_refused if v not in seen)
            State.update(note)
            log("not-offered", refused=refused)


def _download_command(version: str, by_version: bool) -> list[str]:
    command = ["xcodebuild", "-downloadPlatform", "iOS"]
    return command + (["-buildVersion", version] if by_version else [])


def run_action(action: Action, plan: Plan, result: Result) -> str:
    args = action.args
    kind = action.kind
    if kind == "device_create":
        udid = _create(args)
        result.created[args["name"]] = udid
        return udid
    if kind == "device_rename":
        inventory.simctl("rename", args["udid"], args["name"])
        return "renamed"
    if kind == "device_shutdown":
        if args["udid"] in inventory.busy_udids():
            raise SkipAction(f"{args['name']} is used by a running process")
        inventory.simctl("shutdown", args["udid"], check=False)
        _snapshot.invalidate()
        return "shut down"
    if kind == "device_delete":
        if args.get("shutdown"):
            # A throwaway left booted: only a running process keeps it.
            if args["udid"] in inventory.busy_udids():
                raise SkipAction(f"{args['name']} is used by a running process")
            inventory.simctl("shutdown", args["udid"], check=False)
            _snapshot.invalidate()
        why = _in_use({args["udid"]})
        if why:
            raise SkipAction(why)
        if args.get("spare"):
            taken = []
            State.update(lambda state: taken.append(state.spares.pop(args["udid"], None)))
            if taken == [None]:
                raise SkipAction("handed out since")
        _delete(args["udid"], args["set"])
        result.deleted.add(args["udid"])
        return "deleted"
    if kind == "device_return":
        if args["udid"] in inventory.busy_udids():
            raise SkipAction(f"{args['name']} is used by a running process")
        if State.load().ephemeral.get(args["udid"], {}).get("created") != args["created"]:
            raise SkipAction("returned or handed out since")
        if args.get("shutdown"):
            inventory.simctl("shutdown", args["udid"], check=False)
        _snapshot.invalidate()
        why = _in_use({args["udid"]})
        if why:
            raise SkipAction(why)
        return f"now {spares.give_back(args['udid'])}"
    if kind == "device_move":
        _snapshot.invalidate()
        why = _in_use({args["old"]})
        if why:
            raise SkipAction(why)
        udid = _create(args)
        _delete(args["old"], "default")
        result.deleted.add(args["old"])
        return f"new {udid}"
    if kind == "dir_remove":
        path = Path(args["path"]).resolve()
        if inventory.CLONES.resolve() not in path.parents:
            raise SkipAction(f"refusing to remove {path}: not under {inventory.CLONES}")
        if _in_use({path.name}):
            raise SkipAction("in use")
        shutil.rmtree(path)
        return "removed"
    if kind == "runtime_delete":
        runtime = next((r for r in inventory.runtimes() if r.image_id == args["image_id"]), None)
        if runtime is None:
            raise SkipAction("no longer installed")
        if runtime.active:
            why = _runtime_in_use(runtime.identifier)
            if why:
                raise SkipAction(why)
        proc = inventory.simctl("runtime", "delete", args["image_id"], check=False)
        text = (proc.stdout + proc.stderr).strip()
        if proc.returncode == 0:
            return "deleted"
        if proc.returncode == 30 or "did not reclaim" in text:
            # The runtime is gone but its image stayed: `simctl runtime
            # scan-and-mount` brings it back under a new id some minutes
            # later, and the next run deletes it again.
            result.reclaim[args["build"]] = _now()
            return "removed; its image stays until the next run reclaims it"
        if proc.returncode == 24 or "Attempting to delete" in text:
            return "a delete is already in progress"
        raise RuntimeError(text or f"simctl exit {proc.returncode}")
    if kind == "runtime_reclaim":
        inventory.simctl("runtime", "scan-and-mount", check=False)
        return "asked simctl to re-register; the next run deletes what comes back"
    if kind == "forget_reclaim":
        result.forgotten.add(args["build"])
        return "forgotten"
    if kind == "runtime_download":
        xcodes = [tuple(x) for x in args.get("xcodes") or []] or [(None, args.get("xcode_build") or "")]
        return start_download(args.get("versions") or [args["version"]], bool(args.get("catalog")), xcodes)
    raise RuntimeError(f"unknown action kind {kind}")


class SkipAction(Exception):
    pass


def execute(plan: Plan, approved: set[str] | None, approve_all: bool,
            xcode_build: str | None, live_udids: set[str] | None = None, echo=print) -> Result:
    result = Result()
    for action in plan.actions:
        if action.needs_approval and not (approve_all or action.id in (approved or set())):
            result.waiting.append(action)
            continue
        try:
            outcome = run_action(action, plan, result)
        except SkipAction as skip:
            result.skipped.append((action, str(skip)))
            log("skipped", id=action.id, summary=action.summary, why=str(skip))
            echo(f"  · skipped  {action.summary}: {skip}")
            continue
        except (subprocess.CalledProcessError, RuntimeError, OSError) as error:
            detail = getattr(error, "stderr", None) or str(error)
            result.failed.append((action, detail.strip()))
            log("failed", id=action.id, summary=action.summary, error=detail.strip())
            echo(f"  ✗ failed   {action.summary}: {detail.strip()[:200]}")
            continue
        result.done.append((action, outcome))
        log("done", id=action.id, kind=action.kind, summary=action.summary, reason=action.reason,
            outcome=outcome, args=action.args)
        echo(f"  ✓ {action.summary}  ({outcome})")

    def record(state: State) -> None:
        for udid in list(state.ephemeral):
            gone = live_udids is not None and udid not in live_udids and udid not in result.created.values()
            if udid in result.deleted or gone:
                state.ephemeral.pop(udid, None)
        for udid in list(state.spares):
            if udid in result.deleted or (live_udids is not None and udid not in live_udids):
                state.spares.pop(udid, None)
        state.pending_reclaim.update(result.reclaim)
        for build in result.forgotten:
            state.pending_reclaim.pop(build, None)
        state.pending_approval = [
            {"id": a.id, "summary": a.summary, "reason": a.reason} for a in result.waiting
        ]
        if xcode_build:
            state.xcode_seen = xcode_build
        state.last_run = _now()

    State.update(record)
    return result
