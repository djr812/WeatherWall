#!/usr/bin/env python3
"""AGL Solar Savers $A accounting, HK1000 telemetry, and West-roof Fronius estimator."""

from __future__ import annotations

import json
import math
import os
from bisect import bisect_left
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
SITE_LAT_DEG = -27.40
SITE_LON_DEG = 152.94
SITE_TZ_OFFSET_HR = 10.0
SAVINGS_PRIOR_CACHE_FILE = Path("/tmp/weatherwall_energy_prior_savings_cache.json")

# Stage 2 auto-learned afternoon shade profile (30-min bins 25..33 = 12:30..17:00 AEST)
SHADE_BIN_START = 25
SHADE_BIN_END = 33
SHADE_ANCHOR_START_HR = 12.25
SHADE_ANCHOR_END_HR = 17.25
SHADE_SOFT_MIN_SAMPLES = 5
SHADE_FULL_MIN_SAMPLES = 10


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
        "fronius_max_ac_w": float(os.getenv("FRONIUS_MAX_AC_W", "5000")),
        "fronius_roof_tilt_deg": float(os.getenv("FRONIUS_ROOF_TILT_DEG", "22.5")),
        "fronius_azimuth_offset_deg": float(os.getenv("FRONIUS_AZIMUTH_OFFSET_DEG", "4.0")),
        "fronius_geo_ratio_cap": float(os.getenv("FRONIUS_GEO_RATIO_CAP", "2.00")),
        "fronius_east_share": float(os.getenv("FRONIUS_EAST_SHARE", "0.5")),
        "fronius_west_share": float(os.getenv("FRONIUS_WEST_SHARE", "0.5")),
        "fronius_north_share": float(os.getenv("FRONIUS_NORTH_SHARE", "0.0")),
        "goodwe_west_share": float(os.getenv("GOODWE_WEST_SHARE", "0.5625")),
        "goodwe_north_share": float(os.getenv("GOODWE_NORTH_SHARE", "0.4375")),
        "fronius_shade_max_mult": float(os.getenv("FRONIUS_SHADE_MAX_MULT", "1.60")),
        "fronius_shade_percentile": float(os.getenv("FRONIUS_SHADE_PERCENTILE", "85.0")),
        "fronius_scale_factor": float(os.getenv("FRONIUS_SCALE_FACTOR", "1.0")),
        "house_baseload_w": float(os.getenv("HOUSE_BASELOAD_W", "450")),
    }


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    idx = (pct / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(idx))
    hi = min(len(ordered) - 1, lo + 1)
    frac = idx - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _fronius_geo_ratio(
    ts: int,
    tilt_deg: float,
    east_share: float = 0.5,
    west_share: float = 0.5,
    north_share: float = 0.0,
    azimuth_offset_deg: float = 4.0,
    goodwe_west_share: float = 9.0 / 16.0,
    goodwe_north_share: float = 7.0 / 16.0,
    max_ratio: float = 2.00,
) -> float:
    """Relative POA irradiance ratio: ABB/Fronius vs GoodWe (default 9W/7N, +4 deg CW from True North)."""
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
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

    time_offset = eqtime + 4.0 * SITE_LON_DEG - 60.0 * SITE_TZ_OFFSET_HR
    tst = local_hr * 60.0 + time_offset
    ha = math.radians((tst / 4.0) - 180.0)
    lat = math.radians(SITE_LAT_DEG)

    # Local East-North-Up (ENU) solar unit vector
    s_u = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha)
    if s_u <= 0.02:
        return 1.0
    s_e = -math.cos(decl) * math.sin(ha)
    s_n = math.cos(lat) * math.sin(decl) - math.sin(lat) * math.cos(decl) * math.cos(ha)

    tilt = math.radians(max(0.0, min(60.0, tilt_deg)))
    rot = math.radians(max(-45.0, min(45.0, azimuth_offset_deg)))
    sin_b, cos_b = math.sin(tilt), math.cos(tilt)
    sin_r, cos_r = math.sin(rot), math.cos(rot)

    # Rotate roof plane normals clockwise by azimuth_offset_deg from True North
    cos_north = max(0.0, (s_e * sin_r + s_n * cos_r) * sin_b + s_u * cos_b)
    cos_east = max(0.0, (s_e * cos_r - s_n * sin_r) * sin_b + s_u * cos_b)
    cos_west = max(0.0, (-s_e * cos_r + s_n * sin_r) * sin_b + s_u * cos_b)

    # 82% direct beam + 18% sky diffuse keeps dawn/dusk and cloudy ratios stable
    diffuse = 0.18 * s_u
    irrad_east = 0.82 * cos_east + diffuse
    irrad_north = 0.82 * cos_north + diffuse
    irrad_west = 0.82 * cos_west + diffuse

    total_share = east_share + west_share + north_share
    if total_share <= 0:
        e_s, w_s, n_s = 0.5, 0.5, 0.0
    else:
        e_s = east_share / total_share
        w_s = west_share / total_share
        n_s = north_share / total_share

    gw_total = goodwe_west_share + goodwe_north_share
    if gw_total <= 0:
        gw_w, gw_n = 9.0 / 16.0, 7.0 / 16.0
    else:
        gw_w = goodwe_west_share / gw_total
        gw_n = goodwe_north_share / gw_total

    irrad_fronius = e_s * irrad_east + w_s * irrad_west + n_s * irrad_north
    irrad_goodwe = gw_n * irrad_north + gw_w * irrad_west
    if irrad_goodwe <= 1e-6:
        return 1.0

    cap = max(1.0, float(max_ratio))
    return max(0.45, min(cap, irrad_fronius / irrad_goodwe))


def _shade_multiplier(ts: int, shade_profile: dict[Any, float] | None) -> float:
    """Linearly interpolate populated 30-min afternoon shade knots anchored at 12:15 and 17:15."""
    if not shade_profile:
        return 1.0
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
    hr_f = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
    if hr_f <= SHADE_ANCHOR_START_HR or hr_f >= SHADE_ANCHOR_END_HR:
        return 1.0

    knots: list[tuple[float, float]] = [(SHADE_ANCHOR_START_HR, 1.0)]
    for b_idx in range(SHADE_BIN_START, SHADE_BIN_END + 1):
        mv = shade_profile.get(b_idx)
        if mv is None:
            mv = shade_profile.get(str(b_idx))
        if mv is not None:
            knots.append(((b_idx + 0.5) * 0.5, float(mv)))
    if len(knots) == 1:
        return 1.0
    knots.append((SHADE_ANCHOR_END_HR, 1.0))

    hrs = [k[0] for k in knots]
    idx = bisect_left(hrs, hr_f)
    if idx <= 0:
        return knots[0][1]
    if idx >= len(knots):
        return knots[-1][1]
    h0, v0 = knots[idx - 1]
    h1, v1 = knots[idx]
    return v0 + ((hr_f - h0) / (h1 - h0)) * (v1 - v0)


_LUX_TO_WM2 = 126.7


