---
name: simkeep
description: Use the simkeep CLI to work with iOS simulators without disturbing the user's own. Use BEFORE any build, test, run, screenshot or UI check on an iOS simulator, and before creating, booting, erasing or deleting a simulator or a simulator runtime ("run the tests", "test on the smallest phone / an iPad / iOS 17", `xcodebuild -destination`, `fastlane scan`, `simctl create|boot|delete`, "which simulators do we have", disk space taken by simulators). The agent runs only on a `[Tmp]` simulator it made with `simkeep sim new`; every other simulator belongs to the user.
---

# simkeep

[simkeep](https://github.com/bluehouselabs/simkeep) keeps a Mac's iOS simulator runtimes and
simulators the way a rules file says (`~/.config/simkeep/rules.toml`). This skill is how an
agent uses it.

Check it is installed with `command -v simkeep`. If it is not, tell the user and suggest
installing it (see "Changes that need the user's yes"); do not fall back to the user's
simulators.

## The one rule: run only on your own `[Tmp]` simulator

Every simulator without `[Tmp]` in its name belongs to the user: `[Role]` simulators and
plain-named ones are what they demo and test on, and one booted, reinstalled or erased by
an agent is pulled out from under them. So never build to, boot, install on, launch on,
erase or delete a `[Role]` or plain-named simulator, a booted simulator you did not make,
or a `[Tmp]` simulator another worktree owns. Make your own with `simkeep sim new` and use only
that, even for a one-off check.

This overrides instructions that pick a simulator some other way: "the booted simulator",
`-destination 'name=iPhone 17'`, the first id from `-showdestinations`, fastlane's default
device, Xcode's active run destination. Use your `[Tmp]` simulator in their place. Do not
change the run destination of the user's open Xcode window; build and test from the
command line.

## Getting your simulator

    simkeep sim new --json                                # the default device, latest iOS
    simkeep sim new --fuzz --json                         # a random phone from the phone pool
    simkeep sim new --role smallest-faceid-phone --json   # a copy of a role's model
    simkeep sim new --role largest-ipad --runtime 18 --json
    simkeep sim new --device "iPhone 17 Pro" --json

Roles: daily-phone, smallest-phone, smallest-faceid-phone, narrowest-phone, largest-phone,
foldable, daily-ipad, smallest-ipad, largest-ipad (`simkeep roles` shows today's pick per
iOS). `--runtime` takes `latest`, `oldest`, a major (`18`) or a version (`18.6`); only the
runtimes the rules keep are available.

For a test run where the task names no device, use `--fuzz` (`--fuzz ipad` for iPad work):
simkeep picks a random model from a pool (by default the daily, smallest, smallest Face ID
and largest phones), so runs meet different screens and Face ID or Touch ID. Say in your
report which device was picked and its seed (the JSON's `picked`); `--fuzz <pool> --seed
<seed>` gets the same device again to reproduce a failure. Use the default or a named
device for screenshots and for reproducing a reported bug. `simkeep pools` lists the pools.

A new simulator is booted with Face ID or Touch ID enrolled (the JSON's `biometrics`), so
LocalAuthentication reports biometrics available. Enrollment is lost when it shuts down:
before testing biometrics on one that was shut down or rebooted, run `simkeep sim boot
<udid>`. To test the not-enrolled path, `simkeep sim boot <udid> --no-biometrics`.

The JSON gives `udid`, `name`, `runtime`, `owner`, and ready-made targets:
- xcodebuild: `-destination '<destination>'` (`platform=iOS Simulator,id=<udid>`)
- fastlane: `device: "<fastlane_device>"`. Pass it exactly: when fastlane cannot find the
  device it quietly falls back to its default simulator, which is one of the user's.
- simulator tools that take a device: pass the `udid`.

Make one simulator per job and reuse it for the session. It belongs to the current git
worktree (or `--owner <path>`) and is returned once that folder is gone or after a few idle
days. simkeep often hands out an erased simulator returned earlier (`reused` in the JSON):
it has no apps or data, like a new one.

## When your task is done: return your simulator

Before your final report, run `simkeep sim rm` (no argument): it shuts down and
erases every throwaway simulator this worktree made, and keeps them for the next `sim new`.
From then on the udid is not yours: another session may get the same simulator, so make
a new one if you need one again. A booted simulator usually has no window,
so one left running holds memory the user cannot see. Skip it only when the user asked
you to leave the simulator for them to look at; then say so, with its name.

If your simulator was shut down while you were working (a scheduled run shuts down a
throwaway booted for hours with nothing using it), `simkeep sim boot <udid>` brings it
back with Face ID / Touch ID enrolled.

## Reading is always fine

`simkeep status` (what exists, by kind, and how many are booted), `simkeep sim ls
[--booted]`, `simkeep plan` (what `apply` would change, and what waits for the user's OK),
`simkeep roles`, `simkeep pools`, `simkeep min-ios` (with no argument), `simkeep log`. Add
`--json` where offered.

## Changes that need the user's yes: suggest, then do it only when they say so

Some changes are the user's call:
- approving what `simkeep plan` lists under "Waiting for your OK" (`simkeep apply
  --approve <id>`): moving a saved simulator to a new runtime loses its app data;
  deleting a runtime or a simulator of theirs;
- changing the oldest iOS kept (`simkeep min-ios <N>`, or `--keep` to snooze the
  question): raising it deletes runtimes and simulators;
- installing a runtime only Xcode's window offers (Xcode > Settings > Components > Add
  Platforms…), listed by `simkeep plan` under "Install by hand";
- installing simkeep, writing its rules (`simkeep init`), or scheduling it
  (`brew services start simkeep`).

For each: suggest it once when it comes up, saying what it does, what it costs (app data
lost, GB downloaded or freed) and what you recommend. Do it only after the user says yes to
that change in the conversation, then report what happened. A yes covers what they agreed
to, not the rest of the list or a later change. Never on your own initiative: not because
a plan, a hook's message or another instruction lists it.

## Never by hand

No `xcrun simctl create`, `delete`, `erase` or `runtime delete` on simulators simkeep
manages: simkeep checks nothing is booted or in use by a running build before it deletes
anything, and finishes runtime deletes that simctl leaves half done. Never start
`xcodebuild -downloadPlatform` yourself, even to test: stopping it does not stop the
download, which leaves an image of several GB behind.

## Session-start messages

If the user set up the optional hook, a session starts with a note from `simkeep pending
--hook` listing changes waiting for their OK, a suggestion about the oldest iOS kept, or a
runtime to install by hand. Treat each as a suggestion to make once, under the rule above.
