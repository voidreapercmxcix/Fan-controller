# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""End-to-end tests of the real service against a *fake* copy of this PC's
hardware in a temp folder. Real writes happen, but only to the fake files,
so we can check exactly what the service would do to the real devices.

Run with:  python3 -m unittest discover -s tests -t .
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from fancontrol.daemon import Daemon, restore_from_file
from fancontrol.hardware import Hardware, safe_pump_curve


def w(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{value}\n")


def fake_pc(root: Path) -> dict:
    """Build a small fake /sys/class/hwmon that looks like this PC."""
    gpu = root / "hwmon3"
    w(gpu / "name", "amdgpu")
    w(gpu / "temp2_label", "junction")
    w(gpu / "temp2_input", 70000)
    w(gpu / "fan1_input", 900)
    w(gpu / "pwm1", 50)
    w(gpu / "power1_average", 250_000_000)
    w(gpu / "power1_cap", 300_000_000)            # your card: 210-300 W, default 300
    w(gpu / "power1_cap_min", 210_000_000)
    w(gpu / "power1_cap_max", 300_000_000)
    w(gpu / "power1_cap_default", 300_000_000)

    cpu = root / "hwmon4"
    w(cpu / "name", "k10temp")
    w(cpu / "temp1_label", "Tctl")
    w(cpu / "temp1_input", 55000)

    kraken = root / "hwmon8"
    w(kraken / "name", "x53")
    w(kraken / "temp1_input", 31000)
    w(kraken / "fan1_input", 1060)
    w(kraken / "pwm1", 77)
    w(kraken / "pwm1_enable", 0)
    for i in range(1, 41):
        w(kraken / f"temp1_auto_point{i}_pwm", 77)

    asus = root / "hwmon7"
    w(asus / "name", "asusec")
    w(asus / "fan1_input", 930)
    w(asus / "fan1_label", "CPU_Opt")

    board = root / "hwmon13"
    w(board / "name", "nct6799")
    for i in (4, 7):
        w(board / f"pwm{i}", 100)
        w(board / f"pwm{i}_enable", 5)
        w(board / f"fan{i}_input", 900)
    return {"kraken": kraken, "board": board, "gpu": gpu}


def read(path: Path) -> int:
    return int(path.read_text())


class KrakenPumpControl(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.dev = fake_pc(self.tmp / "hwmon")
        self.hw = Hardware(self.tmp / "hwmon")
        self.cfg_path = self.tmp / "config.json"
        self.state = self.tmp / "state"

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def daemon(self, groups, **extra):
        self.cfg_path.write_text(json.dumps({"log": {"enabled": False}, "groups": groups, **extra}))
        d = Daemon(self.cfg_path, self.state, dry_run=False, hw=self.hw)
        d._conflict_check = 1e18          # don't look for other real controllers in tests
        return d

    def pump_group(self, low, high=None):
        return {"name": "Pump", "enabled": True, "fans": ["kraken.pump"], "sensors": ["cpu.tctl"],
                "mode": "simple", "min_percent": 0, "ramp_up": 100, "ramp_down": 100,
                "simple": {"low": low, "high": high or low, "on_temp": 85, "off_temp": 78}}

    def test_kraken_is_found_as_controllable_pump(self):
        pump = self.hw.fans["kraken.pump"]
        self.assertTrue(pump.controllable)
        self.assertTrue(pump.is_pump)

    def test_service_drives_pump_in_manual_mode(self):
        d = self.daemon([self.pump_group(80)])
        d.cycle()
        self.assertEqual(read(self.dev["kraken"] / "pwm1_enable"), 1)
        self.assertEqual(read(self.dev["kraken"] / "pwm1"), round(80 * 255 / 100))

    def test_pump_minimum_applies_to_kraken_automatically(self):
        d = self.daemon([self.pump_group(20)], pump_min=60)   # not user-marked as a pump
        d.cycle()
        self.assertEqual(read(self.dev["kraken"] / "pwm1"), round(60 * 255 / 100))

    def test_stopping_hands_pump_a_safe_curve(self):
        d = self.daemon([self.pump_group(80)])
        d.cycle()
        d.release_all()
        self.assertEqual(read(self.dev["kraken"] / "pwm1_enable"), 2)      # self-running curve
        for i, temp in enumerate(range(20, 60), start=1):
            self.assertEqual(read(self.dev["kraken"] / f"temp1_auto_point{i}_pwm"),
                             round(safe_pump_curve(temp) * 255 / 100))

    def test_crash_restore_hands_pump_back_too(self):
        d = self.daemon([self.pump_group(80)])
        d.cycle()                              # service "crashes" here: no release_all
        restore_from_file.__globals__["Hardware"] = lambda: Hardware(self.tmp / "hwmon")
        try:
            restore_from_file(self.state)
        finally:
            restore_from_file.__globals__["Hardware"] = Hardware
        self.assertEqual(read(self.dev["kraken"] / "pwm1_enable"), 2)

    def test_board_fans_still_go_back_to_bios(self):
        g = self.pump_group(80)
        g["fans"] = ["board.fan4"]
        d = self.daemon([g])
        d.cycle()
        self.assertEqual(read(self.dev["board"] / "pwm4_enable"), 1)
        d.release_all()
        self.assertEqual(read(self.dev["board"] / "pwm4_enable"), 5)

    def test_pump_identify_runs_full_speed(self):
        d = self.daemon([])
        self.assertTrue(d.handle({"cmd": "identify", "fan": "kraken.pump"})["ok"])
        d.cycle()
        self.assertEqual(read(self.dev["kraken"] / "pwm1"), 255)

    def test_kraken_unplugged_and_replugged(self):
        d = self.daemon([self.pump_group(80)])
        d.cycle()
        # Unplug: the device folder disappears
        moved = self.tmp / "unplugged"
        self.dev["kraken"].rename(moved)
        d._conflict_check = 0
        d.cycle()                               # must not crash
        self.assertNotIn("kraken.pump", d.hw.fans)
        # Replug under a new hwmon number, reset to its 30% default
        new = self.tmp / "hwmon" / "hwmon20"
        moved.rename(new)
        w(new / "pwm1_enable", 0)
        w(new / "pwm1", 77)
        d._conflict_check = 0
        d.cycle()
        d.cycle()
        self.assertEqual(read(new / "pwm1_enable"), 1)
        self.assertEqual(read(new / "pwm1"), round(80 * 255 / 100))

    def test_linked_fan_shows_its_leaders_control(self):
        g = self.pump_group(70)
        g["fans"] = ["board.fan4"]
        d = self.daemon([g], links={"asus.fan1": "board.fan4"}, names={"board.fan4": "Radiator 1"})
        d.cycle()
        opt = {f["id"]: f for f in d.status()["fans"]}["asus.fan1"]
        self.assertEqual(opt["follows"], "board.fan4")
        self.assertEqual(opt["follows_label"], "Radiator 1")
        self.assertEqual(opt["controlled_by"], "Pump")      # the leader's group
        self.assertEqual(opt["percent"], 70)

    def test_link_rules(self):
        from fancontrol import config as cfgmod
        known = {"board.fan2"}
        cfgmod.validate({"links": {"asus.fan1": "board.fan2"}}, known_fans=known)
        with self.assertRaises(cfgmod.ConfigError):      # leader must be controllable
            cfgmod.validate({"links": {"asus.fan1": "gpu.fan"}}, known_fans=known)
        with self.assertRaises(cfgmod.ConfigError):      # controllable fans don't follow
            cfgmod.validate({"links": {"board.fan2": "board.fan2"}}, known_fans=known)

    def test_safe_curve_never_below_half_and_reaches_full(self):
        values = [safe_pump_curve(t) for t in range(20, 60)]
        self.assertGreaterEqual(min(values), 50)
        self.assertEqual(values[-1], 100)
        self.assertEqual(values, sorted(values))


class GpuPowerLimit(unittest.TestCase):
    setUp = KrakenPumpControl.setUp
    tearDown = KrakenPumpControl.tearDown
    daemon = KrakenPumpControl.daemon

    def cap(self):
        return read(self.dev["gpu"] / "power1_cap") // 1_000_000

    def test_not_touched_unless_set(self):
        d = self.daemon([])
        w(self.dev["gpu"] / "power1_cap", 280_000_000)   # something else set it
        d.cycle()
        self.assertEqual(self.cap(), 280)

    def test_applies_the_limit(self):
        d = self.daemon([], gpu_power_cap=270)
        d.cycle()
        self.assertEqual(self.cap(), 270)

    def test_puts_it_back_after_a_reset(self):
        d = self.daemon([], gpu_power_cap=270)
        d.cycle()
        w(self.dev["gpu"] / "power1_cap", 300_000_000)   # reboot / driver reset
        d.cycle()
        self.assertEqual(self.cap(), 270)

    def test_reset_to_default_then_hands_off(self):
        d = self.daemon([], gpu_power_cap=270)
        d.cycle()
        cfg = dict(d.config, gpu_power_cap=None)
        d.set_config(cfg)
        d.cycle()
        self.assertEqual(self.cap(), 300)                  # card default
        w(self.dev["gpu"] / "power1_cap", 250_000_000)   # set by something else later
        d.cycle()
        self.assertEqual(self.cap(), 250)                  # no longer managed

    def test_refuses_outside_card_range(self):
        from fancontrol import config as cfgmod
        d = self.daemon([])
        for bad in (150, 350):
            with self.assertRaises(cfgmod.ConfigError):
                d.set_config(dict(d.config, gpu_power_cap=bad))

    def test_dry_run_never_writes(self):
        self.cfg_path.write_text(json.dumps({"log": {"enabled": False}, "gpu_power_cap": 250}))
        d = Daemon(self.cfg_path, self.state, dry_run=True, hw=self.hw)
        d._conflict_check = 1e18
        d.cycle()
        self.assertEqual(self.cap(), 300)

    def test_status_reports_range_and_draw(self):
        d = self.daemon([], gpu_power_cap=270)
        d.cycle()
        p = d.status()["gpu_power"]
        self.assertEqual((p["min"], p["max"], p["default"], p["target"]), (210, 300, 300, 270))
        self.assertEqual(p["current"], 270)
        self.assertEqual(p["draw"], 250)


if __name__ == "__main__":
    unittest.main()
