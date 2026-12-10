"""Read this Mac's simulators, runtimes and device types through simctl."""

from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from . import catalog
from .model import Device, DeviceType, Inventory, Runtime, Xcode, parse_version

CLONES = Path.home() / "Library" / "Developer" / "XCTestDevices"
ASSETS = Path("/System/Library/AssetsV2/com_apple_MobileAsset_iOSSimulatorRuntime")
UUID = re.compile(r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}")

SETS = {"default": [], "clones": ["--set", str(CLONES)], "previews": ["--set", "previews"]}


def run(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), capture_output=True, text=True, check=check)


def simctl(*args: str, device_set: str = "default", check: bool = True) -> subprocess.CompletedProcess:
    return run("xcrun", "simctl", *SETS[device_set], *args, check=check)


def simctl_json(*args: str, device_set: str = "default") -> dict:
    out = simctl(*args, "-j", device_set=device_set).stdout
    # `--set previews` prints a banner line before the JSON.
    return json.loads(out[out.index("{"):])


def _time(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def busy_udids() -> set[str]:
    """Simulator ids named on any running process's command line (xcodebuild
    -destination id=..., simctl, idb), except this process and the ones that started
    it: a shell running `simkeep apply --approve delete:<udid>` names the udid too."""
    out = run("ps", "-axo", "pid=,ppid=,command=", check=False).stdout
    return parse_busy(out, os.getpid())


def parse_busy(ps_output: str, me: int) -> set[str]:
    rows: dict[int, tuple[int, str]] = {}
    for line in ps_output.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 2 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        rows[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) > 2 else "")
    mine: set[int] = set()
    pid = me
    while pid in rows and pid not in mine and pid > 1:
        mine.add(pid)
        pid = rows[pid][0]
    mine.add(me)
    # A shell forks copies of itself for the other stages of a pipeline
    # (`simkeep apply ... | tail`): siblings with the same command line.
    own_commands = {rows[pid][1] for pid in mine if pid in rows}
    found: set[str] = set()
    for pid, (_, command) in rows.items():
        if pid not in mine and command not in own_commands:
            # A booted simulator's own processes (launchd_sim) name it by its data
            # folder; that is the simulator running, not something using it.
            found.update(UUID.findall(_OWN_FOLDER.sub("", command)))
    return found


_OWN_FOLDER = re.compile(r"/CoreSimulator/Devices/[0-9A-Fa-f-]{36}(?=/|\s|$)")


def devicetypes() -> dict[str, DeviceType]:
    types: dict[str, DeviceType] = {}
    for entry in simctl_json("list", "devicetypes")["devicetypes"]:
        family = entry.get("productFamily")
        if family not in ("iPhone", "iPad"):
            continue
        screens: list[tuple[float, float]] = []
        caps = Path(entry["bundlePath"]) / "Contents" / "Resources" / "capabilities.plist"
        try:
            with caps.open("rb") as handle:
                capabilities = plistlib.load(handle).get("capabilities", {})
        except (OSError, plistlib.InvalidFileException):
            capabilities = {}
        displays = capabilities.get("displays", [])
        biometric = "face" if capabilities.get("pearl-id") else "touch" if capabilities.get("touch-id") else None
        for display in displays:
            if display.get("displayType") != "integrated" or not display.get("scale"):
                continue
            width = display.get("canvasWidth", display["width"]) / display["scale"]
            height = display.get("canvasHeight", display["height"]) / display["scale"]
            screens.append((min(width, height), max(width, height)))
        types[entry["identifier"]] = DeviceType(
            entry["identifier"], entry["name"], family, tuple(screens),
            min_runtime=parse_version(entry.get("minRuntimeVersionString", "0")),
            biometric=biometric,
        )
    return types