def _solar_plane_cosines(
    ts: int,
    tilt_deg: float,
    azimuth_offset_deg: float = 4.0,
) -> tuple[float, float, float, float]:
    """Return (sin_elev, cos_east, cos_north, cos_west) for the rotated roof planes."""
    dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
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
    tst = local_hr * 60.0 + (eqtime + 4.0 * SITE_LON_DEG - 60.0 * SITE_TZ_OFFSET_HR)
    ha = math.radians((tst / 4.0) - 180.0)
    lat = math.radians(SITE_LAT_DEG)

    s_u = math.sin(lat) * math.sin(decl) + math.cos(lat) * math.cos(decl) * math.cos(ha)
    if s_u <= 0.0:
        return s_u, 0.0, 0.0, 0.0
    s_e = -math.cos(decl) * math.sin(ha)
    s_n = math.cos(lat) * math.sin(decl) - math.sin(lat) * math.cos(decl) * math.cos(ha)

    tilt = math.radians(max(0.0, min(60.0, tilt_deg)))
    rot = math.radians(max(-45.0, min(45.0, azimuth_offset_deg)))
    sin_b, cos_b = math.sin(tilt), math.cos(tilt)
    sin_r, cos_r = math.sin(rot), math.cos(rot)

    cos_n = max(0.0, (s_e * sin_r + s_n * cos_r) * sin_b + s_u * cos_b)
    cos_e = max(0.0, (s_e * cos_r - s_n * sin_r) * sin_b + s_u * cos_b)
    cos_w = max(0.0, (-s_e * cos_r + s_n * sin_r) * sin_b + s_u * cos_b)
    return s_u, cos_e, cos_n, cos_w


