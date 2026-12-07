#!/home/dave/WeatherWall/venv/bin/python
"""Read-only CLI verifier for ABB/Fronius manual checkpoints using production Stage 2 energy_metrics."""

from __future__ import annotations

import argparse
import math
import sys
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import energy_metrics as em  # noqa: E402
from poll_hk1000 import connect_db  # noqa: E402

TZ = em.BRISBANE_TZ
LUX_TO_WM2 = 126.7
ABB_PANELS_PER_STRING = 8.0


def fval(v: Any) -> float | None:
    return float(v) if v is not None else None


def fmt(v: float | int | None, spec: str = ".0f", suffix: str = "", dash: str = "-") -> str:
    if v is None:
        return dash
    return f"{v:{spec}}{suffix}"


def rows_as_dicts(cur: Any) -> list[dict[str, Any]]:
    cols = [d[0] for d in (cur.description or [])]
    return [dict(zip(cols, r)) for r in (cur.fetchall() or [])]


def calc_wm2(rad: Any, lum: Any) -> float | None:
    if rad is not None:
        return float(rad)
    if lum is not None:
        return float(lum) / LUX_TO_WM2
    return None


def solar_planes(ts: int, cfg: dict[str, float]) -> tuple[float, float, float, float]:
    """Clear-sky ENU plane irradiance matching energy_metrics._fronius_geo_ratio."""
    dt = datetime.fromtimestamp(ts, TZ)
    doy = dt.timetuple().tm_yday
    local_hr = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    gamma = (2.0 * math.pi / 365.0) * (doy - 1 + (local_hr - 12.0) / 24.0)
    eqtime = 229.18 * (
        0.000075
        + 0.001868 * math.cos(gamma)
        - 0.032077 * math.sin(gamma)
        - 0.014615 * math.cos(2.0 * gamma)
        - 0.040849 * math.sin(2.0 * gamma)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(gamma)
        + 0.070257 * math.sin(gamma)
        - 0.006758 * math.cos(2.0 * gamma)
        + 0.000907 * math.sin(2.0 * gamma)
        - 0.002697 * math.cos(3.0 * gamma)
        + 0.00148 * math.sin(3.0 * gamma)
    )
    tst = local_hr * 60.0 + (eqtime + 4.0 * em.SITE_LON_DEG - 60.0 * em.SITE_TZ_OFFSET_HR)
    ha = math.radians((tst / 4.0) - 180.0)
    lat = math.radians(em.SITE_LAT_DEG)

    s_u = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha)
    if s_u <= 0.02:
        return s_u, 0.0, 0.0, 0.0
    s_e = -math.cos(decl) * math.sin(ha)
    s_n = math.cos(lat) * math.sin(decl) - math.sin(lat) * math.cos(decl) * math.cos(ha)

    tilt = math.radians(max(0.0, min(60.0, cfg["fronius_roof_tilt_deg"])))
    rot = math.radians(max(-45.0, min(45.0, cfg.get("fronius_azimuth_offset_deg", 4.0))))
    sin_b, cos_b = math.sin(tilt), math.cos(tilt)
    sin_r, cos_r = math.sin(rot), math.cos(rot)

    cos_n = max(0.0, (s_e * sin_r + s_n * cos_r) * sin_b + s_u * cos_b)
    cos_e = max(0.0, (s_e * cos_r - s_n * sin_r) * sin_b + s_u * cos_b)
    cos_w = max(0.0, (-s_e * cos_r + s_n * sin_r) * sin_b + s_u * cos_b)
    diff = 0.18 * s_u
    return s_u, 0.82 * cos_e + diff, 0.82 * cos_n + diff, 0.82 * cos_w + diff


def integrate_days(
    meter_rows: list[tuple[Any, ...]],
    wanted_dates: set[str],
    cal: dict[str, Any],
    cfg: dict[str, float],
) -> tuple[dict[str, list[tuple[Any, ...]]], dict[str, dict[str, Any]]]:
    """Integrate meter_archive using exact production energy_metrics._estimate_point."""
    by_day: dict[str, list[tuple[Any, ...]]] = defaultdict(list)
    day_info: dict[str, dict[str, Any]] = {}
    prev_ts: int | None = None
    prev_day_ts: dict[str, int] = {}

    for ts_r, gw_r, gr_r in meter_rows:
        ts_i = int(ts_r)
        dt_s = (ts_i - prev_ts) if (prev_ts is not None and 1 <= (ts_i - prev_ts) <= 600) else 0
        prev_ts = ts_i
        if gw_r is None or gr_r is None:
            continue
        d_iso = datetime.fromtimestamp(ts_i, TZ).date().isoformat()
        if d_iso not in wanted_dates:
            continue

        g = int(gw_r)
        gr = int(gr_r)
        pt = em._estimate_point(ts_i, g, gr, cal, cfg)
        est_w = int(pt["fronius_est_w"])
        hflr_w = int(pt["fronius_min_w"])
        fk = dt_s / 3_600_000.0

        info = day_info.get(d_iso)
        if info is None:
            info = {
                "first_ts": ts_i,
                "last_ts": ts_i,
                "samples": 0,
                "covered_s": 0,
                "gaps_gt_5m": 0,
                "gw_kwh": 0.0,
                "hflr_kwh": 0.0,
                "est_kwh": 0.0,
                "pk_gw_w": 0,
                "pk_est_w": 0,
            }
            day_info[d_iso] = info

        if d_iso in prev_day_ts and (ts_i - prev_day_ts[d_iso]) > 300:
            info["gaps_gt_5m"] += 1
        prev_day_ts[d_iso] = ts_i

        info["last_ts"] = ts_i
        info["samples"] += 1
        info["covered_s"] += dt_s
        info["gw_kwh"] += max(0, g) * fk
        info["hflr_kwh"] += hflr_w * fk
        info["est_kwh"] += est_w * fk
        if g > info["pk_gw_w"]:
            info["pk_gw_w"] = g
        if est_w > info["pk_est_w"]:
            info["pk_est_w"] = est_w

        by_day[d_iso].append(
            (
                ts_i,
                g,
                gr,
                float(pt["geo_ratio"]),
                float(pt["shade_mult"]),
                est_w,
                hflr_w,
                info["gw_kwh"],
                info["hflr_kwh"],
                info["est_kwh"],
            )
        )

    return by_day, day_info


