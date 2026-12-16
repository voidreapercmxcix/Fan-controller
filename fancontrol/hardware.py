# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""Hardware discovery and access through the Linux hwmon interface.

Devices are found by driver *name* (amdgpu, nct6799, x53 ...), never by the
hwmonN number, because those numbers can change between reboots.

Nothing in this module writes to hardware unless a Fan's set_* method is
called. The daemon is the only thing that calls those.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

HWMON_ROOT = Path("/sys/class/hwmon")

# NZXT Kraken models handled by the kernel's nzxt-kraken3 driver.
KRAKEN_NAMES = {"x53", "x63", "x73", "z53", "z63", "z73", "kraken2023", "kraken2023elite"}

# Board temperature labels worth showing. Others (AUXTIN, PCH on AMD boards)
# are usually unconnected and only add noise.
BOARD_TEMP_LABELS = {"SYSTIN": ("board.system", "Motherboard"),
                     "CPUTIN": ("board.cpu_socket", "CPU socket")}


def _read(path: Path) -> str | None:
    try:
        return path.read_text().strip()
    except OSError:
        return None


def _read_int(path: Path | None) -> int | None:
    if path is None:
        return None
    value = _read(path)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _write(path: Path, value: int) -> None:
    path.write_text(f"{int(value)}\n")


@dataclass
class Sensor:
    id: str
    label: str
    path: Path
    kind: str = "temp"      # "temp" (°C) or "power" (W)
    scale: float = 1000.0   # hwmon reports millidegrees / microwatts

    @property
    def unit(self) -> str:
        return "W" if self.kind == "power" else "°C"

    def read(self) -> float | None:
        raw = _read_int(self.path)
        return None if raw is None else raw / self.scale


@dataclass
class Fan:
    id: str
    label: str
    rpm_path: Path | None
    pwm_path: Path | None = None
    enable_path: Path | None = None
    controllable: bool = False
    owner: str = "BIOS"     # who controls it when we don't: BIOS, GPU, Kraken
    is_pump: bool = False   # a real pump the hardware tells us about (not user-marked)

    def paths_ok(self) -> bool:
        return self.rpm_path is None or self.rpm_path.exists()

    def rpm(self) -> int | None:
        return _read_int(self.rpm_path)

    def percent(self) -> int | None:
        raw = _read_int(self.pwm_path)
        return None if raw is None else round(raw * 100 / 255)

    def enable_mode(self) -> int | None:
        return _read_int(self.enable_path)

    # --- writes: only ever called by the daemon ---
    def take_control(self) -> None:
        self.set_enable_mode(1)          # 1 = manual on hwmon

    def hand_back(self, mode: int) -> None:
        self.set_enable_mode(mode)       # back to the BIOS mode we saved

    def set_enable_mode(self, mode: int) -> None:
        if not self.controllable or self.enable_path is None:
            raise PermissionError(f"{self.id} is not controllable")
        _write(self.enable_path, mode)

    def set_percent(self, pct: float) -> None:
        if not self.controllable or self.pwm_path is None:
            raise PermissionError(f"{self.id} is not controllable")
        pct = max(0.0, min(100.0, pct))
        _write(self.pwm_path, round(pct * 255 / 100))


@dataclass
class PowerCap:
    """A GPU's power limit (amdgpu power1_cap). Values in watts; hwmon uses microwatts."""
    id: str
    dev: Path

    def _w(self, name: str) -> float | None:
        raw = _read_int(self.dev / name)
        return None if raw is None else raw / 1_000_000

    def current(self) -> float | None:
        return self._w("power1_cap")

    def minimum(self) -> float | None:
        return self._w("power1_cap_min")

    def maximum(self) -> float | None:
        return self._w("power1_cap_max")

    def default(self) -> float | None:
        return self._w("power1_cap_default")

    def paths_ok(self) -> bool:
        return (self.dev / "power1_cap").exists()

    # --- write: only ever called by the daemon ---
    def set(self, watts: float) -> float:
        """Set the cap, kept inside the card's own allowed range. Returns what was set."""
        lo, hi = self.minimum(), self.maximum()
        if lo is None or hi is None:
            raise OSError("the card doesn't report its allowed power range")
        watts = max(lo, min(hi, float(watts)))
        _write(self.dev / "power1_cap", round(watts * 1_000_000))
        return watts


