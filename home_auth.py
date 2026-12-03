"""SQLite-backed cookie session store and login/logout audit log for /home."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping

BRISBANE_TZ = timezone(timedelta(hours=10))

BASE_DIR = Path(__file__).resolve().parent
HOME_AUTH_DB_PATH = Path(
    os.getenv("HOME_AUTH_DB_PATH", str(BASE_DIR / "home_auth.db"))
)
HOME_SESSION_COOKIE_NAME = os.getenv(
    "HOME_SESSION_COOKIE_NAME", "weatherwall_home_session"
).strip() or "weatherwall_home_session"
HOME_ADMIN_USER = os.getenv("HOME_ADMIN_USER", "admin").strip() or "admin"
HOME_SESSION_IDLE_MIN = max(5, int(os.getenv("HOME_SESSION_IDLE_MIN", "30")))
HOME_SESSION_MAX_HOURS = max(1, int(os.getenv("HOME_SESSION_MAX_HOURS", "168")))
HOME_AUDIT_RETENTION = max(20, int(os.getenv("HOME_AUDIT_RETENTION", "200")))

_TOUCH_INTERVAL_SEC = 15


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(HOME_AUTH_DB_PATH), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def init_db() -> None:
    HOME_AUTH_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash   TEXT PRIMARY KEY,
                session_id   TEXT NOT NULL UNIQUE,
                username     TEXT NOT NULL,
                login_ts     INTEGER NOT NULL,
                last_seen_ts INTEGER NOT NULL,
                ip_address   TEXT NOT NULL DEFAULT '',
                user_agent   TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_events (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                event_ts     INTEGER NOT NULL,
                username     TEXT NOT NULL,
                event_type   TEXT NOT NULL,
                duration_sec INTEGER,
                ip_address   TEXT NOT NULL DEFAULT '',
                detail       TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_last_seen ON sessions(last_seen_ts)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_auth_events_ts ON auth_events(event_ts DESC, id DESC)"
        )


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def format_display_name(username: str) -> str:
    clean = (username or "").strip()
    if not clean:
        return ""
    if clean.islower() or clean.isupper():
        parts = clean.replace("_", " ").replace(".", " ").replace("-", " ").split()
        return " ".join(part.capitalize() for part in parts)
    return clean


def format_brisbane_ts(ts: int | None) -> str:
    if not ts:
        return "--"
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
    hour12 = dt.hour % 12 or 12
    period = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%d %b %Y')}, {hour12}:{dt.minute:02d}:{dt.second:02d} {period}"


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "--"
    secs = max(0, int(seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {minutes}m"
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def extract_client_ip(headers: Mapping[str, str], client_host: str | None = None) -> str:
    lowered = {k.lower(): v for k, v in headers.items()}
    cf_ip = (lowered.get("cf-connecting-ip") or "").strip()
    if cf_ip:
        return cf_ip
    xff = (lowered.get("x-forwarded-for") or "").strip()
    if xff:
        first_ip = xff.split(",")[0].strip()
        if first_ip:
            return first_ip
    real_ip = (lowered.get("x-real-ip") or "").strip()
    if real_ip:
        return real_ip
    return (client_host or "unknown").strip() or "unknown"


def is_admin_user(username: str | None) -> bool:
    if not username:
        return False
    return secrets.compare_digest(username.strip().lower(), HOME_ADMIN_USER.lower())


def _trim_audit_log(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        DELETE FROM auth_events
        WHERE id NOT IN (
            SELECT id FROM auth_events
            ORDER BY event_ts DESC, id DESC
            LIMIT ?
        )
        """,
        (HOME_AUDIT_RETENTION,),
    )


