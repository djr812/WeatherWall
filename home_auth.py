"""SQLite-backed cookie session store, per-IP scoped rate limiting, and audit log for /home."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import os
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Mapping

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

HOME_LOGIN_MAX_ATTEMPTS = max(1, int(os.getenv("HOME_LOGIN_MAX_ATTEMPTS", "5")))
HOME_LOGIN_WINDOW_MIN = max(1, int(os.getenv("HOME_LOGIN_WINDOW_MIN", "15")))
HOME_LOGIN_LOCKOUT_MIN = max(1, int(os.getenv("HOME_LOGIN_LOCKOUT_MIN", "10")))
HOME_ADMIN_EXEMPT_CIDRS = os.getenv(
    "HOME_ADMIN_EXEMPT_CIDRS",
    "127.0.0.0/8,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
)

_TOUCH_INTERVAL_SEC = 15
_LOCKOUT_LOG_COOLDOWN_SEC = 60


def _parse_cidrs(raw: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in (raw or "").split(","):
        item = part.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return nets


_ADMIN_EXEMPT_NETWORKS = _parse_cidrs(HOME_ADMIN_EXEMPT_CIDRS)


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

        rl_cols = {
            r["name"]
            for r in conn.execute("PRAGMA table_info(ip_rate_limits)").fetchall()
        }
        if rl_cols and "scope" not in rl_cols:
            conn.execute("ALTER TABLE ip_rate_limits RENAME TO ip_rate_limits_old")
            conn.execute(
                """
                CREATE TABLE ip_rate_limits (
                    ip_address    TEXT NOT NULL,
                    scope         TEXT NOT NULL DEFAULT 'user',
                    fail_count    INTEGER NOT NULL DEFAULT 0,
                    first_fail_ts INTEGER NOT NULL DEFAULT 0,
                    last_fail_ts  INTEGER NOT NULL DEFAULT 0,
                    locked_until  INTEGER NOT NULL DEFAULT 0,
                    last_username TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (ip_address, scope)
                )
                """
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO ip_rate_limits (
                    ip_address, scope, fail_count, first_fail_ts, last_fail_ts, locked_until, last_username
                )
                SELECT ip_address, 'user', fail_count, first_fail_ts, last_fail_ts, locked_until, last_username
                FROM ip_rate_limits_old
                """
            )
            conn.execute("DROP TABLE ip_rate_limits_old")
        else:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ip_rate_limits (
                    ip_address    TEXT NOT NULL,
                    scope         TEXT NOT NULL DEFAULT 'user',
                    fail_count    INTEGER NOT NULL DEFAULT 0,
                    first_fail_ts INTEGER NOT NULL DEFAULT 0,
                    last_fail_ts  INTEGER NOT NULL DEFAULT 0,
                    locked_until  INTEGER NOT NULL DEFAULT 0,
                    last_username TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (ip_address, scope)
                )
                """
            )

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_sessions_last_seen ON sessions(last_seen_ts)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_auth_events_ts ON auth_events(event_ts DESC, id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ip_rate_limits_locked ON ip_rate_limits(locked_until)"
        )


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_ip(ip_address: str | None) -> str:
    return (ip_address or "unknown").strip()[:64] or "unknown"


def _normalize_scope(scope: str | None) -> str:
    return "admin" if (scope or "").strip().lower() == "admin" else "user"


def _normalize_attempted_user(username: str | None) -> str:
    clean = (username or "").strip()[:64]
    return clean if clean else "(blank)"


def format_display_name(username: str) -> str:
    clean = (username or "").strip()
    if not clean:
        return ""
    if clean.startswith("(") and clean.endswith(")"):
        return clean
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
    return _normalize_ip(client_host)


def is_admin_user(username: str | None) -> bool:
    if not username:
        return False
    return secrets.compare_digest(username.strip().lower(), HOME_ADMIN_USER.lower())


def rate_limit_scope(username: str | None) -> str:
    return "admin" if is_admin_user(username) else "user"


def is_admin_exempt_ip(ip_address: str | None) -> bool:
    clean = _normalize_ip(ip_address)
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return False
    return any(addr in net for net in _ADMIN_EXEMPT_NETWORKS)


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


def _prune_stale_rate_limits_in_conn(conn: sqlite3.Connection, now_ts: int) -> None:
    window_cutoff = now_ts - (HOME_LOGIN_WINDOW_MIN * 60)
    conn.execute(
        """
        DELETE FROM ip_rate_limits
        WHERE (locked_until > 0 AND locked_until <= ?)
           OR (locked_until = 0 AND first_fail_ts < ?)
        """,
        (now_ts, window_cutoff),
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
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        return _prune_expired_in_conn(conn, now_ts)


def check_rate_limit(ip_address: str, scope: str = "user") -> dict | None:
    """Return lockout details if (ip_address, scope) is currently locked out, else None."""
    init_db()
    now_ts = int(time.time())
    clean_ip = _normalize_ip(ip_address)
    clean_scope = _normalize_scope(scope)

    if clean_scope == "admin" and is_admin_exempt_ip(clean_ip):
        return None

    with _connect() as conn:
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        row = conn.execute(
            """
            SELECT ip_address, scope, fail_count, first_fail_ts, last_fail_ts, locked_until, last_username
            FROM ip_rate_limits
            WHERE ip_address = ? AND scope = ?
            """,
            (clean_ip, clean_scope),
        ).fetchone()
        if not row or row["locked_until"] <= now_ts:
            return None

        retry_after = max(1, row["locked_until"] - now_ts)
        return {
            "locked": True,
            "scope": row["scope"],
            "ip_address": row["ip_address"],
            "fail_count": row["fail_count"],
            "last_username": row["last_username"],
            "locked_until_ts": row["locked_until"],
            "locked_until_time": format_brisbane_ts(row["locked_until"]),
            "retry_after_sec": retry_after,
            "retry_after_text": format_duration(retry_after),
        }


def record_failed_login(
    username: str,
    ip_address: str = "unknown",
    user_agent: str = "",
) -> dict:
    """Record a failed login attempt under its scope ('user' or 'admin') and lock at threshold."""
    init_db()
    now_ts = int(time.time())
    clean_ip = _normalize_ip(ip_address)
    clean_user = _normalize_attempted_user(username)
    scope = rate_limit_scope(username)
    window_sec = HOME_LOGIN_WINDOW_MIN * 60
    lockout_sec = HOME_LOGIN_LOCKOUT_MIN * 60

    if scope == "admin" and is_admin_exempt_ip(clean_ip):
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
                VALUES (?, ?, 'failed_login', NULL, ?, ?)
                """,
                (now_ts, clean_user, clean_ip, "Invalid credentials (admin LAN exempt)"),
            )
            _trim_audit_log(conn)
        return {
            "locked": False,
            "exempt": True,
            "scope": scope,
            "fail_count": 0,
            "max_attempts": HOME_LOGIN_MAX_ATTEMPTS,
            "remaining": HOME_LOGIN_MAX_ATTEMPTS,
            "locked_until_ts": 0,
            "locked_until_time": None,
            "retry_after_sec": 0,
            "retry_after_text": None,
        }

    with _connect() as conn:
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        row = conn.execute(
            """
            SELECT fail_count, first_fail_ts, locked_until
            FROM ip_rate_limits
            WHERE ip_address = ? AND scope = ?
            """,
            (clean_ip, scope),
        ).fetchone()

        if not row or (now_ts - row["first_fail_ts"] >= window_sec):
            fail_count = 1
            first_fail_ts = now_ts
        else:
            fail_count = int(row["fail_count"]) + 1
            first_fail_ts = int(row["first_fail_ts"])

        locked_until = 0
        if fail_count >= HOME_LOGIN_MAX_ATTEMPTS:
            locked_until = now_ts + lockout_sec

        conn.execute(
            """
            INSERT INTO ip_rate_limits (
                ip_address, scope, fail_count, first_fail_ts, last_fail_ts, locked_until, last_username
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ip_address, scope) DO UPDATE SET
                fail_count    = excluded.fail_count,
                first_fail_ts = excluded.first_fail_ts,
                last_fail_ts  = excluded.last_fail_ts,
                locked_until  = excluded.locked_until,
                last_username = excluded.last_username
            """,
            (clean_ip, scope, fail_count, first_fail_ts, now_ts, locked_until, clean_user),
        )

        scope_tag = "admin " if scope == "admin" else ""
        if locked_until > 0:
            detail = (
                f"Invalid credentials ({fail_count}/{HOME_LOGIN_MAX_ATTEMPTS}) "
                f"— {scope_tag}IP locked for {HOME_LOGIN_LOCKOUT_MIN}m"
            )
        else:
            detail = f"Invalid credentials ({fail_count}/{HOME_LOGIN_MAX_ATTEMPTS})"

        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'failed_login', NULL, ?, ?)
            """,
            (now_ts, clean_user, clean_ip, detail),
        )
        _trim_audit_log(conn)

    remaining = max(0, HOME_LOGIN_MAX_ATTEMPTS - fail_count)
    retry_after = max(0, locked_until - now_ts) if locked_until > 0 else 0
    return {
        "locked": locked_until > 0,
        "exempt": False,
        "scope": scope,
        "fail_count": fail_count,
        "max_attempts": HOME_LOGIN_MAX_ATTEMPTS,
        "remaining": remaining,
        "locked_until_ts": locked_until,
        "locked_until_time": format_brisbane_ts(locked_until) if locked_until else None,
        "retry_after_sec": retry_after,
        "retry_after_text": format_duration(retry_after) if retry_after else None,
    }


def record_locked_attempt(
    username: str,
    ip_address: str = "unknown",
    retry_after_sec: int | None = None,
) -> bool:
    """Log a blocked attempt while locked out, throttled to once per 60s per IP."""
    init_db()
    now_ts = int(time.time())
    clean_ip = _normalize_ip(ip_address)
    clean_user = _normalize_attempted_user(username)

    with _connect() as conn:
        last_row = conn.execute(
            """
            SELECT MAX(event_ts) AS last_ts
            FROM auth_events
            WHERE ip_address = ? AND event_type = 'lockout'
            """,
            (clean_ip,),
        ).fetchone()
        last_ts = int(last_row["last_ts"]) if last_row and last_row["last_ts"] else 0
        if now_ts - last_ts < _LOCKOUT_LOG_COOLDOWN_SEC:
            return False

        rem_txt = f" ({format_duration(retry_after_sec)} left)" if retry_after_sec else ""
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'lockout', NULL, ?, ?)
            """,
            (now_ts, clean_user, clean_ip, f"Blocked by IP rate limit{rem_txt}"),
        )
        _trim_audit_log(conn)
    return True


