from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
import logging
from typing import Any, Callable

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.sensor import (
    PLATFORM_SCHEMA as SENSOR_PLATFORM_SCHEMA,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_PASSWORD,
    CONF_USERNAME,
    CURRENCY_DOLLAR,
    UnitOfEnergy,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    CONF_FIXED_CHARGE,
    CONF_TAX_PERCENT,
    DEFAULT_FIXED_CHARGE,
    DEFAULT_TAX_PERCENT,
    DOMAIN,
)
from .coordinator import NBPowerDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORM_SCHEMA = SENSOR_PLATFORM_SCHEMA.extend(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)

Data = dict[str, Any]


def _cycle_attrs(cycle: dict | None) -> dict[str, Any] | None:
    if not cycle:
        return None
    return {
        "start": cycle["start"].isoformat(),
        "end": cycle["end"].isoformat(),
        "days": cycle.get("days"),
        "kwh": cycle.get("kwh"),
        "cost": cycle.get("cost"),
        "average_temperature_f": cycle.get("avg_temperature_f"),
    }


def _current_cycle_attrs(data: Data) -> dict[str, Any]:
    attrs = dict(data.get("summary") or {})
    start = data.get("cycle_start")
    if isinstance(start, date):
        attrs["cycle_start"] = start.isoformat()
        attrs["days_into_cycle"] = (dt_util.now().date() - start).days + 1
    return attrs


def _projected_bill(data: Data, options: dict) -> float | None:
    energy = data.get("projected_dollars")
    if energy is None:
        return None
    fixed = float(options.get(CONF_FIXED_CHARGE, DEFAULT_FIXED_CHARGE) or 0)
    tax = float(options.get(CONF_TAX_PERCENT, DEFAULT_TAX_PERCENT) or 0)
    return round((energy + fixed) * (1 + tax / 100), 2)


def _projected_bill_attrs(data: Data, options: dict) -> dict[str, Any]:
    attrs = _current_cycle_attrs(data)
    attrs["energy_charge"] = data.get("projected_dollars")
    attrs["fixed_charge"] = float(options.get(CONF_FIXED_CHARGE, DEFAULT_FIXED_CHARGE) or 0)
    attrs["tax_percent"] = float(options.get(CONF_TAX_PERCENT, DEFAULT_TAX_PERCENT) or 0)
    return attrs


def _day(data: Data, key: str) -> Any:
    return (data.get("previous_day") or {}).get(key)


def _day_attrs(data: Data) -> dict[str, Any] | None:
    day = data.get("previous_day")
    if not day:
        return None
    return {
        "date": day["date"].isoformat(),
        "status": day.get("status"),
        "high_temperature_f": day.get("high_temperature_f"),
        "low_temperature_f": day.get("low_temperature_f"),
    }


def _cycle_value(key: str, field_name: str) -> Callable[[Data, dict], Any]:
    return lambda data, _opts: (data.get(key) or {}).get(field_name)


@dataclass(frozen=True, kw_only=True)
class NBSensorDescription(SensorEntityDescription):
    value_fn: Callable[[Data, dict], Any]
    attrs_fn: Callable[[Data, dict], dict[str, Any] | None] = field(
        default=lambda _data, _opts: None
    )
    # For TOTAL sensors that restart each billing cycle.
    resets_each_cycle: bool = False


