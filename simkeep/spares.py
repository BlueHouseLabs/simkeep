"""Returned throwaway simulators, erased and kept for the next `simkeep sim new`.

A simulator's udid survives an erase and a rename, and tools remember a simulator by
its udid (the Claude app's "Always allow" is one): handing the same few out again keeps
what was remembered. An erased simulator takes about 20 MB."""

from __future__ import annotations

import subprocess
from datetime import datetime, timezone

from . import inventory
from .model import EPHEMERAL_PREFIX, Inventory, short_model
from .state import State


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def free_name(base: str, taken: set[str]) -> str:
    name, n = base, 2
    while name in taken:
        name, n = f"{base} #{n}", n + 1
    return name


def pick(state: State, inv: Inventory, type_id: str, runtime_id: str, skip: set[str] = frozenset()) -> str | None:
    """The spare to hand out: the same model and runtime, shut down and unused. The
    oldest simulator first, so the same few are used again and again."""
    fits = [
        d for d in inv.devices
        if d.set == "default" and d.udid in state.spares and d.udid not in skip and d.available
        and d.type_id == type_id and d.runtime_id == runtime_id and not inv.in_use(d)
    ]
    if not fits:
        return None
    return min(fits, key=lambda d: (state.spares[d.udid].get("first", ""), d.udid)).udid


def claim(inv: Inventory, type_id: str, runtime_id: str, name: str, owner: str) -> str | None:
    """Take a spare for `owner`, erased again and renamed; None when none fits. The
    record moves under the state lock, so two sessions never get the same one."""
    tried: set[str] = set()
    while True:
        taken: list[str] = []

        def take(state: State) -> None:
            udid = pick(state, inv, type_id, runtime_id, tried)
            if udid is None:
                return
            info = state.spares.pop(udid)
            now = _now()
            state.ephemeral[udid] = {"owner": owner, "created": now, "name": name, "first": info.get("first", now)}
            taken.append(udid)
        State.update(take)
        if not taken:
            return None
        udid = taken[0]
        try:
            # Erased when it was returned; again in case someone ran something on it since.
            inventory.simctl("erase", udid)
            inventory.simctl("rename", udid, name)
            return udid
        except subprocess.CalledProcessError:
            # Booted or deleted behind our back: forget it and try the next.
            tried.add(udid)
            State.update(lambda state: state.ephemeral.pop(udid, None))


def give_back(udid: str) -> str:
    """Shut down, erase and rename a throwaway, and record it as a spare. Returns its new name."""
    devices = inventory.devices("default")
    device = next(d for d in devices if d.udid == udid)
    inventory.simctl("shutdown", udid, check=False)
    inventory.simctl("erase", udid)
    devicetype = inventory.devicetypes().get(device.type_id)
    model = short_model(devicetype.name) if devicetype else "?"
    name = free_name(f"{EPHEMERAL_PREFIX}spare ({model})", {d.name for d in devices if d.udid != udid})
    inventory.simctl("rename", udid, name)

    def record(state: State) -> None:
        info = state.ephemeral.pop(udid, {})
        now = _now()
        state.spares[udid] = {"returned": now, "first": info.get("first") or info.get("created") or now}
    State.update(record)
    return name
