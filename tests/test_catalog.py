import os
import plistlib
import tempfile
import time
import unittest
from pathlib import Path

from simkeep import catalog
from simkeep.inventory import parse_busy, parse_download
from simkeep.model import CatalogEntry
from simkeep.planner import kept_builds, plan, runtime_targets
from simkeep.rules import Rules, parse
from simkeep.state import State

from tests.test_planner import ALL, R175, R185, R265, R272, RDUO, inv, runtime


def entry(version, build, size=8_000_000_000):
    return CatalogEntry(tuple(int(x) for x in version.split(".")), build, size)


# What Apple offered on 2026-12-09, final releases only.
APPLE = [entry("15.5", "19F70"), entry("16.4", "20E247"), entry("17.5", "21F79"),
         entry("18.5", "22F77"), entry("18.6", "22G86"), entry("26.5", "23F77"),
         entry("27.2", "24B8117"), entry("27.3", "24C64")]
R186 = runtime("18.6", "22G86", supported=R185.supported_types)


def rules(min_ios=17, downloads="auto"):
    return Rules(min_major=min_ios, downloads=downloads, also_keep=("24B91016s",),
                 roles_latest=(), roles_older=())


def with_catalog(runtimes=ALL, free=500e9, downloading=(), floor=(15, 0), **kw):
    return inv(runtimes=runtimes, catalog=list(APPLE), free_bytes=free,
               downloading=set(downloading), min_deployment=floor, **kw)


def downloads(p):
    return [(a.args["version"], a.needs_approval) for a in p.actions if a.kind == "runtime_download"]


def deletes(p):
    return sorted(a.args.get("build", a.id) for a in p.actions if a.kind == "runtime_delete")


class Targets(unittest.TestCase):
    def test_every_major_from_the_minimum_up_to_xcode_on_its_newest_release(self):
        targets = runtime_targets(with_catalog(), rules())
        self.assertEqual({m: e.build for m, e in targets.items()},
                         {17: "21F79", 18: "22G86", 26: "23F77", 27: "24B8117"})

    def test_a_release_newer_than_xcode_waits_for_the_xcode_update(self):
        targets = runtime_targets(with_catalog(sdk=(27, 3)), rules())
        self.assertEqual(targets[27].build, "24C64")

    def test_a_lower_minimum_adds_majors(self):
        self.assertEqual(sorted(runtime_targets(with_catalog(), rules(15))), [15, 16, 17, 18, 26, 27])

    def test_a_higher_minimum_drops_majors(self):
        self.assertEqual(sorted(runtime_targets(with_catalog(), rules(26))), [26, 27])

    def test_a_minimum_below_what_xcode_builds_for_is_raised_with_a_note(self):
        notes = []
        targets = runtime_targets(with_catalog(floor=(15, 0)), rules(12), notes)
        self.assertEqual(min(targets), 15)
        self.assertIn("treated as 15", notes[0])

    def test_without_the_catalog_there_are_no_targets(self):
        self.assertIsNone(runtime_targets(inv(), rules()))


class Downloads(unittest.TestCase):
    def test_a_behind_runtime_downloads_and_the_old_one_stays_until_it_lands(self):
        p = plan(with_catalog(), rules(), State())
        self.assertEqual(downloads(p), [("18.6", False)])
        self.assertIn("22F77", kept_builds(with_catalog(), rules()))
        self.assertNotIn("22F77", deletes(p))

    def test_once_installed_the_old_release_goes(self):
        runtimes = [R175, R185, R186, R265, R272, RDUO]
        kept = kept_builds(with_catalog(runtimes=runtimes), rules())
        self.assertEqual(kept, {"21F79", "22G86", "23F77", "24B8117", "24B91016s"})
        self.assertEqual(downloads(plan(with_catalog(runtimes=runtimes), rules(), State())), [])

    def test_one_download_action_tries_the_missing_ones_newest_first(self):
        p = plan(with_catalog(), rules(15), State())
        self.assertEqual(downloads(p), [("18.6", False)])
        action = next(a for a in p.actions if a.kind == "runtime_download")
        self.assertEqual(action.args["versions"], ["18.6", "16.4", "15.5"])

    def test_versions_this_xcode_refused_are_not_tried_again(self):
        state = State({"not_offered": {"XB": ["18.6", "16.4"]}})
        p = plan(with_catalog(xcode_build="XB"), rules(15), state)
        action = next(a for a in p.actions if a.kind == "runtime_download")
        self.assertEqual(action.args["versions"], ["15.5"])
        self.assertTrue(any(t.startswith("iOS 18.6 is out (you have iOS 18.5)") and "Add Platforms" in t
                            for t in p.by_hand), p.by_hand)
        self.assertTrue(any(t.startswith("iOS 16 is in your range but not installed") for t in p.by_hand), p.by_hand)

    def test_a_new_xcode_tries_again(self):
        state = State({"not_offered": {"OLD": ["18.6"]}})
        self.assertEqual(downloads(plan(with_catalog(xcode_build="NEW"), rules(), state)), [("18.6", False)])

    def test_everything_refused_means_no_download(self):
        state = State({"not_offered": {"XB": ["18.6"]}})
        self.assertEqual(downloads(plan(with_catalog(xcode_build="XB"), rules(), state)), [])

    def test_another_build_of_the_same_version_counts_as_installed(self):
        rc = runtime("26.5", "23F73")
        runtimes = [R175, R186, rc, R272, RDUO]
        self.assertEqual(downloads(plan(with_catalog(runtimes=runtimes), rules(), State())), [])
        self.assertIn("23F73", kept_builds(with_catalog(runtimes=runtimes), rules()))

    def test_nothing_starts_while_a_download_runs(self):
        p = plan(with_catalog(downloading={"18.6"}), rules(15), State())
        self.assertEqual(downloads(p), [])
        self.assertTrue(any(n.startswith("downloading iOS 18.6") for n in p.notes), p.notes)

    def test_ask_waits_for_an_ok(self):
        self.assertEqual(downloads(plan(with_catalog(), rules(downloads="ask"), State())), [("18.6", True)])

    def test_auto_still_asks_when_space_is_short(self):
        p = plan(with_catalog(free=30e9), rules(), State())
        self.assertEqual(downloads(p), [("18.6", True)])
        self.assertIn("30 GB free", next(a.reason for a in p.actions if a.kind == "runtime_download"))

    def test_without_the_catalog_only_xcodes_own_runtime_downloads(self):
        no_sdk_runtime = [R175, R185, R265, RDUO]
        p = plan(inv(runtimes=no_sdk_runtime, free_bytes=500e9), rules(), State())
        self.assertEqual(downloads(p), [("27.2", False)])

    def test_a_beta_newer_than_xcode_is_kept(self):
        beta = runtime("27.3", "24C5049d")
        self.assertIn("24C5049d", kept_builds(with_catalog(runtimes=ALL + [beta]), rules()))


