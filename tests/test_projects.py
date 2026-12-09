import os
import plistlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from simkeep import projects
from simkeep.rules import load, set_min_ios

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
LONG_AGO = (NOW - timedelta(days=60)).isoformat()


def days_ago(n):
    return (NOW - timedelta(days=n)).isoformat(timespec="seconds")


def advice(min_major, seen, watching=LONG_AGO, keep_until=None, floor=15):
    return projects.advice(min_major, floor, seen, watching, keep_until, NOW)


class Advice(unittest.TestCase):
    def test_nothing_to_say_when_a_project_still_needs_the_minimum(self):
        self.assertIsNone(advice(17, {"App": {"17.0": days_ago(1)}}))

    def test_raise_when_no_project_in_30_days_needs_it(self):
        text = advice(17, {"App": {"18.0": days_ago(2)}, "Old": {"17.0": days_ago(45)}})
        self.assertIn("supports iOS 17", text)
        self.assertIn("`simkeep min-ios 18`", text)
        self.assertIn("App", text)

    def test_says_what_it_would_drop_without_naming_majors_that_never_existed(self):
        text = advice(17, {"App": {"26.0": days_ago(1)}})
        self.assertIn("drops the runtimes older than iOS 26", text)
        self.assertNotIn("19", text)

    def test_one_branch_still_on_the_old_minimum_keeps_it(self):
        self.assertIsNone(advice(17, {"App": {"18.0": days_ago(1), "17.0": days_ago(3)}}))

    def test_no_raise_before_30_days_of_watching(self):
        self.assertIsNone(advice(17, {"App": {"18.0": days_ago(1)}}, watching=days_ago(10)))

    def test_no_raise_while_kept(self):
        self.assertIsNone(advice(17, {"App": {"18.0": days_ago(1)}}, keep_until=(NOW + timedelta(days=5)).isoformat()))
        self.assertIsNotNone(advice(17, {"App": {"18.0": days_ago(1)}}, keep_until=days_ago(1)))

    def test_nothing_built_lately_says_nothing(self):
        self.assertIsNone(advice(17, {"App": {"18.0": days_ago(40)}}))

    def test_lower_as_soon_as_an_older_project_is_built(self):
        text = advice(17, {"Other": {"15.0": days_ago(0)}}, watching=days_ago(0))
        self.assertIn("Other supports iOS 15.0", text)
        self.assertIn("`simkeep min-ios 15`", text)

    def test_never_below_what_xcode_builds_for(self):
        self.assertIsNone(advice(17, {"Old": {"12.0": days_ago(0)}, "App": {"17.0": days_ago(0)}}))


class Record(unittest.TestCase):
    def test_keeps_the_newest_build_per_minimum(self):
        seen = projects.record({}, [
            projects.Sighting("App", (17, 0), NOW - timedelta(days=3)),
            projects.Sighting("App", (17, 0), NOW - timedelta(days=1)),
            projects.Sighting("App", (18, 0), NOW),
        ])
        self.assertEqual(seen, {"App": {"17.0": days_ago(1), "18.0": days_ago(0)}})

    def test_an_older_scan_does_not_move_a_date_back(self):
        seen = projects.record({"App": {"17.0": days_ago(0)}}, [projects.Sighting("App", (17, 0), NOW - timedelta(days=5))])
        self.assertEqual(seen["App"]["17.0"], days_ago(0))


class Scan(unittest.TestCase):
    def test_reads_built_apps_minimum_and_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for folder, kind, minimum in (("MyApp-abcdef", "Debug-iphonesimulator", "17.0"),
                                          ("Other-xyz", "Release-iphoneos", "15.4"),
                                          ("Mac-qqq", "Debug", "14.0")):
                app = root / folder / "Build" / "Products" / kind / "X.app"
                app.mkdir(parents=True)
                (app / "Info.plist").write_bytes(plistlib.dumps({"MinimumOSVersion": minimum}))
                os.utime(app / "Info.plist", (NOW.timestamp(),) * 2)
            broken = root / "Bad-1" / "Build" / "Products" / "Debug-iphonesimulator" / "B.app"
            broken.mkdir(parents=True)
            (broken / "Info.plist").write_bytes(b"not a plist")
            found = sorted((s.project, s.min_ios, s.built) for s in projects.scan(root))
            self.assertEqual(found, [("MyApp", (17, 0), NOW), ("Other", (15, 4), NOW)])


RULES = """# top
[runtimes]
keep = "latest-per-major"
min_major = 17              # the old name
also_keep = []

[[permanent]]
name = "min_ios = 3"
"""


class SetMinIos(unittest.TestCase):
    def write(self, text):
        self.dir = tempfile.TemporaryDirectory()
        path = Path(self.dir.name) / "rules.toml"
        path.write_text(text)
        return path

    def tearDown(self):
        self.dir.cleanup()

    def test_rewrites_the_line_and_keeps_its_comment(self):
        path = self.write(RULES)
        set_min_ios(18, path)
        self.assertIn("min_ios = 18              # the old name\n", path.read_text())
        self.assertEqual(load(path).min_major, 18)
        self.assertIn('name = "min_ios = 3"', path.read_text())

    def test_adds_the_line_when_missing(self):
        path = self.write('[runtimes]\nkeep = "latest-per-major"\n')
        set_min_ios(16, path)
        self.assertEqual(load(path).min_major, 16)

    def test_adds_the_section_when_missing(self):
        path = self.write('[ephemeral]\nmax_idle_days = 3\n')
        set_min_ios(26, path)
        self.assertEqual(load(path).min_major, 26)
        self.assertEqual(load(path).ephemeral_max_idle_days, 3)


if __name__ == "__main__":
    unittest.main()
