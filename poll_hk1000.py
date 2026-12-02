#!/usr/bin/env python3
"""Scrape local GoodWe HK1000 Prometheus metrics into WeeWX MySQL (meter_archive)."""

import os
import re
import sys
import time
import urllib.request
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

METRICS_URL = os.getenv("HK1000_METRICS_URL", "http://127.0.0.1:14028/metrics")
TARGET_METRICS = {
    "meter_power_generation_watts",
    "meter_power_export_watts",
    "meter_energy_generation_decawatt_hours_total",
    "meter_energy_export_decawatt_hours_total",
    "meter_energy_import_decawatt_hours_total",
    "meter_metrics_packets_total",
}
LINE_RE = re.compile(r'^([a-zA-Z0-9_]+)\{([^}]*)\}\s+([-+eE0-9.]+)$')
SERIAL_RE = re.compile(r'serial="([^"]+)"')


def connect_db():
    host = os.getenv("DB_HOST", "127.0.0.1")
    port = int(os.getenv("DB_PORT", "3306"))
    db = os.getenv("DB_NAME", "weewx")
    user = os.getenv("DB_USER") or os.getenv("MYSQL_USER")
    password = (
        os.getenv("DB_PASS")
        or os.getenv("DB_PASSWORD")
        or os.getenv("MYSQL_PASSWORD")
        or ""
    )
    if not user:
        raise RuntimeError("Missing DB_USER / MYSQL_USER in .env")

    try:
        import pymysql
        return pymysql.connect(
            host=host, port=port, user=user, password=password,
            database=db, autocommit=True,
        )
    except ImportError:
        pass

    try:
        import mysql.connector   # pyright: ignore[reportMissingImports]
        conn = mysql.connector.connect(
            host=host, port=port, user=user, password=password, database=db,
        )
        conn.autocommit = True
        return conn
    except ImportError:
        pass

    import MySQLdb    # pyright: ignore[reportMissingModuleSource]
    conn = MySQLdb.connect(
        host=host, port=port, user=user, passwd=password, db=db,
    )
    conn.autocommit(True)
    return conn


def fetch_hk1000_metrics():
    with urllib.request.urlopen(METRICS_URL, timeout=5) as resp:
        body = resp.read().decode("utf-8", errors="replace")

    values = {}
    serial = None
    for raw in body.splitlines():
        if not raw or raw.startswith("#"):
            continue
        m = LINE_RE.match(raw.strip())
        if not m:
            continue
        name, labels, val_str = m.groups()
        if name not in TARGET_METRICS:
            continue
        values[name] = float(val_str)
        if serial is None:
            sm = SERIAL_RE.search(labels)
            if sm:
                serial = sm.group(1)

    return serial, values


def ensure_table(cur):
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS meter_archive (
            dateTime INT NOT NULL PRIMARY KEY,
            serial VARCHAR(32) NOT NULL,
            gen_w INT NULL,
            grid_export_w INT NULL,
            e_gen_total_kwh DOUBLE NULL,
            e_export_total_kwh DOUBLE NULL,
            e_import_total_kwh DOUBLE NULL,
            packets_total BIGINT NULL
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
        """
    )


def main():
    serial, m = fetch_hk1000_metrics()
    if not m or "meter_power_export_watts" not in m:
        print("No HK1000 meter metrics available yet; skipping insert.", file=sys.stderr)
        return 0

    ts_min = (int(time.time()) // 60) * 60
    gen_w = int(round(m["meter_power_generation_watts"])) if "meter_power_generation_watts" in m else None
    grid_export_w = int(round(m["meter_power_export_watts"]))
    e_gen = round(m["meter_energy_generation_decawatt_hours_total"] / 100.0, 2) if "meter_energy_generation_decawatt_hours_total" in m else None
    e_exp = round(m["meter_energy_export_decawatt_hours_total"] / 100.0, 2) if "meter_energy_export_decawatt_hours_total" in m else None
    e_imp = round(m["meter_energy_import_decawatt_hours_total"] / 100.0, 2) if "meter_energy_import_decawatt_hours_total" in m else None
    packets = int(round(m.get("meter_metrics_packets_total", 0)))

    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO meter_archive
                (dateTime, serial, gen_w, grid_export_w, e_gen_total_kwh, e_export_total_kwh, e_import_total_kwh, packets_total)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                serial = VALUES(serial),
                gen_w = VALUES(gen_w),
                grid_export_w = VALUES(grid_export_w),
                e_gen_total_kwh = VALUES(e_gen_total_kwh),
                e_export_total_kwh = VALUES(e_export_total_kwh),
                e_import_total_kwh = VALUES(e_import_total_kwh),
                packets_total = VALUES(packets_total)
            """,
            (ts_min, serial or "unknown", gen_w, grid_export_w, e_gen, e_exp, e_imp, packets),
        )
        cur.close()
    finally:
        conn.close()

    direction = "EXPORT" if grid_export_w >= 0 else "IMPORT"
    print(
        f"Logged {ts_min} ({serial}): gen={gen_w}W, grid={grid_export_w:+d}W ({direction}), "
        f"exp={e_exp} kWh, imp={e_imp} kWh, pkts={packets}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
