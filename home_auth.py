"""SQLite-backed cookie sessions, Argon2id user credentials, password resets, rate limiting, and audit log for /home."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import ipaddress
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import quote

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHash, VerificationError, VerifyMismatchError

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

HOME_PASSWORD_MIN_LEN = max(8, int(os.getenv("HOME_PASSWORD_MIN_LEN", "12")))
HOME_PASSWORD_MAX_LEN = max(64, int(os.getenv("HOME_PASSWORD_MAX_LEN", "128")))
HOME_RESET_TTL_MIN = max(5, int(os.getenv("HOME_RESET_TTL_MIN", "30")))
HOME_RESET_MAX_REQUESTS = max(1, int(os.getenv("HOME_RESET_MAX_REQUESTS", "5")))
HOME_RESET_WINDOW_MIN = max(1, int(os.getenv("HOME_RESET_WINDOW_MIN", "15")))
HOME_PUBLIC_BASE_URL = (
    os.getenv("HOME_PUBLIC_BASE_URL", "https://weather.djrogers.net.au").strip().rstrip("/")
    or "https://weather.djrogers.net.au"
)

_TOUCH_INTERVAL_SEC = 15
_LOCKOUT_LOG_COOLDOWN_SEC = 60
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,31}$")
_RESERVED_USERNAMES = {"system", "self", "cli", "root", "anonymous", "unknown"}

_PH = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)
_DUMMY_HASH: str | None = None


def _get_dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = _PH.hash("weatherwall-timing-dummy-secret")
    return _DUMMY_HASH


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
                token_hash           TEXT PRIMARY KEY,
                session_id           TEXT NOT NULL UNIQUE,
                username             TEXT NOT NULL,
                login_ts             INTEGER NOT NULL,
                last_seen_ts         INTEGER NOT NULL,
                ip_address           TEXT NOT NULL DEFAULT '',
                user_agent           TEXT NOT NULL DEFAULT '',
                must_change_password INTEGER NOT NULL DEFAULT 0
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
            """
            CREATE TABLE IF NOT EXISTS users (
                username_lc          TEXT PRIMARY KEY,
                username             TEXT NOT NULL UNIQUE,
                password_hash        TEXT NOT NULL DEFAULT '',
                email                TEXT NOT NULL DEFAULT '',
                is_admin             INTEGER NOT NULL DEFAULT 0,
                must_change_password INTEGER NOT NULL DEFAULT 0,
                password_updated_ts  INTEGER,
                created_ts           INTEGER NOT NULL,
                updated_ts           INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS password_resets (
                token_hash   TEXT PRIMARY KEY,
                username     TEXT NOT NULL,
                username_lc  TEXT NOT NULL,
                created_ts   INTEGER NOT NULL,
                expires_ts   INTEGER NOT NULL,
                used_ts      INTEGER,
                requested_ip TEXT NOT NULL DEFAULT '',
                created_by   TEXT NOT NULL DEFAULT 'self'
            )
            """
        )

        # Online-safe migrations for existing databases
        user_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()
        }
        if "is_admin" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0"
            )
        if "must_change_password" not in user_cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
            )

        sess_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(sessions)").fetchall()
        }
        if "must_change_password" not in sess_cols:
            conn.execute(
                "ALTER TABLE sessions ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
            )

        # Ensure the bootstrap admin account has is_admin=1 if no admin exists yet
        admin_cnt_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM users WHERE is_admin = 1"
        ).fetchone()
        if not admin_cnt_row or int(admin_cnt_row["cnt"]) == 0:
            conn.execute(
                "UPDATE users SET is_admin = 1 WHERE username_lc = ?",
                (HOME_ADMIN_USER.lower(),),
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
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_email ON users(LOWER(email))"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_password_resets_user ON password_resets(username_lc, expires_ts)"
        )


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _normalize_ip(ip_address: str | None) -> str:
    return (ip_address or "unknown").strip()[:64] or "unknown"


def _normalize_scope(scope: str | None) -> str:
    clean = (scope or "").strip().lower()
    if clean in ("admin", "reset"):
        return clean
    return "user"


def _normalize_attempted_user(username: str | None) -> str:
    clean = (username or "").strip()[:64]
    return clean if clean else "(blank)"


def _normalize_email(email: str | None) -> str:
    return (email or "").strip().lower()[:160]


def is_valid_email(email: str | None) -> bool:
    clean = _normalize_email(email)
    return bool(clean and _EMAIL_RE.match(clean))


def validate_username(username: str | None) -> str | None:
    """Validate a new account username. Returns error message or None if valid."""
    clean = (username or "").strip()
    if not clean:
        return "Username is required."
    if len(clean) < 2 or len(clean) > 32:
        return "Username must be between 2 and 32 characters."
    if not _USERNAME_RE.match(clean):
        return "Username must start with a letter or number and contain only letters, numbers, dots, underscores, or hyphens."
    if clean.lower() in _RESERVED_USERNAMES:
        return f"Username '{clean}' is reserved."
    return None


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


def has_any_users() -> bool:
    """Return True if at least one user with an Argon2id password exists in SQLite."""
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM users WHERE password_hash != '' LIMIT 1"
        ).fetchone()
    return row is not None


def is_admin_user(username: str | None) -> bool:
    """Return True if username has is_admin=1 in SQLite."""
    clean = (username or "").strip()
    if not clean:
        return False
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT is_admin FROM users WHERE username_lc = ?",
            (clean.lower(),),
        ).fetchone()
    if row is not None:
        return bool(row["is_admin"])
    return False


def user_requires_password_change(username: str | None) -> bool:
    """Return True if the user account has must_change_password=1."""
    clean = (username or "").strip()
    if not clean:
        return False
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT must_change_password FROM users WHERE username_lc = ?",
            (clean.lower(),),
        ).fetchone()
    return bool(row and row["must_change_password"])


def rate_limit_scope(username: str | None) -> str:
    return "admin" if is_admin_user(username) else "user"


def is_admin_exempt_ip(ip_address: str | None) -> bool:
    clean = _normalize_ip(ip_address)
    try:
        addr = ipaddress.ip_address(clean)
    except ValueError:
        return False
    return any(addr in net for net in _ADMIN_EXEMPT_NETWORKS)


def hash_password(password: str) -> str:
    return _PH.hash(password)


def verify_password_hash(password_hash: str, password: str) -> tuple[bool, bool]:
    """Verify password against an Argon2id hash. Returns (is_valid, needs_rehash)."""
    if not password_hash:
        return False, False
    try:
        _PH.verify(password_hash, password)
        return True, bool(_PH.check_needs_rehash(password_hash))
    except (VerifyMismatchError, VerificationError, InvalidHash):
        return False, False


def validate_new_password(password: str, confirm: str | None = None) -> str | None:
    """Validate password length and confirmation. Returns error message or None if valid."""
    if not password:
        return "Password cannot be blank."
    if len(password) < HOME_PASSWORD_MIN_LEN:
        return f"Password must be at least {HOME_PASSWORD_MIN_LEN} characters long."
    if len(password) > HOME_PASSWORD_MAX_LEN:
        return f"Password must be no more than {HOME_PASSWORD_MAX_LEN} characters long."
    if not password.strip():
        return "Password cannot consist only of whitespace."
    if confirm is not None and not secrets.compare_digest(password, confirm):
        return "New password and confirmation do not match."
    return None


def build_reset_url(raw_token: str, base_url: str | None = None) -> str:
    root = (base_url or HOME_PUBLIC_BASE_URL).strip().rstrip("/")
    return f"{root}/home/reset-password?token={quote(raw_token, safe='')}"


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
    max_window_min = max(HOME_LOGIN_WINDOW_MIN, HOME_RESET_WINDOW_MIN)
    window_cutoff = now_ts - (max_window_min * 60)
    conn.execute(
        """
        DELETE FROM ip_rate_limits
        WHERE (locked_until > 0 AND locked_until <= ?)
           OR (locked_until = 0 AND first_fail_ts < ?)
        """,
        (now_ts, window_cutoff),
    )


def _prune_expired_resets_in_conn(conn: sqlite3.Connection, now_ts: int) -> None:
    purge_cutoff = now_ts - (7 * 86400)
    conn.execute(
        """
        DELETE FROM password_resets
        WHERE (used_ts IS NOT NULL AND used_ts < ?)
           OR expires_ts < ?
        """,
        (purge_cutoff, purge_cutoff),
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


def _row_to_user_dict(row: sqlite3.Row) -> dict:
    has_db_pw = bool(row["password_hash"])
    is_adm = bool(row["is_admin"])
    return {
        "username": row["username"],
        "display_name": format_display_name(row["username"]),
        "is_admin": is_adm,
        "role": "Admin" if is_adm else "User",
        "email": row["email"] or "",
        "must_change_password": bool(row["must_change_password"]),
        "has_db_password": has_db_pw,
        "password_source": "Argon2id" if has_db_pw else "Unset",
        "password_updated_ts": row["password_updated_ts"],
        "password_updated_time": format_brisbane_ts(row["password_updated_ts"]),
        "created_ts": row["created_ts"],
        "created_time": format_brisbane_ts(row["created_ts"]),
    }


def authenticate_user(username: str, password: str) -> str | None:
    """Authenticate username/password against SQLite Argon2id hashes only."""
    clean_u = (username or "").strip()
    if not clean_u or not password:
        verify_password_hash(_get_dummy_hash(), password or "x")
        return None

    init_db()
    lc = clean_u.lower()
    now_ts = int(time.time())

    with _connect() as conn:
        row = conn.execute(
            "SELECT username, password_hash FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()

        if row and row["password_hash"]:
            ok, needs_rehash = verify_password_hash(row["password_hash"], password)
            if not ok:
                return None
            if needs_rehash:
                new_hash = hash_password(password)
                conn.execute(
                    "UPDATE users SET password_hash = ?, updated_ts = ? WHERE username_lc = ?",
                    (new_hash, now_ts, lc),
                )
            return str(row["username"])

    # Equalize response timing for unknown usernames
    verify_password_hash(_get_dummy_hash(), password)
    return None


def get_user_record(username: str) -> dict | None:
    clean_u = (username or "").strip()
    if not clean_u:
        return None
    init_db()
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username_lc = ?",
            (clean_u.lower(),),
        ).fetchone()
    if not row:
        return None
    return _row_to_user_dict(row)


def find_user_for_reset(identifier: str) -> dict | None:
    """Locate an account by username OR recovery email (case-insensitive)."""
    clean = (identifier or "").strip()
    if not clean:
        return None
    init_db()
    lc = clean.lower()

    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE username_lc = ? OR (email != '' AND LOWER(email) = ?)",
            (lc, lc),
        ).fetchone()

    if not row:
        return None
    return _row_to_user_dict(row)


def create_user(
    username: str,
    password: str,
    confirm_password: str | None = None,
    email: str = "",
    is_admin: bool = False,
    must_change_password: bool = True,
    acted_by: str = "admin",
    ip_address: str = "local",
) -> tuple[bool, str, dict | None]:
    """Create a new Argon2id user account in SQLite."""
    u_err = validate_username(username)
    if u_err:
        return False, u_err, None

    pw_err = validate_new_password(password, confirm_password)
    if pw_err:
        return False, pw_err, None

    clean_u = username.strip()
    lc = clean_u.lower()
    clean_email = _normalize_email(email)
    if clean_email and not is_valid_email(clean_email):
        return False, "Please enter a valid email address.", None

    init_db()
    now_ts = int(time.time())
    clean_ip = _normalize_ip(ip_address)
    pw_hash = hash_password(password)
    adm_int = 1 if is_admin else 0
    mcp_int = 1 if must_change_password else 0

    with _connect() as conn:
        existing = conn.execute(
            "SELECT username FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()
        if existing:
            return False, f"Account '{existing['username']}' already exists.", None

        if clean_email:
            dup = conn.execute(
                "SELECT username FROM users WHERE LOWER(email) = ?",
                (clean_email,),
            ).fetchone()
            if dup:
                return (
                    False,
                    f"Email is already assigned to account '{dup['username']}'.",
                    None,
                )

        conn.execute(
            """
            INSERT INTO users (
                username_lc, username, password_hash, email, is_admin,
                must_change_password, password_updated_ts, created_ts, updated_ts
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lc, clean_u, pw_hash, clean_email, adm_int, mcp_int, now_ts, now_ts, now_ts),
        )

        role_txt = "Admin" if adm_int else "User"
        flags_txt = ", change password on next login" if mcp_int else ""
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'user_created', NULL, ?, ?)
            """,
            (now_ts, clean_u, clean_ip, f"Account created by {acted_by} ({role_txt}{flags_txt})"),
        )
        _trim_audit_log(conn)

    return True, f"Account '{clean_u}' created.", get_user_record(clean_u)


def delete_user(
    username: str,
    acted_by: str = "admin",
    ip_address: str = "local",
) -> tuple[bool, str, dict | None]:
    """Delete a user account, revoking active sessions and preventing self/last-admin lockout."""
    clean_u = (username or "").strip()
    if not clean_u:
        return False, "Username is required.", None

    init_db()
    now_ts = int(time.time())
    lc = clean_u.lower()
    actor_lc = (acted_by or "").strip().lower()
    clean_ip = _normalize_ip(ip_address)

    with _connect() as conn:
        row = conn.execute(
            "SELECT username, username_lc, is_admin FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()
        if not row:
            return False, f"User '{clean_u}' not found.", None

        canonical_u = row["username"]

        if actor_lc and actor_lc == lc:
            return False, "You cannot delete your own signed-in account.", None

        if row["is_admin"]:
            admin_cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE is_admin = 1"
            ).fetchone()
            if not admin_cnt_row or int(admin_cnt_row["cnt"]) <= 1:
                return False, "Cannot delete the last administrator account.", None

        sess_rows = conn.execute(
            "SELECT token_hash FROM sessions WHERE LOWER(username) = ?",
            (lc,),
        ).fetchall()
        revoked = len(sess_rows)
        if revoked:
            conn.execute("DELETE FROM sessions WHERE LOWER(username) = ?", (lc,))

        conn.execute("DELETE FROM password_resets WHERE username_lc = ?", (lc,))
        conn.execute("DELETE FROM users WHERE username_lc = ?", (lc,))

        sess_note = f"; {revoked} active session(s) revoked" if revoked else ""
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'user_deleted', NULL, ?, ?)
            """,
            (now_ts, canonical_u, clean_ip, f"Account deleted by {acted_by}{sess_note}"),
        )
        _trim_audit_log(conn)

    return (
        True,
        f"Account '{canonical_u}' deleted.",
        {"username": canonical_u, "revoked_sessions": revoked},
    )


