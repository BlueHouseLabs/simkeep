import tomllib
import unittest
from datetime import datetime, timedelta, timezone

from simkeep.model import Device, DeviceType, Inventory, Runtime, short_model
from simkeep.planner import owned_by, kept_builds, pick_role, plan, resolve
from simkeep.rules import Permanent, Rules, parse
from simkeep.state import State

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
RT = "com.apple.CoreSimulator.SimRuntime."
DT = "com.apple.CoreSimulator.SimDeviceType."

SE = DeviceType(DT + "SE", "iPhone SE (3rd generation)", "iPhone", ((375, 667),), (15, 4), "touch")
MINI = DeviceType(DT + "mini", "iPhone 13 mini", "iPhone", ((375, 812),), (15, 0), "face")
I15 = DeviceType(DT + "15", "iPhone 15", "iPhone", ((393, 852),), (17, 0), "face")
I15PRO = DeviceType(DT + "15pro", "iPhone 15 Pro", "iPhone", ((393, 852),), (17, 0), "face")
I17 = DeviceType(DT + "17", "iPhone 17", "iPhone", ((402, 874),), (26, 0), "face")
I17PRO = DeviceType(DT + "17pro", "iPhone 17 Pro", "iPhone", ((402, 874),), (26, 0), "face")
MAX = DeviceType(DT + "max", "iPhone 17 Pro Max", "iPhone", ((440, 956),), (26, 0), "face")
PAD_9 = DeviceType(DT + "pad9", "iPad (9th generation)", "iPad", ((810, 1080),), (15, 0), "touch")
PAD_A16 = DeviceType(DT + "pada16", "iPad (A16)", "iPad", ((820, 1180),), (18, 3), "touch")
PAD_MINI = DeviceType(DT + "padmini", "iPad mini (A17 Pro)", "iPad", ((744, 1133),), (18, 1), "touch")
PAD_13 = DeviceType(DT + "pad13", "iPad Pro 13-inch (M5)", "iPad", ((1032, 1376),), (26, 0), "face")
DUO = DeviceType(DT + "duo", "iPhone Duo", "iPhone", ((466, 678), (669, 951)), (27, 1), "touch")
TYPES = {t.identifier: t for t in (SE, MINI, I15, I15PRO, I17, I17PRO, MAX, PAD_9, PAD_A16, PAD_MINI, PAD_13, DUO)}

OLD_TYPES = frozenset({SE.identifier, MINI.identifier, I15.identifier, I15PRO.identifier, PAD_9.identifier,
                       PAD_MINI.identifier, PAD_13.identifier})
NEW_TYPES = frozenset({SE.identifier, I15.identifier, I17.identifier, I17PRO.identifier, MAX.identifier,
                       PAD_A16.identifier, PAD_MINI.identifier, PAD_13.identifier})


def runtime(version, build, ident=None, supported=NEW_TYPES, active=True, image=None):
    v = tuple(int(x) for x in version.split("."))
    return Runtime(
        identifier=RT + (ident or f"iOS-{v[0]}-{v[1]}"), version=v, build=build,
        image_id=image or f"img-{build}", active=active, supported_types=supported, size_bytes=8_000_000_000,
    )


R175 = runtime("17.5", "21F79", supported=OLD_TYPES)
R184 = runtime("18.4", "22E238", supported=OLD_TYPES)
R185 = runtime("18.5", "22F77", supported=OLD_TYPES)
R265 = runtime("26.5", "23F77")
R270 = runtime("27.0", "24A434")
R272 = runtime("27.2", "24B8117")
RDUO = runtime("27.2", "24B91016s", ident="iOS-27-2-iPhone19-4", supported=frozenset({DUO.identifier}))
ALL = [R175, R184, R185, R265, R270, R272, RDUO]


def device(name, rt, dtype=I17, udid=None, set="default", last_used=None, state="Shutdown",
           available=True, modified=None):
    return Device(
        udid=udid or f"U-{name}-{rt.build}", name=name, set=set, runtime_id=rt.identifier,
        type_id=dtype.identifier, state=state, available=available, last_used=last_used,
        modified=modified,
    )


def inv(devices=(), runtimes=ALL, busy=(), sdk=(27, 2), **kw):
    return Inventory(now=NOW, runtimes=list(runtimes), devicetypes=TYPES, devices=list(devices),
                     busy=set(busy), sdk_version=sdk, **kw)


