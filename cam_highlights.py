"""Automatic Suggested Clips detector & short timelapse builder for WeatherWall."""

from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from PIL import Image
import pymysql

import cam_archive as ca

TZ_AEST = ca.TZ_AEST
DEFAULT_HIGHLIGHTS_DIR = "/home/dave/projects/weather_tl/highlights"
DEFAULT_CLIP_FPS = 3
DEFAULT_RETENTION_DAYS = 90
MIN_CLIP_FRAMES = 6
MAX_CLIP_FRAMES = 42  # ~3.5 hours max @ 5-min cadence
FROZEN_DIFF_THRESHOLD = 1.5

SCENARIO_META: dict[str, dict[str, Any]] = {
    "storm": {"title": "Storm Rolling In", "tag": "storm", "priority": 100},
    "gust_front": {"title": "Squall & Gust Front", "tag": "storm", "priority": 85},
    "downpour": {"title": "Passing Downpour", "tag": "storm", "priority": 80},
    "sunrise": {"title": "Clear Morning Sunrise", "tag": "sunrise", "priority": 65},
    "sunset": {"title": "Dramatic Sunset", "tag": "sunset", "priority": 65},
    "mist": {"title": "Morning Mist Clearing", "tag": "fog", "priority": 60},
}

SAFE_CLIP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{3,80}$")
_MANIFEST_LOCK = threading.Lock()


def highlights_dir(override: str | Path | None = None) -> Path:
    if override is not None:
        return Path(os.path.expanduser(str(override)))
    return Path(os.path.expanduser(os.getenv("CAM_HIGHLIGHTS_DIR") or DEFAULT_HIGHLIGHTS_DIR))


def open_weewx_conn() -> pymysql.connections.Connection:
    load_dotenv(Path("/home/dave/WeatherWall/.env"), override=False)
    return pymysql.connect(
        host=os.getenv("WEEWX_DB_HOST") or os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("WEEWX_DB_PORT") or os.getenv("DB_PORT", "3306")),
        user=os.getenv("WEEWX_DB_USER") or os.getenv("DB_USER", "weatherwall"),
        password=os.getenv("WEEWX_DB_PASS") or os.getenv("WEEWX_DB_PASSWORD") or os.getenv("DB_PASS", ""),
        database=os.getenv("WEEWX_DB_NAME") or os.getenv("DB_NAME", "weewx"),
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=10,
        read_timeout=15,
    )


def _num(val: Any) -> float | None:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def normalize_weewx_row(row: dict[str, Any]) -> dict[str, Any]:
    """Convert a raw WeeWX archive row (usUnits 1/16/17) to metric values."""
    ts = int(row["dateTime"])
    units = int(row.get("usUnits") or 1)
    dt = datetime.datetime.fromtimestamp(ts, TZ_AEST)

    temp = _num(row.get("outTemp"))
    dew = _num(row.get("dewpoint"))
    rain = _num(row.get("rain")) or 0.0
    rate = _num(row.get("rainRate")) or 0.0
    gust = _num(row.get("windGust")) or 0.0
    wind = _num(row.get("windSpeed")) or 0.0
    baro = _num(row.get("barometer"))
    strikes = int(round(_num(row.get("lightning_strike_count")) or 0.0))
    ldist = _num(row.get("lightning_distance"))

    if units == 1:  # US Customary
        temp_c = (temp - 32.0) * 5.0 / 9.0 if temp is not None else None
        dew_c = (dew - 32.0) * 5.0 / 9.0 if dew is not None else None
        rain_mm = rain * 25.4
        rate_mmh = rate * 25.4
        gust_kmh = gust * 1.609344
        wind_kmh = wind * 1.609344
        baro_hpa = baro * 33.8638866667 if baro is not None else None
        dist_km = ldist * 1.609344 if (ldist is not None and ldist > 0 and strikes > 0) else None
    elif units == 16:  # METRIC (cm rain, km/h wind, C, hPa)
        temp_c, dew_c = temp, dew
        rain_mm, rate_mmh = rain * 10.0, rate * 10.0
        gust_kmh, wind_kmh = gust, wind
        baro_hpa = baro
        dist_km = ldist if (ldist is not None and ldist > 0 and strikes > 0) else None
    else:  # METRICWX (mm rain, m/s wind, C, hPa)
        temp_c, dew_c = temp, dew
        rain_mm, rate_mmh = rain, rate
        gust_kmh, wind_kmh = gust * 3.6, wind * 3.6
        baro_hpa = baro
        dist_km = ldist if (ldist is not None and ldist > 0 and strikes > 0) else None

    return {
        "ts": ts,
        "hhmm": dt.strftime("%H%M"),
        "temp_c": temp_c,
        "dewpoint_c": dew_c,
        "humidity": _num(row.get("outHumidity")),
        "rain_mm": max(0.0, rain_mm),
        "rain_rate_mmh": max(0.0, rate_mmh),
        "gust_kmh": max(0.0, gust_kmh),
        "wind_kmh": max(0.0, wind_kmh),
        "baro_hpa": baro_hpa,
        "rad_wm2": _num(row.get("radiation")),
        "max_rad_wm2": _num(row.get("maxSolarRad")),
        "strikes": max(0, strikes),
        "lightning_km": dist_km,
    }


