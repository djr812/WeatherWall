"""Read-only whole-home battery sizing, ROI & 'Worth It Yet?' replay engine.

Replays 1-minute HK1000 telemetry from ``meter_archive`` against AGL Solar Savers
daily tiered feed-in tariffs (or caller-supplied tariff overrides) without
depending on the ABB Stage 2 estimator.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any

TZ_AEST = datetime.timezone(datetime.timedelta(hours=10))

SERIES_CACHE_PATH = Path("/tmp/weatherwall_battery_series_cache.json")
DEFAULT_SIM_CACHE_PATH = Path("/tmp/weatherwall_battery_sim_cache.json")
DEFAULT_SIM_CACHE_TTL = 1800

DEFAULT_SWEEP_SIZES: tuple[float, ...] = (5.0, 10.0, 13.5, 15.0, 20.0, 25.0, 30.0)

DEFAULT_TARIFF: dict[str, float] = {
    "usage_c": 36.64,
    "supply_c": 149.77,
    "fit_t1_c": 8.0,
    "fit_t1_kwh": 8.0,
    "fit_t2_c": 2.0,
}

# Published late-2026 Australian LFP residential warranty throughput reference caps
WARRANTY_REFERENCES: tuple[dict[str, Any], ...] = (
    {"model": "Sungrow SBR096", "usable_kwh": 9.6, "years": 10, "cap_mwh": 26.88, "retained_pct": 70},
    {"model": "GoodWe Lynx F G2 9.6", "usable_kwh": 9.6, "years": 10, "cap_mwh": 35.04, "retained_pct": 70},
    {"model": "SigenStor 2x BAT 5.0", "usable_kwh": 10.4, "years": 10, "cap_mwh": 39.52, "retained_pct": 70},
    {"model": "Tesla Powerwall 3", "usable_kwh": 13.5, "years": 10, "cap_mwh": None, "retained_pct": 70},
    {"model": "SigenStor 2x BAT 8.0", "usable_kwh": 15.6, "years": 10, "cap_mwh": 59.28, "retained_pct": 70},
)

DEC26_STC_FACTOR = 6.8
JAN27_STC_FACTOR = 5.7
DEFAULT_STC_PRICE_AUD = 37.0

SEASON_BY_MONTH: dict[int, str] = {
    12: "summer", 1: "summer", 2: "summer",
    3: "autumn", 4: "autumn", 5: "autumn",
    6: "winter", 7: "winter", 8: "winter",
    9: "spring", 10: "spring", 11: "spring",
}


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))


def _getv(row: Any, idx: int, key: str) -> Any:
    return row[key] if isinstance(row, dict) else row[idx]


def _atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON via temp file + os.replace so concurrent Uvicorn workers never see partial files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, separators=(",", ":"))
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json_if_valid(path: Path) -> Any | None:
    try:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def estimate_federal_stc(
    usable_kwh: float,
    stc_factor: float = JAN27_STC_FACTOR,
    stc_price_aud: float = DEFAULT_STC_PRICE_AUD,
) -> dict[str, Any]:
    """Cheaper Home Batteries Program tapered STC calculation (whole STCs floored)."""
    c = max(0.0, float(usable_kwh))
    b1 = min(c, 14.0)
    b2 = min(max(0.0, c - 14.0), 14.0)
    b3 = min(max(0.0, c - 28.0), 22.0)
    weighted_kwh = b1 * 1.0 + b2 * 0.60 + b3 * 0.15
    stcs = math.floor(weighted_kwh * float(stc_factor))
    return {
        "stcs": stcs,
        "stc_factor": round(float(stc_factor), 2),
        "stc_price_aud": round(float(stc_price_aud), 2),
        "rebate_aud": round(stcs * float(stc_price_aud), 2),
    }


def load_agl_tariff(overrides: dict[str, float | None] | None = None) -> tuple[dict[str, float], str]:
    """Load AGL Solar Savers rates from energy_metrics._agl_config(), applying optional overrides."""
    key_map = {
        "usage_c": "usage_rate_c",
        "supply_c": "supply_charge_c",
        "fit_t1_c": "fit_tier1_rate_c",
        "fit_t1_kwh": "fit_tier1_kwh_day",
        "fit_t2_c": "fit_tier2_rate_c",
    }
    base = dict(DEFAULT_TARIFF)
    source = "default_fallback"
    try:
        import energy_metrics as em  # lazy import so unit tests run without full app boot

        cfg = em._agl_config()
        missing = []
        for field, cfg_key in key_map.items():
            if cfg.get(cfg_key) is not None:
                base[field] = float(cfg[cfg_key])
            else:
                missing.append(field)
        source = "env_default" if not missing else f"env_partial({','.join(missing)})"
    except Exception:
        pass

    if overrides:
        changed = False
        bounds = {
            "usage_c": (0.0, 300.0),
            "supply_c": (0.0, 1000.0),
            "fit_t1_c": (0.0, 150.0),
            "fit_t1_kwh": (0.0, 100.0),
            "fit_t2_c": (0.0, 150.0),
        }
        for field, (lo, hi) in bounds.items():
            v = overrides.get(field)
            if v is not None:
                base[field] = _clamp(v, lo, hi)
                changed = True
        if changed:
            source = "custom_override"

    return base, source


def score_day_bill(imp_kwh: float, exp_kwh: float, tariff: dict[str, float]) -> dict[str, float]:
    """Score one complete AEST calendar day under flat usage + daily tiered feed-in tariff.

    Isolated so future TOU / free-window retail plans can plug in beside it.
    """
    imp = max(0.0, float(imp_kwh))
    exp = max(0.0, float(exp_kwh))
    cap = max(0.0, float(tariff["fit_t1_kwh"]))
    t1_kwh = min(exp, cap)
    t2_kwh = max(0.0, exp - cap)
    supply_aud = float(tariff["supply_c"]) / 100.0
    import_aud = imp * (float(tariff["usage_c"]) / 100.0)
    fit_t1_aud = t1_kwh * (float(tariff["fit_t1_c"]) / 100.0)
    fit_t2_aud = t2_kwh * (float(tariff["fit_t2_c"]) / 100.0)
    fit_total_aud = fit_t1_aud + fit_t2_aud
    return {
        "bill_aud": supply_aud + import_aud - fit_total_aud,
        "supply_aud": supply_aud,
        "import_aud": import_aud,
        "fit_t1_kwh": t1_kwh,
        "fit_t2_kwh": t2_kwh,
        "fit_t1_aud": fit_t1_aud,
        "fit_t2_aud": fit_t2_aud,
        "fit_total_aud": fit_total_aud,
    }


def group_rows_into_days(
    raw_rows: list[tuple[int, float, float, float | None, float | None]],
    min_coverage: float = 0.95,
    exclude_today: bool = True,
    today_iso: str | None = None,
) -> dict[str, Any]:
    """Group sorted 1-min rows ``(ts, gen_w, grid_export_w, e_imp, e_exp)`` into AEST calendar days."""
    if today_iso is None:
        today_iso = datetime.datetime.now(TZ_AEST).strftime("%Y-%m-%d")

    by_day: dict[str, dict[str, Any]] = {}
    first_of_day: dict[int, tuple[int, float | None, float | None]] = {}
    gaps_clamped = 0

    n_raw = len(raw_rows)
    for i, row in enumerate(raw_rows):
        ts = int(row[0])
        gen_w = max(0.0, float(row[1] or 0.0))
        grid_w = float(row[2] or 0.0)
        e_imp = float(row[3]) if len(row) > 3 and row[3] is not None else None
        e_exp = float(row[4]) if len(row) > 4 and row[4] is not None else None

        if i + 1 < n_raw:
            dt_s = int(raw_rows[i + 1][0]) - ts
            if dt_s <= 0 or dt_s > 300:
                if dt_s > 300:
                    gaps_clamped += 1
                dt_s = 60
        else:
            dt_s = 60
        dt_h = dt_s / 3600.0

        dt_obj = datetime.datetime.fromtimestamp(ts, TZ_AEST)
        d_iso = dt_obj.strftime("%Y-%m-%d")
        d_ord = dt_obj.date().toordinal()
        if d_iso not in by_day:
            day_start_ts = int(dt_obj.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
            by_day[d_iso] = {
                "date": d_iso,
                "month": d_iso[:7],
                "season": SEASON_BY_MONTH[dt_obj.month],
                "ord": d_ord,
                "start_ts": day_start_ts,
                "end_ts": day_start_ts + 86400,
                "pts": [],  # (ts, gen_w, grid_w, dt_h)
                "cnt": [],  # (ts, e_imp, e_exp)
            }
            first_of_day[d_ord] = (ts, e_imp, e_exp)
        by_day[d_iso]["pts"].append((ts, gen_w, grid_w, dt_h))
        if e_imp is not None or e_exp is not None:
            by_day[d_iso]["cnt"].append((ts, e_imp, e_exp))

    min_rows = int(math.ceil(1440 * _clamp(min_coverage, 0.10, 1.0)))
    complete: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for d_iso in sorted(by_day):
        d = by_day[d_iso]
        if exclude_today and d_iso == today_iso:
            excluded.append({"date": d_iso, "rows": len(d["pts"]), "reason": "today"})
            continue
        if len(d["pts"]) < min_rows:
            excluded.append({"date": d_iso, "rows": len(d["pts"]), "reason": "partial"})
            continue
        complete.append(d)

    # HK1000 cumulative counter parity across complete days
    p_imp_int = p_imp_cnt = p_exp_int = p_exp_cnt = 0.0
    p_imp_days = p_exp_days = 0
    for d in complete:
        if not d["cnt"]:
            continue
        s_ts, e_ts = d["start_ts"], d["end_ts"]
        nxt = first_of_day.get(d["ord"] + 1)
        imp_start = next((v for t, v, _ in d["cnt"] if v is not None and t - s_ts <= 300), None)
        exp_start = next((v for t, _, v in d["cnt"] if v is not None and t - s_ts <= 300), None)
        imp_end = (
            nxt[1]
            if (nxt and nxt[1] is not None and nxt[0] - e_ts <= 300)
            else next((v for t, v, _ in reversed(d["cnt"]) if v is not None and e_ts - t <= 300), None)
        )
        exp_end = (
            nxt[2]
            if (nxt and nxt[2] is not None and nxt[0] - e_ts <= 300)
            else next((v for t, _, v in reversed(d["cnt"]) if v is not None and e_ts - t <= 300), None)
        )
        if imp_start is not None and imp_end is not None and imp_end >= imp_start:
            p_imp_cnt += imp_end - imp_start
            p_imp_int += sum(-gr * h for _, _, gr, h in d["pts"] if gr < 0.0) / 1000.0
            p_imp_days += 1
        if exp_start is not None and exp_end is not None and exp_end >= exp_start:
            p_exp_cnt += exp_end - exp_start
            p_exp_int += sum(gr * h for _, _, gr, h in d["pts"] if gr > 0.0) / 1000.0
            p_exp_days += 1

    parity = {
        "import_days": p_imp_days,
        "export_days": p_exp_days,
        "import_int_kwh": round(p_imp_int, 2),
        "import_cnt_kwh": round(p_imp_cnt, 2),
        "import_pct": round((p_imp_int / p_imp_cnt - 1.0) * 100.0, 2) if p_imp_cnt > 0 else None,
        "export_int_kwh": round(p_exp_int, 2),
        "export_cnt_kwh": round(p_exp_cnt, 2),
        "export_pct": round((p_exp_int / p_exp_cnt - 1.0) * 100.0, 2) if p_exp_cnt > 0 else None,
    }
    return {
        "complete": complete,
        "excluded": excluded,
        "gaps_clamped": gaps_clamped,
        "parity": parity,
    }


def step_day(
    pts: list[tuple[int, float, float, float]],
    e_soc: float,
    e_min: float,
    e_max: float,
    eta_c: float,
    eta_d: float,
    p_chg_max_w: float,
    p_dis_max_w: float,
    idle_w: float = 0.0,
    coupling: str = "whole_home",
    record_trace: bool = False,
) -> dict[str, Any]:
    """Run the 1-minute battery state machine across a single day's samples."""
    imp_kwh = exp_kwh = chg_kwh = dis_kwh = 0.0
    clip_chg_kwh = clip_dis_kwh = idle_loss_kwh = 0.0
    min_soc = max_soc = e_soc
    whole = coupling == "whole_home"
    trace_pts: list[tuple[int, float, float, float, float]] | None = [] if record_trace else None

    for ts, gen_w, grid_w, dt_h in pts:
        if idle_w > 0.0 and e_soc > e_min:
            drain = min(e_soc - e_min, (idle_w * dt_h) / 1000.0)
            e_soc -= drain
            idle_loss_kwh += drain

        batt_w = 0.0
        post_grid_w = grid_w

        if grid_w > 0.0 and e_max > e_min:
            p_avail = grid_w if whole else min(grid_w, gen_w)
            headroom_w = ((e_max - e_soc) * 1000.0) / (eta_c * dt_h) if dt_h > 0.0 else 0.0
            p_chg = min(p_avail, p_chg_max_w, max(0.0, headroom_w))
            if p_avail > p_chg_max_w and headroom_w > p_chg_max_w:
                clip_chg_kwh += (min(p_avail, headroom_w) - p_chg_max_w) * dt_h / 1000.0
            e_soc = min(e_max, e_soc + (p_chg * eta_c * dt_h) / 1000.0)
            post_grid_w = grid_w - p_chg
            batt_w = p_chg
            exp_kwh += (post_grid_w * dt_h) / 1000.0
            chg_kwh += (p_chg * dt_h) / 1000.0
        elif grid_w > 0.0:
            exp_kwh += (grid_w * dt_h) / 1000.0
        elif grid_w < 0.0 and e_max > e_min:
            p_def = -grid_w
            avail_w = ((e_soc - e_min) * eta_d * 1000.0) / dt_h if dt_h > 0.0 else 0.0
            p_dis = min(p_def, p_dis_max_w, max(0.0, avail_w))
            if p_def > p_dis_max_w and avail_w > p_dis_max_w:
                clip_dis_kwh += (min(p_def, avail_w) - p_dis_max_w) * dt_h / 1000.0
            e_soc = max(e_min, e_soc - (p_dis * dt_h) / (eta_d * 1000.0))
            rem_def = p_def - p_dis
            post_grid_w = -rem_def
            batt_w = -p_dis
            imp_kwh += (rem_def * dt_h) / 1000.0
            dis_kwh += (p_dis * dt_h) / 1000.0
        elif grid_w < 0.0:
            imp_kwh += (-grid_w * dt_h) / 1000.0

        if e_soc < min_soc:
            min_soc = e_soc
        if e_soc > max_soc:
            max_soc = e_soc

        if trace_pts is not None:
            soc_pct = (e_soc / e_max * 100.0) if e_max > 0.0 else 0.0
            trace_pts.append((ts, grid_w, batt_w, post_grid_w, soc_pct))

    return {
        "e_soc": e_soc,
        "imp": imp_kwh,
        "exp": exp_kwh,
        "chg": chg_kwh,
        "dis": dis_kwh,
        "clip_chg": clip_chg_kwh,
        "clip_dis": clip_dis_kwh,
        "idle_loss": idle_loss_kwh,
        "min_soc": min_soc,
        "max_soc": max_soc,
        "trace_pts": trace_pts,
    }


