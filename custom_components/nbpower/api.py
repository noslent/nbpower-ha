import json
import logging
from datetime import date
from typing import Optional, Dict, Any
from urllib.parse import urljoin

import aiohttp
from bs4 import BeautifulSoup

from .const import BASE, WIDGET_API

_LOGGER = logging.getLogger(__name__)

# The API also accepts "Mi" (15-minute), but returns no rows for it.
VALID_MODES = {"H", "D", "M", "S"}  # Hourly, Daily, Monthly, Seasonal
VALID_TYPES = {"K", "D"}                  # K (kWh/kW), D (dollars)

# Sent when the meter lookup gives no rate plan.
DEFAULT_RATE_PLAN = "RES_RURAL"


def _num(v):
    if v is None:
        return None
    try:
        return float(str(v).replace(",", ""))
    except Exception:
        return None


_MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]
_MONTHS = {name.lower(): idx for idx, name in enumerate(_MONTH_NAMES, start=1)}


def _parse_nbp_date(value) -> Optional[date]:
    """Parse e.g. 'October 14, 2026' without depending on the process locale."""
    try:
        month, day, year = str(value).replace(",", " ").split()
        return date(int(year), _MONTHS[month.lower()], int(day))
    except (ValueError, KeyError):
        return None


def _portal_date(day: date) -> str:
    """Format a date the way the hourly API requires: "December 9, 2026"."""
    return f"{_MONTH_NAMES[day.month - 1]} {day.day}, {day.year}"


def _parse_fahrenheit(value) -> Optional[float]:
    """Parse the portal's temperature strings, e.g. "43&deg;F". Empty -> None."""
    text = str(value or "").replace("&deg;", "").replace("°", "").strip().rstrip("Ff").strip()
    try:
        return float(text) if text else None
    except ValueError:
        return None


