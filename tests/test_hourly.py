from datetime import date, datetime, timedelta, timezone

from nbpower.hourly import (
    build_hour_points,
    cumulative,
    hour_start_utc,
    portal_day,
    temperature_rows,
)

UTC = timezone.utc


def rows_for(day, hours=range(24), status="Validated", kwh=1.0):
    return [
        {"date": day, "hour": h, "kwh": kwh, "cost": kwh * 0.16, "status": status,
         "temperature_f": 30.0 + h}
        for h in hours
    ]


def test_hours_are_standard_time_all_year():
    # 00:00 AST = 04:00 UTC, in winter and summer alike.
    assert hour_start_utc(date(2026, 12, 9), 0) == datetime(2026, 12, 9, 4, tzinfo=UTC)
    assert hour_start_utc(date(2026, 7, 1), 0) == datetime(2026, 7, 1, 4, tzinfo=UTC)
    assert hour_start_utc(date(2026, 12, 9), 23) == datetime(2026, 12, 10, 3, tzinfo=UTC)


def test_dst_days_have_24_unique_consecutive_hours():
    for day in (date(2026, 3, 8), date(2026, 11, 1)):
        starts = [hour_start_utc(day, h) for h in range(24)]
        assert len(set(starts)) == 24
        assert all(b - a == timedelta(hours=1) for a, b in zip(starts, starts[1:]))
        assert hour_start_utc(day + timedelta(days=1), 0) - starts[-1] == timedelta(hours=1)


def test_portal_day_round_trips():
    for h in (0, 12, 23):
        assert portal_day(hour_start_utc(date(2026, 12, 9), h)) == date(2026, 12, 9)


def test_validated_days_import_fully():
    d1, d2 = date(2026, 12, 15), date(2026, 12, 16)
    points, complete = build_hour_points(
        rows_for(d1) + rows_for(d2), start_day=d1, end_day=d2, today=date(2026, 12, 17), after=None
    )
    assert complete and len(points) == 48
    assert points[0].start == hour_start_utc(d1, 0)
    assert points[-1].start == hour_start_utc(d2, 23)


def test_stops_at_first_unvalidated_recent_hour():
    d = date(2026, 12, 16)
    rows = rows_for(d, range(10)) + rows_for(d, range(10, 24), status="Estimated")
    points, complete = build_hour_points(rows, start_day=d, end_day=d, today=date(2026, 12, 17), after=None)
    assert not complete and len(points) == 10


def test_stops_at_missing_recent_hour_without_skipping_it():
    d = date(2026, 12, 16)
    rows = [r for r in rows_for(d) if r["hour"] != 5]
    points, complete = build_hour_points(rows, start_day=d, end_day=d, today=date(2026, 12, 17), after=None)
    assert not complete and [p.start for p in points] == [hour_start_utc(d, h) for h in range(5)]


def test_old_gaps_fill_with_zero():
    # A whole missing day and three missing hours, both older than a week.
    d1, d2, d3 = date(2026, 9, 16), date(2026, 9, 17), date(2026, 9, 18)
    rows = rows_for(d1) + [r for r in rows_for(d3) if r["hour"] not in (1, 2, 3)]
    points, complete = build_hour_points(rows, start_day=d1, end_day=d3, today=date(2026, 12, 17), after=None)
    assert complete and len(points) == 72
    assert sum(p.kwh for p in points) == 24 + 21
    assert points[24].kwh == 0.0 and points[24].temperature_f is None


def test_after_skips_imported_hours():
    d = date(2026, 12, 16)
    after = hour_start_utc(d, 9)
    points, complete = build_hour_points(rows_for(d), start_day=d, end_day=d, today=date(2026, 12, 17), after=after)
    assert complete and points[0].start == hour_start_utc(d, 10) and len(points) == 14


def test_cumulative_continues_from_base_sum():
    d = date(2026, 12, 16)
    points, _ = build_hour_points(rows_for(d, kwh=2.0), start_day=d, end_day=d, today=date(2026, 12, 17), after=None)
    stats = cumulative(points, "kwh", after=hour_start_utc(d, 21), base_sum=100.0)
    assert [s["sum"] for s in stats] == [102.0, 104.0]
    assert stats[0]["state"] == 2.0


def test_temperature_rows_skip_hours_without_reading():
    d = date(2026, 9, 17)
    points, _ = build_hour_points([], start_day=d, end_day=d, today=date(2026, 12, 17), after=None)
    assert temperature_rows(points) == []
    points, _ = build_hour_points(rows_for(d), start_day=d, end_day=d, today=date(2026, 12, 17), after=None)
    temps = temperature_rows(points)
    assert len(temps) == 24 and temps[3]["mean"] == temps[3]["min"] == temps[3]["max"] == 33.0


def test_missing_day_filled_from_daily_total():
    d = date(2026, 11, 18)
    points, complete = build_hour_points(
        [], start_day=d, end_day=d, today=date(2026, 12, 17), after=None,
        daily_totals={d: (59.0, 9.35)},
    )
    assert complete and len(points) == 24
    assert abs(sum(p.kwh for p in points) - 59.0) < 1e-9
    assert abs(sum(p.cost for p in points) - 9.35) < 1e-9


def test_partial_day_gets_only_the_remainder():
    d = date(2026, 9, 17)
    rows = [r for r in rows_for(d, kwh=2.0) if r["hour"] not in (21, 22, 23)]  # 21 h x 2 = 42
    points, _ = build_hour_points(
        rows, start_day=d, end_day=d, today=date(2026, 12, 17), after=None,
        daily_totals={d: (48.0, None)},
    )
    assert [p.kwh for p in points[21:]] == [2.0, 2.0, 2.0]
    assert abs(sum(p.kwh for p in points) - 48.0) < 1e-9


def test_daily_total_never_fills_a_recent_gap_early():
    d = date(2026, 12, 16)
    points, complete = build_hour_points(
        [], start_day=d, end_day=d, today=date(2026, 12, 17), after=None,
        daily_totals={d: (61.0, 9.66)},
    )
    assert not complete and points == []
