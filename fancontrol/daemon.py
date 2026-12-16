# SPDX-License-Identifier: PolyForm-Shield-1.0.0
# Copyright (c) 2026 James
"""The background service that actually drives the fans.

Runs as root (it has to, to write fan speeds). The GUI talks to it over a
local socket and never touches hardware itself.

Safety rules built in here:
  * Only fans in an *enabled* group are ever taken over. Everything else
    stays under BIOS control.
  * The original BIOS mode of every fan we take over is saved to a file
    before we touch it. On exit, crash-restart or `--restore`, those modes
    are put back so the BIOS resumes control.
  * If another fan controller (e.g. CoolerControl) is running, we refuse to
    control anything and just monitor, so the two never fight.
  * If a group's temperature sensor stops reporting, its fans go to 100%.

Test safely without root:
    python3 -m fancontrol.daemon --dry-run --config ./config.json \
        --socket /tmp/fan-controller.sock --state-dir /tmp/fan-controller
In dry-run nothing is ever written to hardware.
"""
from __future__ import annotations

import argparse
import collections
import csv
import grp
import json
import logging
import os
import signal
import socketserver
import sys
import threading
import time
from pathlib import Path

from . import config as cfgmod
from .controller import GroupController, apply_pump_floor, hottest
from .hardware import Hardware

log = logging.getLogger("fan-controller")

DEFAULT_SOCKET = "/run/fan-controller/control.sock"
DEFAULT_STATE_DIR = "/run/fan-controller"
SOCKET_GROUP = "wheel"
MANUAL_MODE = 1
FALLBACK_BIOS_MODE = 5          # SmartFan IV on Nuvoton chips
HISTORY_SECONDS = 3600
CONFLICTING = ("coolercontrold", "fancontrol", "lactd", "corectrl_helper")


def find_conflicts() -> list[str]:
    """Other fan-control programs that would fight with us."""
    found = []
    me = os.getpid()
    for p in Path("/proc").iterdir():
        if not p.name.isdigit() or int(p.name) == me:
            continue
        try:
            comm = (p / "comm").read_text().strip()
        except OSError:
            continue
        if comm in CONFLICTING and comm not in found:
            found.append(comm)
    return found


