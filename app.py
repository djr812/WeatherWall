import asyncio
import calendar
import html
import json
import math
import os
import secrets
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, quote
from zoneinfo import ZoneInfo

import httpx
import pymysql
from astral import LocationInfo, moon
from astral.sun import sun
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

load_dotenv()

import admin_diagnostics
import admin_health
import hk1000_watchdog
import home_auth
import home_mail

home_auth.init_db()

DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_NAME = os.getenv("DB_NAME", "weewx")
DB_USER = os.getenv("DB_USER", "weatherwall")
DB_PASS = os.getenv("DB_PASS", "")
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Australia/Brisbane"))
STATION_LAT = float(os.getenv("STATION_LAT", "-27.4028"))
STATION_LON = float(os.getenv("STATION_LON", "152.9282"))
STATION_LOCATION = LocationInfo(
    "Ferny Grove",
    "Australia",
    "Australia/Brisbane",
    STATION_LAT,
    STATION_LON,
)

CAM_NIGHT_PLACEHOLDER = Path(__file__).resolve().parent / "static" / "cam-night.svg"
CAM_SOLAR_BUFFER = timedelta(minutes=15)

CAM_IMAGE_DIR = os.path.expanduser(os.getenv("CAM_IMAGE_DIR", ""))
TIMELAPSE_VIDEO_PATH = os.path.expanduser(os.getenv("TIMELAPSE_VIDEO_PATH", ""))

WEATHERAPI_KEY = os.getenv("WEATHERAPI_KEY", "").strip()

CAPITALS_CACHE_TTL = int(os.getenv("CAPITALS_CACHE_TTL", "900"))
CAPITALS_CACHE_FILE = Path("/tmp/weatherwall_capitals_cache.json")

RECORDS_CACHE_TTL = int(os.getenv("RECORDS_CACHE_TTL", "600"))
RECORDS_CACHE_DIR = Path("/tmp")

OUTTEMP_VALID_SINCE = os.getenv("OUTTEMP_VALID_SINCE", "").strip()
try:
    _outtemp_since_dt = (
        datetime.strptime(OUTTEMP_VALID_SINCE, "%Y-%m-%d").replace(tzinfo=TIMEZONE)
        if OUTTEMP_VALID_SINCE
        else None
    )
except ValueError:
    _outtemp_since_dt = None
OUTTEMP_VALID_SINCE_EPOCH = int(_outtemp_since_dt.timestamp()) if _outtemp_since_dt else None
OUTTEMP_VALID_SINCE_DATE = _outtemp_since_dt.date() if _outtemp_since_dt else None

FORECAST_CACHE_TTL = int(os.getenv("FORECAST_CACHE_TTL", "1800"))
FORECAST_CACHE_FILE = Path("/tmp/weatherwall_forecast_cache.json")

BOM_WARNINGS_RSS_URL = os.getenv(
    "BOM_WARNINGS_RSS_URL",
    "https://www.bom.gov.au/fwo/IDZ00056.warnings_qld.xml",
)
WARNINGS_CACHE_TTL = int(os.getenv("WARNINGS_CACHE_TTL", "600"))
WARNINGS_CACHE_FILE = Path("/tmp/weatherwall_warnings_cache.json")

BOM_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

SEQ_KEYWORDS = (
    "brisbane",
    "south east",
    "southeast",
    "moreton",
    "ferny grove",
    "kedron",
    "pine river",
    "somerset",
    "lockyer",
    "ipswich",
    "logan",
    "redland",
    "gold coast",
    "sunshine coast",
    "caboolture",
    "bremer",
    "warrill",
)

STATEWIDE_ALERT_TYPES = (
    "heatwave",
    "tsunami",
    "tropical cyclone",
    "fire weather",
)

IGNORE_WARNING_KEYWORDS = (
    "cancellation",
    "cancelled",
    "final flood",
    "marine wind",
    "coastal waters",
    "sheep graziers",
)

WMO_WEATHER_MAP = {
    0: ("Clear", "clear"),
    1: ("Mostly Clear", "mostly-clear"),
    2: ("Partly Cloudy", "partly-cloudy"),
    3: ("Overcast", "cloudy"),
    45: ("Fog", "fog"),
    48: ("Rime Fog", "fog"),
    51: ("Light Drizzle", "drizzle"),
    53: ("Drizzle", "drizzle"),
    55: ("Heavy Drizzle", "drizzle"),
    56: ("Freezing Drizzle", "drizzle"),
    57: ("Freezing Drizzle", "drizzle"),
    61: ("Light Rain", "rain"),
    63: ("Rain", "rain"),
    65: ("Heavy Rain", "rain"),
    66: ("Freezing Rain", "rain"),
    67: ("Heavy Freezing Rain", "rain"),
    71: ("Light Snow", "snow"),
    73: ("Snow", "snow"),
    75: ("Heavy Snow", "snow"),
    77: ("Snow Grains", "snow"),
    80: ("Light Showers", "showers"),
    81: ("Showers", "showers"),
    82: ("Heavy Showers", "showers"),
    85: ("Snow Showers", "snow"),
    86: ("Heavy Snow Showers", "snow"),
    95: ("Thunderstorm", "storm"),
    96: ("Storm & Hail", "storm"),
    99: ("Severe Storm", "storm"),
}

AQ_CO2_COL = "co2"
AQ_PM10_COL = "pm10_0"
AQ_PM25_COL = os.getenv("AQ_PM25_COL", "pm2_5")

RAIN_CACHE_TTL = int(os.getenv("RAIN_CACHE_TTL", "300"))
RAIN_CACHE_FILE = Path("/tmp/weatherwall_rain_cache.json")
RAIN_DAY_THRESHOLD_MM = float(os.getenv("RAIN_DAY_THRESHOLD_MM", "0.2"))

ON_THIS_DAY_CACHE_TTL = int(os.getenv("ON_THIS_DAY_CACHE_TTL", "300"))
ON_THIS_DAY_CACHE_FILE = Path("/tmp/weatherwall_on_this_day_cache.json")

CLIMATE_MATRIX_CACHE_TTL = int(os.getenv("CLIMATE_MATRIX_CACHE_TTL", "900"))
CLIMATE_MATRIX_CACHE_FILE = Path("/tmp/weatherwall_climate_matrix_cache.json")

PRESSURE_TRACKER_CACHE_TTL = int(os.getenv("PRESSURE_TRACKER_CACHE_TTL", "300"))
PRESSURE_TRACKER_CACHE_FILE = Path("/tmp/weatherwall_pressure_tracker_cache.json")

SOLAR_LEDGER_CACHE_TTL = int(os.getenv("SOLAR_LEDGER_CACHE_TTL", "300"))
SOLAR_LEDGER_CACHE_FILE = Path("/tmp/weatherwall_solar_ledger_cache.json")

SOLAR_FORECAST_CACHE_TTL = int(os.getenv("SOLAR_FORECAST_CACHE_TTL", "1800"))
SOLAR_FORECAST_CACHE_FILE = Path("/tmp/weatherwall_solar_forecast_cache.json")
SOLAR_INVERTER_MAX_KW = float(os.getenv("SOLAR_INVERTER_MAX_KW", "0"))
SOLAR_IGNORE_STANDBY_WARNINGS: set[int] = {
    int(code.strip())
    for code in os.getenv("SOLAR_IGNORE_STANDBY_WARNINGS", "122,123,129").split(",")
    if code.strip().isdigit()
}
SOLAR_IGNORE_WARN_MAX_PV_W = int(os.getenv("SOLAR_IGNORE_WARN_MAX_PV_W", "60"))

CREEK_CACHE_TTL = int(os.getenv("CREEK_CACHE_TTL", "600"))
CREEK_CACHE_FILE = Path("/tmp/weatherwall_creek_cache.json")
CREEK_META_CACHE_TTL = 86400
CREEK_META_CACHE_FILE = Path("/tmp/weatherwall_creek_meta_cache.json")

BCC_META_URL = (
    "https://data.brisbane.qld.gov.au/api/explore/v2.1/catalog/datasets/"
    "telemetry-sensors-rainfall-and-stream-heights-metadata/records"
)
BCC_OBS_URL = (
    "https://data.brisbane.qld.gov.au/api/explore/v2.1/catalog/datasets/"
    "telemetry-sensors-rainfall-and-stream-heights-observations/exports/json"
)

KEDRON_GAUGES = [
    {
        "key": "mitchelton",
        "name": "Osborne Rd, Mitchelton",
        "subtitle": "Upper Kedron Brook · Closest to Ferny Grove",
        "location_id": "540111",
        "fallback_sensor_id": "E1540",
        "name_match": "osborne rd",
        "base_m": 29.8,
        "minor_m": 33.5,
        "moderate_m": 35.0,
        "major_m": 36.0,
    },
    {
        "key": "gordon_park",
        "name": "McCord St, Gordon Park",
        "subtitle": "Mid Kedron Brook · Downstream",
        "location_id": "540478",
        "fallback_sensor_id": None,
        "name_match": "mccord st",
        "base_m": 7.3,
        "minor_m": 10.5,
        "moderate_m": 11.5,
        "major_m": 12.5,
    },
]

CORRIDOR_CAM_CACHE_TTL = 30
CORRIDOR_CAM_CACHE_DIR = Path("/tmp")

KEDRON_CORRIDOR_CAMS = [
    {
        "id": "134",
        "label": "Everton Park (South Pine)",
        "title": "Everton Park — South Pine Rd & Stafford Rd (North)",
        "direction": "North",
        "href": "https://cameras.qldtraffic.qld.gov.au/Metropolitan/MRMETRO-1217.jpg",
    },
    {
        "id": "128",
        "label": "Everton Park (Old Northern)",
        "title": "Everton Park — Old Northern Rd & Rogers Pde (North)",
        "direction": "North",
        "href": "https://cameras.qldtraffic.qld.gov.au/Metropolitan/MRMETRO-1225.jpg",
    },
    {
        "id": "87",
        "label": "Enoggera (Samford Rd)",
        "title": "Enoggera — Samford Rd & Wardell St (West)",
        "direction": "West",
        "href": "https://cameras.qldtraffic.qld.gov.au/Metropolitan/MRMETRO-1456.jpg",
    },
    {
        "id": "35",
        "label": "Kedron (Gympie Rd)",
        "title": "Kedron — Gympie Rd & Leckie Rd (South)",
        "direction": "South",
        "href": "https://cameras.qldtraffic.qld.gov.au/Metropolitan/Gympie_Stafford_Rd_Sth.jpg",
    },
    {
        "id": "138",
        "label": "Chermside (Gympie Rd)",
        "title": "Chermside — Gympie Rd & Webster Rd (Southeast)",
        "direction": "SouthEast",
        "href": "https://cameras.qldtraffic.qld.gov.au/Metropolitan/MRMETRO-1213.jpg",
    },
]

FIRE_CACHE_TTL = int(os.getenv("FIRE_CACHE_TTL", "600"))
FIRE_CACHE_FILE = Path("/tmp/weatherwall_fire_cache.json")
BOM_LOCATION_GEOHASH = os.getenv("BOM_LOCATION_GEOHASH", "r7hspg")
BOM_DAILY_URL = f"https://api.weather.bom.gov.au/v1/locations/{BOM_LOCATION_GEOHASH}/forecasts/daily"
QFD_INCIDENTS_URL = (
    "https://publiccontent.gis.psba.qld.gov.au/content/Feeds/"
    "BushfireCurrentIncidents/bushfireAlert.json"
)
QFD_MAP_URL = "https://www.fire.qld.gov.au/Current-Incidents"
FIRE_RADIUS_KM = float(os.getenv("FIRE_RADIUS_KM", "25.0"))

STORM_EVENT_CACHE_TTL = int(os.getenv("STORM_EVENT_CACHE_TTL", "60"))
STORM_EVENT_CACHE_FILE = Path("/tmp/weatherwall_storm_event_cache.json")
STORM_EVENT_GAP_HOURS = float(os.getenv("STORM_EVENT_GAP_HOURS", "3.0"))
STORM_EVENT_LOOKBACK_DAYS = int(os.getenv("STORM_EVENT_LOOKBACK_DAYS", "14"))
STORM_EVENT_MIN_MM = float(os.getenv("STORM_EVENT_MIN_MM", "0.2"))

LIGHTNING_CACHE_TTL = int(os.getenv("LIGHTNING_CACHE_TTL", "60"))
LIGHTNING_CACHE_FILE = Path("/tmp/weatherwall_lightning_cache.json")
LIGHTNING_WINDOW_HOURS = 3
LIGHTNING_OVERHEAD_KM = float(os.getenv("LIGHTNING_OVERHEAD_KM", "10.0"))
LIGHTNING_NEAR_KM = float(os.getenv("LIGHTNING_NEAR_KM", "25.0"))
LIGHTNING_BANNER_KM = float(os.getenv("LIGHTNING_BANNER_KM", "15.0"))
LIGHTNING_ALL_CLEAR_MIN = int(os.getenv("LIGHTNING_ALL_CLEAR_MIN", "30"))

AFDRS_RATINGS = {
    "no rating": {"code": "none", "label": "No Rating", "action": "No proactive action required", "rank": 0},
    "moderate": {"code": "moderate", "label": "Moderate", "action": "Plan and prepare", "rank": 1},
    "high": {"code": "high", "label": "High", "action": "Be ready to act", "rank": 2},
    "extreme": {"code": "extreme", "label": "Extreme", "action": "Take action now to protect life and property", "rank": 3},
    "catastrophic": {"code": "catastrophic", "label": "Catastrophic", "action": "For your survival, leave bushfire risk areas", "rank": 4},
}

LUX_TO_WM2 = 126.7

LIGHTNING_DIST_COL = "lightning_distance"
LIGHTNING_COUNT_COL = "lightning_strike_count"

AUSTRALIAN_CAPITALS = [
    {"name": "Brisbane", "state": "QLD", "query": "Brisbane,Queensland,Australia"},
    {"name": "Sydney", "state": "NSW", "query": "Sydney,New South Wales,Australia"},
    {"name": "Melbourne", "state": "VIC", "query": "Melbourne,Victoria,Australia"},
    {"name": "Canberra", "state": "ACT", "query": "Canberra,Australian Capital Territory,Australia"},
    {"name": "Adelaide", "state": "SA", "query": "Adelaide,South Australia,Australia"},
    {"name": "Perth", "state": "WA", "query": "Perth,Western Australia,Australia"},
    {"name": "Hobart", "state": "TAS", "query": "Hobart,Tasmania,Australia"},
    {"name": "Darwin", "state": "NT", "query": "Darwin,Northern Territory,Australia"},
]

COMPASS_16 = [
    "N", "NNE", "NE", "ENE",
    "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW",
    "W", "WNW", "NW", "NNW",
]

CONDITION_CACHE_FILE = Path("/tmp/weatherwall_condition.json")
CONDITION_CACHE_TTL = 600

app = FastAPI(title="Weather Wall API")


class _HomeLoginRequired(Exception):
    def __init__(self, next_url: str = "/home"):
        self.next_url = next_url


@app.exception_handler(_HomeLoginRequired)
async def _home_login_required_handler(_request: Request, exc: _HomeLoginRequired):
    next_q = quote(exc.next_url, safe="/?=&")
    return RedirectResponse(url=f"/home/login?next={next_q}", status_code=status.HTTP_303_SEE_OTHER)


def _condition_code_to_emoji(code: int | None, is_day: bool) -> str:
    if code == 1000:
        return "☀️" if is_day else "🌙"
    if code == 1003:
        return "⛅" if is_day else "☁️"
    if code in (1006, 1009):
        return "☁️"
    if code in (1030, 1135, 1147):
        return "🌫️"
    if code in (1087, 1273, 1276, 1279, 1282):
        return "⛈️"
    if code in (1063, 1150, 1153, 1180, 1183, 1240):
        return "🌦️" if is_day else "🌧️"
    if code in (1168, 1171, 1186, 1189, 1192, 1195, 1198, 1201, 1243, 1246):
        return "🌧️"
    if code in (1237, 1261, 1264):
        return "🌨️"
    if code in (1066, 1069, 1072, 1114, 1117, 1204, 1207, 1210, 1213,
                1216, 1219, 1222, 1225, 1249, 1252, 1255, 1258):
        return "❄️"
    return "☀️" if is_day else "🌙"


def _fetch_current_condition() -> dict | None:
    now_ts = time.time()
    if CONDITION_CACHE_FILE.exists():
        try:
            cached = json.loads(CONDITION_CACHE_FILE.read_text())
            if now_ts - cached.get("_ts", 0) < CONDITION_CACHE_TTL:
                return cached.get("condition")
        except Exception:
            pass

    if not WEATHERAPI_KEY:
        return None

    try:
        resp = httpx.get(
            "https://api.weatherapi.com/v1/current.json",
            params={
                "key": WEATHERAPI_KEY,
                "q": f"{STATION_LAT},{STATION_LON}",
                "aqi": "no",
            },
            timeout=8.0,
        )
        resp.raise_for_status()
        cur_data = resp.json().get("current", {})
        cond = cur_data.get("condition", {})
        code = cond.get("code")
        is_day = bool(cur_data.get("is_day", 1))
        text = (cond.get("text") or "").strip()
        icon = cond.get("icon") or ""
        if icon.startswith("//"):
            icon = f"https:{icon}"

        if not text:
            return None

        result = {
            "text": text,
            "code": code,
            "is_day": is_day,
            "emoji": _condition_code_to_emoji(code, is_day),
            "icon": icon,
        }
        CONDITION_CACHE_FILE.write_text(json.dumps({"_ts": now_ts, "condition": result}))
        return result
    except Exception:
        if CONDITION_CACHE_FILE.exists():
            try:
                return json.loads(CONDITION_CACHE_FILE.read_text()).get("condition")
            except Exception:
                pass
        return None

def _resolve_current_condition(
    rain_rate_mmh: float | None,
    latest_rain_mm: float | None,
    lgt_age_min: int | None,
    lgt_dist_km: float | None,
    obs_age_min: int = 0,
) -> dict | None:
    base = _fetch_current_condition()
    is_day = base["is_day"] if base else (6 <= datetime.now(TIMEZONE).hour < 18)
    api_text = base["text"] if base else None

    rate = float(rain_rate_mmh) if rain_rate_mmh is not None else 0.0
    tip = float(latest_rain_mm) if latest_rain_mm is not None else 0.0
    is_fresh = obs_age_min <= 15
    is_raining = is_fresh and (rate > 0 or tip > 0)

    has_storm = (
        lgt_age_min is not None
        and lgt_age_min <= 15
        and (lgt_dist_km is None or float(lgt_dist_km) <= 20.0)
    )

    override = None
    if has_storm and is_raining:
        label = "Heavy Thunderstorm" if rate > 10.0 else "Thunderstorm"
        dist_note = f", lightning {round(float(lgt_dist_km))} km" if lgt_dist_km is not None else ""
        override = {
            "text": label,
            "emoji": "⛈️",
            "reason": f"Live station ({rate:.1f} mm/h{dist_note})",
        }
    elif has_storm:
        dist_note = (
            f"{round(float(lgt_dist_km))} km away, {lgt_age_min}m ago"
            if lgt_dist_km is not None
            else f"{lgt_age_min}m ago"
        )
        override = {
            "text": "Storm Nearby",
            "emoji": "⛈️",
            "reason": f"Live lightning sensor ({dist_note})",
        }
    elif is_raining:
        if rate > 10.0:
            override = {
                "text": "Heavy Rain",
                "emoji": "🌧️",
                "reason": f"Live rain gauge ({rate:.1f} mm/h)",
            }
        elif rate >= 2.5:
            override = {
                "text": "Raining",
                "emoji": "🌧️",
                "reason": f"Live rain gauge ({rate:.1f} mm/h)",
            }
        else:
            rate_note = f"{rate:.1f} mm/h" if rate > 0 else f"{tip:.1f} mm in last 5m"
            override = {
                "text": "Light Rain",
                "emoji": "🌦️" if is_day else "🌧️",
                "reason": f"Live rain gauge ({rate_note})",
            }

    if override:
        detail = override["reason"]
        if api_text:
            detail += f" — WeatherAPI: {api_text}"
        return {
            "text": override["text"],
            "code": base["code"] if base else None,
            "is_day": is_day,
            "emoji": override["emoji"],
            "icon": base["icon"] if base else "",
            "source": "station",
            "detail": detail,
        }

    if base:
        return {
            **base,
            "source": "weatherapi",
            "detail": f"WeatherAPI: {base['text']}",
        }
    return None

class _HomePasswordChangeRequired(Exception):
    pass


def _sanitize_next_url(next_url: str | None) -> str:
    raw = (next_url or "").strip()
    if not raw or not raw.startswith("/home") or raw.startswith("//"):
        return "/home"
    if raw.startswith((
        "/home/login",
        "/home/logout",
        "/home/forgot-password",
        "/home/reset-password",
    )):
        return "/home"
    return raw


def _is_https_request(request: Request) -> bool:
    xfp = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    if xfp:
        return xfp == "https"
    return request.url.scheme == "https"


def _verify_home_credentials(username: str, password: str) -> str | None:
    if not home_auth.has_any_users():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No /home accounts configured in home_auth.db (create one via home_auth.py --create-user)",
        )
    return home_auth.authenticate_user(username, password)


def require_home_auth(request: Request) -> str:
    if not home_auth.has_any_users():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="No /home accounts configured in home_auth.db (create one via home_auth.py --create-user)",
        )

    raw_token = request.cookies.get(home_auth.HOME_SESSION_COOKIE_NAME)
    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    session = home_auth.validate_session(raw_token, ip_address=client_ip, touch=True)

    if session is None:
        if request.url.path.startswith("/api/"):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
            )
        next_target = request.url.path
        if request.url.query:
            next_target = f"{next_target}?{request.url.query}"
        raise _HomeLoginRequired(_sanitize_next_url(next_target))

    request.state.home_session = session
    request.state.home_raw_token = raw_token

    if session.get("must_change_password") and request.url.path != "/home/password":
        if request.url.path.startswith("/api/"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Password change required before accessing this resource.",
            )
        raise _HomePasswordChangeRequired()

    return session["username"]


def require_home_admin(user: str = Depends(require_home_auth)) -> str:
    if not home_auth.is_admin_user(user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user


def _calc_dewpoint_c(temp_c: float | None, rh: float | None) -> float | None:
    if temp_c is None or rh is None or rh <= 0:
        return None
    a, b = 17.625, 243.04
    gamma = math.log(rh / 100.0) + (a * temp_c) / (b + temp_c)
    return round((b * gamma) / (a - gamma), 1)


def _eval_battery(name: str, kind: str, raw_val) -> dict:
    if raw_val is None:
        return {
            "name": name,
            "kind": kind,
            "state": "unknown",
            "badge": "No Data",
            "reading": "--",
            "detail": "Waiting for sensor telemetry",
            "pct": None,
        }

    val = float(raw_val)

    if kind == "voltage":
        if val >= 3.7:
            state, badge, detail = "ok", "Healthy", "Normal operating voltage"
        elif val >= 3.5:
            state, badge, detail = "warn", "Low", "Check power or backup battery"
        else:
            state, badge, detail = "crit", "Critical", "Battery critically low"
        pct = max(0, min(100, int(round((val - 3.3) / (4.3 - 3.3) * 100))))
        return {
            "name": name,
            "kind": kind,
            "state": state,
            "badge": badge,
            "reading": f"{val:.2f} V",
            "detail": detail,
            "pct": pct,
        }

    if kind == "binary":
        if int(round(val)) == 0:
            return {
                "name": name,
                "kind": kind,
                "state": "ok",
                "badge": "OK",
                "reading": "Normal",
                "detail": "Battery level good",
                "pct": 100,
            }
        return {
            "name": name,
            "kind": kind,
            "state": "crit",
            "badge": "Replace",
            "reading": "Low",
            "detail": "Low battery alert active",
            "pct": 15,
        }

    # 0–5 bar scale where 6 = DC / USB powered
    bars = int(round(val))
    if bars >= 6:
        return {
            "name": name,
            "kind": kind,
            "state": "dc",
            "badge": "USB / DC",
            "reading": "External Power",
            "detail": "Running on external power",
            "pct": 100,
        }
    if bars >= 3:
        state, badge, detail = "ok", "OK", f"{bars} of 5 bars remaining"
    elif bars == 2:
        state, badge, detail = "warn", "Low", "Plan battery replacement soon"
    else:
        state, badge, detail = "crit", "Replace", "Battery nearly depleted"

    return {
        "name": name,
        "kind": kind,
        "state": state,
        "badge": badge,
        "reading": f"{bars}/5 bars",
        "detail": detail,
        "pct": max(0, min(100, bars * 20)),
    }

def _build_ventilation_advisor(
    out_temp: float | None,
    out_hum: float | None,
    out_dew: float | None,
    in_temp: float | None,
    in_dew: float | None,
    bar_temp: float | None,
    bar_dew: float | None,
    rain_rate: float | None,
    latest_rain: float | None,
) -> dict:
    if out_temp is None or in_temp is None:
        return {
            "state": "unknown",
            "badge": "Waiting",
            "headline": "Waiting for live indoor & outdoor telemetry",
            "detail": "Need both outdoor and indoor sensors to evaluate ventilation.",
        }

    dt_in = round(out_temp - in_temp, 1)
    ddp_in = (
        round(out_dew - in_dew, 1)
        if (out_dew is not None and in_dew is not None)
        else None
    )
    dt_bar = round(out_temp - bar_temp, 1) if bar_temp is not None else None

    rate = float(rain_rate) if rain_rate is not None else 0.0
    tip = float(latest_rain) if latest_rain is not None else 0.0
    is_raining = rate > 0.0 or tip > 0.0

    dp_str = f"{out_dew:.1f}°C" if out_dew is not None else "--"
    out_summary = f"Outdoor {out_temp:.1f}°C (DP {dp_str})"

    bar_note = ""
    if dt_bar is not None and abs(dt_bar - dt_in) >= 1.5:
        if dt_bar <= -1.5:
            bar_note = f" · Bar Area is {abs(dt_bar):.1f}°C warmer than outside"
        elif dt_bar >= 1.5:
            bar_note = f" · Bar Area is {dt_bar:.1f}°C cooler than outside"

    # 1. Active rain overrides ventilation
    if is_raining:
        rain_txt = f"{rate:.1f} mm/h" if rate > 0 else "recent rain"
        return {
            "state": "warn" if rate < 5.0 else "crit",
            "badge": "Keep Closed",
            "headline": "Keep closed — raining outside",
            "detail": f"Active rain ({rain_txt}) · {out_summary}{bar_note}",
        }

    # 2. High subtropical dew point outdoors
    if out_dew is not None and out_dew >= 20.0 and (ddp_in is None or ddp_in > -1.0):
        is_hot = dt_in >= 1.0
        detail = (
            f"{out_summary} vs Inside DP {in_dew:.1f}°C{bar_note}"
            if in_dew is not None
            else f"{out_summary}{bar_note}"
        )
        return {
            "state": "crit" if (out_dew >= 22.0 or dt_in >= 2.0) else "warn",
            "badge": "Keep Closed",
            "headline": "Keep closed — hot & muggy outside" if is_hot else "Keep closed — muggy outside",
            "detail": detail,
        }

    # 3. Noticeably hotter outdoors
    if dt_in >= 1.5 and out_temp >= 24.5:
        muggy = out_dew is not None and out_dew >= 18.5
        return {
            "state": "crit" if (dt_in >= 4.0 or out_temp >= 30.0) else "warn",
            "badge": "Keep Closed",
            "headline": "Keep closed — warmer & humid outside" if muggy else "Keep closed — warmer outside",
            "detail": f"Outdoor is {dt_in:.1f}°C warmer than Inside · {out_summary}{bar_note}",
        }

    # 4. Cool indoor conditions (winter mornings/nights)
    if in_temp < 20.0:
        if dt_in <= -1.0:
            return {
                "state": "dc",
                "badge": "Keep Closed",
                "headline": "Keep closed — chilly outside",
                "detail": f"Outdoor is {abs(dt_in):.1f}°C cooler than Inside · {out_summary}{bar_note}",
            }
        if dt_in >= 1.5 and out_temp <= 26.0 and (out_dew is None or out_dew < 18.0):
            return {
                "state": "ok",
                "badge": "Open Up",
                "headline": "Open up — milder & pleasant outside",
                "detail": f"Outdoor is {dt_in:.1f}°C warmer than Inside · {out_summary}{bar_note}",
            }

    # 5. Evening/morning natural cooling & drying
    if in_temp >= 21.0 and dt_in <= -0.8:
        if out_dew is None or out_dew < 18.5 or (ddp_in is not None and ddp_in <= -1.5):
            drier = ddp_in is not None and ddp_in <= -0.8
            headline = (
                "Open up — cooler & drier outside"
                if drier
                else "Open up — cooler & fresh outside"
            )
            dp_diff = f", DP {ddp_in:+.1f}°C" if ddp_in is not None else ""
            return {
                "state": "ok",
                "badge": "Open Up",
                "headline": headline,
                "detail": f"Outdoor is {abs(dt_in):.1f}°C cooler than Inside{dp_diff} · {out_summary}{bar_note}",
            }
        return {
            "state": "warn",
            "badge": "Mixed",
            "headline": "Cooler outside, but humid",
            "detail": f"{abs(dt_in):.1f}°C cooler than Inside, but outdoor DP is {dp_str}{bar_note}",
        }

    # 6. Bar Area warm while Inside is cool/air-conditioned
    if dt_bar is not None and dt_bar <= -1.5 and (bar_temp is not None and bar_temp >= 23.0):
        if out_dew is None or out_dew < 18.5:
            return {
                "state": "ok",
                "badge": "Air Out Bar",
                "headline": "Open Bar Area — cooler & fresh outside",
                "detail": f"Outdoor is {abs(dt_bar):.1f}°C cooler than Bar Area · {out_summary}",
            }

    # 7. Mild, dry outdoor air
    if (out_dew is None or out_dew < 17.5) and 19.0 <= out_temp <= 25.5 and abs(dt_in) < 1.5:
        return {
            "state": "ok",
            "badge": "Fresh Air OK",
            "headline": "Fresh air — mild & comfortable outside",
            "detail": f"{out_summary} · Similar to Inside ({in_temp:.1f}°C){bar_note}",
        }

    return {
        "state": "dc",
        "badge": "Neutral",
        "headline": "Little benefit opening up right now",
        "detail": f"{out_summary} vs Inside {in_temp:.1f}°C{bar_note}",
    }

def _calc_solar_wm2(radiation, luminosity) -> int | None:
    if radiation is not None:
        return int(round(float(radiation)))
    if luminosity is not None:
        return int(round(float(luminosity) / LUX_TO_WM2))
    return None

def _rain_to_mm_exact(val, us_units: int) -> float:
    if val is None:
        return 0.0
    v = float(val)
    if us_units == 1:      # US (inches)
        return v * 25.4
    if us_units == 16:     # METRIC (cm)
        return v * 10.0
    return v               # METRICWX (mm)

def _fmt_day(d) -> str:
    return d.strftime("%d %b %Y").lstrip("0")

def _is_relevant_bom_warning(title: str) -> bool:
    t = title.lower()
    if any(skip in t for skip in IGNORE_WARNING_KEYWORDS):
        return False
    if any(kw in t for kw in SEQ_KEYWORDS):
        return True
    if any(kind in t for kind in STATEWIDE_ALERT_TYPES) and (
        "queensland" in t or "(qld)" in t
    ):
        return True
    return False


def _classify_bom_severity(title: str) -> str:
    t = title.lower()
    severe_terms = (
        "severe thunderstorm",
        "severe weather",
        "tropical cyclone",
        "tsunami",
        "major flood",
        "extreme heatwave",
        "emergency",
        "catastrophic",
    )
    return "severe" if any(term in t for term in severe_terms) else "watch"


def _format_rss_pubdate(raw_date: str | None) -> str:
    if not raw_date:
        return ""
    try:
        dt = parsedate_to_datetime(raw_date).astimezone(TIMEZONE)
        return dt.strftime("%d %b, %I:%M %p").lstrip("0")
    except (TypeError, ValueError):
        return raw_date.strip()

def _wmo_info(code) -> tuple[str, str]:
    if code is None:
        return "Unknown", "cloudy"
    return WMO_WEATHER_MAP.get(int(code), ("Cloudy", "cloudy"))


def _safe_idx(seq, idx):
    if not seq or idx >= len(seq):
        return None
    return seq[idx]

def _cam_night_window(now_local: datetime):
    today_solar = sun(
        STATION_LOCATION.observer,
        date=now_local.date(),
        tzinfo=TIMEZONE,
    )
    cam_start = today_solar["sunrise"] - CAM_SOLAR_BUFFER
    cam_end = today_solar["sunset"] + CAM_SOLAR_BUFFER

    if now_local < cam_start:
        return True, cam_start
    if now_local >= cam_end:
        tomorrow_solar = sun(
            STATION_LOCATION.observer,
            date=(now_local + timedelta(days=1)).date(),
            tzinfo=TIMEZONE,
        )
        return True, tomorrow_solar["sunrise"] - CAM_SOLAR_BUFFER
    return False, None

def _render_night_cam_svg(now_local: datetime, resume_dt: datetime | None) -> Response:
    if resume_dt is None:
        tomorrow_solar = sun(
            STATION_LOCATION.observer,
            date=(now_local + timedelta(days=1)).date(),
            tzinfo=TIMEZONE,
        )
        resume_dt = tomorrow_solar["sunrise"] - CAM_SOLAR_BUFFER

    day_word = "today" if resume_dt.date() == now_local.date() else "tomorrow"
    resume_time = resume_dt.strftime("%I:%M %p").lstrip("0")
    message = f"Live snapshots resume {day_word} at {resume_time}"

    svg_text = CAM_NIGHT_PLACEHOLDER.read_text(encoding="utf-8")
    svg_text = svg_text.replace("{{RESUME_MESSAGE}}", message)

    return Response(
        content=svg_text,
        media_type="image/svg+xml",
        headers={"Cache-Control": "no-store, no-cache"},
    )

def _moon_phase_info(target_date) -> dict:
    phase = float(moon.phase(target_date)) % 28.0
    illumination = int(round((1.0 - math.cos(2.0 * math.pi * (phase / 28.0))) / 2.0 * 100))

    if phase < 1.0 or phase >= 27.0:
        name = "New Moon"
    elif phase < 6.0:
        name = "Waxing Crescent"
    elif phase < 8.0:
        name = "First Quarter"
    elif phase < 13.0:
        name = "Waxing Gibbous"
    elif phase < 15.0:
        name = "Full Moon"
    elif phase < 20.0:
        name = "Waning Gibbous"
    elif phase < 22.0:
        name = "Last Quarter"
    else:
        name = "Waning Crescent"

    return {
        "phase": round(phase, 2),
        "name": name,
        "illumination": illumination,
    }

def round_or_none(val, digits: int = 1):
    if val is None:
        return None
    return round(float(val), digits) if digits > 0 else int(round(float(val)))

def get_db():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASS,
        database=DB_NAME,
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=5,
    )


def to_metric(val, kind: str, us_units: int):
    """Normalize WeeWX archive values to °C, km/h, hPa, and mm."""
    if val is None:
        return None
    val = float(val)

    if kind == "temp":
        return round((val - 32.0) * 5.0 / 9.0, 1) if us_units == 1 else round(val, 1)
    if kind == "pressure":
        return round(val * 33.8639, 1) if us_units == 1 else round(val, 1)
    if kind == "wind":
        if us_units == 1:
            return round(val * 1.60934, 1)
        if us_units == 17:
            return round(val * 3.6, 1)
        return round(val, 1)
    if kind == "rain":
        if us_units == 1:
            return round(val * 25.4, 2)
        if us_units == 16:
            return round(val * 10.0, 2)
        return round(val, 2)
    if kind == "distance":
        return round(val * 1.60934, 1) if us_units == 1 else round(val, 1)
    return round(val, 1)

def _calc_bom_apparent_temp(
    temp_c: float | None,
    humidity_pct: float | None,
    wind_kmh: float | None,
) -> float | None:
    """Australian BOM Steadman Apparent Temperature (shade, °C)."""
    if temp_c is None:
        return None
    if humidity_pct is None:
        return round(float(temp_c), 1)
    ta = float(temp_c)
    rh = max(0.0, min(100.0, float(humidity_pct)))
    wind_ms = max(0.0, float(wind_kmh) / 3.6) if wind_kmh is not None else 0.0
    e = (rh / 100.0) * 6.105 * math.exp((17.27 * ta) / (237.7 + ta))
    at = ta + 0.33 * e - 0.70 * wind_ms - 4.00
    return round(at, 1)

def _calc_wetbulb_c(temp_c: float | None, humidity_pct: float | None) -> float | None:
    """Stull (2011) empirical wet-bulb temperature (°C)."""
    if temp_c is None or humidity_pct is None:
        return None
    ta = float(temp_c)
    rh = max(1.0, min(100.0, float(humidity_pct)))
    tw = (
        ta * math.atan(0.151977 * math.sqrt(rh + 8.313659))
        + math.atan(ta + rh)
        - math.atan(rh - 1.676331)
        + 0.00391838 * (rh ** 1.5) * math.atan(0.023101 * rh)
        - 4.686035
    )
    return round(tw, 1)


def _calc_wbgt_c(
    temp_c: float | None,
    humidity_pct: float | None,
    wind_kmh: float | None,
    solar_wm2: float | None,
) -> float | None:
    """Outdoor Wet Bulb Globe Temperature (°C): 0.7*Tw + 0.2*Tg + 0.1*Ta."""
    if temp_c is None or humidity_pct is None:
        return None
    ta = float(temp_c)
    tw = _calc_wetbulb_c(ta, humidity_pct)
    if tw is None:
        return None

    v_ms = max(0.2, float(wind_kmh) / 3.6) if wind_kmh is not None else 0.5
    rad = max(0.0, float(solar_wm2)) if solar_wm2 is not None else 0.0

    # 150 mm black-globe radiative-convective balance
    t_k = ta + 273.15
    h_r = 4.0 * 0.95 * 5.670374419e-8 * (t_k ** 3)
    h_c = max(5.0, 13.45 * (v_ms ** 0.6))
    t_g = ta + (0.25 * rad) / (h_c + h_r)

    wbgt = 0.7 * tw + 0.2 * t_g + 0.1 * ta
    return round(wbgt, 1)


def _classify_wbgt(wbgt_c: float | None) -> dict:
    """Outdoor heat-stress bands aligned with Australian sport/work guidelines."""
    if wbgt_c is None:
        return {"code": "unknown", "label": "--", "advice": "WBGT heat stress unavailable"}
    v = float(wbgt_c)
    if v < 22.0:
        return {
            "code": "low",
            "label": "Low",
            "advice": "Low heat stress: comfortable for normal outdoor activity",
        }
    if v < 26.0:
        return {
            "code": "moderate",
            "label": "Moderate",
            "advice": "Moderate heat stress: stay hydrated during prolonged outdoor work or sport",
        }
    if v < 28.0:
        return {
            "code": "high",
            "label": "High",
            "advice": "High heat stress: schedule shade and water breaks; pace strenuous effort",
        }
    if v < 31.0:
        return {
            "code": "very-high",
            "label": "Very High",
            "advice": "Very high heat stress: limit strenuous outdoor exertion and take frequent cooling breaks",
        }
    return {
        "code": "extreme",
        "label": "Extreme",
        "advice": "Extreme heat stress: high risk of heat illness; avoid strenuous outdoor activity",
    }

def deg_to_cardinal(deg):
    if deg is None:
        return "--"
    dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return dirs[int((float(deg) + 11.25) // 22.5) % 16]


@app.get("/api/weather")
def get_current_weather():
    now_local = datetime.now(TIMEZONE)
    midnight_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    midnight_epoch = int(midnight_local.timestamp())
    three_hours_ago = int((now_local - timedelta(hours=3)).timestamp())
    one_hour_ago = int((now_local - timedelta(hours=1)).timestamp())
    thirty_days_ago = int((now_local - timedelta(days=30)).timestamp())

    try:
        conn = get_db()
        with conn.cursor() as cur:
            # 1. Most recent archive record
            cur.execute(f"""
                SELECT dateTime, usUnits, outTemp, outHumidity, dewpoint,
                       barometer, windSpeed, windDir, windGust, rainRate, rain,
                       heatindex, windchill, UV, radiation, luminosity,
                       {AQ_CO2_COL} AS co2,
                       {AQ_PM10_COL} AS pm10_0,
                       {AQ_PM25_COL} AS pm2_5
                FROM archive
                ORDER BY dateTime DESC
                LIMIT 1
            """)
            latest = cur.fetchone()
            if not latest:
                raise HTTPException(status_code=404, detail="No WeeWX records found")

            units = latest["usUnits"]

            # 2. Today's extremes and total rainfall
            cur.execute(f"""
                SELECT MIN(outTemp) AS min_temp,
                       MAX(outTemp) AS max_temp,
                       MAX(windGust) AS max_gust,
                       SUM(rain) AS total_rain,
                       MAX({AQ_CO2_COL}) AS max_co2,
                       MAX({AQ_PM25_COL}) AS pm25_max,
                       MAX({AQ_PM10_COL}) AS max_pm10_0,
                       SUM(COALESCE({LIGHTNING_COUNT_COL}, 0)) AS lightning_today,
                       MIN(CASE
                           WHEN {LIGHTNING_COUNT_COL} > 0 AND {LIGHTNING_DIST_COL} > 0
                           THEN {LIGHTNING_DIST_COL}
                       END) AS lightning_closest_today
                FROM archive
                WHERE dateTime >= %s
            """, (midnight_epoch,))
            today = cur.fetchone() or {}

            # 3. Barometer reading ~3 hours ago for pressure trend
            cur.execute("""
                SELECT barometer, usUnits
                FROM archive
                WHERE dateTime <= %s
                ORDER BY dateTime DESC
                LIMIT 1
            """, (three_hours_ago,))
            past = cur.fetchone()

            # 4. Lightning strikes in the last 60 minutes
            cur.execute(f"""
                SELECT SUM(COALESCE({LIGHTNING_COUNT_COL}, 0)) AS strikes_1h
                FROM archive
                WHERE dateTime >= %s
            """, (one_hour_ago,))
            lgt_1h = cur.fetchone() or {}

            # 5. Most recent lightning strike (capped at 30 days to keep queries instant)
            cur.execute(f"""
                SELECT dateTime, usUnits, {LIGHTNING_DIST_COL} AS dist
                FROM archive
                WHERE dateTime >= %s AND {LIGHTNING_COUNT_COL} > 0
                ORDER BY dateTime DESC
                LIMIT 1
            """, (thirty_days_ago,))
            last_strike = cur.fetchone()

            # 6. Today's samples for peak WBGT heat-stress calculation
            cur.execute("""
                SELECT usUnits, outTemp, outHumidity, windSpeed, radiation, luminosity
                FROM archive
                WHERE dateTime >= %s
            """, (midnight_epoch,))
            today_wbgt_rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    temp_c = to_metric(latest["outTemp"], "temp", units)
    wind_kmh = to_metric(latest["windSpeed"], "wind", units)

    # Australian BOM Steadman Apparent Temperature (temp + humidity + wind)
    feels_like = _calc_bom_apparent_temp(temp_c, latest["outHumidity"], wind_kmh)

    solar_now = _calc_solar_wm2(latest["radiation"], latest.get("luminosity"))
    wetbulb_now = _calc_wetbulb_c(temp_c, latest["outHumidity"])
    wbgt_now = _calc_wbgt_c(temp_c, latest["outHumidity"], wind_kmh, solar_now)
    wbgt_status = _classify_wbgt(wbgt_now)

    today_wbgt_vals = []
    for row in today_wbgt_rows:
        ru = row["usUnits"]
        rt = to_metric(row["outTemp"], "temp", ru)
        rw = to_metric(row["windSpeed"], "wind", ru)
        rs = _calc_solar_wm2(row.get("radiation"), row.get("luminosity"))
        rv = _calc_wbgt_c(rt, row["outHumidity"], rw, rs)
        if rv is not None:
            today_wbgt_vals.append(rv)
    wbgt_max = max(today_wbgt_vals) if today_wbgt_vals else wbgt_now

    baro_now = to_metric(latest["barometer"], "pressure", units)
    baro_trend = "Steady"
    baro_delta = 0.0
    if past and past["barometer"] is not None and baro_now is not None:
        baro_past = to_metric(past["barometer"], "pressure", past["usUnits"])
        baro_delta = round(baro_now - baro_past, 1)
        if baro_delta >= 0.8:
            baro_trend = "Rising"
        elif baro_delta <= -0.8:
            baro_trend = "Falling"

    obs_time = datetime.fromtimestamp(latest["dateTime"], tz=TIMEZONE)
    age_minutes = max(0, int((now_local - obs_time).total_seconds() // 60))

    lightning_today = int(round(float(today.get("lightning_today") or 0)))
    lightning_1h = int(round(float(lgt_1h.get("strikes_1h") or 0)))
    lightning_closest_today = to_metric(today.get("lightning_closest_today"), "distance", units)

    lightning_last_dist = None
    lightning_last_time = None
    lightning_last_age_min = None
    if last_strike:
        if last_strike["dist"] is not None and float(last_strike["dist"]) > 0:
            lightning_last_dist = to_metric(last_strike["dist"], "distance", last_strike["usUnits"])
        last_dt = datetime.fromtimestamp(int(last_strike["dateTime"]), tz=TIMEZONE)
        lightning_last_time = last_dt.strftime("%d %b, %I:%M %p")
        lightning_last_age_min = max(0, int((now_local - last_dt).total_seconds() // 60))

    solar_times = sun(
        STATION_LOCATION.observer,
        date=now_local.date(),
        tzinfo=TIMEZONE,
    )
    sunrise_dt = solar_times["sunrise"]
    sunset_dt = solar_times["sunset"]
    daylight_secs = int((sunset_dt - sunrise_dt).total_seconds())
    daylight_hrs, rem = divmod(daylight_secs, 3600)
    daylight_mins = rem // 60

    if now_local < sunrise_dt:
        sun_is_daylight = False
        sun_countdown_label = "Sunrise in"
        target_dt = sunrise_dt
    elif now_local < sunset_dt:
        sun_is_daylight = True
        sun_countdown_label = "Daylight left"
        target_dt = sunset_dt
    else:
        tomorrow_solar = sun(
            STATION_LOCATION.observer,
            date=(now_local + timedelta(days=1)).date(),
            tzinfo=TIMEZONE,
        )
        sun_is_daylight = False
        sun_countdown_label = "Sunrise in"
        target_dt = tomorrow_solar["sunrise"]

    remaining_secs = max(0, int((target_dt - now_local).total_seconds()))
    rem_hrs, rem_mod = divmod(remaining_secs, 3600)
    rem_mins = rem_mod // 60
    sun_countdown = f"{rem_hrs}h {rem_mins:02d}m" if rem_hrs > 0 else f"{rem_mins}m"

    moon_info = _moon_phase_info(now_local.date())

    cam_is_night, cam_resume_dt = _cam_night_window(now_local)
    cam_resume_text = (
        cam_resume_dt.strftime("%I:%M %p").lstrip("0")
        if cam_resume_dt
        else None
    )

    timelapse_mtime = None
    timelapse_updated = None
    try:
        tl_path = Path(TIMELAPSE_VIDEO_PATH)
        if tl_path.is_file():
            tl_stat = tl_path.stat()
            # Wait 30s after the last write so an in-progress 8pm encode finishes first
            if tl_stat.st_size > 0 and (now_local.timestamp() - tl_stat.st_mtime) >= 30:
                timelapse_mtime = int(tl_stat.st_mtime)
                tl_dt = datetime.fromtimestamp(tl_stat.st_mtime, tz=TIMEZONE)
                timelapse_updated = tl_dt.strftime("%d %b, %I:%M %p")
    except OSError:
        pass

    return {
        "updated_iso": obs_time.isoformat(),
        "updated_display": obs_time.strftime("%a %d %b, %I:%M %p"),
        "age_minutes": age_minutes,
        "temp": temp_c,
        "feels_like": feels_like,
        "wetbulb": wetbulb_now,
        "wbgt": wbgt_now,
        "wbgt_max": wbgt_max,
        "wbgt_status": wbgt_status,
        "temp_high": to_metric(today.get("max_temp"), "temp", units),
        "temp_low": to_metric(today.get("min_temp"), "temp", units),
        "dewpoint": to_metric(latest["dewpoint"], "temp", units),
        "humidity": round(float(latest["outHumidity"]), 0) if latest["outHumidity"] is not None else None,
        "barometer": baro_now,
        "barometer_trend": baro_trend,
        "barometer_delta": baro_delta,
        "wind_speed": to_metric(latest["windSpeed"], "wind", units),
        "wind_gust": to_metric(latest["windGust"], "wind", units),
        "wind_max_gust": to_metric(today.get("max_gust"), "wind", units),
        "wind_dir_deg": round(float(latest["windDir"]), 0) if latest["windDir"] is not None else 0,
        "wind_dir_cardinal": deg_to_cardinal(latest["windDir"]),
        "rain_today": to_metric(today.get("total_rain") or 0.0, "rain", units),
        "rain_rate": to_metric(latest["rainRate"] or 0.0, "rain", units),
        "uv": round(float(latest["UV"]), 1) if latest["UV"] is not None else None,
        "solar": _calc_solar_wm2(latest["radiation"], latest.get("luminosity")),
        "co2": round_or_none(latest.get("co2"), 0),
        "co2_max": round_or_none(today.get("max_co2"), 0),
        "pm10_0": round_or_none(latest.get("pm10_0"), 1),
        "pm10_0_max": round_or_none(today.get("max_pm10_0"), 1),
        "pm25": round(float(latest["pm2_5"]), 1) if latest.get("pm2_5") is not None else None,
        "pm25_max": round(float(today["pm25_max"]), 1) if today.get("pm25_max") is not None else None,
        "lightning_today": lightning_today,
        "lightning_1h": lightning_1h,
        "lightning_closest_today": lightning_closest_today,
        "lightning_last_dist": lightning_last_dist,
        "lightning_last_time": lightning_last_time,
        "lightning_last_age_min": lightning_last_age_min,
        "sunrise": sunrise_dt.strftime("%I:%M %p").lstrip("0"),
        "sunset": sunset_dt.strftime("%I:%M %p").lstrip("0"),
        "daylight": f"{daylight_hrs}h {daylight_mins:02d}m",
        "sun_is_daylight": sun_is_daylight,
        "sun_countdown_label": sun_countdown_label,
        "sun_countdown": sun_countdown,
        "sun_target_epoch": int(target_dt.timestamp()),
        "moon_phase": moon_info["phase"],
        "moon_phase_name": moon_info["name"],
        "moon_illumination": moon_info["illumination"],
        "cam_is_night": cam_is_night,
        "cam_resume": cam_resume_text,
        "timelapse_mtime": timelapse_mtime,
        "timelapse_updated": timelapse_updated,
        "condition": _resolve_current_condition(
            rain_rate_mmh=to_metric(latest.get("rainRate") or 0.0, "rain", units),
            latest_rain_mm=to_metric(latest.get("rain") or 0.0, "rain", units),
            lgt_age_min=lightning_last_age_min,
            lgt_dist_km=lightning_last_dist,
            obs_age_min=max(
                0,
                int((now_local - datetime.fromtimestamp(latest["dateTime"], tz=TIMEZONE)).total_seconds() // 60),
            ),
        ),
    }

def _build_wind_rose(rows: list[dict]) -> dict:
    counts = [0] * 16
    speed_sums = [0.0] * 16
    max_gusts = [0.0] * 16
    total_samples = 0
    calm_samples = 0

    for row in rows:
        raw_spd = row.get("windSpeed")
        if raw_spd is None:
            continue

        units = row["usUnits"]
        spd = to_metric(raw_spd, "wind", units)
        if spd is None:
            continue

        total_samples += 1
        raw_dir = row.get("windDir")

        # Treat sub-0.5 km/h readings or missing direction as calm
        if spd <= 0.5 or raw_dir is None:
            calm_samples += 1
            continue

        idx = int(((float(raw_dir) % 360.0) + 11.25) // 22.5) % 16
        counts[idx] += 1
        speed_sums[idx] += float(spd)

        raw_gust = row.get("windGust")
        gust = to_metric(raw_gust, "wind", units) if raw_gust is not None else spd
        if gust is not None and float(gust) > max_gusts[idx]:
            max_gusts[idx] = float(gust)

    if total_samples > 0:
        pct = [round((c / total_samples) * 100.0, 1) for c in counts]
        calm_pct = round((calm_samples / total_samples) * 100.0, 1)
    else:
        pct = [0.0] * 16
        calm_pct = 0.0

    avg_speed = [
        round(speed_sums[i] / counts[i], 1) if counts[i] > 0 else 0.0
        for i in range(16)
    ]
    max_gust = [
        round(max_gusts[i], 1) if counts[i] > 0 else 0.0
        for i in range(16)
    ]

    max_count = max(counts) if counts else 0
    if max_count > 0:
        top_idx = counts.index(max_count)
        prevailing_dir = COMPASS_16[top_idx]
        prevailing_pct = pct[top_idx]
    else:
        prevailing_dir = "Calm"
        prevailing_pct = calm_pct

    return {
        "labels": COMPASS_16,
        "pct": pct,
        "counts": counts,
        "avg_speed": avg_speed,
        "max_gust": max_gust,
        "calm_pct": calm_pct,
        "total_samples": total_samples,
        "prevailing_dir": prevailing_dir,
        "prevailing_pct": prevailing_pct,
    }

@app.get("/api/history")
def get_history(
    window: Literal["24h", "7d"] = Query(default="24h", alias="range"),
):
    now_local = datetime.now(TIMEZONE)
    if window == "7d":
        since_epoch = int((now_local - timedelta(days=7)).timestamp())
        max_points = 168
        label_fmt = "%a %H:%M"
    else:
        since_epoch = int((now_local - timedelta(hours=24)).timestamp())
        max_points = 96
        label_fmt = "%H:%M"

    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT dateTime, usUnits, outTemp, outHumidity, barometer, rain,
                       windSpeed, windDir, windGust,
                       radiation, luminosity,
                       {AQ_CO2_COL} AS co2,
                       {AQ_PM25_COL} AS pm2_5,
                       {AQ_PM10_COL} AS pm10_0,
                       {LIGHTNING_COUNT_COL} AS lightning_strikes
                FROM archive
                WHERE dateTime >= %s
                ORDER BY dateTime ASC
            """, (since_epoch,))
            rows = cur.fetchall()
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    step = max(1, len(rows) // max_points)
    labels, temps, wbgts, pressures, rains, solar_vals, co2_vals, pm25_vals, pm10_vals, lightning_vals = (
        [], [], [], [], [], [], [], [], [], []
    )

    for i in range(0, len(rows), step):
        bucket = rows[i:i + step]
        mid_row = bucket[len(bucket) // 2]
        dt = datetime.fromtimestamp(mid_row["dateTime"], tz=TIMEZONE)
        labels.append(dt.strftime(label_fmt))

        bucket_temps = [
            to_metric(row["outTemp"], "temp", row["usUnits"])
            for row in bucket if row["outTemp"] is not None
        ]
        temps.append(round(sum(bucket_temps) / len(bucket_temps), 1) if bucket_temps else None)

        bucket_wbgt = []
        for row in bucket:
            if row["outTemp"] is None or row["outHumidity"] is None:
                continue
            ru = row["usUnits"]
            rt = to_metric(row["outTemp"], "temp", ru)
            rw = to_metric(row["windSpeed"], "wind", ru)
            rs = _calc_solar_wm2(row.get("radiation"), row.get("luminosity"))
            rv = _calc_wbgt_c(rt, row["outHumidity"], rw, rs)
            if rv is not None:
                bucket_wbgt.append(rv)
        wbgts.append(round(sum(bucket_wbgt) / len(bucket_wbgt), 1) if bucket_wbgt else None)

        bucket_press = [
            to_metric(row["barometer"], "pressure", row["usUnits"])
            for row in bucket if row["barometer"] is not None
        ]
        pressures.append(round(sum(bucket_press) / len(bucket_press), 1) if bucket_press else None)

        bucket_rain = sum(
            to_metric(row["rain"], "rain", row["usUnits"])
            for row in bucket if row["rain"] is not None
        )
        rains.append(round(bucket_rain, 2))

        bucket_solar = [
            val for row in bucket
            if (val := _calc_solar_wm2(row.get("radiation"), row.get("luminosity"))) is not None
        ]
        solar_vals.append(int(round(sum(bucket_solar) / len(bucket_solar))) if bucket_solar else None)

        bucket_co2 = [float(row["co2"]) for row in bucket if row["co2"] is not None]
        co2_vals.append(int(round(sum(bucket_co2) / len(bucket_co2))) if bucket_co2 else None)

        bucket_pm25 = [float(row["pm2_5"]) for row in bucket if row["pm2_5"] is not None]
        pm25_vals.append(round(sum(bucket_pm25) / len(bucket_pm25), 1) if bucket_pm25 else None)

        bucket_pm10 = [float(row["pm10_0"]) for row in bucket if row["pm10_0"] is not None]
        pm10_vals.append(round(sum(bucket_pm10) / len(bucket_pm10), 1) if bucket_pm10 else None)

        bucket_lightning = sum(
            int(round(float(row["lightning_strikes"])))
            for row in bucket if row["lightning_strikes"] is not None
        )
        lightning_vals.append(bucket_lightning)

    return {
        "range": window,
        "labels": labels,
        "temp": temps,
        "wbgt": wbgts,
        "barometer": pressures,
        "rain": rains,
        "solar": solar_vals,
        "co2": co2_vals,
        "pm25": pm25_vals,
        "pm10": pm10_vals,
        "lightning": lightning_vals,
        "windrose": _build_wind_rose(rows),
    }

def _classify_pressure_regime(
    current_hpa: float | None,
    delta_3h: float | None,
    delta_24h: float | None,
) -> dict:
    """Synoptic front/ridge cue using 24h (tide-free) and 3h barometer change."""
    if current_hpa is None:
        return {
            "code": "neutral",
            "label": "No Data",
            "detail": "Waiting for barometric pressure readings.",
        }

    p = float(current_hpa)
    d24 = float(delta_24h) if delta_24h is not None else 0.0
    d3 = float(delta_3h) if delta_3h is not None else 0.0

    if d24 <= -5.0 or (d3 <= -2.5 and d24 <= -2.5):
        return {
            "code": "storm",
            "label": "Strong Trough / Front",
            "detail": "Sharp 24h pressure drop — unsettled weather, wind shift, or storms approaching.",
        }
    if d24 <= -2.5 or (d3 <= -1.5 and d24 <= -1.0):
        return {
            "code": "warn",
            "label": "Approaching Trough",
            "detail": "Pressure steadily falling over 24h — cloud building with showers or a change possible.",
        }
    if d24 >= 4.0:
        return {
            "code": "good",
            "label": "Post-Frontal Ridge",
            "detail": "Rapid 24h pressure recovery — clearing skies and cooler, drier air building behind a trough.",
        }
    if d24 >= 2.0:
        return {
            "code": "good",
            "label": "Ridge Building",
            "detail": "Pressure climbing steadily over 24h — conditions stabilising and improving.",
        }
    if p >= 1020.0:
        return {
            "code": "good",
            "label": "High Pressure Ridge",
            "detail": "Established high pressure — mostly settled conditions with normal daily tide.",
        }
    if p <= 1009.0:
        return {
            "code": "fair",
            "label": "Broad Trough / Low",
            "detail": "Low ambient pressure lingering — humid or showery pattern remains possible.",
        }
    return {
        "code": "neutral",
        "label": "Settled Pattern",
        "detail": "Little 24h synoptic change — normal subtropical morning peak and afternoon dip.",
    }


def _detect_pressure_events(
    raw_hpa: list[float | None],
    smooth_hpa: list[float | None],
    hour_epochs: list[int],
    swing_hpa: float = 2.0,
) -> list[dict]:
    """Find alternating synoptic ridges & troughs on the tide-filtered curve, snapped to raw extrema."""
    valid_pts = [(i, v) for i, v in enumerate(smooth_hpa) if v is not None]
    if len(valid_pts) < 12:
        return []

    raw_events: list[tuple[str, int]] = []
    mode = None  # "rising" (searching for ridge) or "falling" (searching for trough)
    hi_idx, hi_val = valid_pts[0]
    lo_idx, lo_val = valid_pts[0]

    for idx, val in valid_pts[1:]:
        if mode is None:
            if val > hi_val:
                hi_idx, hi_val = idx, val
            if val < lo_val:
                lo_idx, lo_val = idx, val

            if hi_val - val >= swing_hpa:
                raw_events.append(("ridge", hi_idx))
                mode = "falling"
                lo_idx, lo_val = idx, val
            elif val - lo_val >= swing_hpa:
                raw_events.append(("trough", lo_idx))
                mode = "rising"
                hi_idx, hi_val = idx, val
        elif mode == "rising":
            if val > hi_val:
                hi_idx, hi_val = idx, val
            elif hi_val - val >= swing_hpa:
                raw_events.append(("ridge", hi_idx))
                mode = "falling"
                lo_idx, lo_val = idx, val
        else:
            if val < lo_val:
                lo_idx, lo_val = idx, val
            elif val - lo_val >= swing_hpa:
                raw_events.append(("trough", lo_idx))
                mode = "rising"
                hi_idx, hi_val = idx, val

    n = len(raw_hpa)
    events: list[dict] = []
    for ev_type, sm_idx in raw_events:
        # Skip edge artifacts at the very start of the 7-day window
        if sm_idx < 3:
            continue

        # Snap to the true raw hourly peak/valley within ±6 hours
        lo_win = max(0, sm_idx - 6)
        hi_win = min(n - 1, sm_idx + 6)
        window_pts = [
            (j, raw_hpa[j]) for j in range(lo_win, hi_win + 1) if raw_hpa[j] is not None
        ]
        if not window_pts:
            continue

        snap_idx, snap_val = (
            max(window_pts, key=lambda x: x[1])
            if ev_type == "ridge"
            else min(window_pts, key=lambda x: x[1])
        )
        if snap_idx < 2 or snap_idx > n - 2:
            continue
        if events and abs(snap_idx - events[-1]["index"]) < 8:
            continue

        dt = datetime.fromtimestamp(hour_epochs[snap_idx], tz=TIMEZONE)
        events.append({
            "index": snap_idx,
            "ts": hour_epochs[snap_idx],
            "type": ev_type,
            "code": "H" if ev_type == "ridge" else "L",
            "label": "Ridge" if ev_type == "ridge" else "Trough",
            "hpa": round(float(snap_val), 1),
            "short_time": dt.strftime("%a %I %p").replace(" 0", " "),
            "full_time": dt.strftime("%a %d %b, %I:%M %p").lstrip("0"),
        })

    return events


@app.get("/api/pressure/tracker")
def get_pressure_tracker():
    now_local = datetime.now(TIMEZONE)
    now_epoch = time.time()

    if PRESSURE_TRACKER_CACHE_FILE.is_file():
        try:
            cached = json.loads(PRESSURE_TRACKER_CACHE_FILE.read_text(encoding="utf-8"))
            if now_epoch - cached.get("fetched_epoch", 0) < PRESSURE_TRACKER_CACHE_TTL:
                return cached
        except (OSError, ValueError):
            pass

    end_hour = (int(now_epoch) // 3600) * 3600
    start_hour = end_hour - (168 * 3600)
    query_since = start_hour - (12 * 3600)  # Extra 12h buffer for left-edge smoothing

    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT dateTime, usUnits, barometer, rain
                FROM archive
                WHERE dateTime >= %s
                ORDER BY dateTime ASC
            """, (query_since,))
            rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    if not rows:
        raise HTTPException(status_code=404, detail="No barometric records found")

    # Bucket archive rows into hourly slots
    baro_buckets: dict[int, list[float]] = {}
    rain_buckets: dict[int, float] = {}
    latest_baro = None
    latest_ts = None
    baro_raw_series: list[tuple[int, float]] = []

    for row in rows:
        ts = int(row["dateTime"])
        u = row["usUnits"]
        h_key = (ts // 3600) * 3600

        if row["barometer"] is not None:
            b_val = to_metric(row["barometer"], "pressure", u)
            if b_val is not None:
                baro_buckets.setdefault(h_key, []).append(float(b_val))
                baro_raw_series.append((ts, float(b_val)))
                latest_baro = float(b_val)
                latest_ts = ts

        if row["rain"] is not None:
            r_mm = _rain_to_mm_exact(row["rain"], u)
            if r_mm > 0:
                rain_buckets[h_key] = rain_buckets.get(h_key, 0.0) + r_mm

    # Build contiguous hourly timeline from query_since through the latest populated hour
    last_baro_hour = max(baro_buckets.keys()) if baro_buckets else end_hour
    full_hours = list(range(query_since, last_baro_hour + 3600, 3600))
    full_raw = [
        round(sum(baro_buckets[h]) / len(baro_buckets[h]), 1) if h in baro_buckets else None
        for h in full_hours
    ]

    # 13-hour centered moving average cancels Brisbane's 12h semi-diurnal pressure tide
    full_smooth: list[float | None] = []
    total_h = len(full_raw)
    for i in range(total_h):
        if full_raw[i] is None:
            full_smooth.append(None)
            continue
        lo = max(0, i - 6)
        hi = min(total_h, i + 7)
        win_vals = [v for v in full_raw[lo:hi] if v is not None]
        full_smooth.append(round(sum(win_vals) / len(win_vals), 2) if len(win_vals) >= 4 else full_raw[i])

    # Slice down to the visible 7-day window
    vis_start_idx = next((idx for idx, h in enumerate(full_hours) if h >= start_hour), 0)
    vis_hours = full_hours[vis_start_idx:]
    vis_raw = full_raw[vis_start_idx:]
    vis_smooth = full_smooth[vis_start_idx:]
    vis_rain = [round(rain_buckets.get(h, 0.0), 1) for h in vis_hours]
    vis_labels = [
        datetime.fromtimestamp(h, tz=TIMEZONE).strftime("%a %H:%M") for h in vis_hours
    ]

    # Exact 3-hour and 24-hour pressure deltas from 5-min archive points
    delta_3h = None
    delta_24h = None
    if latest_baro is not None and latest_ts is not None:
        target_3h = latest_ts - 3 * 3600
        cand_3h = [p for p in baro_raw_series if abs(p[0] - target_3h) <= 1800]
        if cand_3h:
            ref_3h = min(cand_3h, key=lambda p: abs(p[0] - target_3h))[1]
            delta_3h = round(latest_baro - ref_3h, 1)

        target_24h = latest_ts - 24 * 3600
        cand_24h = [p for p in baro_raw_series if abs(p[0] - target_24h) <= 2700]
        if cand_24h:
            ref_24h = min(cand_24h, key=lambda p: abs(p[0] - target_24h))[1]
            delta_24h = round(latest_baro - ref_24h, 1)

    # 7-day pressure min/max
    vis_valid = [(vis_hours[i], vis_raw[i]) for i in range(len(vis_raw)) if vis_raw[i] is not None]
    min_7d = None
    max_7d = None
    if vis_valid:
        lo_h, lo_v = min(vis_valid, key=lambda x: x[1])
        hi_h, hi_v = max(vis_valid, key=lambda x: x[1])
        min_7d = {
            "hpa": round(lo_v, 1),
            "time": datetime.fromtimestamp(lo_h, tz=TIMEZONE).strftime("%a %d %b, %I:%M %p").lstrip("0"),
        }
        max_7d = {
            "hpa": round(hi_v, 1),
            "time": datetime.fromtimestamp(hi_h, tz=TIMEZONE).strftime("%a %d %b, %I:%M %p").lstrip("0"),
        }

    events = _detect_pressure_events(vis_raw, vis_smooth, vis_hours, swing_hpa=2.0)
    regime = _classify_pressure_regime(latest_baro, delta_3h, delta_24h)

    payload = {
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "current_hpa": round(latest_baro, 1) if latest_baro is not None else None,
        "delta_3h": delta_3h,
        "delta_24h": delta_24h,
        "range_hpa": round(max_7d["hpa"] - min_7d["hpa"], 1) if (min_7d and max_7d) else None,
        "min_7d": min_7d,
        "max_7d": max_7d,
        "regime": regime,
        "events": events,
        "series": {
            "labels": vis_labels,
            "hpa": vis_raw,
            "smooth_hpa": [round(v, 1) if v is not None else None for v in vis_smooth],
            "rain_mm": vis_rain,
        },
    }

    try:
        PRESSURE_TRACKER_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

@app.get("/api/cam/latest")
def get_latest_cam(preview: str | None = Query(default=None)):
    now_local = datetime.now(TIMEZONE)
    is_night, cam_resume_dt = _cam_night_window(now_local)
    no_cache_headers = {"Cache-Control": "no-store, no-cache"}

    if preview == "night" or is_night:
        if CAM_NIGHT_PLACEHOLDER.is_file():
            return _render_night_cam_svg(now_local, cam_resume_dt)

    captures = sorted(
        Path(CAM_IMAGE_DIR).glob("capture_*.jpg"),
        key=lambda p: p.stat().st_mtime,
    )
    if captures:
        return FileResponse(
            captures[-1],
            media_type="image/jpeg",
            headers=no_cache_headers,
        )

    # Graceful fallback if the daily timelapse script cleared images before the night cutoff
    if CAM_NIGHT_PLACEHOLDER.is_file():
        return _render_night_cam_svg(now_local, cam_resume_dt)

    raise HTTPException(status_code=404, detail="No weather cam image available")

@app.get("/api/cam/timelapse")
def get_timelapse():
    if not TIMELAPSE_VIDEO_PATH or not os.path.isfile(TIMELAPSE_VIDEO_PATH):
        return JSONResponse({"error": "Timelapse video not found"}, status_code=404)
    return FileResponse(
        TIMELAPSE_VIDEO_PATH,
        media_type="video/mp4",
        headers={"Cache-Control": "public, max-age=3600"},
    )

import cam_archive as _cam_archive

_CAM_ARCHIVE_PAGE = Path("/home/dave/WeatherWall/static/cam.html")
_CAM_NO_STORE = {"Cache-Control": "no-store, private"}


def _cam_archive_cfg() -> dict:
    cfg = {}
    if CAM_IMAGE_DIR:
        cfg["live_dir"] = CAM_IMAGE_DIR
    if TIMELAPSE_VIDEO_PATH:
        cfg["latest_video_path"] = TIMELAPSE_VIDEO_PATH
    return cfg


def _cam_can_pin(request: Request) -> bool:
    if not request.cookies.get(home_auth.HOME_SESSION_COOKIE_NAME):
        return False
    try:
        return bool(home_auth.is_admin_user(require_home_auth(request)))
    except Exception:
        return False


@app.get("/cam", include_in_schema=False)
def get_cam_archive_page():
    if not _CAM_ARCHIVE_PAGE.is_file():
        raise HTTPException(status_code=404, detail="cam.html not yet installed")
    return FileResponse(
        _CAM_ARCHIVE_PAGE,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/cam/archive/days")
def get_cam_archive_days(request: Request):
    data = _cam_archive.list_archive_days(**_cam_archive_cfg())
    data["ok"] = True
    data["can_pin"] = _cam_can_pin(request)
    return JSONResponse(data, headers=_CAM_NO_STORE)


@app.get("/api/cam/archive/days/{day}")
def get_cam_archive_day(day: str, request: Request):
    data = _cam_archive.list_day_frames(day, **_cam_archive_cfg())
    if data is None:
        raise HTTPException(status_code=400, detail="Invalid date (expected YYYY-MM-DD)")
    data["ok"] = True
    data["can_pin"] = _cam_can_pin(request)
    return JSONResponse(data, headers=_CAM_NO_STORE)


@app.api_route("/api/cam/archive/stills/{day}/{filename}", methods=["GET", "HEAD"])
def get_cam_archive_still(day: str, filename: str, thumb: int = Query(default=0)):
    path, source = _cam_archive.resolve_still_path(day, filename, **_cam_archive_cfg())
    if path is None:
        raise HTTPException(status_code=404, detail="Still frame not found")
    cc = "public, max-age=86400, immutable" if source == "archive" else "public, max-age=300"
    if thumb:
        try:
            jpg, state = _cam_archive.get_or_build_thumbnail(path)
            return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": cc, "X-Thumb-Cache": state})
        except OSError:
            pass
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": cc})


@app.api_route("/api/cam/archive/timelapses/{day}.mp4", methods=["GET", "HEAD"])
def get_cam_archive_timelapse(day: str):
    path = _cam_archive.resolve_timelapse_path(day, **_cam_archive_cfg())
    if path is None:
        raise HTTPException(status_code=404, detail="Timelapse video not found")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "public, max-age=3600"})


@app.get("/api/cam/archive/pinned")
def get_cam_archive_pinned(request: Request):
    data = _cam_archive.list_pins(**_cam_archive_cfg())
    data["ok"] = True
    data["can_pin"] = _cam_can_pin(request)
    return JSONResponse(data, headers=_CAM_NO_STORE)


@app.api_route("/api/cam/archive/pinned/{kind}/{pin_id}", methods=["GET", "HEAD"])
def get_cam_archive_pinned_media(kind: str, pin_id: str, thumb: int = Query(default=0)):
    path = _cam_archive.resolve_pinned_path(kind, pin_id, **_cam_archive_cfg())
    if path is None:
        raise HTTPException(status_code=404, detail="Pinned item not found")
    cc = "public, max-age=86400"
    if kind == "still" and thumb:
        try:
            jpg, state = _cam_archive.get_or_build_thumbnail(path)
            return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": cc, "X-Thumb-Cache": state})
        except OSError:
            pass
    media_type = "image/jpeg" if kind == "still" else "video/mp4"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": cc})


@app.post("/api/cam/archive/pin", include_in_schema=False)
async def post_cam_archive_pin(request: Request, admin_user: str = Depends(require_home_admin)):
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")

    kind = str(body.get("kind") or "").strip().lower()
    day = str(body.get("date") or "").strip()
    label = body.get("label") or ""
    tag = body.get("tag") or ""
    try:
        if kind == "still":
            filename = str(body.get("filename") or "").strip()
            item = _cam_archive.pin_still(day, filename, label=label, tag=tag, pinned_by=admin_user, **_cam_archive_cfg())
        elif kind == "video":
            item = _cam_archive.pin_timelapse(day, label=label, tag=tag, pinned_by=admin_user, **_cam_archive_cfg())
        else:
            raise ValueError("kind must be 'still' or 'video'")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse({"ok": True, "pin": item}, status_code=201, headers=_CAM_NO_STORE)


@app.patch("/api/cam/archive/pin/{kind}/{pin_id}", include_in_schema=False)
async def patch_cam_archive_pin(kind: str, pin_id: str, request: Request, admin_user: str = Depends(require_home_admin)):
    if kind not in ("still", "video"):
        raise HTTPException(status_code=400, detail="Invalid pin kind")
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    try:
        item = _cam_archive.update_pin_meta(
            kind, pin_id, label=body.get("label") or "", tag=body.get("tag") or "",
            updated_by=admin_user, **_cam_archive_cfg(),
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse({"ok": True, "pin": item}, headers=_CAM_NO_STORE)


@app.delete("/api/cam/archive/pin/{kind}/{pin_id}", include_in_schema=False)
def delete_cam_archive_pin(kind: str, pin_id: str, _admin: str = Depends(require_home_admin)):
    if kind not in ("still", "video"):
        raise HTTPException(status_code=400, detail="Invalid pin kind")
    if not _cam_archive.unpin_item(kind, pin_id, **_cam_archive_cfg()):
        raise HTTPException(status_code=404, detail="Pinned item not found")
    return JSONResponse({"ok": True, "deleted_id": pin_id, "kind": kind}, headers=_CAM_NO_STORE)


import cam_highlights as _cam_highlights


@app.get("/api/cam/archive/highlights")
def get_cam_archive_highlights(request: Request, limit: int = Query(default=3, ge=1, le=12)):
    data = _cam_highlights.list_highlights(limit=limit, **_cam_archive_cfg())
    data["ok"] = True
    data["can_pin"] = _cam_can_pin(request)
    return JSONResponse(data, headers=_CAM_NO_STORE)


@app.api_route("/api/cam/archive/highlights/{clip_id}.mp4", methods=["GET", "HEAD"])
def get_cam_archive_highlight_video(clip_id: str):
    path = _cam_highlights.resolve_highlight_media(clip_id, "video")
    if path is None:
        raise HTTPException(status_code=404, detail="Highlight clip not found")
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "public, max-age=3600"})


@app.api_route("/api/cam/archive/highlights/{clip_id}.jpg", methods=["GET", "HEAD"])
def get_cam_archive_highlight_poster(clip_id: str, thumb: int = Query(default=0)):
    path = _cam_highlights.resolve_highlight_media(clip_id, "poster")
    if path is None:
        raise HTTPException(status_code=404, detail="Highlight poster not found")
    cc = "public, max-age=3600"
    if thumb:
        try:
            jpg, state = _cam_archive.get_or_build_thumbnail(path)
            return Response(content=jpg, media_type="image/jpeg", headers={"Cache-Control": cc, "X-Thumb-Cache": state})
        except OSError:
            pass
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": cc})


@app.post("/api/cam/archive/highlights/{clip_id}/pin", include_in_schema=False)
async def post_cam_archive_highlight_pin(
    clip_id: str, request: Request, admin_user: str = Depends(require_home_admin)
):
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    try:
        item = _cam_highlights.pin_highlight(
            clip_id,
            label=body.get("label") or "",
            tag=body.get("tag") or "",
            pinned_by=admin_user,
            **_cam_archive_cfg(),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return JSONResponse({"ok": True, "pin": item}, status_code=201, headers=_CAM_NO_STORE)


@app.delete("/api/cam/archive/highlights/{clip_id}", include_in_schema=False)
def delete_cam_archive_highlight(clip_id: str, _admin: str = Depends(require_home_admin)):
    if not _cam_highlights.dismiss_highlight(clip_id):
        raise HTTPException(status_code=404, detail="Highlight clip not found")
    return JSONResponse({"ok": True, "dismissed_id": clip_id}, headers=_CAM_NO_STORE)


@app.post("/api/cam/archive/highlights/scan", include_in_schema=False)
async def post_cam_archive_highlights_scan(
    days: int = Query(default=2, ge=1, le=7), _admin: str = Depends(require_home_admin)
):
    import asyncio
    res = await asyncio.to_thread(_cam_highlights.scan_and_build, days=days, **_cam_archive_cfg())
    return JSONResponse({"ok": True, "scan": res}, headers=_CAM_NO_STORE)

async def _fetch_one_capital(client: httpx.AsyncClient, city: dict):
    url = "https://api.weatherapi.com/v1/forecast.json"
    params = {
        "key": WEATHERAPI_KEY,
        "q": city["query"],
        "days": 1,
        "aqi": "no",
        "alerts": "no",
    }
    resp = await client.get(url, params=params)
    resp.raise_for_status()
    data = resp.json()

    cur = data["current"]
    day = data["forecast"]["forecastday"][0]["day"]

    def fix_icon(icon_url: str) -> str:
        if not icon_url:
            return ""
        return f"https:{icon_url}" if icon_url.startswith("//") else icon_url

    return {
        "name": city["name"],
        "state": city["state"],
        "temp_c": round(float(cur["temp_c"]), 1),
        "condition": cur["condition"]["text"],
        "icon": fix_icon(cur["condition"]["icon"]),
        "min_c": round(float(day["mintemp_c"]), 0),
        "max_c": round(float(day["maxtemp_c"]), 0),
        "forecast_condition": day["condition"]["text"],
        "rain_chance": int(day.get("daily_chance_of_rain", 0)),
    }


@app.get("/api/capitals")
async def get_capitals():
    if not WEATHERAPI_KEY:
        raise HTTPException(status_code=503, detail="WEATHERAPI_KEY is not configured")

    now = time.time()
    cached = None

    # Shared file cache so both Uvicorn workers stay within WeatherAPI limits
    if CAPITALS_CACHE_FILE.is_file():
        try:
            cached = json.loads(CAPITALS_CACHE_FILE.read_text(encoding="utf-8"))
            if now - cached.get("fetched_epoch", 0) < CAPITALS_CACHE_TTL:
                return cached
        except (OSError, ValueError):
            cached = None

    async with httpx.AsyncClient(timeout=8.0) as client:
        results = await asyncio.gather(
            *(_fetch_one_capital(client, c) for c in AUSTRALIAN_CAPITALS),
            return_exceptions=True,
        )

    cities = [r for r in results if isinstance(r, dict)]
    if not cities:
        if cached:
            return cached
        raise HTTPException(status_code=502, detail="Unable to fetch Australian capital weather")

    payload = {
        "fetched_epoch": now,
        "updated_display": datetime.now(TIMEZONE).strftime("%I:%M %p"),
        "cities": cities,
    }
    try:
        CAPITALS_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

def _fmt_ts(epoch, date_only: bool = False):
    if epoch is None:
        return "--"
    dt = datetime.fromtimestamp(int(epoch), tz=TIMEZONE)
    return dt.strftime("%d %b %Y") if date_only else dt.strftime("%d %b %Y, %I:%M %p")


def _safe_one(cur, sql: str, params: tuple = ()):
    try:
        cur.execute(sql, params)
        return cur.fetchone()
    except pymysql.MySQLError:
        return None


# Verified optical / dew-lens spike windows excluded from solar & UV records (DB kept raw)
_SOLAR_UV_EXCLUSION_WINDOWS = (
    ("2025-07-07T09:15:00+10:00", "2025-07-07T11:05:00+10:00", "Winter morning optical spike (1733 W/m2, UV 14.7)"),
    ("2025-07-22T09:10:00+10:00", "2025-07-22T11:50:00+10:00", "Winter morning optical spike (1197 W/m2, UV 11.2)"),
    ("2025-07-24T08:30:00+10:00", "2025-07-24T10:45:00+10:00", "Winter morning optical spike (1473 W/m2, UV 14.0)"),
    ("2025-09-02T08:45:00+10:00", "2025-09-02T10:20:00+10:00", "Spring morning optical spike (1734 W/m2, UV 14.9)"),
)
_SOLAR_UV_EXCLUSION_EPOCHS = tuple(
    (int(datetime.fromisoformat(s).timestamp()), int(datetime.fromisoformat(e).timestamp()))
    for s, e, _ in _SOLAR_UV_EXCLUSION_WINDOWS
)


def _solar_uv_excl_sql(col: str = "dateTime") -> tuple[str, tuple[int, ...]]:
    if not _SOLAR_UV_EXCLUSION_EPOCHS:
        return "", ()
    clause = " AND " + " AND ".join(
        f"NOT ({col} BETWEEN %s AND %s)" for _ in _SOLAR_UV_EXCLUSION_EPOCHS
    )
    args = tuple(t for pair in _SOLAR_UV_EXCLUSION_EPOCHS for t in pair)
    return clause, args


@app.get("/api/records")
def get_station_records(
    period: Literal["all", "year", "month"] = Query(default="all"),
):
    now_local = datetime.now(TIMEZONE)
    now = time.time()

    if period == "year":
        since_dt = now_local.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
        since_epoch = int(since_dt.timestamp())
        period_label = f"Year {now_local.strftime('%Y')}"
        rain_label = "YTD Rain"
    elif period == "month":
        since_dt = now_local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        since_epoch = int(since_dt.timestamp())
        period_label = now_local.strftime("%B %Y")
        rain_label = "MTD Rain"
    else:
        since_epoch = None
        period_label = None
        rain_label = "Total Rain"

    cache_file = RECORDS_CACHE_DIR / f"weatherwall_records_{period}_cache.json"
    if cache_file.is_file():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if (
                cached.get("since_epoch") == since_epoch
                and now - cached.get("fetched_epoch", 0) < RECORDS_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    date_clause = "AND dateTime >= %s" if since_epoch is not None else ""
    d_date_clause = "AND d.dateTime >= %s" if since_epoch is not None else ""
    params = (since_epoch,) if since_epoch is not None else ()

    temp_since_epoch = since_epoch
    if OUTTEMP_VALID_SINCE_EPOCH is not None:
        temp_since_epoch = (
            OUTTEMP_VALID_SINCE_EPOCH
            if temp_since_epoch is None
            else max(temp_since_epoch, OUTTEMP_VALID_SINCE_EPOCH)
        )
    temp_date_clause = "AND dateTime >= %s" if temp_since_epoch is not None else ""
    temp_params = (temp_since_epoch,) if temp_since_epoch is not None else ()

    try:
        conn = get_db()
        with conn.cursor() as cur:
            unit_row = _safe_one(cur, "SELECT usUnits FROM archive ORDER BY dateTime DESC LIMIT 1")
            if not unit_row:
                raise HTTPException(status_code=404, detail="No WeeWX records found")
            units = unit_row["usUnits"]

            first_row = None
            if period == "all":
                first_row = _safe_one(
                    cur, "SELECT MIN(dateTime) AS first_ts FROM archive_day_outTemp"
                )

            high_temp = _safe_one(cur, f"""
                SELECT max AS val, maxtime AS ts
                FROM archive_day_outTemp
                WHERE max IS NOT NULL {temp_date_clause}
                ORDER BY max DESC, maxtime DESC
                LIMIT 1
            """, temp_params)

            low_temp = _safe_one(cur, f"""
                SELECT min AS val, mintime AS ts
                FROM archive_day_outTemp
                WHERE min IS NOT NULL {temp_date_clause}
                ORDER BY min ASC, mintime DESC
                LIMIT 1
            """, temp_params)

            high_gust = _safe_one(cur, f"""
                SELECT max AS val, maxtime AS ts, max_dir AS dir_deg
                FROM archive_day_wind
                WHERE max IS NOT NULL {date_clause}
                ORDER BY max DESC, maxtime DESC
                LIMIT 1
            """, params)

            wettest_day = _safe_one(cur, f"""
                SELECT sum AS val, dateTime AS ts
                FROM archive_day_rain
                WHERE sum IS NOT NULL AND sum > 0 {date_clause}
                ORDER BY sum DESC, dateTime DESC
                LIMIT 1
            """, params)

            total_rain_row = _safe_one(cur, f"""
                SELECT SUM(sum) AS total_rain
                FROM archive_day_rain
                WHERE sum IS NOT NULL {date_clause}
            """, params)

            high_rain_rate = _safe_one(cur, f"""
                SELECT max AS val, maxtime AS ts
                FROM archive_day_rainRate
                WHERE max IS NOT NULL AND max > 0 {date_clause}
                ORDER BY max DESC, maxtime DESC
                LIMIT 1
            """, params)

            baro_min_valid = 900.0 / 33.8638867 if units == 1 else 900.0
            baro_max_valid = 1060.0 / 33.8638867 if units == 1 else 1060.0
            baro_params = (baro_min_valid, baro_max_valid) + params

            low_baro = _safe_one(cur, f"""
                SELECT min AS val, mintime AS ts
                FROM archive_day_barometer
                WHERE min IS NOT NULL
                  AND min >= %s AND min <= %s {date_clause}
                ORDER BY min ASC, mintime DESC
                LIMIT 1
            """, baro_params)

            high_baro = _safe_one(cur, f"""
                SELECT max AS val, maxtime AS ts
                FROM archive_day_barometer
                WHERE max IS NOT NULL
                  AND max >= %s AND max <= %s {date_clause}
                ORDER BY max DESC, maxtime DESC
                LIMIT 1
            """, baro_params)

            _excl_sql, _excl_args = _solar_uv_excl_sql("dateTime")
            _arch_date_sql = " AND dateTime >= %s" if since_epoch is not None else ""
            _arch_date_args = (since_epoch,) if since_epoch is not None else ()

            high_uv = _safe_one(cur, f"""
                SELECT UV AS val, dateTime AS ts
                FROM archive
                WHERE UV IS NOT NULL AND UV > 0{_arch_date_sql}{_excl_sql}
                ORDER BY UV DESC, dateTime DESC
                LIMIT 1
            """, _arch_date_args + _excl_args)

            high_solar = _safe_one(cur, f"""
                SELECT COALESCE(radiation, luminosity / %s) AS val, dateTime AS ts
                FROM archive
                WHERE (radiation IS NOT NULL OR luminosity IS NOT NULL)
                  AND COALESCE(radiation, luminosity / %s) > 0{_arch_date_sql}{_excl_sql}
                ORDER BY val DESC, dateTime DESC
                LIMIT 1
            """, (LUX_TO_WM2, LUX_TO_WM2) + _arch_date_args + _excl_args)

            high_solar_wm2 = (
                int(round(float(high_solar["val"])))
                if high_solar and high_solar.get("val") is not None
                else None
            )

            closest_strike = _safe_one(cur, f"""
                SELECT d.min AS val, d.mintime AS ts
                FROM archive_day_{LIGHTNING_DIST_COL} AS d
                INNER JOIN archive_day_{LIGHTNING_COUNT_COL} AS c
                    ON d.dateTime = c.dateTime
                WHERE c.sum > 0
                  AND d.min IS NOT NULL
                  AND d.min > 0 {d_date_clause}
                ORDER BY d.min ASC, d.mintime DESC
                LIMIT 1
            """, params)

            most_strikes_day = _safe_one(cur, f"""
                SELECT sum AS val, dateTime AS ts
                FROM archive_day_{LIGHTNING_COUNT_COL}
                WHERE sum IS NOT NULL AND sum > 0 {date_clause}
                ORDER BY sum DESC, dateTime DESC
                LIMIT 1
            """, params)

            total_strikes_row = _safe_one(cur, f"""
                SELECT SUM(sum) AS total_strikes
                FROM archive_day_{LIGHTNING_COUNT_COL}
                WHERE sum IS NOT NULL {date_clause}
            """, params)
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    if period == "all":
        since_text = "--"
        if first_row and first_row.get("first_ts"):
            since_text = datetime.fromtimestamp(int(first_row["first_ts"]), tz=TIMEZONE).strftime("%b %Y")
        period_label = f"Since {since_text}"

    gust_dir_text = "--"
    if high_gust and high_gust.get("dir_deg") is not None:
        deg_int = int(round(float(high_gust["dir_deg"])))
        gust_dir_text = f"{deg_to_cardinal(deg_int)} ({deg_int}°)"

    total_rain_mm = None
    if total_rain_row and total_rain_row.get("total_rain") is not None:
        total_rain_mm = round(to_metric(total_rain_row["total_rain"], "rain", units), 1)

    no_rain_meta = "No rain recorded" if total_rain_mm == 0.0 else "--"

    total_strikes = (
        int(round(float(total_strikes_row["total_strikes"])))
        if total_strikes_row and total_strikes_row.get("total_strikes") is not None
        else 0
    )
    no_lgt_meta = "No strikes recorded" if total_strikes == 0 else "--"

    payload = {
        "period": period,
        "since_epoch": since_epoch,
        "fetched_epoch": now,
        "period_label": period_label,
        "rain_label": rain_label,
        "period_rain_mm": total_rain_mm,
        "items": [
            {
                "label": "Highest Temp",
                "value": f"{to_metric(high_temp['val'], 'temp', units)}°C" if high_temp else "--",
                "meta": _fmt_ts(high_temp["ts"]) if high_temp else "--",
                "tone": "warm",
            },
            {
                "label": "Lowest Temp",
                "value": f"{to_metric(low_temp['val'], 'temp', units)}°C" if low_temp else "--",
                "meta": _fmt_ts(low_temp["ts"]) if low_temp else "--",
                "tone": "cool",
            },
            {
                "label": "Strongest Wind Gust",
                "value": f"{to_metric(high_gust['val'], 'wind', units)} km/h" if high_gust else "--",
                "sub": f"Direction: {gust_dir_text}",
                "meta": _fmt_ts(high_gust["ts"]) if high_gust else "--",
                "tone": "accent",
            },
            {
                "label": "Wettest Day",
                "value": f"{to_metric(wettest_day['val'], 'rain', units)} mm" if wettest_day else ("0.0 mm" if total_rain_mm == 0.0 else "--"),
                "meta": _fmt_ts(wettest_day["ts"], date_only=True) if wettest_day else no_rain_meta,
                "tone": "cool",
            },
            {
                "label": "Peak Rain Rate",
                "value": f"{to_metric(high_rain_rate['val'], 'rain', units)} mm/h" if high_rain_rate else ("0.0 mm/h" if total_rain_mm == 0.0 else "--"),
                "meta": _fmt_ts(high_rain_rate["ts"]) if high_rain_rate else no_rain_meta,
                "tone": "cool",
            },
            {
                "label": "Lowest Barometer",
                "value": f"{to_metric(low_baro['val'], 'pressure', units)} hPa" if low_baro else "--",
                "meta": _fmt_ts(low_baro["ts"]) if low_baro else "--",
                "tone": "warn",
            },
            {
                "label": "Highest Barometer",
                "value": f"{to_metric(high_baro['val'], 'pressure', units)} hPa" if high_baro else "--",
                "meta": _fmt_ts(high_baro["ts"]) if high_baro else "--",
                "tone": "accent",
            },
            {
                "label": "Peak UV Index",
                "value": f"{round(float(high_uv['val']), 1)} UV" if high_uv else "--",
                "sub": f"Max Solar: {high_solar_wm2} W/m²" if high_solar_wm2 is not None else "",
                "meta": _fmt_ts(high_uv["ts"]) if high_uv else "--",
                "tone": "warm",
            },
            {
                "label": "Closest Strike",
                "value": f"{to_metric(closest_strike['val'], 'distance', units)} km" if closest_strike else "--",
                "meta": _fmt_ts(closest_strike["ts"]) if closest_strike else no_lgt_meta,
                "tone": "warn",
            },
            {
                "label": "Most Strikes (Day)",
                "value": f"{int(round(float(most_strikes_day['val']))):,}" if most_strikes_day else ("0" if total_strikes == 0 else "--"),
                "sub": f"Period Total: {total_strikes:,}" if total_strikes > 0 else "",
                "meta": _fmt_ts(most_strikes_day["ts"], date_only=True) if most_strikes_day else no_lgt_meta,
                "tone": "warn",
            },
        ],
    }

    try:
        cache_file.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

def _calc_uv_window(hourly_times: list[str], hourly_uv: list, today_date) -> dict:
    today_iso = today_date.isoformat()
    pts: list[tuple[int, float]] = []

    for i, ts_str in enumerate(hourly_times):
        if not ts_str.startswith(today_iso):
            continue
        raw_uv = _safe_idx(hourly_uv, i)
        if raw_uv is None:
            continue
        try:
            hr = int(ts_str[11:13])
            pts.append((hr, float(raw_uv)))
        except (ValueError, IndexError):
            continue

    if not pts:
        return {"required": False, "threshold": 3.0}

    peak_hr, peak_uv = max(pts, key=lambda x: x[1])
    base_midnight = datetime(
        today_date.year, today_date.month, today_date.day, tzinfo=TIMEZONE
    )
    peak_dt = base_midnight + timedelta(hours=peak_hr)
    peak_time = peak_dt.strftime("%I:%M %p").lstrip("0")

    threshold = 3.0
    above_indices = [idx for idx, (_, uv) in enumerate(pts) if uv >= threshold]
    if not above_indices:
        return {
            "required": False,
            "threshold": threshold,
            "peak_uv": round(peak_uv, 1),
            "peak_time": peak_time,
        }

    first_i = above_indices[0]
    last_i = above_indices[-1]

    # Interpolate exact 3.0 UV crossing rounded to nearest 5 minutes
    if first_i > 0 and pts[first_i - 1][1] < threshold:
        h0, u0 = pts[first_i - 1]
        h1, u1 = pts[first_i]
        frac = (threshold - u0) / max(0.01, (u1 - u0))
        start_mins = int(round(((h0 + frac * (h1 - h0)) * 60) / 5.0)) * 5
    else:
        start_mins = pts[first_i][0] * 60

    if last_i + 1 < len(pts) and pts[last_i + 1][1] < threshold:
        h0, u0 = pts[last_i]
        h1, u1 = pts[last_i + 1]
        frac = (u0 - threshold) / max(0.01, (u0 - u1))
        end_mins = int(round(((h0 + frac * (h1 - h0)) * 60) / 5.0)) * 5
    else:
        end_mins = min(23 * 60 + 55, (pts[last_i][0] + 1) * 60)

    start_mins = max(0, min(23 * 60 + 55, start_mins))
    end_mins = max(start_mins + 5, min(23 * 60 + 55, end_mins))

    start_dt = base_midnight + timedelta(minutes=start_mins)
    end_dt = base_midnight + timedelta(minutes=end_mins)

    start_label = start_dt.strftime("%I:%M %p").lstrip("0")
    end_label = end_dt.strftime("%I:%M %p").lstrip("0")
    compact_start = start_dt.strftime("%I:%M%p").lstrip("0").lower()
    compact_end = end_dt.strftime("%I:%M%p").lstrip("0").lower()

    return {
        "required": True,
        "threshold": threshold,
        "start_epoch": int(start_dt.timestamp()),
        "end_epoch": int(end_dt.timestamp()),
        "start_label": start_label,
        "end_label": end_label,
        "range_label": f"{start_label} – {end_label}",
        "compact_label": f"{compact_start}–{compact_end}",
        "peak_uv": round(peak_uv, 1),
        "peak_time": peak_time,
    }


def _build_forecast_response(cached: dict, now_local: datetime) -> dict:
    current_hour_epoch = int(
        now_local.replace(minute=0, second=0, microsecond=0).timestamp()
    )
    hourly_pool = cached.get("hourly_pool", [])
    upcoming = [h for h in hourly_pool if h["epoch"] >= current_hour_epoch][:24]
    if not upcoming:
        upcoming = hourly_pool[:24]

    hourly_out = []
    for idx, item in enumerate(upcoming):
        hourly_out.append({
            "time_label": "Now" if idx == 0 else item["time_label"],
            "temp_c": item["temp_c"],
            "rain_chance": item["rain_chance"],
            "rain_mm": item["rain_mm"],
            "wind_gust": item["wind_gust"],
            "condition": item["condition"],
            "icon": item["icon"],
            "is_day": item["is_day"],
            "uv_index": item.get("uv_index"),
        })

    uv_win = dict(cached.get("uv_window") or {})
    if uv_win.get("required") and uv_win.get("start_epoch") and uv_win.get("end_epoch"):
        now_ts = int(now_local.timestamp())
        if now_ts < uv_win["start_epoch"]:
            uv_win["status"] = "upcoming"
        elif now_ts <= uv_win["end_epoch"]:
            uv_win["status"] = "active"
        else:
            uv_win["status"] = "ended"
    elif uv_win:
        uv_win["status"] = "none"

    return {
        "updated_display": cached.get("updated_display", "--"),
        "week_min": cached.get("week_min"),
        "week_max": cached.get("week_max"),
        "uv_window": uv_win or None,
        "daily": cached.get("daily", []),
        "hourly": hourly_out,
    }


@app.get("/api/forecast")
async def get_forecast():
    now_local = datetime.now(TIMEZONE)
    now_epoch = time.time()
    today_iso = now_local.date().isoformat()
    stale_cache = None

    if FORECAST_CACHE_FILE.is_file():
        try:
            cached = json.loads(FORECAST_CACHE_FILE.read_text(encoding="utf-8"))
            stale_cache = cached
            if (
                cached.get("date_iso") == today_iso
                and "uv_window" in cached
                and now_epoch - cached.get("fetched_epoch", 0) < FORECAST_CACHE_TTL
            ):
                return _build_forecast_response(cached, now_local)
        except (OSError, ValueError):
            pass

    params = {
        "latitude": STATION_LAT,
        "longitude": STATION_LON,
        "timezone": "Australia/Brisbane",
        "forecast_days": 7,
        "daily": ",".join([
            "weather_code",
            "temperature_2m_max",
            "temperature_2m_min",
            "precipitation_probability_max",
            "precipitation_sum",
            "wind_speed_10m_max",
            "wind_gusts_10m_max",
            "uv_index_max",
        ]),
        "hourly": ",".join([
            "temperature_2m",
            "precipitation_probability",
            "precipitation",
            "weather_code",
            "wind_gusts_10m",
            "is_day",
            "uv_index",
        ]),
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get("https://api.open-meteo.com/v1/forecast", params=params)
            resp.raise_for_status()
            raw = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        if stale_cache:
            return _build_forecast_response(stale_cache, now_local)
        raise HTTPException(status_code=503, detail=f"Forecast upstream error: {exc}")

    daily_raw = raw.get("daily", {})
    daily_times = daily_raw.get("time", [])
    daily_items = []
    all_mins, all_maxs = [], []

    for i, day_str in enumerate(daily_times):
        day_date = datetime.strptime(day_str, "%Y-%m-%d").date()
        delta_days = (day_date - now_local.date()).days
        if delta_days == 0:
            day_label = "Today"
        elif delta_days == 1:
            day_label = "Tomorrow"
        else:
            day_label = day_date.strftime("%a")

        t_min = _safe_idx(daily_raw.get("temperature_2m_min"), i)
        t_max = _safe_idx(daily_raw.get("temperature_2m_max"), i)
        if t_min is not None:
            t_min = round(float(t_min), 1)
            all_mins.append(t_min)
        if t_max is not None:
            t_max = round(float(t_max), 1)
            all_maxs.append(t_max)

        cond, icon = _wmo_info(_safe_idx(daily_raw.get("weather_code"), i))
        rain_prob = _safe_idx(daily_raw.get("precipitation_probability_max"), i)
        rain_sum = _safe_idx(daily_raw.get("precipitation_sum"), i)
        wind_max = _safe_idx(daily_raw.get("wind_speed_10m_max"), i)
        gust_max = _safe_idx(daily_raw.get("wind_gusts_10m_max"), i)
        uv_max = _safe_idx(daily_raw.get("uv_index_max"), i)

        daily_items.append({
            "date": day_str,
            "day_label": day_label,
            "date_short": day_date.strftime("%d %b"),
            "condition": cond,
            "icon": icon,
            "min_c": t_min,
            "max_c": t_max,
            "rain_chance": int(round(float(rain_prob))) if rain_prob is not None else 0,
            "rain_mm": round(float(rain_sum), 1) if rain_sum is not None else 0.0,
            "wind_max": int(round(float(wind_max))) if wind_max is not None else None,
            "wind_gust": int(round(float(gust_max))) if gust_max is not None else None,
            "uv_max": round(float(uv_max), 1) if uv_max is not None else None,
        })

    hourly_raw = raw.get("hourly", {})
    hourly_times = hourly_raw.get("time", [])
    hourly_pool = []
    # Keep 48 hours so cached responses always hold a full 24h upcoming window
    for i, ts_str in enumerate(hourly_times[:48]):
        dt = datetime.fromisoformat(ts_str).replace(tzinfo=TIMEZONE)
        cond, icon = _wmo_info(_safe_idx(hourly_raw.get("weather_code"), i))
        t_val = _safe_idx(hourly_raw.get("temperature_2m"), i)
        r_prob = _safe_idx(hourly_raw.get("precipitation_probability"), i)
        r_mm = _safe_idx(hourly_raw.get("precipitation"), i)
        gust = _safe_idx(hourly_raw.get("wind_gusts_10m"), i)
        is_day_val = _safe_idx(hourly_raw.get("is_day"), i)
        uv_val = _safe_idx(hourly_raw.get("uv_index"), i)

        hourly_pool.append({
            "epoch": int(dt.timestamp()),
            "time_label": dt.strftime("%I %p").lstrip("0"),
            "temp_c": round(float(t_val), 1) if t_val is not None else None,
            "rain_chance": int(round(float(r_prob))) if r_prob is not None else 0,
            "rain_mm": round(float(r_mm), 1) if r_mm is not None else 0.0,
            "wind_gust": int(round(float(gust))) if gust is not None else None,
            "condition": cond,
            "icon": icon,
            "is_day": bool(is_day_val) if is_day_val is not None else True,
            "uv_index": round(float(uv_val), 1) if uv_val is not None else None,
        })

    uv_window = _calc_uv_window(
        hourly_times,
        hourly_raw.get("uv_index") or [],
        now_local.date(),
    )

    cache_payload = {
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "week_min": min(all_mins) if all_mins else None,
        "week_max": max(all_maxs) if all_maxs else None,
        "uv_window": uv_window,
        "daily": daily_items,
        "hourly_pool": hourly_pool,
    }

    try:
        FORECAST_CACHE_FILE.write_text(json.dumps(cache_payload), encoding="utf-8")
    except OSError:
        pass

    return _build_forecast_response(cache_payload, now_local)

@app.get("/api/warnings")
async def get_bom_warnings(
    scope: Literal["local", "all"] = Query(default="local"),
    preview: str | None = Query(default=None),
):
    now_local = datetime.now(TIMEZONE)

    if preview == "storm":
        return {
            "active": True,
            "highest_severity": "severe",
            "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
            "source_url": "https://www.bom.gov.au/qld/warnings.shtml",
            "warnings": [
                {
                    "title": "Severe Thunderstorm Warning for Damaging Winds and Heavy Rainfall — Brisbane & Southeast Coast (Preview)",
                    "link": "https://www.bom.gov.au/qld/warnings.shtml",
                    "issued": now_local.strftime("%d %b, %I:%M %p").lstrip("0"),
                    "severity": "severe",
                },
                {
                    "title": "Initial Flood Watch for parts of South East Queensland (Preview)",
                    "link": "https://www.bom.gov.au/qld/warnings.shtml",
                    "issued": now_local.strftime("%d %b, %I:%M %p").lstrip("0"),
                    "severity": "watch",
                },
            ],
        }

    now_epoch = time.time()
    all_items = None
    updated_display = now_local.strftime("%I:%M %p").lstrip("0")
    stale_cache = None

    if WARNINGS_CACHE_FILE.is_file():
        try:
            cached = json.loads(WARNINGS_CACHE_FILE.read_text(encoding="utf-8"))
            stale_cache = cached
            if now_epoch - cached.get("fetched_epoch", 0) < WARNINGS_CACHE_TTL:
                all_items = cached.get("items", [])
                updated_display = cached.get("updated_display", updated_display)
        except (OSError, ValueError):
            pass

    if all_items is None:
        try:
            async with httpx.AsyncClient(
                timeout=10.0,
                follow_redirects=True,
                headers=BOM_HEADERS,
            ) as client:
                resp = await client.get(BOM_WARNINGS_RSS_URL)
                resp.raise_for_status()
                xml_bytes = resp.content

            root = ET.fromstring(xml_bytes)
            parsed = []
            for item in root.findall("./channel/item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = item.findtext("pubDate")
                if not title or not link:
                    continue
                if not link.startswith(("http://", "https://")):
                    continue
                parsed.append({
                    "title": title,
                    "link": link,
                    "issued": _format_rss_pubdate(pub_date),
                    "severity": _classify_bom_severity(title),
                    "is_local": _is_relevant_bom_warning(title),
                })

            all_items = parsed
            cache_payload = {
                "fetched_epoch": now_epoch,
                "updated_display": updated_display,
                "items": all_items,
            }
            try:
                WARNINGS_CACHE_FILE.write_text(json.dumps(cache_payload), encoding="utf-8")
            except OSError:
                pass
        except (httpx.HTTPError, ET.ParseError):
            if stale_cache:
                all_items = stale_cache.get("items", [])
                updated_display = stale_cache.get("updated_display", updated_display)
            else:
                all_items = []

    if scope == "all":
        filtered = [
            w for w in all_items
            if not any(s in w["title"].lower() for s in ("cancellation", "cancelled"))
        ]
    else:
        filtered = [w for w in all_items if w.get("is_local")]

    # Put severe warnings first
    filtered.sort(key=lambda w: 0 if w["severity"] == "severe" else 1)

    highest = "none"
    if any(w["severity"] == "severe" for w in filtered):
        highest = "severe"
    elif filtered:
        highest = "watch"

    return {
        "active": bool(filtered),
        "highest_severity": highest,
        "updated_display": updated_display,
        "source_url": "https://www.bom.gov.au/qld/warnings.shtml",
        "warnings": [
            {
                "title": w["title"],
                "link": w["link"],
                "issued": w["issued"],
                "severity": w["severity"],
            }
            for w in filtered
        ],
    }

@app.get("/api/rainfall")
def get_rainfall_summary():
    now_local = datetime.now(TIMEZONE)
    now_epoch = time.time()
    today_date = now_local.date()
    today_iso = today_date.isoformat()

    if RAIN_CACHE_FILE.is_file():
        try:
            cached = json.loads(RAIN_CACHE_FILE.read_text(encoding="utf-8"))
            if (
                cached.get("date_iso") == today_iso
                and now_epoch - cached.get("fetched_epoch", 0) < RAIN_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    try:
        conn = get_db()
        with conn.cursor() as cur:
            unit_row = _safe_one(cur, "SELECT usUnits FROM archive ORDER BY dateTime DESC LIMIT 1")
            if not unit_row:
                raise HTTPException(status_code=404, detail="No WeeWX records found")
            units = unit_row["usUnits"]

            cur.execute("""
                SELECT dateTime, sum
                FROM archive_day_rain
                WHERE sum IS NOT NULL
                ORDER BY dateTime ASC
            """)
            rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    # Map each local calendar day to its exact rainfall in mm
    day_map = {}
    for row in rows:
        d = datetime.fromtimestamp(int(row["dateTime"]), tz=TIMEZONE).date()
        mm = _rain_to_mm_exact(row["sum"], units)
        day_map[d] = day_map.get(d, 0.0) + mm

    today_mm = day_map.get(today_date, 0.0)
    seven_day_start = today_date - timedelta(days=6)
    month_start = today_date.replace(day=1)
    year_start = today_date.replace(month=1, day=1)

    last_7d_mm = 0.0
    last_7d_wet = 0
    mtd_mm = 0.0
    mtd_wet = 0
    ytd_mm = 0.0
    ytd_wet = 0
    last_rain_date = None
    last_rain_mm = 0.0

    for d, mm in sorted(day_map.items()):
        is_wet = mm >= RAIN_DAY_THRESHOLD_MM
        if is_wet and d <= today_date:
            last_rain_date = d
            last_rain_mm = mm
        if seven_day_start <= d <= today_date:
            last_7d_mm += mm
            if is_wet:
                last_7d_wet += 1
        if month_start <= d <= today_date:
            mtd_mm += mm
            if is_wet:
                mtd_wet += 1
        if year_start <= d <= today_date:
            ytd_mm += mm
            if is_wet:
                ytd_wet += 1

    # Current consecutive dry or wet streak ending today
    streak_type = "wet" if today_mm >= RAIN_DAY_THRESHOLD_MM else "dry"
    streak_days = 0
    streak_start = today_date
    cursor = today_date

    while True:
        if cursor == today_date:
            mm = today_mm
        elif cursor in day_map:
            mm = day_map[cursor]
        else:
            break

        is_wet = mm >= RAIN_DAY_THRESHOLD_MM
        if (streak_type == "wet" and is_wet) or (streak_type == "dry" and not is_wet):
            streak_days += 1
            streak_start = cursor
            cursor -= timedelta(days=1)
        else:
            break

    # All-time longest dry and wet streaks (strictly consecutive recorded days)
    scan_map = dict(day_map)
    if today_date not in scan_map:
        scan_map[today_date] = today_mm

    longest_dry = {"days": 0, "start": None, "end": None}
    longest_wet = {"days": 0, "start": None, "end": None}

    prev_date = None
    run_type = None
    run_len = 0
    run_start = None

    for d in sorted(scan_map.keys()):
        if d > today_date:
            continue
        day_type = "wet" if scan_map[d] >= RAIN_DAY_THRESHOLD_MM else "dry"
        if prev_date is not None and (d - prev_date).days == 1 and day_type == run_type:
            run_len += 1
        else:
            run_type = day_type
            run_len = 1
            run_start = d

        target = longest_wet if run_type == "wet" else longest_dry
        if run_len >= target["days"]:
            target["days"] = run_len
            target["start"] = _fmt_day(run_start)
            target["end"] = _fmt_day(d)

        prev_date = d

    last_rain_payload = None
    if last_rain_date is not None:
        last_rain_payload = {
            "mm": round(last_rain_mm, 1),
            "date": _fmt_day(last_rain_date),
            "days_ago": max(0, (today_date - last_rain_date).days),
        }

    payload = {
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "threshold_mm": RAIN_DAY_THRESHOLD_MM,
        "totals": {
            "today_mm": round(today_mm, 1),
            "last_7d_mm": round(last_7d_mm, 1),
            "last_7d_wet_days": last_7d_wet,
            "mtd_mm": round(mtd_mm, 1),
            "mtd_wet_days": mtd_wet,
            "mtd_label": now_local.strftime("%B"),
            "ytd_mm": round(ytd_mm, 1),
            "ytd_wet_days": ytd_wet,
            "ytd_label": now_local.strftime("%Y"),
        },
        "current_streak": {
            "type": streak_type,
            "days": streak_days,
            "since": _fmt_day(streak_start),
        },
        "last_rain": last_rain_payload,
        "records": {
            "longest_dry": longest_dry,
            "longest_wet": longest_wet,
        },
    }

    try:
        RAIN_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

def _avg_or_none(vals: list[float], digits: int = 1) -> float | None:
    if not vals:
        return None
    return round(sum(vals) / len(vals), digits)


@app.get("/api/on-this-day")
def get_on_this_day():
    now_local = datetime.now(TIMEZONE)
    now_epoch = time.time()
    today_date = now_local.date()
    today_iso = today_date.isoformat()

    if ON_THIS_DAY_CACHE_FILE.is_file():
        try:
            cached = json.loads(ON_THIS_DAY_CACHE_FILE.read_text(encoding="utf-8"))
            if (
                cached.get("date_iso") == today_iso
                and now_epoch - cached.get("fetched_epoch", 0) < ON_THIS_DAY_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    try:
        conn = get_db()
        with conn.cursor() as cur:
            unit_row = _safe_one(cur, "SELECT usUnits FROM archive ORDER BY dateTime DESC LIMIT 1")
            if not unit_row:
                raise HTTPException(status_code=404, detail="No WeeWX records found")
            units = unit_row["usUnits"]

            if OUTTEMP_VALID_SINCE_EPOCH is not None:
                cur.execute(
                    """
                    SELECT dateTime, min, max
                    FROM archive_day_outTemp
                    WHERE (min IS NOT NULL OR max IS NOT NULL)
                      AND dateTime >= %s
                    ORDER BY dateTime ASC
                    """,
                    (OUTTEMP_VALID_SINCE_EPOCH,),
                )
            else:
                cur.execute("""
                    SELECT dateTime, min, max
                    FROM archive_day_outTemp
                    WHERE min IS NOT NULL OR max IS NOT NULL
                    ORDER BY dateTime ASC
                """)
            temp_rows = cur.fetchall() or []

            cur.execute("""
                SELECT dateTime, sum
                FROM archive_day_rain
                WHERE sum IS NOT NULL
                ORDER BY dateTime ASC
            """)
            rain_rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    temp_by_date: dict = {}
    for row in temp_rows:
        d = datetime.fromtimestamp(int(row["dateTime"]), tz=TIMEZONE).date()
        t_min = to_metric(row["min"], "temp", units) if row["min"] is not None else None
        t_max = to_metric(row["max"], "temp", units) if row["max"] is not None else None
        if d in temp_by_date:
            prev = temp_by_date[d]
            if t_min is not None:
                prev["min"] = t_min if prev["min"] is None else min(prev["min"], t_min)
            if t_max is not None:
                prev["max"] = t_max if prev["max"] is None else max(prev["max"], t_max)
        else:
            temp_by_date[d] = {"min": t_min, "max": t_max}

    rain_by_date: dict = {}
    for row in rain_rows:
        d = datetime.fromtimestamp(int(row["dateTime"]), tz=TIMEZONE).date()
        mm = _rain_to_mm_exact(row["sum"], units)
        rain_by_date[d] = rain_by_date.get(d, 0.0) + mm

    all_dates = list(temp_by_date.keys()) + list(rain_by_date.keys())
    first_date = min(all_dates) if all_dates else None
    first_record_label = first_date.strftime("%b %Y") if first_date else "--"

    cur_year = today_date.year
    cur_month = today_date.month
    cur_day = today_date.day

    # Today's values & current month-to-date rainfall
    today_temp = temp_by_date.get(today_date, {})
    today_high = today_temp.get("max")
    today_low = today_temp.get("min")
    today_rain = round(rain_by_date.get(today_date, 0.0), 1)

    today_mtd_days = [
        mm for d, mm in rain_by_date.items()
        if d.year == cur_year and d.month == cur_month and 1 <= d.day <= cur_day
    ]
    today_mtd_rain = round(sum(today_mtd_days), 1)
    today_mtd_wet = sum(1 for mm in today_mtd_days if mm >= RAIN_DAY_THRESHOLD_MM)

    # Identify all prior years with data on this date or in this month-to-date window
    prior_year_set = set()
    for d in temp_by_date:
        if d.year < cur_year and d.month == cur_month and d.day == cur_day:
            prior_year_set.add(d.year)
    for d in rain_by_date:
        if d.year < cur_year and d.month == cur_month and 1 <= d.day <= cur_day:
            prior_year_set.add(d.year)

    years_breakdown = []
    for y in sorted(prior_year_set, reverse=True):
        day_temp = None
        for d, vals in temp_by_date.items():
            if d.year == y and d.month == cur_month and d.day == cur_day:
                day_temp = vals
                break

        day_rain_val = None
        for d, mm in rain_by_date.items():
            if d.year == y and d.month == cur_month and d.day == cur_day:
                day_rain_val = round(mm, 1)
                break

        mtd_entries = [
            mm for d, mm in rain_by_date.items()
            if d.year == y and d.month == cur_month and 1 <= d.day <= cur_day
        ]
        mtd_days_recorded = len(mtd_entries)
        mtd_mm = round(sum(mtd_entries), 1) if mtd_days_recorded > 0 else None
        mtd_wet = sum(1 for mm in mtd_entries if mm >= RAIN_DAY_THRESHOLD_MM)
        # Flag partial MTD windows (e.g. station startup month)
        mtd_partial = cur_day >= 3 and 0 < mtd_days_recorded < (cur_day - 1)

        years_breakdown.append({
            "year": y,
            "high_c": day_temp["max"] if day_temp else None,
            "low_c": day_temp["min"] if day_temp else None,
            "rain_mm": day_rain_val,
            "mtd_rain_mm": mtd_mm,
            "mtd_wet_days": mtd_wet,
            "mtd_days_recorded": mtd_days_recorded,
            "mtd_partial": mtd_partial,
        })

    # High temp comparison
    high_samples = [(r["high_c"], r["year"]) for r in years_breakdown if r["high_c"] is not None]
    high_avg = _avg_or_none([v for v, _ in high_samples], 1)
    high_delta = round(today_high - high_avg, 1) if (today_high is not None and high_avg is not None) else None
    high_max = max(high_samples, key=lambda x: (x[0], x[1])) if high_samples else None
    high_min = min(high_samples, key=lambda x: (x[0], -x[1])) if high_samples else None

    # Low temp comparison
    low_samples = [(r["low_c"], r["year"]) for r in years_breakdown if r["low_c"] is not None]
    low_avg = _avg_or_none([v for v, _ in low_samples], 1)
    low_delta = round(today_low - low_avg, 1) if (today_low is not None and low_avg is not None) else None
    low_min = min(low_samples, key=lambda x: (x[0], -x[1])) if low_samples else None
    low_max = max(low_samples, key=lambda x: (x[0], x[1])) if low_samples else None

    # Same-day rainfall comparison
    rain_samples = [(r["rain_mm"], r["year"]) for r in years_breakdown if r["rain_mm"] is not None]
    rain_avg = _avg_or_none([v for v, _ in rain_samples], 1)
    rain_delta = round(today_rain - rain_avg, 1) if rain_avg is not None else None
    rain_wettest = max(rain_samples, key=lambda x: (x[0], x[1])) if rain_samples else None
    rain_wet_years = sum(1 for v, _ in rain_samples if v >= RAIN_DAY_THRESHOLD_MM)

    # Month-to-date rainfall comparison (prefer complete prior windows when available)
    mtd_full = [
        (r["mtd_rain_mm"], r["year"])
        for r in years_breakdown
        if r["mtd_rain_mm"] is not None and not r["mtd_partial"]
    ]
    mtd_all = [
        (r["mtd_rain_mm"], r["year"])
        for r in years_breakdown
        if r["mtd_rain_mm"] is not None
    ]
    mtd_samples = mtd_full if mtd_full else mtd_all
    mtd_uses_partial = not mtd_full and bool(mtd_all)
    mtd_avg = _avg_or_none([v for v, _ in mtd_samples], 1)
    mtd_delta = round(today_mtd_rain - mtd_avg, 1) if mtd_avg is not None else None
    mtd_pct_of_avg = int(round((today_mtd_rain / mtd_avg) * 100)) if (mtd_avg is not None and mtd_avg > 0) else None
    mtd_wettest = max(mtd_samples, key=lambda x: (x[0], x[1])) if mtd_samples else None
    mtd_driest = min(mtd_samples, key=lambda x: (x[0], -x[1])) if mtd_samples else None

    month_abbr = now_local.strftime("%b")
    mtd_window_label = f"1 {month_abbr}" if cur_day == 1 else f"1–{cur_day} {month_abbr}"

    payload = {
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "date_label": now_local.strftime("%d %B").lstrip("0"),
        "mtd_window_label": mtd_window_label,
        "current_year": cur_year,
        "prior_years_count": len(years_breakdown),
        "first_record_label": first_record_label,
        "high": {
            "today": today_high,
            "avg": high_avg,
            "delta": high_delta,
            "years_count": len(high_samples),
            "record_high": {"val": high_max[0], "year": high_max[1]} if high_max else None,
            "record_low": {"val": high_min[0], "year": high_min[1]} if high_min else None,
        },
        "low": {
            "today": today_low,
            "avg": low_avg,
            "delta": low_delta,
            "years_count": len(low_samples),
            "record_low": {"val": low_min[0], "year": low_min[1]} if low_min else None,
            "record_high": {"val": low_max[0], "year": low_max[1]} if low_max else None,
        },
        "rain_day": {
            "today": today_rain,
            "avg": rain_avg,
            "delta": rain_delta,
            "years_count": len(rain_samples),
            "wet_years": rain_wet_years,
            "wettest": {"val": rain_wettest[0], "year": rain_wettest[1]} if rain_wettest else None,
        },
        "rain_mtd": {
            "today": today_mtd_rain,
            "today_wet_days": today_mtd_wet,
            "avg": mtd_avg,
            "delta": mtd_delta,
            "pct_of_avg": mtd_pct_of_avg,
            "years_count": len(mtd_samples),
            "uses_partial": mtd_uses_partial,
            "wettest": {"val": mtd_wettest[0], "year": mtd_wettest[1]} if mtd_wettest else None,
            "driest": {"val": mtd_driest[0], "year": mtd_driest[1]} if mtd_driest else None,
        },
        "years": years_breakdown[:10],
    }

    try:
        ON_THIS_DAY_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

@app.get("/api/climate/matrix")
def get_climate_matrix():
    now_local = datetime.now(TIMEZONE)
    now_epoch = time.time()
    today_date = now_local.date()
    today_iso = today_date.isoformat()

    if CLIMATE_MATRIX_CACHE_FILE.is_file():
        try:
            cached = json.loads(CLIMATE_MATRIX_CACHE_FILE.read_text(encoding="utf-8"))
            if (
                cached.get("date_iso") == today_iso
                and now_epoch - cached.get("fetched_epoch", 0) < CLIMATE_MATRIX_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    try:
        conn = get_db()
        with conn.cursor() as cur:
            unit_row = _safe_one(
                cur, "SELECT usUnits FROM archive ORDER BY dateTime DESC LIMIT 1"
            )
            if not unit_row:
                raise HTTPException(status_code=404, detail="No WeeWX records found")
            units = unit_row["usUnits"]

            cur.execute("""
                SELECT dateTime, sum
                FROM archive_day_rain
                WHERE sum IS NOT NULL
                ORDER BY dateTime ASC
            """)
            rain_rows = cur.fetchall() or []

            if OUTTEMP_VALID_SINCE_EPOCH is not None:
                cur.execute(
                    """
                    SELECT dateTime, min, max
                    FROM archive_day_outTemp
                    WHERE (min IS NOT NULL OR max IS NOT NULL)
                      AND dateTime >= %s
                    ORDER BY dateTime ASC
                    """,
                    (OUTTEMP_VALID_SINCE_EPOCH,),
                )
            else:
                cur.execute("""
                    SELECT dateTime, min, max
                    FROM archive_day_outTemp
                    WHERE min IS NOT NULL OR max IS NOT NULL
                    ORDER BY dateTime ASC
                """)
            temp_rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    rain_by_date: dict = {}
    for row in rain_rows:
        d = datetime.fromtimestamp(int(row["dateTime"]), tz=TIMEZONE).date()
        if d > today_date:
            continue
        rain_by_date[d] = rain_by_date.get(d, 0.0) + _rain_to_mm_exact(row["sum"], units)

    temp_by_date: dict = {}
    for row in temp_rows:
        d = datetime.fromtimestamp(int(row["dateTime"]), tz=TIMEZONE).date()
        if d > today_date:
            continue
        t_min = to_metric(row["min"], "temp", units) if row["min"] is not None else None
        t_max = to_metric(row["max"], "temp", units) if row["max"] is not None else None
        if d in temp_by_date:
            prev = temp_by_date[d]
            if t_min is not None:
                prev["min"] = t_min if prev["min"] is None else min(prev["min"], t_min)
            if t_max is not None:
                prev["max"] = t_max if prev["max"] is None else max(prev["max"], t_max)
        else:
            temp_by_date[d] = {"min": t_min, "max": t_max}

    all_dates = list(rain_by_date.keys()) + list(temp_by_date.keys())
    month_labels = [calendar.month_abbr[m] for m in range(1, 13)]

    if not all_dates:
        return {
            "date_iso": today_iso,
            "fetched_epoch": now_epoch,
            "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
            "first_record_label": "--",
            "months": month_labels,
            "years": [],
            "averages": {"months": [None] * 12, "annual": None},
            "extremes": {},
            "scales": {},
        }

    first_date = min(all_dates)
    min_year = first_date.year
    max_year = today_date.year

    rain_buckets: dict[tuple[int, int], list[float]] = {}
    for d, mm in rain_by_date.items():
        rain_buckets.setdefault((d.year, d.month), []).append(mm)

    temp_high_buckets: dict[tuple[int, int], list[float]] = {}
    temp_low_buckets: dict[tuple[int, int], list[float]] = {}
    for d, vals in temp_by_date.items():
        if vals["max"] is not None:
            temp_high_buckets.setdefault((d.year, d.month), []).append(vals["max"])
        if vals["min"] is not None:
            temp_low_buckets.setdefault((d.year, d.month), []).append(vals["min"])

    years_out = []
    cells_by_month: dict[int, list[dict]] = {m: [] for m in range(1, 13)}
    all_cells: list[dict] = []

    for y in range(max_year, min_year - 1, -1):
        month_cells = []
        yr_rain_vals: list[float] = []
        yr_wet_days = 0
        yr_high_vals: list[float] = []
        yr_low_vals: list[float] = []
        yr_days_recorded = 0

        for m in range(1, 13):
            is_future = (y == today_date.year and m > today_date.month)
            is_current = (y == today_date.year and m == today_date.month)
            expected_days = calendar.monthrange(y, m)[1]

            r_list = rain_buckets.get((y, m), [])
            hi_list = temp_high_buckets.get((y, m), [])
            lo_list = temp_low_buckets.get((y, m), [])

            if is_future or (not r_list and not hi_list and not lo_list):
                month_cells.append(None)
                continue

            days_recorded = max(len(r_list), len(hi_list), len(lo_list))
            temp_days = max(len(hi_list), len(lo_list))
            is_partial = is_current or (days_recorded < expected_days - 3)

            rain_mm = round(sum(r_list), 1) if r_list else None
            wet_days = sum(1 for mm in r_list if mm >= RAIN_DAY_THRESHOLD_MM) if r_list else 0
            mean_high = round(sum(hi_list) / len(hi_list), 1) if hi_list else None
            mean_low = round(sum(lo_list) / len(lo_list), 1) if lo_list else None

            if r_list:
                yr_rain_vals.extend(r_list)
                yr_wet_days += wet_days
            if hi_list:
                yr_high_vals.extend(hi_list)
            if lo_list:
                yr_low_vals.extend(lo_list)
            yr_days_recorded += days_recorded

            cell = {
                "year": y,
                "month": m,
                "rain_mm": rain_mm,
                "wet_days": wet_days,
                "mean_high_c": mean_high,
                "mean_low_c": mean_low,
                "days_recorded": days_recorded,
                "expected_days": expected_days,
                "temp_days": temp_days,
                "is_current": is_current,
                "is_partial": is_partial,
            }
            month_cells.append(cell)
            cells_by_month[m].append(cell)
            all_cells.append(cell)

        expected_year_days = 366 if calendar.isleap(y) else 365
        annual_partial = (y == today_date.year) or (yr_days_recorded < expected_year_days - 10)

        years_out.append({
            "year": y,
            "is_current": y == today_date.year,
            "months": month_cells,
            "annual": {
                "rain_mm": round(sum(yr_rain_vals), 1) if yr_rain_vals else None,
                "wet_days": yr_wet_days,
                "mean_high_c": round(sum(yr_high_vals) / len(yr_high_vals), 1) if yr_high_vals else None,
                "mean_low_c": round(sum(yr_low_vals) / len(yr_low_vals), 1) if yr_low_vals else None,
                "days_recorded": yr_days_recorded,
                "is_partial": annual_partial,
            },
        })

    avg_months = []
    for m in range(1, 13):
        m_cells = cells_by_month[m]
        if not m_cells:
            avg_months.append(None)
            continue

        rain_complete = [c["rain_mm"] for c in m_cells if c["rain_mm"] is not None and not c["is_partial"]]
        rain_all = [c["rain_mm"] for c in m_cells if c["rain_mm"] is not None]
        rain_pool = rain_complete if rain_complete else rain_all
        rain_avg_partial = (not rain_complete) and bool(rain_all)

        hi_complete = [c["mean_high_c"] for c in m_cells if c["mean_high_c"] is not None and c["temp_days"] >= 10]
        hi_all = [c["mean_high_c"] for c in m_cells if c["mean_high_c"] is not None]
        hi_pool = hi_complete if hi_complete else hi_all

        lo_complete = [c["mean_low_c"] for c in m_cells if c["mean_low_c"] is not None and c["temp_days"] >= 10]
        lo_all = [c["mean_low_c"] for c in m_cells if c["mean_low_c"] is not None]
        lo_pool = lo_complete if lo_complete else lo_all

        avg_months.append({
            "month": m,
            "rain_mm": _avg_or_none(rain_pool, 1),
            "rain_years": len(rain_pool),
            "rain_partial": rain_avg_partial,
            "mean_high_c": _avg_or_none(hi_pool, 1),
            "high_years": len(hi_pool),
            "mean_low_c": _avg_or_none(lo_pool, 1),
            "low_years": len(lo_pool),
        })

    complete_yr_rain = [yr["annual"]["rain_mm"] for yr in years_out if yr["annual"]["rain_mm"] is not None and not yr["annual"]["is_partial"]]
    complete_yr_hi = [yr["annual"]["mean_high_c"] for yr in years_out if yr["annual"]["mean_high_c"] is not None and not yr["annual"]["is_partial"]]
    complete_yr_lo = [yr["annual"]["mean_low_c"] for yr in years_out if yr["annual"]["mean_low_c"] is not None and not yr["annual"]["is_partial"]]

    monthly_rain_avgs = [a["rain_mm"] for a in avg_months if a and a["rain_mm"] is not None]
    monthly_hi_avgs = [a["mean_high_c"] for a in avg_months if a and a["mean_high_c"] is not None]
    monthly_lo_avgs = [a["mean_low_c"] for a in avg_months if a and a["mean_low_c"] is not None]

    if complete_yr_rain:
        annual_avg_rain = _avg_or_none(complete_yr_rain, 1)
        annual_rain_mode = f"{len(complete_yr_rain)}-yr avg"
    elif len(monthly_rain_avgs) == 12:
        annual_avg_rain = round(sum(monthly_rain_avgs), 1)
        annual_rain_mode = "12-mo sum"
    else:
        annual_avg_rain = None
        annual_rain_mode = ""

    annual_avg_hi = _avg_or_none(complete_yr_hi, 1) if complete_yr_hi else _avg_or_none(monthly_hi_avgs, 1)
    annual_avg_lo = _avg_or_none(complete_yr_lo, 1) if complete_yr_lo else _avg_or_none(monthly_lo_avgs, 1)

    rain_cells = [c for c in all_cells if c["rain_mm"] is not None]
    rain_complete_cells = [c for c in rain_cells if not c["is_partial"]]

    hi_cells = [c for c in all_cells if c["mean_high_c"] is not None and c["temp_days"] >= 10]
    if not hi_cells:
        hi_cells = [c for c in all_cells if c["mean_high_c"] is not None]

    lo_cells = [c for c in all_cells if c["mean_low_c"] is not None and c["temp_days"] >= 10]
    if not lo_cells:
        lo_cells = [c for c in all_cells if c["mean_low_c"] is not None]

    def _pack_extreme(cell: dict | None, key: str) -> dict | None:
        if not cell:
            return None
        return {
            "year": cell["year"],
            "month": cell["month"],
            "label": f"{calendar.month_abbr[cell['month']]} {cell['year']}",
            "val": cell[key],
        }

    wettest_cell = max(rain_cells, key=lambda c: (c["rain_mm"], c["year"], c["month"])) if rain_cells else None
    driest_cell = min(rain_complete_cells, key=lambda c: (c["rain_mm"], -c["year"], -c["month"])) if rain_complete_cells else None
    hottest_hi_cell = max(hi_cells, key=lambda c: (c["mean_high_c"], c["year"], c["month"])) if hi_cells else None
    coolest_hi_cell = min(hi_cells, key=lambda c: (c["mean_high_c"], -c["year"], -c["month"])) if hi_cells else None
    warmest_lo_cell = max(lo_cells, key=lambda c: (c["mean_low_c"], c["year"], c["month"])) if lo_cells else None
    coolest_lo_cell = min(lo_cells, key=lambda c: (c["mean_low_c"], -c["year"], -c["month"])) if lo_cells else None

    all_rain_nums = [c["rain_mm"] for c in rain_cells]
    all_hi_nums = [c["mean_high_c"] for c in all_cells if c["mean_high_c"] is not None]
    all_lo_nums = [c["mean_low_c"] for c in all_cells if c["mean_low_c"] is not None]

    payload = {
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "first_record_label": first_date.strftime("%b %Y"),
        "years_span": len(years_out),
        "months": month_labels,
        "years": years_out,
        "averages": {
            "months": avg_months,
            "annual": {
                "rain_mm": annual_avg_rain,
                "rain_mode": annual_rain_mode,
                "mean_high_c": annual_avg_hi,
                "mean_low_c": annual_avg_lo,
            },
        },
        "extremes": {
            "wettest_month": _pack_extreme(wettest_cell, "rain_mm"),
            "driest_month": _pack_extreme(driest_cell, "rain_mm"),
            "hottest_high": _pack_extreme(hottest_hi_cell, "mean_high_c"),
            "coolest_high": _pack_extreme(coolest_hi_cell, "mean_high_c"),
            "warmest_low": _pack_extreme(warmest_lo_cell, "mean_low_c"),
            "coolest_low": _pack_extreme(coolest_lo_cell, "mean_low_c"),
        },
        "scales": {
            "rain": {"min": min(all_rain_nums) if all_rain_nums else 0.0, "max": max(all_rain_nums) if all_rain_nums else 100.0},
            "mean_high": {"min": min(all_hi_nums) if all_hi_nums else 18.0, "max": max(all_hi_nums) if all_hi_nums else 35.0},
            "mean_low": {"min": min(all_lo_nums) if all_lo_nums else 5.0, "max": max(all_lo_nums) if all_lo_nums else 24.0},
        },
    }

    try:
        CLIMATE_MATRIX_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

def _parse_creek_float(raw) -> float | None:
    if raw is None:
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or val < -50.0 or val > 500.0:
        return None
    return val


async def _resolve_kedron_sensor_ids(client: httpx.AsyncClient) -> dict[str, str]:
    now_epoch = time.time()
    if CREEK_META_CACHE_FILE.is_file():
        try:
            cached = json.loads(CREEK_META_CACHE_FILE.read_text(encoding="utf-8"))
            if now_epoch - cached.get("fetched_epoch", 0) < CREEK_META_CACHE_TTL:
                mapping = cached.get("mapping")
                if isinstance(mapping, dict) and mapping:
                    return mapping
        except (OSError, ValueError):
            pass

    mapping: dict[str, str] = {}
    for g in KEDRON_GAUGES:
        if g.get("fallback_sensor_id"):
            mapping[g["key"]] = g["fallback_sensor_id"]

    try:
        resp = await client.get(
            BCC_META_URL,
            params={
                "where": "sensor_type='Stream Height AHD'",
                "limit": 100,
            },
        )
        resp.raise_for_status()
        records = resp.json().get("results", [])

        for g in KEDRON_GAUGES:
            matched_id = None
            for rec in records:
                loc_id = str(rec.get("location_id") or "").strip()
                loc_name = str(rec.get("location_name") or "").lower()
                if loc_id == g["location_id"] or g["name_match"] in loc_name:
                    sid = str(rec.get("sensor_id") or "").strip()
                    if sid:
                        matched_id = sid
                        break
            if matched_id:
                mapping[g["key"]] = matched_id

        if mapping:
            try:
                CREEK_META_CACHE_FILE.write_text(
                    json.dumps({"fetched_epoch": now_epoch, "mapping": mapping}),
                    encoding="utf-8",
                )
            except OSError:
                pass
    except (httpx.HTTPError, ValueError):
        pass

    return mapping


def _classify_creek_status(
    current_m: float | None,
    delta_1h: float | None,
    minor_m: float,
    moderate_m: float,
    major_m: float,
) -> dict:
    if current_m is None:
        return {"code": "unknown", "label": "No Data"}
    if current_m >= major_m:
        return {"code": "major", "label": "Major Flood"}
    if current_m >= moderate_m:
        return {"code": "moderate", "label": "Moderate Flood"}
    if current_m >= minor_m:
        return {"code": "minor", "label": "Minor Flood"}
    if current_m >= (minor_m - 1.0) or (
        delta_1h is not None and delta_1h >= 0.30 and current_m >= (minor_m - 1.8)
    ):
        return {"code": "watch", "label": "Rising / Watch"}
    return {"code": "normal", "label": "Normal"}


def _build_creek_preview(now_local: datetime) -> dict:
    now_epoch = time.time()
    measured_str = now_local.strftime("%I:%M %p").lstrip("0")

    def _mock_spark(base_v: float, cur_v: float) -> list[dict]:
        pts = []
        steps = 24
        for i in range(steps + 1):
            t = now_local - timedelta(hours=(steps - i))
            frac = (i / steps) ** 2.4
            v = base_v + (cur_v - base_v) * frac
            pts.append({
                "t": t.strftime("%I:%M %p").lstrip("0"),
                "v": round(v, 2),
            })
        return pts

    samples = [
        {
            "gauge": KEDRON_GAUGES[0],
            "sensor_id": "E1540",
            "current_m": 35.24,
            "delta_1h": 0.82,
            "status": {"code": "moderate", "label": "Moderate Flood"},
        },
        {
            "gauge": KEDRON_GAUGES[1],
            "sensor_id": "E1550",
            "current_m": 10.85,
            "delta_1h": 0.46,
            "status": {"code": "minor", "label": "Minor Flood"},
        },
    ]

    gauges_out = []
    for s in samples:
        g = s["gauge"]
        cur = s["current_m"]
        d1h = s["delta_1h"]
        spark = _mock_spark(g["base_m"] + 0.15, cur)
        gauges_out.append({
            "key": g["key"],
            "name": f"{g['name']} (Preview)",
            "subtitle": g["subtitle"],
            "sensor_id": s["sensor_id"],
            "location_id": g["location_id"],
            "available": True,
            "current_m": cur,
            "measured_display": measured_str,
            "age_minutes": 2,
            "delta_1h": d1h,
            "trend": "rising",
            "trend_label": f"Rising +{d1h:.2f} m/h",
            "min_24h": round(g["base_m"] + 0.15, 2),
            "max_24h": cur,
            "headroom_minor_m": round(g["minor_m"] - cur, 2),
            "status": s["status"],
            "thresholds": {
                "base_m": g["base_m"],
                "minor_m": g["minor_m"],
                "moderate_m": g["moderate_m"],
                "major_m": g["major_m"],
            },
            "sparkline": spark,
        })

    return {
        "fetched_epoch": now_epoch,
        "updated_display": measured_str,
        "highest_status": {"code": "moderate", "label": "Moderate Flood"},
        "source_name": "Brisbane City Council (Preview)",
        "source_url": "https://data.brisbane.qld.gov.au/explore/dataset/telemetry-sensors-rainfall-and-stream-heights-observations/",
        "gauges": gauges_out,
    }


@app.get("/api/creek")
async def get_kedron_brook(preview: str | None = Query(default=None)):
    now_local = datetime.now(TIMEZONE)
    if preview in ("flood", "all"):
        return _build_creek_preview(now_local)

    now_epoch = time.time()
    stale_cache = None

    if CREEK_CACHE_FILE.is_file():
        try:
            cached = json.loads(CREEK_CACHE_FILE.read_text(encoding="utf-8"))
            stale_cache = cached
            if now_epoch - cached.get("fetched_epoch", 0) < CREEK_CACHE_TTL:
                return cached
        except (OSError, ValueError):
            pass

    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            sensor_map = await _resolve_kedron_sensor_ids(client)
            sensor_ids = [sensor_map[g["key"]] for g in KEDRON_GAUGES if g["key"] in sensor_map]
            if not sensor_ids:
                raise ValueError("Unable to resolve Kedron Brook sensor IDs")

            in_clause = ",".join(f"'{sid}'" for sid in sensor_ids)
            resp = await client.get(
                BCC_OBS_URL,
                params={
                    "select": "measured,gauge,value",
                    "where": f"gauge IN ({in_clause})",
                    "order_by": "measured DESC",
                    "limit": 650,
                },
            )
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list):
                rows = rows.get("results", []) if isinstance(rows, dict) else []
    except (httpx.HTTPError, ValueError) as exc:
        if stale_cache:
            return stale_cache
        raise HTTPException(status_code=503, detail=f"BCC creek telemetry error: {exc}")

    cutoff_24h = now_epoch - 24 * 3600
    series_by_sensor: dict[str, list[tuple[int, float]]] = {sid: [] for sid in sensor_ids}

    for row in rows:
        sid = str(row.get("gauge") or "").strip()
        if sid not in series_by_sensor:
            continue
        val = _parse_creek_float(row.get("value"))
        ts_raw = row.get("measured")
        if val is None or not ts_raw:
            continue
        try:
            dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).astimezone(TIMEZONE)
            ep = int(dt.timestamp())
        except ValueError:
            continue
        if ep >= cutoff_24h:
            series_by_sensor[sid].append((ep, val))

    gauges_out = []
    severity_rank = {"unknown": 0, "normal": 1, "watch": 2, "minor": 3, "moderate": 4, "major": 5}
    highest_status = {"code": "normal", "label": "Normal"}

    for g in KEDRON_GAUGES:
        sid = sensor_map.get(g["key"])
        pts = sorted(series_by_sensor.get(sid, []), key=lambda x: x[0]) if sid else []

        # Deduplicate timestamps
        dedup: list[tuple[int, float]] = []
        for ep, val in pts:
            if dedup and dedup[-1][0] == ep:
                dedup[-1] = (ep, val)
            else:
                dedup.append((ep, val))
        pts = dedup

        if not pts:
            gauges_out.append({
                "key": g["key"],
                "name": g["name"],
                "subtitle": g["subtitle"],
                "sensor_id": sid,
                "location_id": g["location_id"],
                "available": False,
                "status": {"code": "unknown", "label": "No Data"},
                "thresholds": {
                    "base_m": g["base_m"],
                    "minor_m": g["minor_m"],
                    "moderate_m": g["moderate_m"],
                    "major_m": g["major_m"],
                },
            })
            continue

        latest_ep, latest_val = pts[-1]
        latest_dt = datetime.fromtimestamp(latest_ep, tz=TIMEZONE)
        age_min = max(0, int(round((now_epoch - latest_ep) / 60)))

        # Find reading closest to 60 minutes prior (within 30–120 min window)
        target_ep = latest_ep - 3600
        ref_candidates = [p for p in pts[:-1] if 1800 <= (latest_ep - p[0]) <= 7200]
        delta_1h = None
        if ref_candidates:
            ref_ep, ref_val = min(ref_candidates, key=lambda p: abs(p[0] - target_ep))
            delta_1h = round(latest_val - ref_val, 2)

        if delta_1h is None:
            trend = "steady"
            trend_label = "Steady"
        elif delta_1h >= 0.05:
            trend = "rising"
            trend_label = f"Rising +{delta_1h:.2f} m/h"
        elif delta_1h <= -0.05:
            trend = "falling"
            trend_label = f"Falling {delta_1h:.2f} m/h"
        else:
            trend = "steady"
            trend_label = "Steady"

        vals_24h = [v for _, v in pts]
        min_24h = round(min(vals_24h), 2)
        max_24h = round(max(vals_24h), 2)
        headroom_minor = round(g["minor_m"] - latest_val, 2)

        status_info = _classify_creek_status(
            latest_val, delta_1h, g["minor_m"], g["moderate_m"], g["major_m"]
        )
        if severity_rank.get(status_info["code"], 0) > severity_rank.get(highest_status["code"], 0):
            highest_status = status_info

        # Downsample sparkline cleanly to ~48 points while preserving the latest point
        step = max(1, len(pts) // 48)
        sampled = pts[::step]
        if sampled[-1][0] != pts[-1][0]:
            sampled.append(pts[-1])

        spark = [
            {
                "t": datetime.fromtimestamp(ep, tz=TIMEZONE).strftime("%I:%M %p").lstrip("0"),
                "v": round(val, 2),
            }
            for ep, val in sampled
        ]

        gauges_out.append({
            "key": g["key"],
            "name": g["name"],
            "subtitle": g["subtitle"],
            "sensor_id": sid,
            "location_id": g["location_id"],
            "available": True,
            "current_m": round(latest_val, 2),
            "measured_display": latest_dt.strftime("%I:%M %p").lstrip("0"),
            "age_minutes": age_min,
            "delta_1h": delta_1h,
            "trend": trend,
            "trend_label": trend_label,
            "min_24h": min_24h,
            "max_24h": max_24h,
            "headroom_minor_m": headroom_minor,
            "status": status_info,
            "thresholds": {
                "base_m": g["base_m"],
                "minor_m": g["minor_m"],
                "moderate_m": g["moderate_m"],
                "major_m": g["major_m"],
            },
            "sparkline": spark,
        })

    payload = {
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "highest_status": highest_status,
        "source_name": "Brisbane City Council",
        "source_url": "https://data.brisbane.qld.gov.au/explore/dataset/telemetry-sensors-rainfall-and-stream-heights-observations/",
        "gauges": gauges_out,
    }

    try:
        CREEK_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

@app.get("/api/creek/cameras")
def get_corridor_cameras():
    return {
        "attribution": "© State of Queensland (TMR) · QLDTraffic",
        "cameras": [
            {
                "id": c["id"],
                "label": c["label"],
                "title": c["title"],
                "direction": c["direction"],
            }
            for c in KEDRON_CORRIDOR_CAMS
        ],
    }


@app.get("/api/creek/cam/{cam_id}")
async def get_corridor_cam_image(
    cam_id: str,
    force: int = Query(default=0),
):
    cam = next((c for c in KEDRON_CORRIDOR_CAMS if c["id"] == cam_id), None)
    if not cam:
        raise HTTPException(status_code=404, detail="Unknown camera ID")

    no_cache_headers = {"Cache-Control": "no-store, no-cache"}
    cache_file = CORRIDOR_CAM_CACHE_DIR / f"weatherwall_corridor_cam_{cam_id}.jpg"
    now_epoch = time.time()

    if not force and cache_file.is_file():
        try:
            if now_epoch - cache_file.stat().st_mtime < CORRIDOR_CAM_CACHE_TTL:
                return Response(
                    content=cache_file.read_bytes(),
                    media_type="image/jpeg",
                    headers=no_cache_headers,
                )
        except OSError:
            pass

    try:
        async with httpx.AsyncClient(
            timeout=10.0,
            follow_redirects=True,
            headers={"User-Agent": "WeatherWall/1.0"},
        ) as client:
            resp = await client.get(cam["href"])
            resp.raise_for_status()
            ctype = (resp.headers.get("content-type") or "").lower()
            if not resp.content or not ctype.startswith("image/"):
                raise ValueError("Upstream did not return an image")
            img_bytes = resp.content

        try:
            cache_file.write_bytes(img_bytes)
        except OSError:
            pass

        return Response(
            content=img_bytes,
            media_type="image/jpeg",
            headers=no_cache_headers,
        )
    except (httpx.HTTPError, ValueError) as exc:
        if cache_file.is_file():
            try:
                return Response(
                    content=cache_file.read_bytes(),
                    media_type="image/jpeg",
                    headers=no_cache_headers,
                )
            except OSError:
                pass
        raise HTTPException(status_code=503, detail=f"Unable to load camera snapshot: {exc}")

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * 6371.0 * math.asin(min(1.0, math.sqrt(a)))


def _bearing_cardinal(lat1: float, lon1: float, lat2: float, lon2: float) -> str:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return deg_to_cardinal((math.degrees(math.atan2(y, x)) + 360.0) % 360.0)


def _mercator_to_latlon(x: float, y: float) -> tuple[float, float]:
    lon = (x / 20037508.34) * 180.0
    lat = (y / 20037508.34) * 180.0
    lat = (180.0 / math.pi) * (2.0 * math.atan(math.exp(lat * math.pi / 180.0)) - math.pi / 2.0)
    return lat, lon


def _normalize_afdrs(raw_text: str | None) -> dict:
    key = (raw_text or "No Rating").strip().lower()
    return dict(AFDRS_RATINGS.get(key, AFDRS_RATINGS["no rating"]))


def _classify_qfd_level(level_raw: str | None) -> dict:
    lvl = (level_raw or "Information").strip()
    low = lvl.lower()
    if "emergency" in low:
        return {"code": "emergency", "label": "Emergency Warning", "rank": 4}
    if "watch" in low:
        return {"code": "watch", "label": "Watch and Act", "rank": 3}
    if "advice" in low:
        return {"code": "advice", "label": "Advice", "rank": 2}
    return {"code": "info", "label": lvl or "Information", "rank": 1}


def _fmt_qfd_time(raw_iso: str | None) -> str:
    if not raw_iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(raw_iso).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(TIMEZONE)
        return dt.strftime("%d %b, %I:%M %p").lstrip("0")
    except ValueError:
        return str(raw_iso).strip()


def _build_fire_preview(now_local: datetime) -> dict:
    today = now_local.date()
    outlook = []
    for idx, rating_txt in enumerate(("Extreme", "High", "Moderate", "No Rating")):
        d = today + timedelta(days=idx)
        outlook.append({
            "date": d.isoformat(),
            "day_label": "Today" if idx == 0 else ("Tomorrow" if idx == 1 else d.strftime("%a")),
            "date_short": d.strftime("%d %b").lstrip("0"),
            **_normalize_afdrs(rating_txt),
        })

    ts = now_local.strftime("%d %b, %I:%M %p").lstrip("0")
    return {
        "fetched_epoch": time.time(),
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "radius_km": FIRE_RADIUS_KM,
        "today": outlook[0],
        "outlook": outlook,
        "nearby_count": 2,
        "statewide_count": 14,
        "highest_incident_level": {"code": "watch", "label": "Watch and Act", "rank": 3},
        "smoke_preview_pm25": 68.4,
        "source_url": QFD_MAP_URL,
        "incidents": [
            {
                "id": "PREVIEW-1",
                "title": "Watch and Act — Samford Valley (Preview)",
                "locality": "Samford Valley",
                "status": "Going",
                "incident_type": "Vegetation Fire",
                "level": {"code": "watch", "label": "Watch and Act", "rank": 3},
                "distance_km": 6.4,
                "bearing": "NW",
                "vehicles_on_scene": 4,
                "vehicles_enroute": 2,
                "updated": ts,
                "call_to_action": "A fast-moving bushfire is burning near Samford Valley. Smoke may affect Ferny Grove and surrounding hills. Prepare to leave and monitor official QFD updates.",
            },
            {
                "id": "PREVIEW-2",
                "title": "Advice — Hazard Reduction Burn — Enoggera Reservoir (Preview)",
                "locality": "The Gap / Enoggera Reservoir",
                "status": "Patrolling",
                "incident_type": "Hazard Reduction Burn",
                "level": {"code": "advice", "label": "Advice", "rank": 2},
                "distance_km": 4.9,
                "bearing": "SW",
                "vehicles_on_scene": 2,
                "vehicles_enroute": 0,
                "updated": ts,
                "call_to_action": "Smoke is affecting nearby suburbs. Close doors and windows and keep respiratory medication close by.",
            },
        ],
    }


@app.get("/api/fire")
async def get_fire_status(preview: str | None = Query(default=None)):
    now_local = datetime.now(TIMEZONE)
    if preview in ("fire", "all"):
        return _build_fire_preview(now_local)

    now_epoch = time.time()
    today_date = now_local.date()
    today_iso = today_date.isoformat()
    stale_cache = None

    if FIRE_CACHE_FILE.is_file():
        try:
            cached = json.loads(FIRE_CACHE_FILE.read_text(encoding="utf-8"))
            stale_cache = cached
            if (
                cached.get("date_iso") == today_iso
                and now_epoch - cached.get("fetched_epoch", 0) < FIRE_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    headers = {
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) WeatherWall/1.0",
        "Accept": "application/json",
    }

    async with httpx.AsyncClient(timeout=12.0, headers=headers) as client:
        bom_res, qfd_res = await asyncio.gather(
            client.get(BOM_DAILY_URL),
            client.get(QFD_INCIDENTS_URL),
            return_exceptions=True,
        )

    outlook = []
    bom_ok = False
    if isinstance(bom_res, httpx.Response) and bom_res.status_code == 200:
        try:
            for d in bom_res.json().get("data", []):
                raw_date = d.get("date")
                if not raw_date:
                    continue
                try:
                    local_date = (
                        datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
                        .astimezone(TIMEZONE)
                        .date()
                    )
                except ValueError:
                    continue
                if local_date < today_date:
                    continue

                cat = d.get("fire_danger_category") or {}
                rating_txt = d.get("fire_danger") or cat.get("text")
                delta = (local_date - today_date).days
                outlook.append({
                    "date": local_date.isoformat(),
                    "day_label": "Today" if delta == 0 else ("Tomorrow" if delta == 1 else local_date.strftime("%a")),
                    "date_short": local_date.strftime("%d %b").lstrip("0"),
                    **_normalize_afdrs(rating_txt),
                })
                if len(outlook) >= 4:
                    break
            bom_ok = bool(outlook)
        except ValueError:
            pass

    incidents = []
    statewide_count = 0
    qfd_ok = False
    if isinstance(qfd_res, httpx.Response) and qfd_res.status_code == 200:
        try:
            feats = qfd_res.json().get("features", [])
            statewide_count = len(feats)
            for feat in feats:
                props = feat.get("properties") or {}
                lat_f = lon_f = None
                try:
                    if props.get("Latitude") is not None and props.get("Longitude") is not None:
                        lat_f, lon_f = float(props["Latitude"]), float(props["Longitude"])
                except (TypeError, ValueError):
                    lat_f = lon_f = None

                if lat_f is None or lon_f is None:
                    geom = feat.get("geometry") or {}
                    coords = geom.get("coordinates") or []
                    if geom.get("type") == "Point" and len(coords) >= 2:
                        try:
                            lat_f, lon_f = _mercator_to_latlon(float(coords[0]), float(coords[1]))
                        except (TypeError, ValueError):
                            continue
                    else:
                        continue

                dist_km = _haversine_km(STATION_LAT, STATION_LON, lat_f, lon_f)
                if dist_km > FIRE_RADIUS_KM:
                    continue

                cta = (props.get("CallToAction") or props.get("WarningText") or "").strip()
                if len(cta) > 260:
                    cta = cta[:257].rsplit(" ", 1)[0] + "..."

                incidents.append({
                    "id": str(props.get("UniqueID") or props.get("OBJECTID") or ""),
                    "title": str(
                        props.get("WarningTitle")
                        or props.get("Header")
                        or props.get("Location_Name")
                        or props.get("Locality")
                        or "Bushfire Incident"
                    ).strip(),
                    "locality": str(props.get("Locality") or props.get("LGA") or "").strip(),
                    "status": str(props.get("CurrentStatus") or "").strip(),
                    "incident_type": str(
                        props.get("GroupedType")
                        or props.get("Incident_Type")
                        or props.get("SubType")
                        or "Vegetation Fire"
                    ).strip(),
                    "level": _classify_qfd_level(props.get("WarningLevel")),
                    "distance_km": round(dist_km, 1),
                    "bearing": _bearing_cardinal(STATION_LAT, STATION_LON, lat_f, lon_f),
                    "vehicles_on_scene": int(props.get("VehiclesOnScene") or 0),
                    "vehicles_enroute": int(props.get("VehiclesOnRoute") or 0),
                    "updated": _fmt_qfd_time(
                        props.get("PublishDateLocal_ISO") or props.get("ItemDateTimeLocal_ISO")
                    ),
                    "call_to_action": cta,
                })
            qfd_ok = True
        except ValueError:
            pass

    if not bom_ok and not qfd_ok:
        if stale_cache:
            return stale_cache
        raise HTTPException(status_code=503, detail="Unable to fetch BOM Fire Danger or QFD incidents")

    if not outlook and stale_cache:
        outlook = stale_cache.get("outlook", [])
    if not qfd_ok and stale_cache:
        incidents = stale_cache.get("incidents", [])
        statewide_count = stale_cache.get("statewide_count", 0)

    incidents.sort(key=lambda inc: (-inc["level"]["rank"], inc["distance_km"]))

    payload = {
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "radius_km": FIRE_RADIUS_KM,
        "today": outlook[0] if outlook else _normalize_afdrs("No Rating"),
        "outlook": outlook,
        "nearby_count": len(incidents),
        "statewide_count": statewide_count,
        "highest_incident_level": incidents[0]["level"] if incidents else None,
        "source_url": QFD_MAP_URL,
        "incidents": incidents,
    }

    try:
        FIRE_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

def _storm_rain_mm(val, units) -> float:
    if val is None:
        return 0.0
    v = float(val)
    if units == 1:      # US Customary: inches / in per hr
        return v * 25.4
    if units == 16:     # METRIC: cm / cm per hr
        return v * 10.0
    return v            # METRICWX (17): mm / mm per hr


def _storm_wind_kmh(val, units) -> float | None:
    if val is None:
        return None
    v = float(val)
    if units == 1:      # US Customary: mph
        return v * 1.609344
    if units == 17:     # METRICWX: m/s
        return v * 3.6
    return v            # METRIC (16): km/h


def _fmt_storm_duration(minutes: int) -> str:
    mins = max(5, int(minutes))
    hrs, rem = divmod(mins, 60)
    if hrs == 0:
        return f"{rem}m"
    if rem == 0:
        return f"{hrs}h"
    return f"{hrs}h {rem}m"


def _fmt_storm_ts(dt: datetime, today_date) -> str:
    t_str = dt.strftime("%I:%M %p").lstrip("0")
    if dt.date() == today_date:
        return t_str
    return f"{dt.strftime('%d %b').lstrip('0')}, {t_str}"


def _build_storm_event_preview(now_local: datetime) -> dict:
    start_dt = now_local - timedelta(hours=1, minutes=25)
    peak_rate_dt = now_local - timedelta(minutes=22)
    peak_gust_dt = now_local - timedelta(minutes=28)
    today_date = now_local.date()

    return {
        "fetched_epoch": time.time(),
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "gap_hours": STORM_EVENT_GAP_HOURS,
        "lookback_days": STORM_EVENT_LOOKBACK_DAYS,
        "has_event": True,
        "is_active": True,
        "status": "active",
        "status_label": "Active Storm (Preview)",
        "spans_midnight": start_dt.date() != now_local.date(),
        "total_mm": 28.6,
        "peak_rate_mm_hr": 64.2,
        "peak_rate_time": _fmt_storm_ts(peak_rate_dt, today_date),
        "max_gust_kmh": 61.4,
        "max_gust_time": _fmt_storm_ts(peak_gust_dt, today_date),
        "start_display": _fmt_storm_ts(start_dt, today_date),
        "end_display": "Ongoing",
        "duration_minutes": 85,
        "duration_display": "1h 25m",
        "since_last_rain_min": 2,
    }


@app.get("/api/rainfall/storm")
def get_storm_event(preview: str | None = Query(default=None)):
    now_local = datetime.now(TIMEZONE)
    if preview in ("rain", "all"):
        return _build_storm_event_preview(now_local)

    now_epoch = time.time()
    today_date = now_local.date()
    gap_sec = int(STORM_EVENT_GAP_HOURS * 3600)
    cutoff_epoch = int(now_epoch - STORM_EVENT_LOOKBACK_DAYS * 86400)

    if STORM_EVENT_CACHE_FILE.is_file():
        try:
            cached = json.loads(STORM_EVENT_CACHE_FILE.read_text(encoding="utf-8"))
            if now_epoch - cached.get("fetched_epoch", 0) < STORM_EVENT_CACHE_TTL:
                return cached
        except (OSError, ValueError):
            pass

    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dateTime, usUnits, rain
                FROM archive
                WHERE dateTime >= %s AND rain IS NOT NULL AND rain > 0
                ORDER BY dateTime DESC
                """,
                (cutoff_epoch,),
            )
            wet_rows = cur.fetchall() or []

            # Group wet rows into discrete storm events separated by >= gap_sec
            events: list[dict] = []
            current: dict | None = None
            for row in wet_rows:
                ts = int(row["dateTime"])
                mm = _storm_rain_mm(row["rain"], row["usUnits"])
                if mm <= 0:
                    continue
                if current is None:
                    current = {"start_ts": ts, "end_ts": ts, "total_mm": mm}
                elif (current["start_ts"] - ts) <= gap_sec:
                    current["start_ts"] = ts
                    current["total_mm"] += mm
                else:
                    events.append(current)
                    current = {"start_ts": ts, "end_ts": ts, "total_mm": mm}
            if current is not None:
                events.append(current)

            chosen = next((e for e in events if e["total_mm"] >= STORM_EVENT_MIN_MM), None)
            if chosen is None and events:
                chosen = events[0]

            window_rows = []
            if chosen is not None:
                # Include 15-min pre-storm lead-in to capture the approaching gust front
                cur.execute(
                    """
                    SELECT dateTime, usUnits, rainRate, windGust
                    FROM archive
                    WHERE dateTime >= %s AND dateTime <= %s
                    ORDER BY dateTime ASC
                    """,
                    (chosen["start_ts"] - 900, chosen["end_ts"] + 300),
                )
                window_rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    if chosen is None:
        payload = {
            "fetched_epoch": now_epoch,
            "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
            "gap_hours": STORM_EVENT_GAP_HOURS,
            "lookback_days": STORM_EVENT_LOOKBACK_DAYS,
            "has_event": False,
            "is_active": False,
            "status": "none",
            "status_label": "No Recent Storm",
            "spans_midnight": False,
        }
    else:
        start_dt = datetime.fromtimestamp(chosen["start_ts"], tz=TIMEZONE)
        end_dt = datetime.fromtimestamp(chosen["end_ts"], tz=TIMEZONE)
        since_last_sec = max(0, int(now_epoch - chosen["end_ts"]))
        since_last_min = since_last_sec // 60

        is_active = since_last_sec <= gap_sec
        if since_last_sec <= 900:
            status = "active"
            status_label = "Active Storm"
        elif is_active:
            status = "paused"
            status_label = "Storm Window Open"
        else:
            status = "recent"
            status_label = "Last Storm Event"

        peak_rate = 0.0
        peak_rate_ts = None
        max_gust = None
        max_gust_ts = None

        for w in window_rows:
            ts = int(w["dateTime"])
            u = w["usUnits"]
            rate_mm = _storm_rain_mm(w.get("rainRate"), u)
            if rate_mm > peak_rate:
                peak_rate = rate_mm
                peak_rate_ts = ts
            gust_kmh = _storm_wind_kmh(w.get("windGust"), u)
            if gust_kmh is not None and (max_gust is None or gust_kmh > max_gust):
                max_gust = gust_kmh
                max_gust_ts = ts

        # Account for the 5-minute WeeWX archive bucket on single-interval showers
        raw_dur_min = int(round((chosen["end_ts"] - chosen["start_ts"]) / 60))
        dur_min = max(5, raw_dur_min + 5)

        payload = {
            "fetched_epoch": now_epoch,
            "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
            "gap_hours": STORM_EVENT_GAP_HOURS,
            "lookback_days": STORM_EVENT_LOOKBACK_DAYS,
            "has_event": True,
            "is_active": is_active,
            "status": status,
            "status_label": status_label,
            "spans_midnight": start_dt.date() != end_dt.date(),
            "total_mm": round(chosen["total_mm"], 1),
            "peak_rate_mm_hr": round(peak_rate, 1) if peak_rate > 0 else 0.0,
            "peak_rate_time": (
                _fmt_storm_ts(datetime.fromtimestamp(peak_rate_ts, tz=TIMEZONE), today_date)
                if peak_rate_ts is not None
                else None
            ),
            "max_gust_kmh": round(max_gust, 1) if max_gust is not None else None,
            "max_gust_time": (
                _fmt_storm_ts(datetime.fromtimestamp(max_gust_ts, tz=TIMEZONE), today_date)
                if max_gust_ts is not None
                else None
            ),
            "start_display": _fmt_storm_ts(start_dt, today_date),
            "end_display": "Ongoing" if status == "active" else _fmt_storm_ts(end_dt, today_date),
            "duration_minutes": dur_min,
            "duration_display": _fmt_storm_duration(dur_min),
            "since_last_rain_min": since_last_min,
        }

    try:
        STORM_EVENT_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

def _lightning_dist_km(val, units) -> float | None:
    if val is None:
        return None
    v = float(val)
    if v <= 0:
        return None
    if units == 1:      # US Customary: miles -> km
        return v * 1.609344
    return v            # METRIC (16) & METRICWX (17): km


def _lightning_barom_hpa(val, units) -> float | None:
    if val is None:
        return None
    v = float(val)
    if units == 1:      # US Customary: inHg -> hPa
        return v * 33.8638866667
    return v            # METRIC (16) & METRICWX (17): mbar / hPa


def _simple_median(vals: list[float]) -> float:
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    return s[mid] if n % 2 == 1 else (s[mid - 1] + s[mid]) / 2.0


def _build_lightning_preview(now_local: datetime) -> dict:
    now_epoch = time.time()
    today_date = now_local.date()
    # Simulated storm cell approaching Ferny Grove from 34 km down to 7 km
    sample_bins = [
        (115, 34.0, 1), (100, 31.0, 2), (85, 27.0, 2), (70, 24.0, 3),
        (55, 20.0, 4),  (45, 17.0, 5),  (35, 14.0, 7), (25, 12.0, 9),
        (15, 10.0, 11), (10, 8.0, 14),  (5, 7.0, 16),  (1, 7.0, 12),
    ]
    points = []
    for mins_ago, dist_km, cnt in sample_bins:
        ts = int(now_epoch - mins_ago * 60)
        dt = datetime.fromtimestamp(ts, tz=TIMEZONE)
        points.append({
            "ts": ts,
            "age_min": round(float(mins_ago), 1),
            "time_label": dt.strftime("%I:%M %p").lstrip("0"),
            "dist_km": dist_km,
            "count": cnt,
        })

    clear_dt = now_local + timedelta(minutes=LIGHTNING_ALL_CLEAR_MIN - 1)
    return {
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "window_hours": LIGHTNING_WINDOW_HOURS,
        "phase": "overhead",
        "phase_label": "Overhead (Preview)",
        "guidance": "Lightning within 10 km — move indoors immediately and stay away from plumbing and wired electronics.",
        "banner_severity": "severe",
        "movement": "closing",
        "movement_label": "Closing −6 km",
        "strikes_15m": 53,
        "strikes_1h": 78,
        "strikes_3h": 86,
        "strikes_today": 86,
        "closest_30m_km": 7.0,
        "closest_30m_age_min": 1,
        "closest_30m_time": _fmt_storm_ts(now_local - timedelta(minutes=1), today_date),
        "last_strike_km": 7.0,
        "last_strike_time": _fmt_storm_ts(now_local - timedelta(minutes=1), today_date),
        "last_strike_age_min": 1,
        "all_clear_remaining_min": LIGHTNING_ALL_CLEAR_MIN - 1,
        "all_clear_at": clear_dt.strftime("%I:%M %p").lstrip("0"),
        "barometer_hpa": 1006.4,
        "barometer_delta_15m": -1.6,
        "barometer_delta_1h": -3.1,
        "pressure_cue": "Rapid Drop",
        "peak_gust_15m_kmh": 54.8,
        "peak_gust_15m_time": _fmt_storm_ts(now_local - timedelta(minutes=4), today_date),
        "rain_rate_now_mm_hr": 42.4,
        "thresholds": {
            "overhead_km": LIGHTNING_OVERHEAD_KM,
            "near_km": LIGHTNING_NEAR_KM,
            "banner_km": LIGHTNING_BANNER_KM,
            "all_clear_min": LIGHTNING_ALL_CLEAR_MIN,
        },
        "points": points,
    }


@app.get("/api/lightning")
def get_lightning_proximity(preview: str | None = Query(default=None)):
    now_local = datetime.now(TIMEZONE)
    if preview in ("lightning", "all"):
        return _build_lightning_preview(now_local)

    now_epoch = time.time()
    today_date = now_local.date()

    if LIGHTNING_CACHE_FILE.is_file():
        try:
            cached = json.loads(LIGHTNING_CACHE_FILE.read_text(encoding="utf-8"))
            if now_epoch - cached.get("fetched_epoch", 0) < LIGHTNING_CACHE_TTL:
                return cached
        except (OSError, ValueError):
            pass

    window_cutoff = int(now_epoch - LIGHTNING_WINDOW_HOURS * 3600)
    query_cutoff = window_cutoff - 900  # Extra 15-min buffer for baseline pressure delta
    midnight_epoch = int(
        now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )

    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT dateTime, usUnits,
                       {LIGHTNING_COUNT_COL} AS cnt,
                       {LIGHTNING_DIST_COL} AS dist,
                       barometer, windGust, rainRate
                FROM archive
                WHERE dateTime >= %s
                ORDER BY dateTime ASC
                """,
                (query_cutoff,),
            )
            recent_rows = cur.fetchall() or []

            today_row = _safe_one(
                cur,
                f"""
                SELECT SUM(COALESCE({LIGHTNING_COUNT_COL}, 0)) AS strikes_today
                FROM archive
                WHERE dateTime >= %s
                """,
                (midnight_epoch,),
            )

            last_row = _safe_one(
                cur,
                f"""
                SELECT dateTime, usUnits,
                       {LIGHTNING_COUNT_COL} AS cnt,
                       {LIGHTNING_DIST_COL} AS dist
                FROM archive
                WHERE {LIGHTNING_COUNT_COL} IS NOT NULL AND {LIGHTNING_COUNT_COL} > 0
                ORDER BY dateTime DESC
                LIMIT 1
                """,
            )
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    points: list[dict] = []
    strikes_15m = 0
    strikes_1h = 0
    strikes_3h = 0

    closest_30m_km: float | None = None
    closest_30m_ts: int | None = None
    closest_15m_km: float | None = None
    last_close_ts: int | None = None

    dists_0_15: list[float] = []
    dists_15_45: list[float] = []

    barom_series: list[tuple[int, float]] = []
    peak_gust_15m: float | None = None
    peak_gust_15m_ts: int | None = None
    rain_rate_now = 0.0

    for row in recent_rows:
        ts = int(row["dateTime"])
        u = row["usUnits"]
        age_sec = max(0.0, now_epoch - ts)

        b_hpa = _lightning_barom_hpa(row.get("barometer"), u)
        if b_hpa is not None:
            barom_series.append((ts, b_hpa))

        if age_sec <= 960:  # 15-min window (+1 min archive tolerance)
            g_kmh = _storm_wind_kmh(row.get("windGust"), u)
            if g_kmh is not None and (peak_gust_15m is None or g_kmh > peak_gust_15m):
                peak_gust_15m = g_kmh
                peak_gust_15m_ts = ts
            rain_rate_now = _storm_rain_mm(row.get("rainRate"), u)

        if ts < window_cutoff:
            continue

        cnt_raw = row.get("cnt")
        cnt = int(round(float(cnt_raw))) if cnt_raw is not None else 0
        if cnt <= 0:
            continue

        d_km = _lightning_dist_km(row.get("dist"), u)
        strikes_3h += cnt
        if age_sec <= 3600:
            strikes_1h += cnt
        if age_sec <= 960:
            strikes_15m += cnt

        if d_km is not None:
            dt = datetime.fromtimestamp(ts, tz=TIMEZONE)
            points.append({
                "ts": ts,
                "age_min": round(age_sec / 60.0, 1),
                "time_label": dt.strftime("%I:%M %p").lstrip("0"),
                "dist_km": round(d_km, 1),
                "count": cnt,
            })
            if age_sec <= 1860:  # 30-min window
                if closest_30m_km is None or d_km < closest_30m_km:
                    closest_30m_km = d_km
                    closest_30m_ts = ts
            if age_sec <= 960:
                if closest_15m_km is None or d_km < closest_15m_km:
                    closest_15m_km = d_km
                dists_0_15.append(d_km)
            elif age_sec <= 2760:
                dists_15_45.append(d_km)

            if d_km <= LIGHTNING_BANNER_KM and age_sec <= 3600:
                last_close_ts = ts

    # Barometer deltas (15-min and 1-hr)
    barometer_hpa = None
    barometer_delta_15m = None
    barometer_delta_1h = None
    pressure_cue = "Steady"

    if barom_series:
        latest_ts, latest_b = barom_series[-1]
        barometer_hpa = round(latest_b, 1)

        prev_15 = [b for ts, b in barom_series if (latest_ts - ts) >= 840]
        if not prev_15:
            prev_15 = [b for ts, b in barom_series if (latest_ts - ts) >= 540]
        if prev_15:
            barometer_delta_15m = round(latest_b - prev_15[-1], 2)

        prev_1h = [b for ts, b in barom_series if (latest_ts - ts) >= 3300]
        if not prev_1h:
            prev_1h = [b for ts, b in barom_series if (latest_ts - ts) >= 2400]
        if prev_1h:
            barometer_delta_1h = round(latest_b - prev_1h[-1], 2)

        if (
            (barometer_delta_15m is not None and barometer_delta_15m <= -1.0)
            or (barometer_delta_1h is not None and barometer_delta_1h <= -2.0)
        ):
            pressure_cue = "Rapid Drop"
        elif barometer_delta_15m is not None and barometer_delta_15m <= -0.4:
            pressure_cue = "Falling"
        elif barometer_delta_15m is not None and barometer_delta_15m >= 0.4:
            pressure_cue = "Rising"

    # Cell movement trend (median strike distance change)
    movement = "none"
    movement_label = ""
    if dists_0_15 and dists_15_45:
        delta_km = _simple_median(dists_0_15) - _simple_median(dists_15_45)
        if delta_km <= -2.0:
            movement = "closing"
            movement_label = f"Closing {delta_km:+.0f} km"
        elif delta_km >= 2.0:
            movement = "receding"
            movement_label = f"Receding {delta_km:+.0f} km"
        else:
            movement = "stationary"
            movement_label = "Stationary"

    # Most recent strike on record
    last_strike_km = None
    last_strike_time = None
    last_strike_age_min = None
    if last_row:
        last_ts = int(last_row["dateTime"])
        last_strike_km = _lightning_dist_km(last_row.get("dist"), last_row["usUnits"])
        if last_strike_km is not None:
            last_strike_km = round(last_strike_km, 1)
        last_dt = datetime.fromtimestamp(last_ts, tz=TIMEZONE)
        last_strike_time = _fmt_storm_ts(last_dt, today_date)
        last_strike_age_min = max(0, int((now_epoch - last_ts) // 60))

    # 30-minute All-Clear safety countdown (after last strike <= 15 km)
    all_clear_remaining_min = 0
    all_clear_at = None
    if last_close_ts is not None:
        elapsed_min = int((now_epoch - last_close_ts) // 60)
        rem = LIGHTNING_ALL_CLEAR_MIN - elapsed_min
        if rem > 0:
            all_clear_remaining_min = rem
            clear_dt = datetime.fromtimestamp(
                last_close_ts + LIGHTNING_ALL_CLEAR_MIN * 60, tz=TIMEZONE
            )
            all_clear_at = clear_dt.strftime("%I:%M %p").lstrip("0")

    # Classify local storm phase
    has_squall_signal = (
        (barometer_delta_15m is not None and barometer_delta_15m <= -1.0)
        or (peak_gust_15m is not None and peak_gust_15m >= 40.0)
    )
    if closest_15m_km is not None and closest_15m_km <= LIGHTNING_OVERHEAD_KM:
        phase = "overhead"
        phase_label = "Overhead"
        guidance = "Lightning within 10 km — move indoors immediately and stay away from plumbing and wired electronics."
    elif (
        closest_30m_km is not None
        and closest_30m_km <= LIGHTNING_NEAR_KM
        and (
            movement == "closing"
            or closest_30m_km <= LIGHTNING_BANNER_KM
            or has_squall_signal
        )
        and (strikes_15m > 0 or movement != "receding")
    ):
        phase = "approaching"
        phase_label = "Approaching"
        guidance = "Storm cell approaching Ferny Grove — secure outdoor items and prepare to head inside."
    elif closest_30m_km is not None and strikes_15m > 0:
        phase = "distant"
        phase_label = "Distant"
        guidance = "Distant lightning detected — monitor radar and barometric trend for approaching cells."
    elif strikes_1h > 0:
        phase = "clearing"
        phase_label = "Clearing"
        guidance = "Lightning activity easing — wait 30 minutes after the last close strike before resuming outdoor activity."
    else:
        phase = "quiet"
        phase_label = "Quiet"
        guidance = "No lightning detected near Ferny Grove in the past hour."

    banner_severity = None
    if phase == "overhead":
        banner_severity = "severe"
    elif (
        phase == "approaching"
        and closest_30m_km is not None
        and closest_30m_km <= LIGHTNING_BANNER_KM
    ):
        banner_severity = "watch"

    strikes_today = int(round(float((today_row or {}).get("strikes_today") or 0)))

    payload = {
        "fetched_epoch": now_epoch,
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "window_hours": LIGHTNING_WINDOW_HOURS,
        "phase": phase,
        "phase_label": phase_label,
        "guidance": guidance,
        "banner_severity": banner_severity,
        "movement": movement,
        "movement_label": movement_label,
        "strikes_15m": strikes_15m,
        "strikes_1h": strikes_1h,
        "strikes_3h": strikes_3h,
        "strikes_today": strikes_today,
        "closest_30m_km": round(closest_30m_km, 1) if closest_30m_km is not None else None,
        "closest_30m_age_min": (
            max(0, int((now_epoch - closest_30m_ts) // 60))
            if closest_30m_ts is not None
            else None
        ),
        "closest_30m_time": (
            _fmt_storm_ts(datetime.fromtimestamp(closest_30m_ts, tz=TIMEZONE), today_date)
            if closest_30m_ts is not None
            else None
        ),
        "last_strike_km": last_strike_km,
        "last_strike_time": last_strike_time,
        "last_strike_age_min": last_strike_age_min,
        "all_clear_remaining_min": all_clear_remaining_min,
        "all_clear_at": all_clear_at,
        "barometer_hpa": barometer_hpa,
        "barometer_delta_15m": barometer_delta_15m,
        "barometer_delta_1h": barometer_delta_1h,
        "pressure_cue": pressure_cue,
        "peak_gust_15m_kmh": round(peak_gust_15m, 1) if peak_gust_15m is not None else None,
        "peak_gust_15m_time": (
            _fmt_storm_ts(datetime.fromtimestamp(peak_gust_15m_ts, tz=TIMEZONE), today_date)
            if peak_gust_15m_ts is not None
            else None
        ),
        "rain_rate_now_mm_hr": round(rain_rate_now, 1),
        "thresholds": {
            "overhead_km": LIGHTNING_OVERHEAD_KM,
            "near_km": LIGHTNING_NEAR_KM,
            "banner_km": LIGHTNING_BANNER_KM,
            "all_clear_min": LIGHTNING_ALL_CLEAR_MIN,
        },
        "points": points,
    }

    try:
        LIGHTNING_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload

FAVICON_PATH = Path(__file__).resolve().parent / "static" / "favicon.svg"

STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.get("/api/hazards")
async def get_hazards_summary(preview: str | None = Query(default=None)):
    """Lightweight aggregated hazard feed for the top banner and Live Overview badges."""
    import asyncio

    now_local = datetime.now(TIMEZONE)

    bom_prev = "storm" if preview in ("storm", "all") else None
    fire_prev = preview if preview in ("fire", "all") else None
    creek_prev = preview if preview in ("flood", "all") else None
    rain_prev = preview if preview in ("rain", "all") else None
    ltg_prev = preview if preview in ("lightning", "all") else None

    async def _safe_async(coro):
        try:
            return await coro
        except Exception:
            return None

    async def _safe_sync(fn, *args, **kwargs):
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except Exception:
            return None

    bom_res, fire_res, creek_res, storm_res, ltg_res, forecast_res = await asyncio.gather(
        _safe_async(get_bom_warnings(preview=bom_prev)),
        _safe_async(get_fire_status(preview=fire_prev)),
        _safe_async(get_kedron_brook(preview=creek_prev)),
        _safe_sync(get_storm_event, preview=rain_prev),
        _safe_sync(get_lightning_proximity, preview=ltg_prev),
        _safe_async(get_forecast()),
    )

    # Trim heavy chart/sparkline arrays so /api/hazards stays small and fast
    creek_slim = None
    if isinstance(creek_res, dict):
        creek_slim = {
            "updated_display": creek_res.get("updated_display"),
            "highest_status": creek_res.get("highest_status"),
            "gauges": [
                {
                    "key": g.get("key"),
                    "name": g.get("name"),
                    "available": g.get("available"),
                    "current_m": g.get("current_m"),
                    "measured_display": g.get("measured_display"),
                    "trend_label": g.get("trend_label"),
                    "status": g.get("status"),
                    "thresholds": g.get("thresholds"),
                }
                for g in (creek_res.get("gauges") or [])
            ],
        }

    fire_slim = None
    today_fire_rating = {"code": "no_rating", "label": "No Rating"}
    if isinstance(fire_res, dict):
        days = fire_res.get("days") or []
        if days and isinstance(days[0], dict) and isinstance(days[0].get("rating"), dict):
            today_fire_rating = days[0]["rating"]
        fire_slim = {
            "updated_display": fire_res.get("updated_display"),
            "source_url": fire_res.get("source_url"),
            "highest_rating": fire_res.get("highest_rating"),
            "highest_incident_level": fire_res.get("highest_incident_level"),
            "smoke_preview_pm25": fire_res.get("smoke_preview_pm25"),
            "incidents": fire_res.get("incidents") or [],
        }

    storm_slim = None
    if isinstance(storm_res, dict):
        storm_slim = {
            "updated_display": storm_res.get("updated_display"),
            "has_event": storm_res.get("has_event"),
            "is_active": storm_res.get("is_active"),
            "status": storm_res.get("status"),
            "status_label": storm_res.get("status_label"),
            "total_mm": storm_res.get("total_mm"),
            "peak_rate_mm_hr": storm_res.get("peak_rate_mm_hr"),
            "peak_rate_time": storm_res.get("peak_rate_time"),
            "max_gust_kmh": storm_res.get("max_gust_kmh"),
            "start_display": storm_res.get("start_display"),
            "end_display": storm_res.get("end_display"),
        }

    ltg_slim = None
    if isinstance(ltg_res, dict):
        ltg_slim = {
            "updated_display": ltg_res.get("updated_display"),
            "phase": ltg_res.get("phase"),
            "phase_label": ltg_res.get("phase_label"),
            "guidance": ltg_res.get("guidance"),
            "banner_severity": ltg_res.get("banner_severity"),
            "movement_label": ltg_res.get("movement_label"),
            "strikes_15m": ltg_res.get("strikes_15m"),
            "strikes_1h": ltg_res.get("strikes_1h"),
            "closest_30m_km": ltg_res.get("closest_30m_km"),
            "barometer_delta_15m": ltg_res.get("barometer_delta_15m"),
            "all_clear_remaining_min": ltg_res.get("all_clear_remaining_min"),
            "all_clear_at": ltg_res.get("all_clear_at"),
        }

    def _pick_num(obj: dict, keys: tuple[str, ...]) -> float | None:
        for k in keys:
            val = obj.get(k)
            if val is not None:
                try:
                    return float(val)
                except (TypeError, ValueError):
                    pass
        return None

    fc_high = None
    fc_low = None
    fc_rain_chance = None
    fc_rain_mm = None
    fc_uv_max = None
    fc_condition = None
    fc_icon = None
    if isinstance(forecast_res, dict):
        fc_days = (
            forecast_res.get("daily")
            or forecast_res.get("days")
            or ([forecast_res["today"]] if isinstance(forecast_res.get("today"), dict) else [])
        )
        if isinstance(fc_days, list) and fc_days and isinstance(fc_days[0], dict):
            today_fc = fc_days[0]
            fc_high = _pick_num(
                today_fc,
                ("max_c", "temp_max", "max_temp", "temp_high", "high_c", "high", "max"),
            )
            fc_low = _pick_num(
                today_fc,
                ("min_c", "temp_min", "min_temp", "temp_low", "low_c", "low", "min"),
            )
            fc_rain_chance = _pick_num(
                today_fc,
                (
                    "rain_chance",
                    "precip_prob",
                    "precip_chance",
                    "rain_prob",
                    "rain_pct",
                    "precipitation_probability",
                    "precipitation_probability_max",
                    "pop",
                ),
            )
            fc_rain_mm = _pick_num(today_fc, ("rain_mm", "precip_mm", "precipitation_sum"))
            fc_uv_max = _pick_num(today_fc, ("uv_max", "max_uv", "uv_index_max"))
            fc_condition = today_fc.get("condition")
            fc_icon = today_fc.get("icon")

            if fc_high is not None:
                fc_high = round(fc_high, 1)
            if fc_low is not None:
                fc_low = round(fc_low, 1)
            if fc_rain_chance is not None:
                fc_rain_chance = int(round(fc_rain_chance))
            if fc_rain_mm is not None:
                fc_rain_mm = round(fc_rain_mm, 1)
            if fc_uv_max is not None:
                fc_uv_max = round(fc_uv_max, 1)
    
    bom_count = len((bom_res or {}).get("warnings") or []) if isinstance(bom_res, dict) and bom_res.get("active") else 0

    return {
        "updated_display": now_local.strftime("%I:%M %p").lstrip("0"),
        "warnings": bom_res if isinstance(bom_res, dict) else None,
        "fire": fire_slim,
        "creek": creek_slim,
        "storm": storm_slim,
        "lightning": ltg_slim,
        "summary": {
            "bom_active_count": bom_count,
            "lightning_phase": (ltg_slim or {}).get("phase") or "quiet",
            "lightning_label": (ltg_slim or {}).get("phase_label") or "Quiet",
            "creek_code": ((creek_slim or {}).get("highest_status") or {}).get("code") or "normal",
            "creek_label": ((creek_slim or {}).get("highest_status") or {}).get("label") or "Normal",
            "fire_rating_code": today_fire_rating.get("code") or "no_rating",
            "fire_rating_label": today_fire_rating.get("label") or "No Rating",
            "fire_incidents_count": len((fire_slim or {}).get("incidents") or []),
            "storm_status": (storm_slim or {}).get("status") or "none",
            "storm_label": (storm_slim or {}).get("status_label") or "No Recent Storm",
            "storm_total_mm": (storm_slim or {}).get("total_mm"),
            "forecast_high_c": fc_high,
            "forecast_low_c": fc_low,
            "forecast_rain_chance": fc_rain_chance,
            "forecast_rain_mm": fc_rain_mm,
            "forecast_uv_max": fc_uv_max,
            "forecast_condition": fc_condition,
            "forecast_icon": fc_icon,
        },
    }


def _serve_page(filename: str) -> FileResponse:
    page_path = STATIC_DIR / filename
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail=f"Page {filename} not found")
    return FileResponse(page_path, headers={"Cache-Control": "no-cache"})


@app.get("/forecast", include_in_schema=False)
def get_forecast_page():
    return _serve_page("forecast.html")


@app.get("/storms", include_in_schema=False)
def get_storms_page():
    return _serve_page("storms.html")


@app.get("/climate", include_in_schema=False)
def get_climate_page():
    return _serve_page("climate.html")


@app.get("/station", include_in_schema=False)
def get_station_page():
    return _serve_page("station.html")

import briefings_db
from fastapi.responses import JSONResponse


@app.get("/api/forecast-commentary")
def get_forecast_commentary(
    forecast_date: str | None = None,
    include_inputs: bool = False,
):
    """Return the latest (or requested ISO date) Ollama narrative forecast commentary."""
    try:
        entry = briefings_db.get_daily_forecast(forecast_date)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid forecast_date; expected YYYY-MM-DD")

    if not entry:
        return JSONResponse(
            {"available": False, "forecast": None},
            headers={"Cache-Control": "no-cache"},
        )

    raw_inputs = entry.get("inputs") or {}
    open_meteo = raw_inputs.get("open_meteo_forecast") or {}
    daily_summary = open_meteo.get("daily_summary") or {}
    live_deltas = (raw_inputs.get("live_telemetry_and_deltas") or {}).get("deltas") or {}

    payload = {
        "forecast_date": entry["forecast_date"],
        "display_date": entry["display_date"],
        "title": entry["title"],
        "headline": entry["headline"],
        "commentary": entry["commentary"],
        "paragraphs": [p.strip() for p in entry["commentary"].split("\n\n") if p.strip()],
        "model_name": entry["model_name"],
        "fallback_used": entry["fallback_used"],
        "generation_seconds": entry["generation_seconds"],
        "created_at": entry["created_at"],
        "updated_at": entry["updated_at"],
        "highlights": {
            "high_c": daily_summary.get("high_c"),
            "low_c": daily_summary.get("low_c"),
            "rain_sum_mm": daily_summary.get("rain_sum_mm"),
            "uv_sun_protection_window": open_meteo.get("uv_sun_protection_window"),
            "barometer_delta_24h_hpa": (live_deltas.get("24h") or {}).get("barometer_delta_hpa"),
        },
    }
    if include_inputs:
        payload["inputs"] = raw_inputs

    return JSONResponse(
        {"available": True, "forecast": payload},
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/api/weather-logs")
def get_weather_logs(
    limit: int = 30,
    offset: int = 0,
    log_date: str | None = None,
):
    """Return paginated completed-day Ollama weather logs (newest first) or a single date."""
    safe_limit = max(1, min(int(limit), 365))
    safe_offset = max(0, int(offset))

    if log_date:
        try:
            entry = briefings_db.get_weather_log(log_date)
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid log_date; expected YYYY-MM-DD")
        items = [entry] if entry else []
        return JSONResponse(
            {"items": items, "total": len(items), "limit": 1, "offset": 0},
            headers={"Cache-Control": "no-cache"},
        )

    items, total = briefings_db.list_weather_logs(limit=safe_limit, offset=safe_offset)
    return JSONResponse(
        {"items": items, "total": total, "limit": safe_limit, "offset": safe_offset},
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/weather-log", include_in_schema=False)
def get_weather_log_page():
    return _serve_page("weather-log.html")


from datetime import datetime as _dt
from pathlib import Path as _Path
from zoneinfo import ZoneInfo as _ZoneInfo
from fastapi.responses import PlainTextResponse, Response

SITE_BASE_URL = "https://weather.djrogers.net.au"

ROBOTS_TXT = (
    "User-agent: *\n"
    "Allow: /\n"
    "Allow: /api/\n"
    "Disallow: /home\n"
    "Disallow: /api/home/\n"
    f"Sitemap: {SITE_BASE_URL}/sitemap.xml\n"
)

SITEMAP_PUBLIC_PAGES = (
    ("/", None),
    ("/forecast", None),
    ("/storms", None),
    ("/climate", None),
    ("/weather-log", None),
    ("/station", _Path("/home/dave/WeatherWall/static/station.html")),
    ("/cam", _Path("/home/dave/WeatherWall/static/cam.html")),
)


@app.get("/robots.txt", include_in_schema=False)
def get_robots_txt():
    return PlainTextResponse(
        ROBOTS_TXT,
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
def get_sitemap_xml():
    aest = _ZoneInfo("Australia/Brisbane")
    today_iso = _dt.now(aest).date().isoformat()
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
    ]
    for route, static_file in SITEMAP_PUBLIC_PAGES:
        if static_file is not None and static_file.exists():
            lastmod = _dt.fromtimestamp(static_file.stat().st_mtime, tz=aest).date().isoformat()
        else:
            lastmod = today_iso
        lines.append("  <url>")
        lines.append(f"    <loc>{SITE_BASE_URL}{route}</loc>")
        lines.append(f"    <lastmod>{lastmod}</lastmod>")
        lines.append("  </url>")
    lines.append("</urlset>\n")
    return Response(
        content="\n".join(lines),
        media_type="application/xml; charset=utf-8",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/favicon.ico", include_in_schema=False)
def get_favicon():
    if not FAVICON_PATH.is_file():
        raise HTTPException(status_code=404, detail="Favicon not found")
    return FileResponse(
        FAVICON_PATH,
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )

PRIVATE_DIR = Path(__file__).resolve().parent / "private"

def _build_home_greeting_html(username: str) -> str:
    brisbane_now = datetime.now(home_auth.BRISBANE_TZ)
    hour24 = brisbane_now.hour
    if hour24 < 12:
        prefix = "Good Morning"
    elif hour24 < 18:
        prefix = "Good Afternoon"
    else:
        prefix = "Good Evening"

    hour12 = hour24 % 12 or 12
    period = "AM" if hour24 < 12 else "PM"
    time_str = f"{hour12}:{brisbane_now.minute:02d} {period}"

    display_name = home_auth.format_display_name(username)
    safe_user = html.escape(display_name, quote=True)
    name_part = f", <strong>{safe_user}</strong>" if safe_user else ""

    return (
        f'<div class="home-greeting" id="home-greeting" data-user="{safe_user}" aria-live="polite">\n'
        '        <span class="home-greeting-dot" aria-hidden="true"></span>\n'
        f'        <span id="home-greeting-text">{prefix}{name_part}. '
        f'It is currently <strong>{time_str}</strong> in Ferny Grove, Brisbane.</span>\n'
        '      </div>'
    )


_SENSITIVE_PAGE_HEADERS = {
    "Cache-Control": "no-store, private",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}


def _render_login_page(
    next_url: str = "/home",
    error_msg: str | None = None,
    info_msg: str | None = None,
    last_username: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    page_path = PRIVATE_DIR / "home_login.html"
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail="Private page home_login.html not found")

    banner_html = ""
    if error_msg:
        banner_html = f'<div class="login-alert is-err" role="alert">{html.escape(error_msg)}</div>'
    elif info_msg:
        banner_html = f'<div class="login-alert is-info" role="status">{html.escape(info_msg)}</div>'

    page_html = page_path.read_text(encoding="utf-8")
    page_html = page_html.replace("{{LOGIN_BANNER}}", banner_html)
    page_html = page_html.replace("{{NEXT_URL}}", html.escape(_sanitize_next_url(next_url), quote=True))
    page_html = page_html.replace("{{LAST_USERNAME}}", html.escape((last_username or "").strip(), quote=True))
    return HTMLResponse(
        content=page_html,
        status_code=status_code,
        headers={"Cache-Control": "no-store, private"},
    )


def _inject_private_chrome(page_html: str, user: str) -> str:
    greeting_html = _build_home_greeting_html(user)
    if "<header>" in page_html and 'id="home-greeting"' not in page_html:
        page_html = page_html.replace("<header>", f"<header>\n      {greeting_html}", 1)

    logout_anchor = '<a class="btn" href="/">Public Dashboard</a>'
    if logout_anchor in page_html and 'action="/home/logout"' not in page_html:
        password_html = (
            '\n          <a class="btn" href="/home/password">Password</a>'
            if 'href="/home/password"' not in page_html
            and 'data-page="home-password"' not in page_html
            else ""
        )
        logout_html = (
            f"{logout_anchor}{password_html}\n"
            '          <form class="logout-form" method="post" action="/home/logout">'
            '<button class="btn btn-logout" type="submit">Logout</button></form>'
        )
        page_html = page_html.replace(logout_anchor, logout_html, 1)

    if home_auth.is_admin_user(user) and 'href="/home/admin"' not in page_html and "</nav>" in page_html:
        page_html = page_html.replace(
            "</nav>",
            '        <a class="nav-link" href="/home/admin">Admin</a>\n      </nav>',
            1,
        )

    if "/home_greeting.js" not in page_html and "</body>" in page_html:
        page_html = page_html.replace(
            "</body>",
            '  <script src="/home_greeting.js" defer></script>\n</body>',
            1,
        )

    return page_html


def _serve_private_page(filename: str, user: str | None = None) -> Response:
    page_path = PRIVATE_DIR / filename
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail=f"Private page {filename} not found")
    if user is None:
        return FileResponse(
            page_path,
            media_type="text/html",
            headers={"Cache-Control": "no-store, private"},
        )

    page_html = _inject_private_chrome(page_path.read_text(encoding="utf-8"), user)
    return HTMLResponse(
        content=page_html,
        headers={"Cache-Control": "no-store, private"},
    )


def _render_password_page(
    user: str,
    error_msg: str | None = None,
    info_msg: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    page_path = PRIVATE_DIR / "home_password.html"
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail="Private page home_password.html not found")

    record = home_auth.get_user_record(user) or {
        "username": user,
        "display_name": home_auth.format_display_name(user),
        "email": "",
        "password_source": "Argon2id",
        "password_updated_time": "--",
    }

    banner_html = ""
    if error_msg:
        banner_html = f'<div class="login-alert is-err" role="alert">{html.escape(error_msg)}</div>'
    elif info_msg:
        banner_html = f'<div class="login-alert is-info" role="status">{html.escape(info_msg)}</div>'

    page_html = _inject_private_chrome(page_path.read_text(encoding="utf-8"), user)
    page_html = page_html.replace("{{PASSWORD_BANNER}}", banner_html)
    page_html = page_html.replace("{{USERNAME}}", html.escape(str(record["username"])))
    page_html = page_html.replace("{{DISPLAY_NAME}}", html.escape(str(record["display_name"])))
    page_html = page_html.replace("{{PASSWORD_SOURCE}}", html.escape(str(record["password_source"])))
    page_html = page_html.replace("{{PASSWORD_UPDATED}}", html.escape(str(record["password_updated_time"])))
    page_html = page_html.replace(
        "{{RECOVERY_EMAIL}}",
        html.escape(str(record["email"])) if record.get("email") else "Not set (contact admin)",
    )
    page_html = page_html.replace("{{MIN_LEN}}", str(home_auth.HOME_PASSWORD_MIN_LEN))
    page_html = page_html.replace("{{MAX_LEN}}", str(home_auth.HOME_PASSWORD_MAX_LEN))
    return HTMLResponse(
        content=page_html,
        status_code=status_code,
        headers=_SENSITIVE_PAGE_HEADERS,
    )


def _render_forgot_page(
    error_msg: str | None = None,
    info_msg: str | None = None,
    last_identifier: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    page_path = PRIVATE_DIR / "home_forgot.html"
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail="Private page home_forgot.html not found")

    banner_html = ""
    if error_msg:
        banner_html = f'<div class="login-alert is-err" role="alert">{html.escape(error_msg)}</div>'
    elif info_msg:
        banner_html = f'<div class="login-alert is-info" role="status">{html.escape(info_msg)}</div>'

    page_html = page_path.read_text(encoding="utf-8")
    page_html = page_html.replace("{{FORGOT_BANNER}}", banner_html)
    page_html = page_html.replace("{{LAST_IDENTIFIER}}", html.escape((last_identifier or "").strip(), quote=True))
    page_html = page_html.replace("{{RESET_TTL_MIN}}", str(home_auth.HOME_RESET_TTL_MIN))
    return HTMLResponse(
        content=page_html,
        status_code=status_code,
        headers=_SENSITIVE_PAGE_HEADERS,
    )


def _render_reset_page(
    token: str = "",
    token_info: dict | None = None,
    error_msg: str | None = None,
    info_msg: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    page_path = PRIVATE_DIR / "home_reset.html"
    if not page_path.is_file():
        raise HTTPException(status_code=404, detail="Private page home_reset.html not found")

    banner_html = ""
    if error_msg:
        banner_html = f'<div class="login-alert is-err" role="alert">{html.escape(error_msg)}</div>'
    elif info_msg:
        banner_html = f'<div class="login-alert is-info" role="status">{html.escape(info_msg)}</div>'

    is_valid = bool(token and token_info)
    page_html = page_path.read_text(encoding="utf-8")
    page_html = page_html.replace("{{RESET_BANNER}}", banner_html)
    page_html = page_html.replace("{{RESET_TOKEN}}", html.escape(token if is_valid else "", quote=True))
    page_html = page_html.replace("{{RESET_USERNAME}}", html.escape(str(token_info["username"])) if is_valid else "")
    page_html = page_html.replace(
        "{{RESET_DISPLAY_NAME}}",
        html.escape(str(token_info["display_name"])) if is_valid else "",
    )
    page_html = page_html.replace(
        "{{RESET_EXPIRES_TIME}}",
        html.escape(str(token_info["expires_time"])) if is_valid else "--",
    )
    page_html = page_html.replace(
        "{{RESET_REMAINING_TEXT}}",
        html.escape(str(token_info["remaining_text"])) if is_valid else "--",
    )
    page_html = page_html.replace("{{MIN_LEN}}", str(home_auth.HOME_PASSWORD_MIN_LEN))
    page_html = page_html.replace("{{MAX_LEN}}", str(home_auth.HOME_PASSWORD_MAX_LEN))
    page_html = page_html.replace("{{FORM_HIDDEN_CLASS}}", "" if is_valid else "is-hidden")
    return HTMLResponse(
        content=page_html,
        status_code=status_code,
        headers=_SENSITIVE_PAGE_HEADERS,
    )


@app.exception_handler(_HomePasswordChangeRequired)
async def _home_password_change_required_handler(
    _request: Request,
    _exc: _HomePasswordChangeRequired,
):
    return RedirectResponse(
        url="/home/password?forced=1",
        status_code=status.HTTP_303_SEE_OTHER,
        headers=_SENSITIVE_PAGE_HEADERS,
    )


@app.get("/home/login", include_in_schema=False)
def get_home_login_page(
    request: Request,
    next: str = "/home",
    reason: str = "",
):
    safe_next = _sanitize_next_url(next)
    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    raw_token = request.cookies.get(home_auth.HOME_SESSION_COOKIE_NAME)
    if raw_token:
        existing_session = home_auth.validate_session(raw_token, ip_address=client_ip, touch=False)
        if existing_session:
            if existing_session.get("must_change_password"):
                return RedirectResponse(
                    url="/home/password?forced=1",
                    status_code=status.HTTP_303_SEE_OTHER,
                )
            return RedirectResponse(url=safe_next, status_code=status.HTTP_303_SEE_OTHER)

    user_lock = home_auth.check_rate_limit(client_ip, scope="user")
    admin_lock = home_auth.check_rate_limit(client_ip, scope="admin")
    if user_lock and admin_lock:
        retry_sec = min(user_lock["retry_after_sec"], admin_lock["retry_after_sec"])
        resp = _render_login_page(
            next_url=safe_next,
            error_msg=f"Too many failed login attempts. Try again in {home_auth.format_duration(retry_sec)}.",
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        resp.headers["Retry-After"] = str(retry_sec)
        return resp

    if user_lock:
        return _render_login_page(
            next_url=safe_next,
            error_msg=(
                f"Standard logins from this IP are temporarily locked for {user_lock['retry_after_text']}. "
                "Administrators can still sign in below."
            ),
            status_code=status.HTTP_200_OK,
        )

    info_msg = None
    if reason == "logged_out":
        info_msg = "You have been signed out."
    elif reason == "expired":
        info_msg = "Your session expired. Please sign in again."
    elif reason == "password_reset":
        info_msg = "Your password has been reset. Please sign in with your new password."
    elif reason == "password_changed":
        info_msg = "Your password has been updated. Please sign in again."

    return _render_login_page(next_url=safe_next, info_msg=info_msg)


@app.post("/home/login", include_in_schema=False)
async def post_home_login(request: Request):
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    form = parse_qs(raw_body, keep_blank_values=True)
    username = (form.get("username", [""])[0] or "").strip()
    password = form.get("password", [""])[0] or ""
    safe_next = _sanitize_next_url(form.get("next", ["/home"])[0])

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    scope = home_auth.rate_limit_scope(username)

    lockout = home_auth.check_rate_limit(client_ip, scope=scope)
    if lockout:
        home_auth.record_locked_attempt(
            username=username,
            ip_address=client_ip,
            retry_after_sec=lockout["retry_after_sec"],
        )
        if scope == "user":
            err_msg = (
                f"Standard logins from this IP are locked. Try again in {lockout['retry_after_text']} "
                "(administrators can still sign in)."
            )
        else:
            err_msg = f"Too many failed admin login attempts. Try again in {lockout['retry_after_text']}."
        resp = _render_login_page(
            next_url=safe_next,
            error_msg=err_msg,
            last_username=username,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        resp.headers["Retry-After"] = str(lockout["retry_after_sec"])
        return resp

    matched_user = _verify_home_credentials(username, password)
    if not matched_user:
        fail_info = home_auth.record_failed_login(
            username=username,
            ip_address=client_ip,
            user_agent=request.headers.get("user-agent", ""),
        )
        if fail_info.get("exempt"):
            return _render_login_page(
                next_url=safe_next,
                error_msg="Invalid username or password.",
                last_username=username,
                status_code=status.HTTP_401_UNAUTHORIZED,
            )
        if fail_info["locked"]:
            if scope == "user":
                err_msg = (
                    f"Too many failed login attempts. Standard logins from this IP are locked for "
                    f"{home_auth.HOME_LOGIN_LOCKOUT_MIN} minutes (administrators can still sign in)."
                )
            else:
                err_msg = (
                    f"Too many failed admin login attempts. Admin logins from this IP are locked for "
                    f"{home_auth.HOME_LOGIN_LOCKOUT_MIN} minutes."
                )
            resp = _render_login_page(
                next_url=safe_next,
                error_msg=err_msg,
                last_username=username,
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            )
            resp.headers["Retry-After"] = str(fail_info["retry_after_sec"])
            return resp

        rem = fail_info["remaining"]
        attempt_word = "attempt" if rem == 1 else "attempts"
        return _render_login_page(
            next_url=safe_next,
            error_msg=f"Invalid username or password ({rem} {attempt_word} remaining).",
            last_username=username,
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    existing_token = request.cookies.get(home_auth.HOME_SESSION_COOKIE_NAME)
    if existing_token:
        home_auth.logout_session(existing_token, ip_address=client_ip)

    raw_token, _sid = home_auth.create_session(
        username=matched_user,
        ip_address=client_ip,
        user_agent=request.headers.get("user-agent", ""),
    )

    redirect_target = (
        "/home/password?forced=1"
        if home_auth.user_requires_password_change(matched_user)
        else safe_next
    )

    resp = RedirectResponse(url=redirect_target, status_code=status.HTTP_303_SEE_OTHER)
    resp.set_cookie(
        key=home_auth.HOME_SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=home_auth.HOME_SESSION_MAX_HOURS * 3600,
        httponly=True,
        samesite="lax",
        secure=_is_https_request(request),
        path="/",
    )
    return resp


@app.post("/home/logout", include_in_schema=False)
def post_home_logout(request: Request):
    raw_token = request.cookies.get(home_auth.HOME_SESSION_COOKIE_NAME)
    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    if raw_token:
        home_auth.logout_session(raw_token, ip_address=client_ip)

    resp = RedirectResponse(
        url="/home/login?reason=logged_out",
        status_code=status.HTTP_303_SEE_OTHER,
    )
    resp.delete_cookie(
        key=home_auth.HOME_SESSION_COOKIE_NAME,
        path="/",
    )
    return resp


@app.get("/home/password", include_in_schema=False)
def get_home_password_page(
    request: Request,
    updated: str = "",
    revoked: int = 0,
    forced: str = "",
    unlocked: str = "",
    user: str = Depends(require_home_auth),
):
    session = getattr(request.state, "home_session", None) or {}
    must_change_now = bool(session.get("must_change_password"))

    info_msg = None
    error_msg = None
    if must_change_now or (forced == "1" and updated != "1"):
        error_msg = (
            "An administrator has required a password change before you can continue. "
            "Please enter your current password and choose a new password below."
        )
    elif updated == "1":
        unlock_note = " Your Home Status access is now unlocked." if unlocked == "1" else ""
        if revoked > 0:
            sess_word = "session" if revoked == 1 else "sessions"
            info_msg = (
                f"Your password has been updated and {revoked} other active {sess_word} signed out."
                f"{unlock_note}"
            )
        else:
            info_msg = f"Your password has been updated.{unlock_note}"

    return _render_password_page(user=user, error_msg=error_msg, info_msg=info_msg)


@app.post("/home/password", include_in_schema=False)
async def post_home_password(
    request: Request,
    user: str = Depends(require_home_auth),
):
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    form = parse_qs(raw_body, keep_blank_values=True)
    current_password = form.get("current_password", [""])[0] or ""
    new_password = form.get("new_password", [""])[0] or ""
    confirm_password = form.get("confirm_password", [""])[0] or ""

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    session = getattr(request.state, "home_session", None) or {}
    was_forced = bool(session.get("must_change_password"))
    current_raw_token = getattr(request.state, "home_raw_token", None) or request.cookies.get(
        home_auth.HOME_SESSION_COOKIE_NAME
    )

    ok, msg, revoked = home_auth.change_user_password(
        username=user,
        current_password=current_password,
        new_password=new_password,
        confirm_password=confirm_password,
        current_raw_token=current_raw_token,
        ip_address=client_ip,
    )
    if not ok:
        return _render_password_page(
            user=user,
            error_msg=msg,
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    unlocked_qs = "&unlocked=1" if was_forced else ""
    return RedirectResponse(
        url=f"/home/password?updated=1&revoked={revoked}{unlocked_qs}",
        status_code=status.HTTP_303_SEE_OTHER,
        headers=_SENSITIVE_PAGE_HEADERS,
    )


@app.get("/home/forgot-password", include_in_schema=False)
def get_home_forgot_password_page():
    return _render_forgot_page()


@app.post("/home/forgot-password", include_in_schema=False)
async def post_home_forgot_password(request: Request):
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    form = parse_qs(raw_body, keep_blank_values=True)
    identifier = (form.get("identifier", [""])[0] or "").strip()

    if not identifier:
        return _render_forgot_page(
            error_msg="Please enter your username or recovery email address.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    lock = home_auth.check_and_record_reset_rate_limit(client_ip)
    if lock:
        resp = _render_forgot_page(
            error_msg=f"Too many password reset requests. Please try again in {lock['retry_after_text']}.",
            last_identifier=identifier,
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        resp.headers["Retry-After"] = str(lock["retry_after_sec"])
        return resp

    record = home_auth.find_user_for_reset(identifier)
    if record and record.get("email"):
        if home_mail.is_smtp_configured():
            reset_info = home_auth.create_password_reset_token(
                username=record["username"],
                requested_ip=client_ip,
                created_by="self",
            )
            sent, detail = await asyncio.to_thread(
                home_mail.send_password_reset_email,
                to_email=record["email"],
                username=record["username"],
                reset_url=reset_info["reset_url"],
                ttl_min=reset_info["ttl_min"],
                requested_by="self",
                requested_ip=client_ip,
            )
            if not sent:
                print(
                    f"[home_mail] Self-service reset email failed for {record['username']}: {detail}",
                    flush=True,
                )
        else:
            print(
                f"[home_mail] Reset requested for {record['username']}, but SMTP is not configured.",
                flush=True,
            )

    generic_msg = (
        "If an account matches that username or email and has a recovery address on file, "
        f"a single-use password reset link has been sent (valid for {home_auth.HOME_RESET_TTL_MIN} minutes)."
    )
    return _render_forgot_page(info_msg=generic_msg, status_code=status.HTTP_200_OK)


@app.get("/home/reset-password", include_in_schema=False)
def get_home_reset_password_page(token: str = ""):
    clean_token = (token or "").strip()
    token_info = home_auth.peek_password_reset_token(clean_token)
    if not token_info:
        return _render_reset_page(
            token="",
            token_info=None,
            error_msg="This password reset link is invalid or has expired. Please request a new one.",
            status_code=status.HTTP_400_BAD_REQUEST,
        )
    return _render_reset_page(token=clean_token, token_info=token_info, status_code=status.HTTP_200_OK)


@app.post("/home/reset-password", include_in_schema=False)
async def post_home_reset_password(request: Request):
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    form = parse_qs(raw_body, keep_blank_values=True)
    raw_token = (form.get("token", [""])[0] or "").strip()
    new_password = form.get("new_password", [""])[0] or ""
    confirm_password = form.get("confirm_password", [""])[0] or ""

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    ok, msg, _result = home_auth.complete_password_reset(
        raw_token=raw_token,
        new_password=new_password,
        confirm_password=confirm_password,
        ip_address=client_ip,
    )
    if not ok:
        token_info = home_auth.peek_password_reset_token(raw_token)
        return _render_reset_page(
            token=raw_token if token_info else "",
            token_info=token_info,
            error_msg=msg,
            status_code=status.HTTP_400_BAD_REQUEST,
        )

    resp = RedirectResponse(
        url="/home/login?reason=password_reset",
        status_code=status.HTTP_303_SEE_OTHER,
        headers=_SENSITIVE_PAGE_HEADERS,
    )
    resp.delete_cookie(
        key=home_auth.HOME_SESSION_COOKIE_NAME,
        path="/",
    )
    return resp

@app.get("/home", include_in_schema=False)
def get_home_status_page(user: str = Depends(require_home_auth)):
    return _serve_private_page("home_overview.html", user=user)


@app.get("/home/climate", include_in_schema=False)
def get_home_climate_page(user: str = Depends(require_home_auth)):
    return _serve_private_page("home_climate.html", user=user)


@app.get("/home/energy", include_in_schema=False)
def get_home_energy_page(user: str = Depends(require_home_auth)):
    return _serve_private_page("home_energy.html", user=user)


@app.get("/home/solar", include_in_schema=False)
def get_home_solar_page(user: str = Depends(require_home_auth)):
    return _serve_private_page("home_solar.html", user=user)


@app.get("/home/admin", include_in_schema=False)
def get_home_admin_page(user: str = Depends(require_home_admin)):
    return _serve_private_page("home_admin.html", user=user)


@app.get("/api/home/admin", include_in_schema=False)
def get_home_admin_data(
    request: Request,
    _admin: str = Depends(require_home_admin),
):
    raw_token = getattr(request.state, "home_raw_token", None) or request.cookies.get(
        home_auth.HOME_SESSION_COOKIE_NAME
    )
    snapshot = home_auth.get_admin_snapshot(
        current_raw_token=raw_token,
        event_limit=20,
    )
    snapshot["smtp"] = home_mail.get_smtp_status()
    return JSONResponse(
        content=snapshot,
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/sessions/{session_id}/revoke", include_in_schema=False)
def post_home_admin_revoke_session(
    session_id: str,
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    current_session = getattr(request.state, "home_session", None) or {}
    if current_session.get("session_id") == session_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Use Logout to end your current session",
        )
    revoked = home_auth.revoke_session_by_id(session_id, acted_by=admin_user)
    if not revoked:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found")
    return JSONResponse(
        content={"ok": True, "revoked": revoked},
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/unlock-ip", include_in_schema=False)
async def post_home_admin_unlock_ip(
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    ip_address = str((payload or {}).get("ip_address") or "").strip()
    if not ip_address:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="ip_address is required",
        )
    cleared = home_auth.unlock_ip(ip_address, acted_by=admin_user)
    if not cleared:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="IP is not currently locked",
        )
    return JSONResponse(
        content={"ok": True, "ip_address": ip_address},
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/users", include_in_schema=False)
async def post_home_admin_create_user(
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    data = payload if isinstance(payload, dict) else {}

    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    confirm_raw = data.get("confirm_password")
    confirm_password = str(confirm_raw) if confirm_raw is not None else None
    email = str(data.get("email") or "").strip()
    is_admin = bool(data.get("is_admin", False))
    must_change_password = bool(data.get("must_change_password", True))

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    ok, msg, created = home_auth.create_user(
        username=username,
        password=password,
        confirm_password=confirm_password,
        email=email,
        is_admin=is_admin,
        must_change_password=must_change_password,
        acted_by=admin_user,
        ip_address=client_ip,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    return JSONResponse(
        content={"ok": True, "message": msg, "user": created},
        status_code=status.HTTP_201_CREATED,
        headers={"Cache-Control": "no-store, private"},
    )


@app.delete("/api/home/admin/users/{username}", include_in_schema=False)
def delete_home_admin_user(
    username: str,
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    existing = home_auth.get_user_record(username)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{username}' not found",
        )

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    ok, msg, info = home_auth.delete_user(
        username=existing["username"],
        acted_by=admin_user,
        ip_address=client_ip,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    return JSONResponse(
        content={"ok": True, "message": msg, "deleted": info},
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/users/{username}/must-change-password", include_in_schema=False)
async def post_home_admin_user_must_change_password(
    username: str,
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    existing = home_auth.get_user_record(username)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{username}' not found",
        )

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    data = payload if isinstance(payload, dict) else {}

    if "must_change_password" in data:
        required = bool(data["must_change_password"])
    elif "required" in data:
        required = bool(data["required"])
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="must_change_password boolean is required",
        )

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    ok, msg, updated = home_auth.set_user_must_change_password(
        username=existing["username"],
        required=required,
        acted_by=admin_user,
        ip_address=client_ip,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    return JSONResponse(
        content={"ok": True, "message": msg, "user": updated},
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/users/{username}/email", include_in_schema=False)
async def post_home_admin_user_email(
    username: str,
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    existing = home_auth.get_user_record(username)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{username}' not found",
        )

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    email = str((payload or {}).get("email") or "").strip()

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    ok, msg, updated = home_auth.set_user_email(
        username=existing["username"],
        email=email,
        acted_by=admin_user,
        ip_address=client_ip,
    )
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=msg,
        )

    return JSONResponse(
        content={"ok": True, "message": msg, "user": updated},
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/users/{username}/reset-link", include_in_schema=False)
async def post_home_admin_user_reset_link(
    username: str,
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    existing = home_auth.get_user_record(username)
    if not existing:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"User '{username}' not found",
        )

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    send_email_flag = bool((payload or {}).get("send_email", False))

    ttl_min: int | None = None
    raw_ttl = (payload or {}).get("ttl_min")
    if raw_ttl is not None and str(raw_ttl).strip() != "":
        try:
            ttl_min = max(5, min(120, int(raw_ttl)))
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="ttl_min must be an integer between 5 and 120",
            )

    if send_email_flag:
        if not existing.get("email"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No recovery email is set for this account. Save an email first or copy a one-time link.",
            )
        if not home_mail.is_smtp_configured():
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="SMTP is not configured in .env. Copy a one-time link instead.",
            )

    client_ip = home_auth.extract_client_ip(
        request.headers,
        request.client.host if request.client else None,
    )
    reset_info = home_auth.create_password_reset_token(
        username=existing["username"],
        requested_ip=client_ip,
        created_by=admin_user,
        ttl_min=ttl_min,
    )

    if send_email_flag:
        sent, mail_detail = await asyncio.to_thread(
            home_mail.send_password_reset_email,
            to_email=existing["email"],
            username=reset_info["username"],
            reset_url=reset_info["reset_url"],
            ttl_min=reset_info["ttl_min"],
            requested_by=admin_user,
            requested_ip=client_ip,
        )
        if not sent:
            return JSONResponse(
                content={
                    "ok": False,
                    "mode": "email",
                    "email_sent": False,
                    "message": f"Email delivery failed ({mail_detail}). You can still copy the one-time reset link below.",
                    "email": existing["email"],
                    "username": reset_info["username"],
                    "reset_url": reset_info["reset_url"],
                    "expires_time": reset_info["expires_time"],
                    "ttl_min": reset_info["ttl_min"],
                },
                status_code=status.HTTP_502_BAD_GATEWAY,
                headers=_SENSITIVE_PAGE_HEADERS,
            )

        return JSONResponse(
            content={
                "ok": True,
                "mode": "email",
                "email_sent": True,
                "message": f"Reset link emailed to {existing['email']} (valid for {reset_info['ttl_min']} min).",
                "email": existing["email"],
                "username": reset_info["username"],
                "reset_url": reset_info["reset_url"],
                "expires_time": reset_info["expires_time"],
                "ttl_min": reset_info["ttl_min"],
            },
            headers=_SENSITIVE_PAGE_HEADERS,
        )

    return JSONResponse(
        content={
            "ok": True,
            "mode": "link",
            "email_sent": False,
            "message": f"One-time reset link generated for {reset_info['username']} (valid for {reset_info['ttl_min']} min).",
            "email": existing.get("email") or "",
            "username": reset_info["username"],
            "reset_url": reset_info["reset_url"],
            "expires_time": reset_info["expires_time"],
            "ttl_min": reset_info["ttl_min"],
        },
        headers=_SENSITIVE_PAGE_HEADERS,
    )

@app.get("/api/home/admin/health", include_in_schema=False)
def get_home_admin_health(
    unit: str = Query("all"),
    since: str = Query("24h"),
    limit: int = Query(25, ge=5, le=100),
    _admin: str = Depends(require_home_admin),
):
    snapshot = admin_health.get_stack_health_snapshot(
        unit_filter=unit,
        since_key=since,
        log_limit=limit,
    )
    return JSONResponse(
        content=snapshot,
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/watchdog/snooze", include_in_schema=False)
async def post_home_admin_watchdog_snooze(
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        )

    action = str(payload.get("action") or "snooze").strip().lower()
    reason = str(payload.get("reason") or "").strip()

    if action == "clear":
        snooze = hk1000_watchdog.clear_deficit_snooze()
    elif action == "today":
        snooze = hk1000_watchdog.set_deficit_snooze(
            until_midnight=True,
            set_by=admin_user,
            reason=reason,
        )
    elif action == "snooze":
        try:
            minutes = int(payload.get("minutes", 60))
        except (TypeError, ValueError):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="minutes must be an integer between 5 and 1440",
            )
        snooze = hk1000_watchdog.set_deficit_snooze(
            duration_minutes=minutes,
            set_by=admin_user,
            reason=reason,
        )
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="action must be 'snooze', 'today', or 'clear'",
        )

    return JSONResponse(
        content={
            "ok": True,
            "snooze": snooze,
            "watchdog": hk1000_watchdog.get_watchdog_snapshot(),
        },
        headers={"Cache-Control": "no-store, private"},
    )

@app.get("/api/home/admin/diagnostics", include_in_schema=False)
def get_home_admin_diagnostics(
    _admin: str = Depends(require_home_admin),
):
    snapshot = admin_diagnostics.get_diagnostics_snapshot()
    return JSONResponse(
        content=snapshot,
        headers={"Cache-Control": "no-store, private"},
    )


@app.post("/api/home/admin/caches/flush", include_in_schema=False)
async def post_home_admin_flush_cache(
    request: Request,
    _admin: str = Depends(require_home_admin),
):
    try:
        payload = await request.json()
    except Exception:
        payload = {}

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        )

    cache_key = str(payload.get("key") or "").strip().lower()
    if not cache_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="key is required (specific cache key or 'all')",
        )

    result = admin_diagnostics.flush_cache(cache_key)
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown cache key: {cache_key}",
        )

    return JSONResponse(
        content={
            "ok": True,
            "flush": result,
            "diagnostics": admin_diagnostics.get_diagnostics_snapshot(),
        },
        headers={"Cache-Control": "no-store, private"},
    )

@app.get("/api/home", include_in_schema=False)
def get_home_status_data(
    response: Response,
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    since_24h = int((datetime.now(TIMEZONE) - timedelta(hours=24)).timestamp())

    try:
        conn = get_db()
        with conn.cursor() as cur:
            cur.execute("""
                SELECT dateTime, usUnits,
                       inTemp, inHumidity, inDewpoint,
                       extraTemp1, extraHumid1,
                       outTemp, outHumidity, dewpoint,
                       rainRate, rain,
                       consBatteryVoltage,
                       outTempBatteryStatus,
                       txBatteryStatus,
                       batteryStatus1,
                       batteryStatus2
                FROM archive
                ORDER BY dateTime DESC
                LIMIT 1
            """)
            latest = cur.fetchone()

            cur.execute("""
                SELECT dateTime, usUnits,
                       inTemp, inHumidity,
                       extraTemp1, extraHumid1,
                       outTemp, outHumidity
                FROM archive
                WHERE dateTime >= %s
                ORDER BY dateTime ASC
            """, (since_24h,))
            hist_rows = cur.fetchall()
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    if not latest:
        raise HTTPException(status_code=404, detail="No WeeWX archive records found")

    units = latest["usUnits"]
    obs_dt = datetime.fromtimestamp(latest["dateTime"], tz=TIMEZONE)
    age_min = max(0, int(round((datetime.now(TIMEZONE) - obs_dt).total_seconds() / 60)))

    in_temp = to_metric(latest["inTemp"], "temp", units) if latest["inTemp"] is not None else None
    in_hum = round(float(latest["inHumidity"]), 0) if latest["inHumidity"] is not None else None
    in_dew = (
        to_metric(latest["inDewpoint"], "temp", units)
        if latest["inDewpoint"] is not None
        else _calc_dewpoint_c(in_temp, in_hum)
    )

    bar_temp = to_metric(latest["extraTemp1"], "temp", units) if latest["extraTemp1"] is not None else None
    bar_hum = round(float(latest["extraHumid1"]), 0) if latest["extraHumid1"] is not None else None
    bar_dew = _calc_dewpoint_c(bar_temp, bar_hum)

    out_temp = to_metric(latest["outTemp"], "temp", units) if latest["outTemp"] is not None else None
    out_hum = round(float(latest["outHumidity"]), 0) if latest["outHumidity"] is not None else None
    out_dew = (
        to_metric(latest["dewpoint"], "temp", units)
        if latest["dewpoint"] is not None
        else _calc_dewpoint_c(out_temp, out_hum)
    )
    out_rain_rate = to_metric(latest.get("rainRate"), "rain", units) if latest.get("rainRate") is not None else 0.0
    out_rain_tip = to_metric(latest.get("rain"), "rain", units) if latest.get("rain") is not None else 0.0

    def _diff(a, b, digits=1):
        if a is None or b is None:
            return None
        val = float(a) - float(b)
        return round(val, digits) if digits > 0 else int(round(val))

    deltas = {
        "inside_vs_outdoor": {
            "temp": _diff(in_temp, out_temp, 1),
            "humidity": _diff(in_hum, out_hum, 0),
            "dewpoint": _diff(in_dew, out_dew, 1),
        },
        "bar_vs_inside": {
            "temp": _diff(bar_temp, in_temp, 1),
            "humidity": _diff(bar_hum, in_hum, 0),
            "dewpoint": _diff(bar_dew, in_dew, 1),
        },
    }

    ventilation = _build_ventilation_advisor(
        out_temp=out_temp,
        out_hum=out_hum,
        out_dew=out_dew,
        in_temp=in_temp,
        in_dew=in_dew,
        bar_temp=bar_temp,
        bar_dew=bar_dew,
        rain_rate=out_rain_rate,
        latest_rain=out_rain_tip,
    )

    # 24h min/max directly from history rows
    all_in_temps = [
        to_metric(r["inTemp"], "temp", r["usUnits"])
        for r in hist_rows if r["inTemp"] is not None
    ]
    all_bar_temps = [
        to_metric(r["extraTemp1"], "temp", r["usUnits"])
        for r in hist_rows if r["extraTemp1"] is not None
    ]

    # Downsample to ~96 buckets (15-min resolution across 24h)
    step = max(1, len(hist_rows) // 96)
    h_labels, h_in_temp, h_bar_temp, h_out_temp, h_in_hum, h_bar_hum, h_out_hum = (
        [], [], [], [], [], [], []
    )

    for i in range(0, len(hist_rows), step):
        bucket = hist_rows[i:i + step]
        mid_row = bucket[len(bucket) // 2]
        h_labels.append(datetime.fromtimestamp(mid_row["dateTime"], tz=TIMEZONE).strftime("%H:%M"))

        b_in_t = [to_metric(r["inTemp"], "temp", r["usUnits"]) for r in bucket if r["inTemp"] is not None]
        b_bar_t = [to_metric(r["extraTemp1"], "temp", r["usUnits"]) for r in bucket if r["extraTemp1"] is not None]
        b_out_t = [to_metric(r["outTemp"], "temp", r["usUnits"]) for r in bucket if r["outTemp"] is not None]
        b_in_h = [float(r["inHumidity"]) for r in bucket if r["inHumidity"] is not None]
        b_bar_h = [float(r["extraHumid1"]) for r in bucket if r["extraHumid1"] is not None]
        b_out_h = [float(r["outHumidity"]) for r in bucket if r["outHumidity"] is not None]

        h_in_temp.append(round(sum(b_in_t) / len(b_in_t), 1) if b_in_t else None)
        h_bar_temp.append(round(sum(b_bar_t) / len(b_bar_t), 1) if b_bar_t else None)
        h_out_temp.append(round(sum(b_out_t) / len(b_out_t), 1) if b_out_t else None)
        h_in_hum.append(round(sum(b_in_h) / len(b_in_h), 1) if b_in_h else None)
        h_bar_hum.append(round(sum(b_bar_h) / len(b_bar_h), 1) if b_bar_h else None)
        h_out_hum.append(round(sum(b_out_h) / len(b_out_h), 1) if b_out_h else None)

    batteries = [
        _eval_battery("Console", "voltage", latest.get("consBatteryVoltage")),
        _eval_battery("Outdoor T/RH Sensor", "binary", latest.get("outTempBatteryStatus")),
        _eval_battery("Sensor Array", "binary", latest.get("txBatteryStatus")),
        _eval_battery("Lightning Sensor", "bars", latest.get("batteryStatus1")),
        _eval_battery("AQI Combo Sensor", "bars", latest.get("batteryStatus2")),
    ]

    states = {b["state"] for b in batteries}
    if "crit" in states:
        overall = {"state": "crit", "text": "Battery replacement required"}
    elif "warn" in states:
        overall = {"state": "warn", "text": "One or more batteries getting low"}
    elif "unknown" in states:
        overall = {"state": "warn", "text": "Some sensor telemetry missing"}
    else:
        overall = {"state": "ok", "text": "All sensors healthy"}

    return {
        "updated_at": obs_dt.strftime("%a %d %b %Y, %I:%M %p"),
        "age_minutes": age_min,
        "inside": {
            "temp": round(in_temp, 1) if in_temp is not None else None,
            "humidity": int(in_hum) if in_hum is not None else None,
            "dewpoint": round(in_dew, 1) if in_dew is not None else None,
            "min_24h": round(min(all_in_temps), 1) if all_in_temps else None,
            "max_24h": round(max(all_in_temps), 1) if all_in_temps else None,
        },
        "bar_area": {
            "temp": round(bar_temp, 1) if bar_temp is not None else None,
            "humidity": int(bar_hum) if bar_hum is not None else None,
            "dewpoint": round(bar_dew, 1) if bar_dew is not None else None,
            "min_24h": round(min(all_bar_temps), 1) if all_bar_temps else None,
            "max_24h": round(max(all_bar_temps), 1) if all_bar_temps else None,
        },
        "history_24h": {
            "labels": h_labels,
            "inside_temp": h_in_temp,
            "bar_temp": h_bar_temp,
            "out_temp": h_out_temp,
            "inside_hum": h_in_hum,
            "bar_hum": h_bar_hum,
            "out_hum": h_out_hum,
        },
        "outdoor": {
            "temp": round(out_temp, 1) if out_temp is not None else None,
            "humidity": int(out_hum) if out_hum is not None else None,
            "dewpoint": round(out_dew, 1) if out_dew is not None else None,
        },
        "deltas": deltas,
        "ventilation": ventilation,
        "battery_summary": overall,
        "batteries": batteries,
    }

def _eval_solar_status(
    latest: dict,
    age_min: int,
    latest_rad: int | None,
    max_vgrid_today: float | None,
) -> dict:
    ac_w = latest.get("ac_w") or 0
    ppv1_w = latest.get("ppv1_w") or 0
    ppv2_w = latest.get("ppv2_w") or 0
    ppv_w = latest.get("ppv_w")
    if ppv_w is None:
        ppv_w = ppv1_w + ppv2_w
    work_mode = latest.get("work_mode")
    vgrid = latest.get("vgrid_v")
    temp_c = latest.get("temp_c")
    temp_air = latest.get("temp_air_c")
    err = latest.get("error_codes") or 0
    warn = latest.get("warning_code") or 0

    if age_min > 20:
        return {
            "state": "warn",
            "badge": f"Stale ({age_min}m)",
            "detail": "Inverter poller has not reported recently",
        }
    if err != 0:
        return {
            "state": "crit",
            "badge": "Inverter Fault",
            "detail": f"Active inverter error code: {err}",
        }
    if vgrid is not None and float(vgrid) >= 253.0:
        return {
            "state": "crit" if float(vgrid) >= 256.0 else "warn",
            "badge": "Grid Voltage High",
            "detail": f"Grid at {float(vgrid):.1f} V (AS/NZS 4777 limit 253 V)",
        }
    if latest_rad is not None and latest_rad >= 350 and ac_w < 100:
        return {
            "state": "warn",
            "badge": "Output Drop",
            "detail": f"High sun ({latest_rad} W/m²) but inverter outputting {ac_w} W — check trip/curtailment",
        }
    if max(ppv1_w, ppv2_w) >= 500 and min(ppv1_w, ppv2_w) <= 20:
        low_str = "String 1" if ppv1_w < ppv2_w else "String 2"
        return {
            "state": "warn",
            "badge": "String Drop",
            "detail": f"{low_str} near 0 W while sibling string is at {max(ppv1_w, ppv2_w)} W",
        }
    if (temp_c is not None and float(temp_c) >= 65.0) or (temp_air is not None and float(temp_air) >= 75.0):
        return {
            "state": "warn",
            "badge": "Running Hot",
            "detail": f"Heatsink {float(temp_c or 0):.1f}°C · Internal air {float(temp_air or 0):.1f}°C",
        }
    is_benign_standby_warn = (
        warn in SOLAR_IGNORE_STANDBY_WARNINGS
        and ppv_w <= SOLAR_IGNORE_WARN_MAX_PV_W
        and (work_mode is None or work_mode in (0, 1, 5))
    )
    if warn != 0 and not is_benign_standby_warn:
        return {
            "state": "warn",
            "badge": f"Warning ({warn})",
            "detail": "Inverter reported a non-zero warning code",
        }
    if max_vgrid_today is not None and max_vgrid_today >= 253.0:
        return {
            "state": "warn",
            "badge": "Voltage Watch",
            "detail": f"Grid peaked at {max_vgrid_today:.1f} V earlier today (now {float(vgrid or 0):.1f} V)",
        }
    if ac_w > 15:
        return {
            "state": "ok",
            "badge": "Generating",
            "detail": f"String 1: {ppv1_w} W · String 2: {ppv2_w} W",
        }
    return {
        "state": "dc",
        "badge": "Standby",
        "detail": "No active solar generation",
    }

def _analyze_solar_diagnostics(
    all_buckets: list[int],
    solar_by_bucket: dict[int, dict],
    rad_by_bucket: dict[int, int],
    out_temp_by_bucket: dict[int, float],
    cap_kw: float,
    window: str,
) -> tuple[dict[int, str | None], dict[int, float | None], dict]:
    """Classify 5-minute solar buckets for curtailment, clipping, and thermal derating."""
    clip_thresh_kw = round(cap_kw * 0.97, 2) if cap_kw >= 2.0 else None

    marker_by_bucket: dict[int, str | None] = {}
    panel_est_by_bucket: dict[int, float | None] = {}

    clip_mins = 0
    curtail_mins = 0
    thermal_mins = 0
    peak_panel_c = None
    max_thermal_loss_pct = 0.0

    raw_windows: list[dict] = []
    cur_win: dict | None = None

    for b in all_buckets:
        s_row = solar_by_bucket.get(b)
        rad = rad_by_bucket.get(b)
        out_t = out_temp_by_bucket.get(b)

        panel_est = None
        if out_t is not None:
            if rad is not None and rad >= 50:
                panel_est = round(out_t + 0.031 * rad, 1)
            else:
                panel_est = round(out_t, 1)
        panel_est_by_bucket[b] = panel_est

        ac_w = s_row.get("ac_w") if s_row else None
        ac_kw = float(ac_w) / 1000.0 if ac_w is not None else None
        vgrid = float(s_row["vgrid_v"]) if (s_row and s_row.get("vgrid_v") is not None) else None
        inv_t = float(s_row["temp_c"]) if (s_row and s_row.get("temp_c") is not None) else None
        air_t = float(s_row["temp_air_c"]) if (s_row and s_row.get("temp_air_c") is not None) else None

        if panel_est is not None and rad is not None and rad >= 200:
            if peak_panel_c is None or panel_est > peak_panel_c:
                peak_panel_c = panel_est
            loss_pct = max(0.0, (panel_est - 25.0) * 0.38)
            if loss_pct > max_thermal_loss_pct:
                max_thermal_loss_pct = loss_pct

        is_curtail = (
            vgrid is not None
            and vgrid >= 253.0
            and ((rad is not None and rad >= 200) or (ac_w is not None and ac_w >= 100))
        )
        is_clip = (
            clip_thresh_kw is not None
            and ac_kw is not None
            and ac_kw >= clip_thresh_kw
            and (rad is None or rad >= 550)
        )
        is_thermal = (
            not is_curtail
            and not is_clip
            and ac_w is not None
            and ac_w >= 500
            and (
                (inv_t is not None and inv_t >= 55.0)
                or (air_t is not None and air_t >= 65.0)
                or (panel_est is not None and panel_est >= 60.0 and rad is not None and rad >= 600)
            )
        )

        marker = None
        if is_curtail:
            marker = "curtailment"
            curtail_mins += 5
        elif is_clip:
            marker = "clipping"
            clip_mins += 5
        elif is_thermal:
            marker = "thermal"
            thermal_mins += 5

        marker_by_bucket[b] = marker

        if marker is not None:
            # Allow a single 5-min passing cloud gap (<= 600s) before splitting a window
            if cur_win and cur_win["type"] == marker and (b - cur_win["end_b"]) <= 600:
                cur_win["end_b"] = b
                cur_win["count"] += 1
                if ac_kw is not None:
                    cur_win["max_kw"] = max(cur_win["max_kw"], ac_kw)
                if rad is not None:
                    cur_win["max_rad"] = max(cur_win["max_rad"], rad)
                if vgrid is not None:
                    cur_win["max_vgrid"] = max(cur_win["max_vgrid"], vgrid)
                if panel_est is not None:
                    cur_win["max_panel"] = max(cur_win["max_panel"], panel_est)
                if inv_t is not None:
                    cur_win["max_inv_t"] = max(cur_win["max_inv_t"], inv_t)
            else:
                if cur_win:
                    raw_windows.append(cur_win)
                cur_win = {
                    "type": marker,
                    "start_b": b,
                    "end_b": b,
                    "count": 1,
                    "max_kw": ac_kw or 0.0,
                    "max_rad": rad or 0,
                    "max_vgrid": vgrid or 0.0,
                    "max_panel": panel_est or 0.0,
                    "max_inv_t": inv_t or 0.0,
                }

    if cur_win:
        raw_windows.append(cur_win)

    fmt_str = "%a %I:%M %p" if window == "7d" else "%I:%M %p"
    label_map = {
        "clipping": "Inverter Clipping",
        "curtailment": "Grid Voltage Limit",
        "thermal": "Thermal Derating",
    }

    windows_out = []
    for w in reversed(raw_windows):
        dur_min = w["count"] * 5
        if w["type"] != "curtailment" and dur_min < 10:
            continue

        s_dt = datetime.fromtimestamp(w["start_b"], tz=TIMEZONE)
        e_dt = datetime.fromtimestamp(w["end_b"] + 300, tz=TIMEZONE)
        s_lbl = s_dt.strftime(fmt_str).replace(" 0", " ").lstrip("0")
        e_lbl = e_dt.strftime("%I:%M %p").lstrip("0")

        if w["type"] == "clipping":
            rad_txt = f" · Peak {w['max_rad']} W/m²" if w["max_rad"] > 0 else ""
            detail = f"Pinned at {w['max_kw']:.2f} kW{rad_txt}"
        elif w["type"] == "curtailment":
            detail = f"Peak grid {w['max_vgrid']:.1f} V (≥ 253 V)"
        else:
            parts = []
            if w["max_panel"] > 0:
                loss = max(0.0, (w["max_panel"] - 25.0) * 0.38)
                parts.append(f"Est. panel {w['max_panel']:.0f}°C (−{loss:.0f}%)")
            if w["max_inv_t"] >= 55.0:
                parts.append(f"Inverter {w['max_inv_t']:.1f}°C")
            detail = " · ".join(parts) or "Elevated thermal load"

        windows_out.append({
            "type": w["type"],
            "label": label_map[w["type"]],
            "start_label": s_lbl,
            "end_label": e_lbl,
            "range_label": f"{s_lbl} – {e_lbl}",
            "duration_min": dur_min,
            "detail": detail,
        })
        if len(windows_out) >= 6:
            break

    diagnostics = {
        "cap_kw": round(cap_kw, 2),
        "clipping_threshold_kw": clip_thresh_kw,
        "clipping_mins": clip_mins,
        "curtailment_mins": curtail_mins,
        "thermal_mins": thermal_mins,
        "peak_panel_est_c": round(peak_panel_c, 1) if peak_panel_c is not None else None,
        "max_thermal_loss_pct": round(max_thermal_loss_pct, 1) if peak_panel_c is not None else None,
        "windows": windows_out,
    }
    return marker_by_bucket, panel_est_by_bucket, diagnostics

from energy_metrics import get_home_energy_payload, get_agl_bill_report


@app.get("/api/home/energy", include_in_schema=False)
def get_home_energy_data(
    response: Response,
    window: Literal["today", "24h", "7d"] = Query(default="today", alias="range"),
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    try:
        return get_home_energy_payload(window)
    except Exception as exc:
        return {"available": False, "range": window, "error": str(exc)}


@app.get("/api/home/energy/bill-report", include_in_schema=False)
def get_home_energy_bill_report(
    response: Response,
    start: str = Query(..., description="Inclusive start date (YYYY-MM-DD)"),
    end: str = Query(..., description="Inclusive end date (YYYY-MM-DD)"),
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    try:
        return get_agl_bill_report(start, end)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Bill report error: {exc}")


@app.get("/api/home/energy/battery-sim", include_in_schema=False)
def get_home_energy_battery_sim(
    response: Response,
    days: str = Query(default="all", description="Lookback days (1-3650) or 'all'"),
    start: str | None = Query(default=None, description="Inclusive start date (YYYY-MM-DD)"),
    end: str | None = Query(default=None, description="Inclusive end date (YYYY-MM-DD)"),
    capacity_kwh: float = Query(default=15.0, ge=2.0, le=60.0),
    reserve_pct: float = Query(default=10.0, ge=0.0, le=50.0),
    max_charge_kw: float = Query(default=5.0, ge=1.0, le=15.0),
    max_discharge_kw: float = Query(default=5.0, ge=1.0, le=15.0),
    rte_pct: float = Query(default=90.0, ge=70.0, le=98.0),
    idle_w: float = Query(default=0.0, ge=0.0, le=250.0),
    coupling: Literal["whole_home", "goodwe_only"] = Query(default="whole_home"),
    net_cost_aud: float = Query(default=13560.0, ge=0.0, le=100000.0),
    base_install_aud: float | None = Query(default=None, ge=0.0, le=50000.0),
    per_kwh_aud: float | None = Query(default=None, ge=0.0, le=5000.0),
    rebate_aud: float = Query(default=0.0, ge=0.0, le=50000.0),
    seasonal_factor: float = Query(default=0.85, ge=0.60, le=1.20),
    degradation_pct: float = Query(default=2.0, ge=0.0, le=5.0),
    tariff_esc_pct: float = Query(default=0.0, ge=0.0, le=10.0),
    offset_rate_pct: float = Query(default=5.5, ge=0.0, le=12.0),
    target_payback_yr: float = Query(default=6.0, ge=2.0, le=15.0),
    horizon_years: int = Query(default=15, ge=5, le=20),
    trace_date: str | None = Query(default=None, description="Day for 5-min SoC trace (YYYY-MM-DD)"),
    usage_c: float | None = Query(default=None, ge=0.0, le=300.0),
    supply_c: float | None = Query(default=None, ge=0.0, le=1000.0),
    fit_t1_c: float | None = Query(default=None, ge=0.0, le=150.0),
    fit_t1_kwh: float | None = Query(default=None, ge=0.0, le=100.0),
    fit_t2_c: float | None = Query(default=None, ge=0.0, le=150.0),
    refresh: bool = Query(default=False, description="Bypass cache for this request"),
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"

    def _clean_iso(val: str | None, name: str) -> str | None:
        if val is None or not val.strip():
            return None
        s = val.strip()
        try:
            datetime.strptime(s, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid {name} date (expected YYYY-MM-DD)")
        return s

    start_iso = _clean_iso(start, "start")
    end_iso = _clean_iso(end, "end")
    trace_iso = _clean_iso(trace_date, "trace_date")
    if start_iso and end_iso and start_iso > end_iso:
        raise HTTPException(status_code=400, detail="start date must be on or before end date")

    days_raw = (days or "all").strip().lower()
    if days_raw in ("all", "0"):
        days_limit = 0
    elif days_raw.isdigit() and 1 <= int(days_raw) <= 3650:
        days_limit = int(days_raw)
    else:
        raise HTTPException(status_code=400, detail="Invalid days parameter (use 'all' or 1-3650)")

    overrides = {
        "usage_c": usage_c,
        "supply_c": supply_c,
        "fit_t1_c": fit_t1_c,
        "fit_t1_kwh": fit_t1_kwh,
        "fit_t2_c": fit_t2_c,
    }
    tariff_overrides = overrides if any(v is not None for v in overrides.values()) else None

    try:
        from battery_sim import get_battery_sim_payload

        return get_battery_sim_payload(
            days_limit=days_limit,
            start_date=start_iso,
            end_date=end_iso,
            capacity_kwh=capacity_kwh,
            reserve_pct=reserve_pct,
            max_charge_kw=max_charge_kw,
            max_discharge_kw=max_discharge_kw,
            rte_pct=rte_pct,
            idle_w=idle_w,
            coupling=coupling,
            net_cost_aud=net_cost_aud,
            base_install_aud=base_install_aud,
            per_kwh_aud=per_kwh_aud,
            rebate_aud=rebate_aud,
            seasonal_factor=seasonal_factor,
            degradation_pct=degradation_pct,
            tariff_esc_pct=tariff_esc_pct,
            offset_rate_pct=offset_rate_pct,
            target_payback_yr=target_payback_yr,
            horizon_years=horizon_years,
            trace_date=trace_iso,
            tariff_overrides=tariff_overrides,
            use_cache=not refresh,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Battery simulator error: {exc}")


@app.get("/api/home/solar", include_in_schema=False)
def get_home_solar_data(
    response: Response,
    window: Literal["today", "24h", "7d"] = Query(default="today", alias="range"),
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    now_local = datetime.now(TIMEZONE)
    midnight_epoch = int(
        now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )
    cap_since_epoch = int((now_local - timedelta(days=30)).timestamp())

    if window == "7d":
        since_epoch = int((now_local - timedelta(days=7)).timestamp())
        max_points = 168
        label_fmt = "%a %H:%M"
    elif window == "24h":
        since_epoch = int((now_local - timedelta(hours=24)).timestamp())
        max_points = 144
        label_fmt = "%H:%M"
    else:
        since_epoch = midnight_epoch
        max_points = 288
        label_fmt = "%H:%M"

    try:
        conn = get_db()
        with conn.cursor() as cur:
            latest = _safe_one(
                cur,
                "SELECT * FROM solar_archive ORDER BY dateTime DESC LIMIT 1",
            )
            if not latest:
                conn.close()
                return {"available": False, "range": window}

            today_stats = _safe_one(
                cur,
                """
                SELECT COUNT(*) AS today_rows,
                       MAX(ac_w) AS peak_ac_w,
                       MAX(vgrid_v) AS max_vgrid,
                       MAX(temp_c) AS max_temp_c,
                       MAX(CASE WHEN dateTime >= %s THEN e_day_kwh END) AS max_e_day
                FROM solar_archive
                WHERE dateTime >= %s
                """,
                (midnight_epoch + 16200, midnight_epoch),
            ) or {}

            cap_row = _safe_one(
                cur,
                "SELECT MAX(ac_w) AS max_ac_30d FROM solar_archive WHERE dateTime >= %s",
                (cap_since_epoch,),
            ) or {}

            cur.execute(
                """
                SELECT dateTime, ppv1_w, ppv2_w, ppv_w, ac_w,
                       vgrid_v, temp_c, temp_air_c
                FROM solar_archive
                WHERE dateTime >= %s
                ORDER BY dateTime ASC
                """,
                (since_epoch,),
            )
            solar_rows = cur.fetchall() or []

            cur.execute(
                """
                SELECT dateTime, usUnits, outTemp, radiation, luminosity
                FROM archive
                WHERE dateTime >= %s
                ORDER BY dateTime ASC
                """,
                (since_epoch,),
            )
            wx_rows = cur.fetchall() or []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    # Align WeeWX and GoodWe readings onto shared 5-minute buckets
    solar_by_bucket = {}
    for r in solar_rows:
        b = (int(r["dateTime"]) // 300) * 300
        solar_by_bucket[b] = r

    rad_by_bucket = {}
    out_temp_by_bucket = {}
    for r in wx_rows:
        b = (int(r["dateTime"]) // 300) * 300
        rad_val = _calc_solar_wm2(r.get("radiation"), r.get("luminosity"))
        if rad_val is not None:
            rad_by_bucket[b] = rad_val
        if r.get("outTemp") is not None:
            t_c = to_metric(r["outTemp"], "temp", r["usUnits"])
            if t_c is not None:
                out_temp_by_bucket[b] = float(t_c)

    observed_30d_kw = (
        float(cap_row["max_ac_30d"]) / 1000.0
        if cap_row.get("max_ac_30d") is not None
        else 0.0
    )
    cap_kw = (
        SOLAR_INVERTER_MAX_KW
        if SOLAR_INVERTER_MAX_KW > 0
        else (round(observed_30d_kw, 2) if observed_30d_kw >= 0.5 else 5.0)
    )

    all_buckets = sorted(set(solar_by_bucket.keys()) | set(rad_by_bucket.keys()))
    marker_by_bucket, panel_est_by_bucket, diagnostics = _analyze_solar_diagnostics(
        all_buckets, solar_by_bucket, rad_by_bucket, out_temp_by_bucket, cap_kw, window
    )

    step = max(1, len(all_buckets) // max_points)
    labels, ac_kw, s1_kw, s2_kw, rad_wm2, vgrid_v, inv_temp_c, out_temp_c, panel_est_c, markers = (
        [], [], [], [], [], [], [], [], [], []
    )

    for i in range(0, len(all_buckets), step):
        grp = all_buckets[i:i + step]
        mid_ts = grp[len(grp) // 2]
        labels.append(datetime.fromtimestamp(mid_ts, tz=TIMEZONE).strftime(label_fmt))

        ac_vals = [solar_by_bucket[t]["ac_w"] / 1000.0 for t in grp if t in solar_by_bucket and solar_by_bucket[t]["ac_w"] is not None]
        s1_vals = [solar_by_bucket[t]["ppv1_w"] / 1000.0 for t in grp if t in solar_by_bucket and solar_by_bucket[t]["ppv1_w"] is not None]
        s2_vals = [solar_by_bucket[t]["ppv2_w"] / 1000.0 for t in grp if t in solar_by_bucket and solar_by_bucket[t]["ppv2_w"] is not None]
        vg_vals = [float(solar_by_bucket[t]["vgrid_v"]) for t in grp if t in solar_by_bucket and solar_by_bucket[t]["vgrid_v"] is not None]
        tp_vals = [float(solar_by_bucket[t]["temp_c"]) for t in grp if t in solar_by_bucket and solar_by_bucket[t]["temp_c"] is not None]
        rd_vals = [rad_by_bucket[t] for t in grp if t in rad_by_bucket]
        ot_vals = [out_temp_by_bucket[t] for t in grp if t in out_temp_by_bucket]
        pe_vals = [panel_est_by_bucket[t] for t in grp if panel_est_by_bucket.get(t) is not None]

        grp_markers = {marker_by_bucket.get(t) for t in grp}
        if "curtailment" in grp_markers:
            grp_marker = "curtailment"
        elif "clipping" in grp_markers:
            grp_marker = "clipping"
        elif "thermal" in grp_markers:
            grp_marker = "thermal"
        else:
            grp_marker = None

        ac_kw.append(round(sum(ac_vals) / len(ac_vals), 2) if ac_vals else None)
        s1_kw.append(round(sum(s1_vals) / len(s1_vals), 2) if s1_vals else None)
        s2_kw.append(round(sum(s2_vals) / len(s2_vals), 2) if s2_vals else None)
        vgrid_v.append(round(max(vg_vals), 1) if vg_vals else None)
        inv_temp_c.append(round(sum(tp_vals) / len(tp_vals), 1) if tp_vals else None)
        rad_wm2.append(int(round(sum(rd_vals) / len(rd_vals))) if rd_vals else None)
        out_temp_c.append(round(sum(ot_vals) / len(ot_vals), 1) if ot_vals else None)
        panel_est_c.append(round(max(pe_vals), 1) if pe_vals else None)
        markers.append(grp_marker)

    latest_dt = datetime.fromtimestamp(int(latest["dateTime"]), tz=TIMEZONE)
    age_min = max(0, int(round((now_local - latest_dt).total_seconds() / 60)))
    latest_bucket = (int(latest["dateTime"]) // 300) * 300
    latest_rad = rad_by_bucket.get(latest_bucket)
    if latest_rad is None and rad_by_bucket:
        latest_rad = rad_by_bucket[max(rad_by_bucket.keys())]

    latest_out_temp = out_temp_by_bucket.get(latest_bucket)
    if latest_out_temp is None and out_temp_by_bucket:
        latest_out_temp = out_temp_by_bucket[max(out_temp_by_bucket.keys())]

    latest_panel_est = panel_est_by_bucket.get(latest_bucket)
    latest_thermal_loss = (
        round(max(0.0, (latest_panel_est - 25.0) * 0.38), 1)
        if (latest_panel_est is not None and latest_rad is not None and latest_rad >= 150)
        else None
    )

    max_vgrid_today = (
        round(float(today_stats["max_vgrid"]), 1)
        if today_stats.get("max_vgrid") is not None
        else None
    )
    peak_ac_kw = (
        round(float(today_stats["peak_ac_w"]) / 1000.0, 2)
        if today_stats.get("peak_ac_w") is not None
        else None
    )
    if today_stats.get("max_e_day") is not None:
        e_day_kwh = round(float(today_stats["max_e_day"]), 1)
    elif (today_stats.get("today_rows") or 0) > 0:
        e_day_kwh = 0.0
    elif latest.get("e_day_kwh") is not None:
        e_day_kwh = round(float(latest["e_day_kwh"]), 1)
    else:
        e_day_kwh = None

    ac_w_now = latest.get("ac_w")
    yield_ratio = None
    if ac_w_now is not None and latest_rad is not None and latest_rad >= 150:
        yield_ratio = round((ac_w_now / 1000.0) / (latest_rad / 100.0), 2)

    status_info = _eval_solar_status(latest, age_min, latest_rad, max_vgrid_today)

    return {
        "available": True,
        "range": window,
        "updated_at": latest_dt.strftime("%I:%M %p").lstrip("0"),
        "age_minutes": age_min,
        "status": status_info,
        "diagnostics": diagnostics,
        "current": {
            "ac_kw": round(ac_w_now / 1000.0, 2) if ac_w_now is not None else None,
            "ac_w": ac_w_now,
            "ppv_w": latest.get("ppv_w"),
            "ppv1_w": latest.get("ppv1_w"),
            "vpv1_v": round(float(latest["vpv1_v"]), 1) if latest.get("vpv1_v") is not None else None,
            "ipv1_a": round(float(latest["ipv1_a"]), 1) if latest.get("ipv1_a") is not None else None,
            "ppv2_w": latest.get("ppv2_w"),
            "vpv2_v": round(float(latest["vpv2_v"]), 1) if latest.get("vpv2_v") is not None else None,
            "ipv2_a": round(float(latest["ipv2_a"]), 1) if latest.get("ipv2_a") is not None else None,
            "e_day_kwh": e_day_kwh,
            "e_total_kwh": round(float(latest["e_total_kwh"]), 1) if latest.get("e_total_kwh") is not None else None,
            "peak_ac_kw": peak_ac_kw,
            "cap_kw": round(cap_kw, 2),
            "vgrid_v": round(float(latest["vgrid_v"]), 1) if latest.get("vgrid_v") is not None else None,
            "max_vgrid_today": max_vgrid_today,
            "fgrid_hz": round(float(latest["fgrid_hz"]), 2) if latest.get("fgrid_hz") is not None else None,
            "temp_c": round(float(latest["temp_c"]), 1) if latest.get("temp_c") is not None else None,
            "temp_air_c": round(float(latest["temp_air_c"]), 1) if latest.get("temp_air_c") is not None else None,
            "out_temp_c": latest_out_temp,
            "panel_est_c": latest_panel_est,
            "thermal_loss_pct": latest_thermal_loss,
            "rad_wm2": latest_rad,
            "yield_per_100wm2": yield_ratio,
        },
        "series": {
            "labels": labels,
            "ac_kw": ac_kw,
            "s1_kw": s1_kw,
            "s2_kw": s2_kw,
            "rad_wm2": rad_wm2,
            "vgrid_v": vgrid_v,
            "temp_c": inv_temp_c,
            "out_temp_c": out_temp_c,
            "panel_est_c": panel_est_c,
            "markers": markers,
        },
    }

@app.get("/api/home/solar/ledger", include_in_schema=False)
def get_home_solar_ledger(
    response: Response,
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    now_local = datetime.now(TIMEZONE)
    now_epoch = time.time()
    today_date = now_local.date()
    today_iso = today_date.isoformat()

    if SOLAR_LEDGER_CACHE_FILE.is_file():
        try:
            cached = json.loads(SOLAR_LEDGER_CACHE_FILE.read_text(encoding="utf-8"))
            if (
                cached.get("schema_version") == 2
                and cached.get("date_iso") == today_iso
                and now_epoch - cached.get("fetched_epoch", 0) < SOLAR_LEDGER_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    tz_offset_sec = int(now_local.utcoffset().total_seconds())
    epoch_base_date = datetime(1970, 1, 1).date()

    try:
        conn = get_db()
        with conn.cursor() as cur:
            # Group 5-minute GoodWe rows into local calendar days (ignoring pre-04:30 stale e_day rollovers)
            cur.execute(
                """
                SELECT FLOOR((dateTime + %s) / 86400) AS day_idx,
                       MAX(CASE WHEN MOD(dateTime + %s, 86400) >= 16200 THEN e_day_kwh END) AS e_day_kwh,
                       SUM(CASE WHEN ac_w > 0 THEN ac_w ELSE 0 END) / 12000.0 AS est_kwh,
                       MAX(ac_w) AS peak_ac_w,
                       MAX(vgrid_v) AS max_vgrid,
                       MAX(temp_c) AS max_temp_c,
                       SUM(CASE WHEN ac_w > 20 THEN 1 ELSE 0 END) AS active_buckets,
                       COUNT(*) AS samples
                FROM solar_archive
                GROUP BY day_idx
                ORDER BY day_idx ASC
                """,
                (tz_offset_sec, tz_offset_sec),
            )
            solar_days = cur.fetchall() or []

            if not solar_days:
                conn.close()
                return {"available": False}

            lifetime_row = _safe_one(
                cur, "SELECT MAX(e_total_kwh) AS lifetime_kwh FROM solar_archive"
            ) or {}

            unit_row = _safe_one(
                cur, "SELECT usUnits FROM archive ORDER BY dateTime DESC LIMIT 1"
            )
            units = unit_row["usUnits"] if unit_row else 16

            first_solar_date = epoch_base_date + timedelta(days=int(solar_days[0]["day_idx"]))
            wx_since_epoch = int(
                datetime(
                    first_solar_date.year,
                    first_solar_date.month,
                    first_solar_date.day,
                    tzinfo=TIMEZONE,
                ).timestamp()
            ) - 86400

            cur.execute(
                """
                SELECT dateTime, sum
                FROM archive_day_rain
                WHERE dateTime >= %s AND sum IS NOT NULL
                """,
                (wx_since_epoch,),
            )
            rain_rows = cur.fetchall() or []

            cur.execute(
                """
                SELECT dateTime, max
                FROM archive_day_outTemp
                WHERE dateTime >= %s AND max IS NOT NULL
                """,
                (wx_since_epoch,),
            )
            temp_rows = cur.fetchall() or []

            rad_rows = []
            try:
                cur.execute(
                    """
                    SELECT dateTime, max
                    FROM archive_day_radiation
                    WHERE dateTime >= %s AND max IS NOT NULL
                    """,
                    (wx_since_epoch,),
                )
                rad_rows = cur.fetchall() or []
            except pymysql.MySQLError:
                rad_rows = []

            lum_rows = []
            if not rad_rows:
                try:
                    cur.execute(
                        """
                        SELECT dateTime, max
                        FROM archive_day_luminosity
                        WHERE dateTime >= %s AND max IS NOT NULL
                        """,
                        (wx_since_epoch,),
                    )
                    lum_rows = cur.fetchall() or []
                except pymysql.MySQLError:
                    lum_rows = []

            meter_rows = []
            try:
                cur.execute(
                    """
                    SELECT dateTime, gen_w, grid_export_w
                    FROM meter_archive
                    WHERE gen_w IS NOT NULL AND grid_export_w IS NOT NULL
                    ORDER BY dateTime ASC
                    """
                )
                meter_rows = cur.fetchall() or []
            except pymysql.MySQLError:
                meter_rows = []
        conn.close()
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    # Map WeeWX daily weather metrics by local date
    rain_by_date: dict = {}
    for r in rain_rows:
        d = datetime.fromtimestamp(int(r["dateTime"]), tz=TIMEZONE).date()
        rain_by_date[d] = rain_by_date.get(d, 0.0) + _rain_to_mm_exact(r["sum"], units)

    temp_max_by_date: dict = {}
    for r in temp_rows:
        d = datetime.fromtimestamp(int(r["dateTime"]), tz=TIMEZONE).date()
        t_val = to_metric(r["max"], "temp", units)
        if t_val is not None:
            temp_max_by_date[d] = max(temp_max_by_date[d], t_val) if d in temp_max_by_date else t_val

    rad_max_by_date: dict = {}
    for r in rad_rows:
        d = datetime.fromtimestamp(int(r["dateTime"]), tz=TIMEZONE).date()
        val = int(round(float(r["max"])))
        rad_max_by_date[d] = max(rad_max_by_date[d], val) if d in rad_max_by_date else val
    for r in lum_rows:
        d = datetime.fromtimestamp(int(r["dateTime"]), tz=TIMEZONE).date()
        val = int(round(float(r["max"]) / LUX_TO_WM2))
        rad_max_by_date[d] = max(rad_max_by_date[d], val) if d in rad_max_by_date else val

    # Integrate HK1000-backed Fronius floor (exact) and calibrated estimate per local day
    meter_by_date: dict = {}
    fr_cal: dict | None = None
    if meter_rows:
        from energy_metrics import (
            _agl_config,
            _calibrate_estimator,
            _estimate_point,
        )

        em_cfg = _agl_config()
        meter_tuples = [
            (int(r["dateTime"]), int(r["gen_w"]), int(r["grid_export_w"]))
            for r in meter_rows
        ]
        cal_cutoff = int((now_local - timedelta(days=30)).timestamp())
        cal_tuples = [t for t in meter_tuples if t[0] >= cal_cutoff]
        fr_cal = _calibrate_estimator(cal_tuples if len(cal_tuples) >= 30 else meter_tuples, em_cfg)

        prev_ts_by_day: dict = {}
        for ts, gen_w, grid_w in meter_tuples:
            md = datetime.fromtimestamp(ts, tz=TIMEZONE).date()
            if md > today_date:
                continue
            prev_ts = prev_ts_by_day.get(md)
            dt_hr = (
                min(ts - prev_ts, 300) / 3600.0
                if (prev_ts is not None and ts > prev_ts)
                else (60.0 / 3600.0)
            )
            prev_ts_by_day[md] = ts
            pt = _estimate_point(ts, gen_w, grid_w, fr_cal, em_cfg)
            acc = meter_by_date.setdefault(
                md,
                {
                    "samples": 0,
                    "fronius_min_kwh": 0.0,
                    "fronius_est_kwh": 0.0,
                    "peak_combined_w": 0,
                },
            )
            acc["samples"] += 1
            acc["fronius_min_kwh"] += (pt["fronius_min_w"] * dt_hr) / 1000.0
            acc["fronius_est_kwh"] += (pt["fronius_est_w"] * dt_hr) / 1000.0
            if pt["total_solar_est_w"] > acc["peak_combined_w"]:
                acc["peak_combined_w"] = int(pt["total_solar_est_w"])

    all_days: list[dict] = []
    by_date: dict = {}

    for row in solar_days:
        d = epoch_base_date + timedelta(days=int(row["day_idx"]))
        if d > today_date:
            continue

        e_day = float(row["e_day_kwh"]) if row["e_day_kwh"] is not None else None
        est = float(row["est_kwh"]) if row["est_kwh"] is not None else 0.0
        kwh = e_day if (e_day is not None and e_day > 0) else (est if est > 0 else (e_day or 0.0))
        kwh_r = round(kwh, 1)

        peak_kw = (
            round(float(row["peak_ac_w"]) / 1000.0, 2)
            if row["peak_ac_w"] is not None
            else None
        )
        max_vgrid = (
            round(float(row["max_vgrid"]), 1)
            if row["max_vgrid"] is not None
            else None
        )
        max_inv_temp = (
            round(float(row["max_temp_c"]), 1)
            if row["max_temp_c"] is not None
            else None
        )
        gen_hours = round((int(row["active_buckets"] or 0) * 5) / 60.0, 1)

        m_acc = meter_by_date.get(d)
        has_hk = m_acc is not None and m_acc["samples"] > 0
        fr_min_r = round(m_acc["fronius_min_kwh"], 1) if has_hk else None
        fr_est_r = round(m_acc["fronius_est_kwh"], 1) if has_hk else None
        comb_est_r = round(kwh_r + fr_est_r, 1) if has_hk else None
        peak_comb_r = round(m_acc["peak_combined_w"] / 1000.0, 2) if has_hk else None
        m_samples = int(m_acc["samples"]) if has_hk else 0

        entry = {
            "date": d.isoformat(),
            "label": d.strftime("%d %b").lstrip("0"),
            "dow": d.strftime("%a"),
            "is_today": d == today_date,
            "kwh": kwh_r,
            "peak_kw": peak_kw,
            "gen_hours": gen_hours,
            "max_vgrid": max_vgrid,
            "max_temp_c": max_inv_temp,
            "rain_mm": round(rain_by_date[d], 1) if d in rain_by_date else None,
            "peak_rad_wm2": rad_max_by_date.get(d),
            "out_max_c": temp_max_by_date.get(d),
            "has_hk1000": has_hk,
            "meter_samples": m_samples,
            "hk1000_partial_day": has_hk and (d != today_date) and (m_samples < 1200),
            "fronius_min_kwh": fr_min_r,
            "fronius_est_kwh": fr_est_r,
            "combined_est_kwh": comb_est_r,
            "peak_combined_kw": peak_comb_r,
        }
        all_days.append(entry)
        by_date[d] = entry

    if not all_days:
        return {"available": False}

    # Summary KPIs (exact GoodWe)
    yesterday_date = today_date - timedelta(days=1)
    seven_day_cutoff = today_date - timedelta(days=6)

    today_entry = by_date.get(today_date)
    yesterday_entry = by_date.get(yesterday_date)

    last_7d_entries = [by_date[d] for d in sorted(by_date) if seven_day_cutoff <= d <= today_date]
    last_7d_kwh = round(sum(e["kwh"] for e in last_7d_entries), 1)
    completed_7d = [e for e in last_7d_entries if not e["is_today"]]
    avg_7d_pool = completed_7d if completed_7d else last_7d_entries
    avg_7d_kwh = round(sum(e["kwh"] for e in avg_7d_pool) / len(avg_7d_pool), 1) if avg_7d_pool else None

    mtd_entries = [
        by_date[d] for d in sorted(by_date)
        if d.year == today_date.year and d.month == today_date.month
    ]
    mtd_kwh = round(sum(e["kwh"] for e in mtd_entries), 1)
    mtd_completed = [e for e in mtd_entries if not e["is_today"]]
    mtd_avg_pool = mtd_completed if mtd_completed else mtd_entries
    mtd_avg_daily = round(sum(e["kwh"] for e in mtd_avg_pool) / len(mtd_avg_pool), 1) if mtd_avg_pool else None

    ytd_entries = [by_date[d] for d in sorted(by_date) if d.year == today_date.year]
    ytd_kwh = round(sum(e["kwh"] for e in ytd_entries), 1)

    best_entry = max(all_days, key=lambda e: (e["kwh"], e["date"]))

    # Summary KPIs (HK1000-backed combined days only — never mixed with pre-HK1000 rows)
    hk_all = [e for e in all_days if e["has_hk1000"]]
    hk_7d = [e for e in last_7d_entries if e["has_hk1000"]]
    hk_7d_done = [e for e in hk_7d if not e["is_today"]]
    hk_7d_pool = hk_7d_done if hk_7d_done else hk_7d
    hk_mtd = [e for e in mtd_entries if e["has_hk1000"]]
    hk_mtd_done = [e for e in hk_mtd if not e["is_today"]]
    hk_mtd_pool = hk_mtd_done if hk_mtd_done else hk_mtd
    best_hk = max(hk_all, key=lambda e: (e["combined_est_kwh"], e["date"])) if hk_all else None

    combined_summary = {
        "available": bool(hk_all),
        "days_covered": len(hk_all),
        "first_date": hk_all[0]["date"] if hk_all else None,
        "first_date_label": f"{hk_all[0]['label']} {hk_all[0]['date'][:4]}" if hk_all else None,
        "last_7d_days": len(hk_7d),
        "last_7d_goodwe_kwh": round(sum(e["kwh"] for e in hk_7d), 1) if hk_7d else None,
        "last_7d_fronius_min_kwh": round(sum(e["fronius_min_kwh"] for e in hk_7d), 1) if hk_7d else None,
        "last_7d_fronius_est_kwh": round(sum(e["fronius_est_kwh"] for e in hk_7d), 1) if hk_7d else None,
        "last_7d_combined_kwh": round(sum(e["combined_est_kwh"] for e in hk_7d), 1) if hk_7d else None,
        "avg_7d_combined_kwh": (
            round(sum(e["combined_est_kwh"] for e in hk_7d_pool) / len(hk_7d_pool), 1)
            if hk_7d_pool else None
        ),
        "mtd_days": len(hk_mtd),
        "mtd_goodwe_kwh": round(sum(e["kwh"] for e in hk_mtd), 1) if hk_mtd else None,
        "mtd_fronius_min_kwh": round(sum(e["fronius_min_kwh"] for e in hk_mtd), 1) if hk_mtd else None,
        "mtd_fronius_est_kwh": round(sum(e["fronius_est_kwh"] for e in hk_mtd), 1) if hk_mtd else None,
        "mtd_combined_kwh": round(sum(e["combined_est_kwh"] for e in hk_mtd), 1) if hk_mtd else None,
        "mtd_avg_daily_kwh": (
            round(sum(e["combined_est_kwh"] for e in hk_mtd_pool) / len(hk_mtd_pool), 1)
            if hk_mtd_pool else None
        ),
        "all_goodwe_kwh": round(sum(e["kwh"] for e in hk_all), 1) if hk_all else None,
        "all_fronius_min_kwh": round(sum(e["fronius_min_kwh"] for e in hk_all), 1) if hk_all else None,
        "all_fronius_est_kwh": round(sum(e["fronius_est_kwh"] for e in hk_all), 1) if hk_all else None,
        "all_combined_kwh": round(sum(e["combined_est_kwh"] for e in hk_all), 1) if hk_all else None,
        "best_day": (
            {
                "date": best_hk["date"],
                "label": best_hk["label"],
                "kwh": best_hk["combined_est_kwh"],
                "goodwe_kwh": best_hk["kwh"],
                "fronius_est_kwh": best_hk["fronius_est_kwh"],
                "peak_kw": best_hk["peak_combined_kw"],
            }
            if best_hk else None
        ),
    }

    # Monthly rollup (newest first)
    month_groups: dict[tuple[int, int], list[dict]] = {}
    for d, entry in by_date.items():
        month_groups.setdefault((d.year, d.month), []).append(entry)

    monthly_out = []
    for (y, m) in sorted(month_groups.keys(), reverse=True):
        entries = month_groups[(y, m)]
        total_kwh = round(sum(e["kwh"] for e in entries), 1)
        avg_daily = round(total_kwh / len(entries), 1) if entries else 0.0
        best_m = max(entries, key=lambda e: (e["kwh"], e["date"]))
        peaks = [e["peak_kw"] for e in entries if e["peak_kw"] is not None]
        rains = [e["rain_mm"] for e in entries if e["rain_mm"] is not None]
        expected_days = calendar.monthrange(y, m)[1]
        is_current = (y == today_date.year and m == today_date.month)

        hk_m = [e for e in entries if e["has_hk1000"]]
        hk_m_gw = round(sum(e["kwh"] for e in hk_m), 1) if hk_m else None
        hk_m_fmin = round(sum(e["fronius_min_kwh"] for e in hk_m), 1) if hk_m else None
        hk_m_fest = round(sum(e["fronius_est_kwh"] for e in hk_m), 1) if hk_m else None
        hk_m_comb = round(sum(e["combined_est_kwh"] for e in hk_m), 1) if hk_m else None
        hk_m_done = [e for e in hk_m if not e["is_today"]]
        hk_m_avg_pool = hk_m_done if hk_m_done else hk_m
        hk_m_avg = (
            round(sum(e["combined_est_kwh"] for e in hk_m_avg_pool) / len(hk_m_avg_pool), 1)
            if hk_m_avg_pool else None
        )
        hk_m_best = max(hk_m, key=lambda e: (e["combined_est_kwh"], e["date"])) if hk_m else None
        hk_m_peaks = [e["peak_combined_kw"] for e in hk_m if e["peak_combined_kw"] is not None]

        monthly_out.append({
            "month_key": f"{y:04d}-{m:02d}",
            "label": f"{calendar.month_abbr[m]} {y}",
            "is_current": is_current,
            "is_partial": is_current or len(entries) < (expected_days - 3),
            "total_kwh": total_kwh,
            "avg_daily_kwh": avg_daily,
            "best_day_kwh": best_m["kwh"],
            "best_day_label": best_m["label"],
            "peak_kw": round(max(peaks), 2) if peaks else None,
            "days_recorded": len(entries),
            "expected_days": expected_days,
            "rain_mm": round(sum(rains), 1) if rains else None,
            "has_hk1000": bool(hk_m),
            "hk1000_days": len(hk_m),
            "hk1000_partial": 0 < len(hk_m) < len(entries),
            "hk_goodwe_kwh": hk_m_gw,
            "fronius_min_kwh": hk_m_fmin,
            "fronius_est_kwh": hk_m_fest,
            "combined_est_kwh": hk_m_comb,
            "combined_avg_daily_kwh": hk_m_avg,
            "combined_best_day_kwh": hk_m_best["combined_est_kwh"] if hk_m_best else None,
            "combined_best_day_label": hk_m_best["label"] if hk_m_best else None,
            "combined_peak_kw": round(max(hk_m_peaks), 2) if hk_m_peaks else None,
        })

    lifetime_kwh = (
        round(float(lifetime_row["lifetime_kwh"]), 1)
        if lifetime_row.get("lifetime_kwh") is not None
        else None
    )

    payload = {
        "schema_version": 2,
        "available": True,
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "updated_at": now_local.strftime("%I:%M %p").lstrip("0"),
        "estimator": fr_cal,
        "summary": {
            "today_kwh": today_entry["kwh"] if today_entry else 0.0,
            "today_peak_kw": today_entry["peak_kw"] if today_entry else None,
            "yesterday_kwh": yesterday_entry["kwh"] if yesterday_entry else None,
            "last_7d_kwh": last_7d_kwh,
            "last_7d_days": len(last_7d_entries),
            "avg_7d_kwh": avg_7d_kwh,
            "mtd_kwh": mtd_kwh,
            "mtd_days": len(mtd_entries),
            "mtd_label": now_local.strftime("%b %Y"),
            "mtd_avg_daily_kwh": mtd_avg_daily,
            "ytd_kwh": ytd_kwh,
            "ytd_label": now_local.strftime("%Y"),
            "lifetime_kwh": lifetime_kwh,
            "days_recorded": len(all_days),
            "first_date_label": all_days[0]["label"] + " " + all_days[0]["date"][:4],
            "best_day": {
                "date": best_entry["date"],
                "label": best_entry["label"],
                "kwh": best_entry["kwh"],
                "peak_kw": best_entry["peak_kw"],
            },
            "combined": combined_summary,
        },
        "daily": all_days[-30:],
        "monthly": monthly_out,
    }

    try:
        SOLAR_LEDGER_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass

    return payload


# ---------------------------------------------------------------------------
# Manual Secondary Inverter (LCD) Checkpoint Logger (Stage 1: Measure First)
# ---------------------------------------------------------------------------

def _unlink_solar_ledger_cache() -> None:
    try:
        SOLAR_LEDGER_CACHE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _parse_opt_int(raw, label: str, lo: int, hi: int) -> int | None:
    if isinstance(raw, bool):
        raise ValueError(f"{label} must be a whole number")
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError as exc:
        raise ValueError(f"{label} must be a whole number") from exc
    if not math.isfinite(v) or abs(v - round(v)) > 1e-6:
        raise ValueError(f"{label} must be a whole number")
    iv = int(round(v))
    if iv < lo or iv > hi:
        raise ValueError(f"{label} must be between {lo} and {hi}")
    return iv


def _parse_opt_float(raw, label: str, lo: float, hi: float, decimals: int) -> float | None:
    if isinstance(raw, bool):
        raise ValueError(f"{label} must be a number")
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError as exc:
        raise ValueError(f"{label} must be a number") from exc
    if not math.isfinite(v):
        raise ValueError(f"{label} must be a finite number")
    if v < lo or v > hi:
        raise ValueError(f"{label} must be between {lo} and {hi}")
    return round(v, decimals)


def _parse_opt_text(raw, label: str, max_len: int) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    if len(s) > max_len:
        raise ValueError(f"{label} must be {max_len} characters or fewer")
    return s


def _parse_lcd_reading_payload(data: dict, now_local: datetime) -> dict:
    from datetime import date as _date

    kind = str(data.get("reading_kind") or "snapshot").strip().lower()
    if kind not in ("snapshot", "eod"):
        raise ValueError("reading_kind must be 'snapshot' or 'eod'")

    date_str = str(data.get("reading_date") or "").strip() or now_local.date().isoformat()
    try:
        r_date = _date.fromisoformat(date_str)
    except ValueError as exc:
        raise ValueError("reading_date must be YYYY-MM-DD") from exc

    if r_date < _date(2020, 1, 1):
        raise ValueError("reading_date must be on or after 2020-01-01")
    if r_date > now_local.date():
        raise ValueError("reading_date cannot be in the future")

    time_str = str(data.get("reading_time") or "").strip()
    if not time_str:
        time_str = "23:59" if kind == "eod" else now_local.strftime("%H:%M")

    parts = time_str.split(":")
    if len(parts) not in (2, 3):
        raise ValueError("reading_time must be HH:MM or HH:MM:SS")
    try:
        hh = int(parts[0])
        mm = int(parts[1])
        ss = int(parts[2]) if len(parts) == 3 else 0
        r_dt = datetime(r_date.year, r_date.month, r_date.day, hh, mm, ss, tzinfo=TIMEZONE)
    except ValueError as exc:
        raise ValueError("reading_time is not a valid 24-hour time") from exc

    if kind == "snapshot" and r_dt.timestamp() > now_local.timestamp() + 900:
        raise ValueError("Snapshot time cannot be more than 15 minutes in the future")

    p_ac_w = _parse_opt_int(data.get("p_ac_w"), "Live Power (W)", 0, 6500)
    e_day_kwh = _parse_opt_float(data.get("e_day_kwh"), "E-Day (kWh)", 0.0, 100.0, 3)
    e_total_kwh = _parse_opt_float(data.get("e_total_kwh"), "E-Total (kWh)", 0.0, 999999.999, 3)

    if p_ac_w is None and e_day_kwh is None and e_total_kwh is None:
        raise ValueError("Enter at least one of Live Power (W), E-Day (kWh), or E-Total (kWh).")

    return {
        "reading_ts": int(r_dt.timestamp()),
        "reading_date": r_date.isoformat(),
        "reading_kind": kind,
        "p_ac_w": p_ac_w,
        "e_day_kwh": e_day_kwh,
        "e_total_kwh": e_total_kwh,
        "p_max_w": _parse_opt_int(data.get("p_max_w"), "P-Peak (W)", 0, 6500),
        "v_grid_v": _parse_opt_float(data.get("v_grid_v"), "Grid Voltage (V)", 150.0, 300.0, 1),
        "v_dc1_v": _parse_opt_float(data.get("v_dc1_v"), "MPPT1 Voltage (V)", 0.0, 700.0, 1),
        "i_dc1_a": _parse_opt_float(data.get("i_dc1_a"), "MPPT1 Current (A)", 0.0, 30.0, 2),
        "v_dc2_v": _parse_opt_float(data.get("v_dc2_v"), "MPPT2 Voltage (V)", 0.0, 700.0, 1),
        "i_dc2_a": _parse_opt_float(data.get("i_dc2_a"), "MPPT2 Current (A)", 0.0, 30.0, 2),
        "op_hours": _parse_opt_float(data.get("op_hours"), "Operating Hours", 0.0, 999999.9, 1),
        "inverter_temp_c": _parse_opt_float(data.get("inverter_temp_c"), "Inverter Temp (°C)", -20.0, 120.0, 1),
        "error_code": _parse_opt_text(data.get("error_code"), "Error Code", 32),
        "notes": _parse_opt_text(data.get("notes"), "Notes", 255),
    }


def _fnum(val, decimals: int | None = None):
    if val is None:
        return None
    f = float(val)
    return round(f, decimals) if decimals is not None else f


def _serialize_lcd_row(row: dict) -> dict:
    r_ts = int(row["reading_ts"])
    r_dt = datetime.fromtimestamp(r_ts, TIMEZONE)
    r_date = row["reading_date"]
    r_date_iso = r_date.isoformat() if hasattr(r_date, "isoformat") else str(r_date)
    created = row.get("created_at")
    return {
        "id": int(row["id"]),
        "reading_ts": r_ts,
        "reading_date": r_date_iso,
        "reading_time": r_dt.strftime("%H:%M"),
        "reading_label": r_dt.strftime("%d %b %Y %H:%M"),
        "reading_kind": str(row["reading_kind"]),
        "p_ac_w": int(row["p_ac_w"]) if row["p_ac_w"] is not None else None,
        "e_day_kwh": _fnum(row["e_day_kwh"], 3),
        "e_total_kwh": _fnum(row["e_total_kwh"], 3),
        "p_max_w": int(row["p_max_w"]) if row["p_max_w"] is not None else None,
        "v_grid_v": _fnum(row["v_grid_v"], 1),
        "v_dc1_v": _fnum(row["v_dc1_v"], 1),
        "i_dc1_a": _fnum(row["i_dc1_a"], 2),
        "v_dc2_v": _fnum(row["v_dc2_v"], 1),
        "i_dc2_a": _fnum(row["i_dc2_a"], 2),
        "op_hours": _fnum(row["op_hours"], 1),
        "inverter_temp_c": _fnum(row["inverter_temp_c"], 1),
        "error_code": row.get("error_code"),
        "notes": row.get("notes"),
        "entered_by": str(row.get("entered_by") or ""),
        "created_at": created.isoformat() if hasattr(created, "isoformat") else (str(created) if created else None),
    }


def _build_fronius_readings_payload(can_edit: bool, limit: int = 50) -> dict:
    from bisect import bisect_left, bisect_right
    from datetime import timedelta as _td
    from energy_metrics import _agl_config, _calibrate_estimator, _estimate_point

    limit = max(1, min(200, int(limit)))
    now_local = datetime.now(TIMEZONE)
    now_ts = int(now_local.timestamp())
    today_start_dt = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    today_iso = today_start_dt.date().isoformat()
    cal_since_ts = int((today_start_dt - _td(days=35)).timestamp())
    cfg = _agl_config()

    conn = get_db()
    try:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) AS n FROM fronius_manual_readings")
                total_count = int((cur.fetchone() or {}).get("n") or 0)
                cur.execute(
                    """
                    SELECT id, reading_ts, reading_date, reading_kind,
                           p_ac_w, e_day_kwh, e_total_kwh,
                           p_max_w, v_grid_v, v_dc1_v, i_dc1_a, v_dc2_v, i_dc2_a,
                           op_hours, inverter_temp_c, error_code, notes,
                           entered_by, created_at
                    FROM fronius_manual_readings
                    ORDER BY reading_ts DESC, id DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                raw_rows = cur.fetchall() or []

                prior_tot_row = None
                if raw_rows:
                    oldest_ts = int(raw_rows[-1]["reading_ts"])
                    oldest_id = int(raw_rows[-1]["id"])
                    cur.execute(
                        """
                        SELECT id, reading_ts, reading_date, e_total_kwh
                        FROM fronius_manual_readings
                        WHERE e_total_kwh IS NOT NULL
                          AND (reading_ts < %s OR (reading_ts = %s AND id < %s))
                        ORDER BY reading_ts DESC, id DESC
                        LIMIT 1
                        """,
                        (oldest_ts, oldest_ts, oldest_id),
                    )
                    prior_tot_row = cur.fetchone()
        except pymysql.err.ProgrammingError as exc:
            if exc.args and exc.args[0] == 1146:
                return {
                    "ok": False,
                    "table_missing": True,
                    "can_edit": can_edit,
                    "total_count": 0,
                    "stage2_target": 8,
                    "calibration": None,
                    "summary": {},
                    "readings": [],
                    "message": "Table fronius_manual_readings does not exist yet.",
                }
            raise

        items = [_serialize_lcd_row(r) for r in raw_rows]

        # Determine meter_archive time bounds for calibration + comparison windows
        span_min_ts = cal_since_ts
        span_max_ts = now_ts + 300
        if items:
            day_starts = []
            for it in items:
                d_dt = datetime.fromisoformat(it["reading_date"]).replace(tzinfo=TIMEZONE)
                day_starts.append(int(d_dt.timestamp()))
            if prior_tot_row is not None:
                day_starts.append(int(prior_tot_row["reading_ts"]))
            earliest_needed = min(day_starts) - 300
            span_min_ts = min(cal_since_ts, earliest_needed)
            est_window_min = earliest_needed
            est_window_max = max(
                int((datetime.fromisoformat(it["reading_date"]).replace(tzinfo=TIMEZONE) + _td(days=1)).timestamp())
                for it in items
            ) + 300
        else:
            est_window_min = now_ts
            est_window_max = now_ts

        with conn.cursor(pymysql.cursors.Cursor) as tcur:
            tcur.execute(
                """
                SELECT dateTime, gen_w, grid_export_w
                FROM meter_archive
                WHERE dateTime >= %s AND dateTime <= %s
                ORDER BY dateTime ASC
                """,
                (span_min_ts, max(span_max_ts, est_window_max)),
            )
            all_meter = tcur.fetchall() or []
    finally:
        conn.close()

    cal_rows = [r for r in all_meter if r[0] >= cal_since_ts]
    cal = _calibrate_estimator(cal_rows, cfg) if cal_rows else {
        "fronius_max_ac_w": int(round(cfg["fronius_max_ac_w"])),
        "roof_tilt_deg": round(cfg["fronius_roof_tilt_deg"], 1),
        "baseload_w": int(round(cfg["house_baseload_w"])),
        "baseload_source": "default (.env)",
        "scale_factor": round(cfg["fronius_scale_factor"], 3),
        "calibration_source": "default (.env)",
    }

    # Precompute point estimates & prefix sums only over the span touched by readings
    m_ts: list[int] = []
    m_gw: list[int] = []
    m_exp: list[int] = []
    m_est: list[int] = []
    m_min: list[int] = []
    m_clamped: list[bool] = []
    pref_est = [0.0]
    pref_min = [0.0]
    pref_gw = [0.0]
    pref_sec = [0]

    if items and all_meter:
        prev_ts: int | None = None
        for ts_raw, gw_raw, exp_raw in all_meter:
            ts_i = int(ts_raw)
            if ts_i < est_window_min or ts_i > est_window_max:
                prev_ts = ts_i
                continue
            gw_i = int(gw_raw or 0)
            exp_i = int(exp_raw or 0)
            pt = _estimate_point(ts_i, gw_i, exp_i, cal, cfg)
            dt_s = (ts_i - prev_ts) if (prev_ts is not None and 0 < (ts_i - prev_ts) <= 600) else 60
            prev_ts = ts_i

            model_w = gw_i * pt["geo_ratio"] * cal["scale_factor"] * pt.get("shade_mult", 1.0)
            base_floor_w = max(0, exp_i - gw_i + cal["baseload_w"]) if exp_i > 0 else 0
            floor_w = max(pt["fronius_min_w"], base_floor_w)
            is_clamped = (gw_i >= 25 or pt["fronius_min_w"] > 0) and (floor_w > model_w + 1.0)

            m_ts.append(ts_i)
            m_gw.append(gw_i)
            m_exp.append(exp_i)
            m_est.append(int(pt["fronius_est_w"]))
            m_min.append(int(pt["fronius_min_w"]))
            m_clamped.append(is_clamped)
            pref_est.append(pref_est[-1] + (pt["fronius_est_w"] * dt_s) / 3_600_000.0)
            pref_min.append(pref_min[-1] + (pt["fronius_min_w"] * dt_s) / 3_600_000.0)
            pref_gw.append(pref_gw[-1] + (gw_i * dt_s) / 3_600_000.0)
            pref_sec.append(pref_sec[-1] + dt_s)

    def _integrate(start_ts: int, end_ts: int, inc_start: bool = True, inc_end: bool = True):
        if not m_ts or end_ts < start_ts:
            return 0, 0.0, 0.0, 0.0, 0
        lo = bisect_left(m_ts, start_ts) if inc_start else bisect_right(m_ts, start_ts)
        hi = bisect_right(m_ts, end_ts) if inc_end else bisect_left(m_ts, end_ts)
        if hi <= lo:
            return 0, 0.0, 0.0, 0.0, 0
        return (
            hi - lo,
            pref_est[hi] - pref_est[lo],
            pref_min[hi] - pref_min[lo],
            pref_gw[hi] - pref_gw[lo],
            pref_sec[hi] - pref_sec[lo],
        )

    def _nearest_idx(target_ts: int, max_gap_sec: int = 180) -> tuple[int | None, int | None]:
        if not m_ts:
            return None, None
        pos = bisect_left(m_ts, target_ts)
        best_i = None
        best_gap = None
        for cand in (pos - 1, pos):
            if 0 <= cand < len(m_ts):
                gap = abs(m_ts[cand] - target_ts)
                if best_gap is None or gap < best_gap:
                    best_gap = gap
                    best_i = cand
        if best_gap is not None and best_gap <= max_gap_sec:
            return best_i, best_gap
        return None, best_gap

    # Walk chronologically for consecutive ΔE-Total spans
    chrono = list(reversed(items))
    prev_tot = None
    if prior_tot_row is not None:
        prev_tot = {
            "id": int(prior_tot_row["id"]),
            "reading_ts": int(prior_tot_row["reading_ts"]),
            "reading_date": (
                prior_tot_row["reading_date"].isoformat()
                if hasattr(prior_tot_row["reading_date"], "isoformat")
                else str(prior_tot_row["reading_date"])
            ),
            "e_total_kwh": float(prior_tot_row["e_total_kwh"]),
        }

    pac_deltas_w: list[int] = []
    pac_pcts: list[float] = []
    eday_deltas_kwh: list[float] = []
    eday_pcts: list[float] = []
    dtot_span_count = 0
    dtot_sum_actual = 0.0
    dtot_sum_est = 0.0

    for it in chrono:
        cmp_obj: dict = {}

        # 1) Live P_AC comparison + exact house load
        if it["p_ac_w"] is not None:
            idx, gap_s = _nearest_idx(it["reading_ts"], max_gap_sec=180)
            if idx is not None:
                gw_w = m_gw[idx]
                exp_w = m_exp[idx]
                est_w = m_est[idx]
                min_w = m_min[idx]
                delta_w = est_w - it["p_ac_w"]
                delta_pct = round((delta_w / it["p_ac_w"]) * 100.0, 1) if it["p_ac_w"] >= 50 else None
                exact_load_w = max(0, gw_w + it["p_ac_w"] - exp_w)
                est_load_w = max(0, gw_w + est_w - exp_w)
                cmp_obj["p_ac"] = {
                    "matched": True,
                    "meter_ts": m_ts[idx],
                    "gap_sec": gap_s,
                    "gw_w": gw_w,
                    "export_w": exp_w,
                    "est_w": est_w,
                    "floor_w": min_w,
                    "clamped": m_clamped[idx],
                    "below_floor": it["p_ac_w"] < min_w,
                    "delta_w": delta_w,
                    "delta_pct": delta_pct,
                    "house_load_exact_w": exact_load_w,
                    "house_load_est_w": est_load_w,
                }
                pac_deltas_w.append(delta_w)
                if delta_pct is not None:
                    pac_pcts.append(delta_pct)
            else:
                cmp_obj["p_ac"] = {"matched": False, "gap_sec": gap_s}

        # 2) E-Day comparison (cumulative for snapshot, full day for eod)
        if it["e_day_kwh"] is not None:
            day_start_dt = datetime.fromisoformat(it["reading_date"]).replace(tzinfo=TIMEZONE)
            day_start_ts = int(day_start_dt.timestamp())
            if it["reading_kind"] == "eod":
                win_end_ts = day_start_ts + 86400
                cnt, est_k, min_k, gw_k, _cov_s = _integrate(day_start_ts, win_end_ts, inc_start=True, inc_end=False)
                if it["reading_date"] < today_iso:
                    cov = "none" if cnt == 0 else ("full" if cnt >= 1200 else "partial")
                    in_prog = False
                else:
                    elapsed_min = max(1, (now_ts - day_start_ts) // 60)
                    cov = "none" if cnt == 0 else ("full" if cnt >= max(30, int(elapsed_min * 0.85)) else "partial")
                    in_prog = now_local.hour < 18
                mode_lbl = "full day"
            else:
                win_end_ts = it["reading_ts"]
                cnt, est_k, min_k, gw_k, _cov_s = _integrate(day_start_ts, win_end_ts, inc_start=True, inc_end=True)
                elapsed_min = max(1, (win_end_ts - day_start_ts) // 60)
                cov = "none" if cnt == 0 else ("full" if cnt >= max(1, int(elapsed_min * 0.85)) else "partial")
                in_prog = False
                mode_lbl = f"to {it['reading_time']}"

            if cnt > 0:
                est_r = round(est_k, 2)
                delta_k = round(est_k - it["e_day_kwh"], 2)
                delta_pct = round((delta_k / it["e_day_kwh"]) * 100.0, 1) if it["e_day_kwh"] >= 0.5 else None
                cmp_obj["e_day"] = {
                    "coverage": cov,
                    "in_progress": in_prog,
                    "window_label": mode_lbl,
                    "samples": cnt,
                    "est_kwh": est_r,
                    "floor_kwh": round(min_k, 2),
                    "gw_kwh": round(gw_k, 2),
                    "delta_kwh": delta_k,
                    "delta_pct": delta_pct,
                }
                if cov == "full" and not in_prog:
                    eday_deltas_kwh.append(delta_k)
                    if delta_pct is not None:
                        eday_pcts.append(delta_pct)
            else:
                cmp_obj["e_day"] = {"coverage": "none", "window_label": mode_lbl, "samples": 0}

        # 3) Consecutive ΔE-Total span comparison
        if it["e_total_kwh"] is not None:
            if prev_tot is not None and it["reading_ts"] > prev_tot["reading_ts"]:
                span_sec = it["reading_ts"] - prev_tot["reading_ts"]
                actual_delta = round(it["e_total_kwh"] - prev_tot["e_total_kwh"], 3)
                if actual_delta < 0:
                    cmp_obj["e_total_span"] = {
                        "valid": False,
                        "reason": "decreased",
                        "prev_date": prev_tot["reading_date"],
                        "actual_kwh": actual_delta,
                        "span_hours": round(span_sec / 3600.0, 1),
                    }
                else:
                    cnt, est_k, min_k, gw_k, cov_s = _integrate(
                        prev_tot["reading_ts"], it["reading_ts"], inc_start=False, inc_end=True
                    )
                    cov_pct = min(100.0, round((cov_s / max(1, span_sec)) * 100.0, 1)) if cnt > 0 else 0.0
                    est_r = round(est_k, 2) if cnt > 0 else None
                    delta_k = round(est_k - actual_delta, 2) if cnt > 0 else None
                    delta_pct = (
                        round((delta_k / actual_delta) * 100.0, 1)
                        if (delta_k is not None and actual_delta >= 0.5)
                        else None
                    )
                    cmp_obj["e_total_span"] = {
                        "valid": True,
                        "prev_id": prev_tot["id"],
                        "prev_date": prev_tot["reading_date"],
                        "span_hours": round(span_sec / 3600.0, 1),
                        "actual_kwh": actual_delta,
                        "est_kwh": est_r,
                        "floor_kwh": round(min_k, 2) if cnt > 0 else None,
                        "gw_kwh": round(gw_k, 2) if cnt > 0 else None,
                        "delta_kwh": delta_k,
                        "delta_pct": delta_pct,
                        "coverage_pct": cov_pct,
                    }
                    if cnt > 0 and cov_pct >= 90.0:
                        dtot_span_count += 1
                        dtot_sum_actual += actual_delta
                        dtot_sum_est += est_k
            prev_tot = {
                "id": it["id"],
                "reading_ts": it["reading_ts"],
                "reading_date": it["reading_date"],
                "e_total_kwh": it["e_total_kwh"],
            }

        it["compare"] = cmp_obj

    dtot_total_delta = round(dtot_sum_est - dtot_sum_actual, 2) if dtot_span_count > 0 else None
    dtot_total_pct = (
        round((dtot_total_delta / dtot_sum_actual) * 100.0, 1)
        if (dtot_total_delta is not None and dtot_sum_actual >= 0.5)
        else None
    )

    summary = {
        "total_readings": total_count,
        "p_ac_count": len(pac_deltas_w),
        "p_ac_mean_delta_w": int(round(sum(pac_deltas_w) / len(pac_deltas_w))) if pac_deltas_w else None,
        "p_ac_mean_abs_w": int(round(sum(abs(x) for x in pac_deltas_w) / len(pac_deltas_w))) if pac_deltas_w else None,
        "p_ac_mean_bias_pct": round(sum(pac_pcts) / len(pac_pcts), 1) if pac_pcts else None,
        "e_day_count": len(eday_deltas_kwh),
        "e_day_mean_delta_kwh": round(sum(eday_deltas_kwh) / len(eday_deltas_kwh), 2) if eday_deltas_kwh else None,
        "e_day_mean_bias_pct": round(sum(eday_pcts) / len(eday_pcts), 1) if eday_pcts else None,
        "dtot_span_count": dtot_span_count,
        "dtot_total_actual_kwh": round(dtot_sum_actual, 2) if dtot_span_count > 0 else None,
        "dtot_total_est_kwh": round(dtot_sum_est, 2) if dtot_span_count > 0 else None,
        "dtot_total_delta_kwh": dtot_total_delta,
        "dtot_total_bias_pct": dtot_total_pct,
    }

    return {
        "ok": True,
        "can_edit": can_edit,
        "total_count": total_count,
        "stage2_target": 8,
        "calibration": {
            "scale_factor": cal["scale_factor"],
            "baseload_w": cal["baseload_w"],
            "calibration_source": cal["calibration_source"],
            "shade_source": cal.get("shade_source", "none"),
            "shade_bins_populated": cal.get("shade_bins_populated", 0),
        },
        "summary": summary,
        "readings": items,
    }


@app.get("/api/home/solar/fronius-readings", include_in_schema=False)
def get_home_solar_fronius_readings(
    response: Response,
    limit: int = 50,
    user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    can_edit = bool(home_auth.is_admin_user(user))
    try:
        return _build_fronius_readings_payload(can_edit=can_edit, limit=limit)
    except pymysql.MySQLError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database error loading LCD checkpoints ({exc.args[0] if exc.args else 'db'})",
        ) from exc


@app.post("/api/home/solar/fronius-readings", include_in_schema=False)
async def post_home_solar_fronius_reading(
    request: Request,
    admin_user: str = Depends(require_home_admin),
):
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        )

    now_local = datetime.now(TIMEZONE)
    try:
        parsed = _parse_lcd_reading_payload(payload, now_local)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO fronius_manual_readings (
                    reading_ts, reading_date, reading_kind,
                    p_ac_w, e_day_kwh, e_total_kwh,
                    p_max_w, v_grid_v, v_dc1_v, i_dc1_a, v_dc2_v, i_dc2_a,
                    op_hours, inverter_temp_c, error_code, notes, entered_by
                ) VALUES (
                    %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s
                )
                """,
                (
                    parsed["reading_ts"],
                    parsed["reading_date"],
                    parsed["reading_kind"],
                    parsed["p_ac_w"],
                    parsed["e_day_kwh"],
                    parsed["e_total_kwh"],
                    parsed["p_max_w"],
                    parsed["v_grid_v"],
                    parsed["v_dc1_v"],
                    parsed["i_dc1_a"],
                    parsed["v_dc2_v"],
                    parsed["i_dc2_a"],
                    parsed["op_hours"],
                    parsed["inverter_temp_c"],
                    parsed["error_code"],
                    parsed["notes"],
                    admin_user,
                ),
            )
            new_id = int(cur.lastrowid)
        conn.commit()
    except pymysql.MySQLError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database error saving LCD checkpoint ({exc.args[0] if exc.args else 'db'})",
        ) from exc
    finally:
        conn.close()

    _unlink_solar_ledger_cache()
    return JSONResponse(
        content={"ok": True, "id": new_id},
        status_code=status.HTTP_201_CREATED,
        headers={"Cache-Control": "no-store, private"},
    )


@app.delete("/api/home/solar/fronius-readings/{reading_id}", include_in_schema=False)
def delete_home_solar_fronius_reading(
    reading_id: int,
    _admin: str = Depends(require_home_admin),
):
    if reading_id <= 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid reading_id",
        )

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM fronius_manual_readings WHERE id = %s", (reading_id,))
            deleted = cur.rowcount
        conn.commit()
    except pymysql.MySQLError as exc:
        conn.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database error deleting LCD checkpoint ({exc.args[0] if exc.args else 'db'})",
        ) from exc
    finally:
        conn.close()

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Checkpoint #{reading_id} not found",
        )

    _unlink_solar_ledger_cache()
    return JSONResponse(
        content={"ok": True, "deleted_id": reading_id},
        status_code=status.HTTP_200_OK,
        headers={"Cache-Control": "no-store, private"},
    )


async def _fetch_openmeteo_solar_48h(today_iso: str) -> dict:
    now_epoch = time.time()
    stale = None

    if SOLAR_FORECAST_CACHE_FILE.is_file():
        try:
            cached = json.loads(SOLAR_FORECAST_CACHE_FILE.read_text(encoding="utf-8"))
            stale = cached
            if (
                cached.get("date_iso") == today_iso
                and now_epoch - cached.get("fetched_epoch", 0) < SOLAR_FORECAST_CACHE_TTL
            ):
                return cached
        except (OSError, ValueError):
            pass

    params = {
        "latitude": STATION_LAT,
        "longitude": STATION_LON,
        "timezone": "Australia/Brisbane",
        "forecast_days": 3,
        "hourly": ",".join([
            "shortwave_radiation",
            "cloud_cover",
            "temperature_2m",
            "precipitation_probability",
            "weather_code",
            "is_day",
        ]),
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.get("https://api.open-meteo.com/v1/forecast", params=params)
            resp.raise_for_status()
            raw = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        if stale:
            return stale
        raise HTTPException(status_code=503, detail=f"Solar forecast upstream error: {exc}")

    payload = {
        "date_iso": today_iso,
        "fetched_epoch": now_epoch,
        "hourly": raw.get("hourly", {}),
    }
    try:
        SOLAR_FORECAST_CACHE_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass
    return payload


def _calibrate_solar_model(
    solar_rows: list[dict],
    wx_rows: list[dict],
) -> dict:
    """Derive inverter AC ceiling and non-clipped kW-per-W/m² slope from local history."""
    rad_by_bucket: dict[int, int] = {}
    for r in wx_rows:
        rad = _calc_solar_wm2(r.get("radiation"), r.get("luminosity"))
        if rad is not None:
            b = (int(r["dateTime"]) // 300) * 300
            rad_by_bucket[b] = rad

    observed_peaks = [
        float(r["ac_w"]) / 1000.0
        for r in solar_rows
        if r.get("ac_w") is not None and float(r["ac_w"]) > 0
    ]
    observed_max_kw = max(observed_peaks) if observed_peaks else 0.0

    if SOLAR_INVERTER_MAX_KW > 0:
        cap_kw = SOLAR_INVERTER_MAX_KW
    elif observed_max_kw >= 0.5:
        cap_kw = round(observed_max_kw, 2)
    else:
        cap_kw = 5.0

    # Measure slope on moderate-to-strong daylight buckets below the clipping ceiling
    ratios: list[float] = []
    for r in solar_rows:
        ac_w = r.get("ac_w")
        if ac_w is None or float(ac_w) < 300.0:
            continue
        b = (int(r["dateTime"]) // 300) * 300
        rad = rad_by_bucket.get(b)
        if rad is None or rad < 150 or rad > 1300:
            continue
        ac_kw = float(ac_w) / 1000.0
        if ac_kw >= cap_kw * 0.95:
            continue
        ratio = ac_kw / float(rad)
        if 0.001 <= ratio <= (cap_kw / 300.0):
            ratios.append(ratio)

    if len(ratios) >= 12:
        slope = _simple_median(ratios)
        mode = "calibrated"
    elif ratios:
        slope = _simple_median(ratios)
        mode = "learning"
    else:
        slope = cap_kw / 850.0
        mode = "estimated"

    return {
        "cap_kw": round(cap_kw, 2),
        "slope_kw_per_wm2": round(slope, 5),
        "yield_per_100wm2": round(slope * 100.0, 2),
        "samples": len(ratios),
        "mode": mode,
    }


def _find_best_window(
    hours: list[dict],
    cap_kw: float,
    min_hour: int = 0,
    now_hour: int | None = None,
) -> dict | None:
    """Identify the best contiguous high-yield window for running heavy loads."""
    candidates = [h for h in hours if h["hour"] >= min_hour and h["pred_kw"] > 0.2]
    if not candidates:
        return None

    threshold = max(1.5, cap_kw * 0.55)
    runs: list[list[dict]] = []
    cur_run: list[dict] = []

    for h in candidates:
        if h["pred_kw"] >= threshold:
            if cur_run and h["hour"] == cur_run[-1]["hour"] + 1:
                cur_run.append(h)
            else:
                if cur_run:
                    runs.append(cur_run)
                cur_run = [h]
        else:
            if cur_run:
                runs.append(cur_run)
                cur_run = []
    if cur_run:
        runs.append(cur_run)

    if runs:
        best = max(runs, key=lambda grp: sum(x["pred_kw"] for x in grp))
        tier = "prime"
    else:
        # Overcast fallback: pick the strongest 3-hour sliding window
        win_len = min(3, len(candidates))
        best = max(
            (candidates[i:i + win_len] for i in range(len(candidates) - win_len + 1)),
            key=lambda grp: sum(x["pred_kw"] for x in grp),
        )
        tier = "moderate" if (sum(x["pred_kw"] for x in best) / len(best)) >= 1.2 else "low"

    start_h = best[0]["hour"]
    end_h = min(23, best[-1]["hour"] + 1)

    def _fmt_hr(hr: int) -> str:
        if hr == 0:
            return "12 AM"
        if hr < 12:
            return f"{hr} AM"
        if hr == 12:
            return "12 PM"
        return f"{hr - 12} PM"

    avg_kw = sum(x["pred_kw"] for x in best) / len(best)
    peak_kw = max(x["pred_kw"] for x in best)
    win_kwh = sum(x["pred_kw"] for x in best)
    active_now = now_hour is not None and (start_h <= now_hour < end_h)

    return {
        "start_hour": start_h,
        "end_hour": end_h,
        "range_label": f"{_fmt_hr(start_h)} – {_fmt_hr(end_h)}",
        "hours": len(best),
        "avg_kw": round(avg_kw, 2),
        "peak_kw": round(peak_kw, 2),
        "window_kwh": round(win_kwh, 1),
        "tier": tier,
        "active_now": active_now,
    }


def _rate_solar_day(expected_kwh: float, cap_kw: float) -> dict:
    """Express daily yield as Equivalent Full-Sun Hours (kWh / inverter cap)."""
    full_sun_hrs = expected_kwh / max(1.0, cap_kw)
    if full_sun_hrs >= 5.2:
        return {"code": "ok", "label": "High Yield"}
    if full_sun_hrs >= 3.5:
        return {"code": "dc", "label": "Good Yield"}
    if full_sun_hrs >= 2.0:
        return {"code": "warn", "label": "Mixed Cloud"}
    return {"code": "crit", "label": "Low Yield"}


@app.get("/api/home/solar/forecast", include_in_schema=False)
async def get_home_solar_forecast(
    response: Response,
    _user: str = Depends(require_home_auth),
):
    response.headers["Cache-Control"] = "no-store, private"
    now_local = datetime.now(TIMEZONE)
    today_date = now_local.date()
    tomorrow_date = today_date + timedelta(days=1)
    today_iso = today_date.isoformat()
    tomorrow_iso = tomorrow_date.isoformat()

    midnight_epoch = int(
        now_local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    )
    calib_since_epoch = int((now_local - timedelta(days=30)).timestamp())
    tz_offset_sec = int(now_local.utcoffset().total_seconds())

    def _load_db_history():
        conn = get_db()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT dateTime, ac_w, e_day_kwh
                    FROM solar_archive
                    WHERE dateTime >= %s
                    ORDER BY dateTime ASC
                    """,
                    (calib_since_epoch,),
                )
                solar_rows = cur.fetchall() or []

                cur.execute(
                    """
                    SELECT dateTime, radiation, luminosity
                    FROM archive
                    WHERE dateTime >= %s
                    ORDER BY dateTime ASC
                    """,
                    (calib_since_epoch,),
                )
                wx_rows = cur.fetchall() or []

                today_row = _safe_one(
                    cur,
                    """
                    SELECT MAX(CASE WHEN MOD(dateTime + %s, 86400) >= 16200 THEN e_day_kwh END) AS e_day_kwh,
                           SUM(CASE WHEN ac_w > 0 THEN ac_w ELSE 0 END) / 12000.0 AS est_kwh,
                           MAX(ac_w) AS peak_ac_w
                    FROM solar_archive
                    WHERE dateTime >= %s
                    """,
                    (tz_offset_sec, midnight_epoch),
                ) or {}

                try:
                    cur.execute(
                        """
                        SELECT dateTime, gen_w, grid_export_w
                        FROM meter_archive
                        WHERE dateTime >= %s
                          AND gen_w IS NOT NULL
                          AND grid_export_w IS NOT NULL
                        ORDER BY dateTime ASC
                        """,
                        (calib_since_epoch,),
                    )
                    meter_rows = cur.fetchall() or []
                except pymysql.MySQLError:
                    meter_rows = []
            return solar_rows, wx_rows, today_row, meter_rows
        finally:
            conn.close()

    try:
        om_data, db_res = await asyncio.gather(
            _fetch_openmeteo_solar_48h(today_iso),
            asyncio.to_thread(_load_db_history),
        )
    except pymysql.MySQLError as exc:
        raise HTTPException(status_code=503, detail=f"Database error: {exc}")

    solar_rows, wx_rows, today_row, meter_rows = db_res
    calib = _calibrate_solar_model(solar_rows, wx_rows)
    cap_kw = calib["cap_kw"]
    slope = calib["slope_kw_per_wm2"]

    from energy_metrics import (
        _agl_config,
        _calibrate_estimator,
        _estimate_point,
        _fronius_geo_ratio,
    )

    em_cfg = _agl_config()
    meter_tuples = [
        (int(r["dateTime"]), int(r["gen_w"]), int(r["grid_export_w"]))
        for r in meter_rows
    ]
    fr_cal = _calibrate_estimator(meter_tuples, em_cfg)
    fronius_cap_kw = round(float(em_cfg["fronius_max_ac_w"]) / 1000.0, 2)
    combined_cap_kw = round(float(cap_kw) + fronius_cap_kw, 2)
    baseload_kw = round(float(fr_cal["baseload_w"]) / 1000.0, 2)
    fr_scale = float(fr_cal["scale_factor"])

    # Group today's actual GoodWe output by local hour (0..23) for chart overlay
    today_actual_buckets: dict[int, list[float]] = {}
    for r in solar_rows:
        ts = int(r["dateTime"])
        if ts < midnight_epoch or r.get("ac_w") is None:
            continue
        hr = datetime.fromtimestamp(ts, tz=TIMEZONE).hour
        today_actual_buckets.setdefault(hr, []).append(float(r["ac_w"]) / 1000.0)

    actual_by_hour = {
        hr: round(sum(vals) / len(vals), 2)
        for hr, vals in today_actual_buckets.items()
    }

    # Integrate today's estimated Fronius & combined output from HK1000 meter_archive
    actual_fronius_today_kwh = 0.0
    prev_today_ts: int | None = None
    fronius_actual_buckets: dict[int, list[float]] = {}
    combined_actual_buckets: dict[int, list[float]] = {}
    for ts, gen_w, grid_w in meter_tuples:
        if ts < midnight_epoch:
            continue
        pt = _estimate_point(ts, gen_w, grid_w, fr_cal, em_cfg)
        dt_hr = (
            min(ts - prev_today_ts, 300) / 3600.0
            if (prev_today_ts is not None and ts > prev_today_ts)
            else (60.0 / 3600.0)
        )
        prev_today_ts = ts
        actual_fronius_today_kwh += (pt["fronius_est_w"] * dt_hr) / 1000.0
        hr = datetime.fromtimestamp(ts, tz=TIMEZONE).hour
        fronius_actual_buckets.setdefault(hr, []).append(pt["fronius_est_w"] / 1000.0)
        combined_actual_buckets.setdefault(hr, []).append(pt["total_solar_est_w"] / 1000.0)

    fronius_actual_by_hour = {
        hr: round(sum(vals) / len(vals), 2)
        for hr, vals in fronius_actual_buckets.items()
    }
    combined_actual_by_hour = {
        hr: round(sum(vals) / len(vals), 2)
        for hr, vals in combined_actual_buckets.items()
    }

    e_day = float(today_row["e_day_kwh"]) if today_row.get("e_day_kwh") is not None else None
    est_day = float(today_row["est_kwh"]) if today_row.get("est_kwh") is not None else 0.0
    actual_today_kwh = round(
        e_day if (e_day is not None and e_day > 0) else (est_day if est_day > 0 else 0.0),
        1,
    )
    actual_fronius_today_kwh = round(actual_fronius_today_kwh, 1)
    actual_combined_today_kwh = round(actual_today_kwh + actual_fronius_today_kwh, 1)

    hourly = om_data.get("hourly") or {}
    times = hourly.get("time") or []
    sw_rad = hourly.get("shortwave_radiation") or []
    clouds = hourly.get("cloud_cover") or []
    temps = hourly.get("temperature_2m") or []
    rain_probs = hourly.get("precipitation_probability") or []
    wmo_codes = hourly.get("weather_code") or []

    def _build_day_hours(target_iso: str, include_actual: bool) -> list[dict]:
        items: list[dict] = []
        n = len(times)
        y_i, m_i, d_i = int(target_iso[0:4]), int(target_iso[5:7]), int(target_iso[8:10])
        for i, ts_str in enumerate(times):
            if not ts_str.startswith(target_iso):
                continue
            try:
                hr = int(ts_str[11:13])
            except (ValueError, IndexError):
                continue

            # Open-Meteo shortwave_radiation at index i+1 is the mean irradiance over [hr, hr+1]
            rad_val = _safe_idx(sw_rad, i + 1) if (i + 1) < n else _safe_idx(sw_rad, i)
            rad_wm2 = max(0.0, float(rad_val)) if rad_val is not None else 0.0

            temp_val = _safe_idx(temps, i)
            temp_c = float(temp_val) if temp_val is not None else 25.0
            # Mild thermal derating above 25°C ambient (~0.35%/°C)
            temp_factor = max(0.84, 1.0 - max(0.0, temp_c - 25.0) * 0.0035)

            unclipped_gw_kw = (rad_wm2 * slope * temp_factor) if rad_wm2 >= 15.0 else 0.0
            pred_kw = min(cap_kw, unclipped_gw_kw)

            # Scale unclipped GoodWe model by solar geometry ratio and cap each inverter independently
            mid_ts = int(datetime(y_i, m_i, d_i, hr, 30, tzinfo=TIMEZONE).timestamp())
            geo_r = _fronius_geo_ratio(
                mid_ts,
                em_cfg["fronius_roof_tilt_deg"],
                em_cfg["fronius_east_share"],
                em_cfg["fronius_west_share"],
                em_cfg["fronius_north_share"],
            )
            fronius_pred_kw = (
                min(fronius_cap_kw, unclipped_gw_kw * geo_r * fr_scale)
                if rad_wm2 >= 15.0
                else 0.0
            )
            combined_pred_kw = pred_kw + fronius_pred_kw
            surplus_kw = max(0.0, combined_pred_kw - baseload_kw)

            cloud_val = _safe_idx(clouds, i)
            rain_p = _safe_idx(rain_probs, i)
            cond, _ = _wmo_info(_safe_idx(wmo_codes, i))

            lbl = "12 AM" if hr == 0 else (f"{hr} AM" if hr < 12 else ("12 PM" if hr == 12 else f"{hr - 12} PM"))

            items.append({
                "hour": hr,
                "label": lbl,
                "rad_wm2": int(round(rad_wm2)),
                "pred_kw": round(pred_kw, 2),
                "fronius_pred_kw": round(fronius_pred_kw, 2),
                "combined_pred_kw": round(combined_pred_kw, 2),
                "surplus_kw": round(surplus_kw, 2),
                "geo_ratio": round(geo_r, 3),
                "actual_kw": actual_by_hour.get(hr) if include_actual else None,
                "fronius_actual_kw": fronius_actual_by_hour.get(hr) if include_actual else None,
                "combined_actual_kw": combined_actual_by_hour.get(hr) if include_actual else None,
                "cloud_pct": int(round(float(cloud_val))) if cloud_val is not None else None,
                "temp_c": round(temp_c, 1),
                "rain_chance": int(round(float(rain_p))) if rain_p is not None else 0,
                "condition": cond,
            })
        return items

    today_hours = _build_day_hours(today_iso, include_actual=True)
    tomorrow_hours = _build_day_hours(tomorrow_iso, include_actual=False)

    cur_hour = now_local.hour
    cur_frac_remaining = max(0.0, (60 - now_local.minute) / 60.0)

    remaining_today_kwh = 0.0
    remaining_fronius_today_kwh = 0.0
    for h in today_hours:
        if h["hour"] == cur_hour:
            remaining_today_kwh += h["pred_kw"] * cur_frac_remaining
            remaining_fronius_today_kwh += h["fronius_pred_kw"] * cur_frac_remaining
        elif h["hour"] > cur_hour:
            remaining_today_kwh += h["pred_kw"]
            remaining_fronius_today_kwh += h["fronius_pred_kw"]
    remaining_today_kwh = round(remaining_today_kwh, 1)
    remaining_fronius_today_kwh = round(remaining_fronius_today_kwh, 1)
    remaining_combined_today_kwh = round(remaining_today_kwh + remaining_fronius_today_kwh, 1)

    today_model_total_kwh = round(sum(h["pred_kw"] for h in today_hours), 1)
    today_expected_total_kwh = round(actual_today_kwh + remaining_today_kwh, 1)
    tomorrow_expected_kwh = round(sum(h["pred_kw"] for h in tomorrow_hours), 1)

    today_fronius_model_kwh = round(sum(h["fronius_pred_kw"] for h in today_hours), 1)
    today_fronius_expected_kwh = round(actual_fronius_today_kwh + remaining_fronius_today_kwh, 1)
    tomorrow_fronius_expected_kwh = round(sum(h["fronius_pred_kw"] for h in tomorrow_hours), 1)

    today_combined_model_kwh = round(sum(h["combined_pred_kw"] for h in today_hours), 1)
    today_combined_expected_kwh = round(actual_combined_today_kwh + remaining_combined_today_kwh, 1)
    tomorrow_combined_expected_kwh = round(sum(h["combined_pred_kw"] for h in tomorrow_hours), 1)

    def _day_stats(hours: list[dict], expected_kwh: float) -> dict:
        daylight = [h for h in hours if h["rad_wm2"] >= 50]
        avg_cloud = (
            int(round(sum(h["cloud_pct"] for h in daylight if h["cloud_pct"] is not None) / max(1, sum(1 for h in daylight if h["cloud_pct"] is not None))))
            if any(h["cloud_pct"] is not None for h in daylight)
            else None
        )
        max_rain = max((h["rain_chance"] for h in daylight), default=0)
        peak_h = max(hours, key=lambda h: h["pred_kw"]) if hours else None
        return {
            "expected_kwh": expected_kwh,
            "avg_cloud_pct": avg_cloud,
            "max_rain_chance": max_rain,
            "peak_kw": peak_h["pred_kw"] if peak_h else 0.0,
            "peak_label": peak_h["label"] if peak_h and peak_h["pred_kw"] > 0 else "--",
            "rating": _rate_solar_day(expected_kwh, cap_kw),
        }

    def _combined_day_stats(hours: list[dict], expected_kwh: float) -> dict:
        base = _day_stats(hours, expected_kwh)
        peak_h = max(hours, key=lambda h: h["combined_pred_kw"]) if hours else None
        peak_kw = peak_h["combined_pred_kw"] if peak_h else 0.0
        return {
            "expected_kwh": expected_kwh,
            "avg_cloud_pct": base["avg_cloud_pct"],
            "max_rain_chance": base["max_rain_chance"],
            "peak_kw": peak_kw,
            "peak_surplus_kw": round(max(0.0, peak_kw - baseload_kw), 2),
            "peak_label": peak_h["label"] if peak_h and peak_kw > 0 else "--",
            "rating": _rate_solar_day(expected_kwh, combined_cap_kw),
        }

    def _enrich_combined_window(win: dict | None) -> dict | None:
        if not win:
            return None
        out = dict(win)
        out["avg_surplus_kw"] = round(max(0.0, float(win.get("avg_kw") or 0.0) - baseload_kw), 2)
        out["peak_surplus_kw"] = round(max(0.0, float(win.get("peak_kw") or 0.0) - baseload_kw), 2)
        return out

    def _load_tip(avg_surplus_kw: float) -> str:
        if avg_surplus_kw >= 6.0:
            return "Headroom for 2 heavy loads together (e.g. hot water + laundry/dishwasher or A/C)."
        if avg_surplus_kw >= 3.8:
            return "Covers hot water (~3.9 kW) or two medium appliances together."
        if avg_surplus_kw >= 2.0:
            return "Good for one medium appliance (dishwasher, washer, or dryer)."
        return "Stagger high-draw appliances to minimise grid import."

    today_best_full = _find_best_window(today_hours, cap_kw, min_hour=0, now_hour=cur_hour)
    today_best_rem = _find_best_window(today_hours, cap_kw, min_hour=cur_hour, now_hour=cur_hour)
    tomorrow_best = _find_best_window(tomorrow_hours, cap_kw, min_hour=0, now_hour=None)

    today_comb_hours_proxy = [{**h, "pred_kw": h["combined_pred_kw"]} for h in today_hours]
    tmrw_comb_hours_proxy = [{**h, "pred_kw": h["combined_pred_kw"]} for h in tomorrow_hours]
    today_comb_best_full = _enrich_combined_window(
        _find_best_window(today_comb_hours_proxy, combined_cap_kw, min_hour=0, now_hour=cur_hour)
    )
    today_comb_best_rem = _enrich_combined_window(
        _find_best_window(today_comb_hours_proxy, combined_cap_kw, min_hour=cur_hour, now_hour=cur_hour)
    )
    tomorrow_comb_best = _enrich_combined_window(
        _find_best_window(tmrw_comb_hours_proxy, combined_cap_kw, min_hour=0, now_hour=None)
    )

    # GoodWe 5 kW appliance timing advisor headline (unchanged)
    if today_best_rem and today_best_rem["active_now"] and today_best_rem["tier"] == "prime":
        end_lbl = today_best_rem["range_label"].split("–")[-1].split("-")[-1].strip()
        advisor = {
            "state": "ok",
            "badge": "Run Now",
            "headline": f"Prime solar window active until {end_lbl}",
            "detail": (
                f"Est. {remaining_today_kwh:.1f} kWh still to generate today "
                f"(avg ~{today_best_rem['avg_kw']:.1f} kW in window). Good time for dishwasher, laundry, or hot water."
            ),
        }
    elif today_best_rem and today_best_rem["tier"] == "prime" and remaining_today_kwh >= 3.0:
        advisor = {
            "state": "dc",
            "badge": "Later Today",
            "headline": f"Best window today: {today_best_rem['range_label']} (~{today_best_rem['avg_kw']:.1f} kW avg)",
            "detail": f"Est. {remaining_today_kwh:.1f} kWh remaining today · Total ~{today_expected_total_kwh:.1f} kWh.",
        }
    elif tomorrow_best and tomorrow_best["tier"] == "prime":
        advisor = {
            "state": "dc",
            "badge": "Plan Tomorrow",
            "headline": f"Today's peak has passed — best window tomorrow is {tomorrow_best['range_label']}",
            "detail": (
                f"Tomorrow forecast: ~{tomorrow_expected_kwh:.1f} kWh "
                f"(peak ~{tomorrow_best['peak_kw']:.1f} kW). Est. {remaining_today_kwh:.1f} kWh left today."
            ),
        }
    else:
        tmrw_win = tomorrow_best["range_label"] if tomorrow_best else "midday"
        advisor = {
            "state": "warn",
            "badge": "Stagger Loads",
            "headline": f"Cloudy stretch ahead — target {tmrw_win} tomorrow (~{tomorrow_expected_kwh:.1f} kWh)",
            "detail": f"Est. {remaining_today_kwh:.1f} kWh left today; stagger high-draw appliances to maximise self-consumption.",
        }

    # Combined 10 kW (Est.) appliance timing advisor headline using net surplus after baseload
    if today_comb_best_rem and today_comb_best_rem["active_now"] and today_comb_best_rem["tier"] == "prime":
        end_lbl = today_comb_best_rem["range_label"].split("–")[-1].split("-")[-1].strip()
        net_s = today_comb_best_rem["avg_surplus_kw"]
        advisor_combined = {
            "state": "ok",
            "badge": "Run Now",
            "headline": f"Prime 10 kW window active until {end_lbl} (~{net_s:.1f} kW net surplus)",
            "detail": (
                f"Est. ~{remaining_combined_today_kwh:.1f} kWh left today "
                f"(avg ~{today_comb_best_rem['avg_kw']:.1f} kW gross − {baseload_kw:.2f} kW base). "
                f"{_load_tip(net_s)}"
            ),
        }
    elif today_comb_best_rem and today_comb_best_rem["tier"] == "prime" and remaining_combined_today_kwh >= 5.0:
        net_s = today_comb_best_rem["avg_surplus_kw"]
        advisor_combined = {
            "state": "dc",
            "badge": "Later Today",
            "headline": (
                f"Best 10 kW window today: {today_comb_best_rem['range_label']} "
                f"(~{net_s:.1f} kW net surplus)"
            ),
            "detail": (
                f"Est. ~{remaining_combined_today_kwh:.1f} kWh left today · Total ~{today_combined_expected_kwh:.1f} kWh "
                f"(GW {today_expected_total_kwh:.1f} + Fr ~{today_fronius_expected_kwh:.1f}). {_load_tip(net_s)}"
            ),
        }
    elif tomorrow_comb_best and tomorrow_comb_best["tier"] == "prime":
        net_s = tomorrow_comb_best["avg_surplus_kw"]
        advisor_combined = {
            "state": "dc",
            "badge": "Plan Tomorrow",
            "headline": f"Today's peak has passed — best 10 kW window tomorrow is {tomorrow_comb_best['range_label']}",
            "detail": (
                f"Tomorrow forecast: ~{tomorrow_combined_expected_kwh:.1f} kWh "
                f"(avg ~{net_s:.1f} kW net surplus, peak ~{tomorrow_comb_best['peak_kw']:.1f} kW). "
                f"~{remaining_combined_today_kwh:.1f} kWh left today. {_load_tip(net_s)}"
            ),
        }
    else:
        tmrw_win = tomorrow_comb_best["range_label"] if tomorrow_comb_best else "midday"
        advisor_combined = {
            "state": "warn",
            "badge": "Stagger Loads",
            "headline": f"Cloudy stretch ahead — target {tmrw_win} tomorrow (~{tomorrow_combined_expected_kwh:.1f} kWh)",
            "detail": (
                f"Est. ~{remaining_combined_today_kwh:.1f} kWh left today across both inverters; "
                f"stagger high-draw loads above {baseload_kw:.2f} kW baseload."
            ),
        }

    # Trim hourly arrays to daylight hours (05:00–19:00) for a clean chart
    today_chart_hours = [h for h in today_hours if 5 <= h["hour"] <= 19]
    tomorrow_chart_hours = [h for h in tomorrow_hours if 5 <= h["hour"] <= 19]

    return {
        "available": True,
        "updated_at": now_local.strftime("%I:%M %p").lstrip("0"),
        "calibration": calib,
        "estimator": {
            **fr_cal,
            "goodwe_cap_kw": round(float(cap_kw), 2),
            "fronius_cap_kw": fronius_cap_kw,
            "combined_cap_kw": combined_cap_kw,
            "baseload_kw": baseload_kw,
            "meter_samples": len(meter_tuples),
        },
        "advisor": advisor,
        "advisor_combined": advisor_combined,
        "today": {
            "date_label": now_local.strftime("%a %d %b").lstrip("0"),
            "actual_kwh": actual_today_kwh,
            "remaining_kwh": remaining_today_kwh,
            "model_full_day_kwh": today_model_total_kwh,
            "best_window": today_best_rem or today_best_full,
            **_day_stats(today_hours, today_expected_total_kwh),
            "combined": {
                "actual_kwh": actual_combined_today_kwh,
                "remaining_kwh": remaining_combined_today_kwh,
                "model_full_day_kwh": today_combined_model_kwh,
                "fronius_actual_kwh": actual_fronius_today_kwh,
                "fronius_remaining_kwh": remaining_fronius_today_kwh,
                "fronius_model_full_day_kwh": today_fronius_model_kwh,
                "fronius_expected_kwh": today_fronius_expected_kwh,
                "best_window": today_comb_best_rem or today_comb_best_full,
                **_combined_day_stats(today_hours, today_combined_expected_kwh),
            },
            "hourly": today_chart_hours,
        },
        "tomorrow": {
            "date_label": tomorrow_date.strftime("%a %d %b").lstrip("0"),
            "best_window": tomorrow_best,
            **_day_stats(tomorrow_hours, tomorrow_expected_kwh),
            "combined": {
                "fronius_expected_kwh": tomorrow_fronius_expected_kwh,
                "best_window": tomorrow_comb_best,
                **_combined_day_stats(tomorrow_hours, tomorrow_combined_expected_kwh),
            },
            "hourly": tomorrow_chart_hours,
        },
    }

# Serve static frontend files at the root path

# ---------------------------------------------------------------------------
# Dynamic Open Graph share card (/og/current.jpg) & root SSR meta injection
# ---------------------------------------------------------------------------
import datetime as _og_dt
import html as _og_html
import json as _og_json
import re as _og_re
import threading as _og_threading
import time as _og_time
from pathlib import Path as _OgPath

from fastapi import Request as _OgRequest
from fastapi.responses import Response as _OgResponse

import og_card as _og_card

_OG_INDEX_PATH = _OgPath(__file__).resolve().parent / "static" / "index.html"
_OG_META_BLOCK_RE = _og_re.compile(r"<!-- OG_META_START -->.*?<!-- OG_META_END -->", _og_re.S)
_OG_PUBLIC_BASE = os.getenv("PUBLIC_BASE_URL", "https://weather.djrogers.net.au").rstrip("/")
_OG_META_TTL_S = 60.0
_OG_LOCK = _og_threading.Lock()
_OG_INDEX_CACHE: dict[str, object] = {"mtime_ns": None, "text": ""}
_OG_META_CACHE: dict[str, object] = {"ts": 0.0, "block": None}


def _og_pick_alert(cur: dict) -> tuple[str | None, str]:
    """Return (alert_text, alert_level) from local WH57 lightning or heavy rain."""
    now_ts = _og_time.time()

    # 1. Active WH57 lightning proximity (within 30 minutes)
    try:
        lp = _OgPath("/tmp/weatherwall_lightning_cache.json")
        if lp.is_file():
            ld = _og_json.loads(lp.read_text(encoding="utf-8"))
            fetched = float(ld.get("fetched_epoch") or lp.stat().st_mtime)
            if (now_ts - fetched) <= 1800.0:
                phase = str(ld.get("phase") or "").strip().lower()
                sev = ld.get("banner_severity")
                s15 = int(ld.get("strikes_15m") or 0)
                c30 = ld.get("closest_30m_km")
                active = (
                    bool(sev)
                    or phase not in ("", "quiet", "none", "all_clear", "clear")
                    or (s15 > 0 and c30 is not None and float(c30) <= 30.0)
                )
                if active:
                    if c30 is not None and s15 > 0:
                        noun = "strike" if s15 == 1 else "strikes"
                        return f"Lightning {float(c30):.0f} km · {s15} {noun} (15m)", "lightning"
                    lkm = ld.get("last_strike_km")
                    lage = ld.get("last_strike_age_min")
                    if lkm is not None and lage is not None and float(lage) <= 45.0:
                        return f"Lightning {float(lkm):.0f} km ({int(round(float(lage)))}m ago)", "lightning"
                    plbl = " ".join(str(ld.get("phase_label") or "").split())
                    if plbl:
                        return f"Lightning: {plbl}", "lightning"
    except Exception:
        pass

    # 2. Heavy live rainfall fallback (>= 25 mm/h)
    try:
        rr = cur.get("rain_rate")
        if rr is not None and float(rr) >= 25.0:
            return f"Heavy Rain: {float(rr):.1f} mm/h", "watch"
    except (TypeError, ValueError):
        pass

    return None, "warning"


def _og_build_snapshot() -> dict:
    cur = get_current_weather() or {}
    cond = cur.get("condition")
    cond_txt = cond.get("text") if isinstance(cond, dict) else (str(cond) if cond else "")
    upd_ts = None
    if cur.get("updated_iso"):
        try:
            upd_ts = _og_dt.datetime.fromisoformat(str(cur["updated_iso"])).timestamp()
        except ValueError:
            upd_ts = None
    alert_text, alert_level = _og_pick_alert(cur)
    resume = cur.get("cam_resume")
    return {
        "temp_c": cur.get("temp"),
        "feels_like_c": cur.get("feels_like"),
        "dew_point_c": cur.get("dewpoint"),
        "humidity_pct": cur.get("humidity"),
        "condition": cond_txt,
        "rain_today_mm": cur.get("rain_today"),
        "rain_rate_mm_h": cur.get("rain_rate"),
        "wind_kmh": cur.get("wind_speed"),
        "wind_gust_kmh": cur.get("wind_gust"),
        "wind_dir": cur.get("wind_dir_cardinal") or cur.get("wind_dir_deg"),
        "pressure_hpa": cur.get("barometer"),
        "pressure_trend": cur.get("barometer_trend"),
        "uv_index": cur.get("uv"),
        "updated_ts": upd_ts,
        "is_night": bool(cur.get("cam_is_night", False)),
        "cam_resume_label": f"Resumes at {resume} AEST" if resume else None,
        "alert_text": alert_text,
        "alert_level": alert_level,
    }


def _og_read_index_template() -> str:
    st = _OG_INDEX_PATH.stat()
    with _OG_LOCK:
        if _OG_INDEX_CACHE["mtime_ns"] == st.st_mtime_ns and _OG_INDEX_CACHE["text"]:
            return str(_OG_INDEX_CACHE["text"])
    text = _OG_INDEX_PATH.read_text(encoding="utf-8")
    with _OG_LOCK:
        _OG_INDEX_CACHE["mtime_ns"] = st.st_mtime_ns
        _OG_INDEX_CACHE["text"] = text
    return text


def _og_get_dynamic_meta_block() -> str | None:
    now_mono = _og_time.monotonic()
    with _OG_LOCK:
        cached_block = _OG_META_CACHE["block"]
        if cached_block and (now_mono - float(_OG_META_CACHE["ts"])) < _OG_META_TTL_S:
            return str(cached_block)
    try:
        snap = _og_build_snapshot()
        meta = _og_card.format_og_meta(snap)
        title_esc = _og_html.escape(meta["og_title"], quote=True)
        desc_esc = _og_html.escape(meta["og_description"], quote=True)
        img_url = _og_html.escape(f"{_OG_PUBLIC_BASE}/og/current.jpg?t={meta['cache_bucket']}", quote=True)
        page_url = _og_html.escape(f"{_OG_PUBLIC_BASE}/", quote=True)
        alt_esc = _og_html.escape(meta.get("og_image_alt") or meta["og_title"], quote=True)
        block = (
            "<!-- OG_META_START -->\n"
            '  <meta name="theme-color" content="#38bdf8" />\n'
            '  <meta property="og:type" content="website" />\n'
            '  <meta property="og:locale" content="en_AU" />\n'
            f'  <meta property="og:url" content="{page_url}" />\n'
            f'  <meta property="og:title" content="{title_esc}" />\n'
            f'  <meta property="og:description" content="{desc_esc}" />\n'
            f'  <meta property="og:image" content="{img_url}" />\n'
            f'  <meta property="og:image:secure_url" content="{img_url}" />\n'
            '  <meta property="og:image:type" content="image/jpeg" />\n'
            f'  <meta property="og:image:width" content="{_og_card.WIDTH}" />\n'
            f'  <meta property="og:image:height" content="{_og_card.HEIGHT}" />\n'
            f'  <meta property="og:image:alt" content="{alt_esc}" />\n'
            '  <meta name="twitter:card" content="summary_large_image" />\n'
            f'  <meta name="twitter:title" content="{title_esc}" />\n'
            f'  <meta name="twitter:description" content="{desc_esc}" />\n'
            f'  <meta name="twitter:image" content="{img_url}" />\n'
            f'  <meta name="twitter:image:alt" content="{alt_esc}" />\n'
            "  <!-- OG_META_END -->"
        )
        with _OG_LOCK:
            _OG_META_CACHE["ts"] = now_mono
            _OG_META_CACHE["block"] = block
        return block
    except Exception:
        return None


@app.api_route("/og/current.jpg", methods=["GET", "HEAD"])
def get_og_current_card(request: _OgRequest):
    """Serve cached 1200x630 live Open Graph JPEG share card (unauthenticated)."""
    ttl = _og_card.og_cache_ttl()
    try:
        data, info = _og_card.get_or_render_og_jpeg(
            _og_build_snapshot,
            cam_dir=CAM_IMAGE_DIR,
            ttl_seconds=ttl,
        )
        cache_hdr = f"public, max-age={ttl}, stale-while-revalidate=60"
        cache_state = str(info.get("cache", "miss"))
    except Exception:
        data, _ = _og_card.render_og_card({}, cam_dir=CAM_IMAGE_DIR)
        cache_hdr = "no-store"
        cache_state = "fallback"

    headers = {
        "Cache-Control": cache_hdr,
        "Content-Length": str(len(data)),
        "Content-Disposition": 'inline; filename="ferny-grove-weather.jpg"',
        "X-Content-Type-Options": "nosniff",
        "X-OG-Cache": cache_state,
    }
    body = b"" if request.method == "HEAD" else data
    return _OgResponse(content=body, media_type="image/jpeg", headers=headers)


@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def serve_root_index(request: _OgRequest):
    """Serve static/index.html with live Open Graph & Twitter Card meta tags."""
    html_text = _og_read_index_template()
    dyn_block = _og_get_dynamic_meta_block()
    if dyn_block:
        html_text = _OG_META_BLOCK_RE.sub(lambda _m: dyn_block, html_text, count=1)
    payload = html_text.encode("utf-8")
    headers = {
        "Cache-Control": "public, max-age=60",
        "Content-Length": str(len(payload)),
    }
    body = b"" if request.method == "HEAD" else payload
    return _OgResponse(content=body, media_type="text/html; charset=utf-8", headers=headers)


app.mount("/", StaticFiles(directory="static", html=True), name="static")