RULES = Rules(min_major=17, also_keep=("24B91016s",), roles_latest=(), roles_older=())


def ids(p, approval=None):
    return sorted(a.id for a in p.actions if approval is None or a.needs_approval == approval)



class DeviceSpecificRuntimes(unittest.TestCase):
    """A runtime build only one device runs on (an identifier with a suffix) is that
    device's only way to run: kept without also_keep, newest build per device."""
    RULES = Rules(min_major=17, roles_latest=(), roles_older=())

    def test_kept_without_also_keep(self):
        self.assertIn(RDUO.build, kept_builds(inv(), self.RULES))

    def test_only_the_newest_build_for_its_device(self):
        older = runtime("27.1", "24A5001s", ident="iOS-27-1-iPhone19-4", supported=RDUO.supported_types)
        kept = kept_builds(inv(runtimes=ALL + [older]), self.RULES)
        self.assertIn(RDUO.build, kept)
        self.assertNotIn(older.build, kept)

    def test_not_below_the_minimum(self):
        self.assertNotIn(RDUO.build, kept_builds(inv(), Rules(min_major=28, roles_latest=(), roles_older=())))

class RuntimeRules(unittest.TestCase):
    def test_keeps_latest_per_major_and_pinned_builds(self):
        self.assertEqual(kept_builds(inv(), RULES), {"21F79", "22F77", "23F77", "24B8117", "24B91016s"})

    def test_min_major_drops_older_majors(self):
        rules = Rules(min_major=18, also_keep=(), roles_latest=(), roles_older=())
        self.assertNotIn("21F79", kept_builds(inv(), rules))

    def test_older_point_releases_are_deleted_automatically(self):
        p = plan(inv(), RULES, State())
        self.assertEqual(ids(p, approval=False), ["runtime:22E238", "runtime:24A434"])

    def test_runtime_hosting_a_used_simulator_waits_for_an_ok(self):
        used = device("My Phone", R270, last_used=NOW - timedelta(days=1))
        p = plan(inv([used]), RULES, State())
        action = next(a for a in p.actions if a.id == "runtime:24A434")
        self.assertTrue(action.needs_approval)
        self.assertIn("My Phone", action.reason)

    def test_never_used_simulators_do_not_block_a_runtime(self):
        stock = device("iPhone 17", R270)
        p = plan(inv([stock]), RULES, State())
        self.assertFalse(next(a for a in p.actions if a.id == "runtime:24A434").needs_approval)

    def test_runtime_in_use_by_a_build_is_left_alone(self):
        test_sim = device("iPhone 16 Pro", R184, dtype=I15)
        p = plan(inv([test_sim], busy={test_sim.udid}), RULES, State())
        self.assertNotIn("runtime:22E238", ids(p))
        self.assertTrue(any("waits" in n for n in p.notes))

    def test_booted_clone_also_holds_its_runtime(self):
        clone = device("Clone 1 of iPhone 17", R270, set="clones", state="Booted")
        self.assertNotIn("runtime:24A434", ids(plan(inv([clone]), RULES, State())))

    def test_missing_sdk_runtime_is_a_download_that_needs_an_ok(self):
        p = plan(inv(sdk=(27, 3)), RULES, State())
        self.assertEqual(ids(p, approval=True), ["download:27.3"])

    def test_resolve_falls_back_to_the_special_runtime_for_its_device(self):
        kept = kept_builds(inv(), RULES)
        self.assertEqual(resolve("latest", inv(), kept, DUO.identifier), RDUO)
        self.assertEqual(resolve("latest", inv(), kept, I17.identifier), R272)
        self.assertEqual(resolve("18", inv(), kept), R185)
        self.assertIsNone(resolve("16", inv(), kept))

    def test_image_left_behind_is_reclaimed_then_forgotten(self):
        state = State({"pending_reclaim": {"24A434": "x", "24A94425": "y"}})
        runtimes = [r for r in ALL if r is not R270]
        p = plan(inv(runtimes=runtimes, unregistered_assets={"24A434": "/assets/a"}), RULES, state)
        self.assertIn("reclaim", ids(p))
        self.assertIn("forget:24A94425", ids(p))


