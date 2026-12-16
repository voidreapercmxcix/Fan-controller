# Fan Controller

One window for every fan in the PC: case and CPU fans on the motherboard, the
NZXT Kraken pump, and the GPU (fan speed shown, power limit adjustable). The
main idea is that any fan can
follow any temperature. For example, the front intake fans can follow the GPU
junction temperature, which the BIOS can't do.

 <img width="2747" height="1991" alt="image" src="https://github.com/user-attachments/assets/8a0b60c3-bdd6-49d1-b333-9350005c232e" />


## How it's built

There are two parts:

- **The service** (`fancontrol/daemon.py`) runs in the background as root and
  sets the fan speeds. It keeps running when the window is closed.
- **The window** (`fancontrol/gui.py`) shows temperatures and fans, and is where
  you set up fan groups. It never touches hardware itself; it asks the service.

## Fan groups

<img width="2741" height="1972" alt="image" src="https://github.com/user-attachments/assets/433924ed-ed6c-4ea1-99ee-2d9cdf850796" />

<img width="1008" height="449" alt="image" src="https://github.com/user-attachments/assets/8000b82d-d052-4c11-ab0b-79a3046379d9" />

<img width="994" height="412" alt="image" src="https://github.com/user-attachments/assets/7aa764da-8482-417d-9a72-114ee3e14251" />


A group is a set of fans that share one setting and follow the hottest of one
or more temperatures. Each group uses one of two modes:

- **Two speeds**: a normal speed and a boost speed. The group boosts when the
  temperature stays at or above the boost point for a few seconds, and goes
  back once it stays below the return point. The gap between the two points
  and the waiting times stop the fans flicking between speeds.
- **Curve**: drag points on a graph of temperature against fan speed.

## Safety

<img width="2775" height="1976" alt="image" src="https://github.com/user-attachments/assets/c4b8db24-12a0-465d-89d3-530db931ede9" />



- Only fans in a group that is switched on are controlled. Everything else
  stays on the BIOS settings.
- Before taking a fan over, the service saves its BIOS mode. When the service
  stops, crashes or is uninstalled, every fan is handed back to the BIOS.
- If another fan controller such as CoolerControl is running, the service only
  watches and controls nothing, so the two never fight.
- If a group's temperature reading is lost for 10 seconds, its fans go to 100%.
- Every setting is checked before it's used. A bad value is refused with a
  message saying what's wrong.

## Supported hardware

Linux only. Devices are found through the kernel's hwmon interface, so a part
works only if its kernel driver is loaded:

- **Motherboard fan headers**: Nuvoton `nct6xxx` Super I/O chips (for example
  nct6799).
- **CPU temperature**: AMD, through `k10temp`.
- **AIO pump**: NZXT Kraken X53/X63/X73, Z53/Z63/Z73, Kraken 2023 and 2023
  Elite, through `nzxt-kraken3`.
- **GPU**: AMD cards through `amdgpu`: temperatures, power draw, fan speed
  (read-only) and the power limit.
- **Other temperatures**: NVMe drives, and ASUS boards through `asusec`.

Built and tested on one PC (Fedora 44, AMD CPU and GPU). Other boards and
coolers are untested; use test mode first.

## Requirements

- Python 3.10 or newer and systemd.
- The service uses only the Python standard library.
- The window needs PySide6, pyqtgraph and numpy, installed where the system
  `python3` can see them:

      sudo dnf install python3-pyside6        # Fedora; or: pip install --user PySide6
      pip install --user pyqtgraph numpy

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
  running.
- Any fan marked as a pump never goes below the pump minimum (60% by default).
- The GPU fan is shown but not controlled. On recent AMD cards the fan is run
  by the card's own firmware.
- A read-only fan that just copies a motherboard header (for example CPU_OPT
  copying CPU_FAN) can be linked to that header, so it follows it.
- The GPU power limit can be lowered or raised within the range the card
  allows. It is left alone unless you set it.

## Files

| Path | What it is |
|---|---|
| `/etc/fan-controller/config.json` | Your settings |
| `/var/lib/fan-controller/history.csv` | Temperature and fan log |
| `/run/fan-controller/control.sock` | How the window talks to the service |

## Tests

    python3 -m unittest discover -s tests -t .

    ## 
    
  ## 

Made with Claude AI Fable5.2
    
## License

Fan Controller is source-available under the
[PolyForm Shield License 1.0.0](LICENSE.md). You can use it, change it and share
it for any purpose except building something that competes with it. It is not
open source in the OSI sense.

Required Notice: Copyright (c) 2026 James (https://github.com/voidreapercmxcix)
