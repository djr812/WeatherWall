#!/usr/bin/env python3
"""Compare WeatherWall (WeeWX archive.outTemp) against fernygroveweather.com live & historic data."""

from __future__ import annotations

import argparse
import bisect
import csv
import html
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pymysql
from dotenv import load_dotenv

ENV_PATH = Path(__file__).resolve().parent / ".env"
load_dotenv(ENV_PATH)

BASE_URL = "https://fernygroveweather.com"
HISTORIC_DAILY_URL = f"{BASE_URL}/utils/SQL-queries/highcharts/historicTemperatureDaily.php"
RECENT_OBS_URL = f"{BASE_URL}/recent-observations.php"
USER_AGENT = "WeatherWall-LocalCompare/1.0 (Ferny Grove neighbour siting baseline)"

CACHE_DIR = Path("/tmp")
HISTORIC_CACHE_PATH = CACHE_DIR / "weatherwall_fg_historic_temp.json"
RECENT_CACHE_PATH = CACHE_DIR / "weatherwall_fg_recent_obs.html"
HISTORIC_TTL_SEC = 3600   # 1 hour (series rolls over once daily)
RECENT_TTL_SEC = 600      # 10 minutes (table updates every 30 min)

TZ = ZoneInfo(os.getenv("TIMEZONE", "Australia/Brisbane"))

# Two-stage sensor relocation boundaries (AEST)
MOVE1_DT = datetime(2026, 12, 3, 14, 0, 0, tzinfo=TZ)   # eave -> garden (had morning sun)
MOVE2_DT = datetime(2026, 12, 4, 11, 15, 0, tzinfo=TZ)  # garden -> shaded enclosure
MOVE1_TS = int(MOVE1_DT.timestamp())
MOVE2_TS = int(MOVE2_DT.timestamp())

MOVE1_DATE = date(2026, 12, 3)
ENCLOSURE_FULL_START = date(2026, 12, 5)

PHASE_ORDER_DAILY = ("1. EAVE", "2. TRANSITION", "3. ENCLOSURE")
PHASE_ORDER_RECENT = ("1. EAVE", "2. GARDEN (sun)", "3. ENCLOSURE (shade)")
BAND_ORDER = ("Overnight 00-05", "Morning 06-10", "Midday 11-15", "Evening 16-23")


def _daily_phase(d: date) -> str:
    if d < MOVE1_DATE:
        return "1. EAVE"
    if d < ENCLOSURE_FULL_START:
        return "2. TRANSITION"
    return "3. ENCLOSURE"


def _ts_phase(ts: int) -> str:
    if ts < MOVE1_TS:
        return "1. EAVE"
    if ts < MOVE2_TS:
        return "2. GARDEN (sun)"
    return "3. ENCLOSURE (shade)"


def _hour_band(hr: int) -> str:
    if hr < 6:
        return "Overnight 00-05"
    if hr < 11:
        return "Morning 06-10"
    if hr < 16:
        return "Midday 11-15"
    return "Evening 16-23"


def _f_to_c(val: float | None, us_units: int | None) -> float | None:
    if val is None:
        return None
    f = float(val)
    return (f - 32.0) * 5.0 / 9.0 if int(us_units or 1) == 1 else f


def _db_connect() -> pymysql.connections.Connection:
    return pymysql.connect(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER", "weatherwall"),
        password=os.getenv("DB_PASS", ""),
        database=os.getenv("DB_NAME", "weewx"),
        charset="utf8mb4",
        cursorclass=pymysql.cursors.Cursor,
    )


def _fetch_cached(url: str, cache_path: Path, ttl_sec: int, force_refresh: bool) -> str | None:
    if not force_refresh and cache_path.is_file():
        if (time.time() - cache_path.stat().st_mtime) < ttl_sec:
            return cache_path.read_text(encoding="utf-8")

    try:
        with httpx.Client(
            headers={"User-Agent": USER_AGENT},
            timeout=20.0,
            follow_redirects=True,
        ) as client:
            resp = client.get(url)
            resp.raise_for_status()
            text = resp.text
    except httpx.HTTPError as exc:
        print(f"[WARN] Failed to fetch {url}: {exc}", file=sys.stderr)
        if cache_path.is_file():
            print(f"[WARN] Using stale cache {cache_path}", file=sys.stderr)
            return cache_path.read_text(encoding="utf-8")
        return None

    try:
        cache_path.write_text(text, encoding="utf-8")
    except OSError as exc:
        print(f"[WARN] Could not write cache {cache_path}: {exc}", file=sys.stderr)
    return text


