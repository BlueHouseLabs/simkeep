import unittest

from simkeep.picker import DEFAULT_POOLS, choose, parse_entry, resolve_target
from simkeep.rules import parse
from simkeep.planner import kept_builds
from simkeep.rules import Rules
from tests.test_planner import I17, MAX, MINI, SE, inv

RULES = Rules(min_major=17, roles_latest=(), roles_older=())


class Entries(unittest.TestCase):
    def test_an_entry_can_name_its_runtime(self):
        self.assertEqual(parse_entry("smallest-phone@oldest"), ("smallest-phone", "oldest"))
        self.assertEqual(parse_entry("iPhone 17 Pro"), ("iPhone 17 Pro", None))
        self.assertEqual(parse_entry(" largest-phone @ 18 "), ("largest-phone", "18"))

    def test_a_seed_picks_the_same_entry_every_time(self):
        entries = DEFAULT_POOLS["phone"]
        self.assertEqual({choose(entries, 7) for _ in range(5)}, {choose(entries, 7)})

    def test_every_entry_can_come_up(self):
        entries = DEFAULT_POOLS["phone"]
        self.assertEqual({choose(entries, seed) for seed in range(200)}, set(entries))


class Targets(unittest.TestCase):
    def resolve(self, target, runtime=None):
        i = inv()
        return resolve_target(target, runtime, i, kept_builds(i, RULES))

    def test_a_role_picks_its_device_on_the_latest_runtime(self):
        devicetype, runtime, role = self.resolve("largest-phone")
        self.assertEqual((devicetype.name, runtime.version[:2], role), (MAX.name, (27, 2), "largest-phone"))

    def test_a_role_on_an_older_runtime(self):
        devicetype, runtime, role = self.resolve("smallest-faceid-phone", "18")
        self.assertEqual((devicetype.name, runtime.major, role), (MINI.name, 18, "smallest-faceid-phone"))

    def test_a_device_name(self):
        devicetype, runtime, role = self.resolve("iPhone 17")
        self.assertEqual((devicetype.name, role), (I17.name, None))

    def test_an_unknown_name_is_an_error(self):
        with self.assertRaisesRegex(LookupError, "no device type or role named 'iPhone 99'"):
            self.resolve("iPhone 99")


class RulesFile(unittest.TestCase):
    def test_defaults(self):
        rules = parse({})
        self.assertTrue(rules.enroll_biometrics)
        self.assertEqual(rules.ephemeral_max_booted_hours, 4)
        self.assertEqual(parse({"ephemeral": {"max_booted_hours": 0}}).ephemeral_max_booted_hours, 0)
        self.assertEqual(rules.pools, DEFAULT_POOLS)

    def test_pools_add_to_and_replace_the_defaults(self):
        rules = parse({"pools": {"phone": ["iPhone 17", "smallest-phone@18"], "notch": ["iPhone 13 mini"]},
                       "ephemeral": {"enroll_biometrics": False}})
        self.assertFalse(rules.enroll_biometrics)
        self.assertEqual(rules.pools["phone"], ("iPhone 17", "smallest-phone@18"))
        self.assertEqual(rules.pools["notch"], ("iPhone 13 mini",))
        self.assertEqual(rules.pools["ipad"], DEFAULT_POOLS["ipad"])

    def test_a_pool_that_is_not_a_list_of_names_is_a_problem(self):
        rules = parse({"pools": {"phone": "iPhone 17", "empty": []}})
        self.assertEqual(rules.pools["phone"], DEFAULT_POOLS["phone"])
        self.assertEqual(len(rules.problems), 2)