def downsample_trace_5m(
    date_iso: str,
    day_start_ts: int,
    trace_pts: list[tuple[int, float, float, float, float]],
) -> dict[str, Any]:
    """Aggregate 1-minute trace samples into 288 Chart.js-ready 5-minute buckets."""
    buckets: list[list[tuple[float, float, float, float]]] = [[] for _ in range(288)]
    for ts, raw_w, batt_w, post_w, soc_pct in trace_pts:
        slot = (ts - day_start_ts) // 300
        if 0 <= slot < 288:
            buckets[slot].append((raw_w, batt_w, post_w, soc_pct))

    labels: list[str] = []
    raw_out: list[float | None] = []
    batt_out: list[float | None] = []
    post_out: list[float | None] = []
    soc_out: list[float | None] = []

    for slot in range(288):
        hh, mm = divmod(slot * 5, 60)
        labels.append(f"{hh:02d}:{mm:02d}")
        items = buckets[slot]
        if not items:
            raw_out.append(None)
            batt_out.append(None)
            post_out.append(None)
            soc_out.append(None)
        else:
            k = len(items)
            raw_out.append(round(sum(x[0] for x in items) / k, 1))
            batt_out.append(round(sum(x[1] for x in items) / k, 1))
            post_out.append(round(sum(x[2] for x in items) / k, 1))
            soc_out.append(round(sum(x[3] for x in items) / k, 1))

    return {
        "date": date_iso,
        "labels": labels,
        "raw_grid_w": raw_out,
        "batt_w": batt_out,
        "post_grid_w": post_out,
        "soc_pct": soc_out,
    }


