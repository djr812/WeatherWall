#!/usr/bin/env python3
"""Targeted BOM & QLD CAP-AU weather alert notifier for WeatherWall (ntfy)."""

from __future__ import annotations

import argparse
import html as html_lib
import json
import logging
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alerts_db as adb

AEST = ZoneInfo("Australia/Brisbane")
STATION_LAT = -27.4028
STATION_LON = 152.9282
STATION_GEOHASH_6 = "r7hspg"
ENV_FILE = Path("/home/dave/WeatherWall/.env")

DEFAULT_WEATHERWALL_URL = "http://127.0.0.1:8050"
DEFAULT_CLICK_URL = "https://weather.djrogers.net.au/storms"
USER_AGENT = "WeatherWall-Alerts/1.0 (weather.djrogers.net.au)"

BOM_WARNINGS_URL = f"https://api.weather.bom.gov.au/v1/locations/{STATION_GEOHASH_6}/warnings"
BOM_WARNING_DETAIL_URL = "https://api.weather.bom.gov.au/v1/warnings/{warning_id}"
QLD_STORM_CAP_URL = (
    "https://publiccontent-qld-alerts.s3.ap-southeast-2.amazonaws.com/"
    "content/Feeds/StormFloodCycloneWarnings/StormWarnings_capau.xml"
)
QLD_EMERGENCY_ATOM_URL = (
    "https://publiccontent-qld-alerts.s3.ap-southeast-2.amazonaws.com/"
    "content/Feeds/QLDEmergencyAlerts/QLDEmergencyAlerts.xml"
)
QFD_BUSHFIRE_CAP_URL = (
    "https://publiccontent-gis-psba-qld-gov-au.s3.amazonaws.com/"
    "content/Feeds/BushfireCurrentIncidents/bushfireAlert_capau.xml"
)

SUPPRESSED_BOM_TYPES = frozenset({
    "marine_wind_warning",
    "marine_warning",
    "coastal_hazard_warning",
    "hazardous_surf_warning",
    "sheep_graziers_warning",
})

MORNING_DIGEST_BOM_TYPES: dict[str, str] = {
    "heatwave_warning": "heatwave",
    "fire_weather_warning": "fire_weather",
}

LOCAL_KEYWORDS_RE = re.compile(
    r"\b("
    r"ferny grove|ferny hills|upper kedron|keperra|arana hills|"
    r"samford|samford valley|kedron brook|the gap|bunya|"
    r"mitchelton|everton hills|grovely|camp mountain|enoggera"
    r")\b",
    re.IGNORECASE,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("weatherwall-alerts")


def load_dotenv(path: Path = ENV_FILE) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _http_get_bytes(
    url: str,
    timeout: int = 15,
    extra_headers: dict[str, str] | None = None,
    retries: int = 1,
) -> bytes:
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(2.0 * (attempt + 1))
    assert last_exc is not None
    raise last_exc


def _http_get_json(url: str, timeout: int = 15, retries: int = 1) -> Any:
    raw = _http_get_bytes(
        url,
        timeout=timeout,
        extra_headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        retries=retries,
    )
    return json.loads(raw.decode("utf-8"))


# --- Pure-Python spatial geometry helpers (tangent-plane km centred on station) ---

def _haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def _to_local_km(lat: float, lon: float) -> tuple[float, float]:
    kx = 111.320 * math.cos(math.radians(STATION_LAT))
    ky = 110.574
    return (lon - STATION_LON) * kx, (lat - STATION_LAT) * ky


def _origin_in_polygon(pts: list[tuple[float, float]]) -> bool:
    inside = False
    n = len(pts)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if (yi > 0.0) != (yj > 0.0):
            x_int = (xj - xi) * (0.0 - yi) / (yj - yi) + xi
            if 0.0 < x_int:
                inside = not inside
        j = i
    return inside


def _dist_origin_to_segment(x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    seg_len_sq = dx * dx + dy * dy
    if seg_len_sq <= 1e-12:
        return math.hypot(x1, y1)
    t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / seg_len_sq))
    return math.hypot(x1 + t * dx, y1 + t * dy)