def _detect_string_shade(
    solar_latest: list[tuple[Any, ...]],
    wx_latest: tuple[Any, ...] | None,
    cfg: dict[str, float],
    cal: dict[str, Any],
    cur_shade_mult: float,
    now_ts: int,
) -> dict[str, Any]:
    """Classify live GoodWe string shading (measured) and ABB West (sun-angle est.) for UI pills."""
    if not solar_latest:
        return {"visible": False, "reason": "no_solar_data", "pills": []}

    row0 = solar_latest[0]
    ts0 = int(row0[0])
    age_sec = max(0, now_ts - ts0)
    v1, i1, p1, v2, i2, p2, ac = (float(x) if x is not None else None for x in row0[1:8])

    tilt_deg = cfg["fronius_roof_tilt_deg"]
    az_deg = cfg.get("fronius_azimuth_offset_deg", 4.0)
    su, _ce, cn, cw = _solar_plane_cosines(ts0, tilt_deg, az_deg)
    elev_deg = math.degrees(math.asin(max(-1.0, min(1.0, su))))

    if elev_deg < 10.0 or (ac or 0.0) < 80.0:
        return {
            "visible": False,
            "reason": "low_sun",
            "elev_deg": round(elev_deg, 1),
            "pills": [],
        }

    if age_sec > 900:
        return {
            "visible": False,
            "reason": "stale",
            "age_sec": age_sec,
            "elev_deg": round(elev_deg, 1),
            "pills": [],
        }

    wm2: float | None = None
    if wx_latest is not None and abs(int(wx_latest[0]) - ts0) <= 600:
        if wx_latest[1] is not None:
            wm2 = float(wx_latest[1])
        elif wx_latest[2] is not None:
            wm2 = float(wx_latest[2]) / _LUX_TO_WM2

    clear_idx = (wm2 / su) if (wm2 is not None and su > 0.10) else None
    clear_thresh = max(450.0, min(580.0, 220.0 + 12.0 * elev_deg))
    is_bright = clear_idx is not None and clear_idx >= clear_thresh
    sky = "clear" if is_bright else ("diffuse" if wm2 is not None else "unknown")

    # 10% diffuse fraction avoids clear-sky grazing-angle bias on the morning West plane
    in10 = 0.90 * cn + 0.10 * su
    iw10 = 0.90 * cw + 0.10 * su
    mod_gw = (iw10 / in10) if in10 > 1e-5 else None

    # Previous 5-min row used to confirm moderate ratio dips / high-sun overhead dips
    prev_rel1 = prev_rel2 = prev_v2 = None
    if len(solar_latest) >= 2:
        row1 = solar_latest[1]
        ts1 = int(row1[0])
        if 60 <= (ts0 - ts1) <= 660:
            pv1, pi1, _pp1, pv2, pi2, _pp2, pac = (
                float(x) if x is not None else None for x in row1[1:8]
            )
            prev_v2 = pv2
            psu, _pce, pcn, pcw = _solar_plane_cosines(ts1, tilt_deg, az_deg)
            if psu > 0.10 and (pac or 0.0) < 4850.0:
                pin10 = 0.90 * pcn + 0.10 * psu
                piw10 = 0.90 * pcw + 0.10 * psu
                pmod = (piw10 / pin10) if pin10 > 1e-5 else None
                if pmod:
                    if pcw >= 0.20 and (pi2 or 0.0) >= 1.2 and pi1 is not None:
                        prev_rel1 = (pi1 / pi2) / pmod
                    if pcn >= 0.20 and (pi1 or 0.0) >= 2.5 and pi2 is not None:
                        prev_rel2 = (pi2 / pi1) * pmod

    dt0 = datetime.fromtimestamp(ts0, BRISBANE_TZ)
    hr_f = dt0.hour + dt0.minute / 60.0
    t_str = dt0.strftime("%H:%M")
    sky_txt = f"{wm2:.0f} W/m² (clear idx {clear_idx:.0f}/{clear_thresh:.0f})" if (wm2 is not None and clear_idx is not None) else "no solar sensor"
    unclipped = (ac or 0.0) < 4850.0

    pills: list[dict[str, Any]] = []

    # 1) GoodWe West (PV1, 9 panels, hot baseline ~263V / 29.2V per panel)
    rel1 = ((i1 or 0.0) / i2) / mod_gw if (is_bright and unclipped and mod_gw and cw >= 0.20 and (i2 or 0.0) >= 1.2) else None
    pv1_detail = f"PV1 {v1 or 0:.0f}V / {i1 or 0:.1f}A ({p1 or 0:.0f}W) at {t_str} · sun {elev_deg:.0f}° · {sky_txt}"
    if v1 is not None and v1 < 210.0 and (i1 or 0.0) >= 1.5 and (p1 or 0.0) >= 100.0:
        byp = max(1, min(6, int(round((263.0 - v1) / 29.2))))
        pills.append({
            "key": "gw_west",
            "state": "bypass",
            "label": f"GW West: Shaded (~{byp}p)",
            "tone": "warn",
            "measured": True,
            "title": f"Measured bypass drop below 210V (~{byp} of 9 panels bypassed). {pv1_detail}",
        })
    elif rel1 is not None and rel1 < 0.50:
        pills.append({
            "key": "gw_west",
            "state": "deep_shade",
            "label": "GW West: Heavy shade",
            "tone": "shade-deep",
            "measured": True,
            "title": f"Measured West current at {rel1 * 100:.0f}% of clear-sky ratio vs North. {pv1_detail}",
        })
    elif rel1 is not None and rel1 < 0.75 and (prev_rel1 is not None and prev_rel1 < 0.78):
        pills.append({
            "key": "gw_west",
            "state": "partial",
            "label": "GW West: Partial shade",
            "tone": "warn",
            "measured": True,
            "title": f"Measured West current at {rel1 * 100:.0f}% of clear-sky ratio (2-sample confirmed). {pv1_detail}",
        })
    elif is_bright and hr_f >= 13.5 and unclipped and (i1 or 0.0) < 1.2 and (i2 or 0.0) < 1.2:
        pills.append({
            "key": "gw_west",
            "state": "low_sun",
            "label": "GW West: Low sun",
            "tone": "muted",
            "measured": True,
            "title": f"Both strings below 1.2A ratio floor — ratio shade check paused. {pv1_detail}",
        })
    elif is_bright:
        pills.append({
            "key": "gw_west",
            "state": "clear",
            "label": "GW West: Clear",
            "tone": "ok",
            "measured": True,
            "title": f"Measured string voltage and current match clear sky. {pv1_detail}",
        })
    else:
        pills.append({
            "key": "gw_west",
            "state": "diffuse",
            "label": "GW West: Diffuse",
            "tone": "muted",
            "measured": True,
            "title": f"Cloud / diffuse light — ratio shade check paused. {pv1_detail}",
        })

    # 2) GoodWe North (PV2, 7 panels, hot baseline ~210V / 29.8V per panel)
    rel2 = ((i2 or 0.0) / i1) * mod_gw if (is_bright and unclipped and mod_gw and cn >= 0.20 and (i1 or 0.0) >= 2.5) else None
    pv2_detail = f"PV2 {v2 or 0:.0f}V / {i2 or 0:.1f}A ({p2 or 0:.0f}W) at {t_str} · sun {elev_deg:.0f}° · {sky_txt}"
    pv2_cur_ok = v2 is not None and (i2 or 0.0) >= 0.6 and (p2 or 0.0) >= 100.0
    pv2_byp_deep = pv2_cur_ok and v2 < 168.0 and (elev_deg < 75.0 or (prev_v2 is not None and prev_v2 < 175.0))
    pv2_byp_one = pv2_cur_ok and v2 < 185.0 and elev_deg < 55.0 and (prev_v2 is not None and prev_v2 < 194.0)
    pv2_byp_cool = (
        pv2_cur_ok
        and is_bright
        and hr_f >= 14.0
        and elev_deg < 28.0
        and v2 < 194.0
        and (prev_v2 is not None and prev_v2 < 194.0)
    )
    pv2_byp_ok = pv2_byp_deep or pv2_byp_one or pv2_byp_cool
    if pv2_byp_ok:
        cool_only = pv2_byp_cool and not (pv2_byp_deep or pv2_byp_one)
        base_v2 = 225.0 if cool_only else 212.0
        byp2 = max(1, min(5, int(round((base_v2 - v2) / 30.0))))
        base_lbl = "~225V cool baseline" if cool_only else "~212V baseline"
        pills.append({
            "key": "gw_north",
            "state": "bypass",
            "label": f"GW North: Shaded (~{byp2}p)",
            "tone": "warn",
            "measured": True,
            "title": f"Measured bypass drop ({v2:.0f}V vs {base_lbl}; ~{byp2} of 7 panels bypassed). {pv2_detail}",
        })
    elif rel2 is not None and rel2 < 0.75 and (prev_rel2 is not None and prev_rel2 < 0.78):
        pills.append({
            "key": "gw_north",
            "state": "partial",
            "label": "GW North: Partial shade",
            "tone": "warn",
            "measured": True,
            "title": f"Measured North current at {rel2 * 100:.0f}% of clear-sky ratio (2-sample confirmed). {pv2_detail}",
        })
    elif is_bright and hr_f >= 13.5 and unclipped and ((i2 or 0.0) < 1.2 or cn < 0.20):
        pills.append({
            "key": "gw_north",
            "state": "low_sun",
            "label": "GW North: Low sun",
            "tone": "muted",
            "measured": True,
            "title": f"Low late-afternoon sun on North pitch (cosN {cn:.2f}, {i2 or 0:.1f}A) — clear check paused. {pv2_detail}",
        })
    elif is_bright:
        pills.append({
            "key": "gw_north",
            "state": "clear",
            "label": "GW North: Clear",
            "tone": "ok",
            "measured": True,
            "title": f"Measured string voltage and current match clear sky. {pv2_detail}",
        })
    else:
        pills.append({
            "key": "gw_north",
            "state": "diffuse",
            "label": "GW North: Diffuse",
            "tone": "muted",
            "measured": True,
            "title": f"Cloud / diffuse light — ratio shade check paused. {pv2_detail}",
        })

    # 3) ABB / Fronius West (DC1, 8 panels — inferred from sun elevation; no live DC telemetry)
    if is_bright and hr_f >= 13.5 and elev_deg <= 52.0:
        pills.append({
            "key": "abb_west",
            "state": "likely_shade_est",
            "label": "ABB West: Likely shade (est.)",
            "tone": "warn",
            "measured": False,
            "title": f"Estimated from sun angle ({elev_deg:.1f}° ≤ 52° PM; clear at 13:31/64°, ~3p bypassed at 14:46/48°). No live ABB DC telemetry.",
        })
    elif is_bright:
        pills.append({
            "key": "abb_west",
            "state": "clear_est",
            "label": "ABB West: Clear (est.)",
            "tone": "ok",
            "measured": False,
            "title": f"Estimated clear from sun angle ({elev_deg:.1f}°). No live ABB DC telemetry.",
        })
    else:
        pills.append({
            "key": "abb_west",
            "state": "diffuse_est",
            "label": "ABB West: Diffuse (est.)",
            "tone": "muted",
            "measured": False,
            "title": f"Cloud / diffuse sky ({sky_txt}). No live ABB DC telemetry.",
        })

    # 4) Active Stage 2 estimator afternoon boost pill
    if cur_shade_mult > 1.015:
        pills.append({
            "key": "shade_boost",
            "state": "active",
            "label": f"Stage 2 boost {cur_shade_mult:.2f}×",
            "tone": "dc",
            "measured": True,
            "title": f"Auto-learned afternoon multiplier active ({cal.get('shade_source', 'auto')}).",
        })

    return {
        "visible": True,
        "updated_at": t_str,
        "age_sec": age_sec,
        "elev_deg": round(elev_deg, 1),
        "sky": sky,
        "wm2": int(round(wm2)) if wm2 is not None else None,
        "clear_idx": int(round(clear_idx)) if clear_idx is not None else None,
        "pills": pills,
    }