def _load_fg_recent_obs(force_refresh: bool) -> list[dict]:
    """Parse 72h of 30-minute observations from /recent-observations.php."""
    page_html = _fetch_cached(RECENT_OBS_URL, RECENT_CACHE_PATH, RECENT_TTL_SEC, force_refresh)
    if not page_html:
        return []

    now_local = datetime.now(TZ)
    dt_re = re.compile(r"^(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d{2})\s*([ap]m)$", flags=re.IGNORECASE)

    by_ts: dict[int, dict] = {}
    tables = re.findall(r"<table[^>]*>.*?</table>", page_html, flags=re.S | re.I)
    for tbl in tables:
        for row_html in re.findall(r"<tr[^>]*>.*?</tr>", tbl, flags=re.S | re.I):
            cells = [
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", c))).strip()
                for c in re.findall(r"<td[^>]*>.*?</td>", row_html, flags=re.S | re.I)
            ]
            if len(cells) < 4:
                continue
            m = dt_re.match(cells[0])
            if not m:
                continue

            day_num = int(m.group(1))
            month_num = int(m.group(2))
            hh = int(m.group(3))
            mm = int(m.group(4))
            ampm = m.group(5).lower()
            if ampm == "pm" and hh != 12:
                hh += 12
            elif ampm == "am" and hh == 12:
                hh = 0

            yr = now_local.year
            try:
                dt = datetime(yr, month_num, day_num, hh, mm, 0, tzinfo=TZ)
            except ValueError:
                continue
            if dt > now_local + timedelta(days=2):
                try:
                    dt = datetime(yr - 1, month_num, day_num, hh, mm, 0, tzinfo=TZ)
                except ValueError:
                    continue

            try:
                temp_c = float(cells[1])
            except ValueError:
                continue

            def _opt_float(s: str) -> float | None:
                try:
                    return float(s)
                except ValueError:
                    return None

            ts = int(dt.timestamp())
            by_ts[ts] = {
                "ts": ts,
                "dt": dt,
                "temp_c": temp_c,
                "dew_c": _opt_float(cells[2]),
                "rh": _opt_float(cells[3]),
            }

    return [by_ts[k] for k in sorted(by_ts.keys())]


def _calibrate_historic_end_date(
    mins: list,
    maxs: list,
    fg_obs: list[dict],
) -> tuple[date, str]:
    """Determine the exact calendar date of the last historicTemperatureDaily.php entry."""
    today = datetime.now(TZ).date()
    fallback_end = today - timedelta(days=1)
    n = min(len(mins), len(maxs))
    if n == 0 or not fg_obs:
        return fallback_end, "default (yesterday)"

    # Group 30-min observations by calendar day; full days have ~48 rows
    by_day: dict[date, list[float]] = defaultdict(list)
    for obs in fg_obs:
        by_day[obs["dt"].date()].append(obs["temp_c"])

    ref_days: dict[date, tuple[float, float]] = {}
    for d, temps in by_day.items():
        if len(temps) >= 40:
            ref_days[d] = (min(temps), max(temps))

    if not ref_days:
        return fallback_end, "default (yesterday)"

    best_end = fallback_end
    best_err = float("inf")
    for offset in (0, 1, 2, 3):
        cand_end = today - timedelta(days=offset)
        errs: list[float] = []
        for ref_d, (obs_lo, obs_hi) in ref_days.items():
            back = (cand_end - ref_d).days
            idx = n - 1 - back
            if idx < 0 or idx >= n:
                continue
            h_lo, h_hi = mins[idx], maxs[idx]
            if h_lo is None or h_hi is None:
                continue
            errs.append(abs(float(h_lo) - obs_lo) + abs(float(h_hi) - obs_hi))
        if errs:
            avg_err = sum(errs) / len(errs)
            if avg_err < best_err:
                best_err = avg_err
                best_end = cand_end

    if best_err <= 2.5:
        return best_end, f"verified via 72h obs (fit {best_err / 2.0:.2f}°C)"
    return fallback_end, "default (yesterday)"


