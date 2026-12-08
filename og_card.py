"""Dynamic 1200x630 Open Graph JPEG share-card generator for WeatherWall.

Produces a compact, WhatsApp/iMessage/Discord-safe JPEG card showing live
Ferny Grove telemetry, conditional BOM warning or WH57 lightning alerts,
and the latest WittCam snapshot (with an overnight/standby sky panel fallback).
"""

from __future__ import annotations

import argparse
import datetime
import math
import os
import random
import tempfile
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageStat

TZ_AEST = datetime.timezone(datetime.timedelta(hours=10))

WIDTH = 1200
HEIGHT = 630

OG_CACHE_PATH = Path("/tmp/weatherwall_og_current_cache.jpg")
DEFAULT_OG_CACHE_TTL = 300
MAX_JPEG_BYTES = 260_000
QUALITY_STEPS: tuple[int, ...] = (85, 78, 70, 62)

FONT_BOLD_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)
FONT_REG_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)
FONT_MONO_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansMono-Bold.ttf",
)

MIN_CAM_BYTES = 2048
MIN_CAM_LUMA = 14.0
DEFAULT_CAM_MAX_AGE_MIN = 90.0

DEFAULT_SITE_TITLE = "Ferny Grove Weather"
DEFAULT_SITE_SUB = "Brisbane, QLD"
DEFAULT_SITE_HOST = "weather.djrogers.net.au"
DEFAULT_OG_TAGLINE = "Live weather station & sky cam"

COMPASS_16: tuple[str, ...] = (
    "N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
    "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW",
)


