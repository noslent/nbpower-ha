"""Derive billing-cycle figures from the monthly history. No Home Assistant imports."""
from __future__ import annotations

from datetime import timedelta
from typing import Any


def summarize_cycles(cycles: list[dict]) -> dict[str, Any]:
    """Derive current-cycle dates, the last cycle and the same cycle a year earlier.

    The monthly history only holds completed cycles, so the current cycle
    starts the day after the newest one ends.
    """
    if not cycles:
        return {}
    last = cycles[-1]
    out: dict[str, Any] = {
        "cycle_start": last["end"] + timedelta(days=1),
        "last_cycle": last,
        "history_start": cycles[0]["start"],
    }
    if last.get("kwh") and last.get("cost") is not None:
        out["rate"] = round(last["cost"] / last["kwh"], 4)
    # The cycle a year earlier: the one whose start is closest to a year before.
    target = last["start"] - timedelta(days=365)
    earlier = [c for c in cycles[:-1] if abs((c["start"] - target).days) <= 15]
    if earlier:
        out["last_year_cycle"] = min(earlier, key=lambda c: abs((c["start"] - target).days))
    return out