def _prune_expired_in_conn(conn: sqlite3.Connection, now_ts: int) -> int:
    idle_cutoff = now_ts - (HOME_SESSION_IDLE_MIN * 60)
    max_age_cutoff = now_ts - (HOME_SESSION_MAX_HOURS * 3600)

    expired_rows = conn.execute(
        """
        SELECT token_hash, username, login_ts, last_seen_ts, ip_address
        FROM sessions
        WHERE last_seen_ts < ? OR login_ts < ?
        """,
        (idle_cutoff, max_age_cutoff),
    ).fetchall()

    if not expired_rows:
        return 0

    for row in expired_rows:
        if row["last_seen_ts"] < idle_cutoff:
            end_ts = min(now_ts, row["last_seen_ts"] + (HOME_SESSION_IDLE_MIN * 60))
            duration = max(0, row["last_seen_ts"] - row["login_ts"])
            detail = f"Idle timeout ({HOME_SESSION_IDLE_MIN}m)"
        else:
            end_ts = now_ts
            duration = max(0, end_ts - row["login_ts"])
            detail = f"Max session age ({HOME_SESSION_MAX_HOURS}h)"

        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'timeout', ?, ?, ?)
            """,
            (end_ts, row["username"], duration, row["ip_address"], detail),
        )
        conn.execute(
            "DELETE FROM sessions WHERE token_hash = ?",
            (row["token_hash"],),
        )

    _trim_audit_log(conn)
    return len(expired_rows)


def prune_expired_sessions() -> int:
    init_db()
    now_ts = int(time.time())
    with _connect() as conn:
        return _prune_expired_in_conn(conn, now_ts)


def create_session(
    username: str,
    ip_address: str = "unknown",
    user_agent: str = "",
) -> tuple[str, str]:
    init_db()
    now_ts = int(time.time())
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    session_id = secrets.token_hex(6)
    clean_ua = (user_agent or "").strip()[:240]
    clean_ip = (ip_address or "unknown").strip()[:64]

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        conn.execute(
            """
            INSERT INTO sessions (token_hash, session_id, username, login_ts, last_seen_ts, ip_address, user_agent)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (token_hash, session_id, username, now_ts, now_ts, clean_ip, clean_ua),
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'login', NULL, ?, ?)
            """,
            (now_ts, username, clean_ip, "Signed in"),
        )
        _trim_audit_log(conn)

    return raw_token, session_id


def validate_session(
    raw_token: str | None,
    ip_address: str | None = None,
    touch: bool = True,
) -> dict | None:
    if not raw_token:
        return None
    init_db()
    now_ts = int(time.time())
    token_hash = _hash_token(raw_token)

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        row = conn.execute(
            """
            SELECT session_id, username, login_ts, last_seen_ts, ip_address, user_agent
            FROM sessions
            WHERE token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if not row:
            return None

        last_seen_ts = row["last_seen_ts"]
        current_ip = row["ip_address"]
        if touch and (now_ts - last_seen_ts >= _TOUCH_INTERVAL_SEC):
            new_ip = (ip_address or current_ip or "unknown").strip()[:64]
            conn.execute(
                """
                UPDATE sessions
                SET last_seen_ts = ?, ip_address = ?
                WHERE token_hash = ?
                """,
                (now_ts, new_ip, token_hash),
            )
            last_seen_ts = now_ts
            current_ip = new_ip

    return {
        "session_id": row["session_id"],
        "username": row["username"],
        "display_name": format_display_name(row["username"]),
        "is_admin": is_admin_user(row["username"]),
        "login_ts": row["login_ts"],
        "last_seen_ts": last_seen_ts,
        "ip_address": current_ip,
        "user_agent": row["user_agent"],
    }


def logout_session(raw_token: str | None, ip_address: str = "unknown") -> dict | None:
    if not raw_token:
        return None
    init_db()
    now_ts = int(time.time())
    token_hash = _hash_token(raw_token)

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        row = conn.execute(
            """
            SELECT session_id, username, login_ts, ip_address
            FROM sessions
            WHERE token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if not row:
            return None

        duration = max(0, now_ts - row["login_ts"])
        clean_ip = (ip_address or row["ip_address"] or "unknown").strip()[:64]
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'logout', ?, ?, ?)
            """,
            (now_ts, row["username"], duration, clean_ip, "Signed out"),
        )
        _trim_audit_log(conn)

    return {
        "session_id": row["session_id"],
        "username": row["username"],
        "duration_sec": duration,
    }


