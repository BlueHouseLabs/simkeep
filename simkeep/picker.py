"""Which device a throwaway simulator gets: a device type name, a role, or a
random entry from a pool (`simkeep sim new --fuzz`)."""

from __future__ import annotations

import random

from .model import DeviceType, Inventory, Runtime
from .planner import pick_role, resolve, types_on
from .rules import DEFAULT_POOLS, ROLES

__all__ = ["DEFAULT_POOLS", "choose", "new_seed", "parse_entry", "resolve_target"]


def parse_entry(text: str) -> tuple[str, str | None]:
    """"smallest-phone@18" -> ("smallest-phone", "18"); no "@": no runtime."""
    name, at, runtime = text.rpartition("@")
    if not at:
        return text.strip(), None
    return name.strip(), runtime.strip() or None


def new_seed() -> int:
    return random.SystemRandom().randrange(1, 1_000_000)


def choose(entries: tuple[str, ...] | list[str], seed: int) -> str:
    return random.Random(seed).choice(list(entries))


def resolve_target(target: str, runtime_spec: str | None, inv: Inventory,
                   kept: set[str]) -> tuple[DeviceType, Runtime, str | None]:
    """A role or a device type name on a kept runtime (latest when none is given).
    Returns the device type, the runtime and the role (None for a device name).
    Raises LookupError with a message for the user."""
    spec = runtime_spec or "latest"
    if target in ROLES:
        base = resolve(spec, inv, kept)
        if base is None:
            raise LookupError(f"no kept runtime matches '{spec}'")
        devicetype = pick_role(target, types_on(base, inv, kept)[1])
        if devicetype is None:
            raise LookupError(f"no device fits '{target}' on {base.label}")
        role = target
    else:
        devicetype = inv.type_named(target)
        if devicetype is None:
            raise LookupError(f"no device type or role named '{target}'")
        role = None
    runtime = resolve(spec, inv, kept, devicetype.identifier)
    if runtime is None:
        raise LookupError(f"no kept runtime matches '{spec}' for {devicetype.name}")
    return devicetype, runtime, role
