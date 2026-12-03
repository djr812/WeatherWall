"""Systemd, MySQL freshness, disk usage, journald warnings, and watchdog collector for /home/admin."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import hk1000_watchdog
from poll_hk1000 import connect_db

BRISBANE_TZ = timezone(timedelta(hours=10))

CORE_SERVICES = (
    "weatherwall.service",
    "weewx.service",
)
TIMERS = (
    "goodwe-poller.timer",
    "weatherwall-hk1000.timer",
    "weatherwall-hk1000-watchdog.timer",
)
ALL_JOURNAL_UNITS = (
    "weatherwall",
    "weewx",
    "goodwe-poller",
    "weatherwall-hk1000",
    "weatherwall-hk1000-watchdog",
)
MYSQL_CHECKS = (
    ("archive", 10.0),
    ("meter_archive", 3.0),
    ("solar_archive", 10.0),
)
DISK_WARN_PCT = 80
DISK_FAIL_PCT = 90

_PRIORITY_MAP = {
    "0": ("EMERG", "crit"),
    "1": ("ALERT", "crit"),
    "2": ("CRIT", "crit"),
    "3": ("ERROR", "crit"),
    "4": ("WARN", "warn"),
    "5": ("NOTICE", "dc"),
    "6": ("INFO", ""),
    "7": ("DEBUG", ""),
}

_ALLOWED_SINCE = {
    "6h": "6 hours ago",
    "24h": "24 hours ago",
    "7d": "7 days ago",
}


def _fmt_ts(ts: int | float | None) -> str:
    if not ts:
        return "--"
    dt = datetime.fromtimestamp(float(ts), BRISBANE_TZ)
    hour12 = dt.hour % 12 or 12
    period = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%d %b %Y')}, {hour12}:{dt.minute:02d}:{dt.second:02d} {period}"


def _run_cmd(cmd: list[str], timeout: float = 6.0) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except Exception as exc:
        return 1, "", str(exc)


def _systemctl_show(unit: str, props: tuple[str, ...]) -> dict[str, str]:
    cmd = ["systemctl", "show", unit, "--no-pager"]
    for p in props:
        cmd.extend(["-p", p])
    rc, out, _err = _run_cmd(cmd)
    data: dict[str, str] = {}
    if rc != 0:
        return data
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            data[k.strip()] = v.strip()
    return data


def _collect_services() -> list[dict[str, Any]]:
    results = []
    for svc in CORE_SERVICES:
        info = _systemctl_show(
            svc,
            ("ActiveState", "SubState", "MainPID", "ActiveEnterTimestamp"),
        )
        state = info.get("ActiveState", "unknown")
        sub = info.get("SubState", "")
        pid = info.get("MainPID", "0")
        started = info.get("ActiveEnterTimestamp", "") or "--"
        ok = state == "active"
        results.append(
            {
                "unit": svc,
                "active": ok,
                "status": "ok" if ok else "fail",
                "state": f"{state} ({sub})" if sub else state,
                "pid": int(pid) if pid.isdigit() and int(pid) > 0 else None,
                "since": started,
            }
        )
    return results


def _collect_timers() -> list[dict[str, Any]]:
    results = []
    for timer in TIMERS:
        svc = timer.removesuffix(".timer") + ".service"
        t_info = _systemctl_show(
            timer,
            ("ActiveState", "SubState", "NextElapseUSecRealtime", "LastTriggerUSec"),
        )
        s_info = _systemctl_show(
            svc,
            ("ActiveState", "Result"),
        )
        t_state = t_info.get("ActiveState", "unknown")
        s_state = s_info.get("ActiveState", "unknown")
        s_result = s_info.get("Result", "unknown")

        timer_active = t_state == "active"
        svc_failed = s_state == "failed" or (s_result not in ("", "success", "unknown"))

        if not timer_active:
            status_key = "fail"
            detail = f"Timer {t_state}"
        elif svc_failed:
            status_key = "fail"
            detail = f"Last {svc} run: {s_result}"
        else:
            status_key = "ok"
            detail = f"{svc} clean"

        results.append(
            {
                "timer": timer,
                "service": svc,
                "status": status_key,
                "active": timer_active,
                "service_failed": svc_failed,
                "last_trigger": t_info.get("LastTriggerUSec", "") or "--",
                "next_trigger": t_info.get("NextElapseUSecRealtime", "") or "--",
                "detail": detail,
            }
        )
    return results


def _collect_mysql() -> list[dict[str, Any]]:
    now = time.time()
    results = []
    try:
        conn = connect_db()
    except Exception as exc:
        for tbl, max_age in MYSQL_CHECKS:
            results.append(
                {
                    "table": tbl,
                    "status": "fail",
                    "latest_time": "--",
                    "age_min": None,
                    "max_age_min": max_age,
                    "rows": None,
                    "error": f"DB connect error: {exc}",
                }
            )
        return results

    cur = conn.cursor()
    try:
        for tbl, max_age in MYSQL_CHECKS:
            try:
                cur.execute(f"SELECT MAX(dateTime), COUNT(*) FROM {tbl}")
                ts, cnt = cur.fetchone()
            except Exception as exc:
                results.append(
                    {
                        "table": tbl,
                        "status": "fail",
                        "latest_time": "--",
                        "age_min": None,
                        "max_age_min": max_age,
                        "rows": None,
                        "error": str(exc),
                    }
                )
                continue

            if not ts:
                results.append(
                    {
                        "table": tbl,
                        "status": "fail",
                        "latest_time": "--",
                        "age_min": None,
                        "max_age_min": max_age,
                        "rows": int(cnt or 0),
                        "error": "No rows found",
                    }
                )
                continue

            age_min = round(max(0.0, (now - float(ts)) / 60.0), 1)
            ok = age_min <= max_age
            results.append(
                {
                    "table": tbl,
                    "status": "ok" if ok else "fail",
                    "latest_ts": int(ts),
                    "latest_time": _fmt_ts(ts),
                    "age_min": age_min,
                    "max_age_min": max_age,
                    "rows": int(cnt or 0),
                    "error": None if ok else f"Stale (> {int(max_age)}m)",
                }
            )
    finally:
        cur.close()
        conn.close()

    return results


def _collect_disks() -> list[dict[str, Any]]:
    cmd = [
        "df",
        "-Ph",
        "-l",
        "-x", "tmpfs",
        "-x", "devtmpfs",
        "-x", "squashfs",
        "-x", "overlay",
        "-x", "efivarfs",
    ]
    rc, out, _err = _run_cmd(cmd)
    if rc != 0:
        return []

    disks = []
    for line in out.splitlines()[1:]:
        parts = line.split(None, 5)
        if len(parts) < 6:
            continue
        fs, size, used, avail, pct_str, mount = parts
        pct_raw = pct_str.rstrip("%")
        if not pct_raw.isdigit():
            continue
        pct = int(pct_raw)
        if pct >= DISK_FAIL_PCT:
            status_key = "fail"
        elif pct >= DISK_WARN_PCT:
            status_key = "warn"
        else:
            status_key = "ok"
        disks.append(
            {
                "mount": mount,
                "filesystem": fs,
                "size": size,
                "used": used,
                "avail": avail,
                "pct": pct,
                "status": status_key,
            }
        )
    return disks


def _decode_journal_message(raw_msg: Any) -> str:
    if isinstance(raw_msg, str):
        return raw_msg.strip()
    if isinstance(raw_msg, list):
        try:
            return bytes(raw_msg).decode("utf-8", errors="replace").strip()
        except Exception:
            return str(raw_msg)
    return str(raw_msg or "").strip()


def _collect_journal_warnings(
    unit_filter: str = "all",
    since_key: str = "24h",
    limit: int = 25,
) -> dict[str, Any]:
    since_arg = _ALLOWED_SINCE.get(since_key, _ALLOWED_SINCE["24h"])
    resolved_since_key = since_key if since_key in _ALLOWED_SINCE else "24h"
    safe_limit = max(5, min(100, int(limit)))

    if unit_filter in ALL_JOURNAL_UNITS:
        units = (unit_filter,)
        resolved_unit = unit_filter
    else:
        units = ALL_JOURNAL_UNITS
        resolved_unit = "all"

    cmd = ["journalctl"]
    for u in units:
        cmd.extend(["-u", u])
    cmd.extend([
        "--since", since_arg,
        "-p", "warning..emerg",
        "--no-pager",
        "--quiet",
        "-o", "json",
        "-n", str(safe_limit),
    ])

    rc, out, err = _run_cmd(cmd, timeout=8.0)
    if rc != 0 and err.strip():
        return {
            "unit_filter": resolved_unit,
            "since": resolved_since_key,
            "count": 0,
            "entries": [],
            "error": err.strip(),
        }

    entries = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue

        rt_us = obj.get("__REALTIME_TIMESTAMP")
        ts_sec = int(rt_us) / 1_000_000.0 if rt_us and str(rt_us).isdigit() else None
        unit_name = str(
            obj.get("_SYSTEMD_UNIT") or obj.get("UNIT") or obj.get("SYSLOG_IDENTIFIER") or "system"
        ).removesuffix(".service")
        prio_raw = str(obj.get("PRIORITY", "4"))
        level, pill_cls = _PRIORITY_MAP.get(prio_raw, ("WARN", "warn"))
        message = _decode_journal_message(obj.get("MESSAGE"))

        entries.append(
            {
                "ts": int(ts_sec) if ts_sec else None,
                "time": _fmt_ts(ts_sec),
                "unit": unit_name,
                "level": level,
                "pill_cls": pill_cls,
                "message": message,
            }
        )

    entries.reverse()  # Newest first for web UI
    return {
        "unit_filter": resolved_unit,
        "since": resolved_since_key,
        "count": len(entries),
        "entries": entries,
        "error": None,
    }


def get_stack_health_snapshot(
    unit_filter: str = "all",
    since_key: str = "24h",
    log_limit: int = 25,
) -> dict[str, Any]:
    now_ts = int(time.time())
    services = _collect_services()
    timers = _collect_timers()
    mysql = _collect_mysql()
    disks = _collect_disks()
    journal = _collect_journal_warnings(
        unit_filter=unit_filter,
        since_key=since_key,
        limit=log_limit,
    )
    watchdog = hk1000_watchdog.get_watchdog_snapshot()

    fail_count = 0
    warn_count = 0
    for item in (*services, *timers, *mysql, *disks):
        st = item.get("status")
        if st == "fail":
            fail_count += 1
        elif st == "warn":
            warn_count += 1

    if journal.get("error") or journal.get("count", 0) > 0:
        warn_count += 1
    if watchdog.get("stale", {}).get("is_stale"):
        fail_count += 1
    elif watchdog.get("deficit_state", {}).get("active"):
        warn_count += 1

    if fail_count > 0:
        overall = "fail"
    elif warn_count > 0:
        overall = "warn"
    else:
        overall = "ok"

    return {
        "generated_ts": now_ts,
        "generated_time": _fmt_ts(now_ts),
        "overall": overall,
        "fail_count": fail_count,
        "warn_count": warn_count,
        "services": services,
        "timers": timers,
        "mysql": mysql,
        "disks": disks,
        "journal": journal,
        "journal_units": list(ALL_JOURNAL_UNITS),
        "watchdog": watchdog,
    }


if __name__ == "__main__":
    print(json.dumps(get_stack_health_snapshot(), indent=2))