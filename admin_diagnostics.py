"""Allowlisted /tmp cache inspector/flusher and sanitized runtime config collector for /home/admin."""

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

    # Dynamically surface remaining safe tuning vars from .env (AGL_*, SOLAR_*, OUTTEMP_*, etc.)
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
    }


if __name__ == "__main__":
    print(json.dumps(get_diagnostics_snapshot(), indent=2))