def distance_to_polygon_km(latlon_pts: list[tuple[float, float]]) -> tuple[bool, float]:
    """Return (is_inside, edge_distance_km) relative to Ferny Grove station."""
    if len(latlon_pts) < 3:
        return False, float("inf")
    pts = [_to_local_km(lat, lon) for lat, lon in latlon_pts]
    if _origin_in_polygon(pts):
        return True, 0.0
    min_d = float("inf")
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        d = _dist_origin_to_segment(x1, y1, x2, y2)
        if d < min_d:
            min_d = d
    return False, min_d


def parse_cap_polygon(text: str) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for token in (text or "").strip().split():
        if "," not in token:
            continue
        lat_s, lon_s = token.split(",", 1)
        try:
            pts.append((float(lat_s), float(lon_s)))
        except ValueError:
            continue
    return pts


def parse_cap_circle(text: str) -> tuple[float, float, float] | None:
    parts = (text or "").strip().split()
    if len(parts) != 2 or "," not in parts[0]:
        return None
    try:
        lat_s, lon_s = parts[0].split(",", 1)
        return float(lat_s), float(lon_s), max(0.0, float(parts[1]))
    except ValueError:
        return None


def parse_georss_polygon(text: str) -> list[tuple[float, float]]:
    nums: list[float] = []
    for tok in (text or "").replace(",", " ").split():
        try:
            nums.append(float(tok))
        except ValueError:
            continue
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def parse_georss_circle(text: str) -> tuple[float, float, float] | None:
    parts = (text or "").replace(",", " ").split()
    if len(parts) != 3:
        return None
    try:
        # GeoRSS circle radius is specified in metres -> convert to km.
        return float(parts[0]), float(parts[1]), max(0.0, float(parts[2]) / 1000.0)
    except ValueError:
        return None


def parse_georss_point(text: str) -> tuple[float, float] | None:
    parts = (text or "").replace(",", " ").split()
    if len(parts) != 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def classify_geometries(
    *,
    polygons: list[list[tuple[float, float]]],
    circles: list[tuple[float, float, float]],
    points: list[tuple[float, float]],
    buffer_km: float,
) -> tuple[str | None, float | None]:
    """Return (match_mode_or_none, min_distance_km_or_none)."""
    has_geom = bool(polygons or circles or points)
    if not has_geom:
        return None, None

    best_dist = float("inf")
    for poly in polygons:
        inside, dist = distance_to_polygon_km(poly)
        if inside:
            return "polygon_hit", 0.0
        if dist < best_dist:
            best_dist = dist

    for clat, clon, rad_km in circles:
        d_edge = _haversine_km(STATION_LAT, STATION_LON, clat, clon) - rad_km
        if d_edge <= 0.0:
            return "circle_hit", 0.0
        if d_edge < best_dist:
            best_dist = d_edge

    for plat, plon in points:
        d = _haversine_km(STATION_LAT, STATION_LON, plat, plon)
        if d < best_dist:
            best_dist = d

    if best_dist == float("inf"):
        return None, None
    if best_dist <= buffer_km:
        return "buffer_hit", round(best_dist, 2)
    return "suppressed", round(best_dist, 2)


# --- Namespace-agnostic XML helpers ---

def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _iter_local(elem: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in elem.iter() if _local(child.tag) == name]


def _children_local(elem: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in list(elem) if _local(child.tag) == name]


def _child_text(elem: ET.Element, name: str) -> str:
    for child in list(elem):
        if _local(child.tag) == name and child.text:
            return child.text.strip()
    return ""