def replay_capacity(
    days: list[dict[str, Any]],
    capacity_kwh: float,
    tariff: dict[str, float],
    reserve_pct: float = 10.0,
    max_charge_kw: float = 5.0,
    max_discharge_kw: float = 5.0,
    rte_pct: float = 90.0,
    idle_w: float = 0.0,
    coupling: str = "whole_home",
    seasonal_factor: float = 1.0,
    base_days: list[dict[str, Any]] | None = None,
    trace_date: str | None = None,
) -> dict[str, Any]:
    """Replay all complete days at a given usable capacity with contiguous-block Day-1 spin-up."""
    cap = max(0.0, float(capacity_kwh))
    e_min = cap * (float(reserve_pct) / 100.0)
    e_max = cap
    usable = max(0.0, e_max - e_min)
    eta = math.sqrt(_clamp(rte_pct, 50.0, 100.0) / 100.0)
    p_chg_w = float(max_charge_kw) * 1000.0
    p_dis_w = float(max_discharge_kw) * 1000.0
    tol = max(0.01, 0.005 * usable)

    tot_imp = tot_exp = tot_chg = tot_dis = 0.0
    tot_t1_kwh = tot_t2_kwh = tot_t1_aud = tot_t2_aud = tot_bill = 0.0
    tot_clip_chg = tot_clip_dis = tot_idle = 0.0
    full_days = empty_days = 0
    dsoc_total = 0.0
    per_day: list[dict[str, Any]] = []
    monthly_acc: dict[str, dict[str, float]] = {}
    captured_trace: dict[str, Any] | None = None

    e_soc = e_min
    prev_ord: int | None = None
    block_start_soc: float | None = None

    for idx, d in enumerate(days):
        want_trace = trace_date is not None and d["date"] == trace_date
        if cap > 0.0:
            if prev_ord is None or d["ord"] != prev_ord + 1:
                if block_start_soc is not None:
                    dsoc_total += e_soc - block_start_soc
                seed = step_day(
                    d["pts"], e_min, e_min, e_max, eta, eta, p_chg_w, p_dis_w, idle_w, coupling, False
                )
                e_soc = seed["e_soc"]
                block_start_soc = e_soc
            st = step_day(
                d["pts"], e_soc, e_min, e_max, eta, eta, p_chg_w, p_dis_w, idle_w, coupling, want_trace
            )
            e_soc = st["e_soc"]
            prev_ord = d["ord"]
        else:
            imp = sum(-gr * h for _, _, gr, h in d["pts"] if gr < 0.0) / 1000.0
            exp = sum(gr * h for _, _, gr, h in d["pts"] if gr > 0.0) / 1000.0
            st = {
                "e_soc": 0.0, "imp": imp, "exp": exp, "chg": 0.0, "dis": 0.0,
                "clip_chg": 0.0, "clip_dis": 0.0, "idle_loss": 0.0,
                "min_soc": 0.0, "max_soc": 0.0, "trace_pts": None,
            }

        if want_trace and st["trace_pts"] is not None:
            captured_trace = downsample_trace_5m(d["date"], d["start_ts"], st["trace_pts"])

        sc = score_day_bill(st["imp"], st["exp"], tariff)
        tot_imp += st["imp"]
        tot_exp += st["exp"]
        tot_chg += st["chg"]
        tot_dis += st["dis"]
        tot_t1_kwh += sc["fit_t1_kwh"]
        tot_t2_kwh += sc["fit_t2_kwh"]
        tot_t1_aud += sc["fit_t1_aud"]
        tot_t2_aud += sc["fit_t2_aud"]
        tot_bill += sc["bill_aud"]
        tot_clip_chg += st["clip_chg"]
        tot_clip_dis += st["clip_dis"]
        tot_idle += st["idle_loss"]

        if cap > 0.0:
            if st["max_soc"] >= e_max - tol:
                full_days += 1
            if st["min_soc"] <= e_min + tol:
                empty_days += 1

        day_rec: dict[str, Any] = {
            "date": d["date"],
            "rows": len(d["pts"]),
            "imp_after": round(st["imp"], 3),
            "exp_after": round(st["exp"], 3),
            "t1_kwh": round(sc["fit_t1_kwh"], 3),
            "bill_aud": round(sc["bill_aud"], 4),
            "clip_chg_kwh": round(st["clip_chg"], 3),
            "clip_dis_kwh": round(st["clip_dis"], 3),
            "min_soc_pct": round((st["min_soc"] / cap * 100.0), 1) if cap > 0.0 else 0.0,
            "max_soc_pct": round((st["max_soc"] / cap * 100.0), 1) if cap > 0.0 else 0.0,
            "end_soc_pct": round((st["e_soc"] / cap * 100.0), 1) if cap > 0.0 else 0.0,
        }
        if base_days is not None:
            bd = base_days[idx]
            day_rec["imp_before"] = round(bd["imp_after"], 3)
            day_rec["exp_before"] = round(bd["exp_after"], 3)
            day_rec["imp_saved_kwh"] = round(bd["imp_after"] - st["imp"], 3)
            day_rec["t1_lost_kwh"] = round(bd["t1_kwh"] - sc["fit_t1_kwh"], 3)
            day_rec["saved_aud"] = round(bd["bill_aud"] - sc["bill_aud"], 4)

            mk = d["month"]
            ma = monthly_acc.setdefault(mk, {"days": 0.0, "imp0": 0.0, "imp_sav": 0.0, "exp0": 0.0, "sav_aud": 0.0, "bill0": 0.0})
            ma["days"] += 1.0
            ma["imp0"] += bd["imp_after"]
            ma["imp_sav"] += bd["imp_after"] - st["imp"]
            ma["exp0"] += bd["exp_after"]
            ma["sav_aud"] += bd["bill_aud"] - sc["bill_aud"]
            ma["bill0"] += bd["bill_aud"]
        per_day.append(day_rec)

    if cap > 0.0 and block_start_soc is not None:
        dsoc_total += e_soc - block_start_soc

    n_days = len(days)
    scale_yr = (365.0 / n_days) * float(seasonal_factor) if n_days else 0.0
    monthly = [
        {
            "month": mk,
            "days": int(ma["days"]),
            "imp_before_d": round(ma["imp0"] / ma["days"], 2),
            "imp_saved_d": round(ma["imp_sav"] / ma["days"], 2),
            "exp_before_d": round(ma["exp0"] / ma["days"], 2),
            "baseline_bill_d": round(ma["bill0"] / ma["days"], 2),
            "saved_per_day_aud": round(ma["sav_aud"] / ma["days"], 2),
        }
        for mk, ma in sorted(monthly_acc.items())
    ]

    return {
        "capacity_kwh": cap,
        "usable_window_kwh": round(usable, 2),
        "imp_kwh": tot_imp,
        "exp_kwh": tot_exp,
        "chg_kwh": tot_chg,
        "dis_kwh": tot_dis,
        "t1_kwh": tot_t1_kwh,
        "t2_kwh": tot_t2_kwh,
        "t1_aud": tot_t1_aud,
        "t2_aud": tot_t2_aud,
        "bill_aud": tot_bill,
        "clip_chg_kwh": tot_clip_chg,
        "clip_dis_kwh": tot_clip_dis,
        "idle_loss_kwh": tot_idle,
        "pct_days_full": round((full_days / n_days * 100.0), 1) if n_days else 0.0,
        "pct_nights_empty": round((empty_days / n_days * 100.0), 1) if n_days else 0.0,
        "cycles_per_day": round((tot_dis / cap / n_days), 3) if (cap > 0.0 and n_days) else 0.0,
        "cycles_per_year": round((tot_dis / cap * scale_yr), 1) if cap > 0.0 else 0.0,
        "end_soc_delta_kwh": round(dsoc_total, 2),
        "per_day": per_day,
        "monthly": monthly,
        "trace": captured_trace,
    }