def safe_pump_curve(temp: int) -> int:
    """Fallback pump curve (coolant °C -> %) written into the Kraken whenever the
    app lets go of it, so the pump always looks after itself."""
    if temp <= 30:
        return 50
    if temp <= 40:
        return 50 + (temp - 30) * 2      # 50% at 30°C -> 70% at 40°C
    if temp <= 50:
        return 70 + (temp - 40) * 3      # 70% at 40°C -> 100% at 50°C
    return 100


@dataclass
class KrakenPump(Fan):
    """NZXT Kraken pump, driven through the kernel's nzxt-kraken3 driver.

    pwm1_enable: 1 = fixed speed set by pwm1, 2 = the Kraken follows its own
    coolant-temperature curve (temp1_auto_point1..40_pwm = 20..59 °C).
    The Kraken keeps whatever it was last told, even if this app stops.
    """
    curve_dir: Path | None = None

    def take_control(self) -> None:
        _write(self.enable_path, 1)

    def hand_back(self, mode: int = 2) -> None:
        # Always hand back to a safe self-running curve, never a fixed speed.
        for i, temp in enumerate(range(20, 60), start=1):
            _write(self.curve_dir / f"temp1_auto_point{i}_pwm", round(safe_pump_curve(temp) * 255 / 100))
        _write(self.enable_path, 2)

    def set_percent(self, pct: float) -> None:
        pct = max(20.0, min(100.0, pct))   # the driver's own limits for the pump
        _write(self.pwm_path, round(pct * 255 / 100))


