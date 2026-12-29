# simkeep

[![test](https://github.com/bluehouselabs/simkeep/actions/workflows/test.yml/badge.svg)](https://github.com/bluehouselabs/simkeep/actions/workflows/test.yml)
[![skills.sh](https://skills.sh/b/bluehouselabs/simkeep)](https://skills.sh/bluehouselabs/simkeep)

Keeps a Mac's iOS simulator runtimes and simulators the way a rules file says.

Xcode leaves simulators to pile up: a set of stock devices with every runtime, old runtimes
of 7 to 11 GB each after every update, clones from killed parallel test runs. And when you
test on older iOS versions, nothing tells you a newer release of that version is out. simkeep
keeps one runtime per major iOS version you support, each on Apple's newest release of it,
plus a predictable set of simulators named for what they test. Cleanup happens on its own,
and anything that would lose your data waits for your OK.

It also gives scripts and coding agents throwaway simulators of their own, so the simulators
you demo on are never booted, reinstalled or erased under you.

- **Runtimes:** every major iOS version from your minimum up to the newest SDK of any
  installed Xcode, each on Apple's newest final release of it.
- **Role simulators**, such as `[Role] Smallest Face ID Phone (iPhone 13 mini)`: picked by
  what they test (size, Face ID or Touch ID, foldable), and swapped when new hardware ships.
- **Saved simulators:** yours, with plain names, kept on the runtime you choose.
- **Throwaway simulators**, such as `[Tmp] my-branch (iPhone 17 Pro)`: one per script or
  agent: a fixed default device or a random pick from a pool, booted with Face ID or Touch
  ID enrolled, returned when the work is done, and cleaned up if nobody returns them.
- **Cleanup:** old runtimes, never-used stock simulators (if you ask), test clones and
  stale Xcode Previews simulators.

Requires macOS with Xcode, and Python 3.11 or later (Homebrew installs it). It uses only
the Python standard library and Apple's `xcrun simctl` and `xcodebuild`.

## Install

Homebrew:

```bash
brew tap bluehouselabs/simkeep https://github.com/bluehouselabs/simkeep
```

```bash
brew install bluehouselabs/simkeep/simkeep
```

Or with [uv](https://docs.astral.sh/uv/) or [pipx](https://pipx.pypa.io/):

```bash
uv tool install git+https://github.com/bluehouselabs/simkeep
```

```bash
pipx install git+https://github.com/bluehouselabs/simkeep
```

### Upgrade

Homebrew does not refresh a tap added by URL on `brew upgrade` alone, so update first:

```bash
brew update && brew upgrade simkeep
```

uv or pipx: install again over the old copy.

```bash
uv tool install --force git+https://github.com/bluehouselabs/simkeep
```

```bash
pipx install --force git+https://github.com/bluehouselabs/simkeep
```

`simkeep --version` shows what you have (`which simkeep` shows which install it is). Update
the agent skill the same way it was installed: run `npx skills add bluehouselabs/simkeep`
again (with `-g` if you installed it for every project). Your rules file carries over
unchanged; settings added in a new version take their defaults until you set them, so
there is no need to run `simkeep init` again. Scheduled runs use the new version on their
next start.

## Quick start

```bash
simkeep init      # write ~/.config/simkeep/rules.toml
```

```bash
simkeep plan      # what apply would change; changes nothing
```

```bash
simkeep apply     # do the automatic part; the rest waits for --approve
```

`simkeep init` sets the minimum iOS (`min_ios`) to the oldest major already installed,
so a first `apply` removes no iOS version you have. Set it to your app's minimum iOS
version instead with `simkeep init --min-ios 17`, or later with `simkeep min-ios 17`.
Simulators outside the rules (your existing ones) are only reported, until you adopt them
(`simkeep sim adopt <name>`) or set `[unmanaged] policy = "delete-never-used"`.

To apply the rules every morning, with a macOS notification when something waits for your
OK:

```bash
brew services start simkeep
```

Without Homebrew, run `simkeep apply --quiet --notify` from launchd or cron.

## Use it with coding agents

Install the skill from [skills.sh](https://skills.sh/bluehouselabs/simkeep). It works with
Claude Code, Codex, Cursor and the other agents the `skills` CLI supports:

```bash
npx skills add bluehouselabs/simkeep
```

Add `-g` to install it for every project. The skill tells an agent to:

- run only on a `[Tmp]` simulator it made with `simkeep sim new --json` (or `--fuzz` for
  test runs), which prints the exact `xcodebuild -destination` and fastlane `device`
  strings to use;
- never touch a `[Role]` or plain-named simulator, or a booted one it did not make;
- return its simulator with `simkeep sim rm` before its final report;
- suggest the changes that are yours to make (approvals, the minimum iOS, runtimes to
  install by hand), and make them only after you say yes.

Optionally, Claude Code can run simkeep at each session start and tell the session what
waits for your OK. Add this to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          { "type": "command", "command": "simkeep apply --quiet > /dev/null 2>&1 || true", "timeout": 600, "async": true },
          { "type": "command", "command": "simkeep pending --hook", "timeout": 15 }
        ]
      }
    ]
  }
}
```

## Simulators, as Xcode's menu shows them

| Kind | Name | Lifecycle |
|---|---|---|
| Role | `[Role] <role> (<model>)` | Generated. `[roles] latest` on the newest runtime, `[roles] older` on every other kept major. Replaced when new hardware or a runtime changes the pick |
| Saved | a plain name | Yours, holding data. Always exist on their rule's runtime; a move to a new runtime asks first |
| Throwaway | `[Tmp] <owner> (<model>)` | `simkeep sim new`, returned with `simkeep sim rm`. Shut down after `max_booted_hours` booted and unused; returned when its owner folder is gone or after `max_idle_days` unused |
| Spare | `[Tmp] spare (<model>)` | A returned throwaway, erased, waiting for the next `simkeep sim new`. At most `max_spares`; deleted after `spare_max_idle_days` |
| Test clones | Xcode's `XCTestDevices` | Deleted a day after a killed parallel test run |
| Previews | Xcode's Previews set | Deleted after a week unused |
| Outside the rules | anything else | Reported, or with `delete-never-used`, deleted if never booted |

Names lead with their kind because Xcode's run destination menu sorts by name within each
OS, ignoring case. `[Role]`, then `[Tmp]`, gather at the top, and your saved simulators
follow. The OS is not in the name: the menu shows it on every row, and the toolbar adds
"(26.5)" when a name repeats on another OS. Names never contain commas, which break
`xcodebuild -destination name=...`.

Roles: `daily-phone` (the newest "iPhone N Pro"), `daily-ipad` (the newest "iPad (...)"),
`smallest-phone`, `smallest-faceid-phone`, `narrowest-phone`, `largest-phone`, `foldable`,
`smallest-ipad`, `largest-ipad`. Size is screen area in points, and a tie goes to the
newer model. When one device fills several roles, they share a simulator ("Smallest Phone
+ Narrowest Phone"). `simkeep roles` shows each pick per iOS version.

## Throwaway simulators for tests and agents

`simkeep sim new` makes a simulator owned by the current git worktree (or `--owner`) and
prints, with `--json`, the exact `xcodebuild -destination` and fastlane `device` strings.

- **The default device** is `[ephemeral] default_device`: a device type name (`"iPhone 17
  Pro"`), a role (`"smallest-faceid-phone"`), or empty for the `daily-phone` role.
  `--device` and `--role` pick another for one call.
- **Fuzzing:** `simkeep sim new --fuzz` picks at random from the `phone` pool (the daily,
  smallest, smallest Face ID and largest phones), so test runs meet different screen sizes
  and both Face ID and Touch ID over time. `--fuzz ipad` uses the iPad pool. The pick and
  its seed are printed, and `--fuzz phone --seed 42` repeats a pick to reproduce a failure.
  Pools are made of roles, so they follow new hardware. Define your own in `[pools]` (an
  entry can name a runtime: `"smallest-phone@18"`), list them with `simkeep pools`, and
  set `default_device = "pool:phone"` to fuzz on every `sim new`.
- **Face ID and Touch ID:** a new simulator is booted and enrolled, so
  LocalAuthentication reports biometrics as available. `--no-biometrics` leaves it shut
  down and not enrolled, and `enroll_biometrics = false` turns this off for good.
  Enrollment is lost on every shutdown; `simkeep sim boot <udid>` boots and enrolls again
  (`--no-biometrics` to test the not-enrolled path). Simulators Xcode clones for
  parallel testing boot fresh, so they are not enrolled.
- **Returning it:** `simkeep sim rm` with no argument returns every throwaway the current
  worktree made (`--owner PATH` for another folder; a udid or name for just one). The skill
  has agents do this when their task is done. `--delete` deletes it instead.
- **Reuse:** a returned simulator is shut down, erased and kept as a spare (about 20 MB),
  and the next `sim new` for the same model and iOS erases it again, renames it and hands
  it out. Its udid stays the same, so a tool that asks permission once per simulator, such
  as the Claude app's "Always allow", does not ask again for a simulator you allowed.
  simkeep keeps up to `max_spares` (12) and deletes one nobody took for
  `spare_max_idle_days` (30); `max_spares = 0` turns reuse off.
- **What is running:** booted simulators often have no window, so `simkeep status` opens
  with a count of what is booted and `simkeep sim ls --booted` lists each one with its
  owner and uptime.
- **If nobody returns it:** the next run shuts down a throwaway that has been booted
  longer than `max_booted_hours` (4) with nothing using it, and returns it once its
  worktree is gone or after `max_idle_days` (3) unused. `simkeep sim boot <udid>` brings
  a shut-down one back, enrolled again.

## What it does on its own, and what waits for you

Without asking, it:
- creates, renames and deletes role simulators;
- returns (erases) throwaway simulators whose owner is gone, deletes extra or old spares,
  test clones and stale Previews simulators, and shuts down throwaways left booted and unused;
- deletes runtimes the rules don't keep, when none of your simulators are on them;
- downloads missing runtimes, with `downloads = "auto"`.

Only after `simkeep apply --approve <id>` (ids from `simkeep plan`), it:
- moves a saved simulator to a new runtime, which loses its app data;
- deletes a runtime that still holds simulators you have used;
- deletes a saved simulator's duplicate or older copy;
- downloads a runtime, with `downloads = "ask"` (the default) or when disk space is short.

Nothing is deleted or erased while a running process names it (for example
`xcodebuild -destination id=...`), or while it is booted, except a throwaway whose
worktree is gone: that one is shut down first. Each destructive step re-checks right before
it runs.
simkeep never changes the minimum iOS by itself.

## Runtimes and the minimum iOS

`min_ios = 17` keeps every major from iOS 17 up to the newest SDK of any installed Xcode.
Each one is on the newest final release in Apple's public simulator runtime catalog, the
file Xcode's Components settings read, which simkeep caches for a day. A newer release
replaces the installed one once it is installed. A release newer than every installed
Xcode's SDK waits for an Xcode update.

Three things are kept apart:
- an Xcode's **SDK** is what it builds with;
- your app's **minimum iOS** is the oldest version it runs on;
- a **runtime** is the iOS version a simulator runs.

Runtimes are shared by every Xcode on the Mac, so the range spans all of them. Xcodes are
found in `/Applications` and `~/Applications` (and one folder down), plus whatever
`xcode-select` points at. A device-specific runtime build, one that runs only a single
device, is kept too: the newest one per device.

Each Xcode downloads runtimes itself, and what its command line offers is narrower than what
it can run. For example, Xcode 27's `xcodebuild -downloadPlatform` fetches only iOS 26 and
later, while its Settings > Components > Add Platforms… window offers iOS 17 and later.
simkeep asks each installed Xcode in turn and remembers which versions each one refuses.
When a newer release in your range is one no command line downloads, `simkeep plan` lists
it under "Install by hand". Install it from that window, and the next run moves your
simulators to it (saved ones after your OK).

`simkeep min-ios` shows the minimum, each Xcode, and the apps built on this Mac with the
minimum iOS each was built for, read from the built apps in DerivedData. From that record:
- an app built with an older minimum than the rules keep prompts a suggestion to lower it;
- after 30 days of watching, if no app built in that time needs the oldest major kept,
  simkeep suggests raising the minimum. `simkeep min-ios --keep` asks again in 30 days.

## Commands

```text
simkeep init [--min-ios N]          write the rules file
simkeep status [--json]             runtimes and simulators, by kind, and what is booted
simkeep plan [--json]               what apply would change
simkeep apply [--approve ID]... [--approve-all] [--quiet] [--notify]
simkeep pending [--hook]            what the last run left waiting for an OK
simkeep roles                       which device fills each role, per iOS
simkeep min-ios [N | --keep]        show, set, or keep the oldest iOS kept
simkeep log [-n N]                  what simkeep did
simkeep pools                       the pools --fuzz picks from, and today's devices
simkeep sim new [--device NAME | --role ROLE | --fuzz [POOL] [--seed N]] [--runtime latest|oldest|18|18.6]
                [--no-biometrics] [--owner PATH] [--json]
simkeep sim boot <udid|name> [--no-biometrics] [--force]
simkeep sim rm [<udid|name> [--force] | --owner PATH] [--delete]   no argument: this worktree's throwaways
simkeep sim ls [--all | --booted] [--json]
simkeep sim adopt <name> [--as NAME] [--runtime SPEC] [--on-update ask|recreate|pin]
simkeep sim rename <old> <new>
```

## Configuration

`~/.config/simkeep/rules.toml` (`SIMKEEP_CONFIG` sets the folder). `simkeep init` writes the
commented example from [`simkeep/rules.example.toml`](simkeep/rules.example.toml). It covers:
- `[runtimes]`: `min_ios`, `downloads`, `also_keep`;
- `[[permanent]]` saved simulators: what happens to each when its runtime moves on (`ask`,
  `recreate` or `pin`);
- `[roles]`: the roles to keep on the latest and older runtimes;
- `[ephemeral]`: the default device, Face ID / Touch ID enrollment, and how long a
  throwaway simulator may stay booted or idle, and how many returned ones to keep;
- `[pools]`: the pools `sim new --fuzz` picks from;
- `[unmanaged]`: what to do with simulators outside the rules.

## Files and privacy

- Rules: `~/.config/simkeep/rules.toml`.
- State and log: `~/.local/state/simkeep/` (`SIMKEEP_STATE` sets the folder).
- Network: simkeep fetches only Apple's public runtime catalog, plus runtime downloads
  through `xcodebuild`. It sends no telemetry.

## simctl behaviour it relies on

- Screen sizes come from each device type's `capabilities.plist`: the `integrated` display,
  at `canvasWidth/Height` when present (downsampled panels) or else `width/height`, divided
  by `scale`. Two integrated displays mean a foldable.
- A runtime identifier with a suffix (`iOS-27-2-iPhone19-4`) is a build that supports only
  its own device. It is never "the" runtime for its version.
- `simctl runtime delete` can exit with 30 ("did not reclaim its MobileAsset"). The runtime
  is unregistered, but its image stays. simkeep re-registers it with `simctl runtime
  scan-and-mount` and deletes it on the next run. Exit 24 means a delete is already in
  progress.
- Stopping `xcodebuild -downloadPlatform` does not stop the download: a system service
  finishes it and leaves an unregistered image, which simkeep registers and cleans up the
  same way.
- `du` overstates simulator disk use, because APFS clones share blocks. `apply` reports
  free space before and after.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

```bash
python3 -m simkeep plan      # run from a checkout
```

To release:
1. Set `__version__` in `simkeep/__init__.py`, commit, tag `vX.Y.Z` and push the tag.
2. Run `scripts/update-formula.sh X.Y.Z` to point `Formula/simkeep.rb` at the tag's
   tarball, then commit and push.

## License

[MIT](LICENSE)
