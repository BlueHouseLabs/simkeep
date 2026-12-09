import json
import plistlib
import tempfile
import unittest
from pathlib import Path

from simkeep.cli import initial_min_ios
from simkeep.inventory import xcodes
from simkeep.model import Xcode, ios_range
from simkeep.planner import kept_builds, plan, runtime_targets
from simkeep.rules import Rules
from simkeep.state import State

from tests.test_catalog import APPLE, entry
from tests.test_planner import ALL, inv, runtime

X27 = Xcode("/Applications/Xcode.app", "27.2", "27B52", (27, 2), (15, 0), selected=True)
X26 = Xcode("/Applications/Xcode-26.4.app", "26.4", "26E1", (26, 4), (15, 0))
X16 = Xcode("/Applications/Xcode-16.4.app", "16.4", "16F6", (18, 5), (12, 0))
X273 = Xcode("/Applications/Xcode-beta.app", "27.3", "27C5", (27, 3), (15, 0))


def make_app(root, name, bundle="com.apple.dt.Xcode", sdk="27.2", floor="15.0", build="27B52"):
    app = root / name
    sdks = app / "Contents/Developer/Platforms/iPhoneSimulator.platform/Developer/SDKs/iPhoneSimulator.sdk"
    sdks.mkdir(parents=True)
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleIdentifier": bundle, "CFBundleShortVersionString": sdk}))
    (app / "Contents/version.plist").write_bytes(plistlib.dumps({"ProductBuildVersion": build}))
    (sdks / "SDKSettings.json").write_text(json.dumps(
        {"Version": sdk, "SupportedTargets": {"iphonesimulator": {"MinimumDeploymentTarget": floor}}}))
    return app


class Discovery(unittest.TestCase):
    def test_finds_every_xcode_newest_first_and_marks_the_selected_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_app(root, "Xcode.app")
            make_app(root, "Xcodes/Xcode-16.4.0.app", sdk="18.5", floor="12.0", build="16F6")
            make_app(root, "Xcode-junk.app", bundle="com.example.notxcode")
            (root / "Xcode-broken.app/Contents").mkdir(parents=True)
            found = xcodes([root], selected_dir=str(root / "Xcode.app/Contents/Developer"))
            self.assertEqual([(x.build, x.sdk, x.min_deployment, x.selected) for x in found],
                             [("27B52", (27, 2), (15, 0), True), ("16F6", (18, 5), (12, 0), False)])

    def test_the_selected_xcode_counts_even_outside_applications(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            make_app(Path(other), "Xcode-27.3.app", sdk="27.3", build="27C5")
            found = xcodes([Path(tmp)], selected_dir=f"{other}/Xcode-27.3.app/Contents/Developer")
            self.assertEqual([(x.build, x.selected) for x in found], [("27C5", True)])


def rules(min_ios=17):
    return Rules(min_major=min_ios, downloads="auto", also_keep=("24B91016s",), roles_latest=(), roles_older=())


def with_xcodes(*xs, runtimes=ALL, catalog=APPLE):
    return inv(runtimes=runtimes, catalog=list(catalog), free_bytes=500e9, xcodes=list(xs),
               xcode_build=X27.build, min_deployment=(15, 0))


class Range(unittest.TestCase):
    def test_spans_every_installed_xcode(self):
        self.assertEqual(ios_range(with_xcodes(X27, X16)), (12, (27, 2)))
        self.assertEqual(ios_range(with_xcodes(X273, X27)), (15, (27, 3)))

    def test_without_a_list_the_selected_xcode(self):
        self.assertEqual(ios_range(inv(min_deployment=(15, 0))), (15, (27, 2)))

    def test_an_older_xcode_keeps_runtimes_below_the_newer_ones_floor(self):
        old = runtime("13.7", "17H22")
        self.assertNotIn("17H22", kept_builds(with_xcodes(X27, runtimes=ALL + [old]), rules(12)))
        self.assertIn("17H22", kept_builds(with_xcodes(X27, X16, runtimes=ALL + [old]), rules(12)))

    def test_a_beta_xcode_raises_the_ceiling(self):
        catalog = APPLE + [entry("27.3", "24C70")]
        self.assertEqual(runtime_targets(with_xcodes(X27, catalog=catalog), rules())[27].build, "24B8117")
        self.assertEqual(runtime_targets(with_xcodes(X273, X27, catalog=catalog), rules())[27].build, "24C70")


class Refusals(unittest.TestCase):
    def downloads(self, state, *xs):
        p = plan(with_xcodes(*xs), rules(), state)
        return p, [a for a in p.actions if a.kind == "runtime_download"]

    def test_one_xcode_refusing_still_leaves_the_other_to_try(self):
        _, actions = self.downloads(State({"not_offered": {"27B52": ["18.6"]}}), X27, X26)
        self.assertEqual(actions[0].args["versions"], ["18.6"])
        self.assertEqual(actions[0].args["xcodes"], [(f"{X27.path}/Contents/Developer", "27B52"),
                                                     (f"{X26.path}/Contents/Developer", "26E1")])

    def test_refused_by_every_xcode_is_a_note(self):
        p, actions = self.downloads(State({"not_offered": {"27B52": ["18.6"], "26E1": ["18.6"]}}), X27, X26)
        self.assertEqual(actions, [])
        self.assertEqual(len(p.by_hand), 1)
        self.assertIn("Add Platforms", p.by_hand[0])


if __name__ == "__main__":
    unittest.main()


class FirstRun(unittest.TestCase):
    def test_init_keeps_the_oldest_major_already_installed(self):
        self.assertEqual(initial_min_ios(with_xcodes(X27)), min(r.major for r in ALL))

    def test_init_ignores_runtimes_no_installed_xcode_builds_for(self):
        ancient = runtime("12.4", "18D46", ident="com.apple.CoreSimulator.SimRuntime.iOS-12-4")
        self.assertEqual(initial_min_ios(with_xcodes(X27, runtimes=ALL + [ancient])), min(r.major for r in ALL))

    def test_init_without_runtimes_keeps_only_the_newest_sdk(self):
        self.assertEqual(initial_min_ios(with_xcodes(X27, runtimes=[])), 27)