def _calibrate_estimator(all_rows: list[tuple], cfg: dict[str, float]) -> dict[str, Any]:
    """Auto-calibrate overnight baseload, unshaded morning scale factor, and 30-min afternoon shade profile."""
    tilt_deg = cfg["fronius_roof_tilt_deg"]
    az_offset_deg = cfg.get("fronius_azimuth_offset_deg", 4.0)
    geo_cap = cfg.get("fronius_geo_ratio_cap", 2.00)
    e_share = cfg["fronius_east_share"]
    w_share = cfg["fronius_west_share"]
    n_share = cfg["fronius_north_share"]
    gw_w_share = cfg.get("goodwe_west_share", 9.0 / 16.0)
    gw_n_share = cfg.get("goodwe_north_share", 7.0 / 16.0)
    shade_max_mult = cfg.get("fronius_shade_max_mult", 1.60)
    shade_pct = cfg.get("fronius_shade_percentile", 85.0)
    night_loads: list[float] = []

    for ts, gen_w, grid_w, *_rest in all_rows:
        g = gen_w or 0
        gr = grid_w or 0
        if g <= 20 and gr < 0:
            hr = datetime.fromtimestamp(ts, BRISBANE_TZ).hour
            if hr >= 23 or hr <= 4:
                night_loads.append(float(abs(gr)))

    if len(night_loads) >= 15:
        baseload_w = int(round(max(100.0, min(2500.0, _percentile(night_loads, 25.0)))))
        baseload_src = f"auto ({len(night_loads)} night samples)"
    else:
        baseload_w = int(round(cfg["house_baseload_w"]))
        baseload_src = "default (.env)"

    # Stage 2: unshaded morning calibration (08:00-12:15 AEST, GoodWe 1.5-4.7 kW) + afternoon shade bins (12:30-17:00)
    morning_samples: list[float] = []
    broad_samples: list[float] = []
    shade_buckets: dict[int, list[float]] = defaultdict(list)

    for ts, gen_w, grid_w, *_rest in all_rows:
        g = gen_w or 0
        gr = grid_w or 0
        if 500 <= g <= 4700 and gr > 0:
            implied_fronius = (gr + baseload_w) - g
            if implied_fronius <= 0:
                continue
            dt = datetime.fromtimestamp(ts, BRISBANE_TZ)
            geo_r = _fronius_geo_ratio(
                ts,
                tilt_deg,
                e_share,
                w_share,
                n_share,
                az_offset_deg,
                gw_w_share,
                gw_n_share,
                geo_cap,
            )
            sample_scale = implied_fronius / (g * geo_r)
            hr_f = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
            if g >= 600 and 0.35 <= sample_scale <= 1.45:
                broad_samples.append(sample_scale)
                if 8.0 <= hr_f <= 12.25 and g >= 1500:
                    morning_samples.append(sample_scale)
            b_idx = dt.hour * 2 + (1 if dt.minute >= 30 else 0)
            if SHADE_BIN_START <= b_idx <= SHADE_BIN_END and 0.35 <= sample_scale <= 2.20:
                shade_buckets[b_idx].append(sample_scale)

    if len(morning_samples) >= 15:
        scale_factor = round(max(0.65, min(1.25, _percentile(morning_samples, 85.0))), 3)
        cal_src = f"auto ({len(morning_samples)} morning samples)"
    elif len(broad_samples) >= 15:
        scale_factor = round(max(0.65, min(1.25, _percentile(broad_samples, 85.0))), 3)
        cal_src = f"auto ({len(broad_samples)} quiet samples)"
    else:
        scale_factor = round(cfg["fronius_scale_factor"], 3)
        cal_src = "default (.env)"

    shade_profile: dict[int, float] = {}
    shade_sample_total = 0
    for b_idx in range(SHADE_BIN_START, SHADE_BIN_END + 1):
        vals = shade_buckets.get(b_idx)
        n = len(vals) if vals else 0
        if n >= SHADE_SOFT_MIN_SAMPLES and scale_factor > 0:
            pv = _percentile(vals, shade_pct)
            raw_m = pv / scale_factor
            clamped = max(1.0, min(shade_max_mult, raw_m))
            weight = 1.0 if n >= SHADE_FULL_MIN_SAMPLES else (n / float(SHADE_FULL_MIN_SAMPLES))
            shade_profile[b_idx] = round(1.0 + weight * (clamped - 1.0), 4)
            shade_sample_total += n

    gw_tot = gw_w_share + gw_n_share
    gw_w_pct = int(round((gw_w_share / gw_tot) * 100)) if gw_tot > 0 else 56
    gw_n_pct = 100 - gw_w_pct

    return {
        "fronius_max_ac_w": int(round(cfg["fronius_max_ac_w"])),
        "roof_tilt_deg": round(tilt_deg, 1),
        "azimuth_offset_deg": round(az_offset_deg, 1),
        "geo_ratio_cap": round(geo_cap, 2),
        "fronius_orientation": f"E {int(round(e_share * 100))}% / W {int(round(w_share * 100))}% / N {int(round(n_share * 100))}%",
        "goodwe_orientation": f"W {gw_w_pct}% / N {gw_n_pct}%",
        "baseload_w": baseload_w,
        "baseload_source": baseload_src,
        "scale_factor": scale_factor,
        "calibration_source": cal_src,
        "shade_profile": shade_profile,
        "shade_bins_populated": len(shade_profile),
        "shade_source": (
            f"auto p{int(round(shade_pct))} ({len(shade_profile)}/9 bins, {shade_sample_total} samples)"
            if shade_profile
            else "none (insufficient afternoon exports)"
        ),
    }


def _estimate_point(
    ts: int,
    gen_w: int,
    grid_w: int,
    cal: dict[str, Any],
    cfg: dict[str, float],
) -> dict[str, Any]:
    max_w = cfg["fronius_max_ac_w"]
    geo_r = _fronius_geo_ratio(
        ts,
        cfg["fronius_roof_tilt_deg"],
        cfg["fronius_east_share"],
        cfg["fronius_west_share"],
        cfg["fronius_north_share"],
        cfg.get("fronius_azimuth_offset_deg", 4.0),
        cfg.get("goodwe_west_share", 9.0 / 16.0),
        cfg.get("goodwe_north_share", 7.0 / 16.0),
        cfg.get("fronius_geo_ratio_cap", 2.00),
    )
    fronius_min_w = max(0, grid_w - gen_w)

    if gen_w < 25 and fronius_min_w == 0:
        shade_mult = 1.0
        fronius_est_w = 0
        total_solar_w = max(0, gen_w)
        house_load_w = max(0, total_solar_w - grid_w)
        house_load_exact = gen_w <= 10
    else:
        shade_mult = _shade_multiplier(ts, cal.get("shade_profile"))
        model_w = gen_w * geo_r * cal["scale_factor"] * shade_mult
        baseload_floor_w = max(0, grid_w - gen_w + cal["baseload_w"]) if grid_w > 0 else 0
        floor_w = max(fronius_min_w, baseload_floor_w)
        ceiling_w = max(max_w, float(fronius_min_w))
        fronius_est_w = int(round(min(ceiling_w, max(model_w, float(floor_w)))))
        total_solar_w = gen_w + fronius_est_w
        house_load_w = max(0, total_solar_w - grid_w)
        house_load_exact = False

    return {
        "geo_ratio": round(geo_r, 3),
        "shade_mult": round(shade_mult, 3),
        "fronius_min_w": fronius_min_w,
        "fronius_est_w": fronius_est_w,
        "total_solar_est_w": total_solar_w,
        "house_load_est_w": house_load_w,
        "house_load_exact": house_load_exact,
    }


