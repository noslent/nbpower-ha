# NB Power for Home Assistant

A custom integration that logs in to [NB Power’s](https://nbpower.com) customer portal and retrieves your energy usage and billing data for display in Home Assistant.

This integration was built for NB Power customers in New Brunswick, Canada and provides live access to the same data you see in the NB Power web dashboard — including month-to-date usage, cost, and projected bill.

---

## ✨ Features

- 🔐 Secure login to your NB Power online account
- ⚡ Fetches energy data directly from NB Power’s Widget API
- 📊 **Hourly energy, cost and outdoor temperature** imported into Home Assistant's long-term statistics, for the **Energy dashboard** — including your full history (back to when your account started) on first setup
- 📅 Sensors for the current billing cycle (energy, cost, projected bill and usage), the previous day, the last cycle, the same cycle last year and your effective energy rate
- 🧾 Optional fixed charge and tax settings, so the projected bill can estimate your whole bill
- 🕒 Sensors refresh once a day by default (configurable, minimum 1 hour); new hourly data is checked for every 2 hours

---

## 🧩 Installation

### Option 1 — HACS (recommended)
1. In Home Assistant → **HACS → Integrations → ⋮ → Custom repositories**
2. Add this repository URL: `https://github.com/noslent/nbpower-ha`
   Category: **Integration**
3. Install **NB Power**
4. Restart Home Assistant

### Option 2 — Manual
Copy this folder to your configuration directory:
```
custom_components/nbpower/
```
Then restart Home Assistant.

---

## ⚙️ Configuration

1. In Home Assistant go to **Settings → Devices & Services**.
2. Click **Add Integration** and search for **NB Power**.
3. Enter your NB Power username and password when prompted.
4. Home Assistant will create the integration entry and add the sensors automatically.

If you previously configured NB Power via `configuration.yaml`, you can safely remove that YAML. When the integration loads it will prompt you to migrate the entry into the UI-based flow.

### Bill estimate options

NB Power's online dollar figures appear to cover the **energy charge only** (each one equals kWh × rate), not the fixed monthly charge or HST. To have the **Projected bill** sensor estimate your whole bill, open the integration (**Settings → Devices & Services → NB Power → Configure**) and enter:

- **Fixed charge per billing cycle ($)** — the basic/service charge from your bill
- **Tax (%)** — e.g. 15 for HST

Both default to 0, which shows the energy charge alone. The sensor's attributes always show the energy charge, fixed charge and tax separately.

---

## 📈 Sensors

| Sensor | Description | Units |
|--------|-------------|-------|
| Current cycle energy | Energy used so far this billing cycle | kWh |
| Current cycle cost | Energy charge so far this billing cycle | $ |
| Projected bill | Projected bill for this cycle (see options above) | $ |
| Projected energy | Projected usage for this cycle | kWh |
| Previous day energy / cost | The newest day NB Power has published (usually yesterday) | kWh / $ |
| Previous day average temperature | That day's average outdoor temperature | °F (shown in your units) |
| Energy rate | Cost ÷ kWh over the last completed cycle | $/kWh |
| Last cycle energy / cost | The last completed billing cycle | kWh / $ |
| Same cycle last year energy / cost | The cycle a year before the last one | kWh / $ |

Billing cycles don't follow calendar months: the cycle sensors' attributes include the cycle's start date and how many days into it you are.

> **Upgrading from 0.3:** the first four sensors keep their entity IDs (`..._mtd_energy`, `..._mtd_cost`, `..._projected_bill`, `..._projected_kwh`); only their display names changed. **Projected energy** no longer has a state class, so Home Assistant may report that its old statistics can be removed — that's expected.

---

## ⚡ Energy dashboard

The integration imports NB Power's hourly readings as external statistics named after your account number:

| Statistic | Contents |
|-----------|----------|
| `nbpower:<account>_energy` | kWh per hour |
| `nbpower:<account>_cost` | $ per hour (energy charge) |
| `nbpower:<account>_temperature` | outdoor temperature per hour |

In **Settings → Dashboards → Energy**, add `nbpower:<account>_energy` as grid consumption and choose **Use an entity tracking the total costs** with `nbpower:<account>_cost`.

On first setup the whole history is imported in the background (about one request per month of history, so a minute or two). After that, each day is imported once NB Power publishes it, usually about a day later. NB Power occasionally has no hourly data for a day it has a daily total for; those hours are filled with the day's total spread evenly, once the day is a week old. Gaps older than the daily data's window (about a month) count as zero, so the first import of a long history can come out slightly below your bills.

> **Upgrading from 0.3:** earlier versions imported one point per day under the same statistic IDs. On first start, 0.4 clears those and re-imports everything hour by hour, so your Energy dashboard setup keeps working.

The file [`lovelace/nbpower-card.yaml`](lovelace/nbpower-card.yaml) has a ready-made dashboard card with hourly, daily and monthly charts.

---

## 🧠 How it Works

The component logs into `nbpower.com` in its own HTTP session and calls the NB Power **WidgetAPI** endpoints (`VerifyToken`, `GetMultiMeter`, `GetUsageGeneration`).

- **Current cycle and projection** come from the `getTentativeData` block of the monthly response, which also lists every completed billing cycle.
- **Previous day** comes from the daily response, which always covers the current billing window.
- **Hourly data** comes from hourly mode with `strdate`/`enddate` written out as `"December 9, 2026"` — other date formats silently return nothing. One request covers up to a month.
- NB Power labels every day with exactly 24 hours, even when clocks change, so the hours are read as Atlantic Standard Time (UTC−4) all year.
- An hour is imported once NB Power marks it *Validated*, or once it is a week old.

---

## 🧑‍💻 Development

- Requires Home Assistant 2024.12 or newer
- Uses `aiohttp` and `beautifulsoup4`

```bash
git clone https://github.com/noslent/nbpower-ha
cd nbpower-ha
python3 -m venv venv && . venv/bin/activate
pip install aiohttp beautifulsoup4 pytest

pytest tests                                  # unit tests, no Home Assistant needed
python3 scripts/client_nbpower.py --days 2    # try the client against your account
```

The script prompts for your NB Power password (or reads `NBPOWER_USERNAME` / `NBPOWER_PASSWORD`) and prints your cycles, latest day and hourly data.