def index(*items):
    return plistlib.dumps({"downloadables": [
        {"platform": "com.apple.platform.iphoneos", "name": name, "fileSize": 1,
         "simulatorVersion": {"version": version, "buildUpdate": build}}
        for name, version, build in items]})


class Catalog(unittest.TestCase):
    def test_only_final_releases(self):
        data = index(("iOS 15.5 Simulator", "15.5", "19F70"),
                     ("iOS 16 Simulator Runtime", "16.0", "20A360"),
                     ("iOS 27.2 Release Candidate Simulator Runtime", "27.2", "24B114"),
                     ("iOS 27.3 beta 2 Simulator Runtime", "27.3", "24C5049d"),
                     ("iOS 27.2 Simulator Runtime", "27.2", "24B91016s"),
                     ("iOS 27.2 Simulator Runtime", "27.2", "24B8117"))
        self.assertEqual([e.build for e in catalog.parse(data)], ["19F70", "20A360", "24B8117"])

    def test_fetch_failure_falls_back_to_the_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "c.plist"
            cache.write_bytes(index(("iOS 18.6 Simulator Runtime", "18.6", "22G86")))
            os.utime(cache, (time.time() - 2 * 86400,) * 2)
            entries, note = catalog.load(cache, fetch=lambda: (_ for _ in ()).throw(OSError("offline")))
            self.assertEqual([e.build for e in entries], ["22G86"])
            self.assertIn("offline", note)

    def test_no_cache_and_no_network_means_installed_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            entries, note = catalog.load(Path(tmp) / "c.plist", fetch=lambda: (_ for _ in ()).throw(OSError("x")))
            self.assertIsNone(entries)
            self.assertIn("only installed runtimes", note)

    def test_an_unreadable_answer_is_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "c.plist"
            entries, note = catalog.load(cache, fetch=lambda: b"<html>not a plist")
            self.assertIsNone(entries)
            self.assertFalse(cache.exists())

    def test_a_fresh_cache_is_not_refetched(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "c.plist"
            cache.write_bytes(index(("iOS 18.6 Simulator Runtime", "18.6", "22G86")))
            entries, _ = catalog.load(cache, fetch=lambda: self.fail("fetched"))
            self.assertEqual(len(entries), 1)


class RunningDownloads(unittest.TestCase):
    def test_reads_xcodebuild_download_commands(self):
        xb = "/Applications/Xcode.app/Contents/Developer/usr/bin/xcodebuild"
        self.assertEqual(parse_download(f"{xb} -downloadPlatform iOS -buildVersion 18.6", (27, 2)), {"18.6"})
        self.assertEqual(parse_download("xcodebuild -downloadPlatform iOS", (27, 2)), {"27.2"})
        self.assertEqual(parse_download("xcodebuild -downloadPlatform watchOS", (27, 2)), set())
        self.assertEqual(parse_download("grep -r xcodebuild -downloadPlatform iOS", (27, 2)), set())


class Busy(unittest.TestCase):
    U1 = "C36D45D0-1939-446C-A80D-EBB6E551B9C3"
    U2 = "01985CE5-6C6A-4564-87E3-27482E8A7D31"

    def test_the_shell_that_started_simkeep_does_not_make_a_simulator_busy(self):
        ps = (f"  1     0 /sbin/launchd\n"
              f"100     1 /bin/zsh -c simkeep apply --approve delete:{self.U1}\n"
              f"200   100 python3 simkeep apply --approve delete:{self.U1}\n"
              f"300     1 xcodebuild test -destination id={self.U2}\n")
        self.assertEqual(parse_busy(ps, 200), {self.U2})

    def test_the_shells_forked_pipeline_stages_do_not_either(self):
        shell = f"/bin/zsh -c simkeep apply --approve delete:{self.U1} | tail"
        ps = (f"100 1 {shell}\n200 100 python3 simkeep apply --approve delete:{self.U1}\n"
              f"201 100 {shell}\n202 201 {shell}\n")
        self.assertEqual(parse_busy(ps, 200), set())

    def test_the_simulators_own_processes_do_not(self):
        ps = (f"100 1 launchd_sim /Users/x/Library/Developer/CoreSimulator/Devices/{self.U1}/data/var/run/"
              f"launchd_bootstrap.plist\n200 1 simkeep plan\n")
        self.assertEqual(parse_busy(ps, 200), set())

    def test_another_process_naming_it_still_does(self):
        ps = f"100 1 /bin/zsh -c sleep 1\n200 100 simkeep apply\n300 1 simctl boot {self.U1}\n"
        self.assertEqual(parse_busy(ps, 200), {self.U1})


class RulesFile(unittest.TestCase):
    def test_min_ios_and_downloads(self):
        r = parse({"runtimes": {"min_ios": 15, "downloads": "auto"}})
        self.assertEqual((r.min_major, r.downloads, r.problems), (15, "auto", ()))

    def test_old_name_still_reads(self):
        self.assertEqual(parse({"runtimes": {"min_major": 18}}).min_major, 18)

    def test_unknown_downloads_value_is_a_problem(self):
        r = parse({"runtimes": {"downloads": "always"}})
        self.assertEqual(r.downloads, "ask")
        self.assertTrue(r.problems)


if __name__ == "__main__":
    unittest.main()


class StartDownload(unittest.TestCase):
    XCODES = [("/X27/Contents/Developer", "27B52"), ("/X26/Contents/Developer", "26F1")]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["SIMKEEP_STATE"] = self.tmp.name
        self.calls = []

    def tearDown(self):
        os.environ.pop("SIMKEEP_STATE", None)
        self.tmp.cleanup()

    def fake(self, offered):
        """offered: {developer dir: versions}; each Xcode answers for itself via DEVELOPER_DIR."""
        def command(version, by_version):
            self.calls.append(version)
            ok = [d for d, vs in offered.items() if version in vs]
            test = " || ".join(f'[ "$DEVELOPER_DIR" = "{d}" ]' for d in ok) or "false"
            return ["sh", "-c", f"echo 'Finding content...'; if {test}; then echo 'Downloading iOS {version}: 1%'; "
                                f"else echo 'iOS {version} is not available for download.'; fi; sleep 1"]
        return command

    def test_an_older_xcode_downloads_what_the_newer_one_refuses(self):
        from simkeep.executor import start_download
        out = start_download(["18.6"], True, self.XCODES,
                             command=self.fake({"/X26/Contents/Developer": ["18.6"]}), poll=0.05)
        self.assertIn("started iOS 18.6 with Xcode 26F1", out)
        self.assertEqual(State.load().not_offered, {"27B52": ["18.6"]})

    def test_an_xcode_that_refused_is_not_asked_again(self):
        from simkeep.executor import start_download
        State({"not_offered": {"27B52": ["18.6"]}}).save()
        start_download(["18.6"], True, self.XCODES,
                       command=self.fake({"/X26/Contents/Developer": ["18.6"]}), poll=0.05)
        self.assertEqual(self.calls, ["18.6"])  # only Xcode 26 was asked

    def test_newest_version_first_then_the_next(self):
        from simkeep.executor import start_download
        out = start_download(["18.6", "16.4"], True, self.XCODES[:1],
                             command=self.fake({"/X27/Contents/Developer": ["16.4"]}), poll=0.05)
        self.assertIn("started iOS 16.4", out)

    def test_none_offered_is_a_skip_recorded_for_every_xcode(self):
        from simkeep.executor import SkipAction, start_download
        with self.assertRaises(SkipAction):
            start_download(["18.6"], True, self.XCODES, command=self.fake({}), poll=0.05)
        self.assertEqual(State.load().not_offered, {"27B52": ["18.6"], "26F1": ["18.6"]})

    def test_an_xcodebuild_error_is_a_failure(self):
        from simkeep.executor import start_download
        with self.assertRaises(RuntimeError):
            start_download(["18.6"], True, self.XCODES,
                           command=lambda v, b: ["sh", "-c", "echo boom; exit 1"], poll=0.05)
        self.assertEqual(State.load().not_offered, {})


if __name__ == "__main__":
    unittest.main()