def _load_fg_historic_daily(
    force_refresh: bool,
    fg_obs: list[dict] | None = None,
) -> tuple[dict[date, dict], dict]:
    """Load daily Min/Max/Avg °C from historicTemperatureDaily.php anchored from the tail."""
    raw = _fetch_cached(HISTORIC_DAILY_URL, HISTORIC_CACHE_PATH, HISTORIC_TTL_SEC, force_refresh)
    if not raw:
        return {}, {}

    try:
        data = json.loads(raw)
    except ValueError as exc:
        print(f"[WARN] Could not parse historicTemperatureDaily.php JSON: {exc}", file=sys.stderr)
        return {}, {}

    if not isinstance(data, list) or len(data) < 6:
        print("[WARN] Unexpected JSON structure from historicTemperatureDaily.php", file=sys.stderr)
        return {}, {}

    start_ms = data[0]
    mins, maxs, avgs = data[-3], data[-2], data[-1]
    if not (
        isinstance(start_ms, (int, float))
        and isinstance(mins, list)
        and isinstance(maxs, list)
        and isinstance(avgs, list)
    ):
        print("[WARN] Unexpected array layout in historicTemperatureDaily.php", file=sys.stderr)
        return {}, {}

    n = min(len(mins), len(maxs), len(avgs))
    if n == 0:
        return {}, {}

    first_d = datetime.fromtimestamp(float(start_ms) / 1000.0, tz=TZ).date()
    end_d, anchor_note = _calibrate_historic_end_date(mins[:n], maxs[:n], fg_obs or [])
    expected_days = (end_d - first_d).days + 1
    historic_gap_days = max(0, expected_days - n)

    daily: dict[date, dict] = {}
    for offset_from_end in range(n):
        idx = n - 1 - offset_from_end
        lo, hi, av = mins[idx], maxs[idx], avgs[idx]
        if lo is None or hi is None:
            continue
        d = end_d - timedelta(days=offset_from_end)
        lo_f = float(lo)
        hi_f = float(hi)
        av_f = float(av) if av is not None else None
        daily[d] = {
            "low_c": lo_f,
            "high_c": hi_f,
            "mean_c": av_f,
            "swing_c": hi_f - lo_f,
        }

    meta = {
        "first_date": first_d,
        "end_date": end_d,
        "rows": n,
        "gap_days": historic_gap_days,
        "anchor_note": anchor_note,
    }
    return daily, meta


def _load_weewx_daily(start_d: date, end_d: date) -> dict[date, dict]:
    """Load daily outTemp stats (in °C, AEST) from WeeWX MySQL archive."""
    start_ts = int(datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=TZ).timestamp())
    end_excl = end_d + timedelta(days=1)
    end_ts = int(datetime(end_excl.year, end_excl.month, end_excl.day, 0, 0, 0, tzinfo=TZ).timestamp())

    conn = _db_connect()
    by_day: dict[date, list[tuple[str, float]]] = defaultdict(list)
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dateTime, outTemp, usUnits
                FROM archive
                WHERE dateTime >= %s AND dateTime < %s
                  AND outTemp IS NOT NULL
                ORDER BY dateTime ASC
                """,
                (start_ts, end_ts),
            )
            for ts, raw_temp, us_units in cur.fetchall():
                dt_local = datetime.fromtimestamp(int(ts), tz=TZ)
                temp_c = _f_to_c(raw_temp, us_units)
                if temp_c is not None:
                    by_day[dt_local.date()].append((dt_local.strftime("%H:%M"), temp_c))
    finally:
        conn.close()

    daily: dict[date, dict] = {}
    for d, samples in by_day.items():
        temps = [t for _, t in samples]
        low_time, low_c = min(samples, key=lambda x: x[1])
        high_time, high_c = max(samples, key=lambda x: x[1])
        daily[d] = {
            "rows": len(samples),
            "mean_c": sum(temps) / len(temps),
            "high_c": high_c,
            "high_time": high_time,
            "low_c": low_c,
            "low_time": low_time,
            "swing_c": high_c - low_c,
        }
    return daily


def _load_weewx_series(start_ts: int, end_ts: int) -> tuple[list[int], list[dict]]:
    """Load 5-minute archive rows between start_ts and end_ts for exact timestamp matching."""
    conn = _db_connect()
    ts_list: list[int] = []
    rows: list[dict] = []
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT dateTime, outTemp, outHumidity, dewpoint, usUnits
                FROM archive
                WHERE dateTime >= %s AND dateTime <= %s
                  AND outTemp IS NOT NULL
                ORDER BY dateTime ASC
                """,
                (start_ts, end_ts),
            )
            for ts, raw_temp, raw_rh, raw_dew, us_units in cur.fetchall():
                temp_c = _f_to_c(raw_temp, us_units)
                if temp_c is None:
                    continue
                t_int = int(ts)
                ts_list.append(t_int)
                rows.append({
                    "ts": t_int,
                    "temp_c": temp_c,
                    "rh": float(raw_rh) if raw_rh is not None else None,
                    "dew_c": _f_to_c(raw_dew, us_units),
                })
    finally:
        conn.close()
    return ts_list, rows


