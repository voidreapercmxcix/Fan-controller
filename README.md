# Fan Controller

One window for every fan in the PC: case and CPU fans on the motherboard, the
NZXT Kraken pump, and (later) the GPU fan. The main idea is that any fan can
follow any temperature. For example, the front intake fans can follow the GPU
junction temperature, which the BIOS can't do.

## How it's built

There are two parts:

- **The service** (`fancontrol/daemon.py`) runs in the background as root and
  sets the fan speeds. It keeps running when the window is closed.
- **The window** (`fancontrol/gui.py`) shows temperatures and fans, and is where
  you set up fan groups. It never touches hardware itself; it asks the service.

## Fan groups

A group is a set of fans that share one setting and follow the hottest of one
or more temperatures. Each group uses one of two modes:

- **Two speeds**: a normal speed and a boost speed. The group boosts when the
  temperature stays at or above the boost point for a few seconds, and goes
  back once it stays below the return point. The gap between the two points
  and the waiting times stop the fans flicking between speeds.
- **Curve**: drag points on a graph of temperature against fan speed.

## Safety

- Only fans in a group that is switched on are controlled. Everything else
  stays on the BIOS settings.
- Before taking a fan over, the service saves its BIOS mode. When the service
  stops, crashes or is uninstalled, every fan is handed back to the BIOS.
- If another fan controller such as CoolerControl is running, the service only
  watches and controls nothing, so the two never fight.
- If a group's temperature reading is lost for 10 seconds, its fans go to 100%.
- Every setting is checked before it's used. A bad value is refused with a
  message saying what's wrong.

## Try it without installing

This runs everything in test mode. No sudo, and no fan speed is ever changed:

    ./test-mode.sh

## Install

    sudo ./install.sh
    sudo systemctl disable --now coolercontrold     # only one fan controller at a time
    sudo systemctl enable --now fan-controller

Then open Fan Controller from the app menu. Remove it with `sudo ./uninstall.sh`.

## Current limits

- The Kraken pump and coolant temperature show "n/a" while CoolerControl is
  running. Pump control is planned next.
- GPU fan control needs AMD overdrive enabled with a kernel boot option. Until
  then the GPU fan is shown but stays under the card's own control.

## Files

| Path | What it is |
|---|---|
| `/etc/fan-controller/config.json` | Your settings |
| `/var/lib/fan-controller/history.csv` | Temperature and fan log |
| `/run/fan-controller/control.sock` | How the window talks to the service |

## Tests

    python3 -m unittest discover -s tests -t .