def _calc_day_money(
    export_kwh: float,
    import_kwh: float,
    self_use_min_kwh: float,
    self_use_est_kwh: float,
    cfg: dict[str, float],
) -> dict[str, float]:
    exp = max(0.0, export_kwh)
    imp = max(0.0, import_kwh)
    self_min = max(0.0, self_use_min_kwh)
    self_est = max(self_min, self_use_est_kwh)

    tier1_cap = cfg["fit_tier1_kwh_day"]
    tier1_kwh = min(exp, tier1_cap)
    tier2_kwh = max(0.0, exp - tier1_cap)

    export_aud = round(
        (tier1_kwh * cfg["fit_tier1_rate_c"] + tier2_kwh * cfg["fit_tier2_rate_c"]) / 100.0,
        2,
    )
    import_aud = round((imp * cfg["usage_rate_c"]) / 100.0, 2)
    supply_aud = round(cfg["supply_charge_c"] / 100.0, 2)
    self_use_min_aud = round((self_min * cfg["usage_rate_c"]) / 100.0, 2)
    self_use_est_aud = round((self_est * cfg["usage_rate_c"]) / 100.0, 2)
    net_bill_aud = round(import_aud + supply_aud - export_aud, 2)

    solar_savings_est_aud = round(self_use_est_aud + export_aud, 2)
    solar_savings_min_aud = round(self_use_min_aud + export_aud, 2)
    no_solar_bill_aud = round(net_bill_aud + solar_savings_est_aud, 2)
    bill_reduction_pct = (
        round((solar_savings_est_aud / no_solar_bill_aud) * 100.0, 1)
        if no_solar_bill_aud > 0
        else 0.0
    )

    return {
        "export_kwh": round(exp, 2),
        "import_kwh": round(imp, 2),
        "tier1_export_kwh": round(tier1_kwh, 2),
        "tier2_export_kwh": round(tier2_kwh, 2),
        "tier1_remaining_kwh": round(max(0.0, tier1_cap - tier1_kwh), 2),
        "tier1_pct": round((tier1_kwh / tier1_cap) * 100.0, 1) if tier1_cap > 0 else 0.0,
        "export_aud": export_aud,
        "import_aud": import_aud,
        "supply_aud": supply_aud,
        "self_use_min_kwh": round(self_min, 2),
        "self_use_min_aud": self_use_min_aud,
        "self_use_est_kwh": round(self_est, 2),
        "self_use_est_aud": self_use_est_aud,
        "net_bill_aud": net_bill_aud,
        "no_solar_bill_aud": no_solar_bill_aud,
        "solar_savings_est_aud": solar_savings_est_aud,
        "solar_savings_min_aud": solar_savings_min_aud,
        "bill_reduction_pct": bill_reduction_pct,
    }