def set_user_must_change_password(
    username: str,
    required: bool,
    acted_by: str = "admin",
    ip_address: str = "local",
) -> tuple[bool, str, dict | None]:
    """Toggle 'Change password on next login'. Leaves existing active sessions intact when enabling."""
    clean_u = (username or "").strip()
    if not clean_u:
        return False, "Username is required.", None

    init_db()
    now_ts = int(time.time())
    lc = clean_u.lower()
    clean_ip = _normalize_ip(ip_address)
    flag_int = 1 if required else 0

    with _connect() as conn:
        row = conn.execute(
            "SELECT username FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()
        if not row:
            return False, f"User '{clean_u}' not found.", None

        canonical_u = row["username"]
        conn.execute(
            "UPDATE users SET must_change_password = ?, updated_ts = ? WHERE username_lc = ?",
            (flag_int, now_ts, lc),
        )

        # If admin clears the requirement, also unblock any session currently waiting on /home/password
        if not required:
            conn.execute(
                "UPDATE sessions SET must_change_password = 0 WHERE LOWER(username) = ?",
                (lc,),
            )

        detail = (
            f"Password change required on next login (set by {acted_by})"
            if required
            else f"Password change requirement cleared by {acted_by}"
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'password_policy', NULL, ?, ?)
            """,
            (now_ts, canonical_u, clean_ip, detail),
        )
        _trim_audit_log(conn)

    msg = (
        f"{canonical_u} will be prompted to change password on next login."
        if required
        else f"Next-login password change cleared for {canonical_u}."
    )
    return True, msg, get_user_record(canonical_u)


def set_user_email(
    username: str,
    email: str,
    acted_by: str = "admin",
    ip_address: str = "local",
) -> tuple[bool, str, dict | None]:
    """Set or clear (pass empty string) a user's recovery email address."""
    clean_u = (username or "").strip()
    if not clean_u:
        return False, "Username is required.", None

    clean_email = _normalize_email(email)
    if clean_email and not is_valid_email(clean_email):
        return False, "Please enter a valid email address.", None

    init_db()
    now_ts = int(time.time())
    lc = clean_u.lower()
    clean_ip = _normalize_ip(ip_address)

    with _connect() as conn:
        existing = conn.execute(
            "SELECT * FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()
        if not existing:
            return False, f"Unknown user: {clean_u}", None

        if clean_email:
            dup = conn.execute(
                "SELECT username FROM users WHERE LOWER(email) = ? AND username_lc != ?",
                (clean_email, lc),
            ).fetchone()
            if dup:
                return (
                    False,
                    f"Email is already assigned to account '{dup['username']}'.",
                    None,
                )

        conn.execute(
            "UPDATE users SET email = ?, updated_ts = ? WHERE username_lc = ?",
            (clean_email, now_ts, lc),
        )
        detail = (
            f"Recovery email set by {acted_by}"
            if clean_email
            else f"Recovery email cleared by {acted_by}"
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'email_updated', NULL, ?, ?)
            """,
            (now_ts, existing["username"], clean_ip, detail),
        )
        _trim_audit_log(conn)

    return (
        True,
        "Recovery email updated." if clean_email else "Recovery email cleared.",
        get_user_record(existing["username"]),
    )


def revoke_all_user_sessions(
    username: str,
    exclude_raw_token: str | None = None,
    acted_by: str = "system",
) -> int:
    """Revoke all active sessions for username, optionally preserving one current session."""
    clean_u = (username or "").strip()
    if not clean_u:
        return 0
    init_db()
    now_ts = int(time.time())
    lc = clean_u.lower()
    exclude_hash = _hash_token(exclude_raw_token) if exclude_raw_token else None

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT token_hash, username, login_ts, ip_address
            FROM sessions
            WHERE LOWER(username) = ?
            """,
            (lc,),
        ).fetchall()

        revoked = 0
        for row in rows:
            if exclude_hash and secrets.compare_digest(row["token_hash"], exclude_hash):
                continue
            duration = max(0, now_ts - row["login_ts"])
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (row["token_hash"],))
            conn.execute(
                """
                INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
                VALUES (?, ?, 'logout', ?, ?, ?)
                """,
                (now_ts, row["username"], duration, row["ip_address"], f"Revoked ({acted_by})"),
            )
            revoked += 1

        if revoked:
            _trim_audit_log(conn)
    return revoked


