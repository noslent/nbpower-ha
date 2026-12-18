#!/usr/bin/env python3
"""Try the integration's NB Power client outside Home Assistant.

Uses custom_components/nbpower/api.py itself (with Home Assistant stubbed
out), so what works here works in the integration.

    python3 -m venv venv && . venv/bin/activate
    pip install aiohttp beautifulsoup4
    python3 scripts/client_nbpower.py              # prompts for username/password
    NBPOWER_USERNAME=... python3 scripts/client_nbpower.py --days 3

The password is read from NBPOWER_PASSWORD or prompted for; it is never
printed. The output includes your account's usage, so don't paste it
publicly.
"""
import argparse
import asyncio
import os
import sys
from datetime import date, timedelta
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
import conftest  # noqa: E402,F401  (loads nbpower.* with Home Assistant stubbed)

import aiohttp  # noqa: E402
from nbpower.api import NBPowerClient  # noqa: E402
from nbpower.cycles import summarize_cycles  # noqa: E402


async def main(days: int) -> None:
    username = os.environ.get("NBPOWER_USERNAME") or input("NB Power username: ")
    password = os.environ.get("NBPOWER_PASSWORD") or getpass("NB Power password: ")

    async with aiohttp.ClientSession() as session:
        client = NBPowerClient(session)
        await client.ensure_bootstrap(username, password)
        print(f"Logged in. Rate plan: {client.rate_plan}")

        summary = await client.fetch_summary()
        cycles = summary.pop("cycles")
        derived = summarize_cycles(cycles)
        print(f"\nCurrent cycle (since {derived.get('cycle_start')}): "
              f"{summary.get('so_far_kwh')} kWh, ${summary.get('so_far_dollars')}")
        print(f"Projected: {summary.get('projected_kwh')} kWh, ${summary.get('projected_dollars')}")
        print(f"Rate (last cycle): ${derived.get('rate')}/kWh")

        print("\nCompleted cycles:")
        for c in cycles:
            print(f"  {c['start']} – {c['end']}  {c['kwh']:7.0f} kWh  ${c['cost']:8.2f}")

        daily = await client.fetch_daily()
        if daily:
            d = daily[-1]
            print(f"\nLatest day {d['date']}: {d['kwh']} kWh, ${d['cost']} ({d['status']}), "
                  f"avg {d['avg_temperature_f']}°F")

        end = date.today() - timedelta(days=1)
        start = end - timedelta(days=days - 1)
        hours = await client.fetch_hourly(start, end)
        print(f"\nHourly {start} – {end}: {len(hours)} hours")
        for h in hours:
            print(f"  {h['date']} {h['hour']:02d}:00  {h['kwh']:6.3f} kWh  ${h['cost'] or 0:5.2f}  "
                  f"{h['temperature_f']}°F  {h['status']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=1, help="days of hourly data to show (default 1)")
    asyncio.run(main(parser.parse_args().days))
