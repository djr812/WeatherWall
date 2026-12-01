#!/usr/bin/env python3
"""Stateful HK1000 stale-telemetry watchdog for ntfy push, SMTP email, or Discord."""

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


def _load_state() -> dict:
    if not STATE_FILE.exists():
        return {"is_stale": False, "first_stale_ts": None, "last_alert_ts": None, "last_reason": None}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {"is_stale": False, "first_stale_ts": None, "last_alert_ts": None, "last_reason": None}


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


def dispatch(title: str, body: str, severity: str = "alert") -> list[str]:
    priority = "high" if severity == "alert" else "default"
    tag = "rotating_light" if severity == "alert" else "white_check_mark"
    sent: list[str] = []
    errors: list[str] = []

    for name, fn in (
        ("ntfy", lambda: _send_ntfy(title, body, priority, tag)),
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


def main() -> int:
    parser = argparse.ArgumentParser(description="WeatherWall HK1000 stale-telemetry watchdog")
    parser.add_argument("--test", action="store_true", help="Send a test alert across configured channels")
    args = parser.parse_args()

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

    now_ts = int(time.time())
    remind_min = int(os.getenv("HK1000_ALERT_REMIND_MIN", "60"))
    state = _load_state()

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
            sent = dispatch(title, body, severity="alert")
            state = {
                "is_stale": True,
                "first_stale_ts": now_ts,
                "last_alert_ts": now_ts,
                "last_reason": reason,
            }
            _save_state(state)
            print(f"STALE ({reason}): initial alert sent via {sent or ['none']}")
            return 0

        last_alert = int(state.get("last_alert_ts") or 0)
        if remind_min > 0 and (now_ts - last_alert) >= remind_min * 60:
            down_for = _fmt_duration(now_ts - int(state.get("first_stale_ts") or now_ts))
            title = f"REMINDER: HK1000 Still Stale ({down_for})"
            body = (
                f"Reason: {reason}\n"
                f"Detail: {message}\n"
                f"Down for: {down_for}\n"
                f"Checked: {_now_str()}\n"
                f"Dashboard: https://weather.djrogers.net.au/home"
            )
            sent = dispatch(title, body, severity="alert")
            state["last_alert_ts"] = now_ts
            state["last_reason"] = reason
            _save_state(state)
            print(f"STALE ({reason}): reminder sent via {sent or ['none']}")
        else:
            print(f"STALE ({reason}): already alerted; waiting for cooldown or recovery.")
        return 0

    # Healthy now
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
        sent = dispatch(title, body, severity="ok")
        _save_state({"is_stale": False, "first_stale_ts": None, "last_alert_ts": None, "last_reason": None})
        print(f"RECOVERED after {down_for}: notification sent via {sent or ['none']}")
    else:
        print(f"OK: {message}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
