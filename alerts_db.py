"""SQLite WAL storage and deduplication engine for targeted WeatherWall BOM alerts."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterator
from zoneinfo import ZoneInfo

AEST = ZoneInfo("Australia/Brisbane")
DEFAULT_DB_PATH = Path(
    os.environ.get(
        "WEATHER_ALERTS_DB",
        "/home/dave/WeatherWall/bom_alerts.db",
    )
)

DEFAULT_BUFFER_KM = 3.0
DEFAULT_MORNING_START_HOUR = 7
DEFAULT_MORNING_END_HOUR = 12
DEFAULT_RENEWAL_COOLDOWN_MIN = 120

TERMINAL_PHASES = frozenset({"cancelled", "cancel", "final", "allclear", "all_clear", "expired"})
LOCAL_MATCH_MODES = frozenset({"polygon_hit", "circle_hit", "buffer_hit", "suburb_hit"})

SEVERITY_RANK: dict[str, int] = {
    "unknown": 0,
    "minor": 1,
    "advice": 1,
    "moderate": 2,
    "watch": 2,
    "watch_and_act": 3,
    "watch and act": 3,
    "severe": 3,
    "major": 3,
    "extreme": 4,
    "emergency": 4,
    "emergency_warning": 4,
    "emergency warning": 4,
}

MATCH_MODE_RANK: dict[str, int] = {
    "suppressed": 0,
    "district_morning": 1,
    "suburb_hit": 2,
    "buffer_hit": 3,
    "circle_hit": 4,
    "polygon_hit": 4,
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS seen_alerts (
    alert_key TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    alert_id TEXT NOT NULL,
    alert_type TEXT NOT NULL,
    title TEXT NOT NULL,
    phase TEXT NOT NULL,
    severity TEXT NOT NULL,
    severity_rank INTEGER NOT NULL DEFAULT 0,
    match_mode TEXT NOT NULL,
    distance_km REAL,
    content_hash TEXT NOT NULL,
    issue_time TEXT,
    expiry_time TEXT,
    link TEXT,
    was_notified INTEGER NOT NULL DEFAULT 0,
    last_notified_at TEXT,
    last_notified_date TEXT,
    last_notified_phase TEXT,
    last_notified_severity_rank INTEGER,
    last_notified_match_mode TEXT,
    last_notified_priority INTEGER,
    last_notified_hash TEXT,
    notify_count INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    raw_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_digest_state (
    digest_date TEXT NOT NULL,
    category TEXT NOT NULL,
    sent_at TEXT NOT NULL,
    alert_keys_json TEXT NOT NULL,
    PRIMARY KEY (digest_date, category)
);

CREATE TABLE IF NOT EXISTS notification_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_key TEXT NOT NULL,
    decision_reason TEXT NOT NULL,
    priority INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    match_mode TEXT NOT NULL,
    distance_km REAL,
    sent_ok INTEGER NOT NULL DEFAULT 0,
    dry_run INTEGER NOT NULL DEFAULT 0,
    error_text TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_seen_alerts_last_seen
    ON seen_alerts (last_seen_at DESC);

CREATE INDEX IF NOT EXISTS idx_notification_log_created
    ON notification_log (created_at DESC);
"""


def now_aest(now: datetime | None = None) -> datetime:
    """Return timezone-aware Australia/Brisbane datetime."""
    if now is None:
        return datetime.now(AEST)
    if now.tzinfo is None:
        return now.replace(tzinfo=AEST)
    return now.astimezone(AEST)


def normalize_severity_rank(severity: str | None) -> int:
    """Map BOM / CAP-AU severity labels to an integer rank (0..4)."""
    if not severity:
        return 0
    return SEVERITY_RANK.get(severity.strip().lower(), 0)


def compute_content_hash(payload: dict[str, Any]) -> str:
    """Compute a stable SHA-256 prefix over the meaningful fields of an alert."""
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:32]


def suggest_priority(
    *,
    match_mode: str,
    severity_rank: int,
    phase: str,
) -> int:
    """Return recommended ntfy priority integer (1..5)."""
    norm_phase = (phase or "").strip().lower()
    if norm_phase in TERMINAL_PHASES:
        return 2
    if match_mode == "district_morning":
        return 2
    if severity_rank >= 4:
        return 5
    if severity_rank == 3:
        return 4
    if severity_rank == 2:
        return 3
    if match_mode in ("polygon_hit", "circle_hit"):
        return 3
    return 2


@contextmanager
def get_connection(db_path: Path | str = DEFAULT_DB_PATH) -> Iterator[sqlite3.Connection]:
    """Open a WAL-enabled SQLite connection with safe commit/rollback."""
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
    """Initialize bom_alerts.db and create tables/indexes if absent."""
    path = Path(db_path)
    with get_connection(path) as conn:
        conn.executescript(SCHEMA_SQL)
    return path


