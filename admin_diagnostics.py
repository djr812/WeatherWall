"""Allowlisted /tmp cache inspector/flusher, sanitized config, and raw inverter/sensor diagnostics for /home/admin."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_FILE = BASE_DIR / ".env"
CACHE_DIR = Path("/tmp")
BRISBANE_TZ = ZoneInfo("Australia/Brisbane")

load_dotenv(ENV_FILE)

import hk1000_watchdog
import home_auth
from poll_hk1000 import connect_db

WORK_MODE_LABELS: dict[int, str] = {
    0: "Wait / Standby",
    1: "Normal (Generating)",
    2: "Fault",
    3: "Permanent Fault",
    4: "Check",
    5: "Off-Grid / Standby",
}

GRID_CURTAIL_WARN_V = 253.0

CACHE_SPECS: tuple[dict[str, Any], ...] = (
    {
        "key": "condition",
        "label": "Current Conditions (WeatherAPI)",
        "group": "Public Weather",
        "pattern": "weatherwall_condition.json",
        "ttl_env": None,
        "default_ttl": 600,
        "ts_keys": ("_ts", "fetched_epoch"),
        "daily_rollover": False,
    },
    {
        "key": "forecast",
        "label": "7-Day & 24h Forecast (Open-Meteo)",
        "group": "Public Weather",
        "pattern": "weatherwall_forecast_cache.json",
        "ttl_env": "FORECAST_CACHE_TTL",
        "default_ttl": 1800,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "capitals",
        "label": "Australian Capital Cities",
        "group": "Public Weather",
        "pattern": "weatherwall_capitals_cache.json",
        "ttl_env": "CAPITALS_CACHE_TTL",
        "default_ttl": 900,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "rain",
        "label": "Rain Totals & Streaks",
        "group": "Public Weather",
        "pattern": "weatherwall_rain_cache.json",
        "ttl_env": "RAIN_CACHE_TTL",
        "default_ttl": 300,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "on_this_day",
        "label": "On This Day History",
        "group": "Public Weather",
        "pattern": "weatherwall_on_this_day_cache.json",
        "ttl_env": "ON_THIS_DAY_CACHE_TTL",
        "default_ttl": 300,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "climate_matrix",
        "label": "Climate Matrix",
        "group": "Public Weather",
        "pattern": "weatherwall_climate_matrix_cache.json",
        "ttl_env": "CLIMATE_MATRIX_CACHE_TTL",
        "default_ttl": 900,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "pressure_tracker",
        "label": "Barometric Pressure Tracker",
        "group": "Public Weather",
        "pattern": "weatherwall_pressure_tracker_cache.json",
        "ttl_env": "PRESSURE_TRACKER_CACHE_TTL",
        "default_ttl": 300,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "records",
        "label": "Station Records (All / Year / Month)",
        "group": "Public Weather",
        "pattern": "weatherwall_records_*_cache.json",
        "ttl_env": "RECORDS_CACHE_TTL",
        "default_ttl": 600,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "warnings",
        "label": "BOM Queensland Warnings",
        "group": "Hazards & Local",
        "pattern": "weatherwall_warnings_cache.json",
        "ttl_env": "WARNINGS_CACHE_TTL",
        "default_ttl": 600,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "creek",
        "label": "Local Creek Level",
        "group": "Hazards & Local",
        "pattern": "weatherwall_creek_cache.json",
        "ttl_env": "CREEK_CACHE_TTL",
        "default_ttl": 600,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "creek_meta",
        "label": "Creek Gauge Metadata",
        "group": "Hazards & Local",
        "pattern": "weatherwall_creek_meta_cache.json",
        "ttl_env": None,
        "default_ttl": 86400,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "fire",
        "label": "Fire Danger Rating",
        "group": "Hazards & Local",
        "pattern": "weatherwall_fire_cache.json",
        "ttl_env": "FIRE_CACHE_TTL",
        "default_ttl": 600,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "storm_event",
        "label": "Storm Event Detector",
        "group": "Hazards & Local",
        "pattern": "weatherwall_storm_event_cache.json",
        "ttl_env": "STORM_EVENT_CACHE_TTL",
        "default_ttl": 60,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "lightning",
        "label": "Lightning Strikes",
        "group": "Hazards & Local",
        "pattern": "weatherwall_lightning_cache.json",
        "ttl_env": "LIGHTNING_CACHE_TTL",
        "default_ttl": 60,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "corridor_cams",
        "label": "Corridor Traffic Cameras (JPG)",
        "group": "Hazards & Local",
        "pattern": "weatherwall_corridor_cam_*.jpg",
        "ttl_env": None,
        "default_ttl": 30,
        "ts_keys": (),
        "daily_rollover": False,
    },
    {
        "key": "og_share_card",
        "label": "Open Graph Share Card (JPG)",
        "group": "Public Weather",
        "pattern": "weatherwall_og_current_cache.jpg",
        "ttl_env": "OG_CARD_CACHE_TTL",
        "default_ttl": 300,
        "ts_keys": (),
        "daily_rollover": False,
    },
    {
        "key": "solar_ledger",
        "label": "Solar Daily Ledger",
        "group": "Home Energy & Solar",
        "pattern": "weatherwall_solar_ledger_cache.json",
        "ttl_env": "SOLAR_LEDGER_CACHE_TTL",
        "default_ttl": 300,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "solar_forecast",
        "label": "Solar PV Forecast",
        "group": "Home Energy & Solar",
        "pattern": "weatherwall_solar_forecast_cache.json",
        "ttl_env": "SOLAR_FORECAST_CACHE_TTL",
        "default_ttl": 1800,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": False,
    },
    {
        "key": "energy_prior_savings",
        "label": "Prior Solar Savings Totals",
        "group": "Home Energy & Solar",
        "pattern": "weatherwall_energy_prior_savings_cache.json",
        "ttl_env": None,
        "default_ttl": None,
        "ts_keys": ("fetched_epoch",),
        "daily_rollover": True,
    },
    {
        "key": "battery_series",
        "label": "Battery Replay 1-Min Series",
        "group": "Home Energy & Solar",
        "pattern": "weatherwall_battery_series_cache.json",
        "ttl_env": None,
        "default_ttl": None,
        "ts_keys": ("built_ts",),
        "daily_rollover": True,
    },
    {
        "key": "battery_sim",
        "label": "Battery Simulator Default Payload",
        "group": "Home Energy & Solar",
        "pattern": "weatherwall_battery_sim_cache.json",
        "ttl_env": "BATTERY_SIM_CACHE_TTL",
        "default_ttl": 1800,
        "ts_keys": ("_cache_ts",),
        "daily_rollover": False,
    },
)

_CACHE_SPEC_BY_KEY = {spec["key"]: spec for spec in CACHE_SPECS}

_SAFE_DYNAMIC_PREFIXES = (
    "AGL_",
    "SOLAR_",
    "OUTTEMP_",
    "BARO_",
    "BAROMETER_",
    "HOUSE_",
    "FRONIUS_",
    "GOODWE_",
    "HWS_",
)

_SECRET_SUBSTRINGS = (
    "PASS",
    "PWD",
    "SECRET",
    "TOKEN",
    "KEY",
    "API",
    "AUTH",
    "USER",
    "CRED",
    "COOKIE",
    "URL",
    "URI",
    "WEBHOOK",
    "SMTP",
    "EMAIL",
    "MAIL",
    "PRIVATE",
    "CERT",
    "SALT",
    "HASH",
    "SERIAL",
    "_SN",
    "MAC",
    "HOST",
    "PORT",
    "IP",
    "DB_",
)


def _fmt_ts(ts: int | float | None) -> str:
    if not ts:
        return "--"
    dt = datetime.fromtimestamp(float(ts), BRISBANE_TZ)
    hour12 = dt.hour % 12 or 12
    period = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%d %b %Y')}, {hour12}:{dt.minute:02d}:{dt.second:02d} {period}"


def _fmt_clock(ts: int | float | None) -> str:
    if not ts:
        return "--"
    dt = datetime.fromtimestamp(float(ts), BRISBANE_TZ)
    hour12 = dt.hour % 12 or 12
    period = "AM" if dt.hour < 12 else "PM"
    return f"{hour12}:{dt.minute:02d} {period}"


def _fmt_duration(seconds: int | float | None) -> str:
    if seconds is None:
        return "--"
    secs = max(0, int(round(seconds)))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _fmt_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024.0:.1f} KB"
    return f"{num_bytes / (1024.0 * 1024.0):.2f} MB"


def _to_celsius(val: Any, us_units: Any) -> float | None:
    if val is None:
        return None
    num = float(val)
    if us_units == 1:
        return (num - 32.0) * 5.0 / 9.0
    return num


def _parse_brisbane_date(raw: str | None) -> tuple[str | None, int | None]:
    clean = (raw or "").strip()
    if not clean:
        return None, None
    try:
        dt = datetime.strptime(clean, "%Y-%m-%d").replace(tzinfo=BRISBANE_TZ)
        return dt.strftime("%Y-%m-%d"), int(dt.timestamp())
    except ValueError:
        return None, None


def _parse_int_set(raw: str | None) -> set[int]:
    out: set[int] = set()
    for part in (raw or "").split(","):
        item = part.strip()
        if item.isdigit():
            out.add(int(item))
    return out


def _is_standby_warning_suppressed(
    warning_code: int,
    error_codes: int,
    work_mode: int | None,
    ppv_w: int | None,
    ignored_codes: set[int],
    max_pv_w: int,
) -> bool:
    if error_codes:
        return False
    if not warning_code or warning_code not in ignored_codes:
        return False
    if work_mode is not None and work_mode not in (0, 1, 5):
        return False
    return (ppv_w or 0) <= max_pv_w


def _resolve_ttl_sec(spec: dict[str, Any]) -> int | None:
    if spec.get("daily_rollover"):
        return None
    env_key = spec.get("ttl_env")
    default_ttl = spec.get("default_ttl")
    if env_key:
        raw = os.getenv(env_key)
        if raw is not None and raw.strip():
            try:
                return max(1, int(raw.strip()))
            except ValueError:
                pass
    return int(default_ttl) if default_ttl is not None else None


def _matching_cache_files(pattern: str) -> list[Path]:
    base_dir = CACHE_DIR.resolve()
    matched: list[Path] = []
    if not base_dir.is_dir():
        return matched
    for candidate in sorted(base_dir.glob(pattern)):
        try:
            resolved = candidate.resolve()
            if resolved.parent != base_dir:
                continue
            if not resolved.name.startswith("weatherwall_"):
                continue
            if resolved.is_file():
                matched.append(resolved)
        except OSError:
            continue
    return matched


def _extract_file_ts(path: Path, ts_keys: tuple[str, ...]) -> float:
    mtime = path.stat().st_mtime
    if ts_keys and path.suffix == ".json":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for key in ts_keys:
                    val = data.get(key)
                    if isinstance(val, (int, float)) and val > 0:
                        return float(val)
        except Exception:
            pass
    return mtime


def inspect_caches() -> dict[str, Any]:
    now_ts = time.time()
    now_dt = datetime.fromtimestamp(now_ts, BRISBANE_TZ)
    next_midnight = (now_dt + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    next_midnight_ts = next_midnight.timestamp()

    items: list[dict[str, Any]] = []
    present_count = 0
    fresh_count = 0
    expired_count = 0
    missing_count = 0
    total_files = 0
    total_bytes = 0

    for spec in CACHE_SPECS:
        files = _matching_cache_files(spec["pattern"])
        ttl_sec = _resolve_ttl_sec(spec)
        daily_rollover = bool(spec.get("daily_rollover"))
        ttl_text = "Daily (AEST)" if daily_rollover else _fmt_duration(ttl_sec)

        if not files:
            missing_count += 1
            items.append(
                {
                    "key": spec["key"],
                    "label": spec["label"],
                    "group": spec["group"],
                    "pattern": spec["pattern"],
                    "exists": False,
                    "status": "missing",
                    "file_count": 0,
                    "files": [],
                    "size_bytes": 0,
                    "size_text": "0 B",
                    "updated_ts": None,
                    "updated_time": "--",
                    "age_sec": None,
                    "age_text": "--",
                    "ttl_sec": ttl_sec,
                    "ttl_text": ttl_text,
                    "remaining_sec": None,
                    "remaining_text": "--",
                }
            )
            continue

        present_count += 1
        size_bytes = sum(p.stat().st_size for p in files)
        total_files += len(files)
        total_bytes += size_bytes

        timestamps = [_extract_file_ts(p, spec["ts_keys"]) for p in files]
        newest_ts = max(timestamps)
        age_sec = max(0.0, now_ts - newest_ts)

        if daily_rollover:
            file_date = datetime.fromtimestamp(newest_ts, BRISBANE_TZ).date()
            if file_date == now_dt.date():
                status_key = "fresh"
                rem_sec = max(0.0, next_midnight_ts - now_ts)
                rem_text = _fmt_duration(rem_sec)
            else:
                status_key = "expired"
                rem_sec = 0.0
                rem_text = "Expired"
        elif ttl_sec is not None:
            rem_sec = ttl_sec - age_sec
            if rem_sec > 0:
                status_key = "fresh"
                rem_text = _fmt_duration(rem_sec)
            else:
                status_key = "expired"
                rem_sec = 0.0
                rem_text = "Expired"
        else:
            status_key = "fresh"
            rem_sec = None
            rem_text = "--"

        if status_key == "fresh":
            fresh_count += 1
        else:
            expired_count += 1

        items.append(
            {
                "key": spec["key"],
                "label": spec["label"],
                "group": spec["group"],
                "pattern": spec["pattern"],
                "exists": True,
                "status": status_key,
                "file_count": len(files),
                "files": [p.name for p in files],
                "size_bytes": size_bytes,
                "size_text": _fmt_bytes(size_bytes),
                "updated_ts": int(newest_ts),
                "updated_time": _fmt_ts(newest_ts),
                "age_sec": int(round(age_sec)),
                "age_text": _fmt_duration(age_sec),
                "ttl_sec": ttl_sec,
                "ttl_text": ttl_text,
                "remaining_sec": int(round(rem_sec)) if rem_sec is not None else None,
                "remaining_text": rem_text,
            }
        )

    return {
        "total_specs": len(CACHE_SPECS),
        "present_count": present_count,
        "fresh_count": fresh_count,
        "expired_count": expired_count,
        "missing_count": missing_count,
        "total_files": total_files,
        "total_size_bytes": total_bytes,
        "total_size_text": _fmt_bytes(total_bytes),
        "items": items,
    }


def flush_cache(cache_key: str) -> dict[str, Any] | None:
    """Delete allowlisted /tmp/weatherwall_* cache file(s) for a single key or 'all'."""
    clean_key = (cache_key or "").strip().lower()
    if clean_key == "all":
        specs = CACHE_SPECS
    elif clean_key in _CACHE_SPEC_BY_KEY:
        specs = (_CACHE_SPEC_BY_KEY[clean_key],)
    else:
        return None

    removed_files: list[str] = []
    errors: list[str] = []

    for spec in specs:
        for path in _matching_cache_files(spec["pattern"]):
            try:
                path.unlink(missing_ok=True)
                removed_files.append(path.name)
            except OSError as exc:
                errors.append(f"{path.name}: {exc}")

    return {
        "key": clean_key,
        "removed_count": len(removed_files),
        "removed_files": removed_files,
        "errors": errors,
    }


def get_inverter_diagnostics() -> dict[str, Any]:
    """Inspect raw GoodWe work_mode, warning_code, error_codes, 24h grid/thermal peaks, and 7d code windows."""
    now_ts = int(time.time())
    ignored_codes = _parse_int_set(os.getenv("SOLAR_IGNORE_STANDBY_WARNINGS", "122,123,129"))
    try:
        max_pv_w = max(0, int(os.getenv("SOLAR_IGNORE_WARN_MAX_PV_W", "60")))
    except ValueError:
        max_pv_w = 60

    suppression_cfg = {
        "ignored_codes": sorted(ignored_codes),
        "max_pv_w": max_pv_w,
    }

    try:
        conn = connect_db()
    except Exception as exc:
        return {
            "has_data": False,
            "error": f"DB connect error: {exc}",
            "suppression": suppression_cfg,
            "latest": None,
            "summary_24h": None,
            "events_7d": [],
            "events_7d_summary": {
                "total_rows": 0,
                "suppressed_rows": 0,
                "active_rows": 0,
                "window_count": 0,
            },
        }

    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT dateTime, ppv1_w, vpv1_v, ipv1_a, ppv2_w, vpv2_v, ipv2_a,
                   ppv_w, ac_w, vgrid_v, igrid_a, fgrid_hz, e_day_kwh, e_total_kwh,
                   temp_c, temp_air_c, work_mode, error_codes, warning_code, rssi
            FROM solar_archive
            ORDER BY dateTime DESC
            LIMIT 1
            """
        )
        row = cur.fetchone()
        if not row:
            return {
                "has_data": False,
                "error": "No rows in solar_archive",
                "suppression": suppression_cfg,
                "latest": None,
                "summary_24h": None,
                "events_7d": [],
                "events_7d_summary": {
                    "total_rows": 0,
                    "suppressed_rows": 0,
                    "active_rows": 0,
                    "window_count": 0,
                },
            }

        (
            dt_ts, ppv1_w, vpv1_v, ipv1_a, ppv2_w, vpv2_v, ipv2_a,
            ppv_w, ac_w, vgrid_v, igrid_a, fgrid_hz, e_day_kwh, e_total_kwh,
            temp_c, temp_air_c, work_mode, error_codes, warning_code, rssi,
        ) = row

        wm_int = int(work_mode) if work_mode is not None else None
        warn_int = int(warning_code or 0)
        err_int = int(error_codes or 0)
        ppv_int = int(ppv_w or 0)
        suppressed_now = _is_standby_warning_suppressed(
            warn_int, err_int, wm_int, ppv_int, ignored_codes, max_pv_w
        )

        if err_int != 0 or wm_int in (2, 3):
            raw_status = "crit"
            raw_label = f"Error {err_int}" if err_int else WORK_MODE_LABELS.get(wm_int or -1, f"Mode {wm_int}")
        elif warn_int != 0 and not suppressed_now:
            raw_status = "warn"
            raw_label = f"Warning {warn_int}"
        elif warn_int != 0 and suppressed_now:
            raw_status = "dc"
            raw_label = f"Suppressed {warn_int}"
        else:
            raw_status = "ok"
            raw_label = "Clean"

        latest = {
            "ts": int(dt_ts),
            "time": _fmt_ts(dt_ts),
            "age_min": round(max(0.0, (now_ts - int(dt_ts)) / 60.0), 1),
            "work_mode": wm_int,
            "work_mode_label": WORK_MODE_LABELS.get(wm_int, f"Mode {wm_int}") if wm_int is not None else "Unknown",
            "warning_code": warn_int,
            "error_codes": err_int,
            "suppressed_standby": suppressed_now,
            "raw_status": raw_status,
            "raw_label": raw_label,
            "ppv_w": ppv_int,
            "ppv1_w": int(ppv1_w or 0),
            "vpv1_v": round(float(vpv1_v), 1) if vpv1_v is not None else None,
            "ipv1_a": round(float(ipv1_a), 1) if ipv1_a is not None else None,
            "ppv2_w": int(ppv2_w or 0),
            "vpv2_v": round(float(vpv2_v), 1) if vpv2_v is not None else None,
            "ipv2_a": round(float(ipv2_a), 1) if ipv2_a is not None else None,
            "ac_w": int(ac_w or 0),
            "vgrid_v": round(float(vgrid_v), 1) if vgrid_v is not None else None,
            "igrid_a": round(float(igrid_a), 1) if igrid_a is not None else None,
            "fgrid_hz": round(float(fgrid_hz), 2) if fgrid_hz is not None else None,
            "e_day_kwh": round(float(e_day_kwh), 2) if e_day_kwh is not None else None,
            "e_total_kwh": round(float(e_total_kwh), 1) if e_total_kwh is not None else None,
            "temp_c": round(float(temp_c), 1) if temp_c is not None else None,
            "temp_air_c": round(float(temp_air_c), 1) if temp_air_c is not None else None,
            "rssi": int(rssi) if rssi is not None else None,
        }

        since_24h = now_ts - 86400
        cur.execute(
            """
            SELECT MAX(vgrid_v), MIN(NULLIF(vgrid_v, 0)),
                   SUM(CASE WHEN vgrid_v >= %s THEN 1 ELSE 0 END),
                   MAX(temp_c), MAX(temp_air_c), MIN(rssi), COUNT(*)
            FROM solar_archive
            WHERE dateTime >= %s
            """,
            (GRID_CURTAIL_WARN_V, since_24h),
        )
        s24 = cur.fetchone()
        summary_24h = {
            "max_vgrid_v": round(float(s24[0]), 1) if s24 and s24[0] is not None else None,
            "min_vgrid_v": round(float(s24[1]), 1) if s24 and s24[1] is not None else None,
            "high_vgrid_rows": int(s24[2] or 0) if s24 else 0,
            "max_temp_c": round(float(s24[3]), 1) if s24 and s24[3] is not None else None,
            "max_temp_air_c": round(float(s24[4]), 1) if s24 and s24[4] is not None else None,
            "min_rssi": int(s24[5]) if s24 and s24[5] is not None else None,
            "samples": int(s24[6] or 0) if s24 else 0,
        }

        since_7d = now_ts - (7 * 86400)
        cur.execute(
            """
            SELECT dateTime, work_mode, warning_code, error_codes, ppv_w, ac_w, vgrid_v
            FROM solar_archive
            WHERE dateTime >= %s
              AND (COALESCE(warning_code, 0) != 0 OR COALESCE(error_codes, 0) != 0)
            ORDER BY dateTime ASC
            """,
            (since_7d,),
        )
        nz_rows = cur.fetchall()

        windows: list[dict[str, Any]] = []
        suppressed_rows = 0
        active_rows = 0
        for r_ts, r_wm, r_warn, r_err, r_ppv, r_ac, r_vg in nz_rows:
            ts_i = int(r_ts)
            wm_i = int(r_wm) if r_wm is not None else None
            warn_i = int(r_warn or 0)
            err_i = int(r_err or 0)
            ppv_i = int(r_ppv or 0)
            vg_f = float(r_vg) if r_vg is not None else 0.0
            is_sup = _is_standby_warning_suppressed(
                warn_i, err_i, wm_i, ppv_i, ignored_codes, max_pv_w
            )
            if is_sup:
                suppressed_rows += 1
            else:
                active_rows += 1

            sig = (wm_i, warn_i, err_i, is_sup)
            if (
                windows
                and windows[-1]["_sig"] == sig
                and (ts_i - windows[-1]["end_ts"]) <= 600
            ):
                win = windows[-1]
                win["end_ts"] = ts_i
                win["samples"] += 1
                win["max_ppv_w"] = max(win["max_ppv_w"], ppv_i)
                win["max_vgrid_v"] = max(win["max_vgrid_v"], vg_f)
            else:
                windows.append(
                    {
                        "_sig": sig,
                        "start_ts": ts_i,
                        "end_ts": ts_i,
                        "samples": 1,
                        "work_mode": wm_i,
                        "work_mode_label": WORK_MODE_LABELS.get(wm_i, f"Mode {wm_i}") if wm_i is not None else "Unknown",
                        "warning_code": warn_i,
                        "error_codes": err_i,
                        "suppressed": is_sup,
                        "max_ppv_w": ppv_i,
                        "max_vgrid_v": vg_f,
                    }
                )

        events_7d: list[dict[str, Any]] = []
        for win in reversed(windows[-20:]):
            dur_sec = max(0, win["end_ts"] - win["start_ts"])
            events_7d.append(
                {
                    "start_ts": win["start_ts"],
                    "end_ts": win["end_ts"],
                    "start_time": _fmt_ts(win["start_ts"]),
                    "end_clock": _fmt_clock(win["end_ts"]),
                    "duration_text": _fmt_duration(dur_sec) if dur_sec > 0 else "Single sample",
                    "samples": win["samples"],
                    "work_mode": win["work_mode"],
                    "work_mode_label": win["work_mode_label"],
                    "warning_code": win["warning_code"],
                    "error_codes": win["error_codes"],
                    "suppressed": win["suppressed"],
                    "max_ppv_w": win["max_ppv_w"],
                    "max_vgrid_v": round(win["max_vgrid_v"], 1) if win["max_vgrid_v"] > 0 else None,
                }
            )

        return {
            "has_data": True,
            "error": None,
            "suppression": suppression_cfg,
            "latest": latest,
            "summary_24h": summary_24h,
            "events_7d": events_7d,
            "events_7d_summary": {
                "total_rows": len(nz_rows),
                "suppressed_rows": suppressed_rows,
                "active_rows": active_rows,
                "window_count": len(windows),
            },
        }
    except Exception as exc:
        return {
            "has_data": False,
            "error": str(exc),
            "suppression": suppression_cfg,
            "latest": None,
            "summary_24h": None,
            "events_7d": [],
            "events_7d_summary": {
                "total_rows": 0,
                "suppressed_rows": 0,
                "active_rows": 0,
                "window_count": 0,
            },
        }
    finally:
        cur.close()
        conn.close()