class Daemon:
    def __init__(self, config_path: Path, state_dir: Path, dry_run: bool, hw: Hardware | None = None):
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.dry_run = dry_run
        self.lock = threading.RLock()
        self.stop_event = threading.Event()

        self.hw = hw if hw is not None else Hardware()
        self.controllers: dict[str, GroupController] = {}
        self.claimed: set[str] = set()
        self.saved_modes = self._load_saved_modes()
        self.identify_until: dict[str, tuple[float, float]] = {}   # fan -> (until, %)
        self.commanded: dict[str, float] = {}
        self.errors: dict[str, str] = {}
        self.conflicts: list[str] = []
        self._conflict_check = 0.0
        self.history = collections.deque()
        self.readings: dict[str, float | None] = {}
        self._last_cycle = time.monotonic()
        self._last_log = 0.0
        self._log_ok = True
        self._power_reset_pending = False   # set when the user picks "card default"
        self.power_error: str | None = None

        self.apply_config(cfgmod.load(self.config_path))
        # Fans left in manual mode by a crashed previous run go back to BIOS
        # until a group claims them again.
        for fid in list(self.saved_modes):
            self.claimed.add(fid)

    # ------------------------------------------------------------ config
    @property
    def blocked(self) -> bool:
        """True when another controller is running. Dry runs never write, so never block."""
        return bool(self.conflicts) and not self.dry_run

    @property
    def pump_ids(self) -> set[str]:
        """User-marked pumps plus pumps the hardware reports (the Kraken)."""
        return set(self.config["pumps"]) | {f for f, fan in self.hw.fans.items() if fan.is_pump}

    @property
    def controllable_fans(self) -> set[str]:
        return {f for f, fan in self.hw.fans.items() if fan.controllable}

    @property
    def temp_sensors(self) -> set[str]:
        return {s for s, sen in self.hw.sensors.items() if sen.kind == "temp"}

    def apply_config(self, cfg: dict) -> None:
        with self.lock:
            new = {}
            for g in cfg["groups"]:
                if not g["enabled"]:
                    continue
                c = GroupController(g, cfg["sensor_timeout"])
                prev = self.controllers.get(g["name"])
                if prev is not None:
                    c.output = prev.output          # no sudden jump on save
                    if prev.g["mode"] == g["mode"]:
                        c.stage = prev.stage
                new[g["name"]] = c
            self.controllers = new
            old = getattr(self, "config", None)
            if old is not None and old.get("gpu_power_cap") is not None \
                    and cfg.get("gpu_power_cap") is None:
                self._power_reset_pending = True     # hand the card back its default once
            self.config = cfg

    def _power_range(self):
        cap = self.hw.power_caps.get("gpu")
        if cap is None:
            return None
        lo, hi = cap.minimum(), cap.maximum()
        return (lo, hi) if lo is not None and hi is not None else None

    def _apply_power_cap(self) -> None:
        """Keep the GPU power limit where the user set it (e.g. after a reboot or a
        driver reset). Does nothing at all unless a limit has been set."""
        cap = self.hw.power_caps.get("gpu")
        if cap is None:
            return
        try:
            if self._power_reset_pending:
                self._power_reset_pending = False
                default = cap.default()
                if default is not None and not self.dry_run:
                    cap.set(default)
                    log.info("GPU power limit handed back to the card default (%.0f W)", default)
                self.power_error = None
                return
            want = self.config.get("gpu_power_cap")
            if want is None:
                return
            rng = self._power_range()
            if rng:
                want = max(rng[0], min(rng[1], want))
            now = cap.current()
            if now is None or abs(now - want) >= 1:
                if not self.dry_run:
                    cap.set(want)
                    log.info("GPU power limit set to %.0f W (was %s)", want,
                             "unknown" if now is None else f"{now:.0f} W")
            self.power_error = None
        except OSError as e:
            if self.power_error != str(e):          # log once, not every second
                log.error("could not set the GPU power limit: %s", e)
            self.power_error = str(e)

    def _power_status(self):
        cap = self.hw.power_caps.get("gpu")
        if cap is None:
            return None
        return {"current": cap.current(), "min": cap.minimum(), "max": cap.maximum(),
                "default": cap.default(), "target": self.config.get("gpu_power_cap"),
                "draw": self.readings.get("gpu.power"), "error": self.power_error}

    def set_config(self, raw: dict) -> dict:
        cfg = cfgmod.validate(raw, self.controllable_fans, self.temp_sensors, self._power_range())
        cfgmod.save(cfg, self.config_path)
        self.apply_config(cfg)
        log.info("config saved (%d groups, %d enabled)", len(cfg["groups"]), len(self.controllers))
        return cfg

    # ------------------------------------------------------ saved modes
    @property
    def _modes_file(self) -> Path:
        return self.state_dir / "saved_modes.json"

    def _load_saved_modes(self) -> dict[str, int]:
        try:
            return {k: int(v) for k, v in json.loads(self._modes_file.read_text()).items()}
        except (OSError, ValueError):
            return {}

    def _store_saved_modes(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._modes_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.saved_modes))
        os.replace(tmp, self._modes_file)

    # ------------------------------------------------ claiming fans
    def _claim(self, fid: str) -> None:
        if fid in self.claimed:
            return
        fan = self.hw.fans[fid]
        if fid not in self.saved_modes:
            mode = fan.enable_mode()
            # Never "restore" to manual mode: that would freeze the fan at
            # whatever speed it was last given. Use the BIOS curve instead.
            self.saved_modes[fid] = FALLBACK_BIOS_MODE if mode in (None, MANUAL_MODE) else mode
            self._store_saved_modes()
        if not self.dry_run:
            fan.take_control()
        self.claimed.add(fid)
        log.info("took control of %s", fid)

    def _release(self, fid: str) -> None:
        mode = self.saved_modes.get(fid, FALLBACK_BIOS_MODE)
        try:
            if not self.dry_run and fid in self.hw.fans:
                self.hw.fans[fid].hand_back(mode)
        except OSError as e:
            log.error("could not hand %s back to BIOS: %s", fid, e)
            return
        self.claimed.discard(fid)
        self.saved_modes.pop(fid, None)
        self._store_saved_modes()
        log.info("handed %s back to %s (mode %s)", fid, self.hw.fans.get(fid).owner if fid in self.hw.fans else "BIOS", mode)

    def release_all(self) -> None:
        with self.lock:
            for fid in list(self.claimed):
                self._release(fid)

    # ------------------------------------------------------------ cycle
    def cycle(self) -> None:
        with self.lock:
            now = time.monotonic()
            dt = max(0.05, min(5.0, now - self._last_cycle))
            self._last_cycle = now
            self.readings = self.hw.read_sensors()

            if now - self._conflict_check > 10 or not self._conflict_check:
                self.conflicts = find_conflicts()
                self._conflict_check = now
                if not self.hw.paths_ok():
                    # A device went away or moved (e.g. Kraken replugged): find it again.
                    log.warning("hardware changed; searching for devices again")
                    self.hw.discover()
                    for fid in list(self.claimed):
                        if fid not in self.hw.fans:
                            self.claimed.discard(fid)

            commanded: dict[str, float] = {}
            for c in self.controllers.values():
                temp = hottest(self.readings.get(s) for s in c.g["sensors"])
                pct = c.step(temp, now, dt)
                for fid in c.g["fans"]:
                    commanded[fid] = pct
            for fid, (until, pct) in list(self.identify_until.items()):
                if now >= until:
                    del self.identify_until[fid]
                else:
                    commanded[fid] = pct
            commanded = apply_pump_floor(commanded, self.pump_ids, self.config["pump_min"])
            self.commanded = commanded

            if self.blocked:
                if self.claimed:
                    log.warning("another fan controller is running (%s); handing fans back",
                                ", ".join(self.conflicts))
                    self.release_all()
            else:
                for fid, pct in commanded.items():
                    if fid not in self.hw.fans:        # device unplugged right now
                        self.errors[fid] = "not connected"
                        continue
                    try:
                        self._claim(fid)
                        if not self.dry_run:
                            self.hw.fans[fid].set_percent(pct)
                        self.errors.pop(fid, None)
                    except OSError as e:
                        self.errors[fid] = str(e)
                        log.error("could not set %s: %s", fid, e)
                for fid in list(self.claimed - commanded.keys()):
                    self._release(fid)

            self._apply_power_cap()
            self._record(time.time())

    def _record(self, wall: float) -> None:
        sample = {
            "t": round(wall, 1),
            "s": {k: (None if v is None else round(v, 1)) for k, v in self.readings.items()},
            "f": {k: f.rpm() for k, f in self.hw.fans.items()},
            "p": self._fan_percents(),
        }
        self.history.append(sample)
        while self.history and wall - self.history[0]["t"] > HISTORY_SECONDS:
            self.history.popleft()
        logcfg = self.config["log"]
        if logcfg["enabled"] and self._log_ok and wall - self._last_log >= logcfg["every"]:
            self._last_log = wall
            self._write_csv(sample, Path(logcfg["path"]))

    def _fan_percents(self) -> dict[str, float | None]:
        out = {}
        for fid, fan in self.hw.fans.items():
            if self.dry_run and fid in self.commanded:
                out[fid] = round(self.commanded[fid], 1)   # what we *would* set
            else:
                out[fid] = fan.percent()
        return out

    def _write_csv(self, sample: dict, path: Path) -> None:
        sensors = sorted(sample["s"])
        fans = sorted(sample["f"])
        header = (["time"] + sensors + [f"{f}_rpm" for f in fans] + [f"{f}_pct" for f in fans])
        row = ([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sample["t"]))]
               + [sample["s"][s] for s in sensors]
               + [sample["f"][f] for f in fans] + [sample["p"][f] for f in fans])
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 20_000_000:
                path.replace(path.with_suffix(".old.csv"))
            new = not path.exists()
            if not new:
                with open(path) as fh:
                    new = fh.readline().strip().split(",") != header
                if new:
                    path.replace(path.with_suffix(".old.csv"))
            with open(path, "a", newline="") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(header)
                w.writerow(row)
        except OSError as e:
            log.warning("history log disabled: %s", e)
            self._log_ok = False

    # ----------------------------------------------------------- status
    def status(self) -> dict:
        with self.lock:
            now = time.monotonic()
            names = self.config["names"]
            fan_group = {f: c.g["name"] for c in self.controllers.values() for f in c.g["fans"]}
            groups = []
            for g in self.config["groups"]:
                c = self.controllers.get(g["name"])
                groups.append({
                    "name": g["name"], "enabled": g["enabled"], "mode": g["mode"],
                    "temp": None if c is None else c.temp,
                    "smoothed": None if c is None else c.smoothed,
                    "stage": None if c is None else c.stage,
                    "pending": None if c is None else c.pending_seconds(now),
                    "target": None if c is None else c.target,
                    "output": None if c is None else c.output,
                    "failsafe": False if c is None else c.failsafe,
                    # set when a pump in this group is being held above the group's speed
                    "pump_floor": (self.config["pump_min"]
                                   if c is not None and c.output is not None
                                   and c.output < self.config["pump_min"]
                                   and any(f in self.pump_ids for f in g["fans"])
                                   else None),
                })
            sensors = [{"id": sid, "label": names.get(sid, s.label), "default_label": s.label,
                        "kind": s.kind, "unit": s.unit, "value": self.readings.get(sid)}
                       for sid, s in self.hw.sensors.items()]
            fans = []
            percents = self._fan_percents()
            for fid, f in self.hw.fans.items():
                if fid in self.identify_until:
                    by = "Identifying"
                elif fid in self.claimed and not self.blocked:
                    by = fan_group.get(fid, "This app")
                else:
                    by = f.owner
                fans.append({"id": fid, "label": names.get(fid, f.label), "default_label": f.label,
                             "rpm": f.rpm(), "percent": percents[fid],
                             "controllable": f.controllable, "controlled_by": by,
                             "pump": fid in self.pump_ids,
                             "builtin_pump": f.is_pump,
                             "error": self.errors.get(fid)})
            # Fans that copy another header's speed signal (e.g. CPU_OPT <- CPU_FAN)
            # show that header's power and controller.
            by_id = {x["id"]: x for x in fans}
            for follower, leader in self.config["links"].items():
                if follower in by_id and leader in by_id:
                    lead = by_id[leader]
                    by_id[follower].update(percent=lead["percent"], follows=leader,
                                           follows_label=lead["label"],
                                           controlled_by=lead["controlled_by"])
            return {"ok": True, "time": time.time(), "dry_run": self.dry_run,
                    "gpu_power": self._power_status(),
                    "conflicts": self.conflicts, "blocked": self.blocked, "sensors": sensors, "fans": fans,
                    "groups": groups}

    # ---------------------------------------------------------- requests
    def handle(self, req: dict) -> dict:
        cmd = req.get("cmd")
        if cmd == "status":
            return self.status()
        if cmd == "history":
            since = float(req.get("since", 0))
            with self.lock:
                return {"ok": True, "samples": [s for s in self.history if s["t"] > since]}
        if cmd == "get_config":
            with self.lock:
                return {"ok": True, "config": self.config,
                        "controllable_fans": sorted(self.controllable_fans),
                        "temp_sensors": sorted(self.temp_sensors)}
        if cmd == "set_config":
            try:
                return {"ok": True, "config": self.set_config(req.get("config"))}
            except cfgmod.ConfigError as e:
                return {"ok": False, "error": str(e)}
        if cmd == "identify":
            fid = req.get("fan")
            if fid not in self.controllable_fans:
                return {"ok": False, "error": f"{fid} can't be controlled by this app"}
            if self.blocked:
                return {"ok": False, "error": "Another fan controller is running: "
                        + ", ".join(self.conflicts)}
            # Default: stop the fan briefly, which is easier to spot than a speed-up.
            # Capped at 10 seconds so a fan is never left stopped for long.
            secs = max(2.0, min(10.0, float(req.get("seconds", 6))))
            # Pumps are never stopped: they run at full speed instead.
            is_pump = fid in self.pump_ids
            pct = 100.0 if (req.get("mode") == "full" or is_pump) else 0.0
            with self.lock:
                self.identify_until[fid] = (time.monotonic() + secs, pct)
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # --------------------------------------------------------------- run
    def run(self) -> None:
        log.info("running%s; %d fans, %d sensors", " (dry run: no hardware writes)" if self.dry_run else "",
                 len(self.hw.fans), len(self.hw.sensors))
        while not self.stop_event.is_set():
            started = time.monotonic()
            try:
                self.cycle()
            except Exception:   # never let one bad cycle kill fan control
                log.exception("control cycle failed")
            self.stop_event.wait(max(0.0, self.config["interval"] - (time.monotonic() - started)))


