#!/usr/bin/env python3
"""AGL Solar Savers $A accounting and HK1000 Solar vs. Net Grid telemetry."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from poll_hk1000 import connect_db

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

BRISBANE_TZ = ZoneInfo("Australia/Brisbane")


def _agl_config() -> dict[str, float]:
    load_dotenv(BASE_DIR / ".env", override=False)
    return {
        "usage_rate_c": float(os.getenv("AGL_USAGE_RATE_C", "36.64")),
        "supply_charge_c": float(os.getenv("AGL_SUPPLY_CHARGE_C", "149.77")),
        "fit_tier1_rate_c": float(os.getenv("AGL_FIT_TIER1_RATE_C", "8.0")),
        "fit_tier1_kwh_day": float(os.getenv("AGL_FIT_TIER1_KWH_DAY", "8.0")),
        "fit_tier2_rate_c": float(os.getenv("AGL_FIT_TIER2_RATE_C", "2.0")),
        "deficit_alert_w": float(os.getenv("AGL_DEFICIT_ALERT_W", "300")),
        "stale_alert_sec": float(os.getenv("HK1000_STALE_ALERT_SEC", "300")),
    }


def _calc_day_money(
    export_kwh: float,
    import_kwh: float,
    self_use_min_kwh: float,
    cfg: dict[str, float],
) -> dict[str, float]:
    exp = max(0.0, export_kwh)
    imp = max(0.0, import_kwh)
    self_kwh = max(0.0, self_use_min_kwh)

    tier1_cap = cfg["fit_tier1_kwh_day"]
    tier1_kwh = min(exp, tier1_cap)
    tier2_kwh = max(0.0, exp - tier1_cap)

    export_aud = (
        tier1_kwh * cfg["fit_tier1_rate_c"] + tier2_kwh * cfg["fit_tier2_rate_c"]
    ) / 100.0
    import_aud = (imp * cfg["usage_rate_c"]) / 100.0
    supply_aud = cfg["supply_charge_c"] / 100.0
    self_use_aud = (self_kwh * cfg["usage_rate_c"]) / 100.0
    net_bill_aud = import_aud + supply_aud - export_aud

    return {
        "export_kwh": round(exp, 2),
        "import_kwh": round(imp, 2),
        "tier1_export_kwh": round(tier1_kwh, 2),
        "tier2_export_kwh": round(tier2_kwh, 2),
        "tier1_remaining_kwh": round(max(0.0, tier1_cap - tier1_kwh), 2),
        "tier1_pct": round((tier1_kwh / tier1_cap) * 100.0, 1) if tier1_cap > 0 else 0.0,
        "export_aud": round(export_aud, 2),
        "import_aud": round(import_aud, 2),
        "supply_aud": round(supply_aud, 2),
        "self_use_min_kwh": round(self_kwh, 2),
        "self_use_min_aud": round(self_use_aud, 2),
        "net_bill_aud": round(net_bill_aud, 2),
    }


def _fmt_time(ts: int, include_day: bool = False) -> str:
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
    if include_day:
        return dt.strftime("%a %I:%M %p").replace(" 0", " ")
    return dt.strftime("%I:%M %p").lstrip("0")


def _fmt_duration(seconds: int) -> str:
    mins = max(1, seconds // 60)
    if mins < 60:
        return f"{mins}m"
    hrs, rem = divmod(mins, 60)
    return f"{hrs}h {rem}m" if rem else f"{hrs}h"


def _detect_deficit_windows(
    rows: list[tuple],
    cfg: dict[str, float],
) -> list[dict[str, Any]]:
    """Find contiguous periods where grid import exceeds threshold during daylight solar."""
    threshold_w = cfg["deficit_alert_w"]
    usage_rate_c = cfg["usage_rate_c"]
    windows: list[dict[str, Any]] = []
    active: dict[str, Any] | None = None

    for idx, row in enumerate(rows):
        ts, gen_w, grid_w, _eg, _ee, e_imp, _pkts = row
        gen_val = gen_w or 0
        grid_val = grid_w or 0
        is_deficit = gen_val >= 200 and grid_val <= -threshold_w

        d_imp = 0.0
        if idx > 0 and e_imp is not None and rows[idx - 1][5] is not None:
            diff = e_imp - rows[idx - 1][5]
            if 0.0 <= diff <= 20.0:
                d_imp = diff

        if is_deficit:
            imp_kw = abs(grid_val) / 1000.0
            if active is None:
                active = {
                    "start_ts": ts,
                    "end_ts": ts,
                    "peak_import_kw": imp_kw,
                    "min_solar_kw": gen_val / 1000.0,
                    "import_kwh": d_imp,
                    "samples": 1,
                }
            elif ts - active["end_ts"] <= 180:
                active["end_ts"] = ts
                active["peak_import_kw"] = max(active["peak_import_kw"], imp_kw)
                active["min_solar_kw"] = min(active["min_solar_kw"], gen_val / 1000.0)
                active["import_kwh"] += d_imp
                active["samples"] += 1
            else:
                windows.append(active)
                active = {
                    "start_ts": ts,
                    "end_ts": ts,
                    "peak_import_kw": imp_kw,
                    "min_solar_kw": gen_val / 1000.0,
                    "import_kwh": d_imp,
                    "samples": 1,
                }
        elif active is not None and ts - active["end_ts"] > 180:
            windows.append(active)
            active = None

    if active is not None:
        windows.append(active)

    formatted: list[dict[str, Any]] = []
    for w in reversed(windows):
        dur_min = max(1, int(round((w["end_ts"] - w["start_ts"]) / 60.0)) + 1)
        cost_aud = (w["import_kwh"] * usage_rate_c) / 100.0
        start_lbl = _fmt_time(w["start_ts"])
        end_lbl = _fmt_time(w["end_ts"])
        formatted.append(
            {
                "start_label": start_lbl,
                "end_label": end_lbl,
                "range_label": start_lbl if start_lbl == end_lbl else f"{start_lbl} – {end_lbl}",
                "duration_min": dur_min,
                "peak_import_kw": round(w["peak_import_kw"], 2),
                "import_kwh": round(w["import_kwh"], 2),
                "cost_aud": round(cost_aud, 2),
            }
        )
    return formatted[:8]


def get_home_energy_payload(range_key: str = "today") -> dict[str, Any]:
    cfg = _agl_config()
    now_dt = datetime.now(BRISBANE_TZ)
    now_ts = int(now_dt.timestamp())
    today_start_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_str = today_start_dt.date().isoformat()
    month_prefix = today_str[:7]
    stale_sec = int(cfg["stale_alert_sec"])

    ledger_since_ts = int((today_start_dt - timedelta(days=35)).timestamp())

    if range_key == "7d":
        series_since_ts = now_ts - 7 * 86400
        bucket_sec = 1800
    elif range_key == "24h":
        series_since_ts = now_ts - 86400
        bucket_sec = 300
    else:
        range_key = "today"
        series_since_ts = int(today_start_dt.timestamp())
        bucket_sec = 60

    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT dateTime, gen_w, grid_export_w,
                   e_gen_total_kwh, e_export_total_kwh, e_import_total_kwh,
                   packets_total
            FROM meter_archive
            WHERE dateTime >= %s
            ORDER BY dateTime ASC
            """,
            (ledger_since_ts,),
        )
        all_rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    if not all_rows:
        return {
            "available": False,
            "range": range_key,
            "tariff": cfg,
            "health": {
                "is_stale": True,
                "reason": "no_data",
                "stale_threshold_sec": stale_sec,
                "message": "No HK1000 rows found in meter_archive yet.",
            },
        }

    daily_acc: dict[str, dict[str, float]] = defaultdict(
        lambda: {"exp": 0.0, "imp": 0.0, "gen": 0.0, "self_min": 0.0, "samples": 0}
    )

    prev = None
    for row in all_rows:
        ts, gen_w, grid_w, e_gen, e_exp, e_imp, _pkts = row
        day_key = datetime.fromtimestamp(ts, BRISBANE_TZ).date().isoformat()
        daily_acc[day_key]["samples"] += 1

        if prev is not None:
            p_ts, _p_gen_w, _p_grid_w, p_eg, p_ee, p_ei, _p_pkts = prev
            dt_sec = ts - p_ts
            if e_exp is not None and p_ee is not None:
                d_exp = e_exp - p_ee
                if 0.0 <= d_exp <= 50.0:
                    daily_acc[day_key]["exp"] += d_exp
            if e_imp is not None and p_ei is not None:
                d_imp = e_imp - p_ei
                if 0.0 <= d_imp <= 50.0:
                    daily_acc[day_key]["imp"] += d_imp
            if e_gen is not None and p_eg is not None:
                d_gen = e_gen - p_eg
                if 0.0 <= d_gen <= 50.0:
                    daily_acc[day_key]["gen"] += d_gen
            if 1 <= dt_sec <= 600 and gen_w is not None and grid_w is not None:
                self_w = max(0, gen_w - max(0, grid_w))
                daily_acc[day_key]["self_min"] += (self_w * (dt_sec / 3600.0)) / 1000.0
        prev = row

    if today_str not in daily_acc:
        daily_acc[today_str] = {"exp": 0.0, "imp": 0.0, "gen": 0.0, "self_min": 0.0, "samples": 0}

    daily_ledger = []
    for day_key in sorted(daily_acc.keys(), reverse=True):
        acc = daily_acc[day_key]
        money = _calc_day_money(acc["exp"], acc["imp"], acc["self_min"], cfg)
        daily_ledger.append(
            {
                "date": day_key,
                "goodwe_gen_kwh": round(acc["gen"], 2),
                "samples": int(acc["samples"]),
                **money,
            }
        )

    today_summary = next((d for d in daily_ledger if d["date"] == today_str), daily_ledger[0])

    mtd_days = [d for d in daily_ledger if d["date"].startswith(month_prefix)]
    mtd_summary = {
        "month": month_prefix,
        "days_logged": len(mtd_days),
        "export_kwh": round(sum(d["export_kwh"] for d in mtd_days), 2),
        "import_kwh": round(sum(d["import_kwh"] for d in mtd_days), 2),
        "export_aud": round(sum(d["export_aud"] for d in mtd_days), 2),
        "import_aud": round(sum(d["import_aud"] for d in mtd_days), 2),
        "supply_aud": round(sum(d["supply_aud"] for d in mtd_days), 2),
        "self_use_min_kwh": round(sum(d["self_use_min_kwh"] for d in mtd_days), 2),
        "self_use_min_aud": round(sum(d["self_use_min_aud"] for d in mtd_days), 2),
        "net_bill_aud": round(sum(d["net_bill_aud"] for d in mtd_days), 2),
    }

    # Dual-layer staleness detection: DB row age AND packet counter movement
    last_ts, last_gen_w, last_grid_w, _leg, _lee, _lei, last_pkts = all_rows[-1]
    db_age_sec = max(0, now_ts - last_ts)

    last_pkt_ts = last_ts
    if last_pkts is not None:
        for row in reversed(all_rows):
            if row[6] == last_pkts:
                last_pkt_ts = row[0]
            else:
                break
    packet_age_sec = max(0, now_ts - last_pkt_ts)

    if db_age_sec > stale_sec:
        is_stale = True
        stale_reason = "poller_stopped"
        health_msg = (
            f"No new meter rows logged for {_fmt_duration(db_age_sec)} "
            f"(last DB write {_fmt_time(last_ts)} — check weatherwall-hk1000.timer or sems_mitm_exporter)"
        )
    elif packet_age_sec > stale_sec:
        is_stale = True
        stale_reason = "stream_frozen"
        health_msg = (
            f"HK1000 packet counter frozen at {last_pkts} for {_fmt_duration(packet_age_sec)} "
            f"(last new packet {_fmt_time(last_pkt_ts)} — check HK1000 Wi-Fi or goodwe_router)"
        )
    else:
        is_stale = False
        stale_reason = "ok"
        health_msg = f"Live HK1000 stream (pkt #{last_pkts}, updated {_fmt_time(last_pkt_ts)})"

    health = {
        "is_stale": is_stale,
        "reason": stale_reason,
        "stale_threshold_sec": stale_sec,
        "db_age_sec": db_age_sec,
        "packet_age_sec": packet_age_sec,
        "last_db_at": _fmt_time(last_ts),
        "last_packet_at": _fmt_time(last_pkt_ts),
        "packets_total": last_pkts,
        "message": health_msg,
    }

    gen_val = last_gen_w or 0
    grid_val = last_grid_w or 0
    alert_w = cfg["deficit_alert_w"]

    if is_stale:
        status = {
            "state": "crit",
            "badge": "Meter Stale",
            "detail": health_msg,
            "is_deficit": False,
            "is_stale": True,
        }
    elif grid_val >= 200:
        rate_c = (
            cfg["fit_tier1_rate_c"]
            if today_summary["tier1_remaining_kwh"] > 0
            else cfg["fit_tier2_rate_c"]
        )
        earn_c_hr = (grid_val / 1000.0) * rate_c
        status = {
            "state": "ok",
            "badge": "Exporting Surplus",
            "detail": f"+{grid_val / 1000.0:.2f} kW headroom · Earning {earn_c_hr:.1f} c/hr",
            "is_deficit": False,
            "is_stale": False,
        }
    elif grid_val <= -alert_w and gen_val >= 200:
        cost_c_hr = (abs(grid_val) / 1000.0) * cfg["usage_rate_c"]
        status = {
            "state": "crit",
            "badge": "Solar Exceeded",
            "detail": f"Importing {abs(grid_val) / 1000.0:.2f} kW while solar is active ({cost_c_hr:.0f} c/hr)",
            "is_deficit": True,
            "is_stale": False,
        }
    elif grid_val <= -alert_w:
        cost_c_hr = (abs(grid_val) / 1000.0) * cfg["usage_rate_c"]
        status = {
            "state": "warn",
            "badge": "Grid Import",
            "detail": f"Drawing {abs(grid_val) / 1000.0:.2f} kW from grid ({cost_c_hr:.0f} c/hr)",
            "is_deficit": False,
            "is_stale": False,
        }
    else:
        status = {
            "state": "ok",
            "badge": "Near Balanced",
            "detail": f"Net grid within ±{int(alert_w)} W ({grid_val:+d} W)",
            "is_deficit": False,
            "is_stale": False,
        }

    series_rows = [r for r in all_rows if r[0] >= series_since_ts]
    today_rows = [r for r in all_rows if r[0] >= int(today_start_dt.timestamp())]
    deficit_windows = _detect_deficit_windows(today_rows, cfg)

    buckets: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for r in series_rows:
        b_ts = (r[0] // bucket_sec) * bucket_sec
        buckets[b_ts].append((r[1] or 0, r[2] or 0))

    include_day = range_key == "7d"
    labels, gen_kw, grid_kw, export_kw, import_kw = [], [], [], [], []
    for b_ts in sorted(buckets.keys()):
        pts = buckets[b_ts]
        avg_gen = sum(p[0] for p in pts) / len(pts) / 1000.0
        avg_grid = sum(p[1] for p in pts) / len(pts) / 1000.0
        labels.append(_fmt_time(b_ts, include_day=include_day))
        gen_kw.append(round(avg_gen, 2))
        grid_kw.append(round(avg_grid, 2))
        export_kw.append(round(max(0.0, avg_grid), 2))
        import_kw.append(round(min(0.0, avg_grid), 2))

    return {
        "available": True,
        "range": range_key,
        "updated_at": _fmt_time(last_pkt_ts),
        "age_sec": max(db_age_sec, packet_age_sec),
        "tariff": cfg,
        "health": health,
        "status": status,
        "current": {
            "goodwe_gen_w": gen_val,
            "goodwe_gen_kw": round(gen_val / 1000.0, 2),
            "grid_export_w": grid_val,
            "grid_export_kw": round(grid_val / 1000.0, 2),
            "exporting": grid_val >= 0,
        },
        "today": today_summary,
        "month": mtd_summary,
        "deficit_windows": deficit_windows,
        "daily_ledger": daily_ledger[:14],
        "series": {
            "labels": labels,
            "goodwe_kw": gen_kw,
            "grid_kw": grid_kw,
            "export_kw": export_kw,
            "import_kw": import_kw,
        },
        "note": (
            "Export earnings, import cost, and A/C deficit alerts are exact across both inverters. "
            "Self-consumption savings reflect a conservative GoodWe-measured minimum because the older Fronius is unmetered."
        ),
    }


if __name__ == "__main__":
    print(json.dumps(get_home_energy_payload("today"), indent=2))