def _match_recent_observations(fg_obs: list[dict], max_skew_sec: int = 300) -> list[dict]:
    """Join each 30-min Ferny Grove observation to the nearest WeeWX archive row within ±max_skew_sec."""
    if not fg_obs:
        return []

    ww_ts_list, ww_rows = _load_weewx_series(fg_obs[0]["ts"] - max_skew_sec, fg_obs[-1]["ts"] + max_skew_sec)
    if not ww_ts_list:
        return []

    matched: list[dict] = []
    for obs in fg_obs:
        target = obs["ts"]
        pos = bisect.bisect_left(ww_ts_list, target)
        candidates: list[int] = []
        if pos < len(ww_ts_list):
            candidates.append(pos)
        if pos > 0:
            candidates.append(pos - 1)
        if not candidates:
            continue

        best_idx = min(candidates, key=lambda i: abs(ww_ts_list[i] - target))
        skew = ww_ts_list[best_idx] - target
        if abs(skew) > max_skew_sec:
            continue

        ww = ww_rows[best_idx]
        d_temp = ww["temp_c"] - obs["temp_c"]
        d_dew = (ww["dew_c"] - obs["dew_c"]) if (ww["dew_c"] is not None and obs["dew_c"] is not None) else None
        d_rh = (ww["rh"] - obs["rh"]) if (ww["rh"] is not None and obs["rh"] is not None) else None

        matched.append({
            "ts": target,
            "dt": obs["dt"],
            "phase": _ts_phase(target),
            "band": _hour_band(obs["dt"].hour),
            "skew_sec": skew,
            "fg_temp": round(obs["temp_c"], 2),
            "ww_temp": round(ww["temp_c"], 2),
            "d_temp": round(d_temp, 2),
            "fg_dew": round(obs["dew_c"], 2) if obs["dew_c"] is not None else None,
            "ww_dew": round(ww["dew_c"], 2) if ww["dew_c"] is not None else None,
            "d_dew": round(d_dew, 2) if d_dew is not None else None,
            "fg_rh": round(obs["rh"], 1) if obs["rh"] is not None else None,
            "ww_rh": round(ww["rh"], 1) if ww["rh"] is not None else None,
            "d_rh": round(d_rh, 1) if d_rh is not None else None,
        })
    return matched


def _fmt_signed(val: float | None, width: int = 6) -> str:
    if val is None:
        return f"{'--':>{width}s}"
    return f"{val:+{width}.2f}"


def _fmt_temp(val: float | None, width: int = 5) -> str:
    if val is None:
        return f"{'--':>{width}s}"
    return f"{val:{width}.1f}"


