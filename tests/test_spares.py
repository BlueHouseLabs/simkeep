import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from simkeep import cli, executor, inventory, spares
from simkeep.model import Device
from simkeep.planner import Action, plan
from simkeep.rules import Rules, parse
from simkeep.state import State
from tests.test_planner import I17, MINI, NOW, R184, R265, R272, RULES, TYPES, device, ids, inv


def spare_state(*devices, days=0):
    when = (NOW - timedelta(days=days)).isoformat()
    return State({"spares": {d.udid: {"returned": when, "first": when} for d in devices}})


def rules(**kw):
    return Rules(min_major=17, roles_latest=(), roles_older=(), **kw)


class Planning(unittest.TestCase):
    def test_a_spare_stays_and_is_not_an_idle_throwaway(self):
        d = device("[Tmp] spare (iPhone 17)", R272, last_used=NOW - timedelta(days=9))
        p = plan(inv([d]), RULES, spare_state(d, days=9))
        self.assertEqual([i for i in ids(p) if d.udid in i], [])
        self.assertEqual(p.kinds[d.udid], "spare")

    def test_a_spare_nobody_takes_is_deleted(self):
        d = device("[Tmp] spare (iPhone 17)", R272)
        self.assertIn(f"delete:{d.udid}", ids(plan(inv([d]), RULES, spare_state(d, days=31)), approval=False))

    def test_over_the_cap_the_ones_returned_longest_ago_go(self):
        a, b, c = (device(f"[Tmp] spare (iPhone 17) #{n}", R272) for n in range(3))
        state = State({"spares": {a.udid: {"returned": NOW.isoformat()},
                                  b.udid: {"returned": (NOW - timedelta(days=2)).isoformat()},
                                  c.udid: {"returned": (NOW - timedelta(days=1)).isoformat()}}})
        p = plan(inv([a, b, c]), rules(max_spares=2), state)
        self.assertEqual([i for i in ids(p) if i.startswith("delete:U")], [f"delete:{b.udid}"])

    def test_on_a_runtime_going_away_a_spare_is_deleted_and_blocks_nothing(self):
        d = device("[Tmp] spare (iPhone 13 mini)", R184, MINI)
        p = plan(inv([d]), RULES, spare_state(d))
        self.assertIn(f"delete:{d.udid}", ids(p, approval=False))
        self.assertIn(f"runtime:{R184.build}", ids(p, approval=False))

    def test_a_throwaway_on_a_runtime_going_away_is_deleted_not_returned(self):
        d = device("[Tmp] x (iPhone 13 mini)", R184, MINI, last_used=NOW)
        state = State({"ephemeral": {d.udid: {"owner": "/gone"}}})
        self.assertIn(f"delete:{d.udid}", ids(plan(inv([d]), RULES, state, path_exists=lambda _: False)))

    def test_with_spares_off_a_throwaway_is_deleted(self):
        d = device("[Tmp] x (iPhone 17)", R272, last_used=NOW, state="Booted")
        state = State({"ephemeral": {d.udid: {"owner": "/gone"}}})
        p = plan(inv([d]), rules(max_spares=0), state, path_exists=lambda _: False)
        self.assertTrue(next(a for a in p.actions if a.id == f"delete:{d.udid}").args["shutdown"])

    def test_one_handed_out_again_is_not_idle_by_its_old_use(self):
        d = device("[Tmp] x (iPhone 17)", R272, last_used=NOW - timedelta(days=9))
        state = State({"ephemeral": {d.udid: {"owner": "/here", "created": NOW.isoformat()}}})
        self.assertEqual([i for i in ids(plan(inv([d]), RULES, state, path_exists=lambda _: True)) if d.udid in i], [])

    def test_a_spare_left_booted_is_shut_down(self):
        d = device("[Tmp] spare (iPhone 17)", R272, state="Booted", last_used=NOW - timedelta(hours=5))
        self.assertIn(f"shutdown:{d.udid}", ids(plan(inv([d]), RULES, spare_state(d))))

    def test_rules(self):
        r = parse({"ephemeral": {"max_spares": 3, "spare_max_idle_days": 5}})
        self.assertEqual((r.max_spares, r.spare_max_idle_days), (3, 5))


class Picking(unittest.TestCase):
    def test_same_model_and_runtime_only(self):
        d = device("[Tmp] spare (iPhone 17)", R272)
        state = spare_state(d)
        self.assertEqual(spares.pick(state, inv([d]), I17.identifier, R272.identifier), d.udid)
        self.assertIsNone(spares.pick(state, inv([d]), MINI.identifier, R272.identifier))
        self.assertIsNone(spares.pick(state, inv([d]), I17.identifier, R265.identifier))

    def test_never_one_booted_busy_or_not_a_spare(self):
        booted = device("a", R272, state="Booted")
        busy, other = device("b", R272), device("[Tmp] c (iPhone 17)", R272)
        self.assertIsNone(spares.pick(spare_state(booted, busy), inv([booted, busy, other], busy={busy.udid}),
                                      I17.identifier, R272.identifier))

    def test_the_oldest_first(self):
        a, b = device("a", R272), device("b", R272)
        state = State({"spares": {a.udid: {"first": "2026-12-02"}, b.udid: {"first": "2026-12-01"}}})
        self.assertEqual(spares.pick(state, inv([a, b]), I17.identifier, R272.identifier), b.udid)