def _interp_curve(x: float, pts: list[tuple[float, float]]) -> float:
    """Piecewise linear interpolation over sorted ``(capacity_kwh, annual_savings_aud)`` anchors."""
    if x <= 0.0 or not pts:
        return 0.0
    if x >= pts[-1][0]:
        return pts[-1][1]
    prev_c, prev_s = 0.0, 0.0
    for c, s in pts:
        if x <= c:
            if c <= prev_c:
                return s
            frac = (x - prev_c) / (c - prev_c)
            return prev_s + frac * (s - prev_s)
        prev_c, prev_s = c, s
    return pts[-1][1]


def max_target_buy_price(
    annual_savings_aud: float,
    target_years: float,
    degradation_pct: float = 2.0,
    tariff_esc_pct: float = 0.0,
    discount_rate_pct: float = 0.0,
) -> float:
    """Maximum net installed AUD that breaks even within ``target_years`` (exact annual compounding)."""
    if annual_savings_aud <= 0.0 or target_years <= 0.0:
        return 0.0
    deg = 1.0 - float(degradation_pct) / 100.0
    esc = 1.0 + float(tariff_esc_pct) / 100.0
    disc = 1.0 + float(discount_rate_pct) / 100.0
    whole = int(math.floor(target_years))
    frac = target_years - whole
    total = 0.0
    for y in range(1, whole + 1):
        cf = annual_savings_aud * ((deg * esc) ** (y - 1))
        total += cf / (disc ** y) if discount_rate_pct > 0.0 else cf
    if frac > 1e-9:
        y = whole + 1
        cf = annual_savings_aud * ((deg * esc) ** (y - 1)) * frac
        total += cf / (disc ** y) if discount_rate_pct > 0.0 else cf
    return total


def _estimate_irr(net_cost: float, annual_cashflows: list[float]) -> float | None:
    """Return annualized IRR percentage via bisection on [-50%, +100%], or None if undefined."""
    if net_cost <= 0.0 or not annual_cashflows or sum(annual_cashflows) <= 0.0:
        return None

    def npv(rate: float) -> float:
        acc = -net_cost
        base = 1.0 + rate
        for y, cf in enumerate(annual_cashflows, start=1):
            acc += cf / (base ** y)
        return acc

    lo, hi = -0.50, 1.00
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo < 0.0:
        return None
    if f_hi > 0.0:
        return 100.0
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if npv(mid) > 0.0:
            lo = mid
        else:
            hi = mid
    return round(0.5 * (lo + hi) * 100.0, 2)


def _breakeven_year(net_cost: float, annual_cashflows: list[float]) -> float | None:
    if net_cost <= 0.0:
        return 0.0
    cum = -net_cost
    for y, cf in enumerate(annual_cashflows, start=1):
        prev = cum
        cum += cf
        if cum >= 0.0 and cf > 0.0:
            return round((y - 1) + (-prev / cf), 2)
    return None


def build_cashflow_horizon(
    net_cost_aud: float,
    capacity_kwh: float,
    yr1_savings_aud: float,
    sweep_curve: list[tuple[float, float]],
    degradation_pct: float = 2.0,
    tariff_esc_pct: float = 0.0,
    offset_rate_pct: float = 5.5,
    horizon_years: int = 15,
) -> dict[str, Any]:
    """Build cumulative cash-flow series plus break-even years & 10-yr/15-yr IRR."""
    deg = 1.0 - float(degradation_pct) / 100.0
    esc = 1.0 + float(tariff_esc_pct) / 100.0
    off = 1.0 + float(offset_rate_pct) / 100.0
    max_y = max(25, int(horizon_years))

    cfs_linear: list[float] = []
    cfs_curve: list[float] = []
    series: list[dict[str, Any]] = [
        {
            "year": 0,
            "eff_capacity_kwh": round(capacity_kwh, 2),
            "cum_simple_aud": round(-net_cost_aud, 2),
            "cum_deg_aud": round(-net_cost_aud, 2),
            "cum_deg_curve_aud": round(-net_cost_aud, 2),
            "offset_gain_aud": 0.0,
            "cum_vs_offset_aud": round(-net_cost_aud, 2),
        }
    ]

    cum_simple = cum_deg = cum_curve = -net_cost_aud
    for y in range(1, max_y + 1):
        eff_cap = capacity_kwh * (deg ** (y - 1))
        esc_mult = esc ** (y - 1)
        cf_lin = yr1_savings_aud * (deg ** (y - 1)) * esc_mult
        cf_crv = _interp_curve(eff_cap, sweep_curve) * esc_mult if sweep_curve else cf_lin
        cfs_linear.append(cf_lin)
        cfs_curve.append(cf_crv)

        if y <= horizon_years:
            cum_simple += yr1_savings_aud
            cum_deg += cf_lin
            cum_curve += cf_crv
            offset_gain = net_cost_aud * ((off ** y) - 1.0)
            series.append({
                "year": y,
                "eff_capacity_kwh": round(eff_cap, 2),
                "cum_simple_aud": round(cum_simple, 2),
                "cum_deg_aud": round(cum_deg, 2),
                "cum_deg_curve_aud": round(cum_curve, 2),
                "offset_gain_aud": round(offset_gain, 2),
                "cum_vs_offset_aud": round(cum_curve - offset_gain, 2),
            })

    net_10yr_lin = round(sum(cfs_linear[:10]) - net_cost_aud, 2)
    net_10yr_crv = round(sum(cfs_curve[:10]) - net_cost_aud, 2)
    return {
        "series": series,
        "deg_breakeven_yr": _breakeven_year(net_cost_aud, cfs_linear),
        "curve_breakeven_yr": _breakeven_year(net_cost_aud, cfs_curve),
        "net_10yr_aud": net_10yr_lin,
        "net_10yr_curve_aud": net_10yr_crv,
        "roi_10yr_pct": round((net_10yr_lin / net_cost_aud) * 100.0, 1) if net_cost_aud > 0 else None,
        "irr_10yr_pct": _estimate_irr(net_cost_aud, cfs_linear[:10]),
        "irr_10yr_curve_pct": _estimate_irr(net_cost_aud, cfs_curve[:10]),
        "irr_15yr_pct": _estimate_irr(net_cost_aud, cfs_linear[:15]),
    }