def fetch_day_telemetry(day: str, conn: Any = None) -> list[dict[str, Any]]:
    valid = ca.validate_day(day)
    if not valid:
        return []
    d = datetime.date.fromisoformat(valid)
    start_ts = int(datetime.datetime(d.year, d.month, d.day, 0, 0, tzinfo=TZ_AEST).timestamp())
    end_ts = start_ts + 86400

    close_conn = conn is None
    db = conn or open_weewx_conn()
    try:
        with db.cursor() as cur:
            cur.execute(
                """
                SELECT dateTime, usUnits, outTemp, dewpoint, outHumidity,
                       rain, rainRate, windGust, windSpeed, barometer,
                       radiation, maxSolarRad, lightning_strike_count, lightning_distance
                FROM archive
                WHERE dateTime >= %s AND dateTime < %s
                ORDER BY dateTime ASC
                """,
                (start_ts, end_ts),
            )
            return [normalize_weewx_row(r) for r in cur.fetchall()]
    finally:
        if close_conn:
            db.close()


def analyze_frames_visual(
    day: str,
    frames: list[dict[str, Any]],
    **archive_cfg: Any,
) -> dict[str, dict[str, Any]]:
    """Compute fast sky warmth, sun-break, brightness, and frozen-frame metrics via Pillow."""
    results: dict[str, dict[str, Any]] = {}
    prev_upper: bytes | None = None

    for f in frames:
        fn = f["filename"]
        path, _ = ca.resolve_still_path(day, fn, **archive_cfg)
        if path is None:
            continue
        try:
            with Image.open(path) as raw_im:
                rgb = raw_im.convert("RGB").resize((80, 60), Image.Resampling.BILINEAR)
                upper = rgb.crop((0, 0, 80, 48)).tobytes()  # top 80% ignores bottom overlay strip
                sky = rgb.crop((0, 0, 80, 36)).tobytes()    # top 60% = sky + treeline
        except OSError:
            continue

        if prev_upper is None:
            diff_prev = 999.0
        else:
            diff_prev = sum(abs(a - b) for a, b in zip(upper, prev_upper)) / len(upper)
        prev_upper = upper

        n_px = len(sky) // 3
        luma_sum = warm_sum = 0.0
        gold_n = sun_n = dark_n = 0
        for i in range(0, len(sky), 3):
            r, g, b = sky[i], sky[i + 1], sky[i + 2]
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            luma_sum += lum
            warm_sum += (r - b)
            # Warm amber/gold OR rosy pink dawn/dusk sky pixels
            if (r > 105 and (r - b) >= 22) or (r > 110 and b > 95 and (r - g) >= 14):
                gold_n += 1
            if (r + g + b) >= 705:
                sun_n += 1
            if lum < 85.0:
                dark_n += 1

        results[fn] = {
            "luma": round(luma_sum / n_px, 1),
            "warm": round(warm_sum / n_px, 1),
            "gold_pct": round(100.0 * gold_n / n_px, 1),
            "sun_pct": round(100.0 * sun_n / n_px, 1),
            "dark_pct": round(100.0 * dark_n / n_px, 1),
            "diff_prev": round(diff_prev, 2),
            "frozen": diff_prev < FROZEN_DIFF_THRESHOLD,
        }
    return results


def filter_active_frames(
    frames: list[dict[str, Any]],
    visuals: dict[str, dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], int]:
    """Drop frozen duplicate frames and any overnight stale dark run; return (active, trailing_frozen)."""
    if not visuals:
        return list(frames), 0

    leading_frozen = 0
    for f in frames[1:]:
        v = visuals.get(f["filename"])
        if v and v.get("frozen"):
            leading_frozen += 1
        else:
            break

    trailing_frozen = 0
    for f in reversed(frames):
        v = visuals.get(f["filename"])
        if v and v.get("frozen"):
            trailing_frozen += 1
        else:
            break

    active: list[dict[str, Any]] = []
    for idx, f in enumerate(frames):
        v = visuals.get(f["filename"])
        if v is None:
            active.append(f)
            continue
        if v.get("frozen"):
            continue
        # Drop the opening stale frame if it was repeated as a dark overnight freeze
        if idx == 0 and leading_frozen >= 2 and float(v.get("luma") or 0.0) < 80.0:
            continue
        active.append(f)

    return active, trailing_frozen


def _frame_ts(day: str, hhmm: str) -> int:
    d = datetime.date.fromisoformat(day)
    hh, mm = int(hhmm[:2]), int(hhmm[2:4])
    return int(datetime.datetime(d.year, d.month, d.day, hh, mm, tzinfo=TZ_AEST).timestamp())


def _fmt_ts(ts: int) -> str:
    return ca.format_hhmm_label(datetime.datetime.fromtimestamp(ts, TZ_AEST).strftime("%H%M"))


def _slice_frames(day: str, frames: list[dict[str, Any]], start_ts: int, end_ts: int) -> list[dict[str, Any]]:
    picked = [f for f in frames if start_ts <= _frame_ts(day, f["hhmm"]) <= end_ts]
    if len(picked) > MAX_CLIP_FRAMES:
        picked = picked[-MAX_CLIP_FRAMES:]
    return picked


def _rows_in(rows: list[dict[str, Any]], start_ts: int, end_ts: int) -> list[dict[str, Any]]:
    return [r for r in rows if start_ts <= r["ts"] <= end_ts]


def _group_runs(indices: list[int], rows: list[dict[str, Any]], gap_s: int = 2400) -> list[tuple[int, int]]:
    if not indices:
        return []
    groups: list[tuple[int, int]] = []
    g_start = g_end = indices[0]
    for idx in indices[1:]:
        if rows[idx]["ts"] - rows[g_end]["ts"] <= gap_s:
            g_end = idx
        else:
            groups.append((g_start, g_end))
            g_start = g_end = idx
    groups.append((g_start, g_end))
    return groups


def _rad_ratios(sub_rows: list[dict[str, Any]], min_max_rad: float = 35.0) -> list[float]:
    ratios = []
    for r in sub_rows:
        rad, mrad = r.get("rad_wm2"), r.get("max_rad_wm2")
        if rad is not None and mrad is not None and mrad >= min_max_rad:
            ratios.append(max(0.0, min(1.3, rad / mrad)))
    return ratios