class NBPowerClient:
    def __init__(self, session: aiohttp.ClientSession):
        self.session = session
        self._token: Optional[str] = None
        self._account_number: Optional[str] = None
        self._utility_account_number: Optional[str] = None
        self._meter_number: Optional[str] = None
        self._rate_plan: Optional[str] = None

    @property
    def account_number(self) -> Optional[str]:
        """Return the cached account number, if available."""

        return self._account_number

    @property
    def utility_account_number(self) -> Optional[str]:
        """Return the cached utility account number, if available."""

        return self._utility_account_number

    @property
    def meter_number(self) -> Optional[str]:
        """Return the cached meter number, if available."""

        return self._meter_number

    @property
    def rate_plan(self) -> Optional[str]:
        """Return the rate plan from the meter lookup (e.g. RES_RURAL), if known."""

        return self._rate_plan

    # ---- Session priming & login ----
    async def prime_session(self) -> bool:
        default_url = f"{BASE}/Default.aspx"
        headers = {"User-Agent": "Mozilla/5.0", "Referer": BASE + "/", "Origin": BASE}
        async with self.session.get(default_url, headers=headers) as r:
            html = await r.text()
            # Resolve the form action against the page we actually landed on
            # (the request may have been redirected, e.g. apex -> www).
            default_url = str(r.url)
        soup = BeautifulSoup(html, "html.parser")
        form = soup.find("form")
        if not form:
            return False
        formfields = {i.get("name"): i.get("value", "") for i in form.find_all("input") if i.get("name")}
        data = {
            "__VIEWSTATE": formfields.get("__VIEWSTATE", ""),
            "__VIEWSTATEGENERATOR": formfields.get("__VIEWSTATEGENERATOR", ""),
            "__EVENTVALIDATION": formfields.get("__EVENTVALIDATION", ""),
            "btnEnglish": "English",
        }
        post_headers = {**headers, "Content-Type": "application/x-www-form-urlencoded", "Referer": default_url}
        action = form.get("action") or default_url
        post_url = urljoin(default_url, action)
        async with self.session.post(post_url, data=data, headers=post_headers, allow_redirects=True) as r2:
            return r2.status in (200, 302)

    async def login(self, username: str, password: str) -> bool:
        login_url = f"{BASE}/auth/weblogin.aspx"
        headers = {"User-Agent": "Mozilla/5.0", "Referer": login_url, "Origin": BASE}
        async with self.session.get(login_url, headers=headers) as r:
            html = await r.text()
            # Resolve the form action against the final URL after redirects.
            login_url = str(r.url)
        soup = BeautifulSoup(html, "html.parser")
        form = soup.find("form")
        if not form:
            return False

        data = {i.get("name"): i.get("value", "") for i in form.find_all("input") if i.get("name")}
        # Known names with fallbacks
        user_in = "ctl00$contentPlaceHolder$txtUsername"
        pass_in = "ctl00$contentPlaceHolder$txtPassword"
        if user_in in data:
            data[user_in] = username
        else:
            u = form.select_one('input[type="text"], input[type="email"]')
            if u and u.get("name"):
                data[u["name"]] = username
        if pass_in in data:
            data[pass_in] = password
        else:
            p = form.select_one('input[type="password"]')
            if p and p.get("name"):
                data[p["name"]] = password
        if "ctl00$contentPlaceHolder$btnLogin" in data:
            data["ctl00$contentPlaceHolder$btnLogin"] = data.get("ctl00$contentPlaceHolder$btnLogin", "Login")
        else:
            btn = form.select_one('input[type="submit"], button[type="submit"]')
            if btn and btn.get("name"):
                data[btn["name"]] = btn.get("value", "Login")
        if "ctl00$contentPlaceHolder$hdnCaptchaText" in data:
            data["ctl00$contentPlaceHolder$hdnCaptchaText"] = data.get(
                "ctl00$contentPlaceHolder$hdnCaptchaText",
                "BotDetect CAPTCHA ASP.NET Form Validation",
            )
        for k in ("ctl00$txtSearchMobile", "ctl00$txtSearch"):
            if k in data:
                data[k] = ""

        post_headers = {**headers, "Content-Type": "application/x-www-form-urlencoded"}
        action = form.get("action") or login_url
        post_url = urljoin(login_url, action)
        async with self.session.post(post_url, data=data, headers=post_headers, allow_redirects=True) as r2:
            html2 = await r2.text()
            if "weblogin.aspx" in str(r2.url).lower() or "Cookies required" in html2:
                _LOGGER.debug("NB Power login failed; landed on %s", r2.url)
                return False
            return True

    # ---- Token & account/meter discovery ----
    async def get_account_token(self) -> Optional[str]:
        url = f"{BASE}/Customer/AccountSummaryView.aspx"
        async with self.session.get(url) as r:
            html = await r.text()
        soup = BeautifulSoup(html, "html.parser")
        form = soup.find("form")
        if not form:
            return None
        fields = {i.get("name"): i.get("value", "") for i in form.find_all("input") if i.get("name")}
        return fields.get("ctl00$contentPlaceHolder$ucConsumptionGraph$accountSEWToken")

    async def verify_token(self, token: str) -> Optional[dict]:
        url = f"{WIDGET_API}/Token/VerifyToken"
        headers = {"Origin": BASE, "Referer": f"{BASE}/Customer/AccountSummaryView.aspx", "User-Agent": "Mozilla/5.0",
                   "Content-Type": "application/json"}
        async with self.session.post(url, json={"Token": token}, headers=headers) as r:
            txt = await r.text()
            try:
                return json.loads(txt)
            except json.JSONDecodeError:
                return {"raw": txt, "status": r.status}

    async def meter_info(self, token: str, account_number: str, utility_account_number: str) -> Optional[dict]:
        url = f"{WIDGET_API}/Usage/GetMultiMeter"
        headers = {"Origin": BASE, "Referer": f"{BASE}/", "User-Agent": "Mozilla/5.0",
                   "Content-Type": "application/json", "Token": token}
        payload = {"Token": token, "AccountNumber": account_number,
                   "UtilityAccountNumber": utility_account_number, "MeterType": "E"}
        async with self.session.post(url, json=payload, headers=headers) as r:
            txt = await r.text()
            try:
                return json.loads(txt)
            except json.JSONDecodeError:
                return {"raw": txt, "status": r.status}

    # ---- Usage (parametric) ----
    async def get_usage_data(
        self,
        token: str,
        account_number: str,
        utility_account_number: str,
        meter_number: str,
        *,
        mode: str = "M",   # H/D/M/S
        rtype: str = "K",  # K or D
        date_from: Optional[date] = None,
        date_to: Optional[date] = None,
    ) -> Dict[str, Any]:
        """Call GetUsageGeneration and return {"result", "data", "raw"}.

        Only hourly mode uses the dates: the API reads them from ``strdate``
        and ``enddate``, and only when written out as "December 9, 2026";
        any other format quietly returns no rows. Daily mode always returns
        the current billing window and monthly mode the full cycle history,
        whatever dates are sent.

        Raises RuntimeError when the response is not a successful usage
        payload (for example an expired token), so that an error is never
        mistaken for "no data".
        """
        if mode not in VALID_MODES:
            raise ValueError(f"mode must be one of {sorted(VALID_MODES)}")
        rtype = (rtype or "K").upper()
        if rtype not in VALID_TYPES:
            raise ValueError(f"type must be one of {sorted(VALID_TYPES)}")

        url = f"{WIDGET_API}/Usage/GetUsageGeneration"
        payload = {
            "Type": rtype,
            "Mode": mode,
            "strdate": _portal_date(date_from) if mode == "H" and date_from else None,
            "enddate": _portal_date(date_to or date_from) if mode == "H" and date_from else None,
            "date": None,
            "hourlyType": "H",
            "seasonId": "",
            "weatherOverlay": 1,
            "usageyear": "",
            "MeterNumber": meter_number,
            "DateFromDaily": date_from.isoformat() if mode != "H" and date_from else "",
            "DateToDaily": date_to.isoformat() if mode != "H" and date_to else "",
            "IsNetUsage": "false",
            "IsNewUsageApi": "true",
            "usageType": "e",
            "LanguageCode": "EN",
            "Token": token,
            "AccountNumber": account_number,
            "UtilityAccountNumber": utility_account_number,
            "UserType": "Residential",
            "Uom": "kW",
            "RatePlanCategoryName": self._rate_plan or DEFAULT_RATE_PLAN,
        }
        headers = {"Content-Type": "application/json", "Origin": BASE, "Referer": BASE + "/",
                   "User-Agent": "Mozilla/5.0", "Token": token}
        async with self.session.post(url, json=payload, headers=headers) as resp:
            txt = await resp.text()
            if resp.status != 200:
                raise RuntimeError(f"usage HTTP {resp.status}: {txt[:200]}")
        try:
            j = json.loads(txt)
        except json.JSONDecodeError as err:
            raise RuntimeError(f"usage response is not JSON: {txt[:200]}") from err
        result = j.get("result") if isinstance(j, dict) else None
        if (
            not isinstance(result, dict)
            or j.get("status_code") not in (200, None)
            or j.get("responsestatus") not in (1, None)
        ):
            raise RuntimeError(
                f"usage request failed: status_code={j.get('status_code')} "
                f"responsestatus={j.get('responsestatus')}"
            )
        data = result.get("Data")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except json.JSONDecodeError:
                data = None
        if not isinstance(data, dict) or not isinstance(
            data.get("objUsageGenerationResultSetTwo"), list
        ):
            raise RuntimeError(f"usage response has no usage data: {result.get('Message')!r}")
        return {"result": result, "data": data, "raw": j}

    async def _usage(self, mode: str, date_from: Optional[date] = None, date_to: Optional[date] = None) -> Dict[str, Any]:
        if not all([self._token, self._account_number, self._utility_account_number]):
            raise RuntimeError("Client not bootstrapped")
        return await self.get_usage_data(
            self._token,
            self._account_number,
            self._utility_account_number,
            self._meter_number or "",
            mode=mode,
            rtype="K",
            date_from=date_from,
            date_to=date_to,
        )

    # ---- Normalizers ----
    @staticmethod
    def extract_tentative(payload: dict) -> dict:
        """Pull current-cycle totals and the projection from getTentativeData."""
        data = (payload or {}).get("data") or {}
        arr = data.get("getTentativeData") or []
        if not arr or not isinstance(arr, list) or not isinstance(arr[0], dict):
            return {}
        d = arr[0]
        return {
            "so_far_kwh": _num(d.get("SoFar")),
            "so_far_dollars": _num(d.get("SoFarDollar")),
            # The portal puts the projected kWh in "ProjectedBill";
            # "ExpectedUsage" is always 0.
            "projected_kwh": _num(d.get("ProjectedBill")),
            "projected_dollars": _num(d.get("ProjectedBillDollar")),
            # In monthly mode these are per-cycle kWh figures, not kW.
            "average_cycle_kwh": _num(d.get("Average")),
            "highest_cycle_kwh": _num(d.get("Highest")),
        }

    @staticmethod
    def extract_cycles(payload: dict) -> list[dict[str, Any]]:
        """Return completed billing cycles, oldest first.

        Monthly mode pads the list to 36 entries with all-zero months from
        before the account existed; those are dropped.
        """
        data = (payload or {}).get("data") or {}
        out: list[dict[str, Any]] = []
        for row in data.get("objUsageGenerationResultSetTwo") or []:
            if not isinstance(row, dict):
                continue
            start = _parse_nbp_date(row.get("FromDate"))
            end = _parse_nbp_date(row.get("ToDate"))
            kwh = _num(row.get("Consumption"))
            cost = _num(row.get("Amount"))
            if start is None or end is None or not kwh:
                continue
            out.append(
                {
                    "start": start,
                    "end": end,
                    "days": int(row.get("BillingDays") or (end - start).days + 1),
                    "kwh": kwh,
                    "cost": cost,
                    "avg_temperature_f": _parse_fahrenheit(row.get("Avg_fahrenheit")),
                }
            )
        out.sort(key=lambda c: c["start"])
        return out

    @staticmethod
    def extract_daily(payload: dict) -> list[dict[str, Any]]:
        """Return one dict per day: date, kwh, cost, validation status and temperatures."""
        data = (payload or {}).get("data") or {}
        rows = data.get("objUsageGenerationResultSetTwo")
        if not isinstance(rows, list):
            return []
        out: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            day = _parse_nbp_date(row.get("UsageDate") or row.get("DateOfReading"))
            kwh = _num(row.get("Consumption"))
            if kwh is None:
                kwh = _num(row.get("UsageValue"))
            if day is None or kwh is None:
                continue
            out.append(
                {
                    "date": day,
                    "kwh": kwh,
                    "cost": _num(row.get("Amount")),
                    "status": row.get("ValidationStatus"),
                    "avg_temperature_f": _parse_fahrenheit(row.get("Avg_fahrenheit")),
                    "high_temperature_f": _parse_fahrenheit(row.get("High_fahrenheit")),
                    "low_temperature_f": _parse_fahrenheit(row.get("Low_fahrenheit")),
                }
            )
        out.sort(key=lambda r: r["date"])
        return out

    @staticmethod
    def extract_hourly(payload: dict) -> list[dict[str, Any]]:
        """Return one dict per hour: date, hour (0-23), kwh, cost, status, temperature.

        In hourly rows "High_fahrenheit" holds that hour's outdoor
        temperature; the low and average fields are empty.
        """
        data = (payload or {}).get("data") or {}
        out: list[dict[str, Any]] = []
        for row in data.get("objUsageGenerationResultSetTwo") or []:
            if not isinstance(row, dict):
                continue
            day = _parse_nbp_date(row.get("UsageDate"))
            try:
                hour = int(str(row.get("Hourly") or "").split(":")[0])
            except ValueError:
                continue
            kwh = _num(row.get("Consumption"))
            if kwh is None:
                kwh = _num(row.get("UsageValue"))
            if day is None or kwh is None or not 0 <= hour <= 23:
                continue
            out.append(
                {
                    "date": day,
                    "hour": hour,
                    "kwh": kwh,
                    "cost": _num(row.get("Amount")),
                    "status": row.get("ValidationStatus"),
                    "temperature_f": _parse_fahrenheit(row.get("High_fahrenheit")),
                }
            )
        out.sort(key=lambda r: (r["date"], r["hour"]))
        return out

    # ---- One-shot bootstrap used by the coordinator ----
    async def ensure_bootstrap(
        self,
        username: str,
        password: str,
        *,
        account_number: Optional[str] = None,
        utility_account_number: Optional[str] = None,
        meter_number: Optional[str] = None,
    ) -> None:
        if not await self.prime_session():
            raise RuntimeError("Failed to prime session")
        if not await self.login(username, password):
            raise RuntimeError("Login failed")
        token = await self.get_account_token()
        if not token:
            raise RuntimeError("Token not found in account page")
        self._token = token
        if account_number and utility_account_number:
            self._account_number = account_number
            self._utility_account_number = utility_account_number
        else:
            v = await self.verify_token(token)
            result = (v or {}).get("result", {})
            data = result.get("Data", {}) if isinstance(result, dict) else {}
            self._account_number = data.get("AccountNumber")
            self._utility_account_number = data.get("UtilityAccountNumber")
            if not (self._account_number and self._utility_account_number):
                raise RuntimeError("Missing account identifiers from VerifyToken")
        if meter_number is not None:
            self._meter_number = meter_number
        # The meter lookup also gives the account's rate plan, which usage
        # requests send. It is not stored with the entry, so it is fetched on
        # every login; on failure the requests fall back to the default plan.
        try:
            m = await self.meter_info(token, self._account_number, self._utility_account_number)
            md = (m or {}).get("result", {}).get("MeterDetails") or []
            if isinstance(md, list) and md:
                if not self._meter_number:
                    self._meter_number = md[0].get("MeterNumber") or ""
                self._rate_plan = md[0].get("RateName") or None
        except (aiohttp.ClientError, AttributeError) as err:
            _LOGGER.debug("NB Power meter lookup failed: %s", err)
        if self._meter_number is None:
            self._meter_number = ""

    async def fetch_summary(self) -> dict:
        """Current-cycle totals and projection, plus the completed cycle history."""
        payload = await self._usage("M")
        return {**self.extract_tentative(payload), "cycles": self.extract_cycles(payload)}

    async def fetch_daily(self) -> list[dict[str, Any]]:
        """Per-day usage for the current billing window (the API picks the window)."""
        return self.extract_daily(await self._usage("D"))

    async def fetch_hourly(self, start: date, end: date) -> list[dict[str, Any]]:
        """Per-hour usage from ``start`` to ``end`` inclusive. Keep ranges to a
        month or two: 62 days in one request has been seen to work."""
        return self.extract_hourly(await self._usage("H", start, end))