class PermanentRules(unittest.TestCase):
    def rules(self, **kw):
        entry = Permanent(name=kw.pop("name", "QA Phone"), device=kw.pop("device", "iPhone 17"), **kw)
        return Rules(min_major=17, also_keep=("24B91016s",), permanent=(entry,), roles_latest=(), roles_older=())

    def test_missing_permanent_is_created_on_its_runtime(self):
        p = plan(inv(), self.rules(), State())
        create = next(a for a in p.actions if a.kind == "device_create")
        self.assertEqual(create.args["runtime"], R272.identifier)
        self.assertFalse(create.needs_approval)

    def test_moving_to_a_new_runtime_asks_first(self):
        old = device("QA Phone", R265, last_used=NOW)
        move = next(a for a in plan(inv([old]), self.rules(), State()).actions if a.kind == "device_move")
        self.assertTrue(move.needs_approval)
        self.assertEqual(move.args["old"], old.udid)

    def test_recreate_moves_without_asking(self):
        old = device("QA Phone", R265, last_used=NOW)
        p = plan(inv([old]), self.rules(on_update="recreate"), State())
        self.assertFalse(next(a for a in p.actions if a.kind == "device_move").needs_approval)

    def test_pin_keeps_the_runtime_it_is_on(self):
        old = device("QA Phone", R184, dtype=I15, last_used=NOW)
        p = plan(inv([old]), self.rules(device="iPhone 15", runtime="18", on_update="pin"), State())
        self.assertIn("22E238", p.kept_builds)
        self.assertNotIn("runtime:22E238", ids(p))

    def test_up_to_date_permanent_needs_nothing(self):
        current = device("QA Phone", R272, last_used=NOW)
        self.assertEqual([a for a in plan(inv([current]), self.rules(), State()).actions
                          if a.kind.startswith("device")], [])

    def test_major_version_rule(self):
        p = plan(inv(), self.rules(device="iPhone 15", runtime="18"), State())
        create = next(a for a in p.actions if a.kind == "device_create")
        self.assertEqual(create.args["runtime"], R185.identifier)


class Roles(unittest.TestCase):
    rules = Rules(min_major=17, also_keep=("24B91016s",))  # the default role sets

    def targets(self, devices=()):
        return {(t.name, t.runtime.build) for t in plan(inv(devices), self.rules, State()).roles}

    def test_latest_os_gets_every_role_named_by_role_then_model(self):
        names = {name for name, build in self.targets() if build in ("24B8117", "24B91016s")}
        self.assertEqual(names, {
            "[Role] Daily Phone (iPhone 17 Pro)",
            "[Role] Smallest Phone (iPhone SE 3rd gen)",
            "[Role] Smallest Face ID Phone (iPhone 15)",
            "[Role] Largest Phone (iPhone 17 Pro Max)",
            "[Role] Foldable (iPhone Duo)",
            "[Role] Daily iPad (iPad A16)",
            "[Role] Smallest iPad (iPad mini A17 Pro)",
            "[Role] Largest iPad (iPad Pro 13-inch M5)",
        })

    def test_every_older_major_gets_the_size_roles_with_the_same_names(self):
        for build in ("21F79", "22F77", "23F77"):
            names = {name for name, b in self.targets() if b == build}
            self.assertEqual(len(names), 4, build)
            self.assertNotIn("[Role] Daily Phone (iPhone 17 Pro)", names)
        self.assertIn(("[Role] Smallest Phone (iPhone SE 3rd gen)", "21F79"), self.targets())
        self.assertIn(("[Role] Smallest Phone (iPhone SE 3rd gen)", "23F77"), self.targets())

    def test_only_the_latest_build_of_a_major_gets_roles(self):
        self.assertFalse(any(build == "22E238" for _, build in self.targets()))

    def test_roles_one_device_fills_share_a_simulator(self):
        rules = Rules(min_major=17, also_keep=(), roles_latest=("smallest-phone", "narrowest-phone"), roles_older=())
        names = [t.name for t in plan(inv(), rules, State()).roles]
        self.assertEqual(names, ["[Role] Smallest Phone + Narrowest Phone (iPhone SE 3rd gen)"])

    def test_foldable_uses_the_special_runtime(self):
        duo = [t for t in plan(inv(), self.rules, State()).roles if "foldable" in t.roles]
        self.assertEqual([(t.devicetype, t.runtime) for t in duo], [(DUO, RDUO)])

    def test_existing_role_simulators_are_kept_renamed_or_removed(self):
        keep = device("[Role] Largest Phone (iPhone 17 Pro Max)", R272, dtype=MAX)
        legacy = device("[outlier] largest-phone · iOS 27.2 · iPhone SE", R272, dtype=SE)
        stale = device("[Role] Largest Phone (iPhone 15)", R265, dtype=I15)
        p = plan(inv([keep, legacy, stale]), self.rules, State())
        kinds = {a.args.get("udid"): a for a in p.actions if "udid" in a.args}
        self.assertNotIn(keep.udid, kinds)
        self.assertEqual(kinds[legacy.udid].kind, "device_rename")
        self.assertEqual(kinds[legacy.udid].args["name"], "[Role] Smallest Phone (iPhone SE 3rd gen)")
        self.assertEqual(kinds[stale.udid].kind, "device_delete")

    def test_kinds(self):
        sims = [device("[Role] Foldable (iPhone Duo)", RDUO, dtype=DUO), device("[Tmp] x (iPhone 17)", R272),
                device("QA", R272), device("iPhone 17", R272)]
        rules = Rules(min_major=17, permanent=(Permanent("QA", "iPhone 17"),), roles_latest=(), roles_older=())
        kinds = plan(inv(sims), rules, State()).kinds
        self.assertEqual([kinds[d.udid] for d in sims], ["role", "ephemeral", "permanent", "unmanaged"])