def revoke_session_by_id(session_id: str, acted_by: str = "admin") -> dict | None:
    clean_id = (session_id or "").strip()
    if not clean_id:
        return None
    init_db()
    now_ts = int(time.time())

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        row = conn.execute(
            """
            SELECT token_hash, session_id, username, login_ts, ip_address
            FROM sessions
            WHERE session_id = ?
            """,
            (clean_id,),
        ).fetchone()
        if not row:
            return None

        duration = max(0, now_ts - row["login_ts"])
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'logout', ?, ?, ?)
            """,
            (now_ts, row["username"], duration, row["ip_address"], f"Revoked by {acted_by}"),
        )
        _trim_audit_log(conn)

    return {
        "session_id": row["session_id"],
        "username": row["username"],
        "duration_sec": duration,
    }


def get_admin_snapshot(
    current_raw_token: str | None = None,
    event_limit: int = 20,
) -> dict:
    init_db()
    now_ts = int(time.time())
    current_hash = _hash_token(current_raw_token) if current_raw_token else None

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        session_rows = conn.execute(
            """
            SELECT token_hash, session_id, username, login_ts, last_seen_ts, ip_address, user_agent
            FROM sessions
            ORDER BY login_ts DESC
            """
        ).fetchall()
        event_rows = conn.execute(
            """
            SELECT id, event_ts, username, event_type, duration_sec, ip_address, detail
            FROM auth_events
            ORDER BY event_ts DESC, id DESC
            LIMIT ?
            """,
            (max(1, min(100, int(event_limit))),),
        ).fetchall()

    active_sessions = []
    for row in session_rows:
        duration_sec = max(0, now_ts - row["login_ts"])
        idle_sec = max(0, now_ts - row["last_seen_ts"])
        active_sessions.append(
            {
                "session_id": row["session_id"],
                "username": row["username"],
                "display_name": format_display_name(row["username"]),
                "is_admin": is_admin_user(row["username"]),
                "login_ts": row["login_ts"],
                "login_time": format_brisbane_ts(row["login_ts"]),
                "last_seen_ts": row["last_seen_ts"],
                "last_seen_time": format_brisbane_ts(row["last_seen_ts"]),
                "duration_sec": duration_sec,
                "duration_text": format_duration(duration_sec),
                "idle_sec": idle_sec,
                "idle_text": format_duration(idle_sec),
                "ip_address": row["ip_address"],
                "user_agent": row["user_agent"],
                "is_current": bool(current_hash and secrets.compare_digest(row["token_hash"], current_hash)),
            }
        )

    recent_events = []
    for row in event_rows:
        recent_events.append(
            {
                "id": row["id"],
                "event_ts": row["event_ts"],
                "event_time": format_brisbane_ts(row["event_ts"]),
                "username": row["username"],
                "display_name": format_display_name(row["username"]),
                "event_type": row["event_type"],
                "duration_sec": row["duration_sec"],
                "duration_text": format_duration(row["duration_sec"]),
                "ip_address": row["ip_address"],
                "detail": row["detail"],
            }
        )

    return {
        "generated_ts": now_ts,
        "generated_time": format_brisbane_ts(now_ts),
        "active_count": len(active_sessions),
        "active_sessions": active_sessions,
        "recent_events": recent_events,
        "config": {
            "admin_user": HOME_ADMIN_USER,
            "idle_timeout_min": HOME_SESSION_IDLE_MIN,
            "max_session_hours": HOME_SESSION_MAX_HOURS,
            "event_limit": event_limit,
        },
    }