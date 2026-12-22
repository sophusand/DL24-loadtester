#!/usr/bin/env python3
"""Kommandolinje til DL24P. Se `python dl24_cli.py --help`."""

import argparse
import asyncio
import sys
from time import monotonic

from dl24p_control import PX100, CsvLog, DL24Client, DL24Error, MpptConfig, NoReply, run_mppt


async def scan(timeout: float) -> list[tuple[str, str]]:
    devices = await DL24Client.scan(timeout)
    if not devices:
        print("Ingen DL24 BLE-enheder fundet")
    for i, (address, name) in enumerate(devices, 1):
        print(f"  {i}. {address}  {name}")
    return devices


async def monitor(address: str, seconds: float = 0, csv_path: str | None = None):
    """Vis hver ny rapport (ca. 1 pr. sekund). Rører ikke ved loaden."""
    async with DL24Client(address) as client:
        log = CsvLog(csv_path) if csv_path else None
        print(f"Forbundet til {address}" + (f", logger til {log.path}" if log else ""))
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
    print("Loaden er tændt" if on else "Loaden er slukket")


async def set_current(address: str, amps: float):
    async with DL24Client(address) as client:
        await client.set_current(amps)
    print(f"Strøm sat til {amps:.2f} A")


async def mppt(address: str, cfg: MpptConfig, csv_path: str | None = None, buttons: bool = False):
    best = None
    async with DL24Client(address) as client:
        log = CsvLog(csv_path) if csv_path else None

        def show(s):
            nonlocal best
            if best is None or s.power > best.power:
                best = s
            target = "" if s.setpoint is None else f"  mål {s.setpoint:.2f} A"
            print(f"t={s.t:7.1f}s  {s.voltage:7.3f} V  {s.current:6.3f} A  {s.power:7.2f} W  {s.temperature} C{target}")
            if log:
                log.write(s.t, s.voltage, s.current, s.power, s.temperature, s.setpoint)

        print("MPPT kører. Ctrl+C stopper og slukker loaden.")
        try:
            await run_mppt(client, cfg, show, buttons)
        finally:
            if log:
                log.close()
            if best:
                print(f"Bedste punkt: {best.power:.2f} W ved {best.voltage:.2f} V / {best.current:.3f} A")
    print("Loaden er slukket")


async def px100_test(address: str, write: bool):
    """Undersøg om PX100 virker over BLE. Uden --write aflæses der kun."""
    names = [
        ("Output (0/1)", PX100.GET_OUTPUT, 1), ("Spænding V", PX100.GET_MV, 1000),
        ("Strøm A", PX100.GET_MA, 1000), ("Temperatur C", PX100.GET_TEMP, 1),
        ("Indstillet strøm A", PX100.GET_SET_CURRENT, 100), ("Cutoff V", PX100.GET_SET_CUTOFF, 100),
    ]
    async with DL24Client(address) as client:
        values = {}
        for name, cmd, div in names:
            try:
                values[cmd] = await client.query(cmd)
                print(f"  OK    {name}: {values[cmd] / div:g}")
            except NoReply:
                print(f"  FEJL  {name}: intet svar")
        r = await client.next_reading()
        print(f"  Rapporten siger: {r.voltage:.1f} V  {r.current:.3f} A  {r.temperature} C")
        needed = (PX100.GET_OUTPUT, PX100.GET_MV, PX100.GET_MA, PX100.GET_SET_CURRENT)
        if any(cmd not in values for cmd in needed):
            print("PX100 virker ikke (helt) over BLE. Brug MPPT med --buttons.")
            return
        if write:
            if values[PX100.GET_OUTPUT]:
                raise DL24Error("Sluk loaden, før du kører --write")
            old = values[PX100.GET_SET_CURRENT] / 100
            try:
                await client.set_current(0.12)
                print("  OK    Kan sætte strømmen (0,12 A)")
            finally:
                await client.set_current(old)
            print(f"  OK    Strømmen sat tilbage til {old:.2f} A")
        print("PX100 svarer over BLE." + ("" if write else " Kør igen med --write for at teste styring."))


def add_mppt_args(p: argparse.ArgumentParser):
    d = MpptConfig()
    p.add_argument("--seconds", type=float, default=60, help="0 = indtil Ctrl+C")
    p.add_argument("--step", type=float, default=d.step_a, help="skridt i A")
    p.add_argument("--start", type=float, default=d.start_a, help="start-strøm i A")
    p.add_argument("--max-current", type=float, default=d.max_current)
    p.add_argument("--max-power", type=float, default=d.max_power)
    p.add_argument("--max-temp", type=float, default=d.max_temp)
    p.add_argument("--min-voltage", type=float, default=None, help="standard: 30%% af tomgangsspændingen")
    p.add_argument("--deadband-w", type=float, default=d.deadband_w)
    p.add_argument("--settle", type=float, default=d.settle_s, help="ventetid efter hvert skridt i s")
    p.add_argument("--csv")
    p.add_argument("--buttons", action="store_true", help="styr med plus/minus, hvis PX100 ikke virker")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="DL24P over Bluetooth")
    sub = parser.add_subparsers(dest="mode", required=True)
    sub.add_parser("scan", help="find enheder").add_argument("--timeout", type=float, default=8)

    def device(name, help_text, aliases=()):
        p = sub.add_parser(name, help=help_text, aliases=aliases)
        p.add_argument("--address", required=True)
        p.set_defaults(mode=name)
        return p

    p = device("monitor", "vis målinger")
    p.add_argument("--seconds", type=float, default=0, help="0 = indtil Ctrl+C")
    p.add_argument("--csv")
    device("on", "tænd loaden", ["quick-on"])
    device("off", "sluk loaden", ["quick-off"])
    device("set-current", "sæt strømmen").add_argument("amps", type=float)
    add_mppt_args(device("mppt", "find maksimal effekt"))
    device("px100-test", "test direkte styring").add_argument("--write", action="store_true")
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
        print("\nStoppet")
    except Exception as exc:
        print(f"Fejl: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
