"""Import NB Power hourly usage into Home Assistant's long-term statistics.

The portal publishes each hour's kWh and cost about a day late. Exposed only
as a running-total sensor, the Energy dashboard would credit each jump to
whenever Home Assistant happened to poll. Importing the hours as external
statistics, stamped with the hour they belong to, gives correct hourly bars.

Three statistics are kept per account:
  nbpower:<account>_energy       kWh per hour (cumulative sum)
  nbpower:<account>_cost         $ per hour (cumulative sum)
  nbpower:<account>_temperature  outdoor °F per hour (mean)

Versions before 0.4 stored one point per day under the same energy and cost
ids. Those are cleared once and re-imported hour by hour, so the Energy
dashboard keeps working without reconfiguration.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import logging
import re
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import StatisticData, StatisticMetaData
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter, TemperatureConverter

from .const import CONF_STATISTICS_VERSION, DOMAIN, STATISTICS_VERSION
from .hourly import (
    HourPoint,
    build_hour_points,
    cumulative,
    portal_day,
    temperature_rows,
)

if TYPE_CHECKING:
    from .api import NBPowerClient

try:  # Home Assistant 2025.11+ replaced ``has_mean`` with ``mean_type``
    from homeassistant.components.recorder.models import StatisticMeanType

    _NO_MEAN: dict[str, Any] = {"mean_type": StatisticMeanType.NONE}
    _ARITHMETIC_MEAN: dict[str, Any] = {"mean_type": StatisticMeanType.ARITHMETIC}
except ImportError:  # pragma: no cover - older Home Assistant
    _NO_MEAN = {"has_mean": False}
    _ARITHMETIC_MEAN = {"has_mean": True}

_LOGGER = logging.getLogger(__name__)

CHUNK_DAYS = 31  # days per hourly request; 62 has been seen to work
DEFAULT_HISTORY_DAYS = 400  # backfill depth when the account start is unknown


def _slug(value: Any) -> str:
    """Make a string safe for use in a statistic id."""
    return re.sub(r"[^a-z0-9]+", "_", str(value).lower()).strip("_") or "account"


def statistic_ids(account: Any) -> dict[str, str]:
    """The statistic ids for an account."""
    slug = _slug(account)
    return {
        "energy": f"{DOMAIN}:{slug}_energy",
        "cost": f"{DOMAIN}:{slug}_cost",
        "temperature": f"{DOMAIN}:{slug}_temperature",
    }


class HourlyStatisticsImporter:
    """Keeps an account's hourly statistics up to date.

    Each sync reads where the statistics end, fetches only the days after
    that, and appends them. After the first read the position is tracked in
    memory, because writes are queued in the recorder and a fresh read could
    miss the previous sync's rows and import them twice.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: "NBPowerClient",
        reauthenticate: Callable[[], Awaitable[None]],
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self._reauthenticate = reauthenticate
        self._lock = asyncio.Lock()
        # statistic id -> (last start, last sum); None for an empty statistic
        self._last: dict[str, tuple[datetime, float] | None] = {}
        self.history_start: date | None = None  # first day of the account's data
        # {date: (kwh, cost)} from the daily data, to fill hourly gaps.
        self.daily_totals: dict[date, tuple[float, float | None]] = {}

    async def async_sync(self) -> None:
        """Import every hour that is final and not yet imported."""
        if self._lock.locked():
            return  # a sync is already running
        async with self._lock:
            try:
                await self._async_sync()
            except Exception as err:  # pylint: disable=broad-except
                _LOGGER.warning("NB Power hourly statistics import failed: %s", err)

    async def _async_sync(self) -> None:
        account = self.client.account_number
        if not account:
            return
        ids = statistic_ids(account)
        await self._async_migrate(ids)

        energy_last = await self._async_last(ids["energy"])
        cost_last = await self._async_last(ids["cost"])
        temp_last = await self._async_last(ids["temperature"])

        # Resume after the older of the two sums, so neither can fall behind.
        starts = [last[0] for last in (energy_last, cost_last) if last is not None]
        if len(starts) == 2:
            after: datetime | None = min(starts)
            start_day = portal_day(after + timedelta(hours=1))
        else:
            after = None
            energy_last = cost_last = None  # start both sums from scratch
            start_day = self.history_start or (
                portal_day(dt_util.utcnow()) - timedelta(days=DEFAULT_HISTORY_DAYS)
            )

        today = portal_day(dt_util.utcnow())
        last_day = today - timedelta(days=1)
        added = 0
        while start_day <= last_day:
            end_day = min(start_day + timedelta(days=CHUNK_DAYS - 1), last_day)
            rows = await self._async_fetch(start_day, end_day)
            points, complete = build_hour_points(
                rows,
                start_day=start_day,
                end_day=end_day,
                today=today,
                after=after,
                daily_totals=self.daily_totals,
            )
            if points:
                energy_last = self._add_sum(ids["energy"], "NB Power energy",
                                            UnitOfEnergy.KILO_WATT_HOUR,
                                            EnergyConverter.UNIT_CLASS,
                                            points, "kwh", energy_last)
                cost_last = self._add_sum(ids["cost"], "NB Power cost",
                                          self.hass.config.currency, None,
                                          points, "cost", cost_last)
                temp_last = self._add_temperature(ids["temperature"], points, temp_last)
                after = points[-1].start
                added += len(points)
            if not complete:
                break
            start_day = end_day + timedelta(days=1)

        if added:
            _LOGGER.debug("NB Power hourly statistics: imported %d hours, up to %s",
                          added, after)

    async def _async_fetch(self, start: date, end: date) -> list[dict]:
        """Fetch hourly rows, logging in again once if the session has expired."""
        try:
            return await self.client.fetch_hourly(start, end)
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.debug("NB Power hourly fetch failed (%s); logging in again", err)
            await self._reauthenticate()
            return await self.client.fetch_hourly(start, end)

    async def _async_migrate(self, ids: dict[str, str]) -> None:
        """Clear the daily statistics written by versions before 0.4, once."""
        if self.entry.data.get(CONF_STATISTICS_VERSION) == STATISTICS_VERSION:
            return
        _LOGGER.info(
            "NB Power: replacing daily statistics with hourly statistics; "
            "history is re-imported from the portal"
        )
        get_instance(self.hass).async_clear_statistics(list(ids.values()))
        for statistic_id in ids.values():
            self._last[statistic_id] = None
        self.hass.config_entries.async_update_entry(
            self.entry,
            data={**self.entry.data, CONF_STATISTICS_VERSION: STATISTICS_VERSION},
        )

    async def _async_last(self, statistic_id: str) -> tuple[datetime, float] | None:
        """(start, sum) of the newest row of a statistic, or None if empty."""
        if statistic_id in self._last:
            return self._last[statistic_id]
        result = await get_instance(self.hass).async_add_executor_job(
            get_last_statistics, self.hass, 1, statistic_id, False, {"sum"}
        )
        last = None
        if result.get(statistic_id):
            newest = result[statistic_id][0]
            start = newest["start"]
            if not isinstance(start, datetime):
                start = dt_util.utc_from_timestamp(start)
            last = (start, float(newest.get("sum") or 0.0))
        self._last[statistic_id] = last
        return last

    def _add_sum(
        self,
        statistic_id: str,
        name: str,
        unit: str,
        unit_class: str | None,
        points: list[HourPoint],
        field: str,
        last: tuple[datetime, float] | None,
    ) -> tuple[datetime, float] | None:
        rows = cumulative(
            points,
            field,
            after=last[0] if last else None,
            base_sum=last[1] if last else 0.0,
        )
        if not rows:
            return last
        metadata = StatisticMetaData(
            has_sum=True,
            name=name,
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_of_measurement=unit,
            unit_class=unit_class,
            **_NO_MEAN,
        )
        async_add_external_statistics(
            self.hass, metadata, [StatisticData(**row) for row in rows]
        )
        new_last = (rows[-1]["start"], rows[-1]["sum"])
        self._last[statistic_id] = new_last
        return new_last

    def _add_temperature(
        self,
        statistic_id: str,
        points: list[HourPoint],
        last: tuple[datetime, float] | None,
    ) -> tuple[datetime, float] | None:
        after = last[0] if last else None
        rows = [r for r in temperature_rows(points) if after is None or r["start"] > after]
        if not rows:
            return last
        metadata = StatisticMetaData(
            has_sum=False,
            name="NB Power outdoor temperature",
            source=DOMAIN,
            statistic_id=statistic_id,
            unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
            unit_class=TemperatureConverter.UNIT_CLASS,
            **_ARITHMETIC_MEAN,
        )
        async_add_external_statistics(
            self.hass, metadata, [StatisticData(**row) for row in rows]
        )
        new_last = (rows[-1]["start"], 0.0)
        self._last[statistic_id] = new_last
        return new_last
