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
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from energy_metrics import get_home_energy_payload
from poll_hk1000 import connect_db

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / ".hk1000_watchdog_state.json"
BRISBANE_TZ = ZoneInfo("Australia/Brisbane")

load_dotenv(BASE_DIR / ".env")


def _now_str() -> str:
    return datetime.now(BRISBANE_TZ).strftime("%Y-%m-%d %I:%M:%S %p AEST")


def _fmt_duration(seconds: int) -> str:
    mins = max(1, seconds // 60)
    if mins < 60:
        return f"{mins}m"
    hrs, rem = divmod(mins, 60)
    return f"{hrs}h {rem}m" if rem else f"{hrs}h"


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
    min_solar_w: float,
    min_minutes: int,
) -> dict:
    """Inspect recent meter_archive rows for a sustained daytime solar deficit."""
    lookback_sec = max(900, (min_minutes + 5) * 60)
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

    streak: list[tuple[int, int, int]] = []
    prev_ts: int | None = None
    for ts, gen_w, grid_w in reversed(rows):
        g = gen_w or 0
        gr = grid_w or 0
        if g >= min_solar_w and gr <= -push_w:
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

    # Require 2 consecutive non-deficit samples (or sunset) before clearing to prevent flapping
    last_two = rows[-2:] if len(rows) >= 2 else rows
    both_clear = all(
        ((r[1] or 0) < min_solar_w or (r[2] or 0) > -push_w) for r in last_two
    )
    cleared_confirmed = (not solar_active) or both_clear

    return {
        "has_data": True,
        "sustained": sustained,
        "streak_min": streak_min,
        "samples": len(streak),
        "current_import_kw": round(max(0, -latest_grid_w) / 1000.0, 2),
        "avg_import_kw": round(avg_import_kw, 2),
        "peak_import_kw": round(peak_import_kw, 2),
        "goodwe_kw": round(latest_gen_w / 1000.0, 2),
        "latest_grid_kw": round(latest_grid_w / 1000.0, 2),
        "solar_active": solar_active,
        "cleared_confirmed": cleared_confirmed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="WeatherWall HK1000 stale and daytime deficit watchdog")
    parser.add_argument("--test", action="store_true", help="Send a general test notification")
    parser.add_argument(
        "--test-deficit",
        action="store_true",
        help="Send a simulated daytime A/C solar-deficit alert without modifying state",
    )
    args = parser.parse_args()

    usage_rate_c = float(os.getenv("AGL_USAGE_RATE_C", "36.64"))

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

    now_ts = int(time.time())
    stale_remind_min = int(os.getenv("HK1000_ALERT_REMIND_MIN", "60"))
    deficit_push_w = float(os.getenv("AGL_DEFICIT_PUSH_W", os.getenv("AGL_DEFICIT_ALERT_W", "300")))
    deficit_push_min = int(os.getenv("AGL_DEFICIT_PUSH_MIN", "5"))
    deficit_min_solar_w = float(os.getenv("AGL_DEFICIT_MIN_SOLAR_W", "200"))
    deficit_remind_min = int(os.getenv("AGL_DEFICIT_REMIND_MIN", "30"))

    state = _load_state()
    state_dirty = False

    # 1) Check HK1000 telemetry health (stale / frozen stream)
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
    check = _check_sustained_deficit(deficit_push_w, deficit_min_solar_w, deficit_push_min)
    deficit_log = "deficit=ok"

    if check.get("has_data"):
        if check["sustained"]:
            cur_kw = check["current_import_kw"]
            avg_kw = check["avg_import_kw"]
            peak_kw = max(float(d_state.get("peak_import_kw") or 0.0), check["peak_import_kw"])
            cost_hr = (cur_kw * usage_rate_c) / 100.0

            if not d_state.get("active"):
                title = f"ALERT: Daytime Solar Exceeded (-{cur_kw:.2f} kW)"
                body = (
                    f"Grid import stayed over {int(deficit_push_w)} W for {check['streak_min']}m while solar is active.\n"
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
                deficit_log = f"DEFICIT ALERT (-{cur_kw:.2f} kW for {check['streak_min']}m, sent via {sent or ['none']})"
            else:
                if round(peak_kw, 2) > float(d_state.get("peak_import_kw") or 0.0):
                    d_state["peak_import_kw"] = round(peak_kw, 2)
                    state_dirty = True

                last_d_alert = int(d_state.get("last_alert_ts") or 0)
                if deficit_remind_min > 0 and (now_ts - last_d_alert) >= deficit_remind_min * 60:
                    dur = _fmt_duration(now_ts - int(d_state.get("first_alert_ts") or now_ts))
                    title = f"REMINDER: Solar Still Exceeded (-{cur_kw:.2f} kW · {dur})"
                    body = (
                        f"Daytime grid import still exceeds {int(deficit_push_w)} W ({dur} since first alert).\n"
                        f"Now Importing: -{cur_kw:.2f} kW (Peak -{peak_kw:.2f} kW · GoodWe {check['goodwe_kw']:.2f} kW)\n"
                        f"Live Cost Rate: ${cost_hr:.2f}/hr (T11 @ {usage_rate_c:.2f} c/kWh)\n"
                        f"Checked: {_now_str()}\n"
                        f"Dashboard: https://weather.djrogers.net.au/home"
                    )
                    sent = dispatch(title, body, severity="alert", tag="zap,warning")
                    d_state["last_alert_ts"] = now_ts
                    state_dirty = True
                    deficit_log = f"DEFICIT REMINDER (-{cur_kw:.2f} kW after {dur}, sent via {sent or ['none']})"
                else:
                    deficit_log = f"deficit=active (-{cur_kw:.2f} kW, cooldown)"
        elif d_state.get("active") and check["cleared_confirmed"]:
            dur = _fmt_duration(now_ts - int(d_state.get("first_alert_ts") or now_ts))
            peak_kw = float(d_state.get("peak_import_kw") or 0.0)
            grid_kw = check["latest_grid_kw"]
            if check["solar_active"] and grid_kw >= 0:
                title = f"CLEARED: Back to Solar Surplus (+{grid_kw:.2f} kW)"
                status_line = f"Net grid returned to +{grid_kw:.2f} kW export (GoodWe {check['goodwe_kw']:.2f} kW)."
            elif check["solar_active"]:
                title = f"CLEARED: Solar Deficit Ended ({grid_kw:+.2f} kW)"
                status_line = f"Grid import dropped below {int(deficit_push_w)} W (now {grid_kw:+.2f} kW)."
            else:
                title = "CLEARED: Daytime Deficit Window Ended"
                status_line = f"Solar output dropped below {int(deficit_min_solar_w)} W (evening transition; grid {grid_kw:+.2f} kW)."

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
            deficit_log = f"DEFICIT CLEARED after {dur} (sent via {sent or ['none']})"
        elif check["streak_min"] > 0:
            deficit_log = f"deficit=watching ({check['streak_min']}/{deficit_push_min}m at -{check['current_import_kw']:.2f} kW)"

    if state_dirty:
        _save_state(state)

    print(f"OK: {message} | {deficit_log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
