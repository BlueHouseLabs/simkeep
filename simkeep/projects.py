"""Which iOS projects get built on this Mac, and the oldest iOS each supports.

Read from the apps Xcode and xcodebuild leave in DerivedData: each built app's
Info.plist carries the MinimumOSVersion it was built for, and its timestamp says
when. A project file can list several deployment targets (old defaults, test
targets); the built app is what ran. DerivedData is cleaned often, so every run
adds what it finds to simkeep's own record (state.projects), which is what the
30-day question reads.
"""

from __future__ import annotations

import plistlib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .model import parse_version, version_label

DERIVED_DATA = Path.home() / "Library" / "Developer" / "Xcode" / "DerivedData"
WINDOW_DAYS = 30


@dataclass(frozen=True)
class Sighting:
    project: str  # the workspace or project name (the DerivedData folder's prefix)
    min_ios: tuple[int, ...]
    built: datetime


def scan(root: Path = DERIVED_DATA) -> list[Sighting]:
    found: list[Sighting] = []
    for info in root.glob("*/Build/Products/*-iphone*/*.app/Info.plist"):
        try:
            data = plistlib.loads(info.read_bytes())
            minimum = parse_version(str(data["MinimumOSVersion"]))
            built = datetime.fromtimestamp(info.stat().st_mtime, timezone.utc)
        except (OSError, KeyError, ValueError, plistlib.InvalidFileException):
            continue
        folder = info.relative_to(root).parts[0]
        found.append(Sighting(folder.rsplit("-", 1)[0], minimum, built))
    return found


def record(projects: dict, sightings: list[Sighting]) -> dict:
    """projects: name -> {"17.0": last built (iso)}; each minimum keeps its newest build,
    so a branch that raised the minimum does not hide the main branch's builds."""
    for s in sightings:
        seen = projects.setdefault(s.project, {})
        key = version_label(s.min_ios)
        if key not in seen or seen[key] < s.built.isoformat(timespec="seconds"):
            seen[key] = s.built.isoformat(timespec="seconds")
    return projects


def recent(projects: dict, now: datetime, days: int = WINDOW_DAYS) -> list[tuple[str, tuple[int, ...]]]:
    cutoff = now - timedelta(days=days)
    out = []
    for name, seen in projects.items():
        for minimum, built in seen.items():
            if datetime.fromisoformat(built) >= cutoff:
                out.append((name, parse_version(minimum)))
    return sorted(out, key=lambda item: (item[1], item[0]))


def advice(min_major: int, floor: int, projects: dict, watching_since: str | None,
           keep_until: str | None, now: datetime) -> str | None:
    """What to suggest about runtimes.min_ios, or None.

    Lower: a project built in the last 30 days supports an older iOS than the
    rules keep (as soon as it is seen). Raise: simkeep has watched for 30 days and
    no project built in them supports the oldest iOS kept. `min-ios --keep`
    silences the raise question for 30 days."""
    seen = recent(projects, now)
    if not seen:
        return None
    below = [(name, m) for name, m in seen if floor <= m[0] < min_major]
    if below:
        name, minimum = below[0]
        return (f"{name} supports iOS {version_label(minimum)}, older than the oldest iOS simkeep "
                f"keeps ({min_major}). `simkeep min-ios {minimum[0]}` adds iOS {minimum[0]} and up.")
    lowest = min(m[0] for _, m in seen)
    if lowest <= min_major:
        return None
    if not watching_since or now - datetime.fromisoformat(watching_since) < timedelta(days=WINDOW_DAYS):
        return None
    if keep_until and now < datetime.fromisoformat(keep_until):
        return None
    names = sorted({name for name, m in seen if m[0] == lowest})
    return (f"No project built on this Mac in the last {WINDOW_DAYS} days supports iOS "
            f"{min_major} (the oldest supported is iOS {lowest}: {', '.join(names)}). "
            f"`simkeep min-ios {lowest}` drops the runtimes older than iOS {lowest} and their simulators; "
            f"`simkeep min-ios --keep` keeps them and asks again in {WINDOW_DAYS} days.")
