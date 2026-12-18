"""Turn NB Power hourly rows into cumulative hourly statistics.

Pure functions with no Home Assistant imports, so they can be unit tested.

Time zone: the portal labels every day with exactly 24 hours, 00:00 to 23:00,
including the days clocks change (no missing 02:00 in March, no repeated
01:00 in November). The labels are therefore read as Atlantic Standard Time
(UTC-4) all year, which gives every hour a unique, gap-free timestamp.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Iterable, Optional

NB_STANDARD_TIME = timezone(timedelta(hours=-4))

# Hours the portal marks "Validated" are final. Anything else may still be
# revised, so it is held back until validated or old enough to be stable.
FINAL_STATUSES = {"validated"}
STALE_DAYS = 7


@dataclass(frozen=True)
class HourPoint:
    """One importable hour."""

    start: datetime  # UTC, on the hour
    kwh: float
    cost: float
    temperature_f: Optional[float]  # None when the portal gave no reading


def hour_start_utc(day: date, hour: int) -> datetime:
    """Start of the portal hour ``hour`` on ``day``, as UTC."""
    local = datetime(day.year, day.month, day.day, hour, tzinfo=NB_STANDARD_TIME)
    return local.astimezone(timezone.utc)


def portal_day(moment: datetime) -> date:
    """The portal day (in NB standard time) that ``moment`` falls in."""
    return moment.astimezone(NB_STANDARD_TIME).date()


def _days(start: date, end: date) -> Iterable[date]:
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def build_hour_points(
    rows: list[dict],
    *,
    start_day: date,
    end_day: date,
    today: date,
    after: Optional[datetime],
    daily_totals: Optional[dict[date, tuple[float, Optional[float]]]] = None,
) -> tuple[list[HourPoint], bool]:
    """Return the importable hours from ``start_day`` to ``end_day``, in order.

    ``rows`` are dicts with ``date``, ``hour``, ``kwh``, ``cost``, ``status``
    and ``temperature_f``, as the API client's ``extract_hourly`` returns.
    Hours at or before ``after`` (the last imported hour) are skipped.

    An hour is importable when the portal marks it final, or when its day is
    more than STALE_DAYS old, so a gap in the portal's data cannot stall the
    import forever. The portal sometimes has no hourly data for days its
    daily data does cover. For a missing hour on such a day, ``daily_totals``
    ({date: (kwh, cost)}) supplies the day's remainder (daily total minus the
    hours that are present), spread evenly over the missing hours. Without a
    daily total a missing hour counts as zero. Import stops at the
    first hour that is not importable yet, so no hour is ever skipped and
    imported later out of order.

    The second value is True when every hour up to ``end_day`` was importable.
    """
    by_hour = {(r["date"], r["hour"]): r for r in rows}
    points: list[HourPoint] = []
    stale_before = today - timedelta(days=STALE_DAYS)
    fill = _gap_fill(by_hour, daily_totals or {})

    for day in _days(start_day, end_day):
        stale = day < stale_before
        for hour in range(24):
            start = hour_start_utc(day, hour)
            if after is not None and start <= after:
                continue
            row = by_hour.get((day, hour))
            final = row is not None and (
                str(row.get("status") or "").strip().lower() in FINAL_STATUSES
            )
            if not (final or stale):
                return points, False
            if row is None:
                kwh, cost = fill.get(day, (0.0, 0.0))
                points.append(HourPoint(start, kwh, cost, None))
                continue
            points.append(
                HourPoint(
                    start,
                    float(row.get("kwh") or 0.0),
                    float(row.get("cost") or 0.0),
                    row.get("temperature_f"),
                )
            )
    return points, True


def _gap_fill(
    by_hour: dict, daily_totals: dict[date, tuple[float, Optional[float]]]
) -> dict[date, tuple[float, float]]:
    """Per-hour (kwh, cost) for the missing hours of days with a daily total."""
    fill: dict[date, tuple[float, float]] = {}
    for day, (day_kwh, day_cost) in daily_totals.items():
        present = [by_hour[(day, h)] for h in range(24) if (day, h) in by_hour]
        missing = 24 - len(present)
        if not missing:
            continue
        kwh_left = max(0.0, float(day_kwh or 0.0) - sum(float(r.get("kwh") or 0.0) for r in present))
        cost_left = max(0.0, float(day_cost or 0.0) - sum(float(r.get("cost") or 0.0) for r in present))
        fill[day] = (kwh_left / missing, cost_left / missing)
    return fill


def cumulative(
    points: list[HourPoint], field: str, *, after: Optional[datetime], base_sum: float
) -> list[dict]:
    """Statistic rows (start, state, sum) for ``field``, newer than ``after``."""
    out: list[dict] = []
    running = base_sum
    for point in points:
        if after is not None and point.start <= after:
            continue
        value = getattr(point, field)
        running += value
        out.append({"start": point.start, "state": value, "sum": running})
    return out


def temperature_rows(points: list[HourPoint]) -> list[dict]:
    """Mean/min/max statistic rows for the hours that have a temperature."""
    return [
        {
            "start": p.start,
            "mean": p.temperature_f,
            "min": p.temperature_f,
            "max": p.temperature_f,
        }
        for p in points
        if p.temperature_f is not None
    ]
