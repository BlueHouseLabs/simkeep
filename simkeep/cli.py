"""simkeep: keep this Mac's iOS runtimes and simulators the way the rules say."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import __version__, biometrics, executor, inventory, picker, projects, rules as rules_mod, spares
from .model import (
    EPHEMERAL_PREFIX,
    LEGACY_EPHEMERAL_PREFIXES,
    LEGACY_ROLE_PREFIXES,
    ROLE_PREFIX,
    Inventory,
    ios_range,
    short_model,
)
from .planner import Plan, kept_builds, owned_by, permanent_rule_for, pick_role, plan as make_plan, resolve, role_targets, types_on
from .state import State, log, run_lock, state_dir

EXAMPLE = Path(__file__).resolve().parent / "rules.example.toml"


def _gb(value: float) -> str:
    return f"{value / 1e9:.1f} GB"


def _ago(when: datetime | None, now: datetime) -> str:
    if when is None:
        return "never"
    days = (now - when).total_seconds() / 86400
    return f"{days:.0f}d ago" if days >= 1 else f"{days * 24:.0f}h ago"


def _load() -> tuple[rules_mod.Rules, Inventory, State, Plan]:
    rules = rules_mod.load()
    inv = inventory.collect()
    state = State.load()
    return rules, inv, state, make_plan(inv, rules, state)


def _floor(inv: Inventory) -> int:
    return ios_range(inv)[0]


def _watch(rules: rules_mod.Rules, inv: Inventory) -> State:
    """Add the projects built since the last run to the record, and update the
    minimum-iOS suggestion from it."""
    sightings = projects.scan()

    def change(state: State) -> None:
        projects.record(state.projects, sightings)
        state.watching_since = state.watching_since or inv.now.isoformat(timespec="seconds")
        state.min_ios_advice = projects.advice(
            rules.min_major, _floor(inv), state.projects, state.watching_since,
            state.min_ios_keep_until, inv.now)

    return State.update(change)


def _advice_now(rules: rules_mod.Rules, inv: Inventory, state: State) -> str | None:
    """The suggestion with today's builds included, without saving anything."""
    seen = projects.record(json.loads(json.dumps(state.projects)), projects.scan())
    return projects.advice(rules.min_major, _floor(inv), seen,
                           state.watching_since or inv.now.isoformat(timespec="seconds"),
                           state.min_ios_keep_until, inv.now)


def _plan_json(p: Plan) -> dict:
    return {
        "actions": [
            {"id": a.id, "kind": a.kind, "summary": a.summary, "reason": a.reason,
             "needs_approval": a.needs_approval, "args": a.args}
            for a in p.actions
        ],
        "notes": p.notes,
        "kept_builds": sorted(p.kept_builds),
    }


def print_plan(p: Plan) -> None:
    if not p.actions:
        print("Nothing to do: this Mac matches the rules.")
    auto = p.automatic
    if auto:
        print(f"Automatic ({len(auto)}):")
        for action in auto:
            print(f"  {action.summary}\n      {action.reason}")
    ask = p.needs_approval
    if ask:
        print(f"\nWaiting for your OK ({len(ask)}):  simkeep apply --approve <id>")
        for action in ask:
            print(f"  [{action.id}] {action.summary}\n      {action.reason}")
    if p.by_hand:
        print(f"\nInstall by hand ({len(p.by_hand)}):")
        for text in p.by_hand:
            print(f"  {text}")
    if p.notes:
        print("\nNotes:")
        for note in p.notes:
            print(f"  {note}")


# ---------------------------------------------------------------- commands


def cmd_init(args) -> int:
    path = rules_mod.rules_path()
    if path.exists():
        print(f"{path} already exists")
        return 0
    inv = inventory.collect()
    value = args.min_ios if args.min_ios is not None else initial_min_ios(inv)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(EXAMPLE.read_text())
    rules_mod.set_min_ios(value, path)
    print(f"wrote {path} (min_ios = {value})")
    print("Next: `simkeep plan` shows what `simkeep apply` would change; nothing changes before apply.")
    return 0


def initial_min_ios(inv) -> int:
    """The oldest iOS major already installed, so a first apply drops no major:
    within the range the installed Xcodes build for; the newest SDK's major when
    no runtime is installed."""
    floor, ceiling = ios_range(inv)
    top = ceiling[0] if ceiling else None
    majors = [r.major for r in inv.runtimes if r.active and r.major >= floor and (top is None or r.major <= top)]
    if majors:
        return min(majors)
    return top if top is not None else max(floor, 1)