class Hardware:
    """Everything we can see on this machine, keyed by stable ids."""

    def __init__(self, root: Path = HWMON_ROOT):
        self.root = root
        self.sensors: dict[str, Sensor] = {}
        self.fans: dict[str, Fan] = {}
        self.power_caps: dict[str, PowerCap] = {}
        self.discover()

    # ------------------------------------------------------------------ #
    def _signature(self):
        """Which devices exist right now; changes when something is plugged in or out."""
        return tuple(sorted((p.name, _read(p / "name")) for p in self.root.iterdir()))

    def discover(self) -> None:
        self.sensors.clear()
        self.fans.clear()
        self.power_caps.clear()
        self.signature = self._signature()
        counts: dict[str, int] = {}
        for dev in sorted(self.root.iterdir(), key=lambda p: _natural(p.name)):
            name = _read(dev / "name")
            if not name:
                continue
            n = counts.get(name, 0)
            counts[name] = n + 1
            if name == "amdgpu":
                self._add_amdgpu(dev, n)
            elif name == "k10temp" and n == 0:
                self._add_k10temp(dev)
            elif re.fullmatch(r"nct6\d{3}", name):
                self._add_nct(dev, n)
            elif name in KRAKEN_NAMES:
                self._add_kraken(dev, n)
            elif name == "asusec":
                self._add_asusec(dev)
            elif name == "nvme":
                self._add_temp(f"nvme{n + 1}", f"NVMe drive {n + 1}", dev / "temp1_input")

    # ------------------------------------------------------------------ #
    def _add_temp(self, sid: str, label: str, path: Path, kind="temp", scale=1000.0):
        if path.exists():
            self.sensors[sid] = Sensor(sid, label, path, kind, scale)

    def _add_amdgpu(self, dev: Path, n: int) -> None:
        # Only the discrete card has a fan; skip an integrated GPU if enabled.
        if not (dev / "fan1_input").exists():
            return
        prefix = "gpu" if n == 0 else f"gpu{n + 1}"
        nice = {"edge": "GPU edge", "junction": "GPU junction", "mem": "GPU memory"}
        for label_file in sorted(dev.glob("temp*_label")):
            lab = _read(label_file) or ""
            if lab in nice:
                self._add_temp(f"{prefix}.{lab}", nice[lab],
                               label_file.with_name(label_file.name.replace("_label", "_input")))
        for pfile in ("power1_average", "power1_input"):
            if (dev / pfile).exists():
                self._add_temp(f"{prefix}.power", "GPU power", dev / pfile, "power", 1_000_000.0)
                break
        if (dev / "power1_cap").exists() and (dev / "power1_cap_max").exists():
            self.power_caps[prefix] = PowerCap(prefix, dev)
        # RDNA3/RDNA4: pwm1 is read-only; the fan is run by the card's firmware.
        self.fans[f"{prefix}.fan"] = Fan(f"{prefix}.fan", "GPU fan", dev / "fan1_input",
                                         dev / "pwm1", owner="GPU")

    def _add_k10temp(self, dev: Path) -> None:
        for label_file in dev.glob("temp*_label"):
            lab = _read(label_file)
            inp = label_file.with_name(label_file.name.replace("_label", "_input"))
            if lab == "Tctl":
                self._add_temp("cpu.tctl", "CPU", inp)

    def _add_nct(self, dev: Path, n: int) -> None:
        prefix = "board" if n == 0 else f"board{n + 1}"
        for label_file in dev.glob("temp*_label"):
            lab = _read(label_file)
            if lab in BOARD_TEMP_LABELS:
                sid, nice = BOARD_TEMP_LABELS[lab]
                self._add_temp(sid.replace("board", prefix, 1), nice,
                               label_file.with_name(label_file.name.replace("_label", "_input")))
        for pwm in sorted(dev.glob("pwm[0-9]"), key=lambda p: _natural(p.name)):
            i = pwm.name[3:]
            fid = f"{prefix}.fan{i}"
            self.fans[fid] = Fan(fid, f"Fan header {i}", dev / f"fan{i}_input", pwm,
                                 dev / f"pwm{i}_enable", controllable=True, owner="BIOS")

    def _add_kraken(self, dev: Path, n: int) -> None:
        prefix = "kraken" if n == 0 else f"kraken{n + 1}"
        self._add_temp(f"{prefix}.coolant", "Kraken coolant", dev / "temp1_input")
        can_drive = (dev / "pwm1_enable").exists() and (dev / "temp1_auto_point40_pwm").exists()
        self.fans[f"{prefix}.pump"] = KrakenPump(
            f"{prefix}.pump", "Kraken pump", dev / "fan1_input", dev / "pwm1",
            dev / "pwm1_enable", controllable=can_drive, owner="Kraken", is_pump=True,
            curve_dir=dev)

    def _add_asusec(self, dev: Path) -> None:
        for label_file in dev.glob("temp*_label"):
            lab = _read(label_file) or ""
            inp = label_file.with_name(label_file.name.replace("_label", "_input"))
            value = _read_int(inp)
            # "CPU" and "Motherboard" duplicate k10temp / SYSTIN, so skip them.
            if lab in ("CPU", "Motherboard"):
                continue
            if value is not None and 0 < value < 125_000 and lab:
                sid = "asus." + re.sub(r"[^a-z0-9]+", "_", lab.lower()).strip("_")
                self._add_temp(sid, lab.replace("_", " "), inp)
        if (dev / "fan1_input").exists():
            lab = _read(dev / "fan1_label") or "Fan"
            self.fans["asus.fan1"] = Fan("asus.fan1", lab.replace("_", " "),
                                         dev / "fan1_input", owner="BIOS")

    # ------------------------------------------------------------------ #
    def paths_ok(self) -> bool:
        """False if a device has gone away or moved (e.g. the Kraken was replugged)."""
        return (self._signature() == self.signature
                and all(s.path.exists() for s in self.sensors.values())
                and all(f.paths_ok() for f in self.fans.values())
                and all(p.paths_ok() for p in self.power_caps.values()))

    def read_sensors(self) -> dict[str, float | None]:
        return {sid: s.read() for sid, s in self.sensors.items()}


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


if __name__ == "__main__":
    # Quick read-only check:  python3 -m fancontrol.hardware
    hw = Hardware()
    print("Sensors:")
    for sid, s in hw.sensors.items():
        v = s.read()
        print(f"  {sid:22} {s.label:18} {'n/a' if v is None else f'{v:.1f} {s.unit}'}")
    print("Fans:")
    for fid, f in hw.fans.items():
        print(f"  {fid:22} {f.label:18} rpm={f.rpm()} pwm={f.percent()}% "
              f"mode={f.enable_mode()} controllable={f.controllable} owner={f.owner}")