def _print_daily_report(rows: list[dict], meta: dict, start_d: date, end_d: date) -> None:
    anchor_str = ""
    if meta:
        anchor_str = (
            f" (FG tail anchored to {meta['end_date']}, {meta['anchor_note']}; "
            f"{meta['gap_days']} historic gap days skipped)"
        )
    print(f"\n=== 1. HISTORIC DAILY COMPARISON (WeatherWall outTemp vs fernygroveweather.com){anchor_str} ===")
    print(f"Window: {start_d} to {end_d} (AEST) | Delta = WeatherWall - FernyGrove")
    print("-" * 116)
    print(
        f"{'Date':10s} {'Phase':13s} {'Rows':>4s} | "
        f"{'FG Min':>6s} {'WW Min':>6s} {'dMin':>6s} | "
        f"{'FG Max':>6s} {'WW Max (Peak)':>14s} {'dMax':>6s} | "
        f"{'FG Avg':>6s} {'WW Avg':>6s} {'dAvg':>6s} | "
        f"{'dSwing':>6s}"
    )
    print("-" * 116)

    for r in rows:
        partial = "*" if r["ww_rows"] < 260 else " "
        ww_max_s = f"{r['ww_high']:5.1f} ({r['ww_high_time']})"
        print(
            f"{r['date'].isoformat():10s} {r['phase']:13s} {r['ww_rows']:3d}{partial} | "
            f"{_fmt_temp(r['fg_low'], 6)} {_fmt_temp(r['ww_low'], 6)} {_fmt_signed(r['d_low'])} | "
            f"{_fmt_temp(r['fg_high'], 6)} {ww_max_s:>14s} {_fmt_signed(r['d_high'])} | "
            f"{_fmt_temp(r['fg_mean'], 6)} {_fmt_temp(r['ww_mean'], 6)} {_fmt_signed(r['d_mean'])} | "
            f"{_fmt_signed(r['d_swing'])}"
        )

    print("-" * 116)
    print("* Partial WeeWX day (< 260 rows) excluded from phase rollup below. Today enters FG daily SQL after midnight.")

    by_phase: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r["ww_rows"] >= 260:
            by_phase[r["phase"]].append(r)

    print("\nDaily Phase Rollup (Full Days Only — Delta = WeatherWall - FernyGrove)")
    print("-" * 98)
    print(
        f"{'Phase':15s} {'Days':>4s} | "
        f"{'Bias Min':>8s} {'MAE Min':>7s} | "
        f"{'Bias Max':>8s} {'MAE Max':>7s} | "
        f"{'Bias Avg':>8s} {'MAE Avg':>7s} | "
        f"{'Bias Swing':>10s}"
    )
    print("-" * 98)
    for p in PHASE_ORDER_DAILY:
        grp = by_phase.get(p, [])
        if not grp:
            continue
        n = len(grp)
        d_mins = [x["d_low"] for x in grp]
        d_maxs = [x["d_high"] for x in grp]
        d_avgs = [x["d_mean"] for x in grp if x["d_mean"] is not None]
        d_swings = [x["d_swing"] for x in grp]

        b_avg = sum(d_avgs) / len(d_avgs) if d_avgs else None
        m_avg = sum(abs(v) for v in d_avgs) / len(d_avgs) if d_avgs else None
        b_avg_s = f"{b_avg:+7.2f}°" if b_avg is not None else "     --"
        m_avg_s = f"{m_avg:6.2f}°" if m_avg is not None else "     --"

        print(
            f"{p:15s} {n:4d} | "
            f"{sum(d_mins)/n:+7.2f}° {sum(abs(v) for v in d_mins)/n:6.2f}° | "
            f"{sum(d_maxs)/n:+7.2f}° {sum(abs(v) for v in d_maxs)/n:6.2f}° | "
            f"{b_avg_s:>8s} {m_avg_s:>7s} | "
            f"{sum(d_swings)/n:+9.2f}°"
        )
    print("-" * 98)


