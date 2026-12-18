"""DataUpdateCoordinator for the NB Power integration."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_ACCOUNT_NUMBER,
    CONF_METER_NUMBER,
    CONF_SCAN_INTERVAL,
    CONF_UTILITY_ACCOUNT_NUMBER,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
)
from .cycles import summarize_cycles
from .usage_statistics import HourlyStatisticsImporter

if TYPE_CHECKING:
    from .api import NBPowerClient

_LOGGER = logging.getLogger(__name__)


class NBPowerDataUpdateCoordinator(DataUpdateCoordinator[dict]):
    """Class to manage fetching NB Power data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: "NBPowerClient",
    ) -> None:
        """Initialize coordinator."""
        data = entry.data
        self.entry = entry
        self._username = data[CONF_USERNAME]
        self._password = data[CONF_PASSWORD]
        self._scan_interval = max(
            data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
            MIN_SCAN_INTERVAL,
        )
        self._account_number = data.get(CONF_ACCOUNT_NUMBER)
        self._utility_account_number = data.get(CONF_UTILITY_ACCOUNT_NUMBER)
        self._meter_number = data.get(CONF_METER_NUMBER)
        self.client = client
        self.statistics = HourlyStatisticsImporter(hass, entry, client, self._async_bootstrap)
        self._statistics_task: asyncio.Task | None = None
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_coordinator",
            update_interval=timedelta(seconds=self._scan_interval),
        )

    async def _async_bootstrap(self) -> None:
        """Ensure the API client is authenticated and ready."""
        try:
            await self.client.ensure_bootstrap(
                self._username,
                self._password,
                account_number=self._account_number,
                utility_account_number=self._utility_account_number,
                meter_number=self._meter_number,
            )
            if self._account_number is None:
                self._account_number = self.client.account_number
            if self._utility_account_number is None:
                self._utility_account_number = self.client.utility_account_number
            if self._meter_number is None:
                self._meter_number = self.client.meter_number
        except RuntimeError as err:
            if "Login failed" in str(err):
                raise ConfigEntryAuthFailed("Invalid credentials") from err
            raise UpdateFailed(f"Failed to bootstrap NB Power client: {err}") from err
        except Exception as err:  # pylint: disable=broad-except
            raise UpdateFailed(f"Unexpected error during NB Power bootstrap: {err}") from err

    async def _async_update_data(self) -> dict:
        """Fetch the latest data from NB Power."""
        try:
            if self.client._token is None:  # pylint: disable=protected-access
                await self._async_bootstrap()

            return await self._async_fetch_all()
        except ConfigEntryAuthFailed:
            self.client._token = None  # pylint: disable=protected-access
            raise
        except UpdateFailed:
            self.client._token = None  # pylint: disable=protected-access
            raise
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.debug("NB Power update failed, retrying bootstrap: %s", err)
            self.client._token = None  # pylint: disable=protected-access
            try:
                await self._async_bootstrap()
                return await self._async_fetch_all()
            except ConfigEntryAuthFailed:
                raise
            except Exception as err2:  # pylint: disable=broad-except
                raise UpdateFailed(f"Error updating NB Power data: {err2}") from err2

    async def _async_fetch_all(self) -> dict:
        """Fetch the cycle summary and the latest day, then sync hourly statistics."""
        summary = await self.client.fetch_summary()
        cycles = summary.pop("cycles", [])
        combined: dict[str, Any] = {**summary, "summary": summary}
        combined.update(summarize_cycles(cycles))
        combined["rate_plan"] = self.client.rate_plan

        # The newest day in the daily window, for the "previous day" sensors.
        # A failure here must not take down the cycle sensors.
        try:
            days = await self.client.fetch_daily()
            if days:
                combined["previous_day"] = days[-1]
                # Kept across refreshes: the window moves on each cycle, and
                # older days may still be needed to fill a gap.
                self.statistics.daily_totals.update(
                    {d["date"]: (d["kwh"], d["cost"]) for d in days}
                )
        except Exception as err:  # pylint: disable=broad-except
            _LOGGER.warning("NB Power daily usage fetch failed: %s", err)

        if combined.get("history_start"):
            self.statistics.history_start = combined["history_start"]
        self.async_schedule_statistics_sync()
        return combined

    @callback
    def async_schedule_statistics_sync(self, *_: Any) -> None:
        """Start a background hourly statistics sync unless one is running.

        It runs in the background because the first one imports the account's
        whole history (about 16 requests for 16 months), which would otherwise
        hold up Home Assistant's startup.
        """
        if self._statistics_task is not None and not self._statistics_task.done():
            return
        # Tied to the config entry, so unloading the entry cancels it.
        self._statistics_task = self.entry.async_create_background_task(
            self.hass, self.statistics.async_sync(), f"{DOMAIN}_statistics_sync"
        )
