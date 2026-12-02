#!/usr/bin/env python3
"""Standalone estimator for cumulative solar savings since house purchase and GoodWe install."""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from energy_metrics import (
    BRISBANE_TZ,
    _agl_config,
    _calc_day_money,
    _calibrate_estimator,
    _estimate_point,
)
from poll_hk1000 import connect_db

DEFAULT_PURCHASE_DATE = "2022-03-18"
DEFAULT_GOODWE_DATE = "2023-07-19"

# Relative daily solar exposure by month for Brisbane (annual mean = 1.00, BOM Brisbane Aero)
BRISBANE_SOLAR_WEIGHTS: dict[int, float] = {
    1: 1.267,  # Jan
    2: 1.135,  # Feb
    3: 1.025,  # Mar
    4: 0.871,  # Apr
    5: 0.716,  # May
    6: 0.645,  # Jun
    7: 0.705,  # Jul
    8: 0.860,  # Aug
    9: 1.052,  # Sep
    10: 1.174,  # Oct
    11: 1.262,  # Nov
    12: 1.289,  # Dec
}

DAYLIGHT_START_HR = 6
DAYLIGHT_END_HR = 18
FULL_DAYLIGHT_SEC = (DAYLIGHT_END_HR - DAYLIGHT_START_HR) * 3600
COMPLETE_DAYLIGHT_SEC = 10 * 3600  # >= 10 of 12 daylight hours logged


def _parse_iso_date(raw: str) -> date:
    try:
        return datetime.strptime(raw.strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"Invalid date '{raw}'. Use YYYY-MM-DD format.") from exc


def _fmt_date(d: date) -> str:
    return d.strftime("%d %b %Y").lstrip("0")


def _fmt_aud(val: float) -> str:
    sign = "-" if val < 0 else ""
    return f"{sign}${abs(val):,.2f}"


