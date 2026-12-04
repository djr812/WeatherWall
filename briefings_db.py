"""SQLite WAL storage layer for WeatherWall automated Ollama briefings."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

AEST = ZoneInfo("Australia/Brisbane")
DEFAULT_DB_PATH = Path(
    os.environ.get(
        "WEATHER_BRIEFINGS_DB",
        "/home/dave/WeatherWall/weather_briefings.db",
    )
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS weather_logs (
    log_date TEXT PRIMARY KEY,
    headline TEXT NOT NULL,
    summary TEXT NOT NULL,
    key_observations_json TEXT NOT NULL,
    metrics_json TEXT NOT NULL,
    model_name TEXT NOT NULL,
    fallback_used INTEGER NOT NULL DEFAULT 0,
    generation_seconds REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_forecasts (
    forecast_date TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    headline TEXT NOT NULL,
    commentary TEXT NOT NULL,
    inputs_json TEXT NOT NULL,
    model_name TEXT NOT NULL,
    fallback_used INTEGER NOT NULL DEFAULT 0,
    generation_seconds REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def now_aest_iso() -> str:
    """Return current Australia/Brisbane timestamp in ISO-8601 format."""
    return datetime.now(AEST).isoformat(timespec="seconds")


def _coerce_date(value: date | datetime | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def ordinal_suffix(day: int) -> str:
    """Return English ordinal suffix ('st', 'nd', 'rd', 'th') for a day number."""
    if 11 <= (day % 100) <= 13:
        return "th"
    return {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")


def format_ordinal_date(value: date | datetime | str, include_year: bool = False) -> str:
    """Format a date as 'Monday 7th December' (or with year)."""
    d = _coerce_date(value)
    base = f"{d.strftime('%A')} {d.day}{ordinal_suffix(d.day)} {d.strftime('%B')}"
    return f"{base} {d.year}" if include_year else base


def format_forecast_title(model_name: str, forecast_date: date | datetime | str) -> str:
    """Build the required Forecast & Trends card title."""
    date_label = format_ordinal_date(forecast_date, include_year=False)
    return f"The Ollama AI forecast for {date_label} is as follows..."


@contextmanager
def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a WAL-enabled SQLite connection and commit/close cleanly."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | str = DEFAULT_DB_PATH) -> Path:
    """Create the database file and tables if they do not exist."""
    path = Path(db_path)
    with get_connection(path) as conn:
        conn.executescript(SCHEMA_SQL)
    return path


def _row_to_weather_log(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "log_date": row["log_date"],
        "display_date": format_ordinal_date(row["log_date"], include_year=True),
        "headline": row["headline"],
        "summary": row["summary"],
        "key_observations": json.loads(row["key_observations_json"]),
        "metrics": json.loads(row["metrics_json"]),
        "model_name": row["model_name"],
        "fallback_used": bool(row["fallback_used"]),
        "generation_seconds": row["generation_seconds"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_daily_forecast(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "forecast_date": row["forecast_date"],
        "display_date": format_ordinal_date(row["forecast_date"], include_year=True),
        "title": row["title"],
        "headline": row["headline"],
        "commentary": row["commentary"],
        "inputs": json.loads(row["inputs_json"]),
        "model_name": row["model_name"],
        "fallback_used": bool(row["fallback_used"]),
        "generation_seconds": row["generation_seconds"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def upsert_weather_log(
    *,
    log_date: date | datetime | str,
    headline: str,
    summary: str,
    key_observations: list[str],
    metrics: dict[str, Any],
    model_name: str,
    fallback_used: bool = False,
    generation_seconds: float | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Insert or update a completed-day weather log entry."""
    iso_date = _coerce_date(log_date).isoformat()
    ts = now_aest_iso()
    obs_json = json.dumps(key_observations, ensure_ascii=False)
    metrics_json = json.dumps(metrics, ensure_ascii=False)

    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO weather_logs (
                log_date, headline, summary, key_observations_json, metrics_json,
                model_name, fallback_used, generation_seconds, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(log_date) DO UPDATE SET
                headline = excluded.headline,
                summary = excluded.summary,
                key_observations_json = excluded.key_observations_json,
                metrics_json = excluded.metrics_json,
                model_name = excluded.model_name,
                fallback_used = excluded.fallback_used,
                generation_seconds = excluded.generation_seconds,
                updated_at = excluded.updated_at
            """,
            (
                iso_date,
                headline.strip(),
                summary.strip(),
                obs_json,
                metrics_json,
                model_name.strip(),
                int(fallback_used),
                round(generation_seconds, 2) if generation_seconds is not None else None,
                ts,
                ts,
            ),
        )
        row = conn.execute(
            "SELECT * FROM weather_logs WHERE log_date = ?", (iso_date,)
        ).fetchone()
    return _row_to_weather_log(row)


def get_weather_log(
    log_date: date | datetime | str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """Fetch a weather log by ISO date, or the most recent entry when omitted."""
    path = Path(db_path)
    if not path.exists():
        return None
    with get_connection(path) as conn:
        if log_date is None:
            row = conn.execute(
                "SELECT * FROM weather_logs ORDER BY log_date DESC LIMIT 1"
            ).fetchone()
        else:
            iso_date = _coerce_date(log_date).isoformat()
            row = conn.execute(
                "SELECT * FROM weather_logs WHERE log_date = ?", (iso_date,)
            ).fetchone()
    return _row_to_weather_log(row) if row else None


def list_weather_logs(
    limit: int = 30,
    offset: int = 0,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> tuple[list[dict[str, Any]], int]:
    """Return paginated weather logs ordered newest-first plus total row count."""
    path = Path(db_path)
    if not path.exists():
        return [], 0
    with get_connection(path) as conn:
        total = conn.execute("SELECT COUNT(*) FROM weather_logs").fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM weather_logs ORDER BY log_date DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return [_row_to_weather_log(r) for r in rows], int(total)


def upsert_daily_forecast(
    *,
    forecast_date: date | datetime | str,
    headline: str,
    commentary: str,
    inputs: dict[str, Any],
    model_name: str,
    fallback_used: bool = False,
    generation_seconds: float | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Insert or update a whole-day narrative forecast commentary entry."""
    iso_date = _coerce_date(forecast_date).isoformat()
    clean_model = model_name.strip()
    title = format_forecast_title(clean_model, iso_date)
    ts = now_aest_iso()
    inputs_json = json.dumps(inputs, ensure_ascii=False)

    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO daily_forecasts (
                forecast_date, title, headline, commentary, inputs_json,
                model_name, fallback_used, generation_seconds, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(forecast_date) DO UPDATE SET
                title = excluded.title,
                headline = excluded.headline,
                commentary = excluded.commentary,
                inputs_json = excluded.inputs_json,
                model_name = excluded.model_name,
                fallback_used = excluded.fallback_used,
                generation_seconds = excluded.generation_seconds,
                updated_at = excluded.updated_at
            """,
            (
                iso_date,
                title,
                headline.strip(),
                commentary.strip(),
                inputs_json,
                clean_model,
                int(fallback_used),
                round(generation_seconds, 2) if generation_seconds is not None else None,
                ts,
                ts,
            ),
        )
        row = conn.execute(
            "SELECT * FROM daily_forecasts WHERE forecast_date = ?", (iso_date,)
        ).fetchone()
    return _row_to_daily_forecast(row)


def get_daily_forecast(
    forecast_date: date | datetime | str | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """Fetch a forecast by ISO date, or the latest available forecast when omitted."""
    path = Path(db_path)
    if not path.exists():
        return None
    with get_connection(path) as conn:
        if forecast_date is None:
            row = conn.execute(
                "SELECT * FROM daily_forecasts ORDER BY forecast_date DESC LIMIT 1"
            ).fetchone()
        else:
            iso_date = _coerce_date(forecast_date).isoformat()
            row = conn.execute(
                "SELECT * FROM daily_forecasts WHERE forecast_date = ?", (iso_date,)
            ).fetchone()
    return _row_to_daily_forecast(row) if row else None


def list_daily_forecasts(
    limit: int = 14,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Return recent forecast entries ordered newest-first."""
    path = Path(db_path)
    if not path.exists():
        return []
    with get_connection(path) as conn:
        rows = conn.execute(
            "SELECT * FROM daily_forecasts ORDER BY forecast_date DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [_row_to_daily_forecast(r) for r in rows]
