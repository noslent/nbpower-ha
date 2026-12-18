from __future__ import annotations

from homeassistant.const import CONF_SCAN_INTERVAL

DOMAIN = "nbpower"
DEFAULT_SCAN_INTERVAL = 86400  # seconds
MIN_SCAN_INTERVAL = 3600  # seconds

CONF_ACCOUNT_NUMBER = "account_number"
CONF_UTILITY_ACCOUNT_NUMBER = "utility_account_number"
CONF_METER_NUMBER = "meter_number"

# Options (Settings → Devices & Services → NB Power → Configure)
CONF_FIXED_CHARGE = "fixed_charge"  # $ per billing cycle, added to the projected bill
CONF_TAX_PERCENT = "tax_percent"  # % applied to the projected bill (e.g. 15 for HST)
DEFAULT_FIXED_CHARGE = 0.0
DEFAULT_TAX_PERCENT = 0.0

# Entry data key recording which statistics layout has been imported.
# 1 (or absent): one point per day. 2: one point per hour.
CONF_STATISTICS_VERSION = "statistics_version"
STATISTICS_VERSION = 2

# How often to look for newly published hourly data. A check with nothing new
# to fetch makes no request, so this can be frequent.
STATISTICS_SYNC_INTERVAL = 2 * 3600  # seconds

__all__ = [
    "CONF_ACCOUNT_NUMBER",
    "CONF_FIXED_CHARGE",
    "CONF_METER_NUMBER",
    "CONF_SCAN_INTERVAL",
    "CONF_STATISTICS_VERSION",
    "CONF_TAX_PERCENT",
    "CONF_UTILITY_ACCOUNT_NUMBER",
    "DEFAULT_FIXED_CHARGE",
    "DEFAULT_SCAN_INTERVAL",
    "DEFAULT_TAX_PERCENT",
    "DOMAIN",
    "MIN_SCAN_INTERVAL",
    "STATISTICS_SYNC_INTERVAL",
    "STATISTICS_VERSION",
]
BASE = "https://www.nbpower.com"
WIDGET_API = "https://nbp-svc.smartcmobile.com/WidgetAPI"
