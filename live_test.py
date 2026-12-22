#!/usr/bin/env python3
"""Test mod en rigtig DL24P. Aflæser kun: tænder ikke loaden og ændrer ingen indstillinger.

    python live_test.py [ADRESSE]
"""

import asyncio
import sys

import dl24_cli as cli


async def main() -> int:
    if len(sys.argv) > 1:
        address = sys.argv[1]
    else:
        print("Scanner i 10 sekunder ...")
        devices = await cli.scan(10)
        named = [d for d in devices if "DL24" in d[1].upper() or "ATORCH" in d[1].upper()]
        candidates = named or devices
        if len(candidates) != 1:
            print("Kan ikke vælge enhed selv. Kør: python live_test.py ADRESSE")
            return 1
        address = candidates[0][0]
    print("\n--- Målinger i 8 sekunder ---")
    await cli.monitor(address, seconds=8)
    print("\n--- PX100, kun aflæsning ---")
    await cli.px100_test(address, write=False)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:
        sys.exit(f"Fejl: {type(exc).__name__}: {exc}")