class RolePicks(unittest.TestCase):
    def test_size_tie_goes_to_the_newer_model(self):
        se2 = DeviceType(DT + "se2", "iPhone SE (2nd generation)", "iPhone", ((375, 667),), min_runtime=(13, 4))
        self.assertEqual(pick_role("smallest-phone", [se2, SE]), SE)
        self.assertEqual(pick_role("narrowest-phone", [SE, se2]), SE)

    def test_foldable_is_not_a_phone_candidate(self):
        self.assertNotEqual(pick_role("largest-phone", [I17, DUO]), DUO)
        self.assertNotEqual(pick_role("daily-phone", [I17, DUO]), DUO)

    def test_daily_phone_is_the_newest_pro_not_the_max(self):
        self.assertEqual(pick_role("daily-phone", [I15PRO, I17, I17PRO, MAX, SE]), I17PRO)

    def test_daily_phone_falls_back_to_the_newest_face_id_phone(self):
        self.assertEqual(pick_role("daily-phone", [SE, I15, I17, MAX]), I17)

    def test_daily_ipad_is_the_newest_base_ipad(self):
        self.assertEqual(pick_role("daily-ipad", [PAD_9, PAD_A16, PAD_MINI, PAD_13]), PAD_A16)
        self.assertIsNone(pick_role("daily-ipad", [PAD_MINI, PAD_13]))

    def test_smallest_face_id_phone_skips_touch_id(self):
        self.assertEqual(pick_role("smallest-faceid-phone", [SE, MINI, I17]), MINI)
        self.assertIsNone(pick_role("smallest-faceid-phone", [SE]))

    def test_short_model_names(self):
        self.assertEqual(short_model("iPhone SE (3rd generation)"), "iPhone SE 3rd gen")
        self.assertEqual(short_model("iPad Pro 13-inch (M5) (16GB)"), "iPad Pro 13-inch M5 16GB")
        self.assertEqual(short_model("iPhone 18 Pro"), "iPhone 18 Pro")