def _query_outtemp_period_stats(
    cur: Any,
    start_ts: int | None,
    end_ts: int,
    label: str,
) -> dict[str, Any]:
    """Compute daily average high/low/swing and extremes in °C over [start_ts, end_ts) in AEST."""
    clauses = ["outTemp IS NOT NULL", "dateTime < %s"]
    params: list[Any] = [int(end_ts)]
    if start_ts is not None:
        clauses.append("dateTime >= %s")
        params.append(int(start_ts))

    where_sql = " AND ".join(clauses)
    temp_expr = "CASE WHEN usUnits = 1 THEN (outTemp - 32.0) * 5.0 / 9.0 ELSE outTemp END"
    cur.execute(
        f"""
        SELECT
            COUNT(*) AS day_count,
            SUM(samples) AS total_samples,
            AVG(day_max) AS avg_high_c,
            AVG(day_min) AS avg_low_c,
            AVG(day_max - day_min) AS avg_swing_c,
            MAX(day_max) AS abs_max_c,
            MIN(day_min) AS abs_min_c
        FROM (
            SELECT
                FLOOR((dateTime + 36000) / 86400) AS aest_day,
                COUNT(*) AS samples,
                MAX({temp_expr}) AS day_max,
                MIN({temp_expr}) AS day_min
            FROM archive
            WHERE {where_sql}
            GROUP BY FLOOR((dateTime + 36000) / 86400)
        ) daily
        """,
        tuple(params),
    )
    row = cur.fetchone()
    day_count = int(row[0] or 0) if row else 0
    return {
        "label": label,
        "days": day_count,
        "samples": int(row[1] or 0) if row else 0,
        "avg_high_c": round(float(row[2]), 1) if row and row[2] is not None else None,
        "avg_low_c": round(float(row[3]), 1) if row and row[3] is not None else None,
        "avg_swing_c": round(float(row[4]), 1) if row and row[4] is not None else None,
        "abs_max_c": round(float(row[5]), 1) if row and row[5] is not None else None,
        "abs_min_c": round(float(row[6]), 1) if row and row[6] is not None else None,
    }