def _load_font(candidates: tuple[str, ...], size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except OSError:
                continue
    return ImageFont.load_default()


def _deg_to_compass(deg: float | int | str | None) -> str:
    if deg is None or deg == "":
        return ""
    if isinstance(deg, str):
        s = deg.strip().upper()
        if s in COMPASS_16:
            return s
        try:
            deg = float(s)
        except ValueError:
            return s[:3]
    idx = int((float(deg) % 360.0) / 22.5 + 0.5) % 16
    return COMPASS_16[idx]


def _num(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _fit_text(draw: ImageDraw.ImageDraw, text: str, font: Any, max_w: float) -> str:
    """Truncate text with an ellipsis so it stays within max_w pixels."""
    clean = " ".join(str(text or "").split())
    if not clean or draw.textlength(clean, font=font) <= max_w:
        return clean
    ell = "..."
    lo, hi = 0, len(clean)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if draw.textlength(clean[:mid].rstrip() + ell, font=font) <= max_w:
            lo = mid
        else:
            hi = mid - 1
    return (clean[:lo].rstrip() + ell) if lo > 0 else ell


def _fmt_time_12h(dt: datetime.datetime) -> str:
    hr = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    return f"{hr}:{dt.minute:02d} {ampm}"


def _fmt_updated(ts: float | int | None, now_local: datetime.datetime) -> tuple[str, bool]:
    """Return (label, is_stale) for the footer timestamp."""
    if ts is None:
        return f"{now_local.day} {now_local.strftime('%b')}  ·  {_fmt_time_12h(now_local)} AEST", False
    dt = datetime.datetime.fromtimestamp(float(ts), TZ_AEST)
    age_min = (now_local.timestamp() - float(ts)) / 60.0
    label = f"{dt.day} {dt.strftime('%b')}  ·  {_fmt_time_12h(dt)} AEST"
    return label, age_min > 25.0


def ten_minute_bucket(dt: datetime.datetime | None = None) -> str:
    """Return YYYYMMDDHHMM rounded down to the current 10-minute bucket for ?t= URLs."""
    cur = (dt or datetime.datetime.now(TZ_AEST)).astimezone(TZ_AEST)
    floored_min = (cur.minute // 10) * 10
    return cur.strftime("%Y%m%d%H") + f"{floored_min:02d}"


def format_og_meta(snapshot: dict[str, Any], now_local: datetime.datetime | None = None) -> dict[str, str]:
    """Build og:title, static tagline og:description, accessible alt text, and ?t= bucket."""
    now_dt = (now_local or datetime.datetime.now(TZ_AEST)).astimezone(TZ_AEST)
    temp = _num(snapshot.get("temp_c"))
    cond = " ".join(str(snapshot.get("condition") or "").split())
    title_parts = [DEFAULT_SITE_TITLE]
    if temp is not None:
        live_bit = f"{temp:.1f}°C"
        if cond:
            live_bit += f", {cond}"
        title_parts.append(live_bit)
    elif cond:
        title_parts.append(cond)
    og_title = " — ".join(title_parts)

    alt_bits: list[str] = []
    alert = " ".join(str(snapshot.get("alert_text") or "").split())
    if alert:
        alt_bits.append(alert[:70])
    rain = _num(snapshot.get("rain_today_mm"))
    if rain is not None:
        alt_bits.append(f"Rain {rain:.1f} mm")
    wind = _num(snapshot.get("wind_kmh"))
    gust = _num(snapshot.get("wind_gust_kmh"))
    wdir = _deg_to_compass(snapshot.get("wind_dir"))
    if wind is not None:
        wtxt = f"Wind {wind:.0f} km/h"
        if wdir and wind >= 1.0:
            wtxt += f" {wdir}"
        if gust is not None and gust >= wind + 3.0:
            wtxt += f" (gust {gust:.0f})"
        alt_bits.append(wtxt)
    hum = _num(snapshot.get("humidity_pct"))
    if hum is not None:
        alt_bits.append(f"Humidity {hum:.0f}%")
    og_image_alt = f"{og_title} — {' · '.join(alt_bits)}" if alt_bits else f"{og_title} — {DEFAULT_OG_TAGLINE}"

    return {
        "og_title": og_title,
        "og_description": DEFAULT_OG_TAGLINE,
        "og_image_alt": og_image_alt,
        "cache_bucket": ten_minute_bucket(now_dt),
    }


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _make_background() -> Image.Image:
    """Fast dark-slate vertical gradient with subtle top-left and bottom-right ambient glows."""
    bg = Image.new("RGBA", (WIDTH, HEIGHT), (11, 18, 32, 255))
    draw = ImageDraw.Draw(bg)
    top = (10, 17, 31)
    mid = (15, 24, 42)
    bot = (12, 21, 38)
    for y in range(HEIGHT):
        t = y / (HEIGHT - 1)
        if t < 0.55:
            u = t / 0.55
            c = tuple(int(top[i] + (mid[i] - top[i]) * u) for i in range(3))
        else:
            u = (t - 0.55) / 0.45
            c = tuple(int(mid[i] + (bot[i] - mid[i]) * u) for i in range(3))
        draw.line([(0, y), (WIDTH, y)], fill=(*c, 255))

    # Low-res glow upscaled smoothly (sub-millisecond)
    gw, gh = 120, 63
    glow = Image.new("RGBA", (gw, gh), (0, 0, 0, 0))
    px = glow.load()
    for y in range(gh):
        for x in range(gw):
            # Top-left sky accent
            d1 = math.hypot((x - 18) / 46.0, (y - 10) / 34.0)
            a1 = max(0.0, 1.0 - d1) ** 2 * 44.0
            # Lower-center teal accent
            d2 = math.hypot((x - 58) / 48.0, (y - 60) / 30.0)
            a2 = max(0.0, 1.0 - d2) ** 2 * 24.0
            a = min(255, int(a1 + a2))
            if a > 0:
                w1 = a1 / (a1 + a2) if (a1 + a2) > 0 else 1.0
                r = int(56 * w1 + 20 * (1.0 - w1))
                g = int(189 * w1 + 184 * (1.0 - w1))
                b = int(248 * w1 + 166 * (1.0 - w1))
                px[x, y] = (r, g, b, a)
    bg.alpha_composite(glow.resize((WIDTH, HEIGHT), Image.Resampling.BILINEAR))
    return bg


def _rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    """Anti-aliased rounded-rectangle alpha mask (2x supersampled)."""
    scale = 2
    m = Image.new("L", (w * scale, h * scale), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle((0, 0, w * scale - 1, h * scale - 1), radius=radius * scale, fill=255)
    return m.resize((w, h), Image.Resampling.LANCZOS)


def _find_latest_cam_file(
    cam_dir: str | Path | None,
    now_ts: float,
    max_age_min: float = DEFAULT_CAM_MAX_AGE_MIN,
) -> tuple[Path | None, float | None, str]:
    """Return (path, mtime, status) for the newest capture_*.jpg inside cam_dir."""
    if not cam_dir:
        return None, None, "no_dir"
    root = Path(os.path.expanduser(str(cam_dir)))
    if not root.is_dir():
        return None, None, "missing_dir"
    candidates: list[tuple[float, Path]] = []
    for p in root.glob("capture_*.jpg"):
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size >= MIN_CAM_BYTES:
            candidates.append((st.st_mtime, p))
    if not candidates:
        return None, None, "empty"
    candidates.sort(key=lambda item: item[0], reverse=True)
    mtime, newest = candidates[0]
    if max_age_min > 0 and (now_ts - mtime) > max_age_min * 60.0:
        return newest, mtime, "stale"
    return newest, mtime, "fresh"


def _build_standby_cam_panel(
    w: int,
    h: int,
    is_night: bool,
    resume_label: str | None,
    f_bold_sm: Any,
    f_reg_sm: Any,
    f_bold_md: Any,
) -> Image.Image:
    """Sleek overnight moon/starfield or daytime standby panel."""
    panel = Image.new("RGBA", (w, h), (13, 21, 38, 255))
    d = ImageDraw.Draw(panel)
    top = (8, 13, 28) if is_night else (17, 29, 51)
    bot = (20, 34, 61) if is_night else (26, 44, 74)
    for y in range(h):
        t = y / (h - 1)
        c = tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3))
        d.line([(0, y), (w, y)], fill=(*c, 255))

    # Subtle horizon hill silhouette near bottom
    hill_pts = [
        (0, h),
        (0, h - 108),
        (int(w * 0.22), h - 134),
        (int(w * 0.48), h - 116),
        (int(w * 0.74), h - 144),
        (w, h - 122),
        (w, h),
    ]
    d.polygon(hill_pts, fill=(9, 15, 29, 215))

    if is_night:
        rng = random.Random(20261209)
        for _ in range(58):
            sx = rng.randint(18, w - 18)
            sy = rng.randint(18, int(h * 0.68))
            rad = 1 if rng.random() < 0.78 else 2
            alpha = rng.randint(70, 210)
            col = (226, 232, 240, alpha) if rng.random() < 0.8 else (186, 230, 253, alpha)
            d.ellipse((sx - rad, sy - rad, sx + rad, sy + rad), fill=col)

        # Soft lunar halo
        halo = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
        hd = ImageDraw.Draw(halo)
        for r, a in ((90, 12), (66, 22), (46, 36)):
            hd.ellipse((100 - r, 100 - r, 100 + r, 100 + r), fill=(186, 230, 253, a))
        cx, cy = w // 2, int(h * 0.37)
        panel.alpha_composite(halo, (cx - 100, cy - 100))

        # Anti-aliased crescent moon (3x supersampled subtraction mask)
        ms = 240
        outer = Image.new("L", (ms, ms), 0)
        ImageDraw.Draw(outer).ellipse((24, 24, 216, 216), fill=255)
        inner = Image.new("L", (ms, ms), 0)
        ImageDraw.Draw(inner).ellipse((78, 6, 248, 176), fill=255)
        cres = ImageChops.subtract(outer, inner).resize((92, 92), Image.Resampling.LANCZOS)
        moon = Image.new("RGBA", (92, 92), (241, 245, 249, 255))
        moon.putalpha(cres)
        panel.alpha_composite(moon, (cx - 46, cy - 46))

        heading = "WITTCAM OVERNIGHT"
        sub = resume_label or "Live sky cam resumes at dawn"
        badge_dot = (148, 163, 184, 255)
        badge_txt = "OVERNIGHT PAUSE"
    else:
        # Clean minimalist vector cloud / shutter emblem
        cx, cy = w // 2, int(h * 0.38)
        d.rounded_rectangle((cx - 56, cy - 12, cx + 56, cy + 28), radius=20, fill=(56, 189, 248, 45), outline=(125, 211, 252, 160), width=2)
        d.ellipse((cx - 38, cy - 36, cx + 8, cy + 10), fill=(56, 189, 248, 45), outline=(125, 211, 252, 160), width=2)
        d.ellipse((cx - 4, cy - 26, cx + 38, cy + 14), fill=(56, 189, 248, 45), outline=(125, 211, 252, 160), width=2)
        heading = "WITTCAM STANDBY"
        sub = resume_label or "Awaiting next live sky snapshot"
        badge_dot = (251, 191, 36, 255)
        badge_txt = "STANDBY"

    hw = d.textlength(heading, font=f_bold_md)
    d.text(((w - hw) / 2, int(h * 0.56)), heading, font=f_bold_md, fill=(226, 232, 240, 235))
    sub_fit = _fit_text(d, sub, f_reg_sm, w - 48)
    sw = d.textlength(sub_fit, font=f_reg_sm)
    d.text(((w - sw) / 2, int(h * 0.56) + 32), sub_fit, font=f_reg_sm, fill=(148, 163, 184, 230))

    # Bottom caption bar
    d.ellipse((20, h - 38, 30, h - 28), fill=badge_dot)
    d.text((38, h - 42), badge_txt, font=f_bold_sm, fill=(203, 213, 225, 230))
    loc = "North-facing sky view"
    lw = d.textlength(loc, font=f_reg_sm)
    d.text((w - lw - 20, h - 42), loc, font=f_reg_sm, fill=(148, 163, 184, 210))
    return panel


def _build_cam_panel(
    w: int,
    h: int,
    cam_dir: str | Path | None,
    now_local: datetime.datetime,
    is_night: bool,
    resume_label: str | None,
    cam_max_age_min: float,
    cam_image_path: str | Path | None,
    f_bold_sm: Any,
    f_reg_sm: Any,
    f_bold_md: Any,
) -> tuple[Image.Image, str]:
    """Build the right-hand rounded WittCam panel and return (rgba_image, cam_status)."""
    chosen_path: Path | None = None
    chosen_mtime: float | None = None
    status = "standby"

    if cam_image_path:
        p = Path(cam_image_path)
        if p.is_file() and p.stat().st_size >= MIN_CAM_BYTES:
            chosen_path = p
            chosen_mtime = p.stat().st_mtime
            status = "live"
    elif not is_night:
        p, mt, st = _find_latest_cam_file(cam_dir, now_local.timestamp(), max_age_min=cam_max_age_min)
        if st == "fresh" and p is not None:
            chosen_path = p
            chosen_mtime = mt
            status = "live"
        else:
            status = st
    else:
        status = "night"

    if chosen_path is not None:
        try:
            with Image.open(chosen_path) as raw:
                rgb = ImageOps.exif_transpose(raw).convert("RGB")
                luma = ImageStat.Stat(rgb.convert("L").resize((64, 64))).mean[0]
                if luma < MIN_CAM_LUMA:
                    status = "dark_frame"
                else:
                    fitted = ImageOps.fit(rgb, (w, h), method=Image.Resampling.LANCZOS, centering=(0.5, 0.45)).convert("RGBA")
                    # Subtle bottom gradient scrim for legible caption
                    scrim_h = 98
                    scrim = Image.new("RGBA", (w, scrim_h), (0, 0, 0, 0))
                    sd = ImageDraw.Draw(scrim)
                    for sy in range(scrim_h):
                        u = sy / (scrim_h - 1)
                        sd.line([(0, sy), (w, sy)], fill=(8, 13, 25, int(215 * (u ** 1.35))))
                    fitted.alpha_composite(scrim, (0, h - scrim_h))

                    fd = ImageDraw.Draw(fitted)
                    fd.ellipse((20, h - 38, 30, h - 28), fill=(52, 211, 153, 255))
                    fd.text((38, h - 42), "WITTCAM LIVE", font=f_bold_sm, fill=(248, 250, 252, 245))
                    if chosen_mtime is not None:
                        cdt = datetime.datetime.fromtimestamp(chosen_mtime, TZ_AEST)
                        ts_txt = f"{_fmt_time_12h(cdt)} AEST"
                        tw = fd.textlength(ts_txt, font=f_reg_sm)
                        fd.text((w - tw - 20, h - 42), ts_txt, font=f_reg_sm, fill=(226, 232, 240, 230))
                    return fitted, "live"
        except Exception:
            status = "decode_error"

    panel = _build_standby_cam_panel(
        w, h,
        is_night=(is_night or status == "dark_frame"),
        resume_label=resume_label,
        f_bold_sm=f_bold_sm,
        f_reg_sm=f_reg_sm,
        f_bold_md=f_bold_md,
    )
    return panel, status


def _draw_alert_pill(
    draw: ImageDraw.ImageDraw,
    x: int,
    y: int,
    max_w: int,
    text: str,
    level: str,
    font: Any,
) -> int:
    """Draw a rounded conditional alert strip and return its height."""
    h = 40
    palettes = {
        "warning": ((127, 29, 29, 225), (248, 113, 113, 230), (254, 202, 202, 255), (248, 113, 113, 255)),
        "lightning": ((76, 29, 149, 225), (196, 181, 253, 220), (237, 233, 254, 255), (251, 191, 36, 255)),
        "watch": ((120, 53, 15, 225), (251, 191, 36, 230), (254, 243, 199, 255), (251, 191, 36, 255)),
    }
    fill, border, fg, icon_col = palettes.get(level, palettes["watch"])
    label = _fit_text(draw, text.upper(), font, max_w - 54)
    pill_w = min(max_w, int(draw.textlength(label, font=font)) + 52)
    draw.rounded_rectangle((x, y, x + pill_w, y + h), radius=10, fill=fill, outline=border, width=1)

    # Vector warning triangle
    tx, ty = x + 21, y + h // 2
    tri = [(tx, ty - 8), (tx + 9, ty + 7), (tx - 9, ty + 7)]
    draw.polygon(tri, fill=icon_col)
    draw.line([(tx, ty - 3), (tx, ty + 2)], fill=(15, 23, 42, 255), width=2)
    draw.point((tx, ty + 5), fill=(15, 23, 42, 255))

    draw.text((x + 38, y + 11), label, font=font, fill=fg)
    return h


def _encode_jpeg_under_limit(rgb: Image.Image, max_bytes: int = MAX_JPEG_BYTES) -> tuple[bytes, int]:
    last_bytes = b""
    last_q = QUALITY_STEPS[-1]
    for q in QUALITY_STEPS:
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=q, optimize=True, progressive=True)
        raw = buf.getvalue()
        last_bytes, last_q = raw, q
        if len(raw) <= max_bytes:
            return raw, q
    return last_bytes, last_q


def render_og_card(
    snapshot: dict[str, Any],
    *,
    cam_dir: str | Path | None = None,
    cam_image_path: str | Path | None = None,
    cam_max_age_min: float = DEFAULT_CAM_MAX_AGE_MIN,
    now_local: datetime.datetime | None = None,
    max_bytes: int = MAX_JPEG_BYTES,
) -> tuple[bytes, dict[str, Any]]:
    """Render a 1200x630 Open Graph JPEG from a normalized weather snapshot dict.

    Expected snapshot keys (all optional / None-safe):
        temp_c, feels_like_c, dew_point_c, humidity_pct, condition,
        rain_today_mm, rain_rate_mm_h, wind_kmh, wind_gust_kmh, wind_dir,
        pressure_hpa, pressure_trend, uv_index, updated_ts,
        is_night, cam_resume_label, alert_text, alert_level
    """
    t0 = time.perf_counter()
    now_dt = (now_local or datetime.datetime.now(TZ_AEST)).astimezone(TZ_AEST)

    f_eyebrow = _load_font(FONT_BOLD_CANDIDATES, 17)
    f_eyebrow_sub = _load_font(FONT_REG_CANDIDATES, 17)
    f_alert = _load_font(FONT_BOLD_CANDIDATES, 15)
    f_hero = _load_font(FONT_BOLD_CANDIDATES, 126)
    f_hero_unit = _load_font(FONT_BOLD_CANDIDATES, 52)
    f_cond = _load_font(FONT_BOLD_CANDIDATES, 31)
    f_sub = _load_font(FONT_REG_CANDIDATES, 20)
    f_tile_lbl = _load_font(FONT_BOLD_CANDIDATES, 13)
    f_tile_val = _load_font(FONT_BOLD_CANDIDATES, 30)
    f_tile_unit = _load_font(FONT_REG_CANDIDATES, 17)
    f_tile_sub = _load_font(FONT_REG_CANDIDATES, 15)
    f_foot_host = _load_font(FONT_BOLD_CANDIDATES, 17)
    f_foot_ts = _load_font(FONT_REG_CANDIDATES, 16)
    f_cam_bold_sm = _load_font(FONT_BOLD_CANDIDATES, 13)
    f_cam_reg_sm = _load_font(FONT_REG_CANDIDATES, 14)
    f_cam_bold_md = _load_font(FONT_BOLD_CANDIDATES, 18)

    img = _make_background()
    draw = ImageDraw.Draw(img)

    # Outer subtle border accent
    draw.rectangle((0, 0, WIDTH - 1, HEIGHT - 1), outline=(38, 54, 82, 220), width=1)
    # Top sky-blue hairline bar
    draw.rectangle((0, 0, WIDTH - 1, 5), fill=(56, 189, 248, 235))

    pad_x = 46
    left_w = 648

    # 1. Eyebrow header
    updated_str, is_stale = _fmt_updated(snapshot.get("updated_ts"), now_dt)
    dot_col = (251, 191, 36, 255) if is_stale else (52, 211, 153, 255)
    draw.ellipse((pad_x, 47, pad_x + 12, 59), fill=dot_col)
    hdr_main = DEFAULT_SITE_TITLE.upper()
    draw.text((pad_x + 22, 43), hdr_main, font=f_eyebrow, fill=(241, 245, 249, 245))
    hdr_main_w = draw.textlength(hdr_main, font=f_eyebrow)
    hdr_sub = f"  ·  {DEFAULT_SITE_SUB}" + ("  ·  STALE" if is_stale else "")
    draw.text((pad_x + 22 + hdr_main_w, 43), hdr_sub, font=f_eyebrow_sub, fill=(148, 163, 184, 230))

    # 2. Optional Alert Strip
    alert_text = " ".join(str(snapshot.get("alert_text") or "").split())
    alert_level = str(snapshot.get("alert_level") or "warning").lower()
    if alert_text:
        _draw_alert_pill(draw, pad_x, 82, left_w, alert_text, alert_level, f_alert)
        hero_y = 136
    else:
        hero_y = 112

    # 3. Hero Temperature
    temp_c = _num(snapshot.get("temp_c"))
    temp_str = f"{temp_c:.1f}" if temp_c is not None else "--"
    draw.text((pad_x - 4, hero_y), temp_str, font=f_hero, fill=(248, 250, 252, 255))
    tb = draw.textbbox((pad_x - 4, hero_y), temp_str, font=f_hero)
    draw.text((tb[2] + 6, hero_y + 18), "°C", font=f_hero_unit, fill=(56, 189, 248, 245))

    # 4. Condition + feels-like / dew point / humidity line
    cond_raw = " ".join(str(snapshot.get("condition") or "").split()) or "Live Station Telemetry"
    cond_fit = _fit_text(draw, cond_raw, f_cond, left_w)
    cond_y = tb[3] + 18
    draw.text((pad_x, cond_y), cond_fit, font=f_cond, fill=(226, 232, 240, 245))

    sub_parts: list[str] = []
    feels = _num(snapshot.get("feels_like_c"))
    dew = _num(snapshot.get("dew_point_c"))
    hum = _num(snapshot.get("humidity_pct"))
    if feels is not None:
        sub_parts.append(f"Feels {feels:.1f}°C")
    if dew is not None:
        sub_parts.append(f"Dew {dew:.1f}°C")
    if hum is not None:
        sub_parts.append(f"Humidity {hum:.0f}%")
    if sub_parts:
        sub_fit = _fit_text(draw, "  ·  ".join(sub_parts), f_sub, left_w)
        draw.text((pad_x, cond_y + 42), sub_fit, font=f_sub, fill=(148, 163, 184, 240))

    # 5. Three Metric Tiles
    tile_y = 404
    tile_h = 132
    tile_gap = 16
    tile_w = (left_w - tile_gap * 2) // 3

    rain_mm = _num(snapshot.get("rain_today_mm"))
    rain_rate = _num(snapshot.get("rain_rate_mm_h"))
    rain_val = f"{rain_mm:.1f}" if rain_mm is not None else "--"
    if rain_rate is not None and rain_rate >= 0.2:
        rain_sub = f"Rate {rain_rate:.1f} mm/h"
    elif rain_mm is not None and rain_mm > 0.0:
        rain_sub = "Dry at moment"
    else:
        rain_sub = "No rain today"

    wind_kmh = _num(snapshot.get("wind_kmh"))
    gust_kmh = _num(snapshot.get("wind_gust_kmh"))
    wdir = _deg_to_compass(snapshot.get("wind_dir"))
    wind_val = f"{wind_kmh:.0f}" if wind_kmh is not None else "--"
    if wind_kmh is not None and wind_kmh < 1.0 and (gust_kmh is None or gust_kmh < 2.0):
        wind_sub = "Calm conditions"
    else:
        wb = [b for b in (wdir, f"Gust {gust_kmh:.0f}" if gust_kmh is not None else "") if b]
        wind_sub = "  ·  ".join(wb) if wb else "km/h avg"

    pres_hpa = _num(snapshot.get("pressure_hpa"))
    pres_trend = " ".join(str(snapshot.get("pressure_trend") or "").split())
    uv_val = _num(snapshot.get("uv_index"))
    pres_val = f"{pres_hpa:.1f}" if pres_hpa is not None else "--"
    pb_parts: list[str] = []
    if pres_trend:
        pb_parts.append(pres_trend)
    if uv_val is not None and uv_val >= 1.0:
        pb_parts.append(f"UV {uv_val:.0f}")
    pres_sub = "  ·  ".join(pb_parts) if pb_parts else "Sea-level QNH"

    tiles = (
        ("RAIN TODAY", rain_val, "mm", rain_sub, (34, 211, 238, 255)),
        ("WIND", wind_val, "km/h", wind_sub, (52, 211, 153, 255)),
        ("BAROMETER", pres_val, "hPa", pres_sub, (251, 191, 36, 255)),
    )

    for idx, (lbl, val, unit, sub_txt, accent) in enumerate(tiles):
        tx = pad_x + idx * (tile_w + tile_gap)
        draw.rounded_rectangle(
            (tx, tile_y, tx + tile_w, tile_y + tile_h),
            radius=14,
            fill=(20, 32, 54, 225),
            outline=(45, 64, 96, 210),
            width=1,
        )
        # Small top accent bar inside tile
        draw.rounded_rectangle((tx + 16, tile_y + 14, tx + 40, tile_y + 18), radius=2, fill=accent)
        draw.text((tx + 16, tile_y + 26), lbl, font=f_tile_lbl, fill=(148, 163, 184, 235))

        draw.text((tx + 16, tile_y + 52), val, font=f_tile_val, fill=(248, 250, 252, 255))
        vw = draw.textlength(val, font=f_tile_val)
        if val != "--":
            draw.text((tx + 16 + vw + 5, tile_y + 63), unit, font=f_tile_unit, fill=(148, 163, 184, 235))

        s_fit = _fit_text(draw, sub_txt, f_tile_sub, tile_w - 32)
        draw.text((tx + 16, tile_y + 98), s_fit, font=f_tile_sub, fill=(186, 200, 220, 225))

    # 6. Footer row
    draw.line([(pad_x, 558), (pad_x + left_w, 558)], fill=(45, 64, 96, 170), width=1)
    draw.text((pad_x, 571), DEFAULT_SITE_HOST, font=f_foot_host, fill=(56, 189, 248, 245))
    ut = f"Updated {updated_str}"
    uw = draw.textlength(ut, font=f_foot_ts)
    draw.text((pad_x + left_w - uw, 572), ut, font=f_foot_ts, fill=(148, 163, 184, 230))

    # 7. Right-hand WittCam Panel
    cam_x, cam_y = 726, 42
    cam_w, cam_h = WIDTH - cam_x - 42, HEIGHT - 84
    cam_radius = 20

    is_night = bool(snapshot.get("is_night", False))
    resume_label = snapshot.get("cam_resume_label")
    panel, cam_status = _build_cam_panel(
        cam_w, cam_h,
        cam_dir=cam_dir,
        now_local=now_dt,
        is_night=is_night,
        resume_label=resume_label,
        cam_max_age_min=cam_max_age_min,
        cam_image_path=cam_image_path,
        f_bold_sm=f_cam_bold_sm,
        f_reg_sm=f_cam_reg_sm,
        f_bold_md=f_cam_bold_md,
    )
    mask = _rounded_mask(cam_w, cam_h, cam_radius)
    img.paste(panel, (cam_x, cam_y), mask)
    draw.rounded_rectangle(
        (cam_x, cam_y, cam_x + cam_w, cam_y + cam_h),
        radius=cam_radius,
        outline=(71, 85, 105, 190),
        width=2,
    )

    jpeg_bytes, quality_used = _encode_jpeg_under_limit(img.convert("RGB"), max_bytes=max_bytes)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    info = {
        "width": WIDTH,
        "height": HEIGHT,
        "size_bytes": len(jpeg_bytes),
        "quality": quality_used,
        "cam_status": cam_status,
        "render_ms": round(elapsed_ms, 1),
        "cache": "miss",
    }
    return jpeg_bytes, info


def og_cache_ttl() -> int:
    try:
        return max(30, int(os.getenv("OG_CARD_CACHE_TTL", str(DEFAULT_OG_CACHE_TTL))))
    except ValueError:
        return DEFAULT_OG_CACHE_TTL


def get_or_render_og_jpeg(
    snapshot_fn,
    *,
    cam_dir: str | Path | None = None,
    cache_path: Path = OG_CACHE_PATH,
    ttl_seconds: int | None = None,
    force_refresh: bool = False,
) -> tuple[bytes, dict[str, Any]]:
    """Return cached JPEG bytes if fresh, else invoke snapshot_fn(), render, and atomically cache."""
    ttl = og_cache_ttl() if ttl_seconds is None else max(0, int(ttl_seconds))
    now_ts = time.time()

    if not force_refresh and ttl > 0 and cache_path.is_file():
        try:
            st = cache_path.stat()
            if st.st_size > 1024 and (now_ts - st.st_mtime) < ttl:
                data = cache_path.read_bytes()
                return data, {
                    "width": WIDTH,
                    "height": HEIGHT,
                    "size_bytes": len(data),
                    "age_seconds": round(now_ts - st.st_mtime, 1),
                    "cache": "hit",
                }
        except OSError:
            pass

    snap = snapshot_fn() or {}
    jpeg_bytes, info = render_og_card(snap, cam_dir=cam_dir)
    try:
        _atomic_write_bytes(cache_path, jpeg_bytes)
    except OSError:
        pass
    return jpeg_bytes, info


def _demo_snapshot(mode: str) -> dict[str, Any]:
    now_dt = datetime.datetime.now(TZ_AEST)
    if mode == "storm":
        return {
            "temp_c": 22.4,
            "feels_like_c": 24.8,
            "dew_point_c": 20.6,
            "humidity_pct": 89,
            "condition": "Heavy Rain & Thunder",
            "rain_today_mm": 34.6,
            "rain_rate_mm_h": 28.4,
            "wind_kmh": 32,
            "wind_gust_kmh": 58,
            "wind_dir": 145,
            "pressure_hpa": 1006.8,
            "pressure_trend": "Falling",
            "uv_index": 1.2,
            "updated_ts": now_dt.timestamp(),
            "is_night": False,
            "alert_text": "BOM Warning: Severe Thunderstorm — SEQ",
            "alert_level": "warning",
        }
    if mode == "night":
        return {
            "temp_c": 19.6,
            "feels_like_c": 19.6,
            "dew_point_c": 17.2,
            "humidity_pct": 86,
            "condition": "Clear Overnight",
            "rain_today_mm": 0.0,
            "rain_rate_mm_h": 0.0,
            "wind_kmh": 4,
            "wind_gust_kmh": 7,
            "wind_dir": 220,
            "pressure_hpa": 1015.4,
            "pressure_trend": "Steady",
            "uv_index": 0.0,
            "updated_ts": now_dt.timestamp(),
            "is_night": True,
            "cam_resume_label": "Resumes at 4:45 AM AEST",
        }
    return {
        "temp_c": 26.8,
        "feels_like_c": 28.1,
        "dew_point_c": 17.9,
        "humidity_pct": 58,
        "condition": "Partly Cloudy",
        "rain_today_mm": 2.4,
        "rain_rate_mm_h": 0.0,
        "wind_kmh": 14,
        "wind_gust_kmh": 24,
        "wind_dir": "NE",
        "pressure_hpa": 1014.2,
        "pressure_trend": "Steady",
        "uv_index": 7.4,
        "updated_ts": now_dt.timestamp(),
        "is_night": False,
    }


def _cli() -> None:
    p = argparse.ArgumentParser(description="Smoke-test og_card.py and write a sample 1200x630 JPEG")
    p.add_argument("--demo", choices=("day", "night", "storm"), default="night")
    p.add_argument("--cam-dir", default=os.getenv("CAM_IMAGE_DIR", "/home/dave/projects/weather_tl/images"))
    p.add_argument("--cam-file", default=None, help="Optional explicit JPG path for webcam slot")
    p.add_argument("--out", default="/tmp/og_test_preview.jpg")
    args = p.parse_args()

    snap = _demo_snapshot(args.demo)
    data, info = render_og_card(snap, cam_dir=args.cam_dir, cam_image_path=args.cam_file)
    out_p = Path(args.out)
    _atomic_write_bytes(out_p, data)
    meta = format_og_meta(snap)
    print(f"Wrote {out_p} ({info['width']}x{info['height']}, {info['size_bytes']/1024:.1f} KB, q={info['quality']}, cam={info['cam_status']}, {info['render_ms']} ms)")
    print(f"  og:title       = {meta['og_title']}")
    print(f"  og:description = {meta['og_description']}")
    print(f"  ?t= bucket     = {meta['cache_bucket']}")


if __name__ == "__main__":
    _cli()