def runtimes() -> list[Runtime]:
    active = {
        r["identifier"]: r for r in simctl_json("list", "runtimes")["runtimes"]
        if r.get("platform", "iOS") == "iOS"
    }
    found: list[Runtime] = []
    seen: set[tuple[str, str]] = set()
    for image_id, image in simctl_json("runtime", "list").items():
        identifier = image.get("runtimeIdentifier", "")
        if ".iOS-" not in identifier:
            continue
        listed = active.get(identifier)
        is_active = bool(listed) and listed.get("buildversion") == image.get("build")
        found.append(Runtime(
            identifier=identifier,
            version=parse_version(image.get("version", "0")),
            build=image.get("build", ""),
            image_id=image.get("identifier", image_id),
            state=image.get("state", ""),
            deletable=bool(image.get("deletable", False)),
            active=is_active,
            supported_types=frozenset(t["identifier"] for t in listed.get("supportedDeviceTypes", []))
            if is_active else frozenset(),
            size_bytes=int(image.get("sizeBytes", 0)),
            last_used=_time(image.get("lastUsedAt")),
        ))
        seen.add((identifier, image.get("build", "")))
    # Runtimes that are not disk images (bundled with Xcode) cannot be deleted.
    for identifier, listed in active.items():
        if (identifier, listed.get("buildversion")) not in seen:
            found.append(Runtime(
                identifier=identifier, version=parse_version(listed.get("version", "0")),
                build=listed.get("buildversion", ""), image_id=None, deletable=False,
                supported_types=frozenset(t["identifier"] for t in listed.get("supportedDeviceTypes", [])),
            ))
    return found


def devices(device_set: str) -> list[Device]:
    try:
        data = simctl_json("list", "devices", device_set=device_set)
    except (subprocess.CalledProcessError, ValueError):
        return []
    found: list[Device] = []
    for runtime_id, entries in data.get("devices", {}).items():
        for entry in entries:
            data_path = entry.get("dataPath")
            found.append(Device(
                udid=entry["udid"],
                name=entry["name"],
                set=device_set,
                runtime_id=runtime_id,
                type_id=entry.get("deviceTypeIdentifier", ""),
                state=entry.get("state", "Shutdown"),
                available=bool(entry.get("isAvailable", True)),
                last_used=_time(entry.get("lastUsedAt")),
                modified=_mtime(Path(data_path).parent) if data_path else None,
                data_size=int(entry.get("dataPathSize", 0) or 0),
            ))
    return found


def orphan_clone_dirs(known: set[str]) -> list[tuple[str, datetime]]:
    if not CLONES.is_dir():
        return []
    found = []
    for entry in CLONES.iterdir():
        if entry.is_dir() and UUID.fullmatch(entry.name) and entry.name not in known:
            modified = _mtime(entry)
            if modified:
                found.append((str(entry), modified))
    return found


