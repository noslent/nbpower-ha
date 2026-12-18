"""Parsing tests using the shapes of real GetUsageGeneration responses."""
import asyncio
import json
from datetime import date

import pytest

from nbpower.api import NBPowerClient, _parse_fahrenheit, _portal_date
from nbpower.cycles import summarize_cycles


def payload(rows, **extra):
    return {"data": {"objUsageGenerationResultSetTwo": rows, **extra}}


def test_portal_date_is_written_out_without_padding():
    assert _portal_date(date(2026, 12, 9)) == "December 9, 2026"


@pytest.mark.parametrize(
    "raw, expected",
    [("43&deg;F", 43.0), ("-4&deg;F", -4.0), ("", None), (None, None), ("n/a", None)],
)
def test_parse_fahrenheit(raw, expected):
    assert _parse_fahrenheit(raw) == expected


def test_extract_hourly():
    rows = [
        {"UsageDate": "December 9, 2026", "Hourly": "18:00", "UsageValue": 6.235, "Consumption": 6.235,
         "Amount": 0.99, "ValidationStatus": "Validated", "High_fahrenheit": "26&deg;F", "Avg_fahrenheit": ""},
        {"UsageDate": "December 9, 2026", "Hourly": "00:00", "UsageValue": 3.945, "Consumption": 3.945,
         "Amount": 0.62, "ValidationStatus": "Validated", "High_fahrenheit": "27&deg;F"},
        {"UsageDate": "December 9, 2026", "Hourly": "bad", "Consumption": 1.0},
    ]
    out = NBPowerClient.extract_hourly(payload(rows))
    assert [(r["hour"], r["kwh"], r["cost"], r["temperature_f"]) for r in out] == [
        (0, 3.945, 0.62, 27.0),
        (18, 6.235, 0.99, 26.0),
    ]
    assert out[0]["date"] == date(2026, 12, 9)


def test_extract_cycles_drops_padding_months():
    rows = [
        {"FromDate": "January 01, 2024", "ToDate": "January 28, 2024", "Consumption": 0.0, "Amount": 0.0, "BillingDays": 0},
        {"FromDate": "November 14, 2026", "ToDate": "December 13, 2026", "Consumption": 2333.0,
         "Amount": 369.55, "BillingDays": 30, "Avg_fahrenheit": "34&deg;F"},
        {"FromDate": "October 15, 2026", "ToDate": "November 13, 2026", "Consumption": 1723.0,
         "Amount": 272.92, "BillingDays": 30},
    ]
    cycles = NBPowerClient.extract_cycles(payload(rows))
    assert [c["start"] for c in cycles] == [date(2026, 10, 15), date(2026, 11, 14)]
    assert cycles[-1]["avg_temperature_f"] == 34.0


def test_extract_tentative_maps_projection_fields():
    tentative = {"SoFar": 177.0, "SoFarDollar": 28.04, "ExpectedUsage": 0.0,
                 "ProjectedBill": 2248.333, "ProjectedBillDollar": 356.14}
    out = NBPowerClient.extract_tentative(payload([], getTentativeData=[tentative]))
    assert out["projected_kwh"] == 2248.333 and out["projected_dollars"] == 356.14
    assert out["so_far_kwh"] == 177.0 and out["so_far_dollars"] == 28.04


def test_summarize_cycles():
    def cycle(start, end, kwh, cost):
        return {"start": start, "end": end, "kwh": kwh, "cost": cost}
    cycles = [
        cycle(date(2025, 11, 14), date(2025, 12, 13), 4546.0, 689.63),
        cycle(date(2026, 10, 15), date(2026, 11, 13), 1723.0, 272.92),
        cycle(date(2026, 11, 14), date(2026, 12, 13), 2333.0, 369.55),
    ]
    out = summarize_cycles(cycles)
    assert out["cycle_start"] == date(2026, 12, 14)
    assert out["rate"] == 0.1584
    assert out["last_year_cycle"]["kwh"] == 4546.0
    assert out["history_start"] == date(2025, 11, 14)
    assert summarize_cycles([]) == {}


class FakeResponse:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def text(self):
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    def __init__(self, status, body):
        self.status, self.body, self.sent = status, body, None

    def post(self, url, json=None, headers=None):
        self.sent = json
        return FakeResponse(self.status, self.body)


def usage(session, **kwargs):
    client = NBPowerClient(session)
    return asyncio.run(client.get_usage_data("tok", 1, "2", "3", **kwargs))


def wrap(data_obj, status_code=200, responsestatus=1):
    return json.dumps({"status_code": status_code, "responsestatus": responsestatus,
                       "result": {"Status": 1, "Message": "Record found", "Data": json.dumps(data_obj)}})


def test_hourly_request_sends_written_out_dates():
    session = FakeSession(200, wrap({"objUsageGenerationResultSetTwo": []}))
    usage(session, mode="H", date_from=date(2026, 12, 1), date_to=date(2026, 12, 9))
    assert session.sent["strdate"] == "December 1, 2026"
    assert session.sent["enddate"] == "December 9, 2026"
    assert session.sent["RatePlanCategoryName"] == "RES_RURAL"


def test_empty_but_valid_response_is_not_an_error():
    session = FakeSession(200, wrap({"objUsageGenerationResultSetTwo": []}))
    assert usage(session, mode="H", date_from=date(2026, 12, 17))["data"]["objUsageGenerationResultSetTwo"] == []


@pytest.mark.parametrize(
    "status, body",
    [
        (200, json.dumps({"version": "7.5.2", "status_code": 404, "responsestatus": -1})),
        (200, wrap({"something": "else"})),
        (200, json.dumps({"status_code": 200, "responsestatus": 1, "result": {"Status": 0, "Data": None}})),
        (200, "<html>Session expired</html>"),
        (500, "error"),
    ],
)
def test_error_responses_raise_instead_of_looking_empty(status, body):
    with pytest.raises(RuntimeError):
        usage(FakeSession(status, body), mode="H", date_from=date(2026, 12, 9))
