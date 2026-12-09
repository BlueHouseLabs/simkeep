"""What simkeep knows about this Mac: runtimes, device types, simulators.

Everything here is plain data. `inventory.py` fills it from simctl; the tests
build it by hand.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

# A standard runtime's identifier ends in iOS-<major>-<minor>. Special builds
# (the iPhone Duo's "iOS-27-2-iPhone19-4") carry a suffix and support only
# their own device, so they are never picked as "the" runtime for a version.
_STANDARD = re.compile(r"\.SimRuntime\.iOS-\d+-\d+$")

# Generated simulators lead with a bracketed kind, so Xcode's run destination
# menu (sorted by name within each OS, ignoring case) lists [Role], then [Tmp],
# then plain names: your saved simulators (and anything outside the rules,
# which `simkeep status` lists).
ROLE_PREFIX = "[Role] "
EPHEMERAL_PREFIX = "[Tmp] "
LEGACY_ROLE_PREFIXES = ("[outlier] ",)
LEGACY_EPHEMERAL_PREFIXES = ("[tmp] ",)


def short_model(name: str) -> str:
    """'iPhone SE (3rd generation)' -> 'iPhone SE 3rd gen', so a model fits in
    parentheses next to the OS Xcode adds: 'Smallest Phone (iPhone SE 3rd gen) (26.5)'."""
    return re.sub(r"\s*\(([^)]*)\)", r" \1", name).replace("generation", "gen").strip()


def parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.strip().split(".") if part.isdigit())


def version_label(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


@dataclass(frozen=True)
class Runtime:
    """One installed runtime image (`simctl runtime list`)."""

    identifier: str  # com.apple.CoreSimulator.SimRuntime.iOS-27-2
    version: tuple[int, ...]
    build: str
    image_id: str | None = None  # what `simctl runtime delete` takes
    state: str = "Ready"
    deletable: bool = True
    # simctl uses one image per identifier; another build of the same
    # identifier is shadowed and no simulator runs on it.
    active: bool = True
    supported_types: frozenset[str] = frozenset()
    size_bytes: int = 0
    last_used: datetime | None = None

    @property
    def standard(self) -> bool:
        return bool(_STANDARD.search(self.identifier))

    @property
    def major(self) -> int:
        return self.version[0]

    @property
    def label(self) -> str:
        return f"iOS {version_label(self.version)} ({self.build})"


@dataclass(frozen=True)
class Xcode:
    """An installed Xcode: what it builds with, and what it builds for."""

    path: str  # the .app
    version: str  # 27.2
    build: str  # 27B52
    sdk: tuple[int, ...]  # its iOS Simulator SDK
    min_deployment: tuple[int, ...]  # the oldest iOS it builds for
    selected: bool = False  # xcode-select's

    @property
    def developer_dir(self) -> str:
        return f"{self.path}/Contents/Developer"


@dataclass(frozen=True)
class CatalogEntry:
    """A runtime Apple offers for download (release builds only)."""

    version: tuple[int, ...]
    build: str
    size_bytes: int = 0

    @property
    def major(self) -> int:
        return self.version[0]

    @property
    def label(self) -> str:
        return f"iOS {version_label(self.version)} ({self.build})"


@dataclass(frozen=True)
class DeviceType:
    identifier: str
    name: str
    family: str  # iPhone | iPad
    # Built-in screens in points, portrait (width <= height): what the app
    # sees, so a downsampled panel (iPhone 12 mini: 1080x2340 shown as 375x812)
    # counts at its canvas size.
    screens: tuple[tuple[float, float], ...] = ()
    # Oldest iOS this model runs; on a size tie the newer model wins.
    min_runtime: tuple[int, ...] = ()
    biometric: str | None = None  # face | touch

    @property
    def foldable(self) -> bool:
        return len(self.screens) > 1

    @property
    def main_screen(self) -> tuple[float, float]:
        if not self.screens:
            return (0.0, 0.0)
        return max(self.screens, key=lambda s: s[0] * s[1])

    @property
    def area(self) -> float:
        width, height = self.main_screen
        return width * height


@dataclass(frozen=True)
class Device:
    udid: str
    name: str
    set: str  # default | clones | previews
    runtime_id: str
    type_id: str
    state: str = "Shutdown"
    available: bool = True
    last_used: datetime | None = None
    modified: datetime | None = None  # the device folder's mtime
    data_size: int = 0

    @property
    def booted(self) -> bool:
        return self.state != "Shutdown"


@dataclass
class Inventory:
    now: datetime
    runtimes: list[Runtime]
    devicetypes: dict[str, DeviceType]
    devices: list[Device]
    busy: set[str] = field(default_factory=set)  # udids a running process names
    sdk_version: tuple[int, ...] | None = None
    xcode_build: str | None = None
    orphan_clone_dirs: list[tuple[str, datetime]] = field(default_factory=list)
    catalog: list[CatalogEntry] | None = None  # None: Apple's catalog unavailable
    catalog_note: str | None = None
    min_deployment: tuple[int, ...] | None = None  # the oldest iOS the selected Xcode builds for
    xcodes: list["Xcode"] = field(default_factory=list)  # every installed Xcode
    downloading: set[str] = field(default_factory=set)  # versions an xcodebuild is downloading
    free_bytes: int | None = None
    unregistered_assets: dict[str, str] = field(default_factory=dict)  # build -> path

    def type_named(self, name: str) -> DeviceType | None:
        for devicetype in self.devicetypes.values():
            if devicetype.name == name:
                return devicetype
        return None

    def active_runtime(self, identifier: str) -> Runtime | None:
        for runtime in self.runtimes:
            if runtime.identifier == identifier and runtime.active:
                return runtime
        return None

    def in_use(self, device: Device) -> bool:
        return device.booted or device.udid in self.busy


def ios_range(inv: "Inventory") -> tuple[int, tuple[int, ...] | None]:
    """(the oldest major any installed Xcode builds for, the newest SDK any has).
    Runtimes are shared by every Xcode on the Mac, so the range spans them all;
    without a list of Xcodes, the selected one's."""
    if inv.xcodes:
        return min(x.min_deployment[0] for x in inv.xcodes), max(x.sdk for x in inv.xcodes)
    return (inv.min_deployment[0] if inv.min_deployment else 0), inv.sdk_version