def _get_prior_cumulative_savings(
    today_start_ts: int,
    today_str: str,
    cal: dict[str, Any],
    cfg: dict[str, float],
) -> dict[str, Any]:
    """Sum completed prior days across all of meter_archive, cached once per day."""
    shade_prof = cal.get("shade_profile") or {}
    shade_sig = [
        [int(k), round(float(v), 2)]
        for k, v in sorted(shade_prof.items(), key=lambda kv: int(kv[0]))
        if v is not None
    ]
    tariff_sig = [
        "s2",
        cfg["usage_rate_c"],
        cfg["supply_charge_c"],
        cfg["fit_tier1_rate_c"],
        cfg["fit_tier1_kwh_day"],
        cfg["fit_tier2_rate_c"],
        round(float(cal.get("scale_factor", 1.0)), 3),
        round(float(cfg["fronius_roof_tilt_deg"]), 1),
        round(float(cfg.get("fronius_azimuth_offset_deg", 4.0)), 1),
        round(float(cfg.get("fronius_geo_ratio_cap", 2.00)), 2),
        round(float(cfg.get("goodwe_west_share", 9.0 / 16.0)), 4),
        shade_sig,
    ]

    if SAVINGS_PRIOR_CACHE_FILE.is_file():
        try:
            cached = json.loads(SAVINGS_PRIOR_CACHE_FILE.read_text(encoding="utf-8"))
            if (
                cached.get("before_date") == today_str
                and cached.get("tariff_sig") == tariff_sig
            ):
                return cached
        except (OSError, ValueError):
            pass

    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT dateTime, gen_w, grid_export_w,
                   e_export_total_kwh, e_import_total_kwh
            FROM meter_archive
            WHERE dateTime < %s
            ORDER BY dateTime ASC
            """,
            (today_start_ts,),
        )
        prior_rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    prior_daily: dict[str, dict[str, float]] = defaultdict(
        lambda: {"exp": 0.0, "imp": 0.0, "self_min": 0.0, "self_est": 0.0}
    )

    prev = None
    for row in prior_rows:
        ts, gen_w, grid_w, e_exp, e_imp = row
        day_key = datetime.fromtimestamp(ts, BRISBANE_TZ).date().isoformat()
        _ = prior_daily[day_key]

        if prev is not None:
            p_ts, _p_gen, _p_grid, p_ee, p_ei = prev
            dt_sec = ts - p_ts
            if e_exp is not None and p_ee is not None:
                d_exp = e_exp - p_ee
                if 0.0 <= d_exp <= 50.0:
                    prior_daily[day_key]["exp"] += d_exp
            if e_imp is not None and p_ei is not None:
                d_imp = e_imp - p_ei
                if 0.0 <= d_imp <= 50.0:
                    prior_daily[day_key]["imp"] += d_imp
            if 1 <= dt_sec <= 600 and gen_w is not None and grid_w is not None:
                dt_hr = dt_sec / 3600.0
                self_min_w = max(0, gen_w - max(0, grid_w))
                prior_daily[day_key]["self_min"] += (self_min_w * dt_hr) / 1000.0
                est = _estimate_point(ts, gen_w, grid_w, cal, cfg)
                self_est_w = max(0, est["total_solar_est_w"] - max(0, grid_w))
                prior_daily[day_key]["self_est"] += (self_est_w * dt_hr) / 1000.0
        prev = row

    totals = {
        "before_date": today_str,
        "tariff_sig": tariff_sig,
        "first_date": min(prior_daily.keys()) if prior_daily else None,
        "days_logged": len(prior_daily),
        "export_kwh": 0.0,
        "import_kwh": 0.0,
        "self_use_est_kwh": 0.0,
        "self_use_min_kwh": 0.0,
        "export_aud": 0.0,
        "import_aud": 0.0,
        "supply_aud": 0.0,
        "self_use_est_aud": 0.0,
        "self_use_min_aud": 0.0,
        "actual_bill_aud": 0.0,
    }

    for day_key in sorted(prior_daily.keys()):
        acc = prior_daily[day_key]
        m = _calc_day_money(acc["exp"], acc["imp"], acc["self_min"], acc["self_est"], cfg)
        totals["export_kwh"] += m["export_kwh"]
        totals["import_kwh"] += m["import_kwh"]
        totals["self_use_est_kwh"] += m["self_use_est_kwh"]
        totals["self_use_min_kwh"] += m["self_use_min_kwh"]
        totals["export_aud"] += m["export_aud"]
        totals["import_aud"] += m["import_aud"]
        totals["supply_aud"] += m["supply_aud"]
        totals["self_use_est_aud"] += m["self_use_est_aud"]
        totals["self_use_min_aud"] += m["self_use_min_aud"]
        totals["actual_bill_aud"] += m["net_bill_aud"]

    for key in (
        "export_kwh", "import_kwh", "self_use_est_kwh", "self_use_min_kwh",
        "export_aud", "import_aud", "supply_aud",
        "self_use_est_aud", "self_use_min_aud", "actual_bill_aud",
    ):
        totals[key] = round(totals[key], 2)

    try:
        SAVINGS_PRIOR_CACHE_FILE.write_text(json.dumps(totals), encoding="utf-8")
    except OSError:
        pass

    return totals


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

    solar_latest: list[tuple[Any, ...]] = []
    wx_latest: tuple[Any, ...] | None = None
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
        try:
            cur.execute(
                """
                SELECT dateTime, vpv1_v, ipv1_a, ppv1_w, vpv2_v, ipv2_a, ppv2_w, ac_w
                FROM solar_archive
                ORDER BY dateTime DESC
                LIMIT 2
                """
            )
            solar_latest = list(cur.fetchall() or [])
        except Exception:
            solar_latest = []
        if solar_latest:
            try:
                t_ref = int(solar_latest[0][0])
                cur.execute(
                    """
                    SELECT dateTime, radiation, luminosity
                    FROM archive
                    WHERE dateTime BETWEEN %s AND %s
                      AND (radiation IS NOT NULL OR luminosity IS NOT NULL)
                    ORDER BY ABS(dateTime - %s) ASC
                    LIMIT 1
                    """,
                    (t_ref - 600, t_ref + 600, t_ref),
                )
                wx_latest = cur.fetchone()
            except Exception:
                wx_latest = None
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

    cal = _calibrate_estimator(all_rows, cfg)

    daily_acc: dict[str, dict[str, float]] = defaultdict(
        lambda: {
            "exp": 0.0,
            "imp": 0.0,
            "gen": 0.0,
            "self_min": 0.0,
            "self_est": 0.0,
            "fronius_est": 0.0,
            "total_solar_est": 0.0,
            "house_load_est": 0.0,
            "samples": 0,
        }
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
                dt_hr = dt_sec / 3600.0
                self_min_w = max(0, gen_w - max(0, grid_w))
                daily_acc[day_key]["self_min"] += (self_min_w * dt_hr) / 1000.0

                est = _estimate_point(ts, gen_w, grid_w, cal, cfg)
                self_est_w = max(0, est["total_solar_est_w"] - max(0, grid_w))
                daily_acc[day_key]["fronius_est"] += (est["fronius_est_w"] * dt_hr) / 1000.0
                daily_acc[day_key]["total_solar_est"] += (est["total_solar_est_w"] * dt_hr) / 1000.0
                daily_acc[day_key]["house_load_est"] += (est["house_load_est_w"] * dt_hr) / 1000.0
                daily_acc[day_key]["self_est"] += (self_est_w * dt_hr) / 1000.0
        prev = row

    if today_str not in daily_acc:
        daily_acc[today_str] = {
            "exp": 0.0,
            "imp": 0.0,
            "gen": 0.0,
            "self_min": 0.0,
            "self_est": 0.0,
            "fronius_est": 0.0,
            "total_solar_est": 0.0,
            "house_load_est": 0.0,
            "samples": 0,
        }

    daily_ledger = []
    for day_key in sorted(daily_acc.keys(), reverse=True):
        acc = daily_acc[day_key]
        money = _calc_day_money(acc["exp"], acc["imp"], acc["self_min"], acc["self_est"], cfg)
        daily_ledger.append(
            {
                "date": day_key,
                "goodwe_gen_kwh": round(acc["gen"], 2),
                "fronius_est_kwh": round(acc["fronius_est"], 2),
                "total_solar_est_kwh": round(acc["total_solar_est"], 2),
                "house_load_est_kwh": round(acc["house_load_est"], 2),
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
        "self_use_est_kwh": round(sum(d["self_use_est_kwh"] for d in mtd_days), 2),
        "self_use_est_aud": round(sum(d["self_use_est_aud"] for d in mtd_days), 2),
        "fronius_est_kwh": round(sum(d["fronius_est_kwh"] for d in mtd_days), 2),
        "total_solar_est_kwh": round(sum(d["total_solar_est_kwh"] for d in mtd_days), 2),
        "house_load_est_kwh": round(sum(d["house_load_est_kwh"] for d in mtd_days), 2),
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
    cur_est = _estimate_point(last_ts, gen_val, grid_val, cal, cfg)
    cal["current_geo_ratio"] = cur_est["geo_ratio"]
    cal["current_shade_mult"] = cur_est["shade_mult"]

    if is_stale:
        status = {
            "state": "crit",
            "badge": "Meter Stale",
            "detail": health_msg,
            "is_deficit": False,
            "is_stale": True,
        }
    elif grid_val >= 200:
        in_tier1 = today_summary["tier1_remaining_kwh"] > 0
        rate_c = cfg["fit_tier1_rate_c"] if in_tier1 else cfg["fit_tier2_rate_c"]
        tier_lbl = f"T1 {rate_c:g}c" if in_tier1 else f"T2 {rate_c:g}c"
        earn_c_hr = (grid_val / 1000.0) * rate_c
        status = {
            "state": "ok",
            "badge": "Exporting Surplus",
            "detail": f"+{grid_val / 1000.0:.2f} kW headroom · Earning {earn_c_hr:.1f} c/hr ({tier_lbl})",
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

    buckets: dict[int, list[tuple[int, int, int, int, int]]] = defaultdict(list)
    for r in series_rows:
        r_ts = r[0]
        r_gen = r[1] or 0
        r_grid = r[2] or 0
        r_est = _estimate_point(r_ts, r_gen, r_grid, cal, cfg)
        b_ts = (r_ts // bucket_sec) * bucket_sec
        buckets[b_ts].append(
            (
                r_gen,
                r_grid,
                r_est["fronius_est_w"],
                r_est["total_solar_est_w"],
                r_est["house_load_est_w"],
            )
        )

    include_day = range_key == "7d"
    labels, gen_kw, grid_kw, export_kw, import_kw = [], [], [], [], []
    fronius_est_kw, total_solar_est_kw, house_load_est_kw = [], [], []
    for b_ts in sorted(buckets.keys()):
        pts = buckets[b_ts]
        n = len(pts)
        avg_gen = sum(p[0] for p in pts) / n / 1000.0
        avg_grid = sum(p[1] for p in pts) / n / 1000.0
        avg_fr = sum(p[2] for p in pts) / n / 1000.0
        avg_tot = sum(p[3] for p in pts) / n / 1000.0
        avg_load = sum(p[4] for p in pts) / n / 1000.0

        labels.append(_fmt_time(b_ts, include_day=include_day))
        gen_kw.append(round(avg_gen, 2))
        grid_kw.append(round(avg_grid, 2))
        export_kw.append(round(max(0.0, avg_grid), 2))
        import_kw.append(round(min(0.0, avg_grid), 2))
        fronius_est_kw.append(round(avg_fr, 2))
        total_solar_est_kw.append(round(avg_tot, 2))
        house_load_est_kw.append(round(avg_load, 2))

    prior_sav = _get_prior_cumulative_savings(
        int(today_start_dt.timestamp()), today_str, cal, cfg
    )
    today_has_data = today_summary["samples"] > 0
    cum_days = int(prior_sav["days_logged"]) + (1 if today_has_data else 0)
    first_date = prior_sav["first_date"] or today_str
    since_label = datetime.strptime(first_date, "%Y-%m-%d").strftime("%d %b %Y").lstrip("0")

    cum_exp_kwh = round(prior_sav["export_kwh"] + today_summary["export_kwh"], 2)
    cum_imp_kwh = round(prior_sav["import_kwh"] + today_summary["import_kwh"], 2)
    cum_self_est_kwh = round(prior_sav["self_use_est_kwh"] + today_summary["self_use_est_kwh"], 2)
    cum_exp_aud = round(prior_sav["export_aud"] + today_summary["export_aud"], 2)
    cum_self_est_aud = round(prior_sav["self_use_est_aud"] + today_summary["self_use_est_aud"], 2)
    cum_self_min_aud = round(prior_sav["self_use_min_aud"] + today_summary["self_use_min_aud"], 2)
    cum_actual_bill_aud = round(prior_sav["actual_bill_aud"] + today_summary["net_bill_aud"], 2)
    cum_saved_aud = round(cum_self_est_aud + cum_exp_aud, 2)
    cum_min_saved_aud = round(cum_self_min_aud + cum_exp_aud, 2)
    cum_no_solar_aud = round(cum_actual_bill_aud + cum_saved_aud, 2)
    cum_reduction_pct = (
        round((cum_saved_aud / cum_no_solar_aud) * 100.0, 1)
        if cum_no_solar_aud > 0
        else 0.0
    )

    savings = {
        "today": {
            "total_saved_aud": today_summary["solar_savings_est_aud"],
            "min_saved_aud": today_summary["solar_savings_min_aud"],
            "self_use_aud": today_summary["self_use_est_aud"],
            "self_use_kwh": today_summary["self_use_est_kwh"],
            "export_aud": today_summary["export_aud"],
            "export_kwh": today_summary["export_kwh"],
            "no_solar_bill_aud": today_summary["no_solar_bill_aud"],
            "actual_bill_aud": today_summary["net_bill_aud"],
            "bill_reduction_pct": today_summary["bill_reduction_pct"],
        },
        "cumulative": {
            "since_date": first_date,
            "since_label": since_label,
            "days_logged": cum_days,
            "total_saved_aud": cum_saved_aud,
            "min_saved_aud": cum_min_saved_aud,
            "avg_daily_saved_aud": round(cum_saved_aud / max(1, cum_days), 2),
            "self_use_aud": cum_self_est_aud,
            "self_use_kwh": cum_self_est_kwh,
            "export_aud": cum_exp_aud,
            "export_kwh": cum_exp_kwh,
            "import_kwh": cum_imp_kwh,
            "no_solar_bill_aud": cum_no_solar_aud,
            "actual_bill_aud": cum_actual_bill_aud,
            "bill_reduction_pct": cum_reduction_pct,
        },
    }

    return {
        "available": True,
        "range": range_key,
        "updated_at": _fmt_time(last_pkt_ts),
        "age_sec": max(db_age_sec, packet_age_sec),
        "tariff": cfg,
        "estimator": cal,
        "health": health,
        "status": status,
        "current": {
            "goodwe_gen_w": gen_val,
            "goodwe_gen_kw": round(gen_val / 1000.0, 2),
            "grid_export_w": grid_val,
            "grid_export_kw": round(grid_val / 1000.0, 2),
            "exporting": grid_val >= 0,
            "fronius_min_w": cur_est["fronius_min_w"],
            "fronius_min_kw": round(cur_est["fronius_min_w"] / 1000.0, 2),
            "fronius_est_w": cur_est["fronius_est_w"],
            "fronius_est_kw": round(cur_est["fronius_est_w"] / 1000.0, 2),
            "total_solar_est_w": cur_est["total_solar_est_w"],
            "total_solar_est_kw": round(cur_est["total_solar_est_w"] / 1000.0, 2),
            "house_load_est_w": cur_est["house_load_est_w"],
            "house_load_est_kw": round(cur_est["house_load_est_w"] / 1000.0, 2),
            "house_load_exact": cur_est["house_load_exact"],
        },
        "today": today_summary,
        "month": mtd_summary,
        "savings": savings,
        "deficit_windows": deficit_windows,
        "daily_ledger": daily_ledger[:14],
        "series": {
            "labels": labels,
            "goodwe_kw": gen_kw,
            "grid_kw": grid_kw,
            "export_kw": export_kw,
            "import_kw": import_kw,
            "fronius_est_kw": fronius_est_kw,
            "total_solar_est_kw": total_solar_est_kw,
            "house_load_est_kw": house_load_est_kw,
        },
        "string_shade": _detect_string_shade(
            solar_latest,
            wx_latest,
            cfg,
            cal,
            float(cur_est.get("shade_mult", 1.0)),
            now_ts,
        ),
        "note": (
            "Export earnings, import cost, and A/C deficit alerts are exact from HK1000 switchboard counters. "
            "Fronius (~5 kW East & West) and House Load figures are solar-geometry estimates calibrated from quiet morning exports "
            "with an auto-learned afternoon shade profile (House Load is exact after sunset)."
        ),
    }


def _calc_agl_bill_lines(
    import_kwh: float,
    export_kwh: float,
    billing_days: int,
    cfg: dict[str, float],
) -> dict[str, Any]:
    """Mirror AGL Solar Savers invoice layout: ex-GST charges, GST-free FiT credits, 10% GST on charges."""
    imp = max(0.0, float(import_kwh))
    exp = max(0.0, float(export_kwh))
    days = max(1, int(billing_days))

    usage_rate_ex_gst = round((cfg["usage_rate_c"] / 100.0) / 1.1, 4)
    supply_rate_ex_gst = round((cfg["supply_charge_c"] / 100.0) / 1.1, 4)
    fit_t1_rate = round(cfg["fit_tier1_rate_c"] / 100.0, 4)
    fit_t2_rate = round(cfg["fit_tier2_rate_c"] / 100.0, 4)

    tier1_cap_kwh = round(days * cfg["fit_tier1_kwh_day"], 3)
    tier1_kwh = min(exp, tier1_cap_kwh)
    tier2_kwh = max(0.0, exp - tier1_cap_kwh)

    usage_ex_gst = round(imp * usage_rate_ex_gst, 2)
    supply_ex_gst = round(days * supply_rate_ex_gst, 2)
    total_charges_ex_gst = round(usage_ex_gst + supply_ex_gst, 2)

    tier1_credit = round(tier1_kwh * fit_t1_rate, 2)
    tier2_credit = round(tier2_kwh * fit_t2_rate, 2)
    total_credits = round(tier1_credit + tier2_credit, 2)

    net_ex_gst = round(total_charges_ex_gst - total_credits, 2)
    gst_aud = round(total_charges_ex_gst * 0.10, 2)
    total_incl_gst = round(net_ex_gst + gst_aud, 2)

    return {
        "import_kwh": round(imp, 3),
        "export_kwh": round(exp, 3),
        "usage_rate_ex_gst": usage_rate_ex_gst,
        "supply_rate_ex_gst": supply_rate_ex_gst,
        "fit_tier1_rate": fit_t1_rate,
        "fit_tier2_rate": fit_t2_rate,
        "tier1_cap_kwh": tier1_cap_kwh,
        "tier1_export_kwh": round(tier1_kwh, 3),
        "tier2_export_kwh": round(tier2_kwh, 3),
        "usage_ex_gst_aud": usage_ex_gst,
        "supply_ex_gst_aud": supply_ex_gst,
        "total_charges_ex_gst_aud": total_charges_ex_gst,
        "tier1_credit_aud": tier1_credit,
        "tier2_credit_aud": tier2_credit,
        "total_credits_aud": total_credits,
        "net_ex_gst_aud": net_ex_gst,
        "gst_aud": gst_aud,
        "total_incl_gst_aud": total_incl_gst,
        "avg_daily_usage_kwh": round(imp / days, 2),
        "avg_daily_export_kwh": round(exp / days, 2),
    }


def get_agl_bill_report(start_date: str, end_date: str) -> dict[str, Any]:
    """Generate an AGL Solar Savers reconciliation report for an inclusive YYYY-MM-DD date range."""
    try:
        start_d = datetime.strptime(start_date.strip(), "%Y-%m-%d").date()
        end_d = datetime.strptime(end_date.strip(), "%Y-%m-%d").date()
    except (AttributeError, ValueError) as exc:
        raise ValueError("Dates must be in YYYY-MM-DD format.") from exc

    if start_d > end_d:
        raise ValueError("From date must be on or before To date.")

    billing_days = (end_d - start_d).days + 1
    if billing_days > 370:
        raise ValueError("Date range cannot exceed 370 days.")

    cfg = _agl_config()
    start_dt = datetime(start_d.year, start_d.month, start_d.day, 0, 0, 0, tzinfo=BRISBANE_TZ)
    end_excl_dt = datetime(end_d.year, end_d.month, end_d.day, 0, 0, 0, tzinfo=BRISBANE_TZ) + timedelta(days=1)
    start_ts = int(start_dt.timestamp())
    end_excl_ts = int(end_excl_dt.timestamp())

    conn = connect_db()
    try:
        cur = conn.cursor()
        cur.execute("SELECT MIN(dateTime), MAX(dateTime) FROM meter_archive")
        bounds = cur.fetchone() or (None, None)

        cur.execute(
            """
            SELECT dateTime, e_gen_total_kwh, e_export_total_kwh, e_import_total_kwh
            FROM meter_archive
            WHERE dateTime >= %s AND dateTime < %s
            ORDER BY dateTime DESC
            LIMIT 1
            """,
            (start_ts - 3600, start_ts),
        )
        anchor_row = cur.fetchone()

        cur.execute(
            """
            SELECT dateTime, e_gen_total_kwh, e_export_total_kwh, e_import_total_kwh
            FROM meter_archive
            WHERE dateTime >= %s AND dateTime < %s
            ORDER BY dateTime ASC
            """,
            (start_ts, end_excl_ts),
        )
        rows = cur.fetchall()
        cur.close()
    finally:
        conn.close()

    def _fmt_d(d_obj) -> str:
        return d_obj.strftime("%d %b %Y").lstrip("0")

    earliest_logged = (
        datetime.fromtimestamp(bounds[0], BRISBANE_TZ).date().isoformat()
        if bounds[0] is not None
        else None
    )
    latest_logged = (
        datetime.fromtimestamp(bounds[1], BRISBANE_TZ).date().isoformat()
        if bounds[1] is not None
        else None
    )

    period_info = {
        "start_date": start_d.isoformat(),
        "end_date": end_d.isoformat(),
        "label": f"{_fmt_d(start_d)} to {_fmt_d(end_d)}",
        "billing_days": billing_days,
    }

    if not rows:
        return {
            "available": False,
            "period": period_info,
            "earliest_logged": earliest_logged,
            "latest_logged": latest_logged,
            "message": (
                f"No HK1000 meter data recorded for {period_info['label']}."
                + (
                    f" Logging started on {_fmt_d(datetime.strptime(earliest_logged, '%Y-%m-%d').date())}."
                    if earliest_logged
                    else ""
                )
            ),
        }

    import_kwh = 0.0
    export_kwh = 0.0
    goodwe_gen_kwh = 0.0
    covered_sec = 0
    days_seen: set[str] = set()

    prev = anchor_row
    for idx, row in enumerate(rows):
        ts, e_gen, e_exp, e_imp = row
        days_seen.add(datetime.fromtimestamp(ts, BRISBANE_TZ).date().isoformat())

        if prev is not None:
            p_ts, p_eg, p_ee, p_ei = prev
            dt_sec = ts - p_ts
            if e_exp is not None and p_ee is not None:
                d_exp = e_exp - p_ee
                if 0.0 <= d_exp <= 50.0:
                    export_kwh += d_exp
            if e_imp is not None and p_ei is not None:
                d_imp = e_imp - p_ei
                if 0.0 <= d_imp <= 50.0:
                    import_kwh += d_imp
            if e_gen is not None and p_eg is not None:
                d_gen = e_gen - p_eg
                if 0.0 <= d_gen <= 50.0:
                    goodwe_gen_kwh += d_gen
            if 1 <= dt_sec <= 600:
                covered_sec += dt_sec
        elif idx == 0:
            covered_sec += 60

        prev = row

    expected_sec = billing_days * 86400.0
    logged_hours = round(covered_sec / 3600.0, 2)
    logged_days = round(covered_sec / 86400.0, 2)
    coverage_pct = round(min(100.0, (covered_sec / expected_sec) * 100.0), 1)
    is_partial = coverage_pct < 98.0

    measured = _calc_agl_bill_lines(import_kwh, export_kwh, billing_days, cfg)
    if is_partial and logged_days > 0:
        measured["avg_daily_usage_kwh"] = round(import_kwh / max(logged_days, 1.0 / 24.0), 2)
        measured["avg_daily_export_kwh"] = round(export_kwh / max(logged_days, 1.0 / 24.0), 2)

    projected = None
    if is_partial and covered_sec >= 3600:
        scale = expected_sec / float(covered_sec)
        projected = _calc_agl_bill_lines(
            import_kwh * scale,
            export_kwh * scale,
            billing_days,
            cfg,
        )

    first_dt = datetime.fromtimestamp(rows[0][0], BRISBANE_TZ)
    last_dt = datetime.fromtimestamp(rows[-1][0], BRISBANE_TZ)

    return {
        "available": True,
        "period": period_info,
        "coverage": {
            "sample_count": len(rows),
            "calendar_days_logged": len(days_seen),
            "logged_hours": logged_hours,
            "logged_days": logged_days,
            "coverage_pct": coverage_pct,
            "is_partial": is_partial,
            "first_sample": first_dt.strftime("%d %b %Y, %I:%M %p").lstrip("0"),
            "last_sample": last_dt.strftime("%d %b %Y, %I:%M %p").lstrip("0"),
            "earliest_logged": earliest_logged,
            "latest_logged": latest_logged,
        },
        "goodwe_gen_kwh": round(goodwe_gen_kwh, 2),
        "measured": measured,
        "projected": projected,
        "tariff": cfg,
    }


if __name__ == "__main__":
    print(json.dumps(get_home_energy_payload("today"), indent=2))