def get_seen_alert(
    alert_key: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any] | None:
    """Fetch a stored alert record by composite key."""
    path = Path(db_path)
    if not path.exists():
        return None
    with get_connection(path) as conn:
        row = conn.execute(
            "SELECT * FROM seen_alerts WHERE alert_key = ?", (alert_key,)
        ).fetchone()
    return dict(row) if row else None


def is_morning_digest_sent(
    digest_date: str,
    category: str,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> bool:
    """Return True if a morning low-priority ping was already sent today for category."""
    path = Path(db_path)
    if not path.exists():
        return False
    with get_connection(path) as conn:
        row = conn.execute(
            "SELECT 1 FROM daily_digest_state WHERE digest_date = ? AND category = ?",
            (digest_date, category.strip().lower()),
        ).fetchone()
    return row is not None


def mark_morning_digest_sent(
    *,
    digest_date: str,
    category: str,
    alert_keys: list[str],
    now: datetime | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Record that today's low-priority morning ping was dispatched for category."""
    ts = now_aest(now).isoformat(timespec="seconds")
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO daily_digest_state (digest_date, category, sent_at, alert_keys_json)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(digest_date, category) DO UPDATE SET
                sent_at = excluded.sent_at,
                alert_keys_json = excluded.alert_keys_json
            """,
            (digest_date, category.strip().lower(), ts, json.dumps(alert_keys, ensure_ascii=False)),
        )


def evaluate_alert_decision(
    *,
    alert_key: str,
    match_mode: str,
    phase: str,
    severity: str,
    content_hash: str,
    digest_category: str | None = None,
    renewal_cooldown_min: int = DEFAULT_RENEWAL_COOLDOWN_MIN,
    morning_start_hour: int = DEFAULT_MORNING_START_HOUR,
    morning_end_hour: int = DEFAULT_MORNING_END_HOUR,
    now: datetime | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, Any]:
    """Decide whether an evaluated alert should trigger an ntfy notification."""
    current = now_aest(now)
    norm_phase = (phase or "new").strip().lower()
    sev_rank = normalize_severity_rank(severity)
    existing = get_seen_alert(alert_key, db_path=db_path)
    prio = suggest_priority(match_mode=match_mode, severity_rank=sev_rank, phase=norm_phase)

    if match_mode == "suppressed":
        return {"should_notify": False, "priority": 1, "reason": "suppressed"}

    if norm_phase in TERMINAL_PHASES:
        if existing and existing["was_notified"]:
            prev_phase = (existing.get("last_notified_phase") or "").strip().lower()
            if prev_phase not in TERMINAL_PHASES:
                return {"should_notify": True, "priority": 2, "reason": "all_clear"}
            return {"should_notify": False, "priority": 2, "reason": "all_clear_already_sent"}
        return {"should_notify": False, "priority": 2, "reason": "terminal_never_notified"}

    if match_mode == "district_morning":
        cat = (digest_category or "district_general").strip().lower()
        today_iso = current.date().isoformat()
        if not (morning_start_hour <= current.hour < morning_end_hour):
            return {"should_notify": False, "priority": 2, "reason": "outside_morning_window"}
        if is_morning_digest_sent(today_iso, cat, db_path=db_path):
            return {"should_notify": False, "priority": 2, "reason": "morning_ping_already_sent"}
        return {"should_notify": True, "priority": 2, "reason": "morning_district_ping"}

    if match_mode not in LOCAL_MATCH_MODES:
        return {"should_notify": False, "priority": 1, "reason": "unknown_match_mode"}

    if not existing or not existing["was_notified"]:
        return {"should_notify": True, "priority": prio, "reason": "new_local_alert"}

    prev_sev_rank = int(existing.get("last_notified_severity_rank") or 0)
    if sev_rank > prev_sev_rank:
        return {"should_notify": True, "priority": prio, "reason": "severity_escalated"}

    prev_mode_rank = MATCH_MODE_RANK.get(existing.get("last_notified_match_mode") or "", 0)
    curr_mode_rank = MATCH_MODE_RANK.get(match_mode, 0)
    if prev_mode_rank < 4 and curr_mode_rank == 4:
        return {"should_notify": True, "priority": prio, "reason": "entered_polygon"}

    if content_hash == existing.get("last_notified_hash"):
        return {"should_notify": False, "priority": prio, "reason": "unchanged"}

    last_sent_raw = existing.get("last_notified_at")
    if last_sent_raw:
        last_sent_dt = now_aest(datetime.fromisoformat(last_sent_raw))
        elapsed_min = (current - last_sent_dt).total_seconds() / 60.0
        if elapsed_min < renewal_cooldown_min:
            return {"should_notify": False, "priority": prio, "reason": "cooldown_active"}

    return {"should_notify": True, "priority": prio, "reason": "renewal_after_cooldown"}


def upsert_seen_alert(
    *,
    alert_key: str,
    source: str,
    alert_id: str,
    alert_type: str,
    title: str,
    phase: str,
    severity: str,
    match_mode: str,
    content_hash: str,
    distance_km: float | None = None,
    issue_time: str | None = None,
    expiry_time: str | None = None,
    link: str | None = None,
    raw: dict[str, Any] | None = None,
    now: datetime | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Insert or refresh the latest observed snapshot for an alert."""
    ts = now_aest(now).isoformat(timespec="seconds")
    sev_rank = normalize_severity_rank(severity)
    dist_val = round(float(distance_km), 2) if distance_km is not None else None
    raw_json = json.dumps(raw or {}, ensure_ascii=False, default=str)

    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO seen_alerts (
                alert_key, source, alert_id, alert_type, title, phase,
                severity, severity_rank, match_mode, distance_km, content_hash,
                issue_time, expiry_time, link, first_seen_at, last_seen_at, raw_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(alert_key) DO UPDATE SET
                alert_type = excluded.alert_type,
                title = excluded.title,
                phase = excluded.phase,
                severity = excluded.severity,
                severity_rank = excluded.severity_rank,
                match_mode = excluded.match_mode,
                distance_km = excluded.distance_km,
                content_hash = excluded.content_hash,
                issue_time = excluded.issue_time,
                expiry_time = excluded.expiry_time,
                link = excluded.link,
                last_seen_at = excluded.last_seen_at,
                raw_json = excluded.raw_json
            """,
            (
                alert_key, source, alert_id, alert_type, title.strip(),
                phase.strip().lower(), severity.strip().lower(), sev_rank,
                match_mode, dist_val, content_hash, issue_time, expiry_time,
                link, ts, ts, raw_json,
            ),
        )


def mark_alert_notified(
    *,
    alert_key: str,
    phase: str,
    severity: str,
    match_mode: str,
    priority: int,
    content_hash: str,
    now: datetime | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Update notification watermarks after an ntfy push succeeds."""
    current = now_aest(now)
    ts = current.isoformat(timespec="seconds")
    day_iso = current.date().isoformat()
    sev_rank = normalize_severity_rank(severity)

    with get_connection(db_path) as conn:
        conn.execute(
            """
            UPDATE seen_alerts
            SET was_notified = 1,
                last_notified_at = ?,
                last_notified_date = ?,
                last_notified_phase = ?,
                last_notified_severity_rank = ?,
                last_notified_match_mode = ?,
                last_notified_priority = ?,
                last_notified_hash = ?,
                notify_count = notify_count + 1
            WHERE alert_key = ?
            """,
            (ts, day_iso, phase.strip().lower(), sev_rank, match_mode, int(priority), content_hash, alert_key),
        )


def log_notification(
    *,
    alert_key: str,
    decision_reason: str,
    priority: int,
    title: str,
    body: str,
    match_mode: str,
    distance_km: float | None = None,
    sent_ok: bool = False,
    dry_run: bool = False,
    error_text: str | None = None,
    now: datetime | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> None:
    """Append an audit row to notification_log."""
    ts = now_aest(now).isoformat(timespec="seconds")
    dist_val = round(float(distance_km), 2) if distance_km is not None else None

    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO notification_log (
                alert_key, decision_reason, priority, title, body,
                match_mode, distance_km, sent_ok, dry_run, error_text, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert_key, decision_reason, int(priority), title.strip(), body.strip(),
                match_mode, dist_val, int(sent_ok), int(dry_run), error_text, ts,
            ),
        )


def list_recent_notifications(
    limit: int = 25,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> list[dict[str, Any]]:
    """Return recent audit rows newest-first."""
    path = Path(db_path)
    if not path.exists():
        return []
    with get_connection(path) as conn:
        rows = conn.execute(
            "SELECT * FROM notification_log ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
    return [dict(r) for r in rows]


def prune_old_records(
    keep_days: int = 30,
    now: datetime | None = None,
    db_path: Path | str = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """Prune expired records older than keep_days from all three tables."""
    path = Path(db_path)
    if not path.exists():
        return {"seen_alerts": 0, "notification_log": 0, "daily_digest_state": 0}
    cutoff_dt = now_aest(now) - timedelta(days=keep_days)
    cutoff_iso = cutoff_dt.isoformat(timespec="seconds")
    cutoff_date = cutoff_dt.date().isoformat()
    with get_connection(path) as conn:
        c1 = conn.execute("DELETE FROM seen_alerts WHERE last_seen_at < ?", (cutoff_iso,)).rowcount
        c2 = conn.execute("DELETE FROM notification_log WHERE created_at < ?", (cutoff_iso,)).rowcount
        c3 = conn.execute("DELETE FROM daily_digest_state WHERE digest_date < ?", (cutoff_date,)).rowcount
    return {"seen_alerts": c1, "notification_log": c2, "daily_digest_state": c3}