def evaluate_warranty_throughput(capacity_kwh: float, annual_dis_kwh: float) -> dict[str, Any]:
    """Compare projected 10-year AC discharge (MWh) against published warranty caps."""
    mwh_per_yr = max(0.0, annual_dis_kwh / 1000.0)
    mwh_10yr = mwh_per_yr * 10.0
    generic_cap = round((capacity_kwh * 3650.0) / 1000.0, 2)

    refs: list[dict[str, Any]] = []
    for ref in WARRANTY_REFERENCES:
        cap_mwh = ref["cap_mwh"]
        if cap_mwh is None:
            est_yr = float(ref["years"])
            limited_by = "calendar"
        elif mwh_per_yr > 0.0:
            raw_yr = cap_mwh / mwh_per_yr
            est_yr = min(float(ref["years"]), raw_yr)
            limited_by = "throughput" if raw_yr < ref["years"] else "calendar"
        else:
            est_yr = float(ref["years"])
            limited_by = "calendar"
        refs.append({
            "model": ref["model"],
            "usable_kwh": ref["usable_kwh"],
            "cap_mwh": cap_mwh,
            "est_warranty_yr": round(est_yr, 1),
            "limited_by": limited_by,
            "size_match": abs(ref["usable_kwh"] - capacity_kwh) <= 3.0,
        })

    generic_yr = min(10.0, generic_cap / mwh_per_yr) if mwh_per_yr > 0.0 else 10.0
    return {
        "mwh_per_year": round(mwh_per_yr, 2),
        "mwh_10yr": round(mwh_10yr, 2),
        "generic_1cyc_day_cap_mwh": generic_cap,
        "generic_warranty_yr": round(generic_yr, 1),
        "references": refs,
    }


def evaluate_verdict(
    net_cost_aud: float,
    max_buy_target_aud: float,
    max_buy_10yr_aud: float,
    target_payback_yr: float,
) -> dict[str, Any]:
    """Classify quote as WORTH A QUOTE, BORDERLINE, or WAIT."""
    gap_target = max_buy_target_aud - net_cost_aud
    gap_10yr = max_buy_10yr_aud - net_cost_aud
    pct_drop = max(0.0, (1.0 - max_buy_target_aud / net_cost_aud) * 100.0) if net_cost_aud > 0 else 0.0

    if net_cost_aud <= max_buy_target_aud:
        code, label = "worth_a_quote", "WORTH A QUOTE"
        detail = f"Meets {target_payback_yr:g}-yr target with ${abs(gap_target):,.0f} margin."
    elif net_cost_aud <= max_buy_10yr_aud:
        code, label = "borderline", "BORDERLINE"
        detail = f"Breaks even within 10-yr warranty, but ${abs(gap_target):,.0f} above {target_payback_yr:g}-yr target."
    else:
        code, label = "wait", "WAIT"
        detail = f"${abs(gap_target):,.0f} above {target_payback_yr:g}-yr target (${abs(gap_10yr):,.0f} above 10-yr warranty)."

    return {
        "code": code,
        "label": label,
        "detail": detail,
        "target_payback_yr": round(target_payback_yr, 1),
        "max_buy_target_aud": round(max_buy_target_aud, 2),
        "max_buy_10yr_aud": round(max_buy_10yr_aud, 2),
        "gap_to_target_aud": round(gap_target, 2),
        "gap_to_10yr_aud": round(gap_10yr, 2),
        "pct_drop_for_target": round(pct_drop, 1),
    }