def _print_recent_report(matched: list[dict], show_recent: int) -> None:
    first_dt = matched[0]["dt"].strftime("%Y-%m-%d %H:%M")
    last_dt = matched[-1]["dt"].strftime("%Y-%m-%d %H:%M")
    print(f"\n=== 2. 72-HOUR TIMESTAMP-MATCHED COMPARISON (30-min FG vs 5-min WeeWX) ===")
    print(f"Matched samples: {len(matched)} ({first_dt} to {last_dt} AEST) | Delta = WeatherWall - FernyGrove")

    print("\nBy Siting Phase:")
    print("-" * 92)
    print(
        f"{'Phase':22s} {'Pts':>4s} | "
        f"{'Bias °C':>8s} {'MAE °C':>7s} {'Min dT':>7s} {'Max dT':>7s} | "
        f"{'Bias RH':>8s} {'Bias DP':>8s}"
    )
    print("-" * 92)

    by_phase: dict[str, list[dict]] = defaultdict(list)
    for r in matched:
        by_phase[r["phase"]].append(r)

    for p in PHASE_ORDER_RECENT:
        grp = by_phase.get(p, [])
        if not grp:
            continue
        dts = [x["d_temp"] for x in grp]
        rhs = [x["d_rh"] for x in grp if x["d_rh"] is not None]
        dps = [x["d_dew"] for x in grp if x["d_dew"] is not None]
        rh_s = f"{sum(rhs)/len(rhs):+6.1f}%" if rhs else "     --"
        dp_s = f"{sum(dps)/len(dps):+7.2f}°" if dps else "      --"
        print(
            f"{p:22s} {len(grp):4d} | "
            f"{sum(dts)/len(dts):+7.2f}° {sum(abs(v) for v in dts)/len(dts):6.2f}° "
            f"{min(dts):+6.2f}° {max(dts):+6.2f}° | "
            f"{rh_s:>8s} {dp_s:>8s}"
        )
    print("-" * 92)

    print("\nBy Siting Phase & Time-of-Day Band (spot solar heating vs overnight airflow):")
    print("-" * 88)
    print(
        f"{'Phase':22s} {'Time Band':16s} {'Pts':>4s} | "
        f"{'FG Avg':>6s} {'WW Avg':>6s} | "
        f"{'Bias °C':>8s} {'MAE °C':>7s} {'Max dT':>7s}"
    )
    print("-" * 88)

    by_pb: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in matched:
        by_pb[(r["phase"], r["band"])].append(r)

    for p in PHASE_ORDER_RECENT:
        for b in BAND_ORDER:
            grp = by_pb.get((p, b), [])
            if not grp:
                continue
            dts = [x["d_temp"] for x in grp]
            fg_avg = sum(x["fg_temp"] for x in grp) / len(grp)
            ww_avg = sum(x["ww_temp"] for x in grp) / len(grp)
            print(
                f"{p:22s} {b:16s} {len(grp):4d} | "
                f"{fg_avg:6.1f} {ww_avg:6.1f} | "
                f"{sum(dts)/len(dts):+7.2f}° {sum(abs(v) for v in dts)/len(dts):6.2f}° {max(dts):+6.2f}°"
            )
    print("-" * 88)

    if show_recent > 0:
        tail = matched[-show_recent:]
        print(f"\nLatest {len(tail)} Matched 30-Minute Readings (AEST):")
        print("-" * 92)
        print(
            f"{'Time (AEST)':16s} {'Phase':20s} | "
            f"{'FG °C':>6s} {'WW °C':>6s} {'dTemp':>6s} | "
            f"{'FG RH':>5s} {'WW RH':>5s} | {'dDP':>6s}"
        )
        print("-" * 92)
        for r in tail:
            fg_rh_s = f"{r['fg_rh']:4.0f}%" if r["fg_rh"] is not None else "   --"
            ww_rh_s = f"{r['ww_rh']:4.0f}%" if r["ww_rh"] is not None else "   --"
            print(
                f"{r['dt'].strftime('%Y-%m-%d %H:%M'):16s} {r['phase']:20s} | "
                f"{r['fg_temp']:6.1f} {r['ww_temp']:6.1f} {_fmt_signed(r['d_temp'])} | "
                f"{fg_rh_s:>5s} {ww_rh_s:>5s} | {_fmt_signed(r['d_dew'])}"
            )
        print("-" * 92)


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            out = {k: r.get(k) for k in fields}
            if isinstance(out.get("date"), date):
                out["date"] = out["date"].isoformat()
            if isinstance(out.get("dt"), datetime):
                out["dt"] = out["dt"].isoformat()
            writer.writerow(out)
    print(f"Exported {len(rows)} rows to {path}")