def _sky_glow_score(v: dict[str, Any] | None) -> float:
    if not v:
        return 0.0
    return (
        float(v.get("gold_pct") or 0.0) * 2.0
        + float(v.get("sun_pct") or 0.0) * 0.8
        + max(0.0, float(v.get("warm") or 0.0)) * 0.35
    )


def _pick_poster_filename(
    kind: str,
    picked: list[dict[str, Any]],
    visuals: dict[str, dict[str, Any]] | None,
) -> str:
    if visuals and kind in ("sunrise", "sunset"):
        best = max(picked, key=lambda f: _sky_glow_score(visuals.get(f["filename"])))
        if _sky_glow_score(visuals.get(best["filename"])) > 0.5:
            return best["filename"]
    if visuals and kind in ("storm", "downpour", "gust_front"):
        mid = picked[max(0, len(picked) // 4) : max(1, (len(picked) * 4) // 5)]
        best = max(mid or picked, key=lambda f: float((visuals.get(f["filename"]) or {}).get("dark_pct") or 0.0))
        if float((visuals.get(best["filename"]) or {}).get("dark_pct") or 0.0) >= 20.0:
            return best["filename"]
    return picked[int(len(picked) * 0.6)]["filename"]


def _make_candidate(
    day: str,
    kind: str,
    frames: list[dict[str, Any]],
    start_ts: int,
    end_ts: int,
    score: float,
    blurb: str,
    metrics: dict[str, Any],
    *,
    title: str | None = None,
    visuals: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    picked = _slice_frames(day, frames, start_ts, end_ts)
    if len(picked) < MIN_CLIP_FRAMES:
        return None
    f_start, f_end = picked[0]["hhmm"], picked[-1]["hhmm"]
    actual_start = _frame_ts(day, f_start)
    actual_end = _frame_ts(day, f_end)
    meta = SCENARIO_META[kind]
    slot_ts = (actual_start // 1800) * 1800
    slot_hhmm = datetime.datetime.fromtimestamp(slot_ts, TZ_AEST).strftime("%H%M")
    return {
        "id": f"{day}_{kind}_{slot_hhmm}",
        "date": day,
        "kind": kind,
        "tag": meta["tag"],
        "title": title or meta["title"],
        "blurb": blurb,
        "score": round(score, 1),
        "start_hhmm": f_start,
        "end_hhmm": f_end,
        "start_ts": actual_start,
        "end_ts": actual_end,
        "time_range": f"{ca.format_hhmm_label(f_start)}–{ca.format_hhmm_label(f_end)}",
        "frame_count": len(picked),
        "filenames": [f["filename"] for f in picked],
        "poster_filename": _pick_poster_filename(kind, picked, visuals),
        "metrics": metrics,
    }


def detect_day_candidates(
    day: str,
    frames: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    *,
    visuals: dict[str, dict[str, Any]] | None = None,
    now_ts: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluate all 6 weather scenarios combining WeeWX telemetry with Pillow sky metrics."""
    active_frames, trailing_frozen = filter_active_frames(frames, visuals)
    if len(active_frames) < MIN_CLIP_FRAMES or not rows:
        return []

    first_fts = _frame_ts(day, active_frames[0]["hhmm"])
    last_fts = _frame_ts(day, active_frames[-1]["hhmm"])
    now_t = int(now_ts if now_ts is not None else datetime.datetime.now(TZ_AEST).timestamp())

    day_rows = [r for r in rows if (first_fts - 1800) <= r["ts"] <= (last_fts + 900)]
    if not day_rows:
        return []

    candidates: list[dict[str, Any]] = []

    # 1. STORM ROLLING IN (lightning, heavy rain + wind, or pressure drop + rain)
    storm_idx = []
    for i, r in enumerate(day_rows):
        w60 = _rows_in(day_rows, r["ts"] - 3600, r["ts"])
        baros = [x["baro_hpa"] for x in w60 if x["baro_hpa"] is not None]
        baro_drop = (baros[-1] - max(baros)) if len(baros) >= 2 else 0.0
        if (
            r["strikes"] >= 1
            or (r["rain_rate_mmh"] >= 18.0 and r["gust_kmh"] >= 28.0)
            or (baro_drop <= -1.8 and (r["rain_mm"] >= 0.4 or r["gust_kmh"] >= 30.0))
        ):
            storm_idx.append(i)

    for gs, ge in _group_runs(storm_idx, day_rows, gap_s=2700):
        ev_start, ev_end = day_rows[gs]["ts"], day_rows[ge]["ts"]
        win = _rows_in(day_rows, ev_start - 2100, ev_end + 1200)
        strikes = sum(r["strikes"] for r in win)
        rain_mm = sum(r["rain_mm"] for r in win)
        peak_rate = max((r["rain_rate_mmh"] for r in win), default=0.0)
        peak_gust = max((r["gust_kmh"] for r in win), default=0.0)
        dists = [r["lightning_km"] for r in win if r["lightning_km"] is not None]
        nearest_km = min(dists) if dists else None
        if strikes < 2 and rain_mm < 4.5 and peak_gust < 35.0:
            continue
        bits = []
        if rain_mm >= 0.4:
            bits.append(f"{rain_mm:.1f} mm rain")
        if peak_gust >= 25.0:
            bits.append(f"{round(peak_gust)} km/h gust")
        if strikes > 0:
            s_txt = f"{strikes} lightning strike{'s' if strikes != 1 else ''}"
            if nearest_km is not None:
                s_txt += f" (nearest {nearest_km:.0f} km)"
            bits.append(s_txt)
        elif peak_rate >= 18.0:
            bits.append(f"peak {round(peak_rate)} mm/h")
        blurb = f"{_fmt_ts(max(first_fts, ev_start - 2100))}–{_fmt_ts(min(last_fts, ev_end + 1200))} · {', '.join(bits)}."
        cand = _make_candidate(
            day, "storm", active_frames, ev_start - 2100, ev_end + 1200,
            score=100.0 + min(50.0, strikes * 1.5 + rain_mm * 2.0 + peak_gust * 0.4),
            blurb=blurb,
            metrics={"rain_mm": round(rain_mm, 1), "peak_gust_kmh": round(peak_gust, 1), "strikes": strikes},
            visuals=visuals,
        )
        if cand:
            candidates.append(cand)

    # 2. SQUALL / GUST FRONT
    gust_idx = []
    for i, r in enumerate(day_rows):
        w45 = _rows_in(day_rows, r["ts"] - 2700, r["ts"])
        temps = [x["temp_c"] for x in w45 if x["temp_c"] is not None]
        temp_drop = (max(temps) - temps[-1]) if len(temps) >= 2 else 0.0
        if r["gust_kmh"] >= 38.0 or (r["gust_kmh"] >= 30.0 and temp_drop >= 3.0):
            gust_idx.append(i)

    for gs, ge in _group_runs(gust_idx, day_rows, gap_s=2400):
        ev_start, ev_end = day_rows[gs]["ts"], day_rows[ge]["ts"]
        win = _rows_in(day_rows, ev_start - 1800, ev_end + 1200)
        peak_gust = max((r["gust_kmh"] for r in win), default=0.0)
        temps = [r["temp_c"] for r in win if r["temp_c"] is not None]
        drop = (max(temps) - min(temps)) if len(temps) >= 2 else 0.0
        bits = [f"gusts to {round(peak_gust)} km/h"]
        if drop >= 2.5:
            bits.append(f"{drop:.1f} °C temperature drop")
        blurb = f"{_fmt_ts(max(first_fts, ev_start - 1800))}–{_fmt_ts(min(last_fts, ev_end + 1200))} · {', '.join(bits)}."
        cand = _make_candidate(
            day, "gust_front", active_frames, ev_start - 1800, ev_end + 1200,
            score=85.0 + min(30.0, peak_gust * 0.5 + drop * 2.0),
            blurb=blurb,
            metrics={"peak_gust_kmh": round(peak_gust, 1), "temp_drop_c": round(drop, 1)},
            visuals=visuals,
        )
        if cand:
            candidates.append(cand)

    # 3. CLOUDBURST / PASSING DOWNPOUR
    rain_idx = [i for i, r in enumerate(day_rows) if r["rain_mm"] >= 0.4 or r["rain_rate_mmh"] >= 12.0]
    for gs, ge in _group_runs(rain_idx, day_rows, gap_s=1800):
        ev_start, ev_end = day_rows[gs]["ts"], day_rows[ge]["ts"]
        win = _rows_in(day_rows, ev_start - 1500, ev_end + 1200)
        rain_mm = sum(r["rain_mm"] for r in win)
        peak_rate = max((r["rain_rate_mmh"] for r in win), default=0.0)
        if rain_mm < 4.0 and peak_rate < 15.0:
            continue
        blurb = (
            f"{_fmt_ts(max(first_fts, ev_start - 1500))}–{_fmt_ts(min(last_fts, ev_end + 1200))} · "
            f"{rain_mm:.1f} mm shower, peak rate {round(peak_rate)} mm/h."
        )
        cand = _make_candidate(
            day, "downpour", active_frames, ev_start - 1500, ev_end + 1200,
            score=80.0 + min(30.0, rain_mm * 2.5 + peak_rate * 0.3),
            blurb=blurb,
            metrics={"rain_mm": round(rain_mm, 1), "peak_rate_mmh": round(peak_rate, 1)},
            visuals=visuals,
        )
        if cand:
            candidates.append(cand)

    # 4. SUNRISE (WeeWX solar ramp + Pillow golden sky glow / sun-break around treeline)
    morning_cutoff = _frame_ts(day, "0830")
    if first_fts < morning_cutoff and (last_fts - first_fts) >= 2700:
        sr_scan_end = min(last_fts, first_fts + 5400, morning_cutoff)
        sr_scan_frames = [f for f in active_frames if first_fts <= _frame_ts(day, f["hhmm"]) <= sr_scan_end]
        if len(sr_scan_frames) >= MIN_CLIP_FRAMES:
            peak_f = None
            peak_gold = peak_sun = 0.0
            if visuals:
                vis_pairs = [(f, visuals.get(f["filename"])) for f in sr_scan_frames]
                vis_pairs = [(f, v) for f, v in vis_pairs if v is not None]
                if vis_pairs:
                    peak_f, peak_v = max(vis_pairs, key=lambda fv: _sky_glow_score(fv[1]))
                    peak_gold = max(float(v.get("gold_pct") or 0.0) for _, v in vis_pairs)
                    peak_sun = max(float(v.get("sun_pct") or 0.0) for _, v in vis_pairs)

            if peak_f is not None and (peak_gold >= 5.0 or peak_sun >= 3.0):
                peak_ts = _frame_ts(day, peak_f["hhmm"])
                sr_start = max(first_fts, peak_ts - 1800)
                sr_end = min(last_fts, max(sr_start + 3600, peak_ts + 2400))
            else:
                peak_ts = None
                sr_start = first_fts
                sr_end = min(last_fts, first_fts + 4500)

            sr_rows = _rows_in(day_rows, sr_start, sr_end)
            sr_rain = sum(r["rain_mm"] for r in sr_rows)
            ratios = _rad_ratios(sr_rows, min_max_rad=35.0)
            avg_ratio = (sum(ratios) / len(ratios)) if ratios else 0.0
            rads = [r["rad_wm2"] for r in sr_rows if r["rad_wm2"] is not None]
            peak_rad = max(rads, default=0.0)
            rad_gain = (peak_rad - min(rads)) if len(rads) >= 2 else 0.0

            is_golden_visual = bool(visuals) and (
                (peak_gold >= 6.0 and (rad_gain >= 35.0 or peak_rad >= 90.0))
                or (peak_gold >= 3.5 and peak_sun >= 4.0 and peak_rad >= 110.0)
            )
            is_clear_solar = (len(ratios) >= 4 and avg_ratio >= 0.72) or (not ratios and peak_rad >= 180.0)

            if sr_rain <= 0.4 and (is_golden_visual or is_clear_solar):
                winds = [r["wind_kmh"] for r in sr_rows]
                temps = [r["temp_c"] for r in sr_rows if r["temp_c"] is not None]
                avg_w = (sum(winds) / len(winds)) if winds else 0.0
                t_txt = f"{temps[0]:.1f} °C" if temps else "mild"

                if is_golden_visual and avg_ratio < 0.72:
                    title = "Golden Cloudy Sunrise"
                    peak_txt = f"around {_fmt_ts(peak_ts)} " if peak_ts else ""
                    desc = f"Sun broke through morning cloud {peak_txt}with warm golden light ({round(peak_gold)}% sky glow)"
                    bonus = min(22.0, peak_gold * 0.9 + peak_sun * 0.6)
                elif is_golden_visual:
                    title = "Golden Morning Sunrise"
                    peak_txt = f"around {_fmt_ts(peak_ts)} " if peak_ts else ""
                    desc = f"Crisp sunrise {peak_txt}with {round(peak_gold)}% golden sky glow ({round(avg_ratio * 100)}% clear sun)"
                    bonus = min(24.0, peak_gold * 0.9 + avg_ratio * 10.0)
                else:
                    title = "Clear Morning Sunrise"
                    desc = f"Clear morning light ({round(avg_ratio * 100)}% clear-sky sun)"
                    bonus = min(20.0, avg_ratio * 15.0)

                blurb = f"{_fmt_ts(sr_start)}–{_fmt_ts(sr_end)} · {desc}, {t_txt}, {round(avg_w)} km/h breeze."
                cand = _make_candidate(
                    day, "sunrise", active_frames, sr_start, sr_end,
                    score=65.0 + bonus,
                    blurb=blurb,
                    metrics={
                        "clear_ratio": round(avg_ratio, 2),
                        "peak_gold_pct": round(peak_gold, 1),
                        "peak_sun_pct": round(peak_sun, 1),
                        "avg_wind_kmh": round(avg_w, 1),
                    },
                    title=title,
                    visuals=visuals,
                )
                if cand:
                    candidates.append(cand)

    # 5. MORNING FOG / CLEARING MIST
    mist_end = first_fts + 9000
    if last_fts >= first_fts + 4500:
        m_rows = _rows_in(day_rows, first_fts, mist_end)
        misty = [
            r for r in m_rows
            if r["humidity"] is not None and r["humidity"] >= 94.0
            and r["temp_c"] is not None and r["dewpoint_c"] is not None
            and (r["temp_c"] - r["dewpoint_c"]) <= 1.2
        ]
        if len(misty) >= 3:
            last_mist_ts = misty[-1]["ts"]
            later = [r for r in m_rows if r["ts"] > last_mist_ts]
            peak_hum = max(r["humidity"] or 0.0 for r in misty)
            min_later_hum = min((r["humidity"] for r in later if r["humidity"] is not None), default=peak_hum)
            max_later_rad = max((r["rad_wm2"] or 0.0 for r in later), default=0.0)
            if (peak_hum - min_later_hum) >= 10.0 or max_later_rad >= 220.0:
                clip_end = min(last_fts, max(last_mist_ts + 1500, first_fts + 4800))
                blurb = (
                    f"{_fmt_ts(first_fts)}–{_fmt_ts(clip_end)} · "
                    f"Dawn humidity peaked at {round(peak_hum)}% before lifting into brighter skies."
                )
                cand = _make_candidate(
                    day, "mist", active_frames, first_fts, clip_end,
                    score=62.0 + min(15.0, peak_hum - min_later_hum),
                    blurb=blurb,
                    metrics={"peak_humidity": round(peak_hum, 1), "humidity_drop": round(peak_hum - min_later_hum, 1)},
                    visuals=visuals,
                )
                if cand:
                    candidates.append(cand)

    # 6. DRAMATIC SUNSET (WeeWX + Pillow golden/warm dusk sky)
    sunset_ready = (
        trailing_frozen >= 2
        or (now_t - last_fts) >= 1500
        or any(r["ts"] >= last_fts - 600 and (r["max_rad_wm2"] or 0.0) <= 20.0 for r in day_rows)
    )
    if sunset_ready and (last_fts - first_fts) >= 21600:
        ss_start = last_fts - 4500
        ss_rows = _rows_in(day_rows, ss_start, last_fts)
        ss_rain = sum(r["rain_mm"] for r in ss_rows)
        earlier_rain = sum(r["rain_mm"] for r in _rows_in(day_rows, ss_start - 10800, ss_start))
        ratios = _rad_ratios(ss_rows, min_max_rad=30.0)
        avg_ratio = (sum(ratios) / len(ratios)) if ratios else 0.0
        spread = (max(ratios) - min(ratios)) if len(ratios) >= 3 else 0.0

        ss_frames = [f for f in active_frames if ss_start <= _frame_ts(day, f["hhmm"]) <= last_fts]
        ss_gold = max(
            (float((visuals.get(f["filename"]) or {}).get("gold_pct") or 0.0) for f in ss_frames),
            default=0.0,
        ) if visuals else 0.0
        ss_warm = max(
            (float((visuals.get(f["filename"]) or {}).get("warm") or 0.0) for f in ss_frames),
            default=0.0,
        ) if visuals else 0.0

        has_visual_glow = bool(visuals) and (ss_gold >= 6.0 or ss_warm >= 8.0)
        if ss_rain <= 0.4 and (has_visual_glow or (len(ratios) >= 3 and avg_ratio >= 0.30)):
            if earlier_rain >= 1.0:
                glow_txt = f" ({round(ss_gold)}% golden sky)" if ss_gold >= 6.0 else ""
                desc = f"Clearing skies{glow_txt} after {earlier_rain:.1f} mm afternoon showers"
                title = "Post-Shower Sunset"
                bonus = 14.0 + min(8.0, ss_gold * 0.4)
            elif has_visual_glow:
                desc = f"Warm evening color lighting up the clouds ({round(ss_gold)}% golden sky glow)"
                title = "Golden Sunset"
                bonus = 12.0 + min(10.0, ss_gold * 0.5)
            elif spread >= 0.25 and avg_ratio <= 0.85:
                desc = "Broken evening cloud catching golden-hour light"
                title = "Broken-Cloud Sunset"
                bonus = 10.0
            elif avg_ratio >= 0.72:
                desc = "Clear golden-hour sky into dusk"
                title = "Clear Evening Sunset"
                bonus = 6.0
            else:
                desc = ""
                title = "Dramatic Sunset"
                bonus = 0.0

            if desc:
                blurb = f"{_fmt_ts(max(first_fts, ss_start))}–{_fmt_ts(last_fts)} · {desc}."
                cand = _make_candidate(
                    day, "sunset", active_frames, ss_start, last_fts,
                    score=65.0 + bonus,
                    blurb=blurb,
                    metrics={
                        "clear_ratio": round(avg_ratio, 2),
                        "earlier_rain_mm": round(earlier_rain, 1),
                        "peak_gold_pct": round(ss_gold, 1),
                    },
                    title=title,
                    visuals=visuals,
                )
                if cand:
                    candidates.append(cand)

    return _dedupe_overlapping(candidates)


def _dedupe_overlapping(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered = sorted(cands, key=lambda c: (-c["score"], c["start_ts"]))
    kept: list[dict[str, Any]] = []
    severe = {"storm", "gust_front", "downpour"}
    for c in ordered:
        clash = False
        for k in kept:
            overlap = min(c["end_ts"], k["end_ts"]) - max(c["start_ts"], k["start_ts"])
            if overlap > 0 and (c["kind"] == k["kind"] or (c["kind"] in severe and k["kind"] in severe)):
                clash = True
                break
        if not clash:
            kept.append(c)
    kept.sort(key=lambda c: c["end_ts"], reverse=True)
    return kept


def _manifest_path(hdir: Path) -> Path:
    return hdir / "highlights.json"


def _read_manifest(hdir: Path) -> dict[str, Any]:
    mp = _manifest_path(hdir)
    if not mp.is_file():
        return {"updated_at": None, "clips": {}, "dismissed": {}}
    try:
        raw = json.loads(mp.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                "updated_at": raw.get("updated_at"),
                "clips": raw.get("clips") if isinstance(raw.get("clips"), dict) else {},
                "dismissed": raw.get("dismissed") if isinstance(raw.get("dismissed"), dict) else {},
            }
    except (OSError, ValueError):
        pass
    return {"updated_at": None, "clips": {}, "dismissed": {}}


def _write_manifest(hdir: Path, data: dict[str, Any]) -> None:
    data["updated_at"] = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")
    payload = json.dumps(data, indent=2, sort_keys=True).encode("utf-8") + b"\n"
    ca._atomic_write_bytes(_manifest_path(hdir), payload)


def validate_clip_id(clip_id: str) -> str | None:
    if not isinstance(clip_id, str) or any(c in clip_id for c in ("/", "\\", "..", "\x00")):
        return None
    return clip_id if SAFE_CLIP_ID_RE.match(clip_id) else None


def resolve_highlight_media(clip_id: str, media: str = "video", *, hdir: str | Path | None = None) -> Path | None:
    cid = validate_clip_id(clip_id)
    if not cid or media not in ("video", "poster"):
        return None
    root = highlights_dir(hdir)
    ext = ".mp4" if media == "video" else ".jpg"
    cand = root / f"{cid}{ext}"
    return cand if cand.is_file() and ca._is_within(cand, root) else None


def encode_highlight_clip(frame_paths: list[Path], dest_mp4: Path, *, fps: int = DEFAULT_CLIP_FPS) -> int:
    if len(frame_paths) < MIN_CLIP_FRAMES:
        raise ValueError(f"Need at least {MIN_CLIP_FRAMES} frames, got {len(frame_paths)}")
    dest_mp4.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_mp4 = tempfile.mkstemp(prefix=f".{dest_mp4.name}.", suffix=".mp4", dir=str(dest_mp4.parent))
    os.close(fd)
    try:
        with tempfile.TemporaryDirectory(prefix="ww_clip_") as td:
            tdir = Path(td)
            for idx, src in enumerate(frame_paths, 1):
                os.symlink(src.resolve(), tdir / f"frame_{idx:04d}.jpg")
            cmd = [
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-framerate", str(max(1, min(15, int(fps)))),
                "-i", str(tdir / "frame_%04d.jpg"),
                "-c:v", "libx264", "-crf", "24", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart", tmp_mp4,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            if proc.returncode != 0:
                raise RuntimeError(f"ffmpeg failed ({proc.returncode}): {proc.stderr.strip()[:300]}")
        os.chmod(tmp_mp4, 0o644)
        os.replace(tmp_mp4, dest_mp4)
        return int(dest_mp4.stat().st_size)
    except Exception:
        try:
            os.unlink(tmp_mp4)
        except OSError:
            pass
        raise


def _prune_old_highlights(hdir: Path, data: dict[str, Any], retention_days: int) -> int:
    if retention_days <= 0:
        return 0
    cutoff = (datetime.datetime.now(TZ_AEST).date() - datetime.timedelta(days=retention_days)).isoformat()
    removed = 0
    for cid in list(data["clips"].keys()):
        cday = str(data["clips"][cid].get("date") or cid[:10])
        if ca.validate_day(cday) and cday < cutoff:
            data["clips"].pop(cid, None)
            for ext in (".mp4", ".jpg"):
                try:
                    (hdir / f"{cid}{ext}").unlink()
                except FileNotFoundError:
                    pass
            removed += 1
    for cid in list(data["dismissed"].keys()):
        if ca.validate_day(cid[:10]) and cid[:10] < cutoff:
            data["dismissed"].pop(cid, None)
    return removed


def scan_and_build(
    *,
    days: int = 2,
    dates: list[str] | None = None,
    hdir: str | Path | None = None,
    fps: int = DEFAULT_CLIP_FPS,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    dry_run: bool = False,
    force: bool = False,
    conn: Any = None,
    **archive_cfg: Any,
) -> dict[str, Any]:
    root = highlights_dir(hdir)
    if dates:
        target_days = [d for d in dates if ca.validate_day(d)]
    else:
        avail = ca.list_archive_days(**archive_cfg)["days"]
        target_days = [d["date"] for d in avail if d["still_count"] >= MIN_CLIP_FRAMES][: max(1, int(days))]

    close_conn = conn is None
    db = conn or open_weewx_conn()
    detected_all: list[dict[str, Any]] = []
    scanned_days: dict[str, set[str]] = {}
    built: list[str] = []
    reused: list[str] = []
    superseded: list[str] = []
    skipped_dismissed: list[str] = []
    errors: list[str] = []

    try:
        for day in target_days:
            manifest = ca.list_day_frames(day, **archive_cfg)
            if not manifest or manifest["still_count"] < MIN_CLIP_FRAMES:
                continue
            rows = fetch_day_telemetry(day, conn=db)
            if not rows:
                continue
            visuals = analyze_frames_visual(day, manifest["frames"], **archive_cfg)
            cands = detect_day_candidates(day, manifest["frames"], rows, visuals=visuals)
            scanned_days[day] = {c["id"] for c in cands}
            detected_all.extend(cands)
    finally:
        if close_conn:
            db.close()

    if dry_run:
        return {
            "dry_run": True,
            "target_days": target_days,
            "detected": [
                {k: v for k, v in c.items() if k != "filenames"} for c in detected_all
            ],
        }

    root.mkdir(parents=True, exist_ok=True)
    with _MANIFEST_LOCK:
        store = _read_manifest(root)
        now_iso = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")

        # Remove stale clips on rescanned days that were superseded by updated windows
        for cid in list(store["clips"].keys()):
            cday = str(store["clips"][cid].get("date") or cid[:10])
            if cday in scanned_days and cid not in scanned_days[cday]:
                store["clips"].pop(cid, None)
                for ext in (".mp4", ".jpg"):
                    try:
                        (root / f"{cid}{ext}").unlink()
                    except FileNotFoundError:
                        pass
                superseded.append(cid)

        for cand in detected_all:
            cid = cand["id"]
            if cid in store["dismissed"]:
                skipped_dismissed.append(cid)
                continue

            frame_paths: list[Path] = []
            by_name: dict[str, Path] = {}
            for fn in cand["filenames"]:
                p, _ = ca.resolve_still_path(cand["date"], fn, **archive_cfg)
                if p is not None:
                    frame_paths.append(p)
                    by_name[fn] = p
            if len(frame_paths) < MIN_CLIP_FRAMES:
                continue

            mp4_path = root / f"{cid}.mp4"
            poster_path = root / f"{cid}.jpg"
            prev = store["clips"].get(cid)
            unchanged = (
                not force
                and prev is not None
                and mp4_path.is_file()
                and poster_path.is_file()
                and prev.get("start_hhmm") == cand["start_hhmm"]
                and prev.get("end_hhmm") == cand["end_hhmm"]
                and prev.get("frame_count") == len(frame_paths)
                and int(prev.get("fps") or 0) == int(fps)
            )

            try:
                if unchanged:
                    size_bytes = int(mp4_path.stat().st_size)
                    reused.append(cid)
                else:
                    size_bytes = encode_highlight_clip(frame_paths, mp4_path, fps=fps)
                    poster_src = by_name.get(cand.get("poster_filename") or "") or frame_paths[int(len(frame_paths) * 0.6)]
                    ca._atomic_copy_file(poster_src, poster_path)
                    built.append(cid)
            except Exception as exc:
                errors.append(f"{cid}: {exc}")
                continue

            store["clips"][cid] = {
                "id": cid,
                "date": cand["date"],
                "kind": cand["kind"],
                "tag": cand["tag"],
                "title": cand["title"],
                "blurb": cand["blurb"],
                "score": cand["score"],
                "start_hhmm": cand["start_hhmm"],
                "end_hhmm": cand["end_hhmm"],
                "start_ts": cand["start_ts"],
                "end_ts": cand["end_ts"],
                "time_range": cand["time_range"],
                "frame_count": len(frame_paths),
                "poster_filename": cand.get("poster_filename"),
                "fps": int(fps),
                "duration_s": round(len(frame_paths) / max(1, int(fps)), 1),
                "size_bytes": size_bytes,
                "metrics": cand["metrics"],
                "created_at": (prev or {}).get("created_at") or now_iso,
                "updated_at": now_iso,
            }

        pruned = _prune_old_highlights(root, store, retention_days)
        _write_manifest(root, store)

    return {
        "dry_run": False,
        "target_days": target_days,
        "detected_count": len(detected_all),
        "built": built,
        "reused": reused,
        "superseded": superseded,
        "skipped_dismissed": skipped_dismissed,
        "pruned": pruned,
        "errors": errors,
    }


def list_highlights(
    *,
    limit: int = 3,
    hdir: str | Path | None = None,
    **archive_cfg: Any,
) -> dict[str, Any]:
    root = highlights_dir(hdir)
    store = _read_manifest(root)
    pinned_videos = ca._pinned_set(ca._cfg(**archive_cfg)["video_archive_dir"] / "pinned", ca.SAFE_VIDEO_NAME_RE)
    dismissed = store["dismissed"]

    items: list[dict[str, Any]] = []
    for cid, meta in store["clips"].items():
        if cid in dismissed:
            continue
        mp4 = root / f"{cid}.mp4"
        if not mp4.is_file():
            continue
        try:
            st = mp4.stat()
        except OSError:
            continue
        pin_vid_id = f"{cid}.mp4"
        pm = pinned_videos.get(pin_vid_id)
        item = dict(meta)
        item["size_bytes"] = int(st.st_size)
        item["mtime"] = int(st.st_mtime)
        item["video_url"] = f"/api/cam/archive/highlights/{cid}.mp4"
        item["poster_url"] = f"/api/cam/archive/highlights/{cid}.jpg" if (root / f"{cid}.jpg").is_file() else None
        item["pinned"] = pm is not None
        item["pin_id"] = pin_vid_id if pm is not None else None
        item["pin_label"] = str(pm.get("label") or "") if pm is not None else ""
        items.append(item)

    items.sort(key=lambda x: (int(x.get("end_ts") or 0), float(x.get("score") or 0.0)), reverse=True)
    lim = max(1, min(12, int(limit)))
    return {
        "clips": items[:lim],
        "total_available": len(items),
        "dismissed_count": len(dismissed),
        "updated_at": store.get("updated_at"),
    }


def dismiss_highlight(clip_id: str, *, hdir: str | Path | None = None) -> bool:
    cid = validate_clip_id(clip_id)
    if not cid:
        return False
    root = highlights_dir(hdir)
    with _MANIFEST_LOCK:
        store = _read_manifest(root)
        if cid not in store["clips"] and cid not in store["dismissed"]:
            return False
        store["clips"].pop(cid, None)
        store["dismissed"][cid] = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")
        for ext in (".mp4", ".jpg"):
            try:
                (root / f"{cid}{ext}").unlink()
            except FileNotFoundError:
                pass
        _write_manifest(root, store)
    return True


def pin_highlight(
    clip_id: str,
    *,
    label: str = "",
    tag: str = "",
    pinned_by: str = "",
    hdir: str | Path | None = None,
    **archive_cfg: Any,
) -> dict[str, Any]:
    cid = validate_clip_id(clip_id)
    if not cid:
        raise ValueError("Invalid highlight clip ID")
    src = resolve_highlight_media(cid, "video", hdir=hdir)
    if src is None:
        raise FileNotFoundError(f"Highlight clip '{cid}' not found")

    root = highlights_dir(hdir)
    clip_meta = _read_manifest(root)["clips"].get(cid, {})
    day = str(clip_meta.get("date") or cid[:10])
    default_label = f"{clip_meta.get('title', 'Highlight')} ({clip_meta.get('time_range', '')})".strip()
    clean_label = ca.sanitize_label(label or default_label)
    clean_tag = ca.sanitize_tag(tag or clip_meta.get("tag") or "other")

    pinned_dir = ca._cfg(**archive_cfg)["video_archive_dir"] / "pinned"
    pin_id = f"{cid}.mp4"
    dest = pinned_dir / pin_id
    now_iso = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")

    with ca._PIN_LOCK:
        pinned_dir.mkdir(parents=True, exist_ok=True)
        ca._atomic_copy_file(src, dest)
        meta = ca._read_pins_meta(pinned_dir)
        prev = meta.get(pin_id, {})
        meta[pin_id] = {
            "date": day,
            "source_highlight": cid,
            "label": clean_label,
            "tag": clean_tag,
            "pinned_at": prev.get("pinned_at") or now_iso,
            "updated_at": now_iso,
            "pinned_by": str(pinned_by or prev.get("pinned_by") or ""),
        }
        ca._write_pins_meta(pinned_dir, meta)

    return {
        "id": pin_id,
        "kind": "video",
        "date": day,
        "label": clean_label,
        "tag": clean_tag,
        "size_bytes": int(dest.stat().st_size),
        "url": f"/api/cam/archive/pinned/video/{pin_id}",
    }


def _cli() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Detect and build WeatherWall Suggested Clips.")
    ap.add_argument("--days", type=int, default=2, help="Recent archive days to scan (default: 2)")
    ap.add_argument("--date", action="append", dest="dates", help="Specific YYYY-MM-DD date (repeatable)")
    ap.add_argument("--fps", type=int, default=DEFAULT_CLIP_FPS, help="Output MP4 framerate (default: 3)")
    ap.add_argument("--retention-days", type=int, default=DEFAULT_RETENTION_DAYS)
    ap.add_argument("--dry-run", action="store_true", help="Detect candidates without running ffmpeg")
    ap.add_argument("--force", action="store_true", help="Rebuild existing clips even if unchanged")
    args = ap.parse_args()

    res = scan_and_build(
        days=args.days, dates=args.dates, fps=args.fps,
        retention_days=args.retention_days, dry_run=args.dry_run, force=args.force,
    )
    print(json.dumps(res, indent=2))
    return 1 if res.get("errors") else 0


if __name__ == "__main__":
    raise SystemExit(_cli())
