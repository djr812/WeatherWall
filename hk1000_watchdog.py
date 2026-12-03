#!/usr/bin/env python3
"""Stateful HK1000 stale-telemetry and daytime A/C solar-deficit watchdog."""

from __future__ import annotations

import argparse
import json
import os
import smtplib
import ssl
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from energy_metrics import get_home_energy_payload
from poll_hk1000 import connect_db

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / ".hk1000_watchdog_state.json"
SNOOZE_FILE = BASE_DIR / ".hk1000_watchdog_snooze.json"
BRISBANE_TZ = ZoneInfo("Australia/Brisbane")

load_dotenv(BASE_DIR / ".env")


def _now_str() -> str:
    return datetime.now(BRISBANE_TZ).strftime("%Y-%m-%d %I:%M:%S %p AEST")


def _fmt_ts(ts: int | None) -> str | None:
    if not ts:
        return None
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
    hour12 = dt.hour % 12 or 12
    period = "AM" if dt.hour < 12 else "PM"
    return f"{dt.strftime('%d %b %Y')}, {hour12}:{dt.minute:02d}:{dt.second:02d} {period}"


def _fmt_duration(seconds: int) -> str:
    mins = max(1, seconds // 60)
    if mins < 60:
        return f"{mins}m"
    hrs, rem = divmod(mins, 60)
    return f"{hrs}h {rem}m" if rem else f"{hrs}h"


def _parse_hhmm(raw: str) -> int | None:
    text = raw.strip()
    if not text or ":" not in text:
        return None
    try:
        hh_s, mm_s = text.split(":", 1)
        hh, mm = int(hh_s), int(mm_s)
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return hh * 60 + mm
    except ValueError:
        pass
    return None


def _in_schedule_window(ts: int, start_min: int | None, end_min: int | None) -> bool:
    if start_min is None or end_min is None or start_min == end_min:
        return False
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
    cur_min = dt.hour * 60 + dt.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def _effective_threshold(
    ts: int,
    base_w: float,
    hws_offset_w: float,
    hws_start: int | None,
    hws_end: int | None,
) -> tuple[float, bool]:
    if hws_offset_w > 0 and _in_schedule_window(ts, hws_start, hws_end):
        return base_w + hws_offset_w, True
    return base_w, False


def _load_config() -> dict:
    deficit_push_w = float(os.getenv("AGL_DEFICIT_PUSH_W", os.getenv("AGL_DEFICIT_ALERT_W", "500")))
    default_clear_w = min(deficit_push_w, max(100.0, deficit_push_w * 0.5))
    deficit_clear_w = min(
        deficit_push_w,
        float(os.getenv("AGL_DEFICIT_CLEAR_W", str(int(default_clear_w)))),
    )
    hws_start_str = os.getenv("AGL_DEFICIT_HWS_START", "09:30").strip()
    hws_end_str = os.getenv("AGL_DEFICIT_HWS_END", "12:00").strip()
    return {
        "usage_rate_c": float(os.getenv("AGL_USAGE_RATE_C", "36.64")),
        "stale_remind_min": int(os.getenv("HK1000_ALERT_REMIND_MIN", "60")),
        "deficit_push_w": deficit_push_w,
        "deficit_clear_w": deficit_clear_w,
        "deficit_push_min": int(os.getenv("AGL_DEFICIT_PUSH_MIN", "5")),
        "deficit_clear_min": max(1, int(os.getenv("AGL_DEFICIT_CLEAR_MIN", "20"))),
        "deficit_min_solar_w": float(os.getenv("AGL_DEFICIT_MIN_SOLAR_W", "200")),
        "deficit_remind_min": int(os.getenv("AGL_DEFICIT_REMIND_MIN", "30")),
        "hws_offset_w": max(0.0, float(os.getenv("AGL_DEFICIT_HWS_OFFSET_W", "3600"))),
        "hws_start_str": hws_start_str,
        "hws_end_str": hws_end_str,
        "hws_start": _parse_hhmm(hws_start_str),
        "hws_end": _parse_hhmm(hws_end_str),
    }


def _default_state() -> dict:
    return {
        "is_stale": False,
        "first_stale_ts": None,
        "last_alert_ts": None,
        "last_reason": None,
        "deficit": {
            "active": False,
            "first_alert_ts": None,
            "last_alert_ts": None,
            "peak_import_kw": 0.0,
        },
    }


def _load_state() -> dict:
    base = _default_state()
    if not STATE_FILE.exists():
        return base
    try:
        loaded = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        base.update({k: v for k, v in loaded.items() if k != "deficit"})
        if isinstance(loaded.get("deficit"), dict):
            base["deficit"].update(loaded["deficit"])
    except Exception:
        pass
    return base


def _save_state(state: dict) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def get_deficit_snooze(now_ts: int | None = None) -> dict:
    now = int(time.time()) if now_ts is None else int(now_ts)
    if not SNOOZE_FILE.exists():
        return {
            "active": False,
            "until_ts": None,
            "until_time": None,
            "remaining_sec": 0,
            "remaining_text": None,
            "set_by": None,
            "reason": None,
        }
    try:
        data = json.loads(SNOOZE_FILE.read_text(encoding="utf-8"))
        until_ts = int(data.get("until_ts") or 0)
    except Exception:
        until_ts = 0
        data = {}

    if until_ts <= now:
        try:
            SNOOZE_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        return {
            "active": False,
            "until_ts": None,
            "until_time": None,
            "remaining_sec": 0,
            "remaining_text": None,
            "set_by": None,
            "reason": None,
        }

    rem_sec = max(1, until_ts - now)
    return {
        "active": True,
        "until_ts": until_ts,
        "until_time": _fmt_ts(until_ts),
        "remaining_sec": rem_sec,
        "remaining_text": _fmt_duration(rem_sec),
        "set_by": str(data.get("set_by") or "admin"),
        "reason": str(data.get("reason") or "Manual snooze"),
    }


def set_deficit_snooze(
    duration_minutes: int | None = None,
    until_midnight: bool = False,
    set_by: str = "admin",
    reason: str = "",
) -> dict:
    now_ts = int(time.time())
    if until_midnight:
        now_dt = datetime.now(BRISBANE_TZ)
        next_midnight = (now_dt + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        until_ts = int(next_midnight.timestamp())
        default_reason = "Snoozed for rest of today"
    else:
        mins = max(5, min(1440, int(duration_minutes or 60)))
        until_ts = now_ts + (mins * 60)
        default_reason = f"Snoozed for {_fmt_duration(mins * 60)}"

    payload = {
        "until_ts": until_ts,
        "set_ts": now_ts,
        "set_by": (set_by or "admin").strip()[:64],
        "reason": (reason or default_reason).strip()[:160],
    }
    tmp = SNOOZE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(SNOOZE_FILE)
    return get_deficit_snooze(now_ts=now_ts)


def clear_deficit_snooze() -> dict:
    try:
        SNOOZE_FILE.unlink(missing_ok=True)
    except Exception:
        pass
    return get_deficit_snooze()


def _send_ntfy(title: str, body: str, priority: str, tag: str) -> bool:
    url = os.getenv("HK1000_NTFY_URL", "").strip()
    if not url:
        return False
    headers = {
        "Title": title.encode("ascii", "ignore").decode("ascii"),
        "Priority": priority,
        "Tags": tag,
        "Content-Type": "text/plain; charset=utf-8",
    }
    token = os.getenv("HK1000_NTFY_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()
    return True


def _send_discord(title: str, body: str) -> bool:
    url = os.getenv("HK1000_DISCORD_WEBHOOK_URL", "").strip()
    if not url:
        return False
    payload = json.dumps({"content": f"**{title}**\n{body}"}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "WeatherWall-HK1000-Watchdog/1.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        resp.read()
    return True


def _send_email(title: str, body: str) -> bool:
    host = os.getenv("HK1000_SMTP_HOST", "").strip()
    to_addr = os.getenv("HK1000_ALERT_EMAIL_TO", "").strip()
    if not host or not to_addr:
        return False

    port = int(os.getenv("HK1000_SMTP_PORT", "587"))
    user = os.getenv("HK1000_SMTP_USER", "").strip()
    password = os.getenv("HK1000_SMTP_PASS", "").strip()
    from_addr = os.getenv("HK1000_ALERT_EMAIL_FROM", "").strip() or user or "weatherwall@localhost"

    msg = EmailMessage()
    msg["Subject"] = title
    msg["From"] = from_addr
    msg["To"] = to_addr
    msg.set_content(body)

    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=15, context=context) as srv:
            if user:
                srv.login(user, password)
            srv.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=15) as srv:
            srv.ehlo()
            if srv.has_extn("starttls"):
                srv.starttls(context=context)
                srv.ehlo()
            if user:
                srv.login(user, password)
            srv.send_message(msg)
    return True


def dispatch(title: str, body: str, severity: str = "alert", tag: str | None = None) -> list[str]:
    priority = "high" if severity == "alert" else "default"
    resolved_tag = tag or ("rotating_light" if severity == "alert" else "white_check_mark")
    sent: list[str] = []
    errors: list[str] = []

    for name, fn in (
        ("ntfy", lambda: _send_ntfy(title, body, priority, resolved_tag)),
        ("discord", lambda: _send_discord(title, body)),
        ("email", lambda: _send_email(title, body)),
    ):
        try:
            if fn():
                sent.append(name)
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    if errors:
        print("Notification errors: " + "; ".join(errors), file=sys.stderr)
    if not sent and not errors:
        print(
            "No notification channels configured in .env (set HK1000_NTFY_URL, HK1000_SMTP_HOST, or HK1000_DISCORD_WEBHOOK_URL).",
            file=sys.stderr,
        )
    return sent


def _check_sustained_deficit(
    push_w: float,
    clear_w: float,
    min_solar_w: float,
    min_minutes: int,
    clear_minutes: int,
    hws_offset_w: float,
    hws_start: int | None,
    hws_end: int | None,
) -> dict:
    """Inspect recent meter_archive rows for sustained deficit and recovery."""
    lookback_sec = max(900, (max(min_minutes, clear_minutes) + 5) * 60)
    since_ts = int(time.time()) - lookback_sec

    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT dateTime, gen_w, grid_export_w
            FROM meter_archive
            WHERE dateTime >= %s
            ORDER BY dateTime ASC
            """,
            (since_ts,),
        )
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not rows:
        return {"has_data": False}

    latest_ts, latest_gen, latest_grid = rows[-1]
    latest_gen_w = latest_gen or 0
    latest_grid_w = latest_grid or 0
    solar_active = latest_gen_w >= min_solar_w

    eff_push_w, hws_active = _effective_threshold(
        latest_ts, push_w, hws_offset_w, hws_start, hws_end
    )
    eff_clear_w, _ = _effective_threshold(
        latest_ts, clear_w, hws_offset_w, hws_start, hws_end
    )

    # 1) Measure consecutive sustained deficit streak (evaluated per-row against HWS schedule)
    streak: list[tuple[int, int, int]] = []
    prev_ts: int | None = None
    for ts, gen_w, grid_w in reversed(rows):
        g = gen_w or 0
        gr = grid_w or 0
        row_push_w, _ = _effective_threshold(ts, push_w, hws_offset_w, hws_start, hws_end)
        if g >= min_solar_w and gr <= -row_push_w:
            if prev_ts is None or (prev_ts - ts) <= 180:
                streak.append((ts, g, gr))
                prev_ts = ts
            else:
                break
        else:
            break

    if streak:
        span_min = int(round((streak[0][0] - streak[-1][0]) / 60.0)) + 1
        streak_min = max(1, span_min)
        imports_w = [abs(item[2]) for item in streak]
        avg_import_kw = (sum(imports_w) / len(imports_w)) / 1000.0
        peak_import_kw = max(imports_w) / 1000.0
    else:
        streak_min = 0
        avg_import_kw = 0.0
        peak_import_kw = 0.0

    min_samples = 2 if min_minutes >= 2 else 1
    sustained = len(streak) >= min_samples and streak_min >= min_minutes

    # 2) Measure consecutive recovery streak below clear_w (or low solar) to absorb A/C cycling
    clear_streak: list[tuple[int, int, int]] = []
    prev_ts = None
    for ts, gen_w, grid_w in reversed(rows):
        g = gen_w or 0
        gr = grid_w or 0
        row_clear_w, _ = _effective_threshold(ts, clear_w, hws_offset_w, hws_start, hws_end)
        if g < min_solar_w or gr > -row_clear_w:
            if prev_ts is None or (prev_ts - ts) <= 300:
                clear_streak.append((ts, g, gr))
                prev_ts = ts
            else:
                break
        else:
            break

    if clear_streak:
        clear_span_min = int(round((clear_streak[0][0] - clear_streak[-1][0]) / 60.0)) + 1
        clear_streak_min = max(1, clear_span_min)
    else:
        clear_streak_min = 0

    min_clear_samples = 2 if clear_minutes >= 2 else 1
    cleared_confirmed = len(clear_streak) >= min_clear_samples and clear_streak_min >= clear_minutes

    return {
        "has_data": True,
        "latest_ts": int(latest_ts),
        "latest_time": _fmt_ts(int(latest_ts)),
        "sustained": sustained,
        "streak_min": streak_min,
        "samples": len(streak),
        "current_import_kw": round(max(0, -latest_grid_w) / 1000.0, 2),
        "avg_import_kw": round(avg_import_kw, 2),
        "peak_import_kw": round(peak_import_kw, 2),
        "goodwe_kw": round(latest_gen_w / 1000.0, 2),
        "latest_grid_kw": round(latest_grid_w / 1000.0, 2),
        "solar_active": solar_active,
        "clear_streak_min": clear_streak_min,
        "clear_samples": len(clear_streak),
        "cleared_confirmed": cleared_confirmed,
        "eff_push_w": eff_push_w,
        "eff_clear_w": eff_clear_w,
        "hws_window_active": hws_active,
    }


def get_watchdog_snapshot() -> dict:
    """Return structured live watchdog status, thresholds, state, and snooze info."""
    now_ts = int(time.time())
    cfg = _load_config()
    state = _load_state()
    snooze = get_deficit_snooze(now_ts=now_ts)

    check_error = None
    try:
        check = _check_sustained_deficit(
            cfg["deficit_push_w"],
            cfg["deficit_clear_w"],
            cfg["deficit_min_solar_w"],
            cfg["deficit_push_min"],
            cfg["deficit_clear_min"],
            cfg["hws_offset_w"],
            cfg["hws_start"],
            cfg["hws_end"],
        )
    except Exception as exc:
        check = {"has_data": False}
        check_error = str(exc)

    d_state = state.get("deficit") or {}
    channels = []
    if os.getenv("HK1000_NTFY_URL", "").strip():
        channels.append("ntfy")
    if os.getenv("HK1000_DISCORD_WEBHOOK_URL", "").strip():
        channels.append("discord")
    if os.getenv("HK1000_SMTP_HOST", "").strip() and os.getenv("HK1000_ALERT_EMAIL_TO", "").strip():
        channels.append("email")

    if state.get("is_stale"):
        overall_state = "stale"
        overall_label = "Stale Telemetry"
    elif snooze["active"]:
        overall_state = "snoozed"
        overall_label = f"Deficit Snoozed ({snooze['remaining_text']} left)"
    elif d_state.get("active"):
        overall_state = "deficit_active"
        overall_label = "Deficit Alert Active"
    elif check.get("has_data") and check.get("streak_min", 0) > 0:
        overall_state = "watching"
        overall_label = f"Watching Deficit ({check['streak_min']}/{cfg['deficit_push_min']}m)"
    else:
        overall_state = "ok"
        overall_label = "Normal"

    return {
        "checked_ts": now_ts,
        "checked_time": _fmt_ts(now_ts),
        "overall_state": overall_state,
        "overall_label": overall_label,
        "channels": channels,
        "snooze": snooze,
        "stale": {
            "is_stale": bool(state.get("is_stale")),
            "first_stale_ts": state.get("first_stale_ts"),
            "first_stale_time": _fmt_ts(state.get("first_stale_ts")),
            "last_alert_ts": state.get("last_alert_ts"),
            "last_alert_time": _fmt_ts(state.get("last_alert_ts")),
            "last_reason": state.get("last_reason"),
        },
        "deficit_state": {
            "active": bool(d_state.get("active")),
            "first_alert_ts": d_state.get("first_alert_ts"),
            "first_alert_time": _fmt_ts(d_state.get("first_alert_ts")),
            "last_alert_ts": d_state.get("last_alert_ts"),
            "last_alert_time": _fmt_ts(d_state.get("last_alert_ts")),
            "peak_import_kw": float(d_state.get("peak_import_kw") or 0.0),
        },
        "thresholds": {
            "base_push_w": int(cfg["deficit_push_w"]),
            "base_clear_w": int(cfg["deficit_clear_w"]),
            "push_min": cfg["deficit_push_min"],
            "clear_min": cfg["deficit_clear_min"],
            "min_solar_w": int(cfg["deficit_min_solar_w"]),
            "hws_offset_w": int(cfg["hws_offset_w"]),
            "hws_start": cfg["hws_start_str"],
            "hws_end": cfg["hws_end_str"],
        },
        "live": check,
        "error": check_error,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="WeatherWall HK1000 stale and daytime deficit watchdog")
    parser.add_argument("--test", action="store_true", help="Send a general test notification")
    parser.add_argument(
        "--test-deficit",
        action="store_true",
        help="Send a simulated daytime A/C solar-deficit alert without modifying state",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Print current deficit/HWS threshold state without alerting or writing state",
    )
    parser.add_argument("--json", action="store_true", help="With --status, output JSON")
    parser.add_argument(
        "--snooze",
        type=int,
        metavar="MINUTES",
        help="Snooze daytime deficit alerts for N minutes (5-1440)",
    )
    parser.add_argument(
        "--snooze-today",
        action="store_true",
        help="Snooze daytime deficit alerts until midnight AEST",
    )
    parser.add_argument(
        "--clear-snooze",
        action="store_true",
        help="Clear any active daytime deficit alert snooze",
    )
    args = parser.parse_args()

    cfg = _load_config()
    usage_rate_c = cfg["usage_rate_c"]

    if args.clear_snooze:
        clear_deficit_snooze()
        print("Daytime deficit alert snooze cleared.")
        return 0

    if args.snooze_today:
        sn = set_deficit_snooze(until_midnight=True, set_by="cli")
        print(f"Daytime deficit alerts snoozed until {sn['until_time']} ({sn['remaining_text']} left).")
        return 0

    if args.snooze is not None:
        sn = set_deficit_snooze(duration_minutes=args.snooze, set_by="cli")
        print(f"Daytime deficit alerts snoozed until {sn['until_time']} ({sn['remaining_text']} left).")
        return 0

    if args.test:
        body = (
            f"Test notification from WeatherWall HK1000 watchdog.\n"
            f"Time: {_now_str()}\n"
            f"Dashboard: https://weather.djrogers.net.au/home"
        )
        sent = dispatch("WeatherWall HK1000 Watchdog Test", body, severity="ok")
        if not sent:
            return 1
        print(f"Test notification delivered via: {', '.join(sent)}")
        return 0

    if args.test_deficit:
        sim_kw = 1.45
        sim_cost_hr = (sim_kw * usage_rate_c) / 100.0
        title = f"TEST ALERT: Daytime Solar Exceeded (-{sim_kw:.2f} kW)"
        body = (
            f"Simulated 5m A/C / heavy-load deficit while solar is active.\n"
            f"Grid Import: -{sim_kw:.2f} kW (GoodWe PV: 2.85 kW)\n"
            f"Est. Cost Rate: ${sim_cost_hr:.2f}/hr (T11 @ {usage_rate_c:.2f} c/kWh)\n"
            f"Time: {_now_str()}\n"
            f"Dashboard: https://weather.djrogers.net.au/home"
        )
        sent = dispatch(title, body, severity="alert", tag="zap,warning")
        if not sent:
            return 1
        print(f"Test deficit notification delivered via: {', '.join(sent)}")
        return 0

    if args.status:
        snap = get_watchdog_snapshot()
        if args.json:
            print(json.dumps(snap, indent=2))
            return 0
        thr = snap["thresholds"]
        live = snap["live"]
        sn = snap["snooze"]
        print(f"Time:            {_now_str()}")
        print(f"Base Trigger:    {thr['base_push_w']} W for {thr['push_min']}m")
        print(f"Base Clear:      {thr['base_clear_w']} W for {thr['clear_min']}m")
        print(f"HWS Schedule:    {thr['hws_start']}-{thr['hws_end']} (+{thr['hws_offset_w']} W)")
        print(f"Saved Active:    {snap['deficit_state']['active']}")
        if sn["active"]:
            print(f"Deficit Snooze:  ACTIVE until {sn['until_time']} ({sn['remaining_text']} left, by {sn['set_by']})")
        else:
            print("Deficit Snooze:  off")
        if live.get("has_data"):
            print(
                f"HWS Active Now:  {live['hws_window_active']} "
                f"(eff trigger={int(live['eff_push_w'])} W, clear={int(live['eff_clear_w'])} W)"
            )
            print(
                f"Grid / GoodWe:   {live['latest_grid_kw']:+.2f} kW / {live['goodwe_kw']:.2f} kW "
                f"(solar_active={live['solar_active']})"
            )
            print(f"Deficit Streak:  {live['streak_min']}/{thr['push_min']}m (sustained={live['sustained']})")
            print(f"Recovery Streak: {live['clear_streak_min']}/{thr['clear_min']}m (cleared={live['cleared_confirmed']})")
        else:
            print("No recent meter_archive rows found.")
        return 0

    now_ts = int(time.time())
    stale_remind_min = cfg["stale_remind_min"]
    deficit_push_w = cfg["deficit_push_w"]
    deficit_clear_w = cfg["deficit_clear_w"]
    deficit_push_min = cfg["deficit_push_min"]
    deficit_clear_min = cfg["deficit_clear_min"]
    deficit_min_solar_w = cfg["deficit_min_solar_w"]
    deficit_remind_min = cfg["deficit_remind_min"]
    hws_offset_w = cfg["hws_offset_w"]
    hws_start_str = cfg["hws_start_str"]
    hws_end_str = cfg["hws_end_str"]
    hws_start = cfg["hws_start"]
    hws_end = cfg["hws_end"]

    state = _load_state()
    snooze = get_deficit_snooze(now_ts=now_ts)
    state_dirty = False

    # 1) Check HK1000 telemetry health (stale / frozen stream — never snoozed)
    try:
        payload = get_home_energy_payload("today")
        health = payload.get("health") or {}
        is_stale = bool(health.get("is_stale") or (payload.get("status") or {}).get("is_stale"))
        reason = str(health.get("reason") or "unknown")
        message = str(health.get("message") or "HK1000 telemetry is stale.")
        pkt_num = health.get("packets_total")
        last_pkt = health.get("last_packet_at") or "unknown"
    except Exception as exc:
        is_stale = True
        reason = "db_or_engine_error"
        message = f"Failed to read meter_archive health: {exc}"
        pkt_num = None
        last_pkt = "unknown"

    if is_stale:
        if not state.get("is_stale"):
            title = "ALERT: HK1000 Telemetry Stale"
            body = (
                f"Reason: {reason}\n"
                f"Detail: {message}\n"
                f"Checked: {_now_str()}\n"
                f"Dashboard: https://weather.djrogers.net.au/home"
            )
            sent = dispatch(title, body, severity="alert", tag="rotating_light")
            state["is_stale"] = True
            state["first_stale_ts"] = now_ts
            state["last_alert_ts"] = now_ts
            state["last_reason"] = reason
            _save_state(state)
            print(f"STALE ({reason}): initial alert sent via {sent or ['none']}")
            return 0

        last_alert = int(state.get("last_alert_ts") or 0)
        if stale_remind_min > 0 and (now_ts - last_alert) >= stale_remind_min * 60:
            down_for = _fmt_duration(now_ts - int(state.get("first_stale_ts") or now_ts))
            title = f"REMINDER: HK1000 Still Stale ({down_for})"
            body = (
                f"Reason: {reason}\n"
                f"Detail: {message}\n"
                f"Down for: {down_for}\n"
                f"Checked: {_now_str()}\n"
                f"Dashboard: https://weather.djrogers.net.au/home"
            )
            sent = dispatch(title, body, severity="alert", tag="rotating_light")
            state["last_alert_ts"] = now_ts
            state["last_reason"] = reason
            _save_state(state)
            print(f"STALE ({reason}): reminder sent via {sent or ['none']}")
        else:
            print(f"STALE ({reason}): already alerted; waiting for cooldown or recovery.")
        return 0

    if state.get("is_stale"):
        down_for = _fmt_duration(now_ts - int(state.get("first_stale_ts") or now_ts))
        title = "RECOVERED: HK1000 Telemetry Online"
        body = (
            f"Live HK1000 packets resumed after {down_for}.\n"
            f"Status: {message}\n"
            f"Last packet: {last_pkt} (pkt #{pkt_num})\n"
            f"Checked: {_now_str()}\n"
            f"Dashboard: https://weather.djrogers.net.au/home"
        )
        sent = dispatch(title, body, severity="ok", tag="white_check_mark")
        state["is_stale"] = False
        state["first_stale_ts"] = None
        state["last_alert_ts"] = None
        state["last_reason"] = None
        state_dirty = True
        print(f"RECOVERED after {down_for}: notification sent via {sent or ['none']}")

    # 2) Check sustained daytime A/C / heavy-load solar deficit
    d_state = state["deficit"]
    check = _check_sustained_deficit(
        deficit_push_w,
        deficit_clear_w,
        deficit_min_solar_w,
        deficit_push_min,
        deficit_clear_min,
        hws_offset_w,
        hws_start,
        hws_end,
    )
    deficit_log = "deficit=ok"

    if check.get("has_data"):
        eff_push_w = check["eff_push_w"]
        eff_clear_w = check["eff_clear_w"]
        hws_note = (
            f" (includes +{int(hws_offset_w)} W HWS window {hws_start_str}-{hws_end_str})"
            if check["hws_window_active"]
            else ""
        )
        hws_log_tag = f" [HWS +{int(hws_offset_w)}W]" if check["hws_window_active"] else ""

        if snooze["active"]:
            if d_state.get("active") and check["cleared_confirmed"]:
                d_state["active"] = False
                d_state["first_alert_ts"] = None
                d_state["last_alert_ts"] = None
                d_state["peak_import_kw"] = 0.0
                state_dirty = True
                deficit_log = f"deficit=cleared-silently (snoozed, {snooze['remaining_text']} left){hws_log_tag}"
            else:
                deficit_log = (
                    f"deficit=snoozed ({snooze['remaining_text']} left, "
                    f"grid {check['latest_grid_kw']:+.2f} kW){hws_log_tag}"
                )
        elif check["sustained"]:
            cur_kw = check["current_import_kw"]
            avg_kw = check["avg_import_kw"]
            peak_kw = max(float(d_state.get("peak_import_kw") or 0.0), check["peak_import_kw"])
            cost_hr = (cur_kw * usage_rate_c) / 100.0

            if not d_state.get("active"):
                title = f"ALERT: Daytime Solar Exceeded (-{cur_kw:.2f} kW)"
                body = (
                    f"Grid import stayed over {int(eff_push_w)} W{hws_note} for {check['streak_min']}m while solar is active.\n"
                    f"Now Importing: -{cur_kw:.2f} kW (Avg -{avg_kw:.2f} kW · Peak -{peak_kw:.2f} kW)\n"
                    f"GoodWe PV: {check['goodwe_kw']:.2f} kW\n"
                    f"Live Cost Rate: ${cost_hr:.2f}/hr (T11 @ {usage_rate_c:.2f} c/kWh)\n"
                    f"Checked: {_now_str()}\n"
                    f"Dashboard: https://weather.djrogers.net.au/home"
                )
                sent = dispatch(title, body, severity="alert", tag="zap,warning")
                d_state["active"] = True
                d_state["first_alert_ts"] = now_ts
                d_state["last_alert_ts"] = now_ts
                d_state["peak_import_kw"] = round(peak_kw, 2)
                state_dirty = True
                deficit_log = f"DEFICIT ALERT (-{cur_kw:.2f} kW for {check['streak_min']}m, sent via {sent or ['none']}){hws_log_tag}"
            else:
                if round(peak_kw, 2) > float(d_state.get("peak_import_kw") or 0.0):
                    d_state["peak_import_kw"] = round(peak_kw, 2)
                    state_dirty = True

                last_d_alert = int(d_state.get("last_alert_ts") or 0)
                if deficit_remind_min > 0 and (now_ts - last_d_alert) >= deficit_remind_min * 60:
                    dur = _fmt_duration(now_ts - int(d_state.get("first_alert_ts") or now_ts))
                    title = f"REMINDER: Solar Still Exceeded (-{cur_kw:.2f} kW · {dur})"
                    body = (
                        f"Daytime grid import still exceeds {int(eff_push_w)} W{hws_note} ({dur} since first alert).\n"
                        f"Now Importing: -{cur_kw:.2f} kW (Peak -{peak_kw:.2f} kW · GoodWe {check['goodwe_kw']:.2f} kW)\n"
                        f"Live Cost Rate: ${cost_hr:.2f}/hr (T11 @ {usage_rate_c:.2f} c/kWh)\n"
                        f"Checked: {_now_str()}\n"
                        f"Dashboard: https://weather.djrogers.net.au/home"
                    )
                    sent = dispatch(title, body, severity="alert", tag="zap,warning")
                    d_state["last_alert_ts"] = now_ts
                    state_dirty = True
                    deficit_log = f"DEFICIT REMINDER (-{cur_kw:.2f} kW after {dur}, sent via {sent or ['none']}){hws_log_tag}"
                else:
                    deficit_log = f"deficit=active (-{cur_kw:.2f} kW, cooldown){hws_log_tag}"
        elif d_state.get("active") and check["cleared_confirmed"]:
            dur = _fmt_duration(now_ts - int(d_state.get("first_alert_ts") or now_ts))
            peak_kw = float(d_state.get("peak_import_kw") or 0.0)
            grid_kw = check["latest_grid_kw"]
            if check["solar_active"] and grid_kw >= 0:
                title = f"CLEARED: Back to Solar Surplus (+{grid_kw:.2f} kW)"
                status_line = (
                    f"Net grid returned to +{grid_kw:.2f} kW export and stayed clear "
                    f"for {deficit_clear_min}m (GoodWe {check['goodwe_kw']:.2f} kW)."
                )
            elif check["solar_active"]:
                title = f"CLEARED: Solar Deficit Ended ({grid_kw:+.2f} kW)"
                status_line = (
                    f"Grid import stayed below {int(eff_clear_w)} W{hws_note} "
                    f"for {deficit_clear_min}m (now {grid_kw:+.2f} kW)."
                )
            else:
                title = "CLEARED: Daytime Deficit Window Ended"
                status_line = (
                    f"Solar output stayed below {int(deficit_min_solar_w)} W for "
                    f"{deficit_clear_min}m (evening transition; grid {grid_kw:+.2f} kW)."
                )

            body = (
                f"{status_line}\n"
                f"Alert Duration: {dur} · Peak Import: -{peak_kw:.2f} kW\n"
                f"Checked: {_now_str()}\n"
                f"Dashboard: https://weather.djrogers.net.au/home"
            )
            sent = dispatch(title, body, severity="ok", tag="white_check_mark")
            d_state["active"] = False
            d_state["first_alert_ts"] = None
            d_state["last_alert_ts"] = None
            d_state["peak_import_kw"] = 0.0
            state_dirty = True
            deficit_log = f"DEFICIT CLEARED after {dur} ({deficit_clear_min}m recovery, sent via {sent or ['none']}){hws_log_tag}"
        elif d_state.get("active"):
            if check["clear_streak_min"] > 0:
                deficit_log = (
                    f"deficit=recovering ({check['clear_streak_min']}/{deficit_clear_min}m clear, "
                    f"now {check['latest_grid_kw']:+.2f} kW){hws_log_tag}"
                )
            else:
                deficit_log = f"deficit=active (holding at {check['latest_grid_kw']:+.2f} kW){hws_log_tag}"
        elif check["streak_min"] > 0:
            deficit_log = (
                f"deficit=watching ({check['streak_min']}/{deficit_push_min}m at "
                f"-{check['current_import_kw']:.2f} kW){hws_log_tag}"
            )
        elif check["hws_window_active"]:
            deficit_log = f"deficit=ok{hws_log_tag}"

    if state_dirty:
        _save_state(state)

    print(f"OK: {message} | {deficit_log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())