def _strip_html(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", html_lib.unescape(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def _shorten(text: str, limit: int = 240) -> str:
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


# --- Feed Fetchers ---

def fetch_edxl_cap_alerts(
    *,
    url: str,
    source: str,
    default_type: str,
    buffer_km: float,
) -> list[dict[str, Any]]:
    xml_bytes = _http_get_bytes(url, timeout=20)
    root = ET.fromstring(xml_bytes)
    cap_alerts = _iter_local(root, "alert")
    results: list[dict[str, Any]] = []

    for alert_el in cap_alerts:
        status = _child_text(alert_el, "status").lower()
        if status and status != "actual":
            continue

        identifier = _child_text(alert_el, "identifier") or "unknown"
        msg_type = _child_text(alert_el, "msgType").lower()
        sent = _child_text(alert_el, "sent")

        infos = _children_local(alert_el, "info")
        if not infos:
            continue
        info_el = next(
            (i for i in infos if _child_text(i, "language").lower().startswith("en")),
            infos[0],
        )

        event = _child_text(info_el, "event") or default_type
        headline = _child_text(info_el, "headline") or event
        description = _strip_html(_child_text(info_el, "description"))
        instruction = _strip_html(_child_text(info_el, "instruction"))
        cap_severity = _child_text(info_el, "severity").lower() or "unknown"
        expires = _child_text(info_el, "expires") or None
        effective = _child_text(info_el, "effective") or sent or None
        web = _child_text(info_el, "web") or DEFAULT_CLICK_URL
        response_types = {(_child_text(info_el, "responseType") or "").lower()}

        params: dict[str, str] = {}
        for p_el in _children_local(info_el, "parameter"):
            vn = _child_text(p_el, "valueName").lower()
            vv = _child_text(p_el, "value")
            if vn and vv:
                params[vn] = vv

        aws_level = (
            params.get("alertlevel")
            or params.get("alert_level")
            or params.get("warninglevel")
            or params.get("warning_level")
            or params.get("aws_warning_level")
            or ""
        ).strip()

        severity = aws_level.lower() if aws_level else cap_severity
        if "emergency warning" in headline.lower():
            severity = "emergency_warning"
        elif "watch and act" in headline.lower() and adb.normalize_severity_rank(severity) < 3:
            severity = "watch_and_act"

        if (
            msg_type == "cancel"
            or "allclear" in response_types
            or "all clear" in aws_level.lower()
            or "cancelled" in headline.lower()
        ):
            phase = "cancelled"
        elif msg_type == "update":
            phase = "renewal"
        else:
            phase = "new"

        polygons: list[list[tuple[float, float]]] = []
        circles: list[tuple[float, float, float]] = []
        area_descs: list[str] = []
        for area_el in _children_local(info_el, "area"):
            ad = _child_text(area_el, "areaDesc")
            if ad:
                area_descs.append(ad)
            for poly_el in _children_local(area_el, "polygon"):
                pts = parse_cap_polygon(poly_el.text or "")
                if len(pts) >= 3:
                    polygons.append(pts)
            for circ_el in _children_local(area_el, "circle"):
                c = parse_cap_circle(circ_el.text or "")
                if c is not None:
                    circles.append(c)

        match_mode, dist_km = classify_geometries(
            polygons=polygons, circles=circles, points=[], buffer_km=buffer_km
        )
        matched_area = "; ".join(area_descs[:2])
        if match_mode is None:
            # Only fall back to suburb matching when no CAP-AU geometry exists.
            haystack = f"{headline} {matched_area}"
            match_mode = "suburb_hit" if LOCAL_KEYWORDS_RE.search(haystack) else "suppressed"

        stable_id = (
            params.get("incidentid")
            or params.get("incident_id")
            or params.get("warningid")
            or identifier
        )
        alert_key = f"{source}:{stable_id}"
        content_hash = adb.compute_content_hash({
            "headline": headline,
            "severity": severity,
            "phase": phase,
            "description": description[:300],
            "instruction": instruction[:200],
            "area": matched_area,
        })
        results.append({
            "alert_key": alert_key,
            "source": source,
            "alert_id": identifier,
            "alert_type": event.lower().replace(" ", "_"),
            "title": headline,
            "summary": _shorten(instruction or description or matched_area),
            "area": _shorten(matched_area, 120),
            "phase": phase,
            "severity": severity,
            "match_mode": match_mode,
            "distance_km": dist_km,
            "digest_category": None,
            "issue_time": effective,
            "expiry_time": expires,
            "link": web,
            "content_hash": content_hash,
            "raw": {
                "identifier": identifier,
                "msg_type": msg_type,
                "event": event,
                "aws_level": aws_level,
                "cap_severity": cap_severity,
                "polygon_count": len(polygons),
                "circle_count": len(circles),
                "area": matched_area,
            },
        })
    return results


def fetch_atom_georss_alerts(*, url: str, source: str, buffer_km: float) -> list[dict[str, Any]]:
    xml_bytes = _http_get_bytes(url, timeout=20)
    root = ET.fromstring(xml_bytes)
    results: list[dict[str, Any]] = []

    for entry in _children_local(root, "entry"):
        entry_id = _child_text(entry, "id") or _child_text(entry, "title") or "unknown"
        title = _child_text(entry, "title") or "QLD Emergency Alert"
        updated = _child_text(entry, "updated") or None
        summary = _strip_html(_child_text(entry, "summary") or _child_text(entry, "content"))
        link = DEFAULT_CLICK_URL
        for lk in _children_local(entry, "link"):
            href = lk.attrib.get("href")
            if href:
                link = href
                break

        polygons: list[list[tuple[float, float]]] = []
        circles: list[tuple[float, float, float]] = []
        points: list[tuple[float, float]] = []
        for el in list(entry):
            lname = _local(el.tag).lower()
            txt = el.text or ""
            if lname == "polygon":
                pts = parse_georss_polygon(txt)
                if len(pts) >= 3:
                    polygons.append(pts)
            elif lname == "circle":
                c = parse_georss_circle(txt)
                if c is not None:
                    circles.append(c)
            elif lname == "point":
                pt = parse_georss_point(txt)
                if pt is not None:
                    points.append(pt)

        match_mode, dist_km = classify_geometries(
            polygons=polygons, circles=circles, points=points, buffer_km=buffer_km
        )
        if match_mode is None:
            match_mode = "suburb_hit" if LOCAL_KEYWORDS_RE.search(f"{title} {summary}") else "suppressed"

        low_t = title.lower()
        phase = "cancelled" if any(w in low_t for w in ("cancel", "all clear")) else "new"
        severity = "emergency_warning" if "emergency" in low_t else "watch_and_act"

        content_hash = adb.compute_content_hash({
            "title": title,
            "summary": summary[:300],
            "updated": updated,
        })
        results.append({
            "alert_key": f"{source}:{entry_id}",
            "source": source,
            "alert_id": entry_id,
            "alert_type": "qld_emergency_alert",
            "title": title,
            "summary": _shorten(summary),
            "area": "",
            "phase": phase,
            "severity": severity,
            "match_mode": match_mode,
            "distance_km": dist_km,
            "digest_category": None,
            "issue_time": updated,
            "expiry_time": None,
            "link": link,
            "content_hash": content_hash,
            "raw": {"id": entry_id, "title": title, "updated": updated},
        })
    return results


def fetch_bom_geohash_alerts() -> list[dict[str, Any]]:
    payload = _http_get_json(BOM_WARNINGS_URL, timeout=25, retries=2)
    items = payload.get("data") or []
    results: list[dict[str, Any]] = []

    for it in items:
        wid = str(it.get("id") or "unknown")
        wtype = str(it.get("type") or "unknown").lower()
        phase = str(it.get("phase") or "new").lower()
        group_type = str(it.get("warning_group_type") or "minor").lower()
        title = str(it.get("title") or it.get("short_title") or wid).strip()
        issue_time = it.get("issue_time")
        expiry_time = it.get("expiry_time")

        digest_category: str | None = None
        summary = title
        if wtype in SUPPRESSED_BOM_TYPES:
            match_mode = "suppressed"
        elif wtype in MORNING_DIGEST_BOM_TYPES:
            match_mode = "district_morning"
            digest_category = MORNING_DIGEST_BOM_TYPES[wtype]
        else:
            detail_text = title
            try:
                detail = _http_get_json(BOM_WARNING_DETAIL_URL.format(warning_id=wid), timeout=12)
                ddata = detail.get("data") or {}
                msg = _strip_html(str(ddata.get("message") or ""))
                detail_text = f"{title} {msg}"
                if msg:
                    summary = _shorten(msg)
            except Exception as exc:
                log.warning("Could not fetch BOM detail for %s: %s", wid, exc)
            match_mode = "suburb_hit" if LOCAL_KEYWORDS_RE.search(detail_text) else "suppressed"

        severity = "severe" if group_type == "major" else ("watch" if digest_category else "minor")
        content_hash = adb.compute_content_hash({
            "title": title,
            "phase": phase,
            "group_type": group_type,
            "issue_time": issue_time,
            "summary": summary[:200],
        })
        results.append({
            "alert_key": f"bom_geohash:{wid}",
            "source": "bom_geohash",
            "alert_id": wid,
            "alert_type": wtype,
            "title": title,
            "summary": summary,
            "area": f"BOM geohash {STATION_GEOHASH_6}",
            "phase": phase,
            "severity": severity,
            "match_mode": match_mode,
            "distance_km": None,
            "digest_category": digest_category,
            "issue_time": issue_time,
            "expiry_time": expiry_time,
            "link": "https://www.bom.gov.au/qld/warnings/",
            "content_hash": content_hash,
            "raw": it,
        })
    return results


def fetch_local_district_alerts(weatherwall_url: str) -> list[dict[str, Any]]:
    """Read local /api/warnings to catch state/district Heatwave & Fire Weather warnings."""
    url = f"{weatherwall_url.rstrip('/')}/api/warnings"
    data = _http_get_json(url, timeout=10)
    warnings = data.get("warnings") or []
    results: list[dict[str, Any]] = []

    for w in warnings:
        title = str(w.get("title") or "").strip()
        if not title or "(preview)" in title.lower():
            continue
        low = title.lower()
        if "heatwave" in low:
            cat, wtype = "heatwave", "heatwave_warning"
        elif "fire weather" in low:
            cat, wtype = "fire_weather", "fire_weather_warning"
        else:
            continue

        link = str(w.get("link") or DEFAULT_CLICK_URL)
        issued = str(w.get("issued") or "")
        severity = str(w.get("severity") or "watch").lower()
        key_slug = f"{cat}:{link}"
        content_hash = adb.compute_content_hash({"title": title, "issued": issued, "severity": severity})
        results.append({
            "alert_key": f"bom_rss:{cat}",
            "source": "bom_rss",
            "alert_id": key_slug,
            "alert_type": wtype,
            "title": title,
            "summary": f"Active district warning (issued {issued})." if issued else "Active district warning.",
            "area": "QLD / Brisbane district",
            "phase": "new",
            "severity": severity,
            "match_mode": "district_morning",
            "distance_km": None,
            "digest_category": cat,
            "issue_time": issued or None,
            "expiry_time": None,
            "link": link,
            "content_hash": content_hash,
            "raw": w,
        })
    return results


# --- ntfy delivery (mirrors hk1000_watchdog.py) ---

def _resolve_ntfy_config() -> tuple[str, str]:
    url = (os.getenv("BOM_NTFY_URL") or os.getenv("HK1000_NTFY_URL") or "").strip()
    token = (os.getenv("BOM_NTFY_TOKEN") or os.getenv("HK1000_NTFY_TOKEN") or "").strip()
    return url, token


def _ntfy_tags_for(alert: dict[str, Any], reason: str) -> str:
    if reason == "all_clear":
        return "white_check_mark"
    atype = alert.get("alert_type", "").lower()
    if "bushfire" in atype or "fire" in atype:
        return "fire,warning"
    if "heatwave" in atype:
        return "thermometer"
    if "flood" in atype:
        return "ocean,warning"
    if "cyclone" in atype:
        return "cyclone,rotating_light"
    if "emergency" in alert.get("severity", "").lower():
        return "rotating_light,warning"
    return "thunder_cloud_and_rain,warning"


def send_ntfy(*, title: str, body: str, priority: int, tags: str, click_url: str | None = None) -> None:
    url, token = _resolve_ntfy_config()
    if not url:
        raise RuntimeError("No ntfy URL configured (set BOM_NTFY_URL or HK1000_NTFY_URL in .env)")
    safe_title = title.encode("ascii", "ignore").decode("ascii").strip() or "WeatherWall Alert"
    headers = {
        "Title": safe_title,
        "Priority": str(max(1, min(5, int(priority)))),
        "Tags": tags,
        "Content-Type": "text/plain; charset=utf-8",
    }
    if click_url:
        headers["Click"] = click_url
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=12) as resp:
        resp.read()


