"""The rules file (TOML): which runtimes and simulators should exist."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

# Role -> the title it gets in a simulator's name.
ROLE_TITLES = {
    "daily-phone": "Daily Phone",
    "smallest-phone": "Smallest Phone",
    "smallest-faceid-phone": "Smallest Face ID Phone",
    "narrowest-phone": "Narrowest Phone",
    "largest-phone": "Largest Phone",
    "foldable": "Foldable",
    "daily-ipad": "Daily iPad",
    "smallest-ipad": "Smallest iPad",
    "largest-ipad": "Largest iPad",
}
ROLES = tuple(ROLE_TITLES)
ROLES_LATEST = (
    "daily-phone", "smallest-phone", "smallest-faceid-phone", "largest-phone", "foldable",
    "daily-ipad", "smallest-ipad", "largest-ipad",
)
ROLES_OLDER = ("smallest-phone", "largest-phone", "smallest-ipad", "largest-ipad")
ON_UPDATE = ("ask", "recreate", "pin")
DOWNLOADS = ("ask", "auto")
UNMANAGED = ("report", "delete-never-used")
# `simkeep sim new --fuzz <pool>` picks one entry at random: a role or a device type
# name, optionally with a runtime ("smallest-phone@18"). [pools] adds or replaces these.
DEFAULT_POOLS: dict[str, tuple[str, ...]] = {
    "phone": ("daily-phone", "smallest-phone", "smallest-faceid-phone", "largest-phone"),
    "ipad": ("daily-ipad", "smallest-ipad", "largest-ipad"),
}


def config_dir() -> Path:
    return Path(os.environ.get("SIMKEEP_CONFIG", Path.home() / ".config" / "simkeep"))


def rules_path() -> Path:
    return config_dir() / "rules.toml"


@dataclass(frozen=True)
class Permanent:
    name: str
    device: str  # device type name
    runtime: str = "latest"  # latest | oldest | <major> | <major.minor>
    on_update: str = "ask"  # ask | recreate | pin


@dataclass(frozen=True)
class Rules:
    # Every major iOS from this one up to the selected Xcode's, each on its newest
    # final release (rules file: runtimes.min_ios; min_major is the old name).
    min_major: int = 17
    downloads: str = "ask"  # ask | auto: fetch a missing runtime without an OK
    also_keep: tuple[str, ...] = ()
    permanent: tuple[Permanent, ...] = ()
    roles_latest: tuple[str, ...] = ROLES_LATEST  # on the latest kept runtime
    roles_older: tuple[str, ...] = ROLES_OLDER  # on every other kept major
    ephemeral_device: str = ""  # a device, a role or "pool:<name>"; empty: the daily-phone role
    ephemeral_max_idle_days: float = 3
    ephemeral_max_booted_hours: float = 4  # shut a throwaway down after this long booted and unused; 0: never
    max_spares: int = 12  # returned throwaways kept, erased, for the next `sim new`; 0: delete them
    spare_max_idle_days: float = 30  # a spare nobody took for this long is deleted
    enroll_biometrics: bool = True  # `sim new` boots the simulator and enrolls Face ID / Touch ID
    pools: dict[str, tuple[str, ...]] = field(default_factory=lambda: dict(DEFAULT_POOLS))
    unmanaged: str = "report"
    clone_max_age_hours: float = 24
    previews_max_idle_days: float = 7
    problems: tuple[str, ...] = field(default=())


def parse(data: dict) -> Rules:
    problems: list[str] = []
    runtimes = data.get("runtimes", {})
    if runtimes.get("keep", "latest-per-major") != "latest-per-major":
        problems.append("runtimes.keep: only 'latest-per-major' is supported")
    downloads = runtimes.get("downloads", "ask")
    if downloads not in DOWNLOADS:
        problems.append(f"runtimes.downloads must be one of {DOWNLOADS}")
        downloads = "ask"
    permanent = []
    for entry in data.get("permanent", []):
        name = entry.get("name")
        if not name:
            problems.append("a [[permanent]] entry has no name")
            continue
        on_update = entry.get("on_update", "ask")
        if on_update not in ON_UPDATE:
            problems.append(f"permanent '{name}': on_update must be one of {ON_UPDATE}")
            on_update = "ask"
        permanent.append(
            Permanent(
                name=name,
                device=entry.get("device", name),
                runtime=str(entry.get("runtime", "latest")),
                on_update=on_update,
            )
        )
    names = [p.name for p in permanent]
    for name in {n for n in names if names.count(n) > 1}:
        problems.append(f"permanent '{name}' is listed twice")
    if "outliers" in data:
        problems.append("[outliers] is now [roles] with `latest` and `older` lists; it is ignored")
    role_sets = data.get("roles", {})
    latest = tuple(role_sets.get("latest", ROLES_LATEST))
    older = tuple(role_sets.get("older", ROLES_OLDER))
    for role in latest + older:
        if role not in ROLES:
            problems.append(f"roles: unknown role '{role}' (known: {', '.join(ROLES)})")
    unmanaged = data.get("unmanaged", {}).get("policy", "report")
    if unmanaged not in UNMANAGED:
        problems.append(f"unmanaged.policy must be one of {UNMANAGED}")
        unmanaged = "report"
    ephemeral = data.get("ephemeral", {})
    pools = dict(DEFAULT_POOLS)
    for name, entries in data.get("pools", {}).items():
        if not isinstance(entries, list) or not entries or not all(isinstance(e, str) and e.strip() for e in entries):
            problems.append(f"pools.{name} must be a non-empty list of roles or device names")
            continue
        pools[name] = tuple(entries)
    return Rules(
        min_major=int(runtimes.get("min_ios", runtimes.get("min_major", 17))),
        downloads=downloads,
        also_keep=tuple(str(b) for b in runtimes.get("also_keep", ())),
        permanent=tuple(permanent),
        roles_latest=tuple(r for r in latest if r in ROLES),
        roles_older=tuple(r for r in older if r in ROLES),
        ephemeral_device=ephemeral.get("default_device", ""),
        ephemeral_max_idle_days=float(ephemeral.get("max_idle_days", 3)),
        ephemeral_max_booted_hours=float(ephemeral.get("max_booted_hours", 4)),
        max_spares=int(ephemeral.get("max_spares", 12)),
        spare_max_idle_days=float(ephemeral.get("spare_max_idle_days", 30)),
        enroll_biometrics=bool(ephemeral.get("enroll_biometrics", True)),
        pools=pools,
        unmanaged=unmanaged,
        clone_max_age_hours=float(data.get("clones", {}).get("max_age_hours", 24)),
        previews_max_idle_days=float(data.get("previews", {}).get("max_idle_days", 7)),
        problems=tuple(problems),
    )


def load(path: Path | None = None) -> Rules:
    path = path or rules_path()
    if not path.exists():
        raise FileNotFoundError(f"no rules file at {path}: run `simkeep init`")
    with path.open("rb") as handle:
        return parse(tomllib.load(handle))


def append_permanent(entry: Permanent, path: Path | None = None) -> None:
    path = path or rules_path()
    block = (
        "\n[[permanent]]\n"
        f"name = {_toml_string(entry.name)}\n"
        f"device = {_toml_string(entry.device)}\n"
        f"runtime = {_toml_string(entry.runtime)}\n"
        f"on_update = {_toml_string(entry.on_update)}\n"
    )
    with path.open("a") as handle:
        handle.write(block)


def _toml_string(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def rename_permanent(old: str, new: str, path: Path | None = None) -> bool:
    """Rewrite one [[permanent]] entry's name line; False when it is not there once."""
    path = path or rules_path()
    lines = path.read_text().splitlines(keepends=True)
    target = f"name = {_toml_string(old)}"
    hits = [i for i, line in enumerate(lines) if line.strip() == target]
    if len(hits) != 1:
        return False
    lines[hits[0]] = lines[hits[0]].replace(target, f"name = {_toml_string(new)}")
    path.write_text("".join(lines))
    return True


def set_min_ios(value: int, path: Path | None = None) -> None:
    """Rewrite [runtimes] min_ios (or the old min_major line), keeping its comment;
    add the line (and the section) when it is missing."""
    import re
    path = path or rules_path()
    lines = path.read_text().splitlines(keepends=True)
    section = None
    for i, line in enumerate(lines):
        header = re.match(r"\s*\[([^\[\]]+)\]\s*$", line)
        if header:
            section = header.group(1).strip()
            continue
        match = re.match(r"(\s*)(min_ios|min_major)(\s*=\s*)\d+(.*)$", line.rstrip("\n"))
        if section == "runtimes" and match:
            lines[i] = f"{match.group(1)}min_ios{match.group(3)}{value}{match.group(4)}\n"
            path.write_text("".join(lines))
            return
    for i, line in enumerate(lines):
        if line.strip() == "[runtimes]":
            lines.insert(i + 1, f"min_ios = {value}\n")
            path.write_text("".join(lines))
            return
    path.write_text(f"[runtimes]\nmin_ios = {value}\n\n" + "".join(lines))