def unlock_ip(ip_address: str, acted_by: str = "admin") -> bool:
    """Manually clear all rate-limit / lockout entries for ip_address."""
    init_db()
    now_ts = int(time.time())
    clean_ip = _normalize_ip(ip_address)

    with _connect() as conn:
        rows = conn.execute(
            "SELECT ip_address FROM ip_rate_limits WHERE ip_address = ?",
            (clean_ip,),
        ).fetchall()
        if not rows:
            return False

        conn.execute("DELETE FROM ip_rate_limits WHERE ip_address = ?", (clean_ip,))
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'unlock', NULL, ?, ?)
            """,
            (now_ts, acted_by, clean_ip, f"Lockout cleared by {acted_by}"),
        )
        _trim_audit_log(conn)
    return True


def unlock_all(acted_by: str = "cli") -> int:
    """Clear all active rate-limit / lockout entries."""
    init_db()
    now_ts = int(time.time())
    with _connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT ip_address FROM ip_rate_limits"
        ).fetchall()
        if not rows:
            return 0
        conn.execute("DELETE FROM ip_rate_limits")
        for row in rows:
            conn.execute(
                """
                INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
                VALUES (?, ?, 'unlock', NULL, ?, ?)
                """,
                (now_ts, acted_by, row["ip_address"], f"Lockout cleared by {acted_by}"),
            )
        _trim_audit_log(conn)
    return len(rows)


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
    clean_ip = _normalize_ip(ip_address)
    scope = rate_limit_scope(username)

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        # Clear only this login's own scope so admin can still inspect & unlock a locked 'user' IP
        conn.execute(
            "DELETE FROM ip_rate_limits WHERE ip_address = ? AND scope = ?",
            (clean_ip, scope),
        )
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
            new_ip = _normalize_ip(ip_address or current_ip)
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
        clean_ip = _normalize_ip(ip_address or row["ip_address"])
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
    configured_usernames: Iterable[str] | None = None,
) -> dict:
    init_db()
    now_ts = int(time.time())
    current_hash = _hash_token(current_raw_token) if current_raw_token else None

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        _prune_stale_rate_limits_in_conn(conn, now_ts)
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
        locked_rows = conn.execute(
            """
            SELECT ip_address, scope, fail_count, first_fail_ts, last_fail_ts, locked_until, last_username
            FROM ip_rate_limits
            WHERE locked_until > ?
            ORDER BY locked_until DESC
            """,
            (now_ts,),
        ).fetchall()
        failed_24h_row = conn.execute(
            """
            SELECT COUNT(*) AS cnt
            FROM auth_events
            WHERE event_type = 'failed_login' AND event_ts >= ?
            """,
            (now_ts - 86400,),
        ).fetchone()
        login_history_rows = conn.execute(
            """
            SELECT username, event_ts, ip_address
            FROM auth_events
            WHERE event_type = 'login'
            ORDER BY event_ts DESC, id DESC
            """
        ).fetchall()
        failed_by_user_rows = conn.execute(
            """
            SELECT LOWER(username) AS uname_lc, COUNT(*) AS cnt
            FROM auth_events
            WHERE event_type = 'failed_login' AND event_ts >= ?
            GROUP BY LOWER(username)
            """,
            (now_ts - 86400,),
        ).fetchall()

    active_sessions = []
    active_by_user: dict[str, dict] = {}
    for row in session_rows:
        duration_sec = max(0, now_ts - row["login_ts"])
        idle_sec = max(0, now_ts - row["last_seen_ts"])
        uname_lc = (row["username"] or "").strip().lower()
        u_stat = active_by_user.setdefault(
            uname_lc,
            {
                "count": 0,
                "latest_login_ts": None,
                "latest_login_ip": None,
                "latest_seen_ts": None,
            },
        )
        u_stat["count"] += 1
        if u_stat["latest_login_ts"] is None or row["login_ts"] > u_stat["latest_login_ts"]:
            u_stat["latest_login_ts"] = row["login_ts"]
            u_stat["latest_login_ip"] = row["ip_address"]
        if u_stat["latest_seen_ts"] is None or row["last_seen_ts"] > u_stat["latest_seen_ts"]:
            u_stat["latest_seen_ts"] = row["last_seen_ts"]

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

    last_login_by_user: dict[str, tuple[int, str]] = {}
    for row in login_history_rows:
        uname_lc = (row["username"] or "").strip().lower()
        if uname_lc and uname_lc not in last_login_by_user:
            last_login_by_user[uname_lc] = (int(row["event_ts"]), row["ip_address"] or "--")

    failed_24h_by_user = {
        str(row["uname_lc"]): int(row["cnt"])
        for row in failed_by_user_rows
        if row["uname_lc"]
    }

    configured_users = []
    if configured_usernames is not None:
        deduped: list[str] = []
        seen_lc: set[str] = set()
        for raw_u in configured_usernames:
            clean_u = str(raw_u or "").strip()
            if not clean_u:
                continue
            lc = clean_u.lower()
            if lc in seen_lc:
                continue
            seen_lc.add(lc)
            deduped.append(clean_u)

        deduped.sort(key=lambda u: (not is_admin_user(u), u.lower()))

        for uname in deduped:
            lc = uname.lower()
            adm = is_admin_user(uname)
            act = active_by_user.get(lc)
            act_count = int(act["count"]) if act else 0

            last_ts: int | None = None
            last_ip: str | None = None
            if lc in last_login_by_user:
                last_ts, last_ip = last_login_by_user[lc]
            if act and act["latest_login_ts"] is not None:
                if last_ts is None or int(act["latest_login_ts"]) > last_ts:
                    last_ts = int(act["latest_login_ts"])
                    last_ip = act["latest_login_ip"] or last_ip

            last_seen_ts = int(act["latest_seen_ts"]) if (act and act["latest_seen_ts"] is not None) else None
            configured_users.append(
                {
                    "username": uname,
                    "display_name": format_display_name(uname),
                    "is_admin": adm,
                    "role": "Admin" if adm else "User",
                    "active_sessions": act_count,
                    "is_online": act_count > 0,
                    "last_login_ts": last_ts,
                    "last_login_time": format_brisbane_ts(last_ts),
                    "last_login_ip": last_ip or "--",
                    "last_seen_ts": last_seen_ts,
                    "last_seen_time": format_brisbane_ts(last_seen_ts),
                    "failed_24h": failed_24h_by_user.get(lc, 0),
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

    locked_ips = []
    for row in locked_rows:
        retry_after = max(1, row["locked_until"] - now_ts)
        locked_ips.append(
            {
                "ip_address": row["ip_address"],
                "scope": row["scope"],
                "fail_count": row["fail_count"],
                "last_username": row["last_username"],
                "last_fail_ts": row["last_fail_ts"],
                "last_fail_time": format_brisbane_ts(row["last_fail_ts"]),
                "locked_until_ts": row["locked_until"],
                "locked_until_time": format_brisbane_ts(row["locked_until"]),
                "retry_after_sec": retry_after,
                "retry_after_text": format_duration(retry_after),
            }
        )

    return {
        "generated_ts": now_ts,
        "generated_time": format_brisbane_ts(now_ts),
        "active_count": len(active_sessions),
        "active_sessions": active_sessions,
        "configured_user_count": len(configured_users),
        "configured_users": configured_users,
        "locked_count": len(locked_ips),
        "locked_ips": locked_ips,
        "failed_24h": int(failed_24h_row["cnt"]) if failed_24h_row else 0,
        "recent_events": recent_events,
        "config": {
            "admin_user": HOME_ADMIN_USER,
            "idle_timeout_min": HOME_SESSION_IDLE_MIN,
            "max_session_hours": HOME_SESSION_MAX_HOURS,
            "event_limit": event_limit,
            "login_max_attempts": HOME_LOGIN_MAX_ATTEMPTS,
            "login_window_min": HOME_LOGIN_WINDOW_MIN,
            "login_lockout_min": HOME_LOGIN_LOCKOUT_MIN,
        },
    }


def _main() -> None:
    parser = argparse.ArgumentParser(description="WeatherWall /home auth & lockout CLI")
    parser.add_argument("--status", action="store_true", help="Show active sessions and locked IPs")
    parser.add_argument("--unlock", metavar="IP", help="Unlock a specific IP address")
    parser.add_argument("--unlock-all", action="store_true", help="Unlock all locked IP addresses")
    args = parser.parse_args()

    if args.unlock:
        if unlock_ip(args.unlock, acted_by="cli"):
            print(f"Unlocked {args.unlock}")
        else:
            print(f"No lockout entry found for {args.unlock}")
        return

    if args.unlock_all:
        count = unlock_all(acted_by="cli")
        print(f"Cleared {count} IP lockout(s)")
        return

    snap = get_admin_snapshot(event_limit=10)
    print(f"Active sessions: {snap['active_count']}")
    for s in snap["active_sessions"]:
        print(f"  - {s['username']} ({s['ip_address']}) since {s['login_time']} [{s['duration_text']}]")
    print(f"Locked IPs: {snap['locked_count']}")
    for item in snap["locked_ips"]:
        print(
            f"  - {item['ip_address']} [{item['scope']}] "
            f"{item['fail_count']} fails (last: {item['last_username']}, {item['retry_after_text']} left)"
        )


if __name__ == "__main__":
    _main()