def format_notification(alert: dict[str, Any], reason: str) -> tuple[str, str]:
    mode = alert["match_mode"]
    dist = alert.get("distance_km")
    if reason == "all_clear":
        prefix = "ALL CLEAR: "
    elif mode == "district_morning":
        prefix = "Morning Brief: "
    elif reason == "severity_escalated":
        prefix = "UPGRADED: "
    elif reason == "entered_polygon":
        prefix = "OVER STATION: "
    else:
        prefix = ""

    title = f"{prefix}{alert['title']}"
    lines: list[str] = []
    if mode in ("polygon_hit", "circle_hit"):
        lines.append("Location: Ferny Grove is INSIDE the warning polygon.")
    elif mode == "buffer_hit" and dist is not None:
        lines.append(f"Location: Warning edge is {dist:.2f} km from Ferny Grove.")
    elif mode == "suburb_hit":
        lines.append("Location: Local suburb/catchment named in warning text.")
    elif mode == "district_morning":
        lines.append("Scope: Broad district advisory (single morning low-priority ping).")

    lines.append(f"Severity: {alert['severity'].replace('_', ' ').title()} | Source: {alert['source']}")
    if alert.get("area"):
        lines.append(f"Area: {alert['area']}")
    if alert.get("summary"):
        lines.append("")
        lines.append(alert["summary"])
    if alert.get("expiry_time"):
        lines.append(f"Expires: {alert['expiry_time']}")
    lines.append(f"Radar: {DEFAULT_CLICK_URL}")
    return title, "\n".join(lines)


