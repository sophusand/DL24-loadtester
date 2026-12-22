#!/usr/bin/env python3
"""Command line for the DL24P. See `python dl24_cli.py --help`."""

import argparse
import asyncio
import sys
from time import monotonic

from dl24p_control import PX100, CsvLog, DL24Client, DL24Error, MpptConfig, NoReply, run_mppt


async def scan(timeout: float) -> list[tuple[str, str]]:
    devices = await DL24Client.scan(timeout)
    if not devices:
        print("No DL24 BLE devices found")
    for i, (address, name) in enumerate(devices, 1):
        print(f"  {i}. {address}  {name}")
    return devices


async def monitor(address: str, seconds: float = 0, csv_path: str | None = None):
    """Show every new report (about 1 per second). Does not touch the load."""
    async with DL24Client(address) as client:
        log = CsvLog(csv_path) if csv_path else None
        print(f"Connected to {address}" + (f", logging to {log.path}" if log else ""))
        start, seq = monotonic(), 0
        try:
            while not seconds or monotonic() - start < seconds:
                r = await client.next_reading(seq)
                seq, t = r.seq, monotonic() - start
                print(f"t={t:7.1f}s  {r.voltage:6.1f} V  {r.current:6.3f} A  {r.power:7.2f} W  {r.temperature} C")
                if log:
                    log.write(t, r.voltage, r.current, r.power, r.temperature)
        finally:
            if log:
                log.close()


async def output(address: str, on: bool):
    async with DL24Client(address) as client:
        await client.set_output(on)
    print("The load is on" if on else "The load is off")


async def set_current(address: str, amps: float):
    async with DL24Client(address) as client:
        await client.set_current(amps)
    print(f"Current set to {amps:.2f} A")


async def mppt(address: str, cfg: MpptConfig, csv_path: str | None = None, buttons: bool = False):
    best = None
    async with DL24Client(address) as client:
        log = CsvLog(csv_path) if csv_path else None

        def show(s):
            nonlocal best
            if best is None or s.power > best.power:
                best = s
            target = "" if s.setpoint is None else f"  target {s.setpoint:.2f} A"
            print(f"t={s.t:7.1f}s  {s.voltage:7.3f} V  {s.current:6.3f} A  {s.power:7.2f} W  {s.temperature} C{target}")
            if log:
                log.write(s.t, s.voltage, s.current, s.power, s.temperature, s.setpoint)

        print("MPPT is running. Ctrl+C stops it and switches the load off.")
        try:
            await run_mppt(client, cfg, show, buttons)
        finally:
            if log:
                log.close()
            if best:
                print(f"Best point: {best.power:.2f} W at {best.voltage:.2f} V / {best.current:.3f} A")
    print("The load is off")


async def px100_test(address: str, write: bool):
    """Check whether PX100 works over BLE. Read-only without --write."""
    names = [
        ("Output (0/1)", PX100.GET_OUTPUT, 1), ("Voltage V", PX100.GET_MV, 1000),
        ("Current A", PX100.GET_MA, 1000), ("Temperature C", PX100.GET_TEMP, 1),
        ("Set current A", PX100.GET_SET_CURRENT, 100), ("Cutoff V", PX100.GET_SET_CUTOFF, 100),
    ]
    async with DL24Client(address) as client:
        values = {}
        for name, cmd, div in names:
            try:
                values[cmd] = await client.query(cmd)
                print(f"  OK    {name}: {values[cmd] / div:g}")
            except NoReply:
                print(f"  FAIL  {name}: no reply")
        r = await client.next_reading()
        print(f"  The report says: {r.voltage:.1f} V  {r.current:.3f} A  {r.temperature} C")
        needed = (PX100.GET_OUTPUT, PX100.GET_MV, PX100.GET_MA, PX100.GET_SET_CURRENT)
        if any(cmd not in values for cmd in needed):
            print("PX100 does not (fully) work over BLE. Use MPPT with --buttons.")
            return
        if write:
            if values[PX100.GET_OUTPUT]:
                raise DL24Error("Switch the load off before running --write")
            old = values[PX100.GET_SET_CURRENT] / 100
            try:
                await client.set_current(0.12)
                print("  OK    Can set the current (0.12 A)")
            finally:
                await client.set_current(old)
            print(f"  OK    Current restored to {old:.2f} A")
        print("PX100 answers over BLE." + ("" if write else " Run again with --write to test control."))


def add_mppt_args(p: argparse.ArgumentParser):
    d = MpptConfig()
    p.add_argument("--seconds", type=float, default=60, help="0 = until Ctrl+C")
    p.add_argument("--step", type=float, default=d.step_a, help="step in A")
    p.add_argument("--start", type=float, default=d.start_a, help="starting current in A")
    p.add_argument("--max-current", type=float, default=d.max_current)
    p.add_argument("--max-power", type=float, default=d.max_power)
    p.add_argument("--max-temp", type=float, default=d.max_temp)
    p.add_argument("--min-voltage", type=float, default=None, help="default: 30%% of the open-circuit voltage")
    p.add_argument("--deadband-w", type=float, default=d.deadband_w)
    p.add_argument("--settle", type=float, default=d.settle_s, help="wait after each step in s")
    p.add_argument("--csv")
    p.add_argument("--buttons", action="store_true", help="control with plus/minus if PX100 does not work")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DL24P over Bluetooth")
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("scan", help="find devices").add_argument("--timeout", type=float, default=8)

    def device(name, help_text, aliases=()):
        p = sub.add_parser(name, help=help_text, aliases=aliases)
        p.add_argument("--address", required=True)
        p.set_defaults(mode=name)
        return p

    p = device("monitor", "show readings")
    p.add_argument("--seconds", type=float, default=0, help="0 = until Ctrl+C")
    p.add_argument("--csv")
    device("on", "switch the load on", ["quick-on"])
    device("off", "switch the load off", ["quick-off"])
    device("set-current", "set the current").add_argument("amps", type=float)
    add_mppt_args(device("mppt", "find maximum power"))
    device("px100-test", "test direct control").add_argument("--write", action="store_true")
    return parser


def config_from(args) -> MpptConfig:
    return MpptConfig(
        step_a=args.step, start_a=args.start, max_current=args.max_current, max_power=args.max_power,
        max_temp=args.max_temp, min_voltage=args.min_voltage, deadband_w=args.deadband_w,
        settle_s=args.settle, seconds=args.seconds,
    )


async def dispatch(args):
    if args.mode == "scan":
        await scan(args.timeout)
    elif args.mode == "monitor":
        await monitor(args.address, args.seconds, args.csv)
    elif args.mode in ("on", "off"):
        await output(args.address, args.mode == "on")
    elif args.mode == "set-current":
        await set_current(args.address, args.amps)
    elif args.mode == "mppt":
        await mppt(args.address, config_from(args), args.csv, args.buttons)
    elif args.mode == "px100-test":
        await px100_test(args.address, args.write)


def main() -> int:
    args = build_parser().parse_args()
    try:
        asyncio.run(dispatch(args))
    except KeyboardInterrupt:
        print("\nStopped")
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
