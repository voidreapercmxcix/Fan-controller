# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Tests for the control logic and config checks. No hardware is touched.

Run with:  python3 -m unittest discover -s tests -v
"""
import copy
import unittest

from fancontrol import config as cfgmod
from fancontrol.controller import GroupController, apply_pump_floor, curve_percent, hottest


def simple_group(**simple):
    g = cfgmod.new_group("Front intake")
    g.update(enabled=True, fans=["board.fan4"], ramp_up=100, ramp_down=100)
    g["simple"] = {**g["simple"], **simple}
    return cfgmod.validate({"groups": [g]})["groups"][0]


def run(c, temps, start=0.0, dt=1.0):
    t, out = start, None
    for temp in temps:
        t += dt
        out = c.step(temp, t, dt)
    return t, out


class SimpleMode(unittest.TestCase):
    def test_starts_normal(self):
        c = GroupController(simple_group())
        _, out = run(c, [60] * 3)
        self.assertEqual(out, 30)
        self.assertEqual(c.stage, "normal")

    def test_short_spike_does_not_boost(self):
        c = GroupController(simple_group(hold_up=5))
        run(c, [60, 90, 90, 60, 60])
        self.assertEqual(c.stage, "normal")

    def test_sustained_heat_boosts(self):
        c = GroupController(simple_group(hold_up=5))
        _, out = run(c, [86] * 7)
        self.assertEqual(c.stage, "boost")
        self.assertEqual(out, 50)

    def test_stays_boosted_between_thresholds(self):
        c = GroupController(simple_group(hold_up=0, hold_down=5))
        t, _ = run(c, [90, 90])
        run(c, [80] * 60, start=t)      # 80 is between 78 and 85
        self.assertEqual(c.stage, "boost")

    def test_returns_to_normal_after_cooling(self):
        c = GroupController(simple_group(hold_up=0, hold_down=5))
        t, _ = run(c, [90, 90])
        _, out = run(c, [70] * 7, start=t)
        self.assertEqual(c.stage, "normal")
        self.assertEqual(out, 30)


class Blips(unittest.TestCase):
    def boosted(self, **kw):
        c = GroupController(simple_group(**{"hold_up": 0, "hold_down": 10, "ignore_blips": 3, **kw}))
        t, _ = run(c, [90, 90])
        return c, t

    def test_short_spike_does_not_restart_return_countdown(self):
        c, t = self.boosted()
        # cooling, a 1-second spike to 86, then cooling again: 11 s total below
        t, _ = run(c, [70] * 5 + [86] + [70] * 6, start=t)
        self.assertEqual(c.stage, "normal")

    def test_sustained_heat_restarts_return_countdown(self):
        c, t = self.boosted()
        t, _ = run(c, [70] * 5 + [86] * 4 + [70] * 6, start=t)
        self.assertEqual(c.stage, "boost")     # countdown restarted after 3+ s of heat

    def test_short_dip_does_not_cancel_boost_countdown(self):
        c = GroupController(simple_group(hold_up=5, ignore_blips=3))
        run(c, [86, 86, 86, 80, 86, 86, 86])
        self.assertEqual(c.stage, "boost")

    def test_blip_setting_zero_means_old_behaviour(self):
        c, t = self.boosted(ignore_blips=0)
        t, _ = run(c, [70] * 5 + [86] + [70] * 6, start=t)
        self.assertEqual(c.stage, "boost")


class Safety(unittest.TestCase):
    def test_lost_sensor_goes_full_speed(self):
        c = GroupController(simple_group(), sensor_timeout=10)
        t, _ = run(c, [60, 60])
        _, out = run(c, [None] * 5, start=t)
        self.assertEqual(out, 30)       # brief dropout: hold last speed
        _, out = run(c, [None] * 12, start=t)
        self.assertEqual(out, 100)
        self.assertTrue(c.failsafe)

    def test_minimum_speed_is_respected(self):
        g = simple_group(low=5, high=50)
        g["min_percent"] = 20
        _, out = run(GroupController(g), [40, 40])
        self.assertEqual(out, 20)

    def test_ramping_is_gradual(self):
        g = simple_group(hold_up=0)
        g["ramp_up"] = 5
        c = GroupController(g)
        run(c, [60])
        _, out = run(c, [90], start=1)
        self.assertLessEqual(out, 35)


class Pumps(unittest.TestCase):
    def test_pump_never_below_floor(self):
        out = apply_pump_floor({"board.fan7": 20, "board.fan4": 20}, ["board.fan7"], 60)
        self.assertEqual(out["board.fan7"], 60)
        self.assertEqual(out["board.fan4"], 20)     # normal fans unaffected

    def test_pump_can_go_above_floor(self):
        self.assertEqual(apply_pump_floor({"board.fan7": 100}, ["board.fan7"], 60)["board.fan7"], 100)

    def test_pump_minimum_cannot_be_set_dangerously_low(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.validate({"pump_min": 10})

    def test_only_controllable_fans_can_be_pumps(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.validate({"pumps": ["kraken.pump"]}, known_fans={"board.fan7"})


class Curve(unittest.TestCase):
    def test_interpolation(self):
        pts = [[40, 30], [80, 70]]
        self.assertEqual(curve_percent(pts, 30), 30)
        self.assertEqual(curve_percent(pts, 60), 50)
        self.assertEqual(curve_percent(pts, 99), 70)

    def test_hottest_ignores_missing(self):
        self.assertEqual(hottest([None, 70, 82]), 82)
        self.assertIsNone(hottest([None]))


class ConfigChecks(unittest.TestCase):
    def test_rejects_inverted_thresholds(self):
        with self.assertRaises(cfgmod.ConfigError):
            simple_group(on_temp=70, off_temp=80)

    def test_rejects_fan_in_two_groups(self):
        g = simple_group()
        g2 = copy.deepcopy(g)
        g2["name"] = "Other"
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.validate({"groups": [g, g2]})

    def test_rejects_unknown_fan(self):
        with self.assertRaises(cfgmod.ConfigError):
            cfgmod.validate({"groups": [simple_group()]}, known_fans={"board.fan2"})

    def test_clamps_nothing_silently(self):
        with self.assertRaises(cfgmod.ConfigError):
            simple_group(high=150)


if __name__ == "__main__":
    unittest.main()