class WithFakeSimctl(unittest.TestCase):
    """The commands against a fake simctl and a temporary state folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.calls, self.fail = [], set()
        self.device = device("[Tmp] mine (iPhone 17)", R272, udid="U1", state="Booted")
        for patch in (mock.patch.dict(os.environ, SIMKEEP_STATE=folder.name, SIMKEEP_CONFIG=folder.name),
                      mock.patch.object(inventory, "simctl", self.simctl),
                      mock.patch.object(inventory, "devices", lambda _set: [self.device]),
                      mock.patch.object(inventory, "devicetypes", lambda: TYPES),
                      mock.patch.object(inventory, "busy_udids", set)):
            patch.start()
            self.addCleanup(patch.stop)
        (Path(folder.name) / "rules.toml").write_text("")

    def simctl(self, *args, check=True, device_set="default"):
        self.calls.append(args)
        if args[0] in self.fail:
            raise subprocess.CalledProcessError(1, args, stderr="no")
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    def own(self, owner="/w/mine"):
        State.update(lambda s: s.ephemeral.__setitem__("U1", {"owner": owner, "created": "2026-12-01"}))

    def rm(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = cli.main(["sim", "rm", *argv])
        return code, out.getvalue()

    def test_rm_erases_and_keeps_it(self):
        self.own()
        self.assertEqual(self.rm("--owner", "/w/mine")[0], 0)
        self.assertEqual([c[0] for c in self.calls], ["shutdown", "erase", "rename"])
        state = State.load()
        self.assertEqual(state.ephemeral, {})
        self.assertEqual(state.spares["U1"]["first"], "2026-12-01")

    def test_rm_delete_deletes_it(self):
        self.own()
        self.rm("--owner", "/w/mine", "--delete")
        self.assertEqual(self.calls[-1], ("delete", "U1"))
        self.assertEqual(State.load().spares, {})

    def test_rm_deletes_what_it_cannot_erase(self):
        self.own()
        self.fail = {"erase"}
        self.rm("--owner", "/w/mine")
        self.assertEqual(self.calls[-1], ("delete", "U1"))
        self.assertEqual((State.load().spares, State.load().ephemeral), ({}, {}))

    def test_an_old_udid_does_not_take_it_from_its_new_worktree(self):
        self.own("/w/other")
        code, text = self.rm("U1")
        self.assertEqual((code, self.calls), (2, []))
        self.assertIn("/w/other", text)

    def test_returning_twice_does_nothing(self):
        State.update(lambda s: s.spares.__setitem__("U1", {}))
        self.assertEqual(self.rm("U1")[0], 0)
        self.assertEqual(self.calls, [])

    def claim(self):
        self.device = Device(**{**self.device.__dict__, "state": "Shutdown"})
        return spares.claim(inv([self.device]), I17.identifier, R272.identifier, "[Tmp] new (iPhone 17)", "/w/new")

    def test_claim_erases_renames_and_records_the_owner(self):
        State.update(lambda s: s.spares.__setitem__("U1", {"first": "2026-12-01"}))
        self.assertEqual(self.claim(), "U1")
        self.assertEqual(self.calls, [("erase", "U1"), ("rename", "U1", "[Tmp] new (iPhone 17)")])
        state = State.load()
        self.assertEqual(state.spares, {})
        self.assertEqual((state.ephemeral["U1"]["owner"], state.ephemeral["U1"]["first"]), ("/w/new", "2026-12-01"))
        self.assertIsNone(self.claim())  # taken: the next session gets another

    def test_claim_gives_up_on_one_it_cannot_erase(self):
        State.update(lambda s: s.spares.__setitem__("U1", {}))
        self.fail = {"erase"}
        self.assertIsNone(self.claim())
        self.assertEqual((State.load().spares, State.load().ephemeral), ({}, {}))

    def run_action(self, kind, **args):
        executor._snapshot.invalidate()
        self.device = Device(**{**self.device.__dict__, "state": "Shutdown"})
        action = Action(id="x", kind=kind, summary="", reason="", args={"udid": "U1", "name": "n", "set": "default", **args})
        return executor.run_action(action, None, executor.Result())

    def test_a_planned_spare_delete_skips_one_handed_out_since(self):
        self.own()
        with self.assertRaises(executor.SkipAction):
            self.run_action("device_delete", spare=True)
        self.assertEqual(self.calls, [])

    def test_a_planned_return_skips_one_handed_out_again(self):
        self.own()
        with self.assertRaises(executor.SkipAction):
            self.run_action("device_return", created="2026-11-30")
        self.assertEqual(self.calls, [])
        self.run_action("device_return", created="2026-12-01")
        self.assertIn("U1", State.load().spares)


if __name__ == "__main__":
    unittest.main()