def unregistered_assets(registered: set[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    if not ASSETS.is_dir():
        return found
    for asset in ASSETS.glob("*.asset"):
        try:
            with (asset / "Info.plist").open("rb") as handle:
                build = plistlib.load(handle).get("MobileAssetProperties", {}).get("Build")
        except (OSError, plistlib.InvalidFileException):
            continue
        if build and build not in registered:
            found[build] = str(asset)
    return found


def xcode() -> tuple[tuple[int, ...] | None, str | None]:
    sdk = run("xcrun", "--sdk", "iphonesimulator", "--show-sdk-version", check=False).stdout.strip()
    version = run("xcodebuild", "-version", check=False).stdout
    match = re.search(r"Build version (\S+)", version)
    return (parse_version(sdk) if sdk else None), (match.group(1) if match else None)


def min_deployment() -> tuple[int, ...] | None:
    """The oldest iOS the selected Xcode builds for (its SDK's SDKSettings.json)."""
    path = run("xcrun", "--sdk", "iphonesimulator", "--show-sdk-path", check=False).stdout.strip()
    try:
        settings = json.loads((Path(path) / "SDKSettings.json").read_text())
        return parse_version(settings["SupportedTargets"]["iphonesimulator"]["MinimumDeploymentTarget"])
    except (OSError, KeyError, ValueError):
        return None


XCODE_ID = "com.apple.dt.Xcode"
_SIM_SDKS = "Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/SDKs"


def read_xcode(app: Path, selected_dir: str | None = None) -> Xcode | None:
    """An Xcode.app's versions and its iOS Simulator SDK; None for anything else."""
    try:
        info = plistlib.loads((app / "Contents" / "Info.plist").read_bytes())
        if info.get("CFBundleIdentifier") != XCODE_ID:
            return None
        build = plistlib.loads((app / "Contents" / "version.plist").read_bytes())["ProductBuildVersion"]
        settings = json.loads((app / _SIM_SDKS / "iPhoneSimulator.sdk" / "SDKSettings.json").read_text())
        sdk = parse_version(settings["Version"])
        floor = parse_version(settings["SupportedTargets"]["iphonesimulator"]["MinimumDeploymentTarget"])
    except (OSError, KeyError, ValueError, plistlib.InvalidFileException, json.JSONDecodeError):
        return None
    developer = str(app.resolve() / "Contents" / "Developer")
    return Xcode(str(app), str(info.get("CFBundleShortVersionString", "?")), build, sdk, floor,
                 selected=bool(selected_dir) and os.path.realpath(selected_dir) == developer)


def xcodes(roots: list[Path] | None = None, selected_dir: str | None = None) -> list[Xcode]:
    """Every Xcode in /Applications and ~/Applications (and one folder down, where
    Xcodes.app and teams keep several), plus the one xcode-select points at."""
    if selected_dir is None:
        selected_dir = run("xcode-select", "-p", check=False).stdout.strip()
    roots = roots if roots is not None else [Path("/Applications"), Path.home() / "Applications"]
    candidates: list[Path] = []
    for root in roots:
        candidates += sorted(root.glob("*.app")) + sorted(root.glob("*/*.app"))
    if selected_dir and selected_dir.endswith("/Contents/Developer"):
        candidates.append(Path(selected_dir).parent.parent)
    found: dict[str, Xcode] = {}
    for app in candidates:
        if not app.name.lower().startswith("xcode") or os.path.realpath(app) in found:
            continue
        xcode = read_xcode(app, selected_dir)
        if xcode:
            found[os.path.realpath(app)] = xcode
    # newest first: the selected one leads among equals
    return sorted(found.values(), key=lambda x: (x.sdk, x.selected), reverse=True)


def downloads_running(sdk: tuple[int, ...] | None) -> set[str]:
    """Versions an `xcodebuild -downloadPlatform iOS` is fetching right now; a
    download without -buildVersion fetches the SDK's own version."""
    found: set[str] = set()
    out = run("ps", "-axo", "command=", check=False).stdout
    for line in out.splitlines():
        found |= parse_download(line, sdk)
    return found


def parse_download(command: str, sdk: tuple[int, ...] | None) -> set[str]:
    tokens = command.split()
    if not tokens or os.path.basename(tokens[0]) != "xcodebuild":
        return set()
    if "-downloadPlatform" not in tokens:
        return set()
    at = tokens.index("-downloadPlatform")
    if at + 1 >= len(tokens) or tokens[at + 1] != "iOS":
        return set()
    if "-buildVersion" in tokens and tokens.index("-buildVersion") + 1 < len(tokens):
        return {tokens[tokens.index("-buildVersion") + 1]}
    return {".".join(map(str, sdk or ()))}


def collect() -> Inventory:
    all_runtimes = runtimes()
    all_devices = devices("default") + devices("clones") + devices("previews")
    sdk, build = xcode()
    clone_ids = {d.udid for d in all_devices if d.set == "clones"}
    entries, note = catalog.load()
    return Inventory(
        now=datetime.now(timezone.utc),
        runtimes=all_runtimes,
        devicetypes=devicetypes(),
        devices=all_devices,
        busy=busy_udids(),
        sdk_version=sdk,
        xcode_build=build,
        orphan_clone_dirs=orphan_clone_dirs(clone_ids),
        unregistered_assets=unregistered_assets({r.build for r in all_runtimes}),
        catalog=entries,
        catalog_note=note,
        min_deployment=min_deployment(),
        xcodes=xcodes(),
        downloading=downloads_running(sdk),
        free_bytes=shutil.disk_usage(Path.home()).free,
    )
