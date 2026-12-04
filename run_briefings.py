#!/usr/bin/env python3
"""Sequential 1:15 AM Ollama weather briefing generator for WeatherWall."""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import briefings_db as bdb

AEST = ZoneInfo("Australia/Brisbane")
STATION_LAT = -27.4028
STATION_LON = 152.9282
STATION_ELEV_M = 85

DEFAULT_PRIMARY_MODEL = "qwen3.8:27b"
DEFAULT_FALLBACK_MODEL = "qwen3.5:9b"
DEFAULT_OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
DEFAULT_WEATHERWALL_URL = os.environ.get("WEATHERWALL_URL", "http://127.0.0.1:8050")
ENV_FILE = Path("/home/dave/WeatherWall/.env")

CHUNK_TIMEOUT_SEC = 120
JOB_WALL_CAP_SEC = 480
NUM_CTX = 4096

WMO_CODES: dict[int, str] = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}

COMPASS_16 = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)

JOB1_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "summary": {"type": "string"},
        "key_observations": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 3,
            "maxItems": 4,
        },
    },
    "required": ["headline", "summary", "key_observations"],
}

JOB2_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "commentary": {"type": "string"},
    },
    "required": ["headline", "commentary"],
}

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("weatherwall-briefings")


def load_dotenv(path: Path = ENV_FILE) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        os.environ.setdefault(key, val)


def _env_first(*keys: str, default: str = "") -> str:
    for k in keys:
        v = os.environ.get(k)
        if v:
            return v
    return default


def connect_weewx_mysql():
    host = _env_first("WEEWX_DB_HOST", "MYSQL_HOST", "DB_HOST", default="127.0.0.1")
    port = int(_env_first("WEEWX_DB_PORT", "MYSQL_PORT", "DB_PORT", default="3306"))
    user = _env_first("WEEWX_DB_USER", "MYSQL_USER", "DB_USER")
    password = _env_first(
        "WEEWX_DB_PASS", "WEEWX_DB_PASSWORD", "MYSQL_PASSWORD", "MYSQL_PASS",
        "DB_PASSWORD", "DB_PASS",
    )
    database = _env_first("WEEWX_DB_NAME", "MYSQL_DATABASE", "MYSQL_DB", "DB_NAME", default="weewx")
    if not user:
        raise RuntimeError("Missing WeeWX MySQL user in /home/dave/WeatherWall/.env")

    try:
        import pymysql
        return pymysql.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            cursorclass=pymysql.cursors.DictCursor,
            connect_timeout=10,
            read_timeout=20,
        )
    except ImportError:
        import mysql.connector
        return mysql.connector.connect(
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            connection_timeout=10,
        )


def _query_all(conn, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    cur = conn.cursor()
    try:
        cur.execute(sql, params)
        rows = cur.fetchall()
        if rows and not isinstance(rows[0], dict):
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in rows]
        return list(rows)
    finally:
        cur.close()