def change_user_password(
    username: str,
    current_password: str,
    new_password: str,
    confirm_password: str | None = None,
    current_raw_token: str | None = None,
    ip_address: str = "unknown",
) -> tuple[bool, str, int]:
    """Self-service password change. Clears must_change_password on user & current session."""
    clean_u = (username or "").strip()
    if not clean_u:
        return False, "Not signed in.", 0

    matched = authenticate_user(clean_u, current_password)
    if not matched:
        init_db()
        now_ts = int(time.time())
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
                VALUES (?, ?, 'failed_login', NULL, ?, ?)
                """,
                (now_ts, clean_u, _normalize_ip(ip_address), "Password change rejected (wrong current password)"),
            )
            _trim_audit_log(conn)
        return False, "Current password is incorrect.", 0

    pw_err = validate_new_password(new_password, confirm_password)
    if pw_err:
        return False, pw_err, 0

    if secrets.compare_digest(current_password, new_password):
        return False, "New password must be different from your current password.", 0

    new_hash = hash_password(new_password)
    now_ts = int(time.time())
    lc = matched.lower()
    clean_ip = _normalize_ip(ip_address)
    current_hash = _hash_token(current_raw_token) if current_raw_token else None

    with _connect() as conn:
        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, must_change_password = 0, password_updated_ts = ?, updated_ts = ?
            WHERE username_lc = ?
            """,
            (new_hash, now_ts, now_ts, lc),
        )
        if current_hash:
            conn.execute(
                "UPDATE sessions SET must_change_password = 0 WHERE token_hash = ?",
                (current_hash,),
            )
        conn.execute(
            "UPDATE password_resets SET used_ts = ? WHERE username_lc = ? AND used_ts IS NULL",
            (now_ts, lc),
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'password_change', NULL, ?, ?)
            """,
            (now_ts, matched, clean_ip, "Password changed (Argon2id)"),
        )
        _trim_audit_log(conn)

    revoked = revoke_all_user_sessions(
        matched,
        exclude_raw_token=current_raw_token,
        acted_by="password change",
    )
    return True, "Your password has been updated.", revoked


def set_user_password_direct(
    username: str,
    new_password: str,
    acted_by: str = "cli",
    ip_address: str = "local",
    revoke_sessions: bool = True,
    must_change_password: bool = False,
) -> tuple[bool, str]:
    """Administrative/CLI password set for an existing SQLite user."""
    clean_u = (username or "").strip()
    if not clean_u:
        return False, "Username is required."

    pw_err = validate_new_password(new_password)
    if pw_err:
        return False, pw_err

    init_db()
    now_ts = int(time.time())
    lc = clean_u.lower()
    clean_ip = _normalize_ip(ip_address)
    mcp_int = 1 if must_change_password else 0

    with _connect() as conn:
        row = conn.execute(
            "SELECT username FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()
        if not row:
            return False, f"Unknown user: {clean_u}"

        canonical_u = row["username"]
        new_hash = hash_password(new_password)
        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, must_change_password = ?, password_updated_ts = ?, updated_ts = ?
            WHERE username_lc = ?
            """,
            (new_hash, mcp_int, now_ts, now_ts, lc),
        )
        conn.execute(
            "UPDATE password_resets SET used_ts = ? WHERE username_lc = ? AND used_ts IS NULL",
            (now_ts, lc),
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'password_reset', NULL, ?, ?)
            """,
            (now_ts, canonical_u, clean_ip, f"Password set by {acted_by} (Argon2id)"),
        )
        _trim_audit_log(conn)

    if revoke_sessions:
        revoke_all_user_sessions(canonical_u, acted_by=f"password set by {acted_by}")
    return True, f"Password updated for '{canonical_u}'."


def check_and_record_reset_rate_limit(ip_address: str) -> dict | None:
    """Enforce per-IP rate limiting on forgot-password requests. Returns lockout dict if blocked, else None."""
    init_db()
    now_ts = int(time.time())
    clean_ip = _normalize_ip(ip_address)
    window_sec = HOME_RESET_WINDOW_MIN * 60
    lockout_sec = HOME_LOGIN_LOCKOUT_MIN * 60

    with _connect() as conn:
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        row = conn.execute(
            """
            SELECT fail_count, first_fail_ts, locked_until
            FROM ip_rate_limits
            WHERE ip_address = ? AND scope = 'reset'
            """,
            (clean_ip,),
        ).fetchone()

        if row and row["locked_until"] > now_ts:
            retry_after = max(1, row["locked_until"] - now_ts)
            return {
                "locked": True,
                "scope": "reset",
                "ip_address": clean_ip,
                "retry_after_sec": retry_after,
                "retry_after_text": format_duration(retry_after),
            }

        if not row or (now_ts - row["first_fail_ts"] >= window_sec):
            req_count = 1
            first_ts = now_ts
        else:
            req_count = int(row["fail_count"]) + 1
            first_ts = int(row["first_fail_ts"])

        locked_until = 0
        if req_count > HOME_RESET_MAX_REQUESTS:
            locked_until = now_ts + lockout_sec

        conn.execute(
            """
            INSERT INTO ip_rate_limits (
                ip_address, scope, fail_count, first_fail_ts, last_fail_ts, locked_until, last_username
            )
            VALUES (?, 'reset', ?, ?, ?, ?, '(reset)')
            ON CONFLICT(ip_address, scope) DO UPDATE SET
                fail_count    = excluded.fail_count,
                first_fail_ts = excluded.first_fail_ts,
                last_fail_ts  = excluded.last_fail_ts,
                locked_until  = excluded.locked_until,
                last_username = excluded.last_username
            """,
            (clean_ip, req_count, first_ts, now_ts, locked_until),
        )

        if locked_until > 0:
            retry_after = max(1, locked_until - now_ts)
            return {
                "locked": True,
                "scope": "reset",
                "ip_address": clean_ip,
                "retry_after_sec": retry_after,
                "retry_after_text": format_duration(retry_after),
            }
    return None


def create_password_reset_token(
    username: str,
    requested_ip: str = "unknown",
    created_by: str = "self",
    ttl_min: int | None = None,
) -> dict:
    """Issue a single-use 256-bit reset token (stored hashed) and invalidate any prior open token for username."""
    clean_u = (username or "").strip()
    if not clean_u:
        raise ValueError("Username is required.")

    init_db()
    now_ts = int(time.time())
    effective_ttl = max(5, int(ttl_min or HOME_RESET_TTL_MIN))
    expires_ts = now_ts + (effective_ttl * 60)
    raw_token = secrets.token_urlsafe(32)
    token_hash = _hash_token(raw_token)
    lc = clean_u.lower()
    clean_ip = _normalize_ip(requested_ip)

    with _connect() as conn:
        _prune_expired_resets_in_conn(conn, now_ts)
        row = conn.execute(
            "SELECT username, email FROM users WHERE username_lc = ?",
            (lc,),
        ).fetchone()
        if not row:
            raise ValueError(f"Unknown user: {clean_u}")

        canonical_u = row["username"]
        email = row["email"] or ""

        conn.execute(
            "UPDATE password_resets SET used_ts = ? WHERE username_lc = ? AND used_ts IS NULL",
            (now_ts, lc),
        )
        conn.execute(
            """
            INSERT INTO password_resets (
                token_hash, username, username_lc, created_ts, expires_ts, used_ts, requested_ip, created_by
            )
            VALUES (?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (token_hash, canonical_u, lc, now_ts, expires_ts, clean_ip, created_by),
        )
        detail = (
            f"Reset link generated by {created_by} ({effective_ttl}m TTL)"
            if created_by != "self"
            else f"Password reset requested ({effective_ttl}m TTL)"
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'reset_requested', NULL, ?, ?)
            """,
            (now_ts, canonical_u, clean_ip, detail),
        )
        _trim_audit_log(conn)

    return {
        "raw_token": raw_token,
        "reset_url": build_reset_url(raw_token),
        "username": canonical_u,
        "display_name": format_display_name(canonical_u),
        "email": email,
        "ttl_min": effective_ttl,
        "expires_ts": expires_ts,
        "expires_time": format_brisbane_ts(expires_ts),
    }


def peek_password_reset_token(raw_token: str | None) -> dict | None:
    """Validate an unconsumed, unexpired reset token without consuming it."""
    token = (raw_token or "").strip()
    if not token or len(token) < 20:
        return None
    init_db()
    now_ts = int(time.time())
    token_hash = _hash_token(token)

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT pr.username, pr.username_lc, pr.created_ts, pr.expires_ts, pr.used_ts, pr.created_by
            FROM password_resets pr
            JOIN users u ON u.username_lc = pr.username_lc
            WHERE pr.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if not row or row["used_ts"] is not None or row["expires_ts"] <= now_ts:
            return None

    rem_sec = max(1, int(row["expires_ts"]) - now_ts)
    return {
        "username": row["username"],
        "display_name": format_display_name(row["username"]),
        "expires_ts": row["expires_ts"],
        "expires_time": format_brisbane_ts(row["expires_ts"]),
        "remaining_sec": rem_sec,
        "remaining_text": format_duration(rem_sec),
        "created_by": row["created_by"],
    }


def complete_password_reset(
    raw_token: str,
    new_password: str,
    confirm_password: str | None = None,
    ip_address: str = "unknown",
) -> tuple[bool, str, dict | None]:
    """Consume a valid reset token, store new Argon2id hash, clear must_change_password, and revoke sessions."""
    token = (raw_token or "").strip()
    if not token:
        return False, "Reset link is invalid or has expired.", None

    pw_err = validate_new_password(new_password, confirm_password)
    if pw_err:
        return False, pw_err, None

    init_db()
    now_ts = int(time.time())
    token_hash = _hash_token(token)
    clean_ip = _normalize_ip(ip_address)

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT pr.username, pr.username_lc, pr.expires_ts, pr.used_ts, pr.created_by
            FROM password_resets pr
            JOIN users u ON u.username_lc = pr.username_lc
            WHERE pr.token_hash = ?
            """,
            (token_hash,),
        ).fetchone()
        if not row or row["used_ts"] is not None or row["expires_ts"] <= now_ts:
            return False, "This reset link is invalid or has expired. Please request a new one.", None

        canonical_u = row["username"]
        lc = row["username_lc"]
        new_hash = hash_password(new_password)

        conn.execute(
            """
            UPDATE users
            SET password_hash = ?, must_change_password = 0, password_updated_ts = ?, updated_ts = ?
            WHERE username_lc = ?
            """,
            (new_hash, now_ts, now_ts, lc),
        )
        conn.execute(
            "UPDATE password_resets SET used_ts = ? WHERE username_lc = ? AND used_ts IS NULL",
            (now_ts, lc),
        )
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'password_reset', NULL, ?, ?)
            """,
            (now_ts, canonical_u, clean_ip, "Password reset via one-time link (Argon2id)"),
        )
        _trim_audit_log(conn)

        user_row = conn.execute("SELECT email FROM users WHERE username_lc = ?", (lc,)).fetchone()
        email = user_row["email"] if user_row else ""

    revoked = revoke_all_user_sessions(canonical_u, acted_by="password reset")
    return (
        True,
        "Your password has been reset. Please sign in with your new password.",
        {
            "username": canonical_u,
            "display_name": format_display_name(canonical_u),
            "email": email or "",
            "revoked_sessions": revoked,
        },
    )


def prune_expired_sessions() -> int:
    init_db()
    now_ts = int(time.time())
    with _connect() as conn:
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        _prune_expired_resets_in_conn(conn, now_ts)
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
    """Create a new login session, capturing must_change_password from the user's current flag."""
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
        _prune_expired_resets_in_conn(conn, now_ts)

        u_row = conn.execute(
            "SELECT must_change_password FROM users WHERE username_lc = ?",
            (username.strip().lower(),),
        ).fetchone()
        must_change = 1 if (u_row and u_row["must_change_password"]) else 0

        conn.execute(
            "DELETE FROM ip_rate_limits WHERE ip_address = ? AND scope = ?",
            (clean_ip, scope),
        )
        conn.execute(
            """
            INSERT INTO sessions (
                token_hash, session_id, username, login_ts, last_seen_ts,
                ip_address, user_agent, must_change_password
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (token_hash, session_id, username, now_ts, now_ts, clean_ip, clean_ua, must_change),
        )
        detail = "Signed in (password change required)" if must_change else "Signed in"
        conn.execute(
            """
            INSERT INTO auth_events (event_ts, username, event_type, duration_sec, ip_address, detail)
            VALUES (?, ?, 'login', NULL, ?, ?)
            """,
            (now_ts, username, clean_ip, detail),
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
            SELECT s.session_id, s.username, s.login_ts, s.last_seen_ts,
                   s.ip_address, s.user_agent, s.must_change_password,
                   u.is_admin
            FROM sessions s
            JOIN users u ON LOWER(s.username) = u.username_lc
            WHERE s.token_hash = ?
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
        "is_admin": bool(row["is_admin"]),
        "must_change_password": bool(row["must_change_password"]),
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
) -> dict:
    init_db()
    now_ts = int(time.time())
    current_hash = _hash_token(current_raw_token) if current_raw_token else None

    with _connect() as conn:
        _prune_expired_in_conn(conn, now_ts)
        _prune_stale_rate_limits_in_conn(conn, now_ts)
        _prune_expired_resets_in_conn(conn, now_ts)
        session_rows = conn.execute(
            """
            SELECT s.token_hash, s.session_id, s.username, s.login_ts, s.last_seen_ts,
                   s.ip_address, s.user_agent, s.must_change_password,
                   COALESCE(u.is_admin, 0) AS is_admin
            FROM sessions s
            LEFT JOIN users u ON LOWER(s.username) = u.username_lc
            ORDER BY s.login_ts DESC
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
        user_rows = conn.execute(
            """
            SELECT username_lc, username, password_hash, email, is_admin,
                   must_change_password, password_updated_ts, created_ts
            FROM users
            ORDER BY is_admin DESC, username_lc ASC
            """
        ).fetchall()
        pending_reset_rows = conn.execute(
            """
            SELECT DISTINCT username_lc
            FROM password_resets
            WHERE used_ts IS NULL AND expires_ts > ?
            """,
            (now_ts,),
        ).fetchall()

    pending_reset_set = {row["username_lc"] for row in pending_reset_rows}

    active_sessions = []
    active_by_user: dict[str, dict] = {}
    current_username_lc = ""
    for row in session_rows:
        duration_sec = max(0, now_ts - row["login_ts"])
        idle_sec = max(0, now_ts - row["last_seen_ts"])
        uname_lc = (row["username"] or "").strip().lower()
        is_current = bool(current_hash and secrets.compare_digest(row["token_hash"], current_hash))
        if is_current:
            current_username_lc = uname_lc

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
                "is_admin": bool(row["is_admin"]),
                "must_change_password": bool(row["must_change_password"]),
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
                "is_current": is_current,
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

    admin_count = sum(1 for row in user_rows if row["is_admin"])
    configured_users = []
    for u_row in user_rows:
        uname = u_row["username"]
        lc = u_row["username_lc"]
        adm = bool(u_row["is_admin"])
        act = active_by_user.get(lc)
        act_count = int(act["count"]) if act else 0
        has_db_pw = bool(u_row["password_hash"])
        pw_updated_ts = u_row["password_updated_ts"]

        last_ts: int | None = None
        last_ip: str | None = None
        if lc in last_login_by_user:
            last_ts, last_ip = last_login_by_user[lc]
        if act and act["latest_login_ts"] is not None:
            if last_ts is None or int(act["latest_login_ts"]) > last_ts:
                last_ts = int(act["latest_login_ts"])
                last_ip = act["latest_login_ip"] or last_ip

        last_seen_ts = int(act["latest_seen_ts"]) if (act and act["latest_seen_ts"] is not None) else None
        is_self = bool(current_username_lc and lc == current_username_lc)
        can_delete = (not is_self) and (not adm or admin_count > 1)

        configured_users.append(
            {
                "username": uname,
                "display_name": format_display_name(uname),
                "is_admin": adm,
                "role": "Admin" if adm else "User",
                "email": u_row["email"] or "",
                "must_change_password": bool(u_row["must_change_password"]),
                "has_db_password": has_db_pw,
                "password_source": "Argon2id" if has_db_pw else "Unset",
                "password_updated_ts": pw_updated_ts,
                "password_updated_time": format_brisbane_ts(pw_updated_ts),
                "created_ts": u_row["created_ts"],
                "created_time": format_brisbane_ts(u_row["created_ts"]),
                "has_pending_reset": lc in pending_reset_set,
                "active_sessions": act_count,
                "is_online": act_count > 0,
                "is_self": is_self,
                "can_delete": can_delete,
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
        "admin_count": admin_count,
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
            "password_min_len": HOME_PASSWORD_MIN_LEN,
            "reset_ttl_min": HOME_RESET_TTL_MIN,
        },
    }


def _main() -> None:
    parser = argparse.ArgumentParser(description="WeatherWall /home auth, user, password, and lockout CLI")
    parser.add_argument("--status", action="store_true", help="Show users, active sessions, and locked IPs")
    parser.add_argument("--unlock", metavar="IP", help="Unlock a specific IP address")
    parser.add_argument("--unlock-all", action="store_true", help="Unlock all locked IP addresses")
    parser.add_argument(
        "--create-user",
        metavar="USERNAME",
        help="Interactively create a new Argon2id user account",
    )
    parser.add_argument("--email", default="", help="Optional recovery email for --create-user")
    parser.add_argument("--admin", action="store_true", help="Grant admin role when using --create-user")
    parser.add_argument(
        "--no-force-change",
        action="store_true",
        help="Do not require password change on next login for --create-user",
    )
    parser.add_argument(
        "--delete-user",
        metavar="USERNAME",
        help="Delete a user account and revoke its sessions",
    )
    parser.add_argument(
        "--force-password-change",
        metavar="USERNAME",
        help="Require USERNAME to change password on next login",
    )
    parser.add_argument(
        "--clear-password-change",
        metavar="USERNAME",
        help="Clear the next-login password change requirement for USERNAME",
    )
    parser.add_argument(
        "--set-email",
        nargs=2,
        metavar=("USERNAME", "EMAIL"),
        help="Set recovery email for USERNAME (pass '' to clear)",
    )
    parser.add_argument(
        "--set-password",
        metavar="USERNAME",
        help="Interactively set an Argon2id password for USERNAME",
    )
    parser.add_argument(
        "--create-reset",
        metavar="USERNAME",
        help="Generate a one-time password reset link for USERNAME",
    )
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

    if args.create_user:
        pw1 = getpass.getpass(f"Password for {args.create_user} (min {HOME_PASSWORD_MIN_LEN} chars): ")
        pw2 = getpass.getpass("Confirm password: ")
        ok, msg, _rec = create_user(
            username=args.create_user,
            password=pw1,
            confirm_password=pw2,
            email=args.email,
            is_admin=args.admin,
            must_change_password=not args.no_force_change,
            acted_by="cli",
            ip_address="local",
        )
        print(msg)
        if not ok:
            raise SystemExit(1)
        return

    if args.delete_user:
        ok, msg, _info = delete_user(args.delete_user, acted_by="cli", ip_address="local")
        print(msg)
        if not ok:
            raise SystemExit(1)
        return

    if args.force_password_change:
        ok, msg, _rec = set_user_must_change_password(
            args.force_password_change, True, acted_by="cli", ip_address="local"
        )
        print(msg)
        if not ok:
            raise SystemExit(1)
        return

    if args.clear_password_change:
        ok, msg, _rec = set_user_must_change_password(
            args.clear_password_change, False, acted_by="cli", ip_address="local"
        )
        print(msg)
        if not ok:
            raise SystemExit(1)
        return

    if args.set_email:
        uname, email = args.set_email
        ok, msg, _rec = set_user_email(uname, email, acted_by="cli", ip_address="local")
        print(msg)
        if not ok:
            raise SystemExit(1)
        return

    if args.set_password:
        pw1 = getpass.getpass(f"New password for {args.set_password} (min {HOME_PASSWORD_MIN_LEN} chars): ")
        pw2 = getpass.getpass("Confirm new password: ")
        err = validate_new_password(pw1, pw2)
        if err:
            print(f"Error: {err}")
            raise SystemExit(1)
        ok, msg = set_user_password_direct(args.set_password, pw1, acted_by="cli")
        print(msg)
        if not ok:
            raise SystemExit(1)
        return

    if args.create_reset:
        info = create_password_reset_token(args.create_reset, requested_ip="local", created_by="cli")
        print(f"Reset link for {info['username']} (expires {info['expires_time']} AEST):")
        print(info["reset_url"])
        return

    snap = get_admin_snapshot(event_limit=10)
    print(f"Users: {snap['configured_user_count']} (admins: {snap['admin_count']})")
    for u in snap["configured_users"]:
        flag = " [FORCE PW CHANGE]" if u["must_change_password"] else ""
        print(f"  - {u['username']} ({u['role']}, {u['password_source']}, email: {u['email'] or 'none'}){flag}")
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