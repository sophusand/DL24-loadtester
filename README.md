# DL24P Control Kit v2

Control and read an Atorch DL24P over Bluetooth from Python, with a desktop app, terminal menu, command line and MPPT.

![The DL24P app during an MPPT test](docs/app.png)

## Getting started (macOS)

```bash
git clone -b v2 https://github.com/sophusand/DL24-loadtester
cd DL24-loadtester
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python dl24_gui.py
```

Or double-click `DL24P.command`, which installs what it needs and starts the app.

Requires Python 3.10 or newer. On macOS the address is a long UUID, not `AA:BB:...`.
The first time, macOS asks for permission to use Bluetooth.

## The app

```bash
python dl24_gui.py            # in its own window
python dl24_gui.py --browser  # in the web browser
python dl24_gui.py --demo     # with a simulated DL24P, no hardware needed
```

- Live voltage, current and power graphs. Hover to read exact values.
- Power curve with the maximum power point marked, and a table of readings.
- Peak power, energy (Wh), charge (mAh) and temperature.
- Save a test to CSV while it runs, or export the readings on screen to Downloads.
- **Turn load off** is always visible at the top.

Closing the window stops MPPT and turns the load off. If you turned the load on manually, it stays on
when you close the app or disconnect.

## Test your DL24P first

v2 prefers PX100 commands, which set the current directly. Control has only been tested against a
simulator, so check that your device answers them over Bluetooth:

```bash
python dl24_cli.py scan
python dl24_cli.py px100-test --address ADDRESS          # read-only
python dl24_cli.py px100-test --address ADDRESS --write  # also sets the current briefly (load off)
```

If that does not work, use MPPT with `--buttons` (in the app: Tuning, "Control with plus/minus
buttons"). It then controls with plus and minus, and the step is the digit the cursor is on.

## Programs

| File | Use |
|---|---|
| `dl24_gui.py` | Desktop app |
| `dl24_easy.py` | Terminal menu |
| `dl24_cli.py` | Commands: `scan`, `monitor`, `on`, `off`, `set-current`, `mppt`, `px100-test` |
| `live_test.py` | Read-only check against a real DL24P |
| `examples_mppt_cc.py` | Example of using the library |

```bash
python dl24_cli.py monitor --address ADDRESS --csv test.csv
python dl24_cli.py off --address ADDRESS
python dl24_cli.py mppt --address ADDRESS --max-current 3 --max-power 50 --seconds 120
```

## MPPT

Set the DL24P to **CC mode** on the device itself first. The program cannot read which mode it is in.

1. The load is switched off and the open-circuit voltage is measured.
2. The current starts at 0.10 A and changes by one step after each reading.
3. If power drops by more than the deadband, the direction reverses.
4. If voltage drops below 30% of open circuit, the current is reduced quickly.

The load is switched off on stop, Ctrl+C, errors and over-temperature. The default limits are 5 A,
140 W and 75 °C. Set them to suit your source.

**Keep an eye on the load while it runs.** If the Bluetooth connection is lost or the computer
crashes, the program cannot switch it off. Also set a cutoff voltage on the device itself.

A 3-phase generator needs a rectifier in front, as the DL24P can only load DC.

## New in v2

- New desktop app in its own window, with a demo mode. Everything is in English.
- MPPT starts by itself and does not get stuck inside the deadband.
- `on` and `off` really switch on and off instead of toggling, and the result is verified.
- MPPT always switches the load off and has limits for current, power, temperature and voltage.
- Readings with a bad checksum and old readings are not used.
- The app has a single connection, so two jobs cannot run at once, and it works without internet.
- Ctrl+C returns to the menu.
- CSV files are not overwritten. The columns have changed: `time` and `setpoint_a` are new, `crc_ok` is gone.
- `quick-on` and `quick-off` still work, but are now true on and off.

## Tests

```bash
pip install pytest
pytest
```

The tests run against a simulated DL24P, so they need no hardware.

The protocol is documented by [improwis.com](https://www.improwis.com/projects/sw_dl24/) and
[esphome-atorch-dl24](https://github.com/syssi/esphome-atorch-dl24).
