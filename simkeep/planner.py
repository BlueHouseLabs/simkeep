"""Rules + inventory -> the actions that bring this Mac in line. Pure: no simctl,
no clock, no filesystem except through what is passed in.

Every action is automatic unless it would lose something you made or used:
moving a permanent simulator to a new runtime, deleting a runtime that still
hosts one of your simulators, downloading a runtime.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .model import (
    CatalogEntry,
    EPHEMERAL_PREFIX,
    LEGACY_EPHEMERAL_PREFIXES,
    LEGACY_ROLE_PREFIXES,
    ROLE_PREFIX,
    Device,
    DeviceType,
    Inventory,
    Runtime,
    parse_version,
    short_model,
    version_label,
    ios_range,
)
from .rules import ROLE_TITLES, Permanent, Rules
from .state import State

ORDER = {
    "runtime_download": 0,
    "device_create": 10,
    "device_move": 15,
    "device_rename": 20,
    "device_shutdown": 25,
    "device_delete": 30,
    "dir_remove": 35,
    "runtime_delete": 60,
    "runtime_reclaim": 65,
    "forget_reclaim": 70,
}


@dataclass
class Action:
    id: str
    kind: str
    summary: str
    reason: str
    needs_approval: bool = False
    args: dict = field(default_factory=dict)

    @property
    def order(self) -> int:
        return ORDER.get(self.kind, 50)


@dataclass
class RoleTarget:
    roles: list[str]
    spec: str
    devicetype: DeviceType
    runtime: Runtime

    @property
    def name(self) -> str:
        # No OS in the name: the same role exists on every kept OS, and Xcode adds
        # "(26.5)" itself when two simulators share a name.
        titles = " + ".join(ROLE_TITLES[role] for role in self.roles)
        return f"{ROLE_PREFIX}{titles} ({short_model(self.devicetype.name)})"


@dataclass
class Plan:
    actions: list[Action]
    notes: list[str]
    kept_builds: set[str]
    kinds: dict[str, str]  # udid -> permanent | role | ephemeral | spare | unmanaged | unavailable
    roles: list[RoleTarget]
    # runtimes in range that no installed Xcode's command line downloads: installed from Xcode's window
    by_hand: list[str] = field(default_factory=list)

    @property
    def automatic(self) -> list[Action]:
        return [a for a in self.actions if not a.needs_approval]

    @property
    def needs_approval(self) -> list[Action]:
        return [a for a in self.actions if a.needs_approval]


# ---------------------------------------------------------------- runtimes


def effective_min(inv: Inventory, rules: Rules, notes: list[str] | None = None) -> int:
    """rules.min_major, raised to the oldest iOS any installed Xcode builds for."""
    floor = ios_range(inv)[0]
    if rules.min_major < floor:
        if notes is not None:
            notes.append(f"runtimes: no installed Xcode builds for iOS below {floor}; "
                         f"min_ios {rules.min_major} is treated as {floor}")
        return floor
    return rules.min_major


def runtime_targets(inv: Inventory, rules: Rules, notes: list[str] | None = None) -> dict[int, CatalogEntry] | None:
    """Each major from the minimum up to the selected Xcode's SDK -> Apple's newest
    final release of it (for the SDK's own major, none newer than the SDK).
    None when Apple's catalog or the SDK is unknown."""
    sdk = ios_range(inv)[1]
    if inv.catalog is None or not sdk:
        return None
    low = effective_min(inv, rules, notes)
    targets: dict[int, CatalogEntry] = {}
    for entry in inv.catalog:
        if not low <= entry.major <= sdk[0]:
            continue
        if entry.major == sdk[0] and entry.version[:2] > sdk[:2]:
            continue  # newer than every installed Xcode: waits for an Xcode update
        current = targets.get(entry.major)
        if current is None or (entry.version, entry.build) > (current.version, current.build):
            targets[entry.major] = entry
    return targets


def owned_by(devices: list[Device], state: State, owner: str) -> list[Device]:
    """The throwaway simulators a worktree (or folder) made."""
    return [d for d in devices if d.set == "default" and state.ephemeral.get(d.udid, {}).get("owner") == owner]


def kept_builds(inv: Inventory, rules: Rules, notes: list[str] | None = None) -> set[str]:
    """The newest installed release of each major from the minimum up to the SDK (a
    newer release replaces it once it is installed), any installed runtime newer
    than the SDK (a beta), the newest device-specific build per device, and also_keep."""
    installed = [r for r in inv.runtimes if r.standard and r.active and r.state != "Deleting"]
    sdk = ios_range(inv)[1]
    low = effective_min(inv, rules, notes)
    best: dict[int, Runtime] = {}
    kept: set[str] = set()
    for runtime in installed:
        if sdk and runtime.version[:2] > sdk[:2]:
            kept.add(runtime.build)
            if notes is not None:
                notes.append(f"{runtime.label} is newer than every installed Xcode; kept")
            continue
        current = best.get(runtime.major)
        if current is None or (runtime.version, runtime.build) > (current.version, current.build):
            best[runtime.major] = runtime
    kept |= {r.build for major, r in best.items() if major >= low}
    # A device-specific build (identifier with a suffix) is the only runtime its
    # device runs on: the newest one per device set, from the minimum up.
    special: dict[frozenset[str], Runtime] = {}
    for runtime in inv.runtimes:
        if runtime.standard or not runtime.active or runtime.state == "Deleting" or runtime.major < low:
            continue
        current = special.get(runtime.supported_types)
        if current is None or (runtime.version, runtime.build) > (current.version, current.build):
            special[runtime.supported_types] = runtime
    kept |= {r.build for r in special.values()}
    kept |= {r.build for r in inv.runtimes if r.build in rules.also_keep}
    return kept


def missing_targets(inv: Inventory, rules: Rules) -> list[CatalogEntry]:
    """Targets with no installed runtime of their major at their version or newer,
    newest first. A different build of the same version counts as installed
    (xcodebuild picks its own build: 23F73 for 26.5 where the catalog's newest is 23F77)."""
    targets = runtime_targets(inv, rules) or {}
    installed = [r for r in inv.runtimes if r.standard and r.active and r.state != "Deleting"]
    missing = [t for t in targets.values()
               if not any(r.major == t.major and r.version[:2] >= t.version[:2] for r in installed)]
    return sorted(missing, key=lambda t: t.version, reverse=True)


def resolve(spec: str, inv: Inventory, kept: set[str], type_id: str | None = None) -> Runtime | None:
    """latest | oldest | 18 | 18.5 -> a kept runtime. With a device type, a
    special runtime of the same version stands in when the standard one does
    not support it (the iPhone Duo)."""
    pool = [r for r in inv.runtimes if r.build in kept and r.active and r.state != "Deleting"]
    standard = sorted((r for r in pool if r.standard), key=lambda r: (r.version, r.build))
    if not standard:
        return None
    if spec in ("latest", "newest"):
        base = standard[-1]
    elif spec == "oldest":
        base = standard[0]
    else:
        wanted = parse_version(spec)
        matches = [r for r in standard if r.version[: len(wanted)] == wanted]
        if not matches:
            return None
        base = matches[-1]
    if type_id is None or type_id in base.supported_types:
        return base
    for runtime in pool:
        if runtime.version[:2] == base.version[:2] and type_id in runtime.supported_types:
            return runtime
    return None


# ---------------------------------------------------------------- roles

# Apple's lineup names: "iPhone 18 Pro" is the everyday flagship, "iPad (A16)"
# the base iPad. The newest of each moves with new hardware.
_DAILY_PHONE = re.compile(r"^iPhone \d+ Pro$")
_DAILY_IPAD = re.compile(r"^iPad \(")


def pick_role(role: str, types: list[DeviceType]) -> DeviceType | None:
    """Ties (same screen) go to the newer model, then by name."""
    phones = [t for t in types if t.family == "iPhone" and not t.foldable and t.screens]
    pads = [t for t in types if t.family == "iPad" and t.screens]
    folds = [t for t in types if t.foldable]

    def newest(t: DeviceType):
        return tuple(-part for part in t.min_runtime), t.name

    if role == "daily-phone":
        pros = [t for t in phones if _DAILY_PHONE.match(t.name)]
        faces = [t for t in phones if t.biometric == "face"]
        pool = pros or faces
        return min(pool, key=lambda t: (newest(t)[0], t.area, t.name)) if pool else None
    if role == "daily-ipad":
        base = [t for t in pads if _DAILY_IPAD.match(t.name)]
        return min(base, key=newest) if base else None
    if role == "smallest-faceid-phone":
        phones = [t for t in phones if t.biometric == "face"]
        role = "smallest-phone"
    if role == "smallest-phone" and phones:
        return min(phones, key=lambda t: (t.area, newest(t)))
    if role == "largest-phone" and phones:
        return min(phones, key=lambda t: (-t.area, newest(t)))
    if role == "narrowest-phone" and phones:
        return min(phones, key=lambda t: (t.main_screen[0], t.main_screen[1], newest(t)))
    if role == "smallest-ipad" and pads:
        return min(pads, key=lambda t: (t.area, newest(t)))
    if role == "largest-ipad" and pads:
        return min(pads, key=lambda t: (-t.area, newest(t)))
    if role == "foldable" and folds:
        return min(folds, key=newest)
    return None


def types_on(base: Runtime, inv: Inventory, kept: set[str]) -> tuple[list[Runtime], list[DeviceType]]:
    """The kept runtimes of base's version (the special Duo build included) and
    every device type they run."""
    pool = [r for r in inv.runtimes if r.build in kept and r.active and r.version[:2] == base.version[:2]]
    type_ids = sorted({t for r in pool for t in r.supported_types if t in inv.devicetypes})
    return pool, [inv.devicetypes[t] for t in type_ids]


def role_targets(inv: Inventory, rules: Rules, kept: set[str], notes: list[str]) -> list[RoleTarget]:
    """rules.roles_latest on the latest kept runtime, rules.roles_older on the
    latest runtime of every other kept major."""
    standard = sorted(
        (r for r in inv.runtimes if r.build in kept and r.active and r.standard and r.state != "Deleting"),
        key=lambda r: (r.version, r.build),
    )
    if not standard:
        return []
    by_major: dict[int, Runtime] = {}
    for runtime in standard:
        by_major[runtime.major] = runtime  # sorted: the last one per major wins
    latest = standard[-1]
    targets: dict[tuple[str, str], RoleTarget] = {}
    for base in sorted(by_major.values(), key=lambda r: r.version):
        is_latest = base is latest
        roles = rules.roles_latest if is_latest else rules.roles_older
        spec = "latest" if is_latest else str(base.major)
        pool, types = types_on(base, inv, kept)
        for role in roles:
            chosen = pick_role(role, types)
            if chosen is None:
                notes.append(f"roles: no device fits '{role}' on {base.label}")
                continue
            runtime = base if chosen.identifier in base.supported_types else next(
                r for r in pool if chosen.identifier in r.supported_types
            )
            key = (chosen.identifier, runtime.identifier)
            if key not in targets:
                targets[key] = RoleTarget([], spec, chosen, runtime)
            if role not in targets[key].roles:
                targets[key].roles.append(role)
    return list(targets.values())


# ---------------------------------------------------------------- the plan


def tmp_name(device: Device, inv: Inventory) -> str:
    """[Tmp] <worktree> (<model>), from an old '[tmp] <worktree> · <device> · iOS x' name."""
    rest = device.name
    for prefix in LEGACY_EPHEMERAL_PREFIXES:
        if rest.startswith(prefix):
            rest = rest[len(prefix):]
    owner = rest.split(" · ")[0]
    devicetype = inv.devicetypes.get(device.type_id)
    return f"{EPHEMERAL_PREFIX}{owner} ({short_model(devicetype.name) if devicetype else '?'})"


_DOWNLOAD_SPARE = 20e9  # free space to leave after a download and its install


def _download(candidates: list[tuple[str, str | None, int]], rules: Rules, inv: Inventory) -> Action:
    """One action for the missing runtimes, newest first: the executor tries each until
    xcodebuild starts one (it says at once when it does not offer a version), so one
    run starts one download."""
    versions = [version for version, _, _ in candidates]
    first_version, first_build, size = candidates[0]
    label = f"iOS {first_version}" + (f" ({first_build})" if first_build else "")
    if len(candidates) > 1:
        label += f", or the next of {', '.join(versions[1:])} this Xcode offers"
    size_text = f"{size / 1e9:.1f} GB" if size else "about 8 GB"
    reason = ("Apple's newest release of a major iOS in your range" if first_build else
              "Xcode's simulator SDK has no matching runtime installed")
    approval = rules.downloads == "ask"
    biggest = max((s for _, _, s in candidates), default=0) or 8e9
    needed = 2 * biggest + _DOWNLOAD_SPARE  # the download and the installed runtime, for a while
    if inv.free_bytes is not None and inv.free_bytes < needed:
        approval = True
        reason += f"; only {inv.free_bytes / 1e9:.0f} GB free, so it waits for your OK"
    return Action(
        id=f"download:{first_version}",
        kind="runtime_download",
        summary=f"download the {label} runtime ({size_text}, in the background)",
        reason=reason,
        needs_approval=approval,
        args={"versions": versions, "version": first_version, "build": first_build,
              "catalog": bool(first_build), "xcode_build": inv.xcode_build,
              "xcodes": [(x.developer_dir, x.build) for x in inv.xcodes]},
    )


def classify(device: Device, permanent_names: set[str]) -> str:
    if device.name in permanent_names:
        return "permanent"
    if not device.available:
        return "unavailable"
    if device.name.startswith((ROLE_PREFIX, *LEGACY_ROLE_PREFIXES)):
        return "role"
    if device.name.startswith((EPHEMERAL_PREFIX, *LEGACY_EPHEMERAL_PREFIXES)):
        return "ephemeral"
    return "unmanaged"


def _days(delta: timedelta) -> str:
    days = delta.total_seconds() / 86400
    return f"{days:.0f} days" if days >= 2 else f"{delta.total_seconds() / 3600:.0f} hours"


def _parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def plan(
    inv: Inventory,
    rules: Rules,
    state: State,
    path_exists: Callable[[str], bool] = os.path.exists,
) -> Plan:
    actions: list[Action] = []
    notes: list[str] = [f"rules: {p}" for p in rules.problems]
    by_hand: list[str] = []
    kept = kept_builds(inv, rules, notes)
    if inv.catalog_note:
        notes.append(inv.catalog_note)
    default = [d for d in inv.devices if d.set == "default"]
    permanent_names = {p.name for p in rules.permanent}
    kinds = {d.udid: classify(d, permanent_names) for d in default}
    kinds.update({u: "spare" for u, kind in kinds.items() if kind == "ephemeral" and u in state.spares})
    auto_deleted: set[str] = set()

    def delete(device: Device, reason: str, approval: bool = False, label: str | None = None,
               **extra):
        if inv.in_use(device):
            notes.append(f"skipped while in use: {device.name} ({reason})")
            return
        actions.append(Action(
            id=f"delete:{device.udid}",
            kind="device_delete",
            summary=f"delete {label or device.name}",
            reason=reason,
            needs_approval=approval,
            args={"udid": device.udid, "set": device.set, "name": device.name, **extra},
        ))
        if not approval:
            auto_deleted.add(device.udid)

    def runtime_name(identifier: str) -> str:
        runtime = inv.active_runtime(identifier)
        return runtime.label if runtime else identifier.split(".")[-1]

    # Xcode moved on since the last run.
    if inv.xcode_build and state.xcode_seen and inv.xcode_build != state.xcode_seen:
        notes.append(f"Xcode changed: {state.xcode_seen} -> {inv.xcode_build}")

    # Runtimes to download: Apple's newest final release of each major in range,
    # minus what this Xcode has refused to download.
    if runtime_targets(inv, rules) is None:
        # No catalog: at least the runtime that matches Xcode's own SDK.
        sdk = ios_range(inv)[1]
        if sdk and not any(r.standard and r.version[:2] == sdk[:2] for r in inv.runtimes):
            actions.append(_download([(version_label(sdk), None, 0)], rules, inv))
    else:
        # Refused only when every installed Xcode has refused it (each has its own downloader).
        builds = [x.build for x in inv.xcodes] or [inv.xcode_build or ""]
        refused = set.intersection(*(set(state.not_offered.get(b, [])) for b in builds))
        missing = missing_targets(inv, rules)
        majors = {r.major for r in inv.runtimes if r.standard and r.active}
        # Xcode's Settings > Components > Add Platforms offers releases its command line
        # refuses (Xcode 27.2: iOS 17.0 and later in the window, only 26+ on the command line).
        for target in (t for t in missing if version_label(t.version) in refused):
            label = version_label(target.version)
            installed_major = sorted((r for r in inv.runtimes if r.standard and r.major == target.major),
                                     key=lambda r: r.version)
            if installed_major:
                by_hand.append(
                    f"iOS {label} is out (you have iOS {version_label(installed_major[-1].version)}). Xcode's command "
                    f"line will not download it; Xcode > Settings > Components > Add Platforms… offers it. "
                    f"Once it is installed simkeep moves the iOS {target.major} simulators to it.")
            else:
                by_hand.append(
                    f"iOS {target.major} is in your range but not installed, and Xcode's command line will "
                    f"not download iOS {label}. Look in Xcode > Settings > Components > Add Platforms…; "
                    f"if it is not there, an older Xcode or Apple's developer downloads have it.")
        wanted = [t for t in missing if version_label(t.version) not in refused]
        running = [t for t in wanted if version_label(t.version) in inv.downloading]
        for target in running:
            notes.append(f"downloading {target.label}")
        if running or inv.downloading:
            waiting = [t for t in wanted if t not in running]
            if waiting:
                notes.append("waiting for the running download: " + ", ".join(t.label for t in waiting))
        elif wanted:
            actions.append(_download(
                [(version_label(t.version), t.build, t.size_bytes) for t in wanted], rules, inv))

    # Permanent: exist, by name, on the runtime the rule names.
    for rule in rules.permanent:
        devicetype = inv.type_named(rule.device)
        if devicetype is None:
            notes.append(f"permanent '{rule.name}': no device type named '{rule.device}'")
            continue
        existing = [d for d in default if d.name == rule.name]
        pinned = rule.on_update == "pin" and existing
        if pinned:
            for device in existing:
                runtime = inv.active_runtime(device.runtime_id)
                if runtime:
                    kept.add(runtime.build)
            continue
        target = resolve(rule.runtime, inv, kept, devicetype.identifier)
        if target is None:
            notes.append(f"permanent '{rule.name}': no kept runtime matches '{rule.runtime}' for {rule.device}")
            continue
        current = [d for d in existing if d.runtime_id == target.identifier and d.available]
        stale = [d for d in existing if d not in current]
        if not current and not stale:
            actions.append(Action(
                id=f"create:{rule.name}",
                kind="device_create",
                summary=f"create {rule.name} ({rule.device}, {target.label})",
                reason="permanent simulator missing",
                args={"name": rule.name, "type": devicetype.identifier, "runtime": target.identifier},
            ))
            continue
        if current:
            if current[0].type_id != devicetype.identifier:
                notes.append(f"permanent '{rule.name}' is a different device than the rule's {rule.device}")
            for device in current[1:]:
                delete(device, "duplicate of a permanent simulator", approval=True,
                       label=f"{device.name} (duplicate)")
            for device in stale:
                delete(device, f"older copy of {rule.name}; the current one is on {target.label}",
                       approval=device.available, label=f"{device.name} ({runtime_name(device.runtime_id)})")
            continue
        # Only stale copies: move the newest-used one to the target runtime.
        old = max(stale, key=lambda d: d.last_used or datetime.min.replace(tzinfo=inv.now.tzinfo))
        if inv.in_use(old):
            notes.append(f"permanent '{rule.name}' waits: in use on {runtime_name(old.runtime_id)}")
            continue
        lossless = not old.available  # its runtime is gone; nothing left to keep
        actions.append(Action(
            id=f"move:{rule.name}",
            kind="device_move",
            summary=f"move {rule.name} from {runtime_name(old.runtime_id)} to {target.label}",
            reason="the rule's runtime moved on; app data on the old one is not carried over",
            needs_approval=rule.on_update == "ask" and not lossless,
            args={"name": rule.name, "type": devicetype.identifier, "runtime": target.identifier, "old": old.udid},
        ))
        for device in stale:
            if device is not old:
                delete(device, f"older copy of {rule.name}", approval=device.available)

    # Roles: generated, so created, renamed and deleted without asking.
    targets = role_targets(inv, rules, kept, notes)
    existing_roles = [d for d in default if kinds[d.udid] == "role"]
    matched: set[str] = set()
    for target in targets:
        same = [
            d for d in existing_roles
            if d.type_id == target.devicetype.identifier and d.runtime_id == target.runtime.identifier
            and d.udid not in matched
        ]
        if not same:
            actions.append(Action(
                id=f"create:{target.name}",
                kind="device_create",
                summary=f"create {target.name}",
                reason=f"role on the {target.spec} runtime",
                args={"name": target.name, "type": target.devicetype.identifier,
                      "runtime": target.runtime.identifier},
            ))
            continue
        matched.add(same[0].udid)
        if same[0].name != target.name:
            actions.append(Action(
                id=f"rename:{same[0].udid}",
                kind="device_rename",
                summary=f"rename {same[0].name} -> {target.name}",
                reason="its roles or the naming changed",
                args={"udid": same[0].udid, "name": target.name},
            ))
    for device in existing_roles:
        if device.udid not in matched:
            delete(device, "no role under the rules picks it any more")

    def on_kept_runtime(device: Device) -> bool:
        runtime = inv.active_runtime(device.runtime_id)
        return runtime is None or runtime.build in kept

    def give_back(device: Device, reason: str, shutdown: bool = False) -> None:
        """Erase a throwaway nobody needs and keep it as a spare, or delete it when
        spares are off or its runtime is going."""
        if rules.max_spares <= 0 or not on_kept_runtime(device):
            if not shutdown:
                delete(device, reason)
                return
            actions.append(Action(
                id=f"delete:{device.udid}",
                kind="device_delete",
                summary=f"shut down and delete {device.name}",
                reason=reason,
                args={"udid": device.udid, "set": device.set, "name": device.name, "shutdown": True},
            ))
            auto_deleted.add(device.udid)
            return
        if not shutdown and inv.in_use(device):
            notes.append(f"skipped while in use: {device.name} ({reason})")
            return
        actions.append(Action(
            id=f"return:{device.udid}",
            kind="device_return",
            summary=f"{'shut down, ' if shutdown else ''}erase {device.name} and keep it as a spare",
            reason=reason,
            args={"udid": device.udid, "name": device.name, "shutdown": shutdown,
                  "created": state.ephemeral.get(device.udid, {}).get("created")},
        ))

    # Throwaway simulators: returned with their worktree, or after idling.
    idle_limit = timedelta(days=rules.ephemeral_max_idle_days)
    booted_limit = timedelta(hours=rules.ephemeral_max_booted_hours) if rules.ephemeral_max_booted_hours > 0 else None
    for device in default:
        if kinds[device.udid] not in ("ephemeral", "spare"):
            continue
        info = state.ephemeral.get(device.udid, {})
        owner = info.get("owner")
        # A spare handed out again keeps its old lastUsedAt, so the later of the two counts.
        last = max((t for t in (device.last_used, _parse_time(info.get("created"))) if t), default=device.modified)
        if owner and not path_exists(owner):
            # Left booted by whoever made it, with nothing running on it: shut down first.
            give_back(device, f"its worktree is gone ({owner})",
                      shutdown=device.booted and device.udid not in inv.busy)
        elif (device.booted and device.udid not in inv.busy and booted_limit and device.last_used
              and inv.now - device.last_used > booted_limit):
            # simctl's lastUsedAt is the boot time while booted. Shut down only:
            # deleting still waits for the owner to go or the idle limit.
            hours = (inv.now - device.last_used).total_seconds() / 3600
            uptime = f"{hours * 60:.0f} min" if hours < 1 else f"{hours:.1f} h"
            actions.append(Action(
                id=f"shutdown:{device.udid}",
                kind="device_shutdown",
                summary=f"shut down {device.name}",
                reason=f"booted {uptime} with nothing using it (`simkeep sim boot` brings it back)",
                args={"udid": device.udid, "name": device.name},
            ))
        elif kinds[device.udid] == "spare":
            continue
        elif last and inv.now - last > idle_limit:
            give_back(device, f"unused for {_days(inv.now - last)}")
        elif device.name.startswith(LEGACY_EPHEMERAL_PREFIXES):
            actions.append(Action(
                id=f"rename:{device.udid}",
                kind="device_rename",
                summary=f"rename {device.name} -> {tmp_name(device, inv)}",
                reason="the naming changed",
                args={"udid": device.udid, "name": tmp_name(device, inv)},
            ))

    # Spares: at most max_spares, the ones returned last, on runtimes the rules keep.
    def returned(device: Device) -> datetime:
        return _parse_time(state.spares[device.udid].get("returned")) or datetime.min.replace(tzinfo=inv.now.tzinfo)

    staying = 0
    for device in sorted((d for d in default if kinds[d.udid] == "spare"), key=returned, reverse=True):
        if not on_kept_runtime(device):
            delete(device, "a spare on a runtime the rules no longer keep", spare=True)
        elif inv.now - returned(device) > timedelta(days=rules.spare_max_idle_days):
            delete(device, f"a spare nobody took for {_days(inv.now - returned(device))}", spare=True)
        elif staying >= rules.max_spares:
            delete(device, f"more than {rules.max_spares} spares", spare=True)
        else:
            staying += 1

    # Simulators whose runtime is gone can never run again.
    for device in default:
        if kinds[device.udid] == "unavailable":
            delete(device, "its runtime is no longer installed")

    # Everything else in the default set is yours, outside the rules.
    unmanaged = [d for d in default if kinds[d.udid] == "unmanaged"]
    if rules.unmanaged == "delete-never-used":
        for device in unmanaged:
            if device.last_used is None:
                delete(device, "never booted, and not in your rules",
                       label=f"{device.name} ({runtime_name(device.runtime_id)})")
    elif unmanaged:
        notes.append(f"{len(unmanaged)} simulators are outside your rules (`simkeep status` lists them)")

    # Xcode's parallel-test clones: left behind when a run is killed.
    clone_limit = timedelta(hours=rules.clone_max_age_hours)
    for device in inv.devices:
        if device.set != "clones":
            continue
        age_from = device.modified or device.last_used
        if age_from and inv.now - age_from > clone_limit:
            delete(device, f"test clone left from a run {_days(inv.now - age_from)} ago")
    for path, modified in inv.orphan_clone_dirs:
        if inv.now - modified > clone_limit:
            actions.append(Action(
                id=f"rmdir:{path}",
                kind="dir_remove",
                summary=f"remove orphaned clone folder {os.path.basename(path)}",
                reason="a test clone folder simctl no longer knows",
                args={"path": path},
            ))

    # Xcode Previews simulators: Xcode recreates them.
    preview_limit = timedelta(days=rules.previews_max_idle_days)
    for device in inv.devices:
        if device.set != "previews":
            continue
        last = device.last_used or device.modified
        if last and inv.now - last > preview_limit:
            delete(device, f"Previews simulator unused for {_days(inv.now - last)}")

    # Runtimes outside the rules.
    for runtime in inv.runtimes:
        if runtime.build in kept:
            continue
        if runtime.state == "Deleting":
            notes.append(f"{runtime.label} is being deleted")
            continue
        if not runtime.deletable or runtime.image_id is None:
            notes.append(f"{runtime.label} is outside the rules but simctl cannot delete it")
            continue
        on_it = [d for d in inv.devices if d.runtime_id == runtime.identifier] if runtime.active else []
        busy = [d for d in on_it if inv.in_use(d)]
        if busy:
            notes.append(f"{runtime.label} waits: {busy[0].name} is in use")
            continue
        blockers = [
            d for d in on_it
            if d.set == "default" and d.udid not in auto_deleted and d.available and (
                kinds.get(d.udid) in ("permanent", "ephemeral")
                or (kinds.get(d.udid) == "unmanaged" and d.last_used is not None)
            )
        ]
        reason = "older than the latest iOS %d runtime" % runtime.major if runtime.major >= rules.min_major \
            else f"below the minimum iOS {rules.min_major}"
        if not runtime.active:
            reason = "a shadowed build of a runtime simctl uses another build of"
        if blockers:
            names = ", ".join(d.name for d in blockers[:6]) + (" ..." if len(blockers) > 6 else "")
            reason += f"; it still hosts {len(blockers)} of your simulators: {names}"
        actions.append(Action(
            id=f"runtime:{runtime.build}",
            kind="runtime_delete",
            summary=f"delete runtime {runtime.label} ({runtime.size_bytes / 1e9:.1f} GB)",
            reason=reason,
            needs_approval=bool(blockers),
            args={"image_id": runtime.image_id, "build": runtime.build},
        ))

    # Images a delete left behind (simctl error 30): re-register, then delete.
    registered = {r.build for r in inv.runtimes}
    reclaim_needed = False
    for build in state.pending_reclaim:
        if build in registered:
            continue  # back in the list: the runtime step deletes it
        if build in inv.unregistered_assets:
            reclaim_needed = True
        else:
            actions.append(Action(
                id=f"forget:{build}", kind="forget_reclaim",
                summary=f"runtime {build}'s image is gone", reason="reclaimed", args={"build": build},
            ))
    if reclaim_needed:
        builds = sorted(b for b in state.pending_reclaim if b in inv.unregistered_assets)
        actions.append(Action(
            id="reclaim", kind="runtime_reclaim",
            summary=f"re-register runtime images left behind ({', '.join(builds)})",
            reason="a delete removed the runtime but not its image; the next run deletes it once it is back",
        ))
    for build, path in inv.unregistered_assets.items():
        if build not in state.pending_reclaim:
            notes.append(f"an unregistered runtime image ({build}) sits at {path}")

    actions.sort(key=lambda a: (a.order, a.summary))
    return Plan(actions=actions, notes=notes, kept_builds=kept, kinds=kinds, roles=targets, by_hand=by_hand)


def permanent_rule_for(device: Device, inv: Inventory, kept: set[str]) -> Permanent:
    """The rule `simkeep sim adopt` writes: follow the latest runtime when the
    simulator is on it, else stay on its major version."""
    runtime = inv.active_runtime(device.runtime_id)
    devicetype = inv.devicetypes.get(device.type_id)
    latest = resolve("latest", inv, kept)
    spec = "latest"
    if runtime and latest and runtime.version[:2] != latest.version[:2]:
        spec = str(runtime.major)
    return Permanent(name=device.name, device=devicetype.name if devicetype else device.name, runtime=spec)