def _deg_to_compass(deg: float | None) -> str | None:
    if deg is None:
        return None
    return COMPASS_16[int((float(deg) + 11.25) // 22.5) % 16]


def _fmt_hhmm(epoch_ts: int | float | None) -> str | None:
    if epoch_ts is None:
        return None
    return datetime.fromtimestamp(float(epoch_ts), tz=AEST).strftime("%H:%M")


def _conv_temp(v: float | None, u: int) -> float | None:
    if v is None:
        return None
    return (v - 32.0) * 5.0 / 9.0 if u == 1 else float(v)


def _conv_baro(v: float | None, u: int) -> float | None:
    if v is None:
        return None
    return v * 33.8638866667 if u == 1 else float(v)


def _conv_wind(v: float | None, u: int) -> float | None:
    if v is None:
        return None
    if u == 1:
        return v * 1.609344
    if u == 17:
        return v * 3.6
    return float(v)


def _conv_rain(v: float | None, u: int) -> float | None:
    if v is None:
        return None
    if u == 1:
        return v * 25.4
    if u == 16:
        return v * 10.0
    return float(v)


def _r(val: float | None, ndigits: int = 1) -> float | None:
    if val is None:
        return None
    rounded = round(val, ndigits)
    return 0.0 if rounded == 0 else rounded


def _available_columns(conn) -> set[str]:
    rows = _query_all(conn, "SHOW COLUMNS FROM archive")
    return {r["Field"] for r in rows}


def _normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    u = int(row.get("usUnits") or 1)
    return {
        "ts": int(row["dateTime"]),
        "temp_c": _conv_temp(row.get("outTemp"), u),
        "humidity_pct": float(row["outHumidity"]) if row.get("outHumidity") is not None else None,
        "dewpoint_c": _conv_temp(row.get("dewpoint"), u),
        "barometer_hpa": _conv_baro(row.get("barometer"), u),
        "rain_mm": _conv_rain(row.get("rain"), u),
        "rain_rate_mm_h": _conv_rain(row.get("rainRate"), u),
        "wind_kmh": _conv_wind(row.get("windSpeed"), u),
        "gust_kmh": _conv_wind(row.get("windGust"), u),
        "gust_dir_deg": float(row["windGustDir"]) if row.get("windGustDir") is not None else None,
        "wind_dir_deg": float(row["windDir"]) if row.get("windDir") is not None else None,
        "uv": float(row["UV"]) if row.get("UV") is not None else None,
        "radiation_wm2": float(row["radiation"]) if row.get("radiation") is not None else None,
        "co2_ppm": float(row["co2"]) if row.get("co2") is not None else None,
        "pm25_ugm3": float(row["pm2_5"]) if row.get("pm2_5") is not None else None,
        "pm10_ugm3": float(row["pm10_0"]) if row.get("pm10_0") is not None else None,
        "lightning_strikes": float(row["lightning_strike_count"])
        if row.get("lightning_strike_count") is not None
        else None,
        "lightning_dist_km": (
            float(row["lightning_distance"]) * (1.609344 if u == 1 else 1.0)
            if row.get("lightning_distance") is not None
            else None
        ),
    }


def _select_cols_sql(avail: set[str]) -> str:
    wanted = [
        "dateTime", "usUnits", "outTemp", "outHumidity", "dewpoint", "barometer",
        "rain", "rainRate", "windSpeed", "windGust", "windGustDir", "windDir",
        "UV", "radiation", "co2", "pm2_5", "pm10_0",
        "lightning_strike_count", "lightning_distance",
    ]
    return ", ".join(c for c in wanted if c in avail)


def fetch_completed_day_metrics(conn, target_day: date) -> dict[str, Any]:
    start_dt = datetime(target_day.year, target_day.month, target_day.day, tzinfo=AEST)
    end_dt = start_dt + timedelta(days=1)
    start_ts, end_ts = int(start_dt.timestamp()), int(end_dt.timestamp())

    avail = _available_columns(conn)
    cols_sql = _select_cols_sql(avail)
    raw_rows = _query_all(
        conn,
        f"SELECT {cols_sql} FROM archive WHERE dateTime >= %s AND dateTime < %s ORDER BY dateTime ASC",
        (start_ts, end_ts),
    )
    if not raw_rows:
        raise RuntimeError(f"No WeeWX archive rows found for {target_day.isoformat()}")

    rows = [_normalize_row(r) for r in raw_rows]

    def _stats(key: str, ndigits: int = 1) -> dict[str, Any]:
        pairs = [(r["ts"], r[key]) for r in rows if r[key] is not None]
        if not pairs:
            return {"min": None, "max": None, "mean": None}
        min_ts, min_v = min(pairs, key=lambda x: x[1])
        max_ts, max_v = max(pairs, key=lambda x: x[1])
        mean_v = sum(v for _, v in pairs) / len(pairs)
        return {
            "min": _r(min_v, ndigits),
            "min_time": _fmt_hhmm(min_ts),
            "max": _r(max_v, ndigits),
            "max_time": _fmt_hhmm(max_ts),
            "mean": _r(mean_v, ndigits),
        }

    # Historical station monthly mean (AEST = UTC+10, fixed +36000s offset)
    month_rows = _query_all(
        conn,
        """
        SELECT usUnits, AVG(outTemp) AS avg_t, COUNT(outTemp) AS n
        FROM archive
        WHERE outTemp IS NOT NULL
          AND dateTime < %s
          AND MONTH(FROM_UNIXTIME(dateTime + 36000)) = %s
        GROUP BY usUnits
        """,
        (end_ts, target_day.month),
    )
    month_total_n = sum(int(r["n"]) for r in month_rows)
    monthly_mean_c = None
    if month_total_n > 0:
        weighted = sum(
            _conv_temp(float(r["avg_t"]), int(r["usUnits"])) * int(r["n"])
            for r in month_rows
        )
        monthly_mean_c = _r(weighted / month_total_n, 1)

    temp = _stats("temp_c", 1)
    temp["monthly_station_mean_c"] = monthly_mean_c
    temp["anomaly_vs_monthly_mean_c"] = (
        _r(temp["mean"] - monthly_mean_c, 1)
        if temp["mean"] is not None and monthly_mean_c is not None
        else None
    )

    baro_pairs = [(r["ts"], r["barometer_hpa"]) for r in rows if r["barometer_hpa"] is not None]
    barometer = _stats("barometer_hpa", 1)
    if baro_pairs:
        barometer["start_hpa"] = _r(baro_pairs[0][1], 1)
        barometer["end_hpa"] = _r(baro_pairs[-1][1], 1)
        barometer["net_24h_change_hpa"] = _r(baro_pairs[-1][1] - baro_pairs[0][1], 1)

    rain_total = sum(r["rain_mm"] for r in rows if r["rain_mm"] is not None)
    rain_rate = _stats("rain_rate_mm_h", 1)

    gust_pairs = [
        (r["ts"], r["gust_kmh"], r["gust_dir_deg"] if r["gust_dir_deg"] is not None else r["wind_dir_deg"])
        for r in rows if r["gust_kmh"] is not None
    ]
    wind_vals = [r["wind_kmh"] for r in rows if r["wind_kmh"] is not None]
    wind: dict[str, Any] = {
        "mean_kmh": _r(sum(wind_vals) / len(wind_vals), 1) if wind_vals else None,
        "max_gust_kmh": None,
        "max_gust_dir": None,
        "max_gust_time": None,
    }
    if gust_pairs:
        g_ts, g_val, g_dir = max(gust_pairs, key=lambda x: x[1])
        wind["max_gust_kmh"] = _r(g_val, 1)
        wind["max_gust_dir"] = _deg_to_compass(g_dir)
        wind["max_gust_time"] = _fmt_hhmm(g_ts)

    uv = _stats("uv", 1)
    rad = _stats("radiation_wm2", 0)
    co2 = _stats("co2_ppm", 0)
    pm25 = _stats("pm25_ugm3", 1)
    pm10 = _stats("pm10_ugm3", 1)

    strike_vals = [r["lightning_strikes"] for r in rows if r["lightning_strikes"] is not None]
    dist_vals = [
        r["lightning_dist_km"] for r in rows
        if r["lightning_dist_km"] is not None and (r["lightning_strikes"] or 0) > 0
    ]

    return {
        "station": "Ferny Grove, Brisbane, QLD (85 m elevation)",
        "date": target_day.isoformat(),
        "display_date": bdb.format_ordinal_date(target_day, include_year=True),
        "sample_count": len(rows),
        "temperature_c": temp,
        "humidity_pct": _stats("humidity_pct", 0),
        "dewpoint_c": _stats("dewpoint_c", 1),
        "rainfall": {
            "total_mm": _r(rain_total, 1),
            "peak_rate_mm_h": rain_rate["max"],
            "peak_rate_time": (
                rain_rate.get("max_time")
                if (rain_rate["max"] or 0.0) > 0.0
                else None
            ),
        },
        "wind": wind,
        "barometer_hpa": barometer,
        "solar_uv": {
            "peak_uv": uv["max"],
            "peak_uv_time": uv.get("max_time"),
            "peak_solar_wm2": rad["max"],
            "peak_solar_time": rad.get("max_time"),
        },
        "air_quality": {
            "co2_ppm": {"mean": co2["mean"], "max": co2["max"]},
            "pm25_ugm3": {"mean": pm25["mean"], "max": pm25["max"]},
            "pm10_ugm3": {"mean": pm10["mean"], "max": pm10["max"]},
        },
        "lightning": {
            "total_strikes": int(round(sum(strike_vals))) if strike_vals else 0,
            "closest_km": _r(min(dist_vals), 1) if dist_vals else None,
        },
    }


def fetch_live_and_deltas(conn) -> dict[str, Any]:
    avail = _available_columns(conn)
    cols_sql = _select_cols_sql(avail)
    latest_rows = _query_all(conn, f"SELECT {cols_sql} FROM archive ORDER BY dateTime DESC LIMIT 1")
    if not latest_rows:
        raise RuntimeError("WeeWX archive table is empty")
    latest = _normalize_row(latest_rows[0])
    now_ts = latest["ts"]

    deltas: dict[str, Any] = {}
    for label, hours in (("3h", 3), ("24h", 24), ("72h", 72)):
        target_ts = now_ts - hours * 3600
        past_rows = _query_all(
            conn,
            f"""
            SELECT {cols_sql} FROM archive
            WHERE dateTime BETWEEN %s AND %s
            ORDER BY ABS(dateTime - %s) ASC
            LIMIT 1
            """,
            (target_ts - 2700, target_ts + 2700, target_ts),
        )
        if not past_rows:
            deltas[label] = None
            continue
        past = _normalize_row(past_rows[0])
        deltas[label] = {
            "barometer_delta_hpa": (
                _r(latest["barometer_hpa"] - past["barometer_hpa"], 1)
                if latest["barometer_hpa"] is not None and past["barometer_hpa"] is not None
                else None
            ),
            "temp_delta_c": (
                _r(latest["temp_c"] - past["temp_c"], 1)
                if latest["temp_c"] is not None and past["temp_c"] is not None
                else None
            ),
            "dewpoint_delta_c": (
                _r(latest["dewpoint_c"] - past["dewpoint_c"], 1)
                if latest["dewpoint_c"] is not None and past["dewpoint_c"] is not None
                else None
            ),
        }

    return {
        "observed_at": datetime.fromtimestamp(now_ts, tz=AEST).isoformat(timespec="minutes"),
        "temp_c": _r(latest["temp_c"], 1),
        "humidity_pct": _r(latest["humidity_pct"], 0),
        "dewpoint_c": _r(latest["dewpoint_c"], 1),
        "barometer_hpa": _r(latest["barometer_hpa"], 1),
        "wind_kmh": _r(latest["wind_kmh"], 1),
        "wind_dir": _deg_to_compass(latest["wind_dir_deg"]),
        "deltas": deltas,
    }


def _http_get_json(url: str, timeout: int = 15) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "WeatherWall-Briefings/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _compact_context(obj: Any, max_list: int = 10) -> Any:
    if isinstance(obj, dict):
        return {k: _compact_context(v, max_list) for k, v in obj.items()}
    if isinstance(obj, list):
        if len(obj) > max_list:
            return f"<omitted {len(obj)} time-series items>"
        return [_compact_context(v, max_list) for v in obj]
    return obj


def fetch_local_weatherwall_context(base_url: str = DEFAULT_WEATHERWALL_URL) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, endpoint in (
        ("warnings", "/api/warnings"),
        ("fire", "/api/fire"),
        ("pressure", "/api/pressure/tracker"),
    ):
        url = f"{base_url.rstrip('/')}{endpoint}"
        try:
            out[key] = _compact_context(_http_get_json(url, timeout=10))
        except Exception as exc:
            log.warning("Failed fetching local endpoint %s: %s", endpoint, exc)
            out[key] = {"error": str(exc)}
    return out


def fetch_open_meteo_periods(target_day: date) -> dict[str, Any]:
    params = urllib.parse.urlencode({
        "latitude": STATION_LAT,
        "longitude": STATION_LON,
        "timezone": "Australia/Brisbane",
        "forecast_days": 3,
        "hourly": ",".join([
            "temperature_2m", "apparent_temperature", "relative_humidity_2m",
            "dew_point_2m", "precipitation_probability", "precipitation",
            "weather_code", "cloud_cover", "wind_speed_10m", "wind_gusts_10m",
            "wind_direction_10m", "uv_index",
        ]),
        "daily": ",".join([
            "temperature_2m_max", "temperature_2m_min", "precipitation_sum",
            "precipitation_probability_max", "uv_index_max", "sunrise", "sunset", "weather_code",
        ]),
    })
    data = _http_get_json(f"https://api.open-meteo.com/v1/forecast?{params}", timeout=20)
    hourly = data["hourly"]
    daily = data["daily"]

    iso_today = target_day.isoformat()
    iso_next = (target_day + timedelta(days=1)).isoformat()

    day_idx = daily["time"].index(iso_today) if iso_today in daily["time"] else 0
    daily_summary = {
        "date": iso_today,
        "display_date": bdb.format_ordinal_date(target_day, include_year=True),
        "high_c": _r(daily["temperature_2m_max"][day_idx], 1),
        "low_c": _r(daily["temperature_2m_min"][day_idx], 1),
        "rain_sum_mm": _r(daily["precipitation_sum"][day_idx], 1),
        "max_rain_prob_pct": daily["precipitation_probability_max"][day_idx],
        "max_uv": _r(daily["uv_index_max"][day_idx], 1),
        "sunrise": str(daily["sunrise"][day_idx])[-5:],
        "sunset": str(daily["sunset"][day_idx])[-5:],
        "condition": WMO_CODES.get(int(daily["weather_code"][day_idx]), "Variable"),
    }

    buckets_spec = [
        ("early_morning", "05:00-08:00", lambda d, h: d == iso_today and 5 <= h < 8),
        ("mid_morning", "08:00-11:00", lambda d, h: d == iso_today and 8 <= h < 11),
        ("midday", "11:00-14:00", lambda d, h: d == iso_today and 11 <= h < 14),
        ("afternoon", "14:00-17:00", lambda d, h: d == iso_today and 14 <= h < 17),
        ("evening", "17:00-21:00", lambda d, h: d == iso_today and 17 <= h < 21),
        (
            "overnight",
            "21:00-05:00",
            lambda d, h: (d == iso_today and h >= 21) or (d == iso_next and h < 5),
        ),
    ]

    uv_protect_hours: list[int] = []
    bucket_rows: dict[str, list[int]] = {name: [] for name, _, _ in buckets_spec}
    for idx, t_str in enumerate(hourly["time"]):
        d_part, hm_part = t_str.split("T")
        hour = int(hm_part[:2])
        if d_part == iso_today and (hourly["uv_index"][idx] or 0) >= 3.0:
            uv_protect_hours.append(hour)
        for name, _, pred in buckets_spec:
            if pred(d_part, hour):
                bucket_rows[name].append(idx)

    if uv_protect_hours:
        uv_window = f"{min(uv_protect_hours):02d}:00 to {min(max(uv_protect_hours) + 1, 23):02d}:00 AEST"
    else:
        uv_window = "None (UV index stays below 3)"

    periods: dict[str, Any] = {}
    for name, span, _ in buckets_spec:
        idxs = bucket_rows[name]
        if not idxs:
            periods[name] = {"window": span, "empty": True}
            continue
        temps = [hourly["temperature_2m"][i] for i in idxs]
        feels = [hourly["apparent_temperature"][i] for i in idxs]
        rh = [hourly["relative_humidity_2m"][i] for i in idxs]
        dp = [hourly["dew_point_2m"][i] for i in idxs]
        rain_p = [hourly["precipitation_probability"][i] or 0 for i in idxs]
        rain_mm = [hourly["precipitation"][i] or 0.0 for i in idxs]
        clouds = [hourly["cloud_cover"][i] for i in idxs]
        winds = [hourly["wind_speed_10m"][i] for i in idxs]
        gusts = [hourly["wind_gusts_10m"][i] for i in idxs]
        w_dirs = [hourly["wind_direction_10m"][i] for i in idxs]
        uvs = [hourly["uv_index"][i] or 0.0 for i in idxs]
        codes = [int(hourly["weather_code"][i]) for i in idxs]
        dominant_code = max(codes)
        periods[name] = {
            "window": span,
            "temp_min_c": _r(min(temps), 1),
            "temp_max_c": _r(max(temps), 1),
            "feels_like_max_c": _r(max(feels), 1),
            "humidity_mean_pct": int(round(sum(rh) / len(rh))),
            "dewpoint_mean_c": _r(sum(dp) / len(dp), 1),
            "rain_prob_max_pct": int(max(rain_p)),
            "rain_total_mm": _r(sum(rain_mm), 1),
            "cloud_mean_pct": int(round(sum(clouds) / len(clouds))),
            "wind_mean_kmh": _r(sum(winds) / len(winds), 1),
            "gust_max_kmh": _r(max(gusts), 1),
            "wind_dir": _deg_to_compass(w_dirs[len(w_dirs) // 2]),
            "uv_max": _r(max(uvs), 1),
            "condition": WMO_CODES.get(dominant_code, "Variable"),
        }

    return {
        "daily_summary": daily_summary,
        "uv_sun_protection_window": uv_window,
        "periods": periods,
    }


def _clean_prose(text: str) -> str:
    text = text.replace("!", ".").replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return text.strip()


def _ollama_chat_stream(
    *,
    ollama_url: str,
    model: str,
    system_prompt: str,
    user_payload: dict[str, Any],
    schema: dict[str, Any],
    keep_alive: str | int,
) -> tuple[dict[str, Any], float]:
    url = f"{ollama_url.rstrip('/')}/api/chat"
    body = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ],
        "think": False,
        "stream": True,
        "format": schema,
        "keep_alive": keep_alive,
        "options": {
            "num_ctx": NUM_CTX,
            "temperature": 0.25,
        },
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    started = time.monotonic()
    chunks: list[str] = []

    with urllib.request.urlopen(req, timeout=CHUNK_TIMEOUT_SEC) as resp:
        for raw_line in resp:
            if time.monotonic() - started > JOB_WALL_CAP_SEC:
                raise TimeoutError(
                    f"Model {model} exceeded {JOB_WALL_CAP_SEC}s wall-clock cap"
                )
            line = raw_line.decode("utf-8").strip()
            if not line:
                continue
            frame = json.loads(line)
            if frame.get("error"):
                raise RuntimeError(f"Ollama error: {frame['error']}")
            msg = frame.get("message") or {}
            if msg.get("content"):
                chunks.append(msg["content"])
            if frame.get("done"):
                break

    elapsed = time.monotonic() - started
    raw_content = "".join(chunks).strip()
    if not raw_content:
        raise ValueError(f"Model {model} returned empty JSON content")
    parsed = json.loads(raw_content)
    return parsed, elapsed


def unload_ollama_model(ollama_url: str, model: str) -> None:
    """Explicitly evict a model from Ollama VRAM/RAM with keep_alive=0."""
    url = f"{ollama_url.rstrip('/')}/api/chat"
    body = json.dumps({
        "model": model,
        "messages": [],
        "stream": False,
        "keep_alive": 0,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            resp.read()
        log.info("Unloaded Ollama model cleanly: %s", model)
    except Exception as exc:
        log.warning("Unload request failed for %s: %s", model, exc)


def run_with_fallback(
    *,
    job_name: str,
    ollama_url: str,
    primary_model: str,
    fallback_model: str,
    system_prompt: str,
    user_payload: dict[str, Any],
    schema: dict[str, Any],
    keep_alive: str | int,
    touched_models: set[str],
) -> tuple[dict[str, Any], str, bool, float]:
    touched_models.add(primary_model)
    try:
        log.info("[%s] Running primary model %s (keep_alive=%s)", job_name, primary_model, keep_alive)
        parsed, elapsed = _ollama_chat_stream(
            ollama_url=ollama_url,
            model=primary_model,
            system_prompt=system_prompt,
            user_payload=user_payload,
            schema=schema,
            keep_alive=keep_alive,
        )
        log.info("[%s] Primary model %s completed in %.1fs", job_name, primary_model, elapsed)
        return parsed, primary_model, False, elapsed
    except Exception as exc:
        log.error("[%s] Primary model %s failed (%s); falling back to %s", job_name, primary_model, exc, fallback_model)
        unload_ollama_model(ollama_url, primary_model)
        touched_models.add(fallback_model)
        parsed, elapsed = _ollama_chat_stream(
            ollama_url=ollama_url,
            model=fallback_model,
            system_prompt=system_prompt,
            user_payload=user_payload,
            schema=schema,
            keep_alive=keep_alive,
        )
        log.info("[%s] Fallback model %s completed in %.1fs", job_name, fallback_model, elapsed)
        return parsed, fallback_model, True, elapsed


JOB1_SYSTEM_PROMPT = (
    "You are a precise Australian meteorologist writing the completed-day station weather log "
    "for Ferny Grove, north-west Brisbane, QLD. "
    "Use ONLY numbers present in the supplied JSON; never invent or extrapolate values. "
    "Return strict JSON matching the schema with: "
    "'headline' (concise single line, max 14 words), "
    "'summary' (2 to 3 crisp sentences summarizing temperature range with times, monthly anomaly, "
    "rainfall, wind, and barometer trend), and "
    "'key_observations' (3 to 4 concise bullet strings highlighting notable wind gusts, "
    "humidity or dewpoint, UV or solar peaks, air quality, or lightning when recorded). "
    "Use Australian spelling (metre, millimetre) and compact metric symbols "
    "(°C, %, hPa, km/h, mm, µg/m³, W/m²). "
    "Plain text only: no markdown, no emojis, no exclamation marks."
)

JOB2_SYSTEM_PROMPT = (
    "You are an experienced Australian meteorologist writing a whole-day local narrative forecast "
    "for Ferny Grove, north-west Brisbane, QLD. "
    "Use ONLY numbers, warnings, and conditions present in the supplied JSON; never invent facts. "
    "Return strict JSON matching the schema with: "
    "'headline' (concise single line, max 14 words) and "
    "'commentary' (2 to 3 cohesive chronological paragraphs totaling roughly 170 to 230 words, "
    "separated by blank lines '\\n\\n'). "
    "Flow naturally from early morning through mid-morning, midday, afternoon, evening, and overnight "
    "without any headings, bullet lists, or rigid period labels such as 'Early Morning:'. "
    "You MUST explicitly tie the 3h, 24h, and 72h barometric deltas to expected weather behaviour, "
    "explicitly state the forecast daytime peak temperature from daily_summary.high_c, "
    "explicitly state the UV sun-protection window, and mention any active BOM warning if present "
    "(or note that no active warnings apply if warnings are empty). "
    "Use Australian spelling (metre, millimetre) and compact metric symbols "
    "(°C, %, hPa, km/h, mm, µg/m³, W/m²). "
    "Plain text only: no markdown, no emojis, no exclamation marks."
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run WeatherWall sequential Ollama briefings.")
    parser.add_argument("--date", help="Target forecast date YYYY-MM-DD (default: today AEST)")
    parser.add_argument("--primary-model", default=DEFAULT_PRIMARY_MODEL)
    parser.add_argument("--fallback-model", default=DEFAULT_FALLBACK_MODEL)
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--weatherwall-url", default=DEFAULT_WEATHERWALL_URL)
    parser.add_argument("--job1-only", action="store_true")
    parser.add_argument("--job2-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Fetch inputs only; skip Ollama and DB writes")
    args = parser.parse_args()

    load_dotenv()
    target_forecast_date = (
        date.fromisoformat(args.date) if args.date else datetime.now(AEST).date()
    )
    completed_log_date = target_forecast_date - timedelta(days=1)

    log.info(
        "Starting briefings run: completed_log=%s, forecast_target=%s, dry_run=%s",
        completed_log_date.isoformat(),
        target_forecast_date.isoformat(),
        args.dry_run,
    )

    conn = connect_weewx_mysql()
    try:
        day_metrics = fetch_completed_day_metrics(conn, completed_log_date)
        live_telemetry = fetch_live_and_deltas(conn)
    finally:
        conn.close()

    local_ctx = fetch_local_weatherwall_context(args.weatherwall_url)
    open_meteo = fetch_open_meteo_periods(target_forecast_date)

    if args.dry_run:
        print("=== JOB 1 INPUT (COMPLETED DAY METRICS) ===")
        print(json.dumps(day_metrics, indent=2, ensure_ascii=False))
        print("\n=== JOB 2 INPUT (LIVE + DELTAS + OPEN-METEO + LOCAL CONTEXT) ===")
        print(
            json.dumps(
                {
                    "live_telemetry": live_telemetry,
                    "open_meteo": open_meteo,
                    "local_context_keys": {
                        k: (type(v).__name__, len(v) if hasattr(v, "__len__") else None)
                        for k, v in local_ctx.items()
                    },
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    touched_models: set[str] = set()
    job1_recap: dict[str, Any] = {"metrics": day_metrics}

    try:
        if not args.job2_only:
            keep_after_j1: str | int = 0 if args.job1_only else "5m"
            j1_out, j1_model, j1_fb, j1_sec = run_with_fallback(
                job_name="Job1-WeatherLog",
                ollama_url=args.ollama_url,
                primary_model=args.primary_model,
                fallback_model=args.fallback_model,
                system_prompt=JOB1_SYSTEM_PROMPT,
                user_payload=day_metrics,
                schema=JOB1_SCHEMA,
                keep_alive=keep_after_j1,
                touched_models=touched_models,
            )
            headline = _clean_prose(j1_out["headline"])
            summary = _clean_prose(j1_out["summary"])
            observations = [_clean_prose(x) for x in j1_out["key_observations"] if str(x).strip()]

            saved_log = bdb.upsert_weather_log(
                log_date=completed_log_date,
                headline=headline,
                summary=summary,
                key_observations=observations,
                metrics=day_metrics,
                model_name=j1_model,
                fallback_used=j1_fb,
                generation_seconds=j1_sec,
            )
            job1_recap = {
                "date": saved_log["log_date"],
                "headline": saved_log["headline"],
                "summary": saved_log["summary"],
                "metrics": day_metrics,
            }
            log.info("[Job1-WeatherLog] Saved %s (%s)", saved_log["log_date"], j1_model)

        if not args.job1_only:
            job2_payload = {
                "station": "Ferny Grove, Brisbane, QLD (85 m elevation)",
                "previous_day_recap": job1_recap,
                "live_telemetry_and_deltas": live_telemetry,
                "local_weatherwall_context": local_ctx,
                "open_meteo_forecast": open_meteo,
            }
            j2_out, j2_model, j2_fb, j2_sec = run_with_fallback(
                job_name="Job2-ForecastCommentary",
                ollama_url=args.ollama_url,
                primary_model=args.primary_model,
                fallback_model=args.fallback_model,
                system_prompt=JOB2_SYSTEM_PROMPT,
                user_payload=job2_payload,
                schema=JOB2_SCHEMA,
                keep_alive=0,
                touched_models=touched_models,
            )
            fc_headline = _clean_prose(j2_out["headline"])
            fc_commentary = _clean_prose(j2_out["commentary"])

            saved_fc = bdb.upsert_daily_forecast(
                forecast_date=target_forecast_date,
                headline=fc_headline,
                commentary=fc_commentary,
                inputs=job2_payload,
                model_name=j2_model,
                fallback_used=j2_fb,
                generation_seconds=j2_sec,
            )
            log.info(
                "[Job2-ForecastCommentary] Saved %s | title=%s",
                saved_fc["forecast_date"],
                saved_fc["title"],
            )
    finally:
        for model_name in sorted(touched_models):
            unload_ollama_model(args.ollama_url, model_name)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