def main() -> int:
    today = datetime.now(TZ).date()
    default_start = date(2026, 11, 26)

    parser = argparse.ArgumentParser(
        description="Compare WeatherWall outTemp against fernygroveweather.com daily & 72h 30-min baselines."
    )
    parser.add_argument(
        "--mode",
        choices=("both", "daily", "recent"),
        default="both",
        help="Which comparison tables to print (default: both)",
    )
    parser.add_argument(
        "--from",
        dest="from_date",
        default=default_start.isoformat(),
        help=f"Daily comparison start date YYYY-MM-DD (default: {default_start.isoformat()})",
    )
    parser.add_argument(
        "--to",
        dest="to_date",
        default=today.isoformat(),
        help=f"Daily comparison end date YYYY-MM-DD (default: {today.isoformat()})",
    )
    parser.add_argument(
        "--show-recent",
        type=int,
        default=16,
        help="Number of latest 30-min matched rows to display (default: 16; 0 to hide)",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Bypass /tmp caches and re-fetch from fernygroveweather.com",
    )
    parser.add_argument("--csv", metavar="FILE", help="Export daily comparison to CSV")
    parser.add_argument("--recent-csv", metavar="FILE", help="Export 72h matched observations to CSV")
    args = parser.parse_args()

    exit_code = 0

    # Load 72h recent observations first so daily mode can auto-verify the tail date
    fg_obs = _load_fg_recent_obs(force_refresh=args.refresh)

    if args.mode in ("both", "daily"):
        try:
            start_d = date.fromisoformat(args.from_date)
            end_d = date.fromisoformat(args.to_date)
        except ValueError as exc:
            print(f"Invalid date format (use YYYY-MM-DD): {exc}", file=sys.stderr)
            return 2

        fg_daily, fg_meta = _load_fg_historic_daily(force_refresh=args.refresh, fg_obs=fg_obs)
        ww_daily = _load_weewx_daily(start_d, end_d)

        daily_rows: list[dict] = []
        cur = start_d
        while cur <= end_d:
            if cur in fg_daily and cur in ww_daily:
                fg = fg_daily[cur]
                ww = ww_daily[cur]
                d_mean = (ww["mean_c"] - fg["mean_c"]) if fg["mean_c"] is not None else None
                daily_rows.append({
                    "date": cur,
                    "phase": _daily_phase(cur),
                    "ww_rows": ww["rows"],
                    "fg_low": round(fg["low_c"], 2),
                    "ww_low": round(ww["low_c"], 2),
                    "ww_low_time": ww["low_time"],
                    "d_low": round(ww["low_c"] - fg["low_c"], 2),
                    "fg_high": round(fg["high_c"], 2),
                    "ww_high": round(ww["high_c"], 2),
                    "ww_high_time": ww["high_time"],
                    "d_high": round(ww["high_c"] - fg["high_c"], 2),
                    "fg_mean": round(fg["mean_c"], 2) if fg["mean_c"] is not None else None,
                    "ww_mean": round(ww["mean_c"], 2),
                    "d_mean": round(d_mean, 2) if d_mean is not None else None,
                    "fg_swing": round(fg["swing_c"], 2),
                    "ww_swing": round(ww["swing_c"], 2),
                    "d_swing": round(ww["swing_c"] - fg["swing_c"], 2),
                })
            cur += timedelta(days=1)

        if daily_rows:
            _print_daily_report(daily_rows, fg_meta, start_d, end_d)
            if args.csv:
                _write_csv(
                    Path(args.csv),
                    daily_rows,
                    [
                        "date", "phase", "ww_rows",
                        "fg_low", "ww_low", "ww_low_time", "d_low",
                        "fg_high", "ww_high", "ww_high_time", "d_high",
                        "fg_mean", "ww_mean", "d_mean",
                        "fg_swing", "ww_swing", "d_swing",
                    ],
                )
        else:
            print(
                f"[WARN] No overlapping daily dates between {start_d} and {end_d} "
                f"(FG days: {len(fg_daily)}, WeeWX days: {len(ww_daily)}).",
                file=sys.stderr,
            )
            exit_code = 1

    if args.mode in ("both", "recent"):
        matched = _match_recent_observations(fg_obs)
        if matched:
            _print_recent_report(matched, show_recent=max(0, args.show_recent))
            if args.recent_csv:
                _write_csv(
                    Path(args.recent_csv),
                    matched,
                    [
                        "dt", "phase", "band", "skew_sec",
                        "fg_temp", "ww_temp", "d_temp",
                        "fg_rh", "ww_rh", "d_rh",
                        "fg_dew", "ww_dew", "d_dew",
                    ],
                )
        else:
            print(
                f"[WARN] No matched 30-min observations found (FG parsed: {len(fg_obs)}).",
                file=sys.stderr,
            )
            exit_code = 1

    return exit_code


if __name__ == "__main__":
    sys.exit(main())