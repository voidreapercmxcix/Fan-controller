# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Fan group decision logic.

Pure logic with no hardware access, so it can be tested on its own.
Each group gets a GroupController that turns temperature readings into a
target fan speed (%).
"""
from __future__ import annotations


def hottest(values):
    """The group follows the hottest of its sensors. Missing readings are ignored."""
    valid = [v for v in values if v is not None]
    return max(valid) if valid else None


def curve_percent(points, temp):
    """Linear interpolation along [[temp, pct], ...] (sorted by temp)."""
    if temp <= points[0][0]:
        return points[0][1]
    if temp >= points[-1][0]:
        return points[-1][1]
    for (t0, p0), (t1, p1) in zip(points, points[1:]):
        if t0 <= temp <= t1:
            if t1 == t0:
                return max(p0, p1)
            return p0 + (p1 - p0) * (temp - t0) / (t1 - t0)
    return points[-1][1]


def apply_pump_floor(commanded: dict, pumps, floor: float) -> dict:
    """Pumps are never allowed below `floor` %, whatever a group asks for."""
    return {fid: (max(pct, floor) if fid in pumps else pct) for fid, pct in commanded.items()}


class GroupController:
    """One fan group. Call step() once per control cycle."""

    def __init__(self, group: dict, sensor_timeout: float = 10.0):
        self.g = group
        self.sensor_timeout = sensor_timeout
        self.stage = "normal"          # simple mode: "normal" or "boost"
        self._pending_since = None     # when the temperature crossed a threshold
        self._blip_since = None        # when it went back the other way (maybe a blip)
        self.smoothed = None           # curve mode: averaged temperature
        self.output = None             # speed actually being sent (after ramping)
        self.target = None             # speed we are heading towards
        self.temp = None               # latest raw temperature
        self._last_ok = None
        self.failsafe = False

    # ------------------------------------------------------------------ #
    def step(self, temp: float | None, now: float, dt: float) -> float:
        self.temp = temp
        if temp is None:
            # Lost the sensor: keep the last speed briefly, then go full speed.
            if self._last_ok is None or now - self._last_ok > self.sensor_timeout:
                self.failsafe = True
                self.target = self.output = 100.0
                return self.output
            return self.output if self.output is not None else 100.0

        self._last_ok = now
        self.failsafe = False
        if self.g["mode"] == "simple":
            desired = self._simple(temp, now)
        else:
            desired = self._curve(temp, dt)
        desired = max(desired, self.g["min_percent"])
        self.target = desired
        self.output = self._ramp(desired, dt)
        return self.output

    # ------------------------------------------------------------------ #
    def _simple(self, temp: float, now: float) -> float:
        s = self.g["simple"]
        if self.stage == "normal":
            crossing, hold, next_stage = temp >= s["on_temp"], s["hold_up"], "boost"
        else:
            crossing, hold, next_stage = temp <= s["off_temp"], s["hold_down"], "normal"

        if crossing:
            self._blip_since = None
            if self._pending_since is None:
                self._pending_since = now
            if now - self._pending_since >= hold:
                self.stage = next_stage
                self._pending_since = None
        elif self._pending_since is not None:
            # Back on the wrong side. Only cancel the countdown if it stays
            # there for longer than a blip; short spikes/dips are ignored.
            if self._blip_since is None:
                self._blip_since = now
            if now - self._blip_since >= s["ignore_blips"]:
                self._pending_since = None
                self._blip_since = None
        return s["high"] if self.stage == "boost" else s["low"]

    def pending_seconds(self, now: float) -> float | None:
        """How long the temperature has been past the next threshold (for the GUI)."""
        return None if self._pending_since is None else now - self._pending_since

    def _curve(self, temp: float, dt: float) -> float:
        window = self.g["curve"]["smoothing"]
        if self.smoothed is None or window <= 0:
            self.smoothed = temp
        else:
            alpha = dt / (window + dt)
            self.smoothed += alpha * (temp - self.smoothed)
        return curve_percent(self.g["curve"]["points"], self.smoothed)

    def _ramp(self, desired: float, dt: float) -> float:
        if self.output is None:
            return desired
        if desired > self.output:
            return min(desired, self.output + self.g["ramp_up"] * dt)
        return max(desired, self.output - self.g["ramp_down"] * dt)