def _fetch_db_data() -> tuple[list[tuple], float | None]:
    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT dateTime, gen_w, grid_export_w,
                   e_gen_total_kwh, e_export_total_kwh, e_import_total_kwh,
                   packets_total
            FROM meter_archive
            ORDER BY dateTime ASC
            """
        )
        meter_rows = cur.fetchall()

        goodwe_lifetime_kwh: float | None = None
        try:
            cur.execute("SELECT MAX(e_total_kwh) FROM solar_archive")
            row = cur.fetchone()
            if row and row[0] is not None and float(row[0]) > 0:
                goodwe_lifetime_kwh = round(float(row[0]), 1)
        except Exception:
            goodwe_lifetime_kwh = None

        cur.close()
        return list(meter_rows), goodwe_lifetime_kwh
    finally:
        conn.close()


def _aggregate_logged_days(
    all_rows: list[tuple],
    cal: dict[str, Any],
    cfg: dict[str, float],
) -> dict[date, dict[str, Any]]:
    raw_days: dict[date, dict[str, float]] = defaultdict(
        lambda: {
            "exp": 0.0,
            "imp": 0.0,
            "gw_counter": 0.0,
            "gw_int": 0.0,
            "self_min": 0.0,
            "self_est": 0.0,
            "fr_gen": 0.0,
            "fr_only_self": 0.0,
            "fr_only_exp": 0.0,
            "fr_only_imp": 0.0,
            "covered_sec": 0.0,
            "daylight_sec": 0.0,
            "samples": 0.0,
        }
    )

    prev = None
    for row in all_rows:
        ts, gen_w, grid_w, e_gen, e_exp, e_imp, _pkts = row
        dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
        day_d = dt.date()
        acc = raw_days[day_d]
        acc["samples"] += 1

        if prev is not None:
            p_ts, _p_gen, _p_grid, p_eg, p_ee, p_ei, _p_pkts = prev
            dt_sec = ts - p_ts

            if e_exp is not None and p_ee is not None:
                d_exp = e_exp - p_ee
                if 0.0 <= d_exp <= 50.0:
                    acc["exp"] += d_exp
            if e_imp is not None and p_ei is not None:
                d_imp = e_imp - p_ei
                if 0.0 <= d_imp <= 50.0:
                    acc["imp"] += d_imp
            if e_gen is not None and p_eg is not None:
                d_gen = e_gen - p_eg
                if 0.0 <= d_gen <= 50.0:
                    acc["gw_counter"] += d_gen

            if 1 <= dt_sec <= 600:
                acc["covered_sec"] += dt_sec
                if DAYLIGHT_START_HR <= dt.hour < DAYLIGHT_END_HR:
                    acc["daylight_sec"] += dt_sec

                if gen_w is not None and grid_w is not None:
                    dt_hr = dt_sec / 3600.0
                    g_w = max(0, int(gen_w))
                    gr_w = int(grid_w)

                    acc["gw_int"] += (g_w * dt_hr) / 1000.0
                    self_min_w = max(0, g_w - max(0, gr_w))
                    acc["self_min"] += (self_min_w * dt_hr) / 1000.0

                    est = _estimate_point(ts, g_w, gr_w, cal, cfg)
                    tot_w = est["total_solar_est_w"]
                    fr_w = est["fronius_est_w"]
                    load_w = est["house_load_est_w"]

                    self_est_w = max(0, tot_w - max(0, gr_w))
                    acc["self_est"] += (self_est_w * dt_hr) / 1000.0
                    acc["fr_gen"] += (fr_w * dt_hr) / 1000.0

                    # Counterfactual replay: identical house load with Fronius only
                    fr_self_w = min(load_w, fr_w)
                    fr_exp_w = max(0, fr_w - load_w)
                    fr_imp_w = max(0, load_w - fr_w)
                    acc["fr_only_self"] += (fr_self_w * dt_hr) / 1000.0
                    acc["fr_only_exp"] += (fr_exp_w * dt_hr) / 1000.0
                    acc["fr_only_imp"] += (fr_imp_w * dt_hr) / 1000.0

        prev = row

    daily_stats: dict[date, dict[str, Any]] = {}
    for day_d, acc in sorted(raw_days.items()):
        dual_money = _calc_day_money(
            acc["exp"], acc["imp"], acc["self_min"], acc["self_est"], cfg
        )
        fr_only_money = _calc_day_money(
            acc["fr_only_exp"],
            acc["fr_only_imp"],
            acc["fr_only_self"],
            acc["fr_only_self"],
            cfg,
        )
        gw_kwh = acc["gw_counter"] if acc["gw_counter"] > 0.05 else acc["gw_int"]

        daily_stats[day_d] = {
            "date": day_d,
            "is_complete": acc["daylight_sec"] >= COMPLETE_DAYLIGHT_SEC,
            "covered_hours": round(acc["covered_sec"] / 3600.0, 2),
            "daylight_sec": acc["daylight_sec"],
            "daylight_hours": round(acc["daylight_sec"] / 3600.0, 2),
            "samples": int(acc["samples"]),
            "dual_saved_aud": dual_money["solar_savings_est_aud"],
            "dual_min_saved_aud": dual_money["solar_savings_min_aud"],
            "dual_self_aud": dual_money["self_use_est_aud"],
            "dual_export_aud": dual_money["export_aud"],
            "fr_only_saved_aud": fr_only_money["solar_savings_est_aud"],
            "fr_only_self_aud": fr_only_money["self_use_est_aud"],
            "fr_only_export_aud": fr_only_money["export_aud"],
            "gw_kwh": round(gw_kwh, 3),
            "fr_kwh": round(acc["fr_gen"], 3),
        }

    return daily_stats


def _build_seasonal_model(
    daily_stats: dict[date, dict[str, Any]],
) -> dict[str, Any]:
    complete_days = [d for d in daily_stats.values() if d["is_complete"]]

    if complete_days:
        pool = complete_days
        mode = "complete_days"
        scale_for_day = lambda _d: 1.0
    else:
        partial_days = [
            d for d in daily_stats.values() if d["daylight_sec"] >= 1800
        ]
        if not partial_days:
            raise RuntimeError(
                "Not enough daytime HK1000 data yet (need at least 30 minutes of daylight between 6 AM and 6 PM)."
            )
        pool = partial_days
        mode = "partial_day_prorated"
        scale_for_day = lambda d: min(
            3.0, FULL_DAYLIGHT_SEC / max(1800.0, float(d["daylight_sec"]))
        )

    dual_norms: list[float] = []
    fr_norms: list[float] = []
    gw_norms: list[float] = []
    month_buckets: dict[int, list[dict[str, Any]]] = defaultdict(list)

    for d in pool:
        m = d["date"].month
        w = BRISBANE_SOLAR_WEIGHTS[m]
        s = scale_for_day(d)
        dual_norms.append((d["dual_saved_aud"] * s) / w)
        fr_norms.append((d["fr_only_saved_aud"] * s) / w)
        gw_norms.append((d["gw_kwh"] * s) / w)
        if d["is_complete"]:
            month_buckets[m].append(d)

    base_dual = sum(dual_norms) / len(dual_norms)
    base_fr = sum(fr_norms) / len(fr_norms)
    base_gw = sum(gw_norms) / len(gw_norms)

    month_rates: dict[int, dict[str, Any]] = {}
    measured_months: list[int] = []

    for m in range(1, 13):
        m_days = month_buckets.get(m, [])
        if len(m_days) >= 7:
            measured_months.append(m)
            month_rates[m] = {
                "dual_aud": sum(x["dual_saved_aud"] for x in m_days) / len(m_days),
                "fr_only_aud": sum(x["fr_only_saved_aud"] for x in m_days) / len(m_days),
                "gw_kwh": sum(x["gw_kwh"] for x in m_days) / len(m_days),
                "source": f"measured ({len(m_days)}d)",
            }
        else:
            w = BRISBANE_SOLAR_WEIGHTS[m]
            month_rates[m] = {
                "dual_aud": base_dual * w,
                "fr_only_aud": base_fr * w,
                "gw_kwh": base_gw * w,
                "source": "seasonal_model",
            }

    return {
        "mode": mode,
        "complete_days_count": len(complete_days),
        "pool_days_count": len(pool),
        "measured_months": measured_months,
        "annual_avg_dual_aud_day": round(base_dual, 2),
        "annual_avg_fr_only_aud_day": round(base_fr, 2),
        "annual_avg_gw_kwh_day": round(base_gw, 2),
        "month_rates": month_rates,
    }


def compute_lifetime_savings(
    purchase_date: date,
    goodwe_date: date,
) -> dict[str, Any]:
    today = datetime.now(BRISBANE_TZ).date()
    if purchase_date > goodwe_date:
        raise ValueError("Purchase date must be on or before GoodWe install date.")
    if goodwe_date > today:
        raise ValueError("GoodWe install date cannot be in the future.")

    cfg = _agl_config()
    all_rows, goodwe_lifetime_kwh = _fetch_db_data()
    if not all_rows:
        raise RuntimeError("No rows found in meter_archive yet.")

    cal = _calibrate_estimator(all_rows, cfg)
    daily_stats = _aggregate_logged_days(all_rows, cal, cfg)
    model = _build_seasonal_model(daily_stats)
    month_rates = model["month_rates"]

    phase1_days = 0
    phase1_fr_only_aud = 0.0

    phase2_days = 0
    phase2_dual_aud = 0.0
    phase2_fr_only_counterfactual_aud = 0.0
    phase2_gw_modeled_kwh = 0.0
    actual_days_used = 0
    actual_dual_aud = 0.0

    cursor = purchase_date
    while cursor <= today:
        mr = month_rates[cursor.month]
        if cursor < goodwe_date:
            phase1_days += 1
            phase1_fr_only_aud += mr["fr_only_aud"]
        else:
            phase2_days += 1
            logged = daily_stats.get(cursor)
            if logged is not None and (logged["is_complete"] or cursor == today):
                actual_days_used += 1
                actual_dual_aud += logged["dual_saved_aud"]
                phase2_dual_aud += logged["dual_saved_aud"]
                phase2_fr_only_counterfactual_aud += logged["fr_only_saved_aud"]
                phase2_gw_modeled_kwh += logged["gw_kwh"]
            else:
                phase2_dual_aud += mr["dual_aud"]
                phase2_fr_only_counterfactual_aud += mr["fr_only_aud"]
                phase2_gw_modeled_kwh += mr["gw_kwh"]

        cursor += timedelta(days=1)

    since_purchase_aud = phase1_fr_only_aud + phase2_dual_aud
    since_goodwe_dual_aud = phase2_dual_aud
    goodwe_incremental_aud = max(0.0, phase2_dual_aud - phase2_fr_only_counterfactual_aud)

    # Cross-check seasonal model against GoodWe's actual hardware lifetime kWh counter
    odometer: dict[str, Any] = {
        "actual_goodwe_lifetime_kwh": goodwe_lifetime_kwh,
        "modeled_goodwe_kwh": round(phase2_gw_modeled_kwh, 1),
        "ratio": None,
        "calibrated_applied": False,
    }
    anchored_since_purchase_aud = None
    anchored_since_goodwe_aud = None
    anchored_goodwe_incremental_aud = None

    if goodwe_lifetime_kwh is not None and phase2_gw_modeled_kwh > 100.0:
        raw_ratio = goodwe_lifetime_kwh / phase2_gw_modeled_kwh
        clamped_ratio = max(0.60, min(1.40, raw_ratio))
        odometer["ratio"] = round(raw_ratio, 3)
        odometer["clamped_ratio"] = round(clamped_ratio, 3)
        odometer["calibrated_applied"] = True

        # Anchor only the estimated historical portion; keep exact logged days untouched
        est_phase2_dual = max(0.0, phase2_dual_aud - actual_dual_aud)
        anchored_phase1 = phase1_fr_only_aud * clamped_ratio
        anchored_phase2 = actual_dual_aud + (est_phase2_dual * clamped_ratio)
        anchored_since_purchase_aud = round(anchored_phase1 + anchored_phase2, 2)
        anchored_since_goodwe_aud = round(anchored_phase2, 2)
        anchored_goodwe_incremental_aud = round(goodwe_incremental_aud * clamped_ratio, 2)

    if model["complete_days_count"] == 0:
        confidence = "Early (prorated from partial daylight data — run again after 1–2 full days)"
    elif model["complete_days_count"] < 14:
        confidence = (
            f"Building ({model['complete_days_count']} complete solar day"
            f"{'s' if model['complete_days_count'] != 1 else ''} logged; "
            f"seasonal curve + GoodWe odometer applied)"
        )
    elif len(model["measured_months"]) < 6:
        confidence = (
            f"Good ({model['complete_days_count']} complete days across "
            f"{len(model['measured_months'])} measured month(s))"
        )
    else:
        confidence = (
            f"High ({model['complete_days_count']} complete days across "
            f"{len(model['measured_months'])}/12 calendar months measured)"
        )

    return {
        "as_of": today.isoformat(),
        "dates": {
            "purchase_date": purchase_date.isoformat(),
            "goodwe_install_date": goodwe_date.isoformat(),
            "phase1_days": phase1_days,
            "phase2_days": phase2_days,
            "total_days": phase1_days + phase2_days,
        },
        "tariff": {
            "usage_rate_c": cfg["usage_rate_c"],
            "supply_charge_c": cfg["supply_charge_c"],
            "fit_tier1_rate_c": cfg["fit_tier1_rate_c"],
            "fit_tier1_kwh_day": cfg["fit_tier1_kwh_day"],
            "fit_tier2_rate_c": cfg["fit_tier2_rate_c"],
        },
        "data_quality": {
            "meter_rows": len(all_rows),
            "first_logged_date": min(daily_stats.keys()).isoformat(),
            "last_logged_date": max(daily_stats.keys()).isoformat(),
            "complete_solar_days": model["complete_days_count"],
            "measured_months_count": len(model["measured_months"]),
            "actual_days_in_totals": actual_days_used,
            "actual_logged_savings_aud": round(actual_dual_aud, 2),
            "confidence": confidence,
            "estimator_calibration": cal,
        },
        "daily_baseline_annual_avg": {
            "fronius_only_aud_day": model["annual_avg_fr_only_aud_day"],
            "dual_system_aud_day": model["annual_avg_dual_aud_day"],
            "goodwe_kwh_day": model["annual_avg_gw_kwh_day"],
        },
        "seasonal_estimate": {
            "since_house_purchase_aud": round(since_purchase_aud, 2),
            "phase1_fronius_only_aud": round(phase1_fr_only_aud, 2),
            "since_goodwe_install_total_aud": round(since_goodwe_dual_aud, 2),
            "goodwe_incremental_value_aud": round(goodwe_incremental_aud, 2),
        },
        "goodwe_odometer_check": odometer,
        "odometer_anchored_estimate": {
            "since_house_purchase_aud": anchored_since_purchase_aud,
            "since_goodwe_install_total_aud": anchored_since_goodwe_aud,
            "goodwe_incremental_value_aud": anchored_goodwe_incremental_aud,
        }
        if odometer["calibrated_applied"]
        else None,
    }


def _print_report(res: dict[str, Any]) -> None:
    d = res["dates"]
    dq = res["data_quality"]
    t = res["tariff"]
    b = res["daily_baseline_annual_avg"]
    s = res["seasonal_estimate"]
    odo = res["goodwe_odometer_check"]
    anc = res["odometer_anchored_estimate"]

    p_dt = _parse_iso_date(d["purchase_date"])
    g_dt = _parse_iso_date(d["goodwe_install_date"])
    as_of = _parse_iso_date(res["as_of"])

    bar = "=" * 68
    thin = "-" * 68
    print(bar)
    print(f"  LIFETIME SOLAR SAVINGS ESTIMATE  (as of {_fmt_date(as_of)})")
    print(bar)
    print(f"  Confidence   : {dq['confidence']}")
    print(
        f"  Meter Data   : {dq['first_logged_date']} -> {dq['last_logged_date']} "
        f"({dq['meter_rows']:,} rows, {dq['complete_solar_days']} complete solar days)"
    )
    print(
        f"  Tariff Basis : {t['usage_rate_c']:.2f}c/kWh usage | "
        f"{t['fit_tier1_rate_c']:g}c FiT (first {t['fit_tier1_kwh_day']:g} kWh/d) / "
        f"{t['fit_tier2_rate_c']:g}c thereafter"
    )
    print(
        f"  Annual Avg   : Fronius-only ~{_fmt_aud(b['fronius_only_aud_day'])}/day | "
        f"Dual system ~{_fmt_aud(b['dual_system_aud_day'])}/day"
    )
    print(thin)

    print(
        f"  1) SINCE HOUSE PURCHASE ({_fmt_date(p_dt)} -> {_fmt_date(as_of)} · {d['total_days']:,} days)"
    )
    print(
        f"     - Phase 1 (Fronius only, {d['phase1_days']:,} days) : {_fmt_aud(s['phase1_fronius_only_aud']):>12}"
    )
    print(
        f"     - Phase 2 (Dual system,  {d['phase2_days']:,} days) : {_fmt_aud(s['since_goodwe_install_total_aud']):>12}"
    )
    print(
        f"     => Seasonal Estimate Total                : {_fmt_aud(s['since_house_purchase_aud']):>12}"
    )
    if anc:
        print(
            f"     => GoodWe-Odometer Anchored Total         : {_fmt_aud(anc['since_house_purchase_aud']):>12}"
        )

    print(thin)
    print(
        f"  2) SINCE GOODWE INSTALL ({_fmt_date(g_dt)} -> {_fmt_date(as_of)} · {d['phase2_days']:,} days)"
    )
    print(
        f"     - Combined Dual-System Savings            : {_fmt_aud(s['since_goodwe_install_total_aud']):>12}"
    )
    print(
        f"     - Incremental Value of Adding GoodWe      : {_fmt_aud(s['goodwe_incremental_value_aud']):>12}"
    )
    if anc:
        print(
            f"     => GoodWe-Odometer Anchored Dual Total    : {_fmt_aud(anc['since_goodwe_install_total_aud']):>12}"
        )
        print(
            f"     => GoodWe-Odometer Anchored Add-On Value  : {_fmt_aud(anc['goodwe_incremental_value_aud']):>12}"
        )

    print(thin)
    if odo["actual_goodwe_lifetime_kwh"] is not None:
        ratio_txt = f"{odo['ratio']:.2f}x" if odo["ratio"] is not None else "--"
        print(
            f"  GoodWe Odometer Check : Actual {odo['actual_goodwe_lifetime_kwh']:,.1f} kWh "
            f"vs Model {odo['modeled_goodwe_kwh']:,.1f} kWh ({ratio_txt})"
        )
    print(
        f"  Exact Logged Portion  : {_fmt_aud(dq['actual_logged_savings_aud'])} "
        f"across {dq['actual_days_in_totals']} logged day(s)"
    )
    print(
        "  Note: Valued in today's AGL Solar Savers tariff rates from .env."
    )
    print(bar)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Estimate cumulative solar savings since house purchase and GoodWe installation."
    )
    parser.add_argument(
        "--purchase-date",
        default=DEFAULT_PURCHASE_DATE,
        help=f"House purchase date YYYY-MM-DD (default: {DEFAULT_PURCHASE_DATE})",
    )
    parser.add_argument(
        "--goodwe-date",
        default=DEFAULT_GOODWE_DATE,
        help=f"GoodWe install date YYYY-MM-DD (default: {DEFAULT_GOODWE_DATE})",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON instead of a formatted summary.",
    )
    args = parser.parse_args()

    try:
        res = compute_lifetime_savings(
            _parse_iso_date(args.purchase_date),
            _parse_iso_date(args.goodwe_date),
        )
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, indent=2))
    else:
        _print_report(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())