def nearest_wx(wx_rows: list[tuple[int, float | None]], t: int, max_gap: int = 360) -> float | None:
    if not wx_rows:
        return None
    ts_list = [x[0] for x in wx_rows]
    idx = bisect_left(ts_list, t)
    best: tuple[int, float | None] | None = None
    for cand in (idx - 1, idx):
        if 0 <= cand < len(wx_rows):
            gap = abs(wx_rows[cand][0] - t)
            if gap <= max_gap and (best is None or gap < best[0]):
                best = (gap, wx_rows[cand][1])
    return best[1] if best else None


def shade_bin_stats(
    cal_rows: list[tuple[Any, ...]],
    base_w: int,
    cfg: dict[str, float],
) -> dict[str, Any]:
    """Recompute per-bin surviving shade_profile sample counts and contributing AEST dates."""
    b_start = int(getattr(em, "SHADE_BIN_START", 25))
    b_end = int(getattr(em, "SHADE_BIN_END", 33))
    soft_min = int(getattr(em, "SHADE_SOFT_MIN_SAMPLES", 5))
    full_min = int(getattr(em, "SHADE_FULL_MIN_SAMPLES", 10))
    tilt_deg = cfg["fronius_roof_tilt_deg"]
    az_offset_deg = cfg.get("fronius_azimuth_offset_deg", 4.0)
    geo_cap = cfg.get("fronius_geo_ratio_cap", 2.00)
    e_share = cfg["fronius_east_share"]
    w_share = cfg["fronius_west_share"]
    n_share = cfg["fronius_north_share"]
    gw_w_share = cfg.get("goodwe_west_share", 9.0 / 16.0)
    gw_n_share = cfg.get("goodwe_north_share", 7.0 / 16.0)

    counts: dict[int, int] = {b: 0 for b in range(b_start, b_end + 1)}
    days_by_bin: dict[int, set[str]] = {b: set() for b in range(b_start, b_end + 1)}

    for ts, gen_w, grid_w, *_rest in cal_rows:
        g = float(gen_w or 0)
        gr = float(grid_w or 0)
        if 500.0 <= g <= 4700.0 and gr > 0.0:
            ts_i = int(ts)
            dt = datetime.fromtimestamp(ts_i, TZ)
            b_idx = dt.hour * 2 + (1 if dt.minute >= 30 else 0)
            if not (b_start <= b_idx <= b_end):
                continue
            implied = (gr + float(base_w)) - g
            if implied <= 0.0:
                continue
            geo_r = em._fronius_geo_ratio(
                ts_i,
                tilt_deg,
                e_share,
                w_share,
                n_share,
                az_offset_deg,
                gw_w_share,
                gw_n_share,
                geo_cap,
            )
            if geo_r <= 0.0:
                continue
            sample_scale = implied / (g * geo_r)
            if 0.35 <= sample_scale <= 2.20:
                counts[b_idx] += 1
                days_by_bin[b_idx].add(dt.date().isoformat())

    pool_days = sorted({
        d for b in range(b_start, b_end + 1)
        if counts[b] >= soft_min
        for d in days_by_bin[b]
    })
    return {
        "b_start": b_start,
        "b_end": b_end,
        "soft_min": soft_min,
        "full_min": full_min,
        "counts": counts,
        "days_by_bin": days_by_bin,
        "pool_days": pool_days,
    }


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Verify saved ABB/Fronius LCD readings against the live Stage 2 estimator."
    )
    grp = ap.add_mutually_exclusive_group()
    grp.add_argument("--id", type=int, help="Inspect a specific fronius_manual_readings row ID.")
    grp.add_argument("--date", type=str, help="Inspect latest checkpoint (or day total) for YYYY-MM-DD.")
    ap.add_argument(
        "--oos",
        action="store_true",
        help="Also compute an out-of-sample estimate excluding the target date from calibration.",
    )
    ap.add_argument(
        "--cal-days",
        type=int,
        default=35,
        help="Rolling calibration window in days (default: 35, matching production).",
    )
    ap.add_argument(
        "--since",
        type=str,
        default=None,
        help="Filter Section 4 checkpoint history and accuracy summary to YYYY-MM-DD and later (AEST).",
    )
    ap.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Max checkpoint rows printed in history table (0 = all, default: 20).",
    )
    ap.add_argument(
        "--compact",
        action="store_true",
        help="Skip ±2.5 min stability window and GoodWe solar_archive trace.",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    cfg = em._agl_config()
    now_dt = datetime.now(TZ)
    today_start_dt = now_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    today_iso = today_start_dt.date().isoformat()
    cal_since_ts = int((today_start_dt - timedelta(days=max(1, args.cal_days))).timestamp())
    max_end_ts = int((today_start_dt + timedelta(days=1)).timestamp())

    if args.date:
        try:
            datetime.strptime(args.date.strip(), "%Y-%m-%d")
        except ValueError:
            print("Error: --date must be in YYYY-MM-DD format.", file=sys.stderr)
            return 2

    since_iso: str | None = None
    if args.since:
        try:
            since_iso = datetime.strptime(args.since.strip(), "%Y-%m-%d").date().isoformat()
        except ValueError:
            print("Error: --since must be in YYYY-MM-DD format.", file=sys.stderr)
            return 2

    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM fronius_manual_readings ORDER BY reading_ts ASC, id ASC")
        ck_rows = rows_as_dicts(cur)

        target: dict[str, Any] | None = None
        if args.id is not None:
            target = next((r for r in ck_rows if int(r["id"]) == args.id), None)
            if target is None:
                print(f"Error: checkpoint id={args.id} not found.", file=sys.stderr)
                return 1
            d_target = datetime.fromtimestamp(int(target["reading_ts"]), TZ).date().isoformat()
        elif args.date:
            d_target = args.date.strip()
            day_hits = [
                r for r in ck_rows
                if datetime.fromtimestamp(int(r["reading_ts"]), TZ).date().isoformat() == d_target
            ]
            target = day_hits[-1] if day_hits else None
        elif ck_rows:
            target = max(ck_rows, key=lambda r: (int(r["reading_ts"]), int(r["id"])))
            d_target = datetime.fromtimestamp(int(target["reading_ts"]), TZ).date().isoformat()
        else:
            d_target = today_iso

        fetch_since_ts = cal_since_ts
        if ck_rows:
            first_ck_day = datetime.fromtimestamp(int(ck_rows[0]["reading_ts"]), TZ).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            fetch_since_ts = min(fetch_since_ts, int(first_ck_day.timestamp()))
        tgt_day_start = datetime.strptime(d_target, "%Y-%m-%d").replace(tzinfo=TZ)
        t_day0 = int(tgt_day_start.timestamp())
        t_day1 = int((tgt_day_start + timedelta(days=1)).timestamp())
        fetch_since_ts = min(fetch_since_ts, t_day0)

        cur.execute(
            """
            SELECT dateTime, gen_w, grid_export_w
            FROM meter_archive
            WHERE dateTime >= %s AND dateTime < %s
            ORDER BY dateTime ASC
            """,
            (fetch_since_ts, max(max_end_ts, t_day1)),
        )
        meter_all = cur.fetchall() or []

        solar_rows: list[dict[str, Any]] = []
        gw_eday_max: float | None = None
        wx_rows: list[tuple[int, float | None]] = []

        if target is not None:
            t_tgt = int(target["reading_ts"])
            is_tgt_eod = str(target.get("reading_kind") or "").lower() == "eod"
            try:
                if is_tgt_eod:
                    cur.execute(
                        "SELECT MAX(e_day_kwh) FROM solar_archive WHERE dateTime >= %s AND dateTime < %s",
                        (t_day0, t_day1),
                    )
                    row_m = cur.fetchone()
                    gw_eday_max = fval(row_m[0]) if row_m else None
                elif not args.compact:
                    cur.execute(
                        """
                        SELECT dateTime, ppv1_w, vpv1_v, ipv1_a, ppv2_w, vpv2_v, ipv2_a, ac_w, e_day_kwh
                        FROM solar_archive
                        WHERE dateTime >= %s AND dateTime <= %s
                        ORDER BY dateTime ASC
                        """,
                        (t_tgt - 600, t_tgt + 600),
                    )
                    solar_rows = rows_as_dicts(cur)
            except Exception:
                pass

            if not is_tgt_eod:
                try:
                    cur.execute(
                        """
                        SELECT dateTime, radiation, luminosity
                        FROM archive
                        WHERE dateTime >= %s AND dateTime <= %s
                        ORDER BY dateTime ASC
                        """,
                        (t_tgt - 900, t_tgt + 900),
                    )
                    wx_rows = [(int(r[0]), calc_wm2(r[1], r[2])) for r in (cur.fetchall() or [])]
                except Exception:
                    pass
        else:
            try:
                cur.execute(
                    "SELECT MAX(e_day_kwh) FROM solar_archive WHERE dateTime >= %s AND dateTime < %s",
                    (t_day0, t_day1),
                )
                row_m = cur.fetchone()
                gw_eday_max = fval(row_m[0]) if row_m else None
            except Exception:
                pass

        cur.close()
    finally:
        conn.close()

    if not meter_all:
        print("No meter_archive rows found in the requested window.")
        return 1

    cal_rows = [r for r in meter_all if int(r[0]) >= cal_since_ts]
    cal = em._calibrate_estimator(cal_rows, cfg)
    base_w = int(cal["baseload_w"])

    print(f"=== 1. PRODUCTION STAGE 2 CALIBRATION ({args.cal_days}d window) ===")
    print(
        f"  Geometry     : tilt={cal['roof_tilt_deg']:.1f}°  az={cal.get('azimuth_offset_deg', 4.0):+.1f}°  "
        f"cap={cal.get('geo_ratio_cap', 2.0):.2f}  |  GW: {cal.get('goodwe_orientation', '-')}  |  ABB: {cal['fronius_orientation']}"
    )
    print(
        f"  Baseload     : {base_w} W ({cal['baseload_source']})  |  "
        f"Scale: {cal['scale_factor']:.3f} ({cal['calibration_source']})"
    )
    s_prof = cal.get("shade_profile") or {}
    int_prof = {int(b): float(v) for b, v in s_prof.items()}
    sb = shade_bin_stats(cal_rows, base_w, cfg)
    b_start, b_end = sb["b_start"], sb["b_end"]
    soft_min, full_min = sb["soft_min"], sb["full_min"]
    sb_counts, sb_days, pool_days = sb["counts"], sb["days_by_bin"], sb["pool_days"]
    cal_days_eff = max(1, args.cal_days)

    def _bhm(bi: int) -> str:
        return f"{(bi * 30) // 60:02d}:{(bi * 30) % 60:02d}"

    def _exp(d_iso: str) -> str:
        return (datetime.strptime(d_iso, "%Y-%m-%d") + timedelta(days=cal_days_eff)).strftime("%Y-%m-%d")

    span_note = ""
    if len(pool_days) == 1:
        span_note = f"  [1d: {pool_days[0]}]"
    elif len(pool_days) > 1:
        end_s = pool_days[-1][5:] if pool_days[0][:4] == pool_days[-1][:4] else pool_days[-1]
        span_note = f"  [{len(pool_days)}d: {pool_days[0]}..{end_s}]"

    knots_parts: list[str] = []
    for bi in sorted(int_prof):
        bn = sb_counts.get(bi, 0)
        bd = len(sb_days.get(bi, ()))
        star = "*" if bn < full_min else ""
        day_tag = "/1d" if bd == 1 else ""
        knots_parts.append(f"{_bhm(bi)}={int_prof[bi]:.2f}x({bn}{star}{day_tag})")
    knots_s = ", ".join(knots_parts)

    print(f"  Shade        : {cal.get('shade_source', 'none')}{span_note}")
    if knots_s:
        print(f"  Shade knots  : {knots_s}")

    if int_prof or any(sb_counts.values()):
        warn_bits: list[str] = []
        missing = [b for b in range(b_start, b_end + 1) if b not in int_prof]
        if missing:
            warn_bits.append(
                f"missing(<{soft_min}): " + ", ".join(f"{_bhm(b)}(n={sb_counts[b]})" for b in missing)
            )
        sparse = [b for b in range(b_start, b_end + 1) if soft_min <= sb_counts[b] < full_min]
        if sparse:
            warn_bits.append(
                f"sparse(<{full_min}): "
                + ", ".join(f"{_bhm(b)}(n={sb_counts[b]}, wt={sb_counts[b] / full_min:.1f})" for b in sparse)
            )
        sole_by_day: dict[str, list[int]] = defaultdict(list)
        for b in range(b_start, b_end + 1):
            if b in int_prof and len(sb_days[b]) == 1:
                sole_by_day[next(iter(sb_days[b]))].append(b)
        if sole_by_day:
            s_parts = [
                f"{','.join(_bhm(b) for b in bs)} ({d}, expires {_exp(d)})"
                for d, bs in sorted(sole_by_day.items())
            ]
            warn_bits.append("sole-day: " + "; ".join(s_parts))
        if warn_bits and pool_days:
            warn_bits.append(f"pool expires: {_exp(pool_days[-1])}")
        if warn_bits:
            print(f"  Shade warn   : {' | '.join(warn_bits)}")

    wanted_dates = {
        datetime.fromtimestamp(int(r["reading_ts"]), TZ).date().isoformat()
        for r in ck_rows
    }
    wanted_dates.add(d_target)
    wanted_dates.add(today_iso)
    by_day, day_info = integrate_days(meter_all, wanted_dates, cal, cfg)

    cal_oos: dict[str, Any] | None = None
    oos_pts: list[tuple[Any, ...]] = []
    oos_info: dict[str, Any] | None = None
    if args.oos:
        oos_cal_rows = [
            r for r in cal_rows
            if datetime.fromtimestamp(int(r[0]), TZ).date().isoformat() != d_target
        ]
        cal_oos = em._calibrate_estimator(oos_cal_rows, cfg)
        o_by, o_inf = integrate_days(meter_all, {d_target}, cal_oos, cfg)
        oos_pts = o_by.get(d_target, [])
        oos_info = o_inf.get(d_target)

    # --- Target day or checkpoint detail ---
    if target is None:
        inf = day_info.get(d_target)
        print(f"\n=== 2. DAY SUMMARY: {d_target} (no saved checkpoint yet) ===")
        if not inf:
            print("  No meter_archive rows logged for this date.")
        else:
            f_hm = datetime.fromtimestamp(inf["first_ts"], TZ).strftime("%H:%M")
            l_hm = datetime.fromtimestamp(inf["last_ts"], TZ).strftime("%H:%M")
            gw_ref = f"  (solar_archive max={gw_eday_max:.1f} kWh)" if gw_eday_max is not None else ""
            print(f"  Coverage     : {f_hm}..{l_hm} ({inf['samples']} rows, {inf['covered_s']/3600:.2f} hr, gaps>5m={inf['gaps_gt_5m']})")
            print(f"  GoodWe CT2   : {inf['gw_kwh']:.2f} kWh  (peak {inf['pk_gw_w']} W){gw_ref}")
            print(f"  ABB Est (S2) : {inf['est_kwh']:.2f} kWh  (peak {inf['pk_est_w']} W, HardFloor {inf['hflr_kwh']:.2f} kWh)")
            print(f"  Total Solar  : {inf['gw_kwh'] + inf['est_kwh']:.2f} kWh")
            if oos_info and cal_oos:
                print(f"  ABB Est OOS  : {oos_info['est_kwh']:.2f} kWh  (excl. {d_target}, base={int(cal_oos['baseload_w'])}W, scale={cal_oos['scale_factor']:.3f}, bins={cal_oos.get('shade_bins_populated', len(cal_oos.get('shade_profile') or {}))}/9)")
    else:
        t_tgt = int(target["reading_ts"])
        dt_tgt = datetime.fromtimestamp(t_tgt, TZ)
        is_eod = str(target.get("reading_kind") or "").lower() == "eod"
        pac = fval(target.get("p_ac_w"))
        ed = fval(target.get("e_day_kwh"))
        et = fval(target.get("e_total_kwh"))
        ppk = fval(target.get("p_max_w"))
        v1, i1 = fval(target.get("v_dc1_v")), fval(target.get("i_dc1_a"))
        v2, i2 = fval(target.get("v_dc2_v")), fval(target.get("i_dc2_a"))

        print(f"\n=== 2. TARGET CHECKPOINT (ID={target['id']} of {len(ck_rows)} total) ===")
        print(
            f"  Time={dt_tgt.strftime('%Y-%m-%d %H:%M:%S')} AEST  "
            f"Kind={'EOD' if is_eod else 'SNAP'}  Created={target.get('created_at') or '-'}"
        )
        print(
            f"  P_AC={fmt(pac, '.0f', 'W')}   "
            f"E-Day={fmt(ed, '.1f', ' kWh')}   "
            f"E-Tot={fmt(et, '.1f', ' kWh')}   "
            f"Ppk={fmt(ppk, '.0f', 'W')}"
        )

        # E-Tot continuity check against preceding saved row
        idx_tgt = next((i for i, r in enumerate(ck_rows) if int(r["id"]) == int(target["id"])), -1)
        if et is not None and ed is not None:
            base_et = et - ed
            prev_with_et = next(
                (ck_rows[j] for j in range(idx_tgt - 1, -1, -1) if ck_rows[j].get("e_total_kwh") is not None),
                None,
            )
            if prev_with_et is not None:
                pet = float(prev_with_et["e_total_kwh"])
                ped = fval(prev_with_et.get("e_day_kwh"))
                pd_iso = datetime.fromtimestamp(int(prev_with_et["reading_ts"]), TZ).date().isoformat()
                if pd_iso == d_target and ped is not None:
                    diff_e = (et - pet) - (ed - ped)
                    print(
                        f"  E-Tot check  : vs ID={prev_with_et['id']} dE-Tot={et-pet:+.1f} vs dE-Day={ed-ped:+.1f} "
                        f"(diff={diff_e:+.1f}, day_base={base_et:.1f})"
                    )
                else:
                    print(
                        f"  E-Tot check  : vs ID={prev_with_et['id']} ({pd_iso}) dE-Tot={et-pet:+.1f} "
                        f"(implied day_base={base_et:.1f})"
                    )
            else:
                print(f"  E-Tot check  : implied day_base={base_et:.1f} kWh")

        extras = [
            f"{lbl}={target[col]}{unit}"
            for col, lbl, unit in (
                ("v_grid_v", "V_grid", "V"),
                ("inverter_temp_c", "Temp", "C"),
                ("op_hours", "OpHrs", "h"),
                ("error_code", "Err", ""),
            )
            if target.get(col) not in (None, "")
        ]
        if extras:
            print("  Extras       : " + "  ".join(extras))

        if None not in (v1, i1, v2, i2):
            p1, p2 = v1 * i1, v2 * i2
            dc_tot = p1 + p2
            eff_s = f"{(pac / dc_tot * 100.0):.1f}%" if (pac is not None and dc_tot > 0) else "-"
            ir_s = f"{(i1 / i2):.2f}" if i2 > 0 else "-"
            su, ie, in_, iw = solar_planes(t_tgt, cfg)
            mod_s = f"{(iw / ie):.2f}" if ie > 1e-5 else "-"
            byp_note = ""
            hi_v, lo_v = max(v1, v2), min(v1, v2)
            if lo_v < 260.0 and hi_v >= 240.0 and (hi_v - lo_v) >= 22.0:
                side = "West DC1" if v1 < v2 else "East DC2"
                byp_est = (hi_v - lo_v) / (hi_v / ABB_PANELS_PER_STRING)
                byp_note = f"  [bypass flag: ~{byp_est:.1f}p on {side}]"
            print(
                f"  DC1 (W, 8p)  : {v1:.1f}V ({v1/ABB_PANELS_PER_STRING:.1f}V/p) / {i1:.2f}A = {p1:.0f}W  |  "
                f"DC2 (E, 8p): {v2:.1f}V ({v2/ABB_PANELS_PER_STRING:.1f}V/p) / {i2:.2f}A = {p2:.0f}W  "
                f"(V1-V2={v1-v2:+.0f}V){byp_note}"
            )
            print(f"  Total DC     : {dc_tot:.0f}W   AC/DC={eff_s}   I_dc1/I_dc2={ir_s} (clear-sky S2: {mod_s})")
        print(f"  Notes        : {(target.get('notes') or '').strip() or '(blank)'}")

        # --- Model comparison for target ---
        pts = by_day.get(d_target, [])
        inf = day_info.get(d_target)
        print(f"\n=== 3. STAGE 2 COMPARISON FOR ID={target['id']} ({d_target}) ===")
        if not pts or not inf:
            print("  No meter_archive data logged for this date.")
        else:
            if not is_eod and pac is not None:
                near = min(pts, key=lambda x: abs(x[0] - t_tgt))
                gap_s = near[0] - t_tgt
                if abs(gap_s) <= 150:
                    ts_n, g_n, gr_n, geo_n, shd_n, est_n, hflr_n, *_ = near
                    pct_s = f"{(est_n - pac) / pac * 100:+.1f}%" if pac > 0 else "-"
                    print(
                        f"  Live P_AC    : LCD={pac:.0f}W  vs  Est={est_n}W  "
                        f"delta={est_n - pac:+.0f}W ({pct_s})  "
                        f"[at {datetime.fromtimestamp(ts_n, TZ).strftime('%H:%M:%S')}, dSec={gap_s:+d}s]"
                    )
                    print(
                        f"  Point inputs : GW_ct2={g_n}W  Grid={gr_n:+d}W  geo={geo_n:.3f}  "
                        f"shade={shd_n:.3f}x  HardFloor={hflr_n}W  actual_house_load={g_n + pac - gr_n:.0f}W"
                    )
                    if gr_n > 0:
                        imp_w = gr_n - g_n + base_w
                        print(f"  Export check : export-implied ABB={imp_w}W (base={base_w}W, diff vs LCD={imp_w - pac:+.0f}W)")
                    if g_n > 0 and geo_n > 0 and cal["scale_factor"] > 0:
                        imp_sc = pac / (g_n * geo_n)
                        print(
                            f"  Ratios       : actual ABB/GW={pac/g_n:.3f}x  "
                            f"implied_scale={imp_sc:.3f}  implied_shade={imp_sc/cal['scale_factor']:.3f}x"
                        )
                    if oos_pts and cal_oos:
                        no = min(oos_pts, key=lambda x: abs(x[0] - t_tgt))
                        o_pct = f"{(no[5] - pac) / pac * 100:+.1f}%" if pac > 0 else "-"
                        print(
                            f"  Live P_AC OOS: Est={no[5]}W  delta={no[5] - pac:+.0f}W ({o_pct})  "
                            f"[excl. {d_target}: base={int(cal_oos['baseload_w'])}W, scale={cal_oos['scale_factor']:.3f}, shade={no[4]:.3f}x, bins={cal_oos.get('shade_bins_populated', len(cal_oos.get('shade_profile') or {}))}/9]"
                        )
                else:
                    print(
                        f"  Live P_AC    : no meter_archive row within ±150s "
                        f"(nearest {datetime.fromtimestamp(near[0], TZ).strftime('%H:%M:%S')}, gap {gap_s:+d}s)"
                    )

            if ed is not None:
                if is_eod:
                    gw_e, hf_e, est_e = inf["gw_kwh"], inf["hflr_kwh"], inf["est_kwh"]
                    span_lbl = "Full day EOD"
                    est_e_oos = oos_info["est_kwh"] if oos_info else None
                else:
                    tsl = [x[0] for x in pts]
                    hi = bisect_left(tsl, t_tgt + 1)
                    if hi > 0:
                        _, _, _, _, _, _, _, gw_e, hf_e, est_e = pts[hi - 1]
                    else:
                        gw_e = hf_e = est_e = 0.0
                    span_lbl = f"00:00..{dt_tgt.strftime('%H:%M')}"
                    est_e_oos = None
                    if oos_pts:
                        otsl = [x[0] for x in oos_pts]
                        ohi = bisect_left(otsl, t_tgt + 1)
                        est_e_oos = oos_pts[ohi - 1][9] if ohi > 0 else 0.0

                epct = f"{(est_e - ed) / ed * 100:+.1f}%" if ed > 0 else "-"
                print(
                    f"  E-Day ({span_lbl}): LCD={ed:.1f} kWh  vs  Est={est_e:.2f} kWh  "
                    f"delta={est_e - ed:+.2f} kWh ({epct})  [GW_ct2={gw_e:.2f}, HardFloor={hf_e:.2f}]"
                )
                if est_e_oos is not None and cal_oos:
                    opct = f"{(est_e_oos - ed) / ed * 100:+.1f}%" if ed > 0 else "-"
                    print(
                        f"  E-Day OOS    : Est={est_e_oos:.2f} kWh  delta={est_e_oos - ed:+.2f} kWh ({opct})  "
                        f"[excl. {d_target}, base={int(cal_oos['baseload_w'])}W, scale={cal_oos['scale_factor']:.3f}, bins={cal_oos.get('shade_bins_populated', len(cal_oos.get('shade_profile') or {}))}/9]"
                    )

            if is_eod:
                f_hm = datetime.fromtimestamp(inf["first_ts"], TZ).strftime("%H:%M")
                l_hm = datetime.fromtimestamp(inf["last_ts"], TZ).strftime("%H:%M")
                gw_ref = f"  solar_archive_max={gw_eday_max:.1f}" if gw_eday_max is not None else ""
                print(
                    f"  Day coverage : {f_hm}..{l_hm}  rows={inf['samples']}  "
                    f"covered={inf['covered_s']/3600:.2f}h  gaps>5m={inf['gaps_gt_5m']}  "
                    f"peaks: GW={inf['pk_gw_w']}W ABB_est={inf['pk_est_w']}W{gw_ref}"
                )

            # Intraday span deltas when >=2 checkpoints exist on d_target
            day_cks = [
                r for r in ck_rows
                if datetime.fromtimestamp(int(r["reading_ts"]), TZ).date().isoformat() == d_target
                and r.get("e_day_kwh") is not None
            ]
            if len(day_cks) >= 2:
                tsl = [x[0] for x in pts]
                print(f"\n  {d_target} intraday span deltas (Est - LCD):")
                print(f"    {'Span':<16} {'dLCD':>6} {'dEst':>6} {'Delta':>7} {'Err%':>6}")
                prev_lbl, prev_l, prev_e = "00:00", 0.0, 0.0
                for r in day_cks:
                    rts = int(r["reading_ts"])
                    r_eod = str(r.get("reading_kind") or "").lower() == "eod"
                    lbl = "EOD" if r_eod else datetime.fromtimestamp(rts, TZ).strftime("%H:%M")
                    if r_eod:
                        ce = inf["est_kwh"]
                    else:
                        hi = bisect_left(tsl, rts + 1)
                        if hi == 0:
                            continue
                        ce = pts[hi - 1][9]
                    cl = float(r["e_day_kwh"])
                    dl, de = cl - prev_l, ce - prev_e
                    ep = f"{(de - dl) / dl * 100:+5.1f}%" if dl > 0.05 else "     -"
                    print(f"    {prev_lbl + ' -> ' + lbl:<16} {dl:>6.2f} {de:>6.2f} {de - dl:>+7.2f} {ep}")
                    prev_lbl, prev_l, prev_e = lbl, cl, ce

        # Stability window & GoodWe snapshot detail for SNAP rows
        if not is_eod and not args.compact and pts:
            near = min(pts, key=lambda x: abs(x[0] - t_tgt))
            win = [x for x in pts if abs(x[0] - t_tgt) <= 150]
            if win:
                print(f"\n  meter_archive stability ({dt_tgt.strftime('%H:%M')} ± 2.5 min):")
                print(f"    {'Time':<8} {'dSec':>5} {'GW_ct2':>6} {'Grid':>6} {'ImpABB':>6} {'Geo':>5} {'Shd':>5} {'Est_W':>5}")
                for ts_i, g, gr, geo_r, shd_m, est_w, *_ in win:
                    imp_s = f"{gr - g + base_w:>6d}" if gr > 0 else "     -"
                    tag = " <--" if ts_i == near[0] else ""
                    print(
                        f"    {datetime.fromtimestamp(ts_i, TZ).strftime('%H:%M:%S'):<8} {ts_i - t_tgt:>+5d} "
                        f"{g:>6d} {gr:>+6d} {imp_s} {geo_r:>5.2f} {shd_m:>5.2f} {est_w:>5d}{tag}"
                    )

            if solar_rows:
                print(f"\n  GoodWe solar_archive ({dt_tgt.strftime('%H:%M')} ± 10 min):")
                print(f"    {'Time':<5} {'V1/I1':<10} {'PV1':>4} | {'V2/I2':<10} {'PV2':>4} | {'AC_W':>4} {'Eday':>5} {'Wm2':>4}")
                for sr in solar_rows:
                    sts = int(sr["dateTime"])
                    wm2 = nearest_wx(wx_rows, sts)
                    mark = " *" if abs(sts - t_tgt) <= 180 else ""
                    v1_s = f"{float(sr.get('vpv1_v') or 0):>5.1f}/{float(sr.get('ipv1_a') or 0):<4.1f}"
                    v2_s = f"{float(sr.get('vpv2_v') or 0):>5.1f}/{float(sr.get('ipv2_a') or 0):<4.1f}"
                    print(
                        f"    {datetime.fromtimestamp(sts, TZ).strftime('%H:%M'):<5} "
                        f"{v1_s} {int(sr.get('ppv1_w') or 0):>4d} | "
                        f"{v2_s} {int(sr.get('ppv2_w') or 0):>4d} | "
                        f"{int(sr.get('ac_w') or 0):>4d} {fmt(fval(sr.get('e_day_kwh')), '.1f'):>5} "
                        f"{fmt(wm2, '.0f'):>4}{mark}"
                    )

    # --- Full checkpoint history & split accuracy summary ---
    if ck_rows:
        pac_pairs: list[tuple[float, float]] = []
        snp_pairs: list[tuple[float, float]] = []
        eod_pairs: list[tuple[float, float]] = []
        rendered: list[str] = []

        for r in ck_rows:
            rts = int(r["reading_ts"])
            dr = datetime.fromtimestamp(rts, TZ)
            d_r = dr.date().isoformat()
            if since_iso and d_r < since_iso:
                continue
            r_eod = str(r.get("reading_kind") or "").lower() == "eod"
            lw = fval(r.get("p_ac_w"))
            le = fval(r.get("e_day_kwh"))
            pts = by_day.get(d_r, [])
            inf = day_info.get(d_r)
            ew = sh = ee = None
            if r_eod and inf is not None:
                ee = inf["est_kwh"]
            elif pts:
                tsl = [x[0] for x in pts]
                hi = bisect_left(tsl, rts + 1)
                if hi > 0:
                    ee = pts[hi - 1][9]
                nm = min(pts, key=lambda x: abs(x[0] - rts))
                if abs(nm[0] - rts) <= 150:
                    ew, sh = nm[5], nm[4]

            if lw is not None and ew is not None:
                pac_pairs.append((lw, float(ew)))
            if le is not None and ee is not None:
                (eod_pairs if r_eod else snp_pairs).append((le, ee))

            mark = " *" if (target is not None and int(r["id"]) == int(target["id"])) else ""
            dw_s = f"{ew - lw:>+5.0f}" if (lw is not None and ew is not None) else "    -"
            de_s = f"{ee - le:>+6.2f}" if (le is not None and ee is not None) else "     -"
            rendered.append(
                f"  {int(r['id']):>2} {dr.strftime('%Y-%m-%d %H:%M'):<16} {'EOD' if r_eod else 'SNAP':<4} | "
                f"{fmt(lw, '.0f'):>5} {fmt(ew, 'd'):>5} {dw_s} {fmt(sh, '.2f', 'x'):>5} | "
                f"{fmt(le, '.1f'):>5} {fmt(ee, '.2f'):>5} {de_s}{mark}"
            )

        since_hdr = f", since {since_iso}" if since_iso else ""
        show_rows = rendered[-args.limit:] if (args.limit > 0 and len(rendered) > args.limit) else rendered
        trim_note = f" (showing last {len(show_rows)} of {len(rendered)})" if len(show_rows) < len(rendered) else ""
        print(f"\n=== 4. CHECKPOINT HISTORY (Est - LCD{since_hdr}){trim_note} ===")
        if not show_rows:
            print(f"  No checkpoints on or after {since_iso} ({len(ck_rows)} total in DB).")
        else:
            print(f"  {'ID':>2} {'Date/Time':<16} {'Kind':<4} | {'LCD_W':>5} {'Est_W':>5} {'dW':>5} {'Shd':>5} | {'LCD_E':>5} {'Est_E':>5} {'dE':>6}")
            for line in show_rows:
                print(line)

        bits = []
        if pac_pairs:
            wb = sum(e - l for l, e in pac_pairs) / len(pac_pairs)
            wm = sum(abs(e - l) for l, e in pac_pairs) / len(pac_pairs)
            wx = max(abs(e - l) for l, e in pac_pairs)
            bits.append(f"P_AC(n={len(pac_pairs)}): Bias={wb:+.0f}W MAE={wm:.0f}W Max={wx:.0f}W")
        if snp_pairs:
            sb = sum(e - l for l, e in snp_pairs)
            sm = sum(abs(e - l) for l, e in snp_pairs) / len(snp_pairs)
            bits.append(f"SNAP(n={len(snp_pairs)}): Tot={sb:+.2f} MAE={sm:.2f} kWh")
        if eod_pairs:
            esum = sum(l for l, _ in eod_pairs)
            eb = sum(e - l for l, e in eod_pairs)
            em_ = sum(abs(e - l) for l, e in eod_pairs) / len(eod_pairs)
            ex = max(abs(e - l) for l, e in eod_pairs)
            epct = f" ({eb / esum * 100:+.1f}%)" if esum > 0 else ""
            bits.append(f"EOD(n={len(eod_pairs)}): Tot={eb:+.2f}{epct} MAE={em_:.2f} Max={ex:.2f} kWh")
        if bits:
            sum_lbl = f"since {since_iso}" if since_iso else "all checkpoints"
            print(f"\n  Summary ({sum_lbl}): " + " | ".join(bits))

    # Quick live footer for today if target was an older snapshot/date
    t_inf = day_info.get(today_iso)
    if t_inf and (target is None or d_target != today_iso or (t_inf["last_ts"] - int(target["reading_ts"])) > 900):
        l_hm = datetime.fromtimestamp(t_inf["last_ts"], TZ).strftime("%H:%M")
        print(
            f"  Today so far ({today_iso} to {l_hm}): "
            f"GW_ct2={t_inf['gw_kwh']:.2f} kWh | ABB_est={t_inf['est_kwh']:.2f} kWh | "
            f"Total={t_inf['gw_kwh'] + t_inf['est_kwh']:.2f} kWh"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