def _load_meter_series(use_cache: bool = True, today_iso: str | None = None) -> tuple[list[tuple[int, float, float, float | None, float | None]], str]:
    """Load sorted meter_archive rows up to today 00:05 AEST (cached daily in /tmp)."""
    now_aest = datetime.datetime.now(TZ_AEST)
    if today_iso is None:
        today_iso = now_aest.strftime("%Y-%m-%d")

    if use_cache:
        cached = _read_json_if_valid(SERIES_CACHE_PATH)
        if isinstance(cached, dict) and cached.get("built_for_date") == today_iso and isinstance(cached.get("rows"), list):
            rows = [tuple(r) for r in cached["rows"]]
            return rows, "cache"

    import poll_hk1000

    today_start_ts = int(now_aest.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    cutoff_ts = today_start_ts + 300  # include 00:00..00:05 closing counter read for yesterday's parity

    conn = poll_hk1000.connect_db()
    try:
        cur = conn.cursor()
        cur.execute("SHOW COLUMNS FROM meter_archive")
        cols = {_getv(r, 0, "Field") for r in cur.fetchall()}
        has_imp = "e_import_total_kwh" in cols
        has_exp = "e_export_total_kwh" in cols
        sel = "dateTime, gen_w, grid_export_w"
        if has_imp:
            sel += ", e_import_total_kwh"
        if has_exp:
            sel += ", e_export_total_kwh"
        cur.execute(
            f"SELECT {sel} FROM meter_archive WHERE dateTime <= %s ORDER BY dateTime ASC",
            (cutoff_ts,),
        )
        raw = cur.fetchall()
    finally:
        conn.close()

    rows: list[tuple[int, float, float, float | None, float | None]] = []
    for r in raw:
        ts = int(_getv(r, 0, "dateTime"))
        gw = max(0.0, float(_getv(r, 1, "gen_w") or 0.0))
        gr = float(_getv(r, 2, "grid_export_w") or 0.0)
        idx = 3
        e_imp = e_exp = None
        if has_imp:
            v = _getv(r, idx, "e_import_total_kwh")
            e_imp = float(v) if v is not None else None
            idx += 1
        if has_exp:
            v = _getv(r, idx, "e_export_total_kwh")
            e_exp = float(v) if v is not None else None
        rows.append((ts, gw, gr, e_imp, e_exp))

    if use_cache and rows:
        try:
            _atomic_write_json(
                SERIES_CACHE_PATH,
                {"built_for_date": today_iso, "built_ts": int(time.time()), "rows": rows},
            )
        except OSError:
            pass

    return rows, "mysql"


def run_simulation(
    raw_rows: list[tuple[int, float, float, float | None, float | None]],
    *,
    days_limit: int = 0,
    start_date: str | None = None,
    end_date: str | None = None,
    capacity_kwh: float = 15.0,
    reserve_pct: float = 10.0,
    max_charge_kw: float = 5.0,
    max_discharge_kw: float = 5.0,
    rte_pct: float = 90.0,
    idle_w: float = 0.0,
    coupling: str = "whole_home",
    net_cost_aud: float = 13560.0,
    base_install_aud: float | None = None,
    per_kwh_aud: float | None = None,
    rebate_aud: float = 0.0,
    seasonal_factor: float = 0.85,
    degradation_pct: float = 2.0,
    tariff_esc_pct: float = 0.0,
    offset_rate_pct: float = 5.5,
    target_payback_yr: float = 6.0,
    horizon_years: int = 15,
    trace_date: str | None = None,
    tariff_overrides: dict[str, float | None] | None = None,
    min_coverage: float = 0.95,
    today_iso: str | None = None,
    series_source: str = "mysql",
) -> dict[str, Any]:
    """Pure computation entrypoint (accepts pre-loaded rows for fast testing)."""
    cap = _clamp(capacity_kwh, 2.0, 60.0)
    res_p = _clamp(reserve_pct, 0.0, 50.0)
    chg_kw = _clamp(max_charge_kw, 1.0, 15.0)
    dis_kw = _clamp(max_discharge_kw, 1.0, 15.0)
    rte_p = _clamp(rte_pct, 70.0, 98.0)
    idle = _clamp(idle_w, 0.0, 250.0)
    coup = "goodwe_only" if coupling == "goodwe_only" else "whole_home"
    season_f = _clamp(seasonal_factor, 0.60, 1.20)
    deg_p = _clamp(degradation_pct, 0.0, 5.0)
    esc_p = _clamp(tariff_esc_pct, 0.0, 10.0)
    off_p = _clamp(offset_rate_pct, 0.0, 12.0)
    tgt_yr = _clamp(target_payback_yr, 2.0, 15.0)
    hor_yr = int(_clamp(horizon_years, 5, 20))
    net_cost = _clamp(net_cost_aud, 0.0, 100000.0)

    tariff, tariff_src = load_agl_tariff(tariff_overrides)
    grouped = group_rows_into_days(raw_rows, min_coverage=min_coverage, exclude_today=True, today_iso=today_iso)
    all_complete = grouped["complete"]

    days = all_complete
    if start_date:
        days = [d for d in days if d["date"] >= start_date]
    if end_date:
        days = [d for d in days if d["date"] <= end_date]
    if days_limit and days_limit > 0:
        days = days[-int(days_limit):]

    if not days:
        return {
            "ok": False,
            "error": "no_complete_days",
            "meta": {
                "complete_days": 0,
                "available_days": len(all_complete),
                "excluded_days": len(grouped["excluded"]),
                "excluded": grouped["excluded"][-10:],
                "tariff_source": tariff_src,
                "tariff": tariff,
                "series_source": series_source,
            },
        }

    n_days = len(days)
    blocks = 1 + sum(1 for a, b in zip(days, days[1:]) if b["ord"] != a["ord"] + 1)
    scale_yr = (365.0 / n_days) * season_f
    confidence = "low" if n_days < 30 else ("medium" if n_days < 90 else "high")
    seasons_present = sorted({d["season"] for d in days})
    season_counts = {s: sum(1 for d in days if d["season"] == s) for s in ("summer", "autumn", "winter", "spring")}

    base = replay_capacity(days, 0.0, tariff, seasonal_factor=season_f)
    base_days = base["per_day"]

    # Quick-jump anchor dates for day replay chart
    latest_date = base_days[-1]["date"]
    best_solar_date = max(base_days, key=lambda r: r["exp_after"])["date"]
    most_overcast_date = min(base_days, key=lambda r: r["exp_after"])["date"]
    peak_load_date = max(base_days, key=lambda r: r["imp_after"])["date"]
    valid_dates = {d["date"] for d in days}
    active_trace_date = trace_date if (trace_date in valid_dates) else latest_date

    sweep_sizes = sorted({round(x, 2) for x in (*DEFAULT_SWEEP_SIZES, cap)})
    sweep_runs: dict[float, dict[str, Any]] = {}
    for sz in sweep_sizes:
        td = active_trace_date if abs(sz - cap) < 1e-6 else None
        sweep_runs[sz] = replay_capacity(
            days, sz, tariff,
            reserve_pct=res_p, max_charge_kw=chg_kw, max_discharge_kw=dis_kw,
            rte_pct=rte_p, idle_w=idle, coupling=coup, seasonal_factor=season_f,
            base_days=base_days, trace_date=td,
        )

    # Alternate coupling spot check for selected size (shows ABB AC-charging value)
    alt_coup = "goodwe_only" if coup == "whole_home" else "whole_home"
    alt_run = replay_capacity(
        days, cap, tariff,
        reserve_pct=res_p, max_charge_kw=chg_kw, max_discharge_kw=dis_kw,
        rte_pct=rte_p, idle_w=idle, coupling=alt_coup, seasonal_factor=season_f,
        base_days=base_days,
    )

    use_scaled_cost = base_install_aud is not None and per_kwh_aud is not None
    sweep_out: list[dict[str, Any]] = []
    sweep_curve: list[tuple[float, float]] = []
    prev_c = prev_sy = 0.0

    for sz in sweep_sizes:
        r = sweep_runs[sz]
        imp_sav = base["imp_kwh"] - r["imp_kwh"]
        exp_cap = base["exp_kwh"] - r["exp_kwh"]
        forf_t1 = base["t1_kwh"] - r["t1_kwh"]
        net_sav = base["bill_aud"] - r["bill_aud"]
        sav_yr = net_sav * scale_yr
        sav_yr_raw = net_sav * (365.0 / n_days)
        marg = (sav_yr - prev_sy) / (sz - prev_c) if sz > prev_c else 0.0
        sweep_curve.append((sz, sav_yr))

        if use_scaled_cost:
            est_cost = max(0.0, float(base_install_aud) + sz * float(per_kwh_aud) - float(rebate_aud))
        elif abs(sz - cap) < 1e-6:
            est_cost = net_cost
        else:
            est_cost = max(0.0, 3000.0 + sz * 650.0 - estimate_federal_stc(sz)["rebate_aud"])

        max_buy_t = max_target_buy_price(sav_yr, tgt_yr, deg_p, esc_p)
        max_buy_10 = max_target_buy_price(sav_yr, 10.0, deg_p, esc_p)
        pb = round(est_cost / sav_yr, 2) if sav_yr > 0 else None

        sweep_out.append({
            "capacity_kwh": sz,
            "is_selected": abs(sz - cap) < 1e-6,
            "usable_window_kwh": r["usable_window_kwh"],
            "import_saved_kwh_day": round(imp_sav / n_days, 2),
            "import_cut_pct": round((imp_sav / base["imp_kwh"] * 100.0), 1) if base["imp_kwh"] > 0 else 0.0,
            "export_captured_pct": round((exp_cap / base["exp_kwh"] * 100.0), 1) if base["exp_kwh"] > 0 else 0.0,
            "t1_share_pct": round((forf_t1 / exp_cap * 100.0), 1) if exp_cap > 0 else 0.0,
            "effective_arb_c_kwh": round((net_sav / imp_sav * 100.0), 2) if imp_sav > 0 else 0.0,
            "savings_per_day_aud": round(net_sav / n_days, 2),
            "annual_savings_raw_aud": round(sav_yr_raw, 2),
            "annual_savings_aud": round(sav_yr, 2),
            "marginal_aud_per_kwh": round(marg, 1),
            "cycles_per_year": r["cycles_per_year"],
            "pct_days_full": r["pct_days_full"],
            "pct_nights_empty": r["pct_nights_empty"],
            "clipped_chg_kwh_day": round(r["clip_chg_kwh"] / n_days, 2),
            "clipped_dis_kwh_day": round(r["clip_dis_kwh"] / n_days, 2),
            "end_soc_delta_kwh": r["end_soc_delta_kwh"],
            "est_net_cost_aud": round(est_cost, 2),
            "payback_yr": pb,
            "max_buy_target_aud": round(max_buy_t, 2),
            "max_buy_10yr_aud": round(max_buy_10, 2),
            "stc_jan27": estimate_federal_stc(sz, JAN27_STC_FACTOR),
        })
        prev_c, prev_sy = sz, sav_yr

    sel_r = sweep_runs[round(cap, 2)]
    sel_imp_sav = base["imp_kwh"] - sel_r["imp_kwh"]
    sel_exp_cap = base["exp_kwh"] - sel_r["exp_kwh"]
    sel_net_sav = base["bill_aud"] - sel_r["bill_aud"]
    sel_sav_yr = sel_net_sav * scale_yr
    sel_sav_yr_raw = sel_net_sav * (365.0 / n_days)
    alt_sav_yr = (base["bill_aud"] - alt_run["bill_aud"]) * scale_yr
    abb_uplift_yr = (sel_sav_yr - alt_sav_yr) if coup == "whole_home" else (alt_sav_yr - sel_sav_yr)

    max_buy_target = max_target_buy_price(sel_sav_yr, tgt_yr, deg_p, esc_p)
    max_buy_10yr = max_target_buy_price(sel_sav_yr, 10.0, deg_p, esc_p)
    max_buy_offset_pv = max_target_buy_price(sel_sav_yr, 10.0, deg_p, esc_p, off_p)
    verdict = evaluate_verdict(net_cost, max_buy_target, max_buy_10yr, tgt_yr)
    warranty = evaluate_warranty_throughput(cap, sel_r["dis_kwh"] * scale_yr)
    cf = build_cashflow_horizon(
        net_cost, cap, sel_sav_yr, sweep_curve, deg_p, esc_p, off_p, hor_yr
    )

    return {
        "ok": True,
        "meta": {
            "generated_at": datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds"),
            "series_source": series_source,
            "start_date": days[0]["date"],
            "end_date": days[-1]["date"],
            "complete_days": n_days,
            "available_days": len(all_complete),
            "contiguous_blocks": blocks,
            "excluded_days": len(grouped["excluded"]),
            "gaps_clamped": grouped["gaps_clamped"],
            "confidence": confidence,
            "seasons_present": seasons_present,
            "season_counts": season_counts,
            "seasonal_factor": season_f,
            "annual_multiplier": round(scale_yr, 3),
            "parity": grouped["parity"],
            "tariff_source": tariff_src,
            "tariff": tariff,
            "quick_dates": {
                "latest": latest_date,
                "best_solar": best_solar_date,
                "most_overcast": most_overcast_date,
                "peak_load": peak_load_date,
            },
            "params": {
                "capacity_kwh": cap,
                "reserve_pct": res_p,
                "max_charge_kw": chg_kw,
                "max_discharge_kw": dis_kw,
                "rte_pct": rte_p,
                "idle_w": idle,
                "coupling": coup,
                "net_cost_aud": net_cost,
                "degradation_pct": deg_p,
                "tariff_esc_pct": esc_p,
                "offset_rate_pct": off_p,
                "target_payback_yr": tgt_yr,
                "horizon_years": hor_yr,
            },
        },
        "baseline": {
            "import_kwh": round(base["imp_kwh"], 2),
            "import_kwh_day": round(base["imp_kwh"] / n_days, 2),
            "export_kwh": round(base["exp_kwh"], 2),
            "export_kwh_day": round(base["exp_kwh"] / n_days, 2),
            "fit_t1_kwh_day": round(base["t1_kwh"] / n_days, 2),
            "fit_t2_kwh_day": round(base["t2_kwh"] / n_days, 2),
            "bill_aud": round(base["bill_aud"], 2),
            "bill_per_day_aud": round(base["bill_aud"] / n_days, 2),
            "annual_bill_aud": round(base["bill_aud"] * scale_yr, 2),
        },
        "selected": {
            "capacity_kwh": cap,
            "usable_window_kwh": sel_r["usable_window_kwh"],
            "import_saved_kwh": round(sel_imp_sav, 2),
            "import_saved_kwh_day": round(sel_imp_sav / n_days, 2),
            "import_remaining_kwh_day": round(sel_r["imp_kwh"] / n_days, 2),
            "import_cut_pct": round((sel_imp_sav / base["imp_kwh"] * 100.0), 1) if base["imp_kwh"] > 0 else 0.0,
            "export_captured_kwh_day": round(sel_exp_cap / n_days, 2),
            "export_captured_pct": round((sel_exp_cap / base["exp_kwh"] * 100.0), 1) if base["exp_kwh"] > 0 else 0.0,
            "fit_forfeited_t1_aud": round(base["t1_aud"] - sel_r["t1_aud"], 2),
            "fit_forfeited_t2_aud": round(base["t2_aud"] - sel_r["t2_aud"], 2),
            "net_savings_aud": round(sel_net_sav, 2),
            "savings_per_day_aud": round(sel_net_sav / n_days, 2),
            "annual_savings_raw_aud": round(sel_sav_yr_raw, 2),
            "annual_savings_aud": round(sel_sav_yr, 2),
            "effective_arb_c_kwh": round((sel_net_sav / sel_imp_sav * 100.0), 2) if sel_imp_sav > 0 else 0.0,
            "abb_coupling_uplift_aud_yr": round(abb_uplift_yr, 2),
            "simple_payback_yr": round(net_cost / sel_sav_yr, 2) if sel_sav_yr > 0 else None,
            "deg_breakeven_yr": cf["deg_breakeven_yr"],
            "curve_breakeven_yr": cf["curve_breakeven_yr"],
            "net_10yr_aud": cf["net_10yr_aud"],
            "net_10yr_curve_aud": cf["net_10yr_curve_aud"],
            "roi_10yr_pct": cf["roi_10yr_pct"],
            "irr_10yr_pct": cf["irr_10yr_pct"],
            "irr_10yr_curve_pct": cf["irr_10yr_curve_pct"],
            "irr_15yr_pct": cf["irr_15yr_pct"],
            "max_buy_offset_pv_10yr_aud": round(max_buy_offset_pv, 2),
            "cycles_per_day": sel_r["cycles_per_day"],
            "cycles_per_year": sel_r["cycles_per_year"],
            "pct_days_full": sel_r["pct_days_full"],
            "pct_nights_empty": sel_r["pct_nights_empty"],
            "clipped_chg_kwh_day": round(sel_r["clip_chg_kwh"] / n_days, 2),
            "clipped_dis_kwh_day": round(sel_r["clip_dis_kwh"] / n_days, 2),
            "idle_loss_kwh_day": round(sel_r["idle_loss_kwh"] / n_days, 2),
            "end_soc_delta_kwh": sel_r["end_soc_delta_kwh"],
            "stc_dec26": estimate_federal_stc(cap, DEC26_STC_FACTOR),
            "stc_jan27": estimate_federal_stc(cap, JAN27_STC_FACTOR),
        },
        "verdict": verdict,
        "warranty": warranty,
        "sweep": sweep_out,
        "monthly": sel_r["monthly"],
        "daily": sel_r["per_day"],
        "trace": sel_r["trace"],
        "cashflow": cf["series"],
    }


def _sim_cache_ttl() -> int:
    try:
        return max(60, int(os.getenv("BATTERY_SIM_CACHE_TTL", str(DEFAULT_SIM_CACHE_TTL))))
    except ValueError:
        return DEFAULT_SIM_CACHE_TTL


def get_battery_sim_payload(
    *,
    days_limit: int = 0,
    start_date: str | None = None,
    end_date: str | None = None,
    capacity_kwh: float = 15.0,
    reserve_pct: float = 10.0,
    max_charge_kw: float = 5.0,
    max_discharge_kw: float = 5.0,
    rte_pct: float = 90.0,
    idle_w: float = 0.0,
    coupling: str = "whole_home",
    net_cost_aud: float = 13560.0,
    base_install_aud: float | None = None,
    per_kwh_aud: float | None = None,
    rebate_aud: float = 0.0,
    seasonal_factor: float = 0.85,
    degradation_pct: float = 2.0,
    tariff_esc_pct: float = 0.0,
    offset_rate_pct: float = 5.5,
    target_payback_yr: float = 6.0,
    horizon_years: int = 15,
    trace_date: str | None = None,
    tariff_overrides: dict[str, float | None] | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """FastAPI entrypoint with daily series cache + TTL cache on the default request."""
    is_default_req = (
        days_limit == 0
        and start_date is None
        and end_date is None
        and abs(capacity_kwh - 15.0) < 1e-6
        and abs(reserve_pct - 10.0) < 1e-6
        and abs(max_charge_kw - 5.0) < 1e-6
        and abs(max_discharge_kw - 5.0) < 1e-6
        and abs(rte_pct - 90.0) < 1e-6
        and abs(idle_w) < 1e-6
        and coupling == "whole_home"
        and abs(net_cost_aud - 13560.0) < 1e-6
        and base_install_aud is None
        and per_kwh_aud is None
        and abs(rebate_aud) < 1e-6
        and abs(seasonal_factor - 0.85) < 1e-6
        and abs(degradation_pct - 2.0) < 1e-6
        and abs(tariff_esc_pct) < 1e-6
        and abs(offset_rate_pct - 5.5) < 1e-6
        and abs(target_payback_yr - 6.0) < 1e-6
        and horizon_years == 15
        and trace_date is None
        and not (tariff_overrides and any(v is not None for v in tariff_overrides.values()))
    )

    today_iso = datetime.datetime.now(TZ_AEST).strftime("%Y-%m-%d")
    if use_cache and is_default_req:
        cached = _read_json_if_valid(DEFAULT_SIM_CACHE_PATH)
        if (
            isinstance(cached, dict)
            and cached.get("_cache_date") == today_iso
            and (time.time() - float(cached.get("_cache_ts", 0))) < _sim_cache_ttl()
            and isinstance(cached.get("payload"), dict)
        ):
            out = dict(cached["payload"])
            out["meta"] = {**out["meta"], "payload_cache": "hit"}
            return out

    rows, src = _load_meter_series(use_cache=use_cache, today_iso=today_iso)
    payload = run_simulation(
        rows,
        days_limit=days_limit,
        start_date=start_date,
        end_date=end_date,
        capacity_kwh=capacity_kwh,
        reserve_pct=reserve_pct,
        max_charge_kw=max_charge_kw,
        max_discharge_kw=max_discharge_kw,
        rte_pct=rte_pct,
        idle_w=idle_w,
        coupling=coupling,
        net_cost_aud=net_cost_aud,
        base_install_aud=base_install_aud,
        per_kwh_aud=per_kwh_aud,
        rebate_aud=rebate_aud,
        seasonal_factor=seasonal_factor,
        degradation_pct=degradation_pct,
        tariff_esc_pct=tariff_esc_pct,
        offset_rate_pct=offset_rate_pct,
        target_payback_yr=target_payback_yr,
        horizon_years=horizon_years,
        trace_date=trace_date,
        tariff_overrides=tariff_overrides,
        today_iso=today_iso,
        series_source=src,
    )
    payload["meta"]["payload_cache"] = "miss"

    if use_cache and is_default_req and payload.get("ok"):
        try:
            _atomic_write_json(
                DEFAULT_SIM_CACHE_PATH,
                {"_cache_date": today_iso, "_cache_ts": time.time(), "payload": payload},
            )
        except OSError:
            pass

    return payload


def _cli() -> None:
    p = argparse.ArgumentParser(description="Smoke-test battery_sim.py against live meter_archive")
    p.add_argument("--capacity", type=float, default=15.0)
    p.add_argument("--kw", type=float, default=7.0, help="Symmetric charge/discharge kW cap")
    p.add_argument("--net-cost", type=float, default=13560.0)
    p.add_argument("--season", type=float, default=0.85)
    p.add_argument("--target-yr", type=float, default=6.0)
    p.add_argument("--coupling", choices=("whole_home", "goodwe_only"), default="whole_home")
    p.add_argument("--no-cache", action="store_true")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()

    t0 = time.perf_counter()
    res = get_battery_sim_payload(
        capacity_kwh=args.capacity,
        max_charge_kw=args.kw,
        max_discharge_kw=args.kw,
        net_cost_aud=args.net_cost,
        seasonal_factor=args.season,
        target_payback_yr=args.target_yr,
        coupling=args.coupling,
        use_cache=not args.no_cache,
    )
    ms = (time.perf_counter() - t0) * 1000.0
    if args.json:
        print(json.dumps(res, indent=2))
        return
    if not res.get("ok"):
        raise SystemExit(f"Replay unavailable: {res.get('error')} ({res.get('meta')})")

    m, b, s, v, w = res["meta"], res["baseline"], res["selected"], res["verdict"], res["warranty"]
    par = m["parity"]
    print(f"=== BATTERY_SIM SMOKE TEST ({ms:.1f} ms | series={m['series_source']} | cache={m['payload_cache']}) ===")
    print(f"  Window   : {m['start_date']} .. {m['end_date']} ({m['complete_days']}d, conf={m['confidence']}, seasons={m['seasons_present']})")
    print(f"  Parity   : import={par['import_pct']}%  export={par['export_pct']}%  |  baseline=${b['bill_per_day_aud']:.2f}/d")
    print(f"  Selected : {s['capacity_kwh']:.1f} kWh @ {args.kw:g} kW ({args.coupling})  season={args.season:.2f}x")
    print(f"  Savings  : ${s['savings_per_day_aud']:.2f}/d  raw=${s['annual_savings_raw_aud']:,.0f}/yr  adj=${s['annual_savings_aud']:,.0f}/yr  (ABB uplift +${s['abb_coupling_uplift_aud_yr']:,.0f}/yr)")
    print(f"  Verdict  : [{v['label']}] {v['detail']}")
    print(f"  Buy Max  : {v['target_payback_yr']:g}yr=${v['max_buy_target_aud']:,.0f}  10yr=${v['max_buy_10yr_aud']:,.0f}  10yr@offset=${s['max_buy_offset_pv_10yr_aud']:,.0f}")
    print(f"  Payback  : simple={s['simple_payback_yr']}y  deg={s['deg_breakeven_yr']}y  curve={s['curve_breakeven_yr']}y  10yrNet=${s['net_10yr_aud']:+,.0f}  IRR10={s['irr_10yr_pct']}%")
    print(f"  Warranty : {w['mwh_per_year']:.2f} MWh/yr ({w['mwh_10yr']:.1f} MWh/10yr)  |  trace={res['trace']['date']} ({len(res['trace']['labels'])} pts)")


if __name__ == "__main__":
    _cli()
