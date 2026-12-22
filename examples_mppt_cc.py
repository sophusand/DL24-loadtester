#!/usr/bin/env python3
"""Eksempel: brug biblioteket fra dit eget program.

    python examples_mppt_cc.py ADRESSE
"""

import asyncio
import sys

from dl24p_control import DL24Client, MpptConfig, run_mppt


async def main(address: str):
    cfg = MpptConfig(step_a=0.05, max_current=3.0, max_power=50.0, seconds=60)
    async with DL24Client(address) as load:
        await run_mppt(load, cfg, lambda s: print(f"{s.voltage:.2f} V  {s.current:.3f} A  {s.power:.2f} W"))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1]))
