#!/usr/bin/env python3
"""Poll GoodWe inverter over LAN and store 5-minute aligned rows in MySQL."""

import asyncio
import os
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import goodwe
import pymysql
from astral import LocationInfo
from astral.sun import sun
from dotenv import load_dotenv

load_dotenv()

GOODWE_HOST = os.getenv("GOODWE_HOST", "10.1.1.100").strip()
DB_HOST = os.getenv("DB_HOST", "127.0.0.1")
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_NAME = os.getenv("DB_NAME", "weewx")
DB_USER = os.getenv("DB_USER", "weatherwall")
DB_PASS = os.getenv("DB_PASS", "")
TIMEZONE = ZoneInfo(os.getenv("TIMEZONE", "Australia/Brisbane"))
STATION_LAT = float(os.getenv("STATION_LAT", "-27.4028"))
STATION_LON = float(os.getenv("STATION_LON", "152.9282"))


def _num(data: dict, key: str, cast=float):
    val = data.get(key)
    if val is None:
        return None
    try:
        return cast(val)
    except (TypeError, ValueError):
        return None


def _is_nighttime(now_local: datetime) -> bool:
    loc = LocationInfo("Ferny Grove", "Australia", "Australia/Brisbane", STATION_LAT, STATION_LON)
    s = sun(loc.observer, date=now_local.date(), tzinfo=TIMEZONE)
    return now_local < s["sunrise"] or now_local > s["sunset"]


async def _read_inverter(host: str) -> dict:
    inv = await goodwe.connect(host=host, timeout=3, retries=3)
    return await inv.read_runtime_data()


def _save_row(row: dict) -> None:
    conn = pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASS,
        database=DB_NAME,
        connect_timeout=5,
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO solar_archive (
                    dateTime, ppv1_w, vpv1_v, ipv1_a, ppv2_w, vpv2_v, ipv2_a,
                    ppv_w, ac_w, vgrid_v, igrid_a, fgrid_hz,
                    e_day_kwh, e_total_kwh, temp_c, temp_air_c,
                    work_mode, error_codes, warning_code, rssi
                ) VALUES (
                    %(dateTime)s, %(ppv1_w)s, %(vpv1_v)s, %(ipv1_a)s, %(ppv2_w)s, %(vpv2_v)s, %(ipv2_a)s,
                    %(ppv_w)s, %(ac_w)s, %(vgrid_v)s, %(igrid_a)s, %(fgrid_hz)s,
                    %(e_day_kwh)s, %(e_total_kwh)s, %(temp_c)s, %(temp_air_c)s,
                    %(work_mode)s, %(error_codes)s, %(warning_code)s, %(rssi)s
                )
                ON DUPLICATE KEY UPDATE
                    ppv1_w=VALUES(ppv1_w), vpv1_v=VALUES(vpv1_v), ipv1_a=VALUES(ipv1_a),
                    ppv2_w=VALUES(ppv2_w), vpv2_v=VALUES(vpv2_v), ipv2_a=VALUES(ipv2_a),
                    ppv_w=VALUES(ppv_w), ac_w=VALUES(ac_w),
                    vgrid_v=VALUES(vgrid_v), igrid_a=VALUES(igrid_a), fgrid_hz=VALUES(fgrid_hz),
                    e_day_kwh=VALUES(e_day_kwh), e_total_kwh=VALUES(e_total_kwh),
                    temp_c=VALUES(temp_c), temp_air_c=VALUES(temp_air_c),
                    work_mode=VALUES(work_mode), error_codes=VALUES(error_codes),
                    warning_code=VALUES(warning_code), rssi=VALUES(rssi)
                """,
                row,
            )
    finally:
        conn.close()


def main() -> int:
    now_epoch = int(time.time())
    bucket_epoch = (now_epoch // 300) * 300
    now_local = datetime.fromtimestamp(now_epoch, tz=TIMEZONE)

    try:
        data = asyncio.run(_read_inverter(GOODWE_HOST))
    except Exception as exc:
        if _is_nighttime(now_local):
            # Log a clean zero-output standby point if the inverter sleeps overnight
            _save_row({
                "dateTime": bucket_epoch,
                "ppv1_w": 0, "vpv1_v": 0.0, "ipv1_a": 0.0,
                "ppv2_w": 0, "vpv2_v": 0.0, "ipv2_a": 0.0,
                "ppv_w": 0, "ac_w": 0,
                "vgrid_v": None, "igrid_a": None, "fgrid_hz": None,
                "e_day_kwh": None, "e_total_kwh": None,
                "temp_c": None, "temp_air_c": None,
                "work_mode": 0, "error_codes": 0, "warning_code": 0, "rssi": None,
            })
            return 0
        print(f"GoodWe poll failed ({GOODWE_HOST}): {exc}", file=sys.stderr)
        return 1

    ac_w = _num(data, "total_inverter_power", int)
    if ac_w is None:
        ac_w = _num(data, "active_power", int)
    if ac_w is None:
        ac_w = _num(data, "pgrid", int)
    ac_w_clean = max(0, ac_w) if ac_w is not None else None

    bucket_local = datetime.fromtimestamp(bucket_epoch, tz=TIMEZONE)
    e_day_kwh = _num(data, "e_day", float)
    # Zero out stale previous-day e_day carryover before 04:30 local time while AC output is 0 W
    if (
        e_day_kwh is not None
        and e_day_kwh > 0.0
        and (ac_w_clean or 0) == 0
        and (bucket_local.hour * 60 + bucket_local.minute) < 270
    ):
        e_day_kwh = 0.0

    row = {
        "dateTime": bucket_epoch,
        "ppv1_w": _num(data, "ppv1", int),
        "vpv1_v": _num(data, "vpv1", float),
        "ipv1_a": _num(data, "ipv1", float),
        "ppv2_w": _num(data, "ppv2", int),
        "vpv2_v": _num(data, "vpv2", float),
        "ipv2_a": _num(data, "ipv2", float),
        "ppv_w": _num(data, "ppv", int),
        "ac_w": ac_w_clean,
        "vgrid_v": _num(data, "vgrid", float),
        "igrid_a": _num(data, "igrid", float),
        "fgrid_hz": _num(data, "fgrid", float),
        "e_day_kwh": e_day_kwh,
        "e_total_kwh": _num(data, "e_total", float),
        "temp_c": _num(data, "temperature", float),
        "temp_air_c": _num(data, "temperature_air", float),
        "work_mode": _num(data, "work_mode", int),
        "error_codes": _num(data, "error_codes", int),
        "warning_code": _num(data, "warning_code", int),
        "rssi": _num(data, "rssi", int),
    }

    _save_row(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())