class Throwaways(unittest.TestCase):
    def test_reaped_when_its_worktree_is_gone(self):
        tmp = device("[tmp] review-1 · iPhone 17", R272, last_used=NOW)
        state = State({"ephemeral": {tmp.udid: {"owner": "/gone"}}})
        p = plan(inv([tmp]), RULES, state, path_exists=lambda path: False)
        self.assertIn(f"return:{tmp.udid}", ids(p, approval=False))

    def test_left_booted_with_its_worktree_gone_it_is_shut_down_and_returned(self):
        tmp = device("[Tmp] review-1 (iPhone 17)", R272, last_used=NOW, state="Booted")
        state = State({"ephemeral": {tmp.udid: {"owner": "/gone"}}})
        p = plan(inv([tmp]), RULES, state, path_exists=lambda path: False)
        action = next(a for a in p.actions if a.id == f"return:{tmp.udid}")
        self.assertFalse(action.needs_approval)
        self.assertTrue(action.args.get("shutdown"))

    def test_left_booted_but_used_by_a_running_process_it_waits(self):
        tmp = device("[Tmp] review-1 (iPhone 17)", R272, last_used=NOW, state="Booted")
        state = State({"ephemeral": {tmp.udid: {"owner": "/gone"}}})
        p = plan(inv([tmp], busy={tmp.udid}), RULES, state, path_exists=lambda path: False)
        self.assertNotIn(f"return:{tmp.udid}", ids(p))

    def test_kept_while_its_worktree_exists_and_it_is_used(self):
        tmp = device("[tmp] review-1 · iPhone 17", R272, last_used=NOW - timedelta(hours=2))
        state = State({"ephemeral": {tmp.udid: {"owner": "/here"}}})
        self.assertNotIn(f"return:{tmp.udid}", ids(plan(inv([tmp]), RULES, state, path_exists=lambda p: True)))

    def test_reaped_after_idling(self):
        tmp = device("[tmp] x · iPhone 17", R272, last_used=NOW - timedelta(days=4))
        self.assertIn(f"return:{tmp.udid}", ids(plan(inv([tmp]), RULES, State(), path_exists=lambda p: True)))

    def test_old_style_name_is_renamed(self):
        tmp = device("[tmp] review-1 · iPhone 17 · iOS 27.2", R272, last_used=NOW)
        state = State({"ephemeral": {tmp.udid: {"owner": "/here"}}})
        rename = next(a for a in plan(inv([tmp]), RULES, state, path_exists=lambda p: True).actions
                      if a.kind == "device_rename")
        self.assertEqual(rename.args["name"], "[Tmp] review-1 (iPhone 17)")

    def booted_for(self, hours, busy=False, rules=None):
        tmp = device("[Tmp] x (iPhone 17)", R272, state="Booted", last_used=NOW - timedelta(hours=hours))
        state = State({"ephemeral": {tmp.udid: {"owner": "/here"}}})
        p = plan(inv([tmp], busy={tmp.udid} if busy else set()), rules or RULES, state, path_exists=lambda p: True)
        return tmp, [a for a in p.actions if a.id == f"shutdown:{tmp.udid}"]

    def test_booted_longer_than_the_limit_and_unused_it_is_shut_down_not_deleted(self):
        tmp, shutdowns = self.booted_for(5)
        self.assertEqual([(a.kind, a.needs_approval) for a in shutdowns], [("device_shutdown", False)])

    def test_booted_a_short_while_it_stays_up(self):
        self.assertEqual(self.booted_for(1)[1], [])

    def test_booted_long_but_used_by_a_running_process_it_stays_up(self):
        self.assertEqual(self.booted_for(5, busy=True)[1], [])

    def test_zero_turns_the_limit_off(self):
        rules = Rules(min_major=17, roles_latest=(), roles_older=(), ephemeral_max_booted_hours=0)
        self.assertEqual(self.booted_for(50, rules=rules)[1], [])

    def test_owned_by_finds_a_worktrees_throwaways_only(self):
        mine = device("[Tmp] a (iPhone 17)", R272)
        other = device("[Tmp] b (iPhone 17)", R272)
        saved = device("QA", R272)
        state = State({"ephemeral": {mine.udid: {"owner": "/w/a"}, other.udid: {"owner": "/w/b"}}})
        self.assertEqual(owned_by([mine, other, saved], state, "/w/a"), [mine])

    def test_an_idle_one_is_never_reaped_while_booted(self):
        tmp = device("[Tmp] x (iPhone 17)", R272, state="Booted", last_used=NOW - timedelta(days=10))
        state = State({"ephemeral": {tmp.udid: {"owner": "/here"}}})
        self.assertNotIn(f"return:{tmp.udid}", ids(plan(inv([tmp]), RULES, state, path_exists=lambda p: True)))