def main() -> int:
    load_dotenv()
    default_buf = float(os.getenv("BOM_ALERT_BUFFER_KM", str(adb.DEFAULT_BUFFER_KM)))
    default_bushfire = os.getenv("BOM_ALERTS_INCLUDE_BUSHFIRE", "1").strip() not in ("0", "false", "False")

    parser = argparse.ArgumentParser(description="WeatherWall targeted BOM & QLD CAP-AU ntfy notifier.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and evaluate feeds without sending or DB writes")
    parser.add_argument("--test-alert", action="store_true", help="Send a single low-priority test ping via ntfy and exit")
    parser.add_argument("--buffer-km", type=float, default=default_buf, help=f"Polygon buffer in km (default: {default_buf})")
    parser.add_argument("--no-bushfire", action="store_true", help="Skip QFD bushfire CAP-AU feed")
    parser.add_argument("--weatherwall-url", default=os.getenv("WEATHERWALL_URL", DEFAULT_WEATHERWALL_URL))
    parser.add_argument("--db-path", default=str(adb.DEFAULT_DB_PATH))
    parser.add_argument("--prune-days", type=int, default=30)
    args = parser.parse_args()

    if args.test_alert:
        url, token = _resolve_ntfy_config()
        if not url:
            log.error("Cannot send test alert: set BOM_NTFY_URL or HK1000_NTFY_URL in .env")
            return 2
        send_ntfy(
            title="WeatherWall Alert Test (Ferny Grove)",
            body=(
                f"Targeted BOM/CAP-AU notifier test at {adb.now_aest().strftime('%Y-%m-%d %H:%M AEST')}.\n"
                f"Polygon buffer: {args.buffer_km:.1f} km | Geohash: {STATION_GEOHASH_6}\n"
                f"Auth token configured: {'yes' if token else 'no'}"
            ),
            priority=2,
            tags="white_check_mark,partly_sunny",
            click_url=DEFAULT_CLICK_URL,
        )
        log.info("Test ntfy alert sent successfully (priority=2).")
        return 0

    now = adb.now_aest()
    include_bushfire = default_bushfire and not args.no_bushfire
    all_alerts: list[dict[str, Any]] = []

    feed_calls = [
        ("qld_storm_cap", lambda: fetch_edxl_cap_alerts(
            url=QLD_STORM_CAP_URL, source="qld_storm_cap", default_type="storm_flood_cyclone", buffer_km=args.buffer_km
        )),
        ("qld_emergency_atom", lambda: fetch_atom_georss_alerts(
            url=QLD_EMERGENCY_ATOM_URL, source="qld_emergency_atom", buffer_km=args.buffer_km
        )),
        ("bom_geohash", fetch_bom_geohash_alerts),
        ("bom_rss", lambda: fetch_local_district_alerts(args.weatherwall_url)),
    ]
    if include_bushfire:
        feed_calls.insert(2, ("qfd_bushfire_cap", lambda: fetch_edxl_cap_alerts(
            url=QFD_BUSHFIRE_CAP_URL, source="qfd_bushfire_cap", default_type="bushfire", buffer_km=args.buffer_km
        )))

    for feed_name, fn in feed_calls:
        try:
            fetched = fn()
            log.info("[feed:%s] fetched %d item(s)", feed_name, len(fetched))
            all_alerts.extend(fetched)
        except Exception as exc:
            log.warning("[feed:%s] fetch failed: %s", feed_name, exc)

    if not args.dry_run:
        adb.init_db(args.db_path)

    sent_count = 0
    morning_cats_simulated: set[str] = set()
    print_rows: list[str] = []

    for alert in all_alerts:
        decision = adb.evaluate_alert_decision(
            alert_key=alert["alert_key"],
            match_mode=alert["match_mode"],
            phase=alert["phase"],
            severity=alert["severity"],
            content_hash=alert["content_hash"],
            digest_category=alert.get("digest_category"),
            now=now,
            db_path=args.db_path,
        )

        # Prevent duplicate morning pings within a single dry-run sweep.
        dcat = alert.get("digest_category")
        if args.dry_run and decision["reason"] == "morning_district_ping" and dcat:
            if dcat in morning_cats_simulated:
                decision = {"should_notify": False, "priority": 2, "reason": "morning_ping_already_sent"}
            else:
                morning_cats_simulated.add(dcat)

        dist_str = f"{alert['distance_km']:.1f}km" if alert["distance_km"] is not None else "-"
        action = f"SEND(p{decision['priority']})" if decision["should_notify"] else "SKIP"
        print_rows.append(
            f"  {action:<9} | {alert['source']:<18} | {alert['match_mode']:<16} | "
            f"{dist_str:<8} | {decision['reason']:<25} | {_shorten(alert['title'], 55)}"
        )

        if args.dry_run:
            continue

        adb.upsert_seen_alert(
            alert_key=alert["alert_key"],
            source=alert["source"],
            alert_id=alert["alert_id"],
            alert_type=alert["alert_type"],
            title=alert["title"],
            phase=alert["phase"],
            severity=alert["severity"],
            match_mode=alert["match_mode"],
            content_hash=alert["content_hash"],
            distance_km=alert["distance_km"],
            issue_time=alert["issue_time"],
            expiry_time=alert["expiry_time"],
            link=alert["link"],
            raw=alert["raw"],
            now=now,
            db_path=args.db_path,
        )

        if not decision["should_notify"]:
            continue

        ntfy_title, ntfy_body = format_notification(alert, decision["reason"])
        tags = _ntfy_tags_for(alert, decision["reason"])
        try:
            send_ntfy(
                title=ntfy_title,
                body=ntfy_body,
                priority=decision["priority"],
                tags=tags,
                click_url=alert.get("link") or DEFAULT_CLICK_URL,
            )
            adb.mark_alert_notified(
                alert_key=alert["alert_key"],
                phase=alert["phase"],
                severity=alert["severity"],
                match_mode=alert["match_mode"],
                priority=decision["priority"],
                content_hash=alert["content_hash"],
                now=now,
                db_path=args.db_path,
            )
            if decision["reason"] == "morning_district_ping" and dcat:
                adb.mark_morning_digest_sent(
                    digest_date=now.date().isoformat(),
                    category=dcat,
                    alert_keys=[alert["alert_key"]],
                    now=now,
                    db_path=args.db_path,
                )
            adb.log_notification(
                alert_key=alert["alert_key"],
                decision_reason=decision["reason"],
                priority=decision["priority"],
                title=ntfy_title,
                body=ntfy_body,
                match_mode=alert["match_mode"],
                distance_km=alert["distance_km"],
                sent_ok=True,
                dry_run=False,
                now=now,
                db_path=args.db_path,
            )
            sent_count += 1
            log.info("Sent ntfy [p%d] %s (%s)", decision["priority"], alert["alert_key"], decision["reason"])
        except Exception as exc:
            log.error("Failed sending ntfy for %s: %s", alert["alert_key"], exc)
            adb.log_notification(
                alert_key=alert["alert_key"],
                decision_reason=decision["reason"],
                priority=decision["priority"],
                title=ntfy_title,
                body=ntfy_body,
                match_mode=alert["match_mode"],
                distance_km=alert["distance_km"],
                sent_ok=False,
                dry_run=False,
                error_text=str(exc),
                now=now,
                db_path=args.db_path,
            )

    if args.dry_run:
        print(f"\n=== DRY RUN SUMMARY ({now.strftime('%Y-%m-%d %H:%M AEST')}, buffer={args.buffer_km:.1f} km) ===")
        print(f"Total alerts evaluated: {len(all_alerts)}")
        for line in print_rows:
            print(line)
        url, _ = _resolve_ntfy_config()
        print(f"ntfy target configured: {'yes' if url else 'NO (set BOM_NTFY_URL or HK1000_NTFY_URL)'}")
    else:
        pruned = adb.prune_old_records(keep_days=args.prune_days, now=now, db_path=args.db_path)
        log.info("Run complete: evaluated=%d, sent=%d, pruned=%s", len(all_alerts), sent_count, pruned)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