class _Handler(socketserver.StreamRequestHandler):
    def handle(self):
        for line in self.rfile:
            try:
                resp = self.server.daemon_ref.handle(json.loads(line))
            except Exception as e:
                resp = {"ok": False, "error": str(e)}
            self.wfile.write((json.dumps(resp) + "\n").encode())
            self.wfile.flush()


class _Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def restore_from_file(state_dir: Path) -> int:
    """Hand every fan we ever took back to the BIOS. Used by systemd on stop."""
    path = Path(state_dir) / "saved_modes.json"
    try:
        modes = json.loads(path.read_text())
    except (OSError, ValueError):
        return 0
    hw = Hardware()
    for fid, mode in modes.items():
        fan = hw.fans.get(fid)
        if fan and fan.controllable:
            try:
                fan.hand_back(int(mode))
                log.info("restored %s to mode %s", fid, mode)
            except OSError as e:
                log.error("could not restore %s: %s", fid, e)
    path.unlink(missing_ok=True)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Fan controller background service")
    ap.add_argument("--config", default=str(cfgmod.DEFAULT_CONFIG_PATH))
    ap.add_argument("--socket", default=DEFAULT_SOCKET)
    ap.add_argument("--state-dir", default=DEFAULT_STATE_DIR)
    ap.add_argument("--dry-run", action="store_true", help="never write to hardware")
    ap.add_argument("--restore", action="store_true", help="hand all fans back to BIOS and exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(levelname)s %(message)s")

    if args.restore:
        return restore_from_file(Path(args.state_dir))
    if not args.dry_run and os.geteuid() != 0:
        print("The service needs root to change fan speeds. Use --dry-run to test without root.",
              file=sys.stderr)
        return 1

    daemon = Daemon(Path(args.config), Path(args.state_dir), args.dry_run)

    sock = Path(args.socket)
    sock.parent.mkdir(parents=True, exist_ok=True)
    sock.unlink(missing_ok=True)
    server = _Server(str(sock), _Handler)
    server.daemon_ref = daemon
    if args.dry_run:
        os.chmod(sock, 0o600)
    else:
        os.chown(sock, 0, grp.getgrnam(SOCKET_GROUP).gr_gid)
        os.chmod(sock, 0o660)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(*_):
        daemon.stop_event.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    try:
        daemon.run()
    finally:
        log.info("stopping: handing all fans back")
        daemon.release_all()
        server.shutdown()
        sock.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