class Cleanup(unittest.TestCase):
    def test_old_clones_and_orphan_folders_go_fresh_ones_stay(self):
        old = device("Clone 2 of iPhone 17", R272, set="clones", modified=NOW - timedelta(days=3))
        fresh = device("Clone 3 of iPhone 17", R272, set="clones", modified=NOW - timedelta(hours=1))
        p = plan(inv([old, fresh], orphan_clone_dirs=[("/c/ABC", NOW - timedelta(days=5)),
                                                    ("/c/NEW", NOW)]), RULES, State())
        self.assertIn(f"delete:{old.udid}", ids(p))
        self.assertNotIn(f"return:{fresh.udid}", ids(p))
        self.assertIn("rmdir:/c/ABC", ids(p))
        self.assertNotIn("rmdir:/c/NEW", ids(p))

    def test_idle_previews_go(self):
        preview = device("iPhone 17", R272, set="previews", last_used=NOW - timedelta(days=10))
        self.assertIn(f"delete:{preview.udid}", ids(plan(inv([preview]), RULES, State())))

    def test_unavailable_simulators_go(self):
        dead = device("iPhone 16", R272, available=False)
        self.assertIn(f"delete:{dead.udid}", ids(plan(inv([dead]), RULES, State())))

    def test_unmanaged_is_reported_by_default(self):
        mine = device("Nauman's Phone", R272, last_used=None)
        p = plan(inv([mine]), RULES, State())
        self.assertNotIn(f"return:{mine.udid}", ids(p))
        self.assertTrue(any("outside your rules" in n for n in p.notes))

    def test_delete_never_used_spares_used_ones(self):
        rules = Rules(min_major=17, also_keep=(), unmanaged="delete-never-used",
                      roles_latest=(), roles_older=())
        never = device("iPhone 17 Pro", R272)
        used = device("iPhone 17", R272, last_used=NOW)
        p = plan(inv([never, used]), rules, State())
        self.assertIn(f"delete:{never.udid}", ids(p))
        self.assertNotIn(f"return:{used.udid}", ids(p))


class RulesFile(unittest.TestCase):
    def test_parse_and_problems(self):
        rules = parse({
            "runtimes": {"min_major": 18, "also_keep": ["X"]},
            "permanent": [{"name": "A", "device": "iPhone 17", "on_update": "nope"}, {"name": "A"}],
            "roles": {"latest": ["daily-phone", "tallest"], "older": []},
            "outliers": {"roles": ["narrowest-phone"]},
        })
        self.assertEqual(rules.min_major, 18)
        self.assertEqual(rules.roles_latest, ("daily-phone",))
        self.assertEqual(rules.roles_older, ())
        self.assertEqual(len(rules.problems), 4)

    def test_rename_permanent_rewrites_one_name_line(self):
        import tempfile
        from pathlib import Path
        from simkeep.rules import rename_permanent
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "rules.toml"
            path.write_text('[[permanent]]\nname = "Demo Phone (18)"\ndevice = "iPhone 15"\n'
                            '[[permanent]]\nname = "Screenshots"\ndevice = "iPhone 16"\n')
            self.assertTrue(rename_permanent("Demo Phone (18)", "Demo Phone", path))
            self.assertFalse(rename_permanent("Missing", "X", path))
            self.assertEqual([e.name for e in parse(tomllib.loads(path.read_text())).permanent],
                             ["Demo Phone", "Screenshots"])


class ThrowawayNames(unittest.TestCase):
    def test_plain_and_role_copy_names(self):
        from simkeep.cli import tmp_name_for
        self.assertEqual(tmp_name_for("review-1", "iPhone 17", None), "[Tmp] review-1 (iPhone 17)")
        self.assertEqual(tmp_name_for("review-1", "iPhone SE (3rd generation)", "smallest-phone"),
                         "[Tmp] review-1 - Smallest Phone (iPhone SE 3rd gen)")


class SavedNames(unittest.TestCase):
    def test_a_saved_name_never_takes_a_generated_prefix(self):
        from simkeep.cli import _plain
        self.assertTrue(_plain("Demo Phone"))
        self.assertTrue(_plain("iPhone 17"))
        for name in ("[Role] Daily Phone (iPhone 18 Pro)", "[Tmp] x (iPhone 17)", "[tmp] x", "[outlier] y", "[role] z"):
            self.assertFalse(_plain(name), name)


if __name__ == "__main__":
    unittest.main()


class BootedHeadline(unittest.TestCase):
    def test_counts_throwaways_and_the_rest(self):
        from simkeep.cli import booted_headline
        tmp = device("[Tmp] a (iPhone 17)", R272, state="Booted")
        role = device("[Role] Daily Phone (iPhone 17)", R272, state="Booted")
        off = device("QA", R272)
        kinds = {tmp.udid: "ephemeral", role.udid: "role", off.udid: "permanent"}
        self.assertEqual(booted_headline(inv([tmp, role, off]), kinds),
                         "Booted now: 2 (1 throwaway, 1 other); `simkeep sim ls --booted` lists them.")
        self.assertIsNone(booted_headline(inv([off]), kinds))