def get_outtemp_diagnostics() -> dict[str, Any]:
    """Inspect outdoor WH32 sensor placement, OUTTEMP_VALID_SINCE cutoff, and 7-day AEST extremes."""
    now_ts = int(time.time())
    now_dt = datetime.fromtimestamp(now_ts, BRISBANE_TZ)
    today_start_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_ts = int(today_start_dt.timestamp())

    valid_since_str, valid_since_ts = _parse_brisbane_date(os.getenv("OUTTEMP_VALID_SINCE"))
    reloc_since_str, reloc_since_ts = _parse_brisbane_date(os.getenv("OUTTEMP_RELOCATED_SINCE"))

    try:
        conn = connect_db()
    except Exception as exc:
        return {
            "has_data": False,
            "error": f"DB connect error: {exc}",
            "valid_since": valid_since_str,
            "relocated_since": reloc_since_str,
            "excluded_rows": 0,
            "latest": None,
            "comparison": None,
            "daily_7d": [],
        }

    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT dateTime, usUnits, outTemp, inTemp, extraTemp1
            FROM archive
            WHERE outTemp IS NOT NULL
            ORDER BY dateTime DESC
            LIMIT 1
            """
        )
        latest_row = cur.fetchone()
        if not latest_row:
            return {
                "has_data": False,
                "error": "No outTemp rows in archive",
                "valid_since": valid_since_str,
                "relocated_since": reloc_since_str,
                "excluded_rows": 0,
                "latest": None,
                "comparison": None,
                "daily_7d": [],
            }

        l_ts, l_units, l_out, l_in, l_ex1 = latest_row
        out_c = _to_celsius(l_out, l_units)
        in_c = _to_celsius(l_in, l_units)
        ex1_c = _to_celsius(l_ex1, l_units)
        delta_ex1 = round(out_c - ex1_c, 1) if (out_c is not None and ex1_c is not None) else None

        latest = {
            "ts": int(l_ts),
            "time": _fmt_ts(l_ts),
            "age_min": round(max(0.0, (now_ts - int(l_ts)) / 60.0), 1),
            "us_units": int(l_units) if l_units is not None else None,
            "out_c": round(out_c, 1) if out_c is not None else None,
            "in_c": round(in_c, 1) if in_c is not None else None,
            "extra1_c": round(ex1_c, 1) if ex1_c is not None else None,
            "delta_extra1_c": delta_ex1,
        }

        excluded_rows = 0
        if valid_since_ts is not None:
            cur.execute(
                "SELECT COUNT(*) FROM archive WHERE dateTime < %s AND outTemp IS NOT NULL",
                (valid_since_ts,),
            )
            cnt_row = cur.fetchone()
            excluded_rows = int(cnt_row[0] or 0) if cnt_row else 0

        # Window comparison: Pre-Move vs Post-Move if OUTTEMP_RELOCATED_SINCE is set, else Prior 14d vs Recent 3d
        if reloc_since_ts is not None:
            pre_start = reloc_since_ts - (14 * 86400)
            if valid_since_ts is not None:
                pre_start = max(pre_start, valid_since_ts)
            baseline_stats = _query_outtemp_period_stats(
                cur, pre_start, reloc_since_ts, f"Pre-Move (14d before {reloc_since_str})"
            )
            current_stats = _query_outtemp_period_stats(
                cur, reloc_since_ts, now_ts + 1, f"Post-Move (since {reloc_since_str})"
            )
            cmp_mode = "relocation"
        else:
            prior_start = today_start_ts - (17 * 86400)
            prior_end = today_start_ts - (3 * 86400)
            if valid_since_ts is not None:
                prior_start = max(prior_start, valid_since_ts)
            baseline_stats = _query_outtemp_period_stats(
                cur, prior_start, prior_end, "Prior 14d Baseline"
            )
            current_stats = _query_outtemp_period_stats(
                cur, today_start_ts - (3 * 86400), now_ts + 1, "Recent (Last 3d + Today)"
            )
            cmp_mode = "rolling"

        high_diff = (
            round(current_stats["avg_high_c"] - baseline_stats["avg_high_c"], 1)
            if current_stats["avg_high_c"] is not None and baseline_stats["avg_high_c"] is not None
            else None
        )
        swing_diff = (
            round(current_stats["avg_swing_c"] - baseline_stats["avg_swing_c"], 1)
            if current_stats["avg_swing_c"] is not None and baseline_stats["avg_swing_c"] is not None
            else None
        )
        comparison = {
            "mode": cmp_mode,
            "baseline": baseline_stats,
            "current": current_stats,
            "avg_high_diff_c": high_diff,
            "avg_swing_diff_c": swing_diff,
        }

        # 7-day AEST daily breakdown with exact peak/low clock times
        seven_days_start = today_start_ts - (6 * 86400)
        cur.execute(
            """
            SELECT dateTime, usUnits, outTemp, extraTemp1
            FROM archive
            WHERE dateTime >= %s AND outTemp IS NOT NULL
            ORDER BY dateTime ASC
            """,
            (seven_days_start,),
        )
        raw_7d = cur.fetchall()

        today_str = today_start_dt.strftime("%Y-%m-%d")
        days_map: dict[str, dict[str, Any]] = {}
        for r_ts, r_units, r_out, r_ex1 in raw_7d:
            tc = _to_celsius(r_out, r_units)
            if tc is None:
                continue
            ex1c = _to_celsius(r_ex1, r_units)
            dt_obj = datetime.fromtimestamp(int(r_ts), BRISBANE_TZ)
            d_key = dt_obj.strftime("%Y-%m-%d")
            bucket = days_map.get(d_key)
            if bucket is None:
                bucket = {
                    "date": d_key,
                    "label": f"{dt_obj.strftime('%d %b')}{' (Today)' if d_key == today_str else ''}",
                    "is_today": d_key == today_str,
                    "samples": 0,
                    "sum_c": 0.0,
                    "min_c": tc,
                    "min_ts": int(r_ts),
                    "max_c": tc,
                    "max_ts": int(r_ts),
                    "delta_sum": 0.0,
                    "delta_cnt": 0,
                }
                days_map[d_key] = bucket

            bucket["samples"] += 1
            bucket["sum_c"] += tc
            if tc < bucket["min_c"]:
                bucket["min_c"] = tc
                bucket["min_ts"] = int(r_ts)
            if tc > bucket["max_c"]:
                bucket["max_c"] = tc
                bucket["max_ts"] = int(r_ts)
            if ex1c is not None:
                bucket["delta_sum"] += tc - ex1c
                bucket["delta_cnt"] += 1

        daily_7d: list[dict[str, Any]] = []
        for d_key in sorted(days_map.keys(), reverse=True):
            b = days_map[d_key]
            period_tag = "valid"
            if reloc_since_str:
                period_tag = "post_move" if d_key >= reloc_since_str else "pre_move"
            elif valid_since_str and d_key < valid_since_str:
                period_tag = "excluded"

            daily_7d.append(
                {
                    "date": b["date"],
                    "label": b["label"],
                    "is_today": b["is_today"],
                    "period": period_tag,
                    "samples": b["samples"],
                    "min_c": round(b["min_c"], 1),
                    "min_time": _fmt_clock(b["min_ts"]),
                    "max_c": round(b["max_c"], 1),
                    "max_time": _fmt_clock(b["max_ts"]),
                    "swing_c": round(b["max_c"] - b["min_c"], 1),
                    "avg_c": round(b["sum_c"] / b["samples"], 1),
                    "avg_delta_extra1_c": (
                        round(b["delta_sum"] / b["delta_cnt"], 1) if b["delta_cnt"] > 0 else None
                    ),
                }
            )

        return {
            "has_data": True,
            "error": None,
            "valid_since": valid_since_str,
            "relocated_since": reloc_since_str,
            "excluded_rows": excluded_rows,
            "latest": latest,
            "comparison": comparison,
            "daily_7d": daily_7d,
        }
    except Exception as exc:
        return {
            "has_data": False,
            "error": str(exc),
            "valid_since": valid_since_str,
            "relocated_since": reloc_since_str,
            "excluded_rows": 0,
            "latest": None,
            "comparison": None,
            "daily_7d": [],
        }
    finally:
        cur.close()
        conn.close()


def _is_safe_dynamic_key(env_key: str) -> bool:
    upper = env_key.upper()
    if not upper.startswith(_SAFE_DYNAMIC_PREFIXES):
        return False
    return not any(token in upper for token in _SECRET_SUBSTRINGS)


def _env_entry(
    key: str,
    label: str,
    default_val: Any,
    env_file_keys: set[str],
    unit: str = "",
) -> dict[str, str]:
    raw = os.getenv(key)
    if raw is not None and raw.strip() != "":
        val_str = raw.strip()
        source = "env" if key in env_file_keys or key in os.environ else "default"
    else:
        val_str = str(default_val)
        source = "default"
    display_val = f"{val_str} {unit}".strip() if unit and val_str != "--" else val_str
    return {
        "key": key,
        "label": label,
        "value": display_val,
        "source": source,
    }


def get_sanitized_config() -> dict[str, Any]:
    """Return strictly non-secret active configuration grouped by subsystem."""
    try:
        env_file_map = dotenv_values(ENV_FILE) if ENV_FILE.is_file() else {}
    except Exception:
        env_file_map = {}
    env_file_keys = {str(k) for k in env_file_map.keys() if k}

    seen_keys: set[str] = set()

    def _track(entry: dict[str, str]) -> dict[str, str]:
        seen_keys.add(entry["key"])
        return entry

    wd_cfg = hk1000_watchdog._load_config()

    station_items = [
        _track(_env_entry("TIMEZONE", "Station Timezone", "Australia/Brisbane", env_file_keys)),
        _track(_env_entry("STATION_LAT", "Station Latitude", "-27.4028", env_file_keys)),
        _track(_env_entry("STATION_LON", "Station Longitude", "152.9282", env_file_keys)),
        _track(_env_entry("OUTTEMP_VALID_SINCE", "Outdoor Temp Valid Since", "--", env_file_keys)),
        _track(_env_entry("OUTTEMP_RELOCATED_SINCE", "Outdoor Temp Relocated Since", "--", env_file_keys)),
    ]

    watchdog_items = [
        _track({
            "key": "AGL_USAGE_RATE_C",
            "label": "AGL T11 Usage Rate",
            "value": f"{wd_cfg['usage_rate_c']:.2f} c/kWh",
            "source": "env" if "AGL_USAGE_RATE_C" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_PUSH_W",
            "label": "Deficit Trigger Power",
            "value": f"{int(wd_cfg['deficit_push_w'])} W",
            "source": "env" if "AGL_DEFICIT_PUSH_W" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_PUSH_MIN",
            "label": "Deficit Trigger Hold",
            "value": f"{wd_cfg['deficit_push_min']} min",
            "source": "env" if "AGL_DEFICIT_PUSH_MIN" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_CLEAR_W",
            "label": "Deficit Clear Power",
            "value": f"{int(wd_cfg['deficit_clear_w'])} W",
            "source": "env" if "AGL_DEFICIT_CLEAR_W" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_CLEAR_MIN",
            "label": "Deficit Recovery Hold",
            "value": f"{wd_cfg['deficit_clear_min']} min",
            "source": "env" if "AGL_DEFICIT_CLEAR_MIN" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_MIN_SOLAR_W",
            "label": "Min Solar for Deficit",
            "value": f"{int(wd_cfg['deficit_min_solar_w'])} W",
            "source": "env" if "AGL_DEFICIT_MIN_SOLAR_W" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_REMIND_MIN",
            "label": "Deficit Reminder Cooldown",
            "value": f"{wd_cfg['deficit_remind_min']} min",
            "source": "env" if "AGL_DEFICIT_REMIND_MIN" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_HWS_OFFSET_W",
            "label": "HWS Load Offset",
            "value": f"+{int(wd_cfg['hws_offset_w'])} W",
            "source": "env" if "AGL_DEFICIT_HWS_OFFSET_W" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_HWS_START",
            "label": "HWS Window Start",
            "value": wd_cfg["hws_start_str"],
            "source": "env" if "AGL_DEFICIT_HWS_START" in env_file_keys else "default",
        }),
        _track({
            "key": "AGL_DEFICIT_HWS_END",
            "label": "HWS Window End",
            "value": wd_cfg["hws_end_str"],
            "source": "env" if "AGL_DEFICIT_HWS_END" in env_file_keys else "default",
        }),
        _track({
            "key": "HK1000_ALERT_REMIND_MIN",
            "label": "Stale Meter Reminder",
            "value": f"{wd_cfg['stale_remind_min']} min",
            "source": "env" if "HK1000_ALERT_REMIND_MIN" in env_file_keys else "default",
        }),
    ]

    tuning_items: list[dict[str, str]] = []
    for env_key in sorted(env_file_keys):
        if env_key in seen_keys:
            continue
        if not _is_safe_dynamic_key(env_key):
            continue
        val = (os.getenv(env_key) or "").strip()
        if not val:
            continue
        pretty_label = env_key.replace("_", " ").title()
        tuning_items.append(
            _track(
                {
                    "key": env_key,
                    "label": pretty_label,
                    "value": val,
                    "source": "env",
                }
            )
        )

    auth_items = [
        _track({
            "key": "HOME_ADMIN_USER",
            "label": "Admin Account Name",
            "value": home_auth.HOME_ADMIN_USER,
            "source": "env" if "HOME_ADMIN_USER" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_SESSION_IDLE_MIN",
            "label": "Session Idle Timeout",
            "value": f"{home_auth.HOME_SESSION_IDLE_MIN} min",
            "source": "env" if "HOME_SESSION_IDLE_MIN" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_SESSION_MAX_HOURS",
            "label": "Max Session Age",
            "value": f"{home_auth.HOME_SESSION_MAX_HOURS} hours",
            "source": "env" if "HOME_SESSION_MAX_HOURS" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_LOGIN_MAX_ATTEMPTS",
            "label": "Max Failed Attempts",
            "value": str(home_auth.HOME_LOGIN_MAX_ATTEMPTS),
            "source": "env" if "HOME_LOGIN_MAX_ATTEMPTS" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_LOGIN_WINDOW_MIN",
            "label": "Rate-Limit Window",
            "value": f"{home_auth.HOME_LOGIN_WINDOW_MIN} min",
            "source": "env" if "HOME_LOGIN_WINDOW_MIN" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_LOGIN_LOCKOUT_MIN",
            "label": "Lockout Duration",
            "value": f"{home_auth.HOME_LOGIN_LOCKOUT_MIN} min",
            "source": "env" if "HOME_LOGIN_LOCKOUT_MIN" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_ADMIN_EXEMPT_CIDRS",
            "label": "Admin Lockout-Exempt CIDRs",
            "value": home_auth.HOME_ADMIN_EXEMPT_CIDRS,
            "source": "env" if "HOME_ADMIN_EXEMPT_CIDRS" in env_file_keys else "default",
        }),
        _track({
            "key": "HOME_AUDIT_RETENTION",
            "label": "Audit Log Retention",
            "value": f"{home_auth.HOME_AUDIT_RETENTION} events",
            "source": "env" if "HOME_AUDIT_RETENTION" in env_file_keys else "default",
        }),
    ]

    ttl_items: list[dict[str, str]] = []
    for spec in CACHE_SPECS:
        env_key = spec.get("ttl_env")
        if not env_key:
            continue
        ttl_sec = _resolve_ttl_sec(spec)
        ttl_items.append(
            _track(
                {
                    "key": env_key,
                    "label": spec["label"],
                    "value": f"{ttl_sec}s ({_fmt_duration(ttl_sec)})",
                    "source": "env" if env_key in env_file_keys else "default",
                }
            )
        )

    groups = [
        {"title": "Station & Data Guards", "items": station_items},
        {"title": "Watchdog & HWS Schedule", "items": watchdog_items},
    ]
    if tuning_items:
        groups.append({"title": "Energy, Solar & Tariff Tuning (.env)", "items": tuning_items})
    groups.extend(
        [
            {"title": "Auth & Rate Limiting", "items": auth_items},
            {"title": "Cache TTLs", "items": ttl_items},
        ]
    )

    total_keys = sum(len(g["items"]) for g in groups)
    return {
        "total_keys": total_keys,
        "groups": groups,
    }


def get_diagnostics_snapshot() -> dict[str, Any]:
    now_ts = int(time.time())
    return {
        "generated_ts": now_ts,
        "generated_time": _fmt_ts(now_ts),
        "caches": inspect_caches(),
        "config": get_sanitized_config(),
        "inverter": get_inverter_diagnostics(),
        "outtemp": get_outtemp_diagnostics(),
    }


if __name__ == "__main__":
    print(json.dumps(get_diagnostics_snapshot(), indent=2))