def cmd_plan(args) -> int:
    rules, inv, state, p = _load()
    advice = _advice_now(rules, inv, state)
    if args.json:
        print(json.dumps({**_plan_json(p), "min_ios_advice": advice}, indent=2, ensure_ascii=False))
    else:
        print_plan(p)
        if advice:
            print(f"\nMinimum iOS: {advice}")
    return 0


def cmd_apply(args) -> int:
    with run_lock() as acquired:
        if not acquired:
            if not args.quiet:
                print("another simkeep run is in progress")
            return 0
        rules, inv, state, p = _load()
        state = _watch(rules, inv)
        approved = set(args.approve or [])
        unknown = approved - {a.id for a in p.actions}
        if unknown:
            print(f"not in the current plan: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        to_run = [a for a in p.actions if not a.needs_approval or args.approve_all or a.id in approved]
        before = executor.free_bytes()
        echo = (lambda *_: None) if args.quiet else print
        if to_run and not args.quiet:
            print(f"Applying {len(to_run)} change(s):")
        result = executor.execute(
            p, approved, args.approve_all, inv.xcode_build,
            live_udids={d.udid for d in inv.devices}, echo=echo,
        )
        after = executor.free_bytes()
        log("run", done=len(result.done), skipped=len(result.skipped), failed=len(result.failed),
            waiting=len(result.waiting), freed_bytes=after - before)
        if args.quiet and (result.done or result.failed):
            print(f"simkeep: {len(result.done)} done, {len(result.failed)} failed, "
                  f"{len(result.waiting)} waiting for your OK")
        if not args.quiet:
            print(f"\nFree space: {_gb(before)} -> {_gb(after)} "
                  "(other builds writing at the same time move this too)")
            if result.waiting:
                print(f"\nWaiting for your OK ({len(result.waiting)}):")
                for action in result.waiting:
                    print(f"  [{action.id}] {action.summary}\n      {action.reason}")
            for note in p.notes:
                print(f"  note: {note}")
        fresh = [t for t in p.by_hand if t not in state.by_hand_notified]

        def remember(st: State) -> None:
            st.by_hand = list(p.by_hand)
            if args.notify:
                st.by_hand_notified = [t for t in st.by_hand_notified if t in p.by_hand] + fresh
        State.update(remember)
        if args.notify:
            for text in fresh:  # once per new release
                _notify(text)
        if not args.quiet:
            for text in p.by_hand:
                print(f"\nInstall by hand: {text}")
        if not args.quiet and state.min_ios_advice:
            print(f"\nMinimum iOS: {state.min_ios_advice}")
        if args.notify and result.waiting:
            _notify(f"{len(result.waiting)} simulator change(s) wait for your OK: simkeep plan")
        if args.notify and state.min_ios_advice and state.min_ios_advice != state.advice_notified:
            _notify(state.min_ios_advice)  # once per new suggestion
            State.update(lambda st: setattr(st, "advice_notified", st.min_ios_advice))
        return 1 if result.failed else 0


def _notify(message: str) -> None:
    script = f'display notification {json.dumps(message)} with title "simkeep"'
    subprocess.run(["osascript", "-e", script], capture_output=True)


def cmd_status(args) -> int:
    rules, inv, state, p = _load()
    default = [d for d in inv.devices if d.set == "default"]
    groups: dict[str, list] = {}
    for device in default:
        groups.setdefault(p.kinds[device.udid], []).append(device)
    clones = [d for d in inv.devices if d.set == "clones"]
    previews = [d for d in inv.devices if d.set == "previews"]
    if args.json:
        print(json.dumps({
            "free_bytes": executor.free_bytes(),
            "runtimes": [{"label": r.label, "build": r.build, "kept": r.build in p.kept_builds,
                          "size_bytes": r.size_bytes, "state": r.state} for r in inv.runtimes],
            "simulators": {kind: [d.name for d in devices] for kind, devices in groups.items()},
            "clones": len(clones) + len(inv.orphan_clone_dirs),
            "previews": len(previews),
            "pending_approval": state.pending_approval,
            "plan": _plan_json(p),
            "last_run": state.last_run,
        }, indent=2))
        return 0
    xcode_text = ", ".join(f"{x.version} ({x.build}){'*' if x.selected else ''}" for x in inv.xcodes) \
        or f"{inv.xcode_build or '?'}"
    print(f"Free space: {_gb(executor.free_bytes())}   Xcode {xcode_text}")
    headline = booted_headline(inv, p.kinds)
    if headline:
        print(headline)
    print("\nRuntimes:")
    for runtime in sorted(inv.runtimes, key=lambda r: (r.version, r.build)):
        mark = "keep" if runtime.build in p.kept_builds else "drop"
        print(f"  {mark}  {runtime.label:28} {_gb(runtime.size_bytes):>8}  {runtime.state}")
    labels = {"role": "Roles", "permanent": "Saved (permanent)", "ephemeral": "Throwaway",
              "spare": "Spare throwaways, erased, for the next `sim new`",
              "unmanaged": "Outside your rules", "unavailable": "Unavailable (runtime gone)"}
    for kind, label in labels.items():
        devices = sorted(groups.get(kind, []), key=lambda d: d.name)
        if not devices:
            continue
        print(f"\n{label} ({len(devices)}):")
        for device in devices:
            runtime = inv.active_runtime(device.runtime_id)
            extra = ""
            if kind == "ephemeral":
                extra = f"  owner {state.ephemeral.get(device.udid, {}).get('owner', '?')}"
            print(f"  {device.name:60} {runtime.label if runtime else '?':24} "
                  f"used {_ago(device.last_used, inv.now)}{extra}")
    missing = [r.name for r in rules.permanent if r.name not in {d.name for d in default}]
    if missing:
        print(f"\nPermanent, not created yet: {', '.join(missing)}")
    print(f"\nXcode test clones: {len(clones)} (+{len(inv.orphan_clone_dirs)} orphan folders)   "
          f"Previews simulators: {len(previews)}")
    if state.pending_approval:
        print(f"\nWaiting for your OK since the last run ({len(state.pending_approval)}):")
        for item in state.pending_approval:
            print(f"  [{item['id']}] {item['summary']}")
    advice = _advice_now(rules, inv, state)
    print(f"\nMinimum iOS {rules.min_major}" + (f": {advice}" if advice else " (`simkeep min-ios` for details)"))
    print(f"\nPlan: {len(p.automatic)} automatic, {len(p.needs_approval)} waiting for an OK "
          f"(`simkeep plan` lists them). Last run: {state.last_run or 'never'}")
    return 0


RULE = ("Suggest it once (what it does, what it costs, what you recommend); do it only after the user says yes to it in this conversation, never on your own.")


def cmd_pending(args) -> int:
    state = State.load()
    if not state.pending_approval and not state.min_ios_advice and not state.by_hand:
        return 0
    parts = []
    if state.pending_approval:
        lines = [f"- [{item['id']}] {item['summary']}: {item['reason']}" for item in state.pending_approval]
        parts.append(f"simkeep: {len(lines)} simulator change(s) wait for the user's OK. {RULE} "
                     "Approve one with `simkeep apply --approve <id>`.\n" + "\n".join(lines))
    if state.min_ios_advice:
        parts.append(f"simkeep suggests a change to the oldest iOS it keeps. {RULE} "
                     + state.min_ios_advice)
    if state.by_hand:
        parts.append(f"simkeep: runtimes only Xcode's Settings window installs. {RULE} Install from "
                     "Xcode > Settings > Components > Add Platforms…, never a bare `xcodebuild "
                     "-downloadPlatform`:\n" + "\n".join(f"- {t}" for t in state.by_hand))
    text = "\n\n".join(parts)
    if args.hook:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    else:
        print(text)
    return 0


def cmd_roles(args) -> int:
    rules = rules_mod.load()
    inv = inventory.collect()
    notes: list[str] = []
    targets = role_targets(inv, rules, kept_builds(inv, rules), notes)
    for target in sorted(targets, key=lambda t: (-t.runtime.version[0], -t.runtime.version[1], t.name)):
        width, height = target.devicetype.main_screen
        print(f"  iOS {'.'.join(map(str, target.runtime.version)):5} {target.name:64} "
              f"{width:.0f}x{height:.0f} pt, {target.devicetype.biometric or 'no'} ID")
    for note in notes:
        print(f"  note: {note}")
    return 0


def cmd_log(args) -> int:
    path = state_dir() / "simkeep.log"
    if not path.exists():
        return 0
    for line in path.read_text().splitlines()[-args.n:]:
        entry = json.loads(line)
        detail = entry.get("summary") or entry.get("name") or ""
        extra = entry.get("why") or entry.get("error") or entry.get("outcome") or ""
        if entry["event"] == "run":
            detail = f"run: {entry.get('done')} done, {entry.get('failed')} failed, {entry.get('waiting')} waiting"
        print(f"{entry['time']}  {entry['event']:8} {detail}  {extra}".rstrip())
    return 0


# ---------------------------------------------------------------- sim


def _owner(path: str | None) -> str:
    start = os.path.abspath(path or os.getcwd())
    proc = subprocess.run(["git", "-C", start, "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else start


def tmp_name_for(owner: str, device_name: str, role: str | None) -> str:
    """[Tmp] <worktree> (<model>), or [Tmp] <worktree> - <Role> (<model>) for a
    copy of a role. Xcode adds "(27.2)" when the name repeats on another OS."""
    label = f" - {rules_mod.ROLE_TITLES[role]}" if role else ""
    return f"{EPHEMERAL_PREFIX}{owner}{label} ({short_model(device_name)})"


def cmd_sim_new(args) -> int:
    rules = rules_mod.load()
    inv = inventory.collect()
    kept = kept_builds(inv, rules)
    target = args.role or args.device or rules.ephemeral_device or "daily-phone"
    pool = args.fuzz or (target[len("pool:"):] if target.startswith("pool:") else None)
    picked = None
    if pool:
        entries = rules.pools.get(pool)
        if not entries:
            print(f"no pool named '{pool}' (pools: {', '.join(sorted(rules.pools))})", file=sys.stderr)
            return 2
        seed = args.seed if args.seed is not None else picker.new_seed()
        target = picker.choose(entries, seed)
        picked = {"pool": pool, "entry": target, "seed": seed}
    name_part, entry_runtime = picker.parse_entry(target)
    try:
        devicetype, runtime, role = picker.resolve_target(name_part, args.runtime or entry_runtime, inv, kept)
    except LookupError as error:
        print(error, file=sys.stderr)
        return 2
    owner = _owner(args.owner)
    base_name = tmp_name_for(Path(owner).name, devicetype.name, role if (args.role or picked) else None)
    taken = {d.name for d in inv.devices if d.set == "default"}
    name = spares.free_name(base_name, taken)
    udid = spares.claim(inv, devicetype.identifier, runtime.identifier, name, owner)
    reused = udid is not None
    if not reused:
        udid = inventory.simctl("create", name, devicetype.identifier, runtime.identifier).stdout.strip()
        created = datetime.now(timezone.utc).isoformat(timespec="seconds")
        State.update(lambda s: s.ephemeral.__setitem__(udid, {"owner": owner, "created": created, "name": name}))
    log("sim-new", udid=udid, name=name, owner=owner, reused=reused, **({"picked": picked} if picked else {}))
    enroll = rules.enroll_biometrics and not args.no_biometrics
    booted = bool(enroll and devicetype.biometric)
    if booted:
        biometrics = _boot_and_enroll(udid, devicetype, enroll)
    else:
        biometrics = "not enrolled" if devicetype.biometric else "none"
    version = ".".join(map(str, runtime.version))
    if args.json:
        print(json.dumps({
            "udid": udid, "name": name, "runtime": runtime.label, "owner": owner,
            "destination": f"platform=iOS Simulator,id={udid}",
            # fastlane's device: option. On no match scan quietly falls back to
            # its default simulator, so pass this exact string.
            "fastlane_device": f"{name} ({version})",
            "booted": booted and biometrics != "failed",
            "biometrics": biometrics,
            "reused": reused,
            **({"picked": picked} if picked else {}),
        }, ensure_ascii=False))
    else:
        print(f"{udid}  {name}  (returned once {owner} is gone, or after "
              f"{rules.ephemeral_max_idle_days:g} idle days)")
        if picked:
            print(f"picked {picked['entry']} from the {pool} pool (again: --fuzz {pool} --seed {picked['seed']})")
        if booted and biometrics != "failed":
            print(f"booted; {_BIOMETRY[devicetype.biometric]}: {biometrics} (lost on shutdown: `simkeep sim boot {udid}`)")
    return 0


_BIOMETRY = {"face": "Face ID", "touch": "Touch ID"}


def _boot_and_enroll(udid: str, devicetype, enrolled: bool) -> str:
    """Boot (when needed), set Face ID / Touch ID enrollment; returns the outcome."""
    try:
        biometrics.boot(udid)
        biometrics.set_enrolled(udid, enrolled)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or "").strip().splitlines()
        print(f"could not boot or enroll {udid}: {detail[-1] if detail else error}", file=sys.stderr)
        return "failed"
    return "enrolled" if enrolled else "not enrolled"


def cmd_sim_boot(args) -> int:
    rules = rules_mod.load()
    inv = inventory.collect()
    devices = [d for d in inv.devices if d.set == "default" and args.target in (d.udid, d.name)]
    if len(devices) != 1:
        print(f"no simulator '{args.target}'" if not devices else f"'{args.target}' names {len(devices)} simulators; "
              "use the udid", file=sys.stderr)
        return 2
    device = devices[0]
    if not device.name.startswith((EPHEMERAL_PREFIX, *LEGACY_EPHEMERAL_PREFIXES)) and not args.force:
        print(f"{device.name} is not a throwaway simulator; add --force to boot it", file=sys.stderr)
        return 2
    if device.udid in State.load().spares and not args.force:
        print(f"{device.name} was returned; `simkeep sim new` hands one out", file=sys.stderr)
        return 2
    devicetype = inv.devicetypes.get(device.type_id)
    enroll = rules.enroll_biometrics and not args.no_biometrics
    if devicetype is None or not devicetype.biometric:
        try:
            biometrics.boot(device.udid)
        except subprocess.CalledProcessError:
            print(f"could not boot {device.name}", file=sys.stderr)
            return 1
        print(f"booted {device.name} (no Face ID or Touch ID on this model)")
        return 0
    outcome = _boot_and_enroll(device.udid, devicetype, enroll)
    if outcome == "failed":
        return 1
    log("sim-boot", udid=device.udid, name=device.name, biometrics=outcome)
    print(f"booted {device.name}; {_BIOMETRY[devicetype.biometric]}: {outcome}")
    return 0


def cmd_pools(args) -> int:
    rules = rules_mod.load()
    inv = inventory.collect()
    kept = kept_builds(inv, rules)
    for name in sorted(rules.pools):
        print(f"{name}  (simkeep sim new --fuzz {name})")
        for entry in rules.pools[name]:
            target, runtime_spec = picker.parse_entry(entry)
            try:
                devicetype, runtime, _ = picker.resolve_target(target, runtime_spec, inv, kept)
                print(f"  {entry:<28} {devicetype.name}, {runtime.label}")
            except LookupError as error:
                print(f"  {entry:<28} ({error})")
    default = rules.ephemeral_device or "daily-phone"
    print(f"\nDefault for `simkeep sim new`: {default}")
    return 0


def cmd_sim_rm(args) -> int:
    rules = rules_mod.load()
    state = State.load()
    if args.target is None:
        # Return every throwaway this worktree (or --owner) made.
        owner = _owner(args.owner)
        devices = owned_by(inventory.devices("default"), state, owner)
        if not devices:
            print(f"no throwaway simulators owned by {owner}")
            return 0
    else:
        devices = [d for d in inventory.devices("default") if args.target in (d.udid, d.name)]
        if not devices:
            print(f"no simulator '{args.target}'", file=sys.stderr)
            return 2
    for device in devices:
        if not device.name.startswith((EPHEMERAL_PREFIX, *LEGACY_EPHEMERAL_PREFIXES)) and not args.force:
            print(f"{device.name} is not a throwaway simulator; add --force to delete it", file=sys.stderr)
            return 2
        # A returned simulator goes to another worktree under the same udid, so an old
        # udid must not take it away from there.
        holder = state.ephemeral.get(device.udid, {}).get("owner")
        if holder and holder != _owner(args.owner) and not args.force:
            print(f"{device.name} belongs to {holder}; add --force to return it anyway", file=sys.stderr)
            return 2
        if device.udid in state.spares and not args.delete:
            print(f"{device.name} is returned already; add --delete to delete it")
            continue
        throwaway = device.name.startswith((EPHEMERAL_PREFIX, *LEGACY_EPHEMERAL_PREFIXES))
        if throwaway and device.available and rules.max_spares > 0 and not args.delete:
            try:
                spare = spares.give_back(device.udid)
                log("sim-return", udid=device.udid, name=device.name, spare=spare)
                print(f"returned {device.name}: shut down, erased and kept for the next `simkeep sim new`")
                continue
            except subprocess.CalledProcessError as error:
                print(f"could not erase {device.name}, deleting it: {(error.stderr or '').strip()}", file=sys.stderr)
        if device.booted:
            inventory.simctl("shutdown", device.udid, check=False)
        inventory.simctl("delete", device.udid)
        State.update(lambda s: (s.ephemeral.pop(device.udid, None), s.spares.pop(device.udid, None)))
        log("sim-rm", udid=device.udid, name=device.name)
        print(f"deleted {device.name}")
    return 0


def cmd_sim_ls(args) -> int:
    rules, inv, state, p = _load()
    rows = []
    for device in inv.devices:
        if device.set != "default":
            continue
        kind = p.kinds[device.udid]
        if kind not in ("permanent", "role", "ephemeral", "spare") and not args.all and not args.booted:
            continue
        if args.booted and not device.booted:
            continue
        runtime = inv.active_runtime(device.runtime_id)
        rows.append({
            "udid": device.udid, "name": device.name, "kind": kind, "state": device.state,
            "runtime": runtime.label if runtime else None,
            "last_used": device.last_used.isoformat() if device.last_used else None,
            "owner": state.ephemeral.get(device.udid, {}).get("owner"),
        })
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    if args.booted:
        if not rows:
            print("No simulators are booted.")
            return 0
        print(f"{len(rows)} booted:")
        for row, device in sorted(((r, d) for r in rows for d in inv.devices if d.udid == r["udid"]),
                                  key=lambda pair: pair[0]["name"]):
            up = f"up {_hours(inv.now - device.last_used)}" if device.last_used else ""
            owner = f"  owner {row['owner']}" if row["owner"] else ""
            print(f"  {row['kind']:10} {row['udid']}  {row['name']:60} {up}{owner}")
        print("\nReturn a throwaway with `simkeep sim rm <udid> --force` (shut down and erased); "
              "`xcrun simctl shutdown <udid>` stops any simulator.")
        return 0
    for row in sorted(rows, key=lambda r: (r["kind"], r["name"])):
        print(f"  {row['kind']:10} {row['udid']}  {row['name']:60} {row['runtime'] or '?':24} {row['state']}")
    return 0


def _hours(delta) -> str:
    hours = delta.total_seconds() / 3600
    return f"{hours * 60:.0f} min" if hours < 1 else f"{hours:.1f} h"


def booted_headline(inv, kinds: dict[str, str]) -> str | None:
    """One line on what is running, for `simkeep status`."""
    booted = [d for d in inv.devices if d.set == "default" and d.booted]
    if not booted:
        return None
    throwaway = sum(1 for d in booted if kinds.get(d.udid) == "ephemeral")
    other = len(booted) - throwaway
    parts = ([f"{throwaway} throwaway"] if throwaway else []) + ([f"{other} other"] if other else [])
    return f"Booted now: {len(booted)} ({', '.join(parts)}); `simkeep sim ls --booted` lists them."


_GENERATED = (ROLE_PREFIX, EPHEMERAL_PREFIX, *LEGACY_ROLE_PREFIXES, *LEGACY_EPHEMERAL_PREFIXES)


def _plain(name: str) -> bool:
    """A saved simulator's name: plain, never one of the generated prefixes."""
    return not name.lower().startswith(tuple(p.lower() for p in _GENERATED))


def cmd_sim_adopt(args) -> int:
    rules = rules_mod.load()
    if any(r.name == args.name for r in rules.permanent):
        print(f"'{args.name}' is already permanent")
        return 0
    if args.name.startswith((ROLE_PREFIX, EPHEMERAL_PREFIX, *LEGACY_ROLE_PREFIXES, *LEGACY_EPHEMERAL_PREFIXES)):
        print("role and throwaway simulators are managed already", file=sys.stderr)
        return 2
    inv = inventory.collect()
    matches = [d for d in inv.devices if d.set == "default" and d.name == args.name and d.available]
    if not matches:
        print(f"no simulator named '{args.name}'", file=sys.stderr)
        return 2
    if len(matches) > 1:
        print(f"{len(matches)} simulators are named '{args.name}'; rename one first", file=sys.stderr)
        return 2
    name = args.as_name or args.name
    if not _plain(name):
        print(f"'{name}': a saved simulator's name has no [Role] or [Tmp] prefix", file=sys.stderr)
        return 2
    if any(r.name == name for r in rules.permanent):
        print(f"'{name}' is already a permanent simulator's name", file=sys.stderr)
        return 2
    rule = permanent_rule_for(matches[0], inv, kept_builds(inv, rules))
    rule = rules_mod.Permanent(name=name, device=rule.device, runtime=args.runtime or rule.runtime,
                               on_update=args.on_update or rule.on_update)
    if name != matches[0].name:
        inventory.simctl("rename", matches[0].udid, name)
        log("sim-rename", udid=matches[0].udid, name=name, old=matches[0].name)
    rules_mod.append_permanent(rule)
    print(f"saved: {rule.name} ({rule.device}, runtime {rule.runtime}, on_update {rule.on_update})")
    return 0


def cmd_sim_rename(args) -> int:
    """Rename a saved (permanent) simulator: the device and its rule together."""
    rules = rules_mod.load()
    if not any(r.name == args.old for r in rules.permanent):
        print(f"'{args.old}' is not a saved simulator in the rules", file=sys.stderr)
        return 2
    new = args.new
    if not _plain(new):
        print(f"'{new}': a saved simulator's name has no [Role] or [Tmp] prefix", file=sys.stderr)
        return 2
    if any(r.name == new for r in rules.permanent):
        print(f"'{new}' is already a saved simulator's name", file=sys.stderr)
        return 2
    devices = [d for d in inventory.devices("default") if d.name == args.old]
    if not rules_mod.rename_permanent(args.old, new):
        print(f"could not find exactly one `name = \"{args.old}\"` line in the rules file", file=sys.stderr)
        return 2
    for device in devices:
        inventory.simctl("rename", device.udid, new)
        log("sim-rename", udid=device.udid, name=new, old=args.old)
    print(f"{args.old} -> {new}" + ("" if devices else " (rule only; simkeep creates it on the next run)"))
    return 0


def cmd_min_ios(args) -> int:
    rules = rules_mod.load()
    inv = inventory.collect()
    state = State.load()
    floor, sdk = ios_range(inv)[0], (ios_range(inv)[1] or (0,))[0]
    if args.keep:
        until = inv.now + timedelta(days=projects.WINDOW_DAYS)

        def keep(st: State) -> None:
            st.min_ios_keep_until = until.isoformat(timespec="seconds")
            st.min_ios_advice = None
        State.update(keep)
        log("min-ios-keep", min_ios=rules.min_major, until=until.isoformat(timespec="seconds"))
        print(f"Keeping iOS {rules.min_major} and up; simkeep asks again after {until:%Y-%m-%d} "
              "if no project needs it by then.")
        return 0
    if args.value is None:
        print(f"Oldest iOS kept: {rules.min_major} (rules file), up to iOS {sdk}, the newest any Xcode here builds with.")
        for x in inv.xcodes or []:
            print(f"  Xcode {x.version} ({x.build}){' [selected]' if x.selected else ''}: builds with the "
                  f"iOS {'.'.join(map(str, x.sdk))} SDK, for iOS {x.min_deployment[0]} and later")
        seen = projects.record(json.loads(json.dumps(state.projects)), projects.scan())
        latest: dict[tuple[str, tuple], str] = {}
        for name, mins in seen.items():
            for minimum, built in mins.items():
                latest[(name, minimum)] = built
        if latest:
            print(f"\nProjects built on this Mac (since {(state.watching_since or 'today')[:10]}):")
            for (name, minimum), built in sorted(latest.items(), key=lambda kv: kv[1], reverse=True):
                print(f"  {name:40} iOS {minimum:6} last built {_ago(datetime.fromisoformat(built), inv.now)}")
        else:
            print("\nNo built iOS apps seen yet.")
        advice = _advice_now(rules, inv, state)
        if advice:
            print(f"\n{advice}")
        return 0
    value = args.value
    if value < floor:
        print(f"No installed Xcode builds for iOS below {floor}; iOS {value} would never be used.", file=sys.stderr)
        return 2
    if sdk and value > sdk:
        print(f"The newest iOS any installed Xcode builds with is {sdk}.", file=sys.stderr)
        return 2
    if value == rules.min_major:
        print(f"The oldest iOS kept is already {value}.")
        return 0
    rules_mod.set_min_ios(value)

    def clear(st: State) -> None:
        st.min_ios_keep_until = None
        st.min_ios_advice = None
    State.update(clear)
    log("min-ios", old=rules.min_major, new=value)
    print(f"Oldest iOS kept: {rules.min_major} -> {value}\n")
    rules = rules_mod.load()
    print_plan(make_plan(inv, rules, State.load()))
    print("\n`simkeep apply` does the automatic part now; otherwise the next scheduled run does it.")
    return 0


# ---------------------------------------------------------------- main


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="simkeep", description=__doc__)
    parser.add_argument("--version", action="version", version=f"simkeep {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="write a rules file (keeps every iOS major already installed)")
    init.add_argument("--min-ios", type=int, help="the oldest iOS major to keep (default: the oldest installed)")
    init.set_defaults(func=cmd_init)
    status = sub.add_parser("status", help="runtimes and simulators, by kind")
    status.add_argument("--json", action="store_true")
    status.set_defaults(func=cmd_status)
    plan = sub.add_parser("plan", help="what apply would do (changes nothing)")
    plan.add_argument("--json", action="store_true")
    plan.set_defaults(func=cmd_plan)
    apply = sub.add_parser("apply", help="do the automatic changes, and the approved ones")
    apply.add_argument("--approve", action="append", metavar="ID", help="an action id from `simkeep plan`")
    apply.add_argument("--approve-all", action="store_true")
    apply.add_argument("--quiet", action="store_true", help="print only when something changed")
    apply.add_argument("--notify", action="store_true", help="macOS notification when changes wait for an OK")
    apply.set_defaults(func=cmd_apply)
    pending = sub.add_parser("pending", help="changes the last run left waiting for an OK")
    pending.add_argument("--hook", action="store_true", help="as JSON for an agent's session-start hook (Claude Code's SessionStart format)")
    pending.set_defaults(func=cmd_pending)
    sub.add_parser("roles", aliases=["outliers"], help="which device fills each role, per OS").set_defaults(func=cmd_roles)
    min_ios = sub.add_parser("min-ios", help="the oldest iOS to keep runtimes and simulators for")
    min_ios.add_argument("value", type=int, nargs="?", help="set it (a major: 15, 17, 26); omit to show it")
    min_ios.add_argument("--keep", action="store_true", help="keep the current one; ask again in 30 days")
    min_ios.set_defaults(func=cmd_min_ios)
    sub.add_parser("pools", help="the pools `sim new --fuzz` picks from, and today's devices").set_defaults(func=cmd_pools)
    log_cmd = sub.add_parser("log", help="what simkeep did")
    log_cmd.add_argument("-n", type=int, default=40)
    log_cmd.set_defaults(func=cmd_log)

    sim = sub.add_parser("sim", help="throwaway and permanent simulators").add_subparsers(dest="sim", required=True)
    new = sim.add_parser("new", help="a throwaway simulator owned by this worktree")
    which = new.add_mutually_exclusive_group()
    which.add_argument("--device", help="a device type name or a role (default from the rules)")
    which.add_argument("--role", choices=rules_mod.ROLES, help="a throwaway copy of the device that fills a role")
    which.add_argument("--fuzz", nargs="?", const="phone", metavar="POOL",
                       help="a random entry from a pool (default: phone); `simkeep pools` lists them")
    new.add_argument("--seed", type=int, help="with --fuzz: repeat an earlier pick")
    new.add_argument("--no-biometrics", action="store_true",
                     help="do not boot it to enroll Face ID / Touch ID")
    new.add_argument("--runtime", help="latest | oldest | 18 | 18.5 (default latest)")
    new.add_argument("--owner", help="the worktree or folder that owns it (default: this git worktree)")
    new.add_argument("--json", action="store_true")
    new.set_defaults(func=cmd_sim_new)
    boot = sim.add_parser("boot", help="boot a throwaway simulator and enroll Face ID / Touch ID (lost on shutdown)")
    boot.add_argument("target", help="udid or name")
    boot.add_argument("--no-biometrics", action="store_true", help="leave Face ID / Touch ID not enrolled")
    boot.add_argument("--force", action="store_true", help="also boot a simulator that is not throwaway")
    boot.set_defaults(func=cmd_sim_boot)
    rm = sim.add_parser("rm", help="return (shut down and erase, for reuse) a throwaway simulator; no argument: all this worktree's")
    rm.add_argument("target", nargs="?", help="udid or name; omit to return every throwaway this worktree made")
    rm.add_argument("--owner", help="with no target: the worktree or folder whose throwaways to return")
    rm.add_argument("--force", action="store_true", help="also return another worktree's, or delete a simulator that is not throwaway")
    rm.add_argument("--delete", action="store_true", help="delete it instead of keeping it for the next `sim new`")
    rm.set_defaults(func=cmd_sim_rm)
    ls = sim.add_parser("ls", help="managed simulators (--booted: only the running ones)")
    ls.add_argument("--all", action="store_true", help="include simulators outside the rules")
    ls.add_argument("--booted", action="store_true", help="only the booted ones, with owner and uptime")
    ls.add_argument("--json", action="store_true")
    ls.set_defaults(func=cmd_sim_ls)
    adopt = sim.add_parser("adopt", help="make an existing simulator saved (permanent): adds it to the rules")
    adopt.add_argument("name")
    adopt.add_argument("--as", dest="as_name", help="rename it as it is saved")
    adopt.add_argument("--runtime", help="latest | <major> | <major.minor> (default: what it is on)")
    adopt.add_argument("--on-update", choices=rules_mod.ON_UPDATE)
    adopt.set_defaults(func=cmd_sim_adopt)
    rename = sim.add_parser("rename", help="rename a saved simulator and its rule")
    rename.add_argument("old")
    rename.add_argument("new")
    rename.set_defaults(func=cmd_sim_rename)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        return 2
