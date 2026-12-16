# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Configuration: loading, validating and saving.

The config is plain JSON so it can be read and edited by hand if needed.
Every value coming from the GUI goes through validate() before the daemon
uses it, so a bad value can never reach the hardware.
"""
from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("/etc/fan-controller/config.json")

DEFAULT_SIMPLE = {
    "low": 30,          # % in normal use
    "high": 50,         # % when boosted
    "on_temp": 85,      # boost when the sensor stays at/above this ...
    "off_temp": 78,     # ... and return to normal once it stays at/below this
    "hold_up": 5,       # seconds above on_temp before boosting
    "hold_down": 30,    # seconds below off_temp before returning to normal
    "ignore_blips": 3,  # a countdown only restarts if the temperature stays on
                        # the wrong side this long; shorter spikes are ignored
}

DEFAULT_CURVE = {
    "points": [[40, 30], [60, 35], [75, 45], [85, 60], [95, 100]],
    "smoothing": 10,    # seconds of temperature averaging
}

DEFAULT_GROUP = {
    "name": "New group",
    "enabled": False,
    "fans": [],
    "sensors": ["gpu.junction"],   # the hottest of these is used
    "mode": "simple",              # "simple" or "curve"
    "min_percent": 20,             # never go below this
    "ramp_up": 10,                 # max % change per second going up
    "ramp_down": 3,                # ... and going down (slower = calmer)
    "simple": DEFAULT_SIMPLE,
    "curve": DEFAULT_CURVE,
}

DEFAULT_CONFIG = {
    "version": 1,
    "interval": 1.0,               # seconds between control updates
    "sensor_timeout": 10,          # seconds of lost readings before failsafe
    "names": {},                   # user names for fans/sensors, e.g. {"board.fan4": "Front top"}
    "pumps": [],                   # fans that are really pumps: never run below pump_min
    "pump_min": 60,                # % a pump is never allowed to drop below
    "hidden": [],                  # fans/sensors hidden from the window
    "gpu_power_cap": None,        # watts; None = leave the card's power limit alone
    "links": {},                   # read-only fan -> the header that drives it,
                                   # e.g. {"asus.fan1": "board.fan2"} (CPU_OPT copies CPU_FAN)
    "log": {"enabled": True, "path": "/var/lib/fan-controller/history.csv", "every": 5},
    "groups": [],
}


class ConfigError(ValueError):
    pass


def _num(value, name, lo, hi):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must be a number")
    if not lo <= v <= hi:
        raise ConfigError(f"{name} must be between {lo} and {hi}")
    return v


def validate(cfg: dict, known_fans: set[str] | None = None,
             known_sensors: set[str] | None = None,
             power_range: tuple[float, float] | None = None) -> dict:
    """Return a cleaned copy of cfg, or raise ConfigError explaining the problem."""
    if not isinstance(cfg, dict):
        raise ConfigError("config must be a JSON object")
    out = copy.deepcopy(DEFAULT_CONFIG)
    out["interval"] = _num(cfg.get("interval", 1.0), "interval", 0.5, 10)
    out["sensor_timeout"] = _num(cfg.get("sensor_timeout", 10), "sensor_timeout", 3, 120)
    names = cfg.get("names", {})
    if not isinstance(names, dict):
        raise ConfigError("names must be an object")
    out["names"] = {str(k): str(v)[:40] for k, v in names.items() if str(v).strip()}
    pumps = cfg.get("pumps", [])
    if not isinstance(pumps, list):
        raise ConfigError("pumps must be a list")
    for p in pumps:
        if known_fans is not None and p not in known_fans:
            raise ConfigError(f"{p} can't be marked as a pump because this app can't control it")
    out["pumps"] = sorted({str(p) for p in pumps})
    out["pump_min"] = _num(cfg.get("pump_min", 60), "pump minimum speed", 30, 100)
    hidden = cfg.get("hidden", [])
    if not isinstance(hidden, list):
        raise ConfigError("hidden must be a list")
    out["hidden"] = sorted({str(h) for h in hidden})
    links = cfg.get("links", {})
    if not isinstance(links, dict):
        raise ConfigError("links must be an object")
    for follower, leader in links.items():
        if follower == leader:
            raise ConfigError(f"{follower} can't follow itself")
        if known_fans is not None and follower in known_fans:
            raise ConfigError(f"{follower} has its own speed control, so it doesn't need to follow another fan")
        if known_fans is not None and leader not in known_fans:
            raise ConfigError(f"{follower} can only follow a fan this app can control")
    out["links"] = {str(k): str(v) for k, v in links.items()}
    cap = cfg.get("gpu_power_cap")
    if cap is not None:
        lo, hi = power_range if power_range else (1, 1000)
        out["gpu_power_cap"] = _num(cap, "GPU power limit", lo, hi)
    log = cfg.get("log", {})
    out["log"]["enabled"] = bool(log.get("enabled", True))
    out["log"]["path"] = str(log.get("path", out["log"]["path"]))
    out["log"]["every"] = _num(log.get("every", 5), "log.every", 1, 600)

    used_fans: dict[str, str] = {}
    groups = cfg.get("groups", [])
    if not isinstance(groups, list):
        raise ConfigError("groups must be a list")
    for i, g in enumerate(groups):
        out["groups"].append(_validate_group(g, i, used_fans, known_fans, known_sensors))
    return out


def _validate_group(g, i, used_fans, known_fans, known_sensors) -> dict:
    if not isinstance(g, dict):
        raise ConfigError(f"group {i + 1} must be an object")
    name = str(g.get("name", "")).strip() or f"Group {i + 1}"
    where = f'group "{name}"'
    out = copy.deepcopy(DEFAULT_GROUP)
    out["name"] = name[:40]
    out["enabled"] = bool(g.get("enabled", False))
    out["mode"] = g.get("mode", "simple")
    if out["mode"] not in ("simple", "curve"):
        raise ConfigError(f"{where}: mode must be simple or curve")

    fans = [str(f) for f in g.get("fans", [])]
    for f in fans:
        if known_fans is not None and f not in known_fans:
            raise ConfigError(f"{where}: {f} is not a fan this controller can drive")
        if f in used_fans and out["enabled"]:
            raise ConfigError(f"{where}: {f} is already in group \"{used_fans[f]}\"")
        if out["enabled"]:
            used_fans[f] = name
    out["fans"] = fans

    sensors = [str(s) for s in g.get("sensors", [])]
    if out["enabled"] and not sensors:
        raise ConfigError(f"{where}: pick at least one temperature to follow")
    for s in sensors:
        if known_sensors is not None and s not in known_sensors:
            raise ConfigError(f"{where}: unknown sensor {s}")
    out["sensors"] = sensors

    out["min_percent"] = _num(g.get("min_percent", 20), f"{where} minimum speed", 0, 100)
    out["ramp_up"] = _num(g.get("ramp_up", 10), f"{where} ramp up", 0.5, 100)
    out["ramp_down"] = _num(g.get("ramp_down", 3), f"{where} ramp down", 0.5, 100)

    s = {**DEFAULT_SIMPLE, **g.get("simple", {})}
    simple = {
        "low": _num(s["low"], f"{where} normal speed", 0, 100),
        "high": _num(s["high"], f"{where} boost speed", 0, 100),
        "on_temp": _num(s["on_temp"], f"{where} boost temperature", 20, 110),
        "off_temp": _num(s["off_temp"], f"{where} return temperature", 20, 110),
        "hold_up": _num(s["hold_up"], f"{where} boost delay", 0, 600),
        "hold_down": _num(s["hold_down"], f"{where} return delay", 0, 600),
        "ignore_blips": _num(s["ignore_blips"], f"{where} blip time", 0, 30),
    }
    if simple["off_temp"] >= simple["on_temp"]:
        raise ConfigError(f"{where}: the return temperature must be lower than the boost temperature")
    if simple["high"] < simple["low"]:
        raise ConfigError(f"{where}: boost speed must be at least the normal speed")
    out["simple"] = simple

    c = {**DEFAULT_CURVE, **g.get("curve", {})}
    pts = c.get("points", [])
    if not isinstance(pts, list) or len(pts) < 2:
        raise ConfigError(f"{where}: a curve needs at least 2 points")
    clean = []
    for p in pts:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            raise ConfigError(f"{where}: curve points must be [temperature, speed]")
        clean.append([_num(p[0], f"{where} curve temperature", 0, 120),
                      _num(p[1], f"{where} curve speed", 0, 100)])
    clean.sort(key=lambda p: p[0])
    out["curve"] = {"points": clean,
                    "smoothing": _num(c.get("smoothing", 10), f"{where} smoothing", 0, 120)}
    return out


def load(path: Path = DEFAULT_CONFIG_PATH) -> dict:
    """Load config; a missing file gives the defaults (no groups = BIOS keeps control)."""
    try:
        with open(path) as fh:
            return validate(json.load(fh))
    except FileNotFoundError:
        return copy.deepcopy(DEFAULT_CONFIG)


def save(cfg: dict, path: Path = DEFAULT_CONFIG_PATH) -> None:
    """Write atomically so a crash mid-save can never leave a half-written file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(cfg, fh, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def new_group(name: str = "New group") -> dict:
    g = copy.deepcopy(DEFAULT_GROUP)
    g["name"] = name
    return g
