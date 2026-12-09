"""Apple's simulator runtime catalog: which iOS runtimes exist to download.

The same public file Xcode's Components settings read. Cached for a day in the
state folder; when Apple cannot be reached the cache is used, and with no cache
simkeep falls back to the runtimes already installed.
"""

from __future__ import annotations

import plistlib
import re
import time
import urllib.request
from pathlib import Path

from .model import CatalogEntry
from .state import state_dir

URL = "https://devimages-cdn.apple.com/downloads/xcode/simulators/index2.dvtdownloadableindex"
MAX_AGE_SECONDS = 24 * 3600
# Only final releases. Betas and release candidates say so in their name ("iOS
# 27.2 Release Candidate Simulator Runtime"), and an RC can share a version with
# the release (27.2: 24B114 RC, 24B8117 final); older finals are named "iOS 15.5
# Simulator". A build ending in a lowercase letter is a beta or a device's
# special build (the iPhone Duo's 24B91016s, kept by rules.also_keep).
_PRERELEASE_NAME = re.compile(r"\b(beta|release candidate|seed)\b", re.IGNORECASE)
_LETTER_SUFFIX = re.compile(r"[a-z]$")


def parse(data: bytes) -> list[CatalogEntry]:
    index = plistlib.loads(data)
    entries: dict[tuple[tuple[int, ...], str], CatalogEntry] = {}
    for item in index.get("downloadables", []):
        if item.get("platform") != "com.apple.platform.iphoneos":
            continue
        sim = item.get("simulatorVersion", {})
        version, build = sim.get("version", ""), sim.get("buildUpdate", "")
        if not version or not build or _LETTER_SUFFIX.search(build):
            continue
        if _PRERELEASE_NAME.search(item.get("name", "")):
            continue
        try:
            key = tuple(int(part) for part in version.split("."))
        except ValueError:
            continue
        entries[(key, build)] = CatalogEntry(key, build, int(item.get("fileSize", 0)))
    return sorted(entries.values(), key=lambda e: (e.version, e.build))


def load(cache: Path | None = None, fetch=None) -> tuple[list[CatalogEntry] | None, str | None]:
    """(entries, a note when something went wrong)."""
    cache = cache or state_dir() / "apple-runtimes.plist"
    fresh = cache.exists() and time.time() - cache.stat().st_mtime < MAX_AGE_SECONDS
    note = None
    if not fresh:
        try:
            data = (fetch or _fetch)()
            parse(data)  # refuse to cache something unreadable
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(cache)
        except Exception as error:  # network, HTTP, a format Apple changed
            note = f"Apple's runtime catalog could not be read ({type(error).__name__}: {error})"
    if not cache.exists():
        return None, (note or "no runtime catalog") + "; only installed runtimes are considered"
    try:
        return parse(cache.read_bytes()), note
    except Exception as error:
        return None, f"the cached runtime catalog is unreadable ({error}); only installed runtimes are considered"


def _fetch() -> bytes:
    request = urllib.request.Request(URL, headers={"User-Agent": "simkeep"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()
