"""Face ID / Touch ID enrollment on a simulator.

Enrollment lives in the booted simulator's notification state, not on disk: it is
lost on every shutdown, so it is set after each boot (`simkeep sim new`, `simkeep sim
boot`). Setting the state and posting the notification is what the Simulator app's
Features > Face ID > Enrolled menu does; LocalAuthentication reports the change at once.
"""

from __future__ import annotations

from . import inventory

KEY = "com.apple.BiometricKit.enrollmentChanged"


def boot(udid: str) -> None:
    """Boot the simulator if needed and wait until it has finished booting."""
    inventory.simctl("bootstatus", udid, "-b")


def set_enrolled(udid: str, enrolled: bool) -> None:
    inventory.simctl("spawn", udid, "notifyutil", "-s", KEY, "1" if enrolled else "0")
    inventory.simctl("spawn", udid, "notifyutil", "-p", KEY)