# The keys of the first four are kept from earlier versions ("mtd_...") so
# existing entities keep their ids and history.
SENSORS: list[NBSensorDescription] = [
    NBSensorDescription(
        key="mtd_kwh",
        name="Current cycle energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL,
        resets_each_cycle=True,
        value_fn=lambda data, _opts: data.get("so_far_kwh"),
        attrs_fn=lambda data, _opts: _current_cycle_attrs(data),
    ),
    NBSensorDescription(
        key="mtd_cost",
        name="Current cycle cost",
        native_unit_of_measurement=CURRENCY_DOLLAR,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        resets_each_cycle=True,
        value_fn=lambda data, _opts: data.get("so_far_dollars"),
        attrs_fn=lambda data, _opts: _current_cycle_attrs(data),
    ),
    NBSensorDescription(
        key="projected_bill",
        name="Projected bill",
        native_unit_of_measurement=CURRENCY_DOLLAR,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_projected_bill,
        attrs_fn=_projected_bill_attrs,
    ),
    NBSensorDescription(
        key="projected_kwh",
        name="Projected energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        # No state class: a projection is not metered energy, and must not be
        # offered as a source in the Energy dashboard.
        value_fn=lambda data, _opts: data.get("projected_kwh"),
        attrs_fn=lambda data, _opts: _current_cycle_attrs(data),
    ),
    NBSensorDescription(
        key="previous_day_kwh",
        name="Previous day energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        value_fn=lambda data, _opts: _day(data, "kwh"),
        attrs_fn=lambda data, _opts: _day_attrs(data),
    ),
    NBSensorDescription(
        key="previous_day_cost",
        name="Previous day cost",
        native_unit_of_measurement=CURRENCY_DOLLAR,
        device_class=SensorDeviceClass.MONETARY,
        value_fn=lambda data, _opts: _day(data, "cost"),
        attrs_fn=lambda data, _opts: _day_attrs(data),
    ),
    NBSensorDescription(
        key="previous_day_temperature",
        name="Previous day average temperature",
        native_unit_of_measurement=UnitOfTemperature.FAHRENHEIT,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data, _opts: _day(data, "avg_temperature_f"),
        attrs_fn=lambda data, _opts: _day_attrs(data),
    ),
    NBSensorDescription(
        key="energy_rate",
        name="Energy rate",
        native_unit_of_measurement=f"{CURRENCY_DOLLAR}/{UnitOfEnergy.KILO_WATT_HOUR}",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=4,
        value_fn=lambda data, _opts: data.get("rate"),
        attrs_fn=lambda data, _opts: {
            "source": "last completed billing cycle (cost ÷ kWh)",
            "rate_plan": data.get("rate_plan"),
            **({"cycle": _cycle_attrs(data.get("last_cycle"))} if data.get("last_cycle") else {}),
        },
    ),
    NBSensorDescription(
        key="last_cycle_kwh",
        name="Last cycle energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        value_fn=_cycle_value("last_cycle", "kwh"),
        attrs_fn=lambda data, _opts: _cycle_attrs(data.get("last_cycle")),
    ),
    NBSensorDescription(
        key="last_cycle_cost",
        name="Last cycle cost",
        native_unit_of_measurement=CURRENCY_DOLLAR,
        device_class=SensorDeviceClass.MONETARY,
        value_fn=_cycle_value("last_cycle", "cost"),
        attrs_fn=lambda data, _opts: _cycle_attrs(data.get("last_cycle")),
    ),
    NBSensorDescription(
        key="last_year_cycle_kwh",
        name="Same cycle last year energy",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        value_fn=_cycle_value("last_year_cycle", "kwh"),
        attrs_fn=lambda data, _opts: _cycle_attrs(data.get("last_year_cycle")),
    ),
    NBSensorDescription(
        key="last_year_cycle_cost",
        name="Same cycle last year cost",
        native_unit_of_measurement=CURRENCY_DOLLAR,
        device_class=SensorDeviceClass.MONETARY,
        value_fn=_cycle_value("last_year_cycle", "cost"),
        attrs_fn=lambda data, _opts: _cycle_attrs(data.get("last_year_cycle")),
    ),
]


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Handle YAML configuration by importing it into the config flow."""
    _LOGGER.warning(
        "Configuring NB Power via YAML is deprecated; please use the UI "
        "(Settings → Devices & Services) instead."
    )
    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": config_entries.SOURCE_IMPORT},
            data={
                CONF_USERNAME: config[CONF_USERNAME],
                CONF_PASSWORD: config[CONF_PASSWORD],
            },
        )
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up NB Power sensors for a config entry."""
    coordinator: NBPowerDataUpdateCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        NBPowerSensor(coordinator, entry, description) for description in SENSORS
    )


class NBPowerSensor(CoordinatorEntity[NBPowerDataUpdateCoordinator], SensorEntity):
    """Representation of an NB Power sensor."""

    _attr_has_entity_name = True
    entity_description: NBSensorDescription

    def __init__(
        self,
        coordinator: NBPowerDataUpdateCoordinator,
        entry: ConfigEntry,
        description: NBSensorDescription,
    ) -> None:
        """Initialize the NB Power sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title or "NB Power",
            manufacturer="NB Power",
        )

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        return self.entity_description.value_fn(data, self._entry.options)

    @property
    def last_reset(self) -> datetime | None:
        """Start of the billing cycle, for totals that restart each cycle.

        Without it, Home Assistant reads the drop at a new cycle as negative
        usage.
        """
        if not self.entity_description.resets_each_cycle:
            return None
        start = (self.coordinator.data or {}).get("cycle_start")
        if not isinstance(start, date):
            return None
        return dt_util.as_utc(datetime.combine(start, time.min, dt_util.DEFAULT_TIME_ZONE))

    @property
    def extra_state_attributes(self):
        data = self.coordinator.data or {}
        return self.entity_description.attrs_fn(data, self._entry.options)
