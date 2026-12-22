#!/usr/bin/env python3
"""Test against a real DL24P. Read-only: does not switch the load on or change any settings.

    python live_test.py [ADDRESS]
"""

import asyncio
import sys

import dl24_cli as cli


async def main() -> int:
    if len(sys.argv) > 1:
        address = sys.argv[1]
    else:
        print("Scanning for 10 seconds ...")
        devices = await cli.scan(10)
        named = [d for d in devices if "DL24" in d[1].upper() or "ATORCH" in d[1].upper()]
        candidates = named or devices
        if len(candidates) != 1:
            print("Cannot choose a device automatically. Run: python live_test.py ADDRESS")
            return 1
        address = candidates[0][0]
    print("\n--- Readings for 8 seconds ---")
    await cli.monitor(address, seconds=8)
    print("\n--- PX100, read-only ---")
    await cli.px100_test(address, write=False)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:
        sys.exit(f"Error: {type(exc).__name__}: {exc}")
