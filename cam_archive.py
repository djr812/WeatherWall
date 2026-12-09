"""WittCam still-shot and daily timelapse archive backend for WeatherWall."""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

TZ_AEST = datetime.timezone(datetime.timedelta(hours=10))

DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
CAPTURE_RE = re.compile(r"^capture_(\d{2})(\d{2})(?:(\d{2}))?\.jpg$", re.I)
PIN_STILL_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_(\d{4,6})\.jpg$", re.I)
PIN_VIDEO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.mp4$", re.I)
SAFE_STILL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.jpg$", re.I)
SAFE_VIDEO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}\.mp4$", re.I)

ALLOWED_TAGS: tuple[str, ...] = (
    "", "storm", "sunrise", "sunset", "lightning", "rainbow", "fog", "cloud", "other",
)
MAX_LABEL_LEN = 100
MIN_STILL_BYTES = 1024
MIN_VIDEO_BYTES = 1024

DEFAULT_CAM_IMAGE_DIR = "/home/dave/projects/weather_tl/images"
DEFAULT_CAM_ARCHIVE_DIR = "/home/dave/projects/weather_tl/archive"
DEFAULT_TIMELAPSE_ARCHIVE_DIR = "/home/dave/projects/weather_tl/timelapses"
DEFAULT_TIMELAPSE_VIDEO_PATH = "/home/dave/projects/weather_predictor/static/videos/latest_tl.mp4"
DEFAULT_THUMB_CACHE_DIR = "/tmp/weatherwall_cam_thumbs"
DEFAULT_THUMB_WIDTH = 320
DEFAULT_THUMB_QUALITY = 72

_PIN_LOCK = threading.Lock()


def default_config() -> dict[str, Path]:
    return {
        "live_dir": Path(os.path.expanduser(os.getenv("CAM_IMAGE_DIR") or DEFAULT_CAM_IMAGE_DIR)),
        "still_archive_dir": Path(os.path.expanduser(os.getenv("CAM_ARCHIVE_DIR") or DEFAULT_CAM_ARCHIVE_DIR)),
        "video_archive_dir": Path(os.path.expanduser(os.getenv("TIMELAPSE_ARCHIVE_DIR") or DEFAULT_TIMELAPSE_ARCHIVE_DIR)),
        "latest_video_path": Path(os.path.expanduser(os.getenv("TIMELAPSE_VIDEO_PATH") or DEFAULT_TIMELAPSE_VIDEO_PATH)),
        "thumb_cache_dir": Path(os.path.expanduser(os.getenv("CAM_THUMB_CACHE_DIR") or DEFAULT_THUMB_CACHE_DIR)),
    }


def _cfg(**overrides: Any) -> dict[str, Path]:
    base = default_config()
    for key in tuple(base.keys()):
        val = overrides.get(key)
        if val is not None:
            base[key] = Path(os.path.expanduser(str(val)))
    return base


def validate_day(day: str) -> str | None:
    if not isinstance(day, str) or not DATE_RE.match(day):
        return None
    try:
        datetime.date.fromisoformat(day)
        return day
    except ValueError:
        return None


def parse_capture_name(filename: str) -> str | None:
    if not isinstance(filename, str) or "/" in filename or "\\" in filename or ".." in filename:
        return None
    m = CAPTURE_RE.match(filename)
    if not m:
        return None
    hh, mm, ss = int(m.group(1)), int(m.group(2)), m.group(3)
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None
    if ss is not None and not (0 <= int(ss) <= 59):
        return None
    return f"{hh:02d}{mm:02d}" + (ss or "")


def format_hhmm_label(hhmm: str) -> str:
    if not hhmm or len(hhmm) < 4 or not hhmm[:4].isdigit():
        return hhmm or ""
    hh, mm = int(hhmm[:2]), int(hhmm[2:4])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return hhmm
    return f"{hh % 12 or 12}:{mm:02d} {'AM' if hh < 12 else 'PM'}"


def sanitize_label(raw: Any) -> str:
    if raw is None:
        return ""
    return " ".join(str(raw).replace("\x00", "").split())[:MAX_LABEL_LEN]


def sanitize_tag(raw: Any) -> str:
    if raw is None:
        return ""
    tag = str(raw).strip().lower()
    return tag if tag in ALLOWED_TAGS else "other"


def _is_within(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _mtime_day_aest(mtime: float) -> str:
    return datetime.datetime.fromtimestamp(mtime, TZ_AEST).strftime("%Y-%m-%d")


def _atomic_write_bytes(dest: Path, data: bytes, mode: int = 0o644) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _atomic_copy_file(src: Path, dest: Path, mode: int = 0o644) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    os.close(fd)
    try:
        shutil.copy2(src, tmp)
        os.chmod(tmp, mode)
        os.replace(tmp, dest)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_pins_meta(pinned_dir: Path) -> dict[str, dict[str, Any]]:
    mp = pinned_dir / "pins.json"
    if not mp.is_file():
        return {}
    try:
        raw = json.loads(mp.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): v for k, v in raw.items() if isinstance(v, dict)}
    except (OSError, ValueError):
        pass
    return {}


def _write_pins_meta(pinned_dir: Path, meta: dict[str, dict[str, Any]]) -> None:
    _atomic_write_bytes(pinned_dir / "pins.json", json.dumps(meta, indent=2, sort_keys=True).encode("utf-8") + b"\n")


def _pinned_set(pinned_dir: Path, pattern: re.Pattern[str]) -> dict[str, dict[str, Any]]:
    if not pinned_dir.is_dir():
        return {}
    meta = _read_pins_meta(pinned_dir)
    return {p.name: meta.get(p.name, {}) for p in pinned_dir.iterdir() if p.is_file() and pattern.match(p.name)}


def _scan_live_stills_by_day(live_dir: Path) -> dict[str, dict[str, tuple[Path, os.stat_result]]]:
    grouped: dict[str, dict[str, tuple[Path, os.stat_result]]] = {}
    if not live_dir.is_dir():
        return grouped
    for p in live_dir.iterdir():
        hhmm = parse_capture_name(p.name) if p.is_file() else None
        if not hhmm:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size >= MIN_STILL_BYTES:
            grouped.setdefault(_mtime_day_aest(st.st_mtime), {})[hhmm] = (p, st)
    return grouped


def _scan_archived_stills_for_day(still_archive_dir: Path, day: str) -> dict[str, tuple[Path, os.stat_result]]:
    found: dict[str, tuple[Path, os.stat_result]] = {}
    day_dir = still_archive_dir / day
    if not day_dir.is_dir() or not _is_within(day_dir, still_archive_dir):
        return found
    for p in day_dir.iterdir():
        hhmm = parse_capture_name(p.name) if p.is_file() else None
        if not hhmm:
            continue
        try:
            st = p.stat()
        except OSError:
            continue
        if st.st_size >= MIN_STILL_BYTES:
            found[hhmm] = (p, st)
    return found


def _latest_video_fallback_day(latest_video_path: Path) -> tuple[str | None, int | None, float | None]:
    if not latest_video_path.is_file():
        return None, None, None
    try:
        st = latest_video_path.stat()
    except OSError:
        return None, None, None
    if st.st_size < MIN_VIDEO_BYTES:
        return None, None, None
    return _mtime_day_aest(st.st_mtime), int(st.st_size), float(st.st_mtime)


def _pick_frame_pair(
    arch_pair: tuple[Path, os.stat_result] | None,
    live_pair: tuple[Path, os.stat_result] | None,
) -> tuple[Path, os.stat_result, str]:
    if arch_pair and not live_pair:
        return arch_pair[0], arch_pair[1], "archive"
    if live_pair and not arch_pair:
        return live_pair[0], live_pair[1], "live"
    assert arch_pair is not None and live_pair is not None
    if live_pair[1].st_mtime > arch_pair[1].st_mtime:
        return live_pair[0], live_pair[1], "live"
    return arch_pair[0], arch_pair[1], "archive"


def resolve_still_path(day: str, filename: str, **kwargs: Any) -> tuple[Path | None, str | None]:
    valid = validate_day(day)
    if not valid or not parse_capture_name(filename):
        return None, None
    cfg = _cfg(**kwargs)
    arch_pair = live_pair = None
    ac = cfg["still_archive_dir"] / valid / filename
    if ac.is_file() and _is_within(ac, cfg["still_archive_dir"]):
        try:
            st = ac.stat()
            if st.st_size >= MIN_STILL_BYTES:
                arch_pair = (ac, st)
        except OSError:
            pass
    lc = cfg["live_dir"] / filename
    if lc.is_file() and _is_within(lc, cfg["live_dir"]):
        try:
            st = lc.stat()
            if st.st_size >= MIN_STILL_BYTES and _mtime_day_aest(st.st_mtime) == valid:
                live_pair = (lc, st)
        except OSError:
            pass
    if not arch_pair and not live_pair:
        return None, None
    path, _, src = _pick_frame_pair(arch_pair, live_pair)
    return path, src


def resolve_timelapse_path(day: str, **kwargs: Any) -> Path | None:
    valid = validate_day(day)
    if not valid:
        return None
    cfg = _cfg(**kwargs)
    cand = cfg["video_archive_dir"] / f"{valid}.mp4"
    if cand.is_file() and _is_within(cand, cfg["video_archive_dir"]):
        try:
            if cand.stat().st_size >= MIN_VIDEO_BYTES:
                return cand
        except OSError:
            pass
    fb_day, _, _ = _latest_video_fallback_day(cfg["latest_video_path"])
    return cfg["latest_video_path"] if fb_day == valid else None


def resolve_pinned_path(kind: str, pin_id: str, **kwargs: Any) -> Path | None:
    if not isinstance(pin_id, str) or any(c in pin_id for c in ("/", "\\", "..", "\x00")):
        return None
    cfg = _cfg(**kwargs)
    if kind == "still" and SAFE_STILL_NAME_RE.match(pin_id):
        root = cfg["still_archive_dir"] / "pinned"
    elif kind == "video" and SAFE_VIDEO_NAME_RE.match(pin_id):
        root = cfg["video_archive_dir"] / "pinned"
    else:
        return None
    cand = root / pin_id
    return cand if cand.is_file() and _is_within(cand, root) else None


def list_archive_days(**kwargs: Any) -> dict[str, Any]:
    cfg = _cfg(**kwargs)
    live_by_day = _scan_live_stills_by_day(cfg["live_dir"])
    pinned_stills = _pinned_set(cfg["still_archive_dir"] / "pinned", SAFE_STILL_NAME_RE)
    pinned_videos = _pinned_set(cfg["video_archive_dir"] / "pinned", SAFE_VIDEO_NAME_RE)
    all_days: set[str] = set(live_by_day.keys())

    if cfg["still_archive_dir"].is_dir():
        for entry in cfg["still_archive_dir"].iterdir():
            if entry.is_dir() and validate_day(entry.name):
                all_days.add(entry.name)

    dated_videos: dict[str, tuple[int, float]] = {}
    if cfg["video_archive_dir"].is_dir():
        for entry in cfg["video_archive_dir"].iterdir():
            day = validate_day(entry.name[:-4]) if entry.is_file() and entry.name.endswith(".mp4") else None
            if not day:
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            if st.st_size >= MIN_VIDEO_BYTES:
                dated_videos[day] = (int(st.st_size), float(st.st_mtime))
                all_days.add(day)

    fb_day, fb_size, fb_mtime = _latest_video_fallback_day(cfg["latest_video_path"])
    if fb_day and fb_day not in dated_videos and fb_size is not None and fb_mtime is not None:
        dated_videos[fb_day] = (fb_size, fb_mtime)
        all_days.add(fb_day)

    pin_counts: dict[str, int] = {}
    for pname, pmeta in pinned_stills.items():
        m = PIN_STILL_RE.match(pname)
        d = validate_day(str(pmeta.get("date") or "")) or (validate_day(m.group(1)) if m else None)
        if d:
            pin_counts[d] = pin_counts.get(d, 0) + 1

    days_out: list[dict[str, Any]] = []
    tot_stills = tot_still_b = tot_vid_b = 0
    for day in sorted(all_days, reverse=True):
        arch = _scan_archived_stills_for_day(cfg["still_archive_dir"], day)
        live = live_by_day.get(day, {})
        keys = sorted(set(arch) | set(live))
        vid = dated_videos.get(day)
        if not keys and vid is None:
            continue
        day_b = sum(int(_pick_frame_pair(arch.get(k), live.get(k))[1].st_size) for k in keys)
        cover = _pick_frame_pair(arch.get(keys[len(keys) // 2]), live.get(keys[len(keys) // 2]))[0].name if keys else None
        tot_stills += len(keys)
        tot_still_b += day_b
        if vid:
            tot_vid_b += vid[0]
        days_out.append({
            "date": day,
            "still_count": len(keys),
            "still_bytes": day_b,
            "has_live": bool(live),
            "has_archived_stills": bool(arch),
            "first_hhmm": keys[0] if keys else None,
            "last_hhmm": keys[-1] if keys else None,
            "first_time": format_hhmm_label(keys[0]) if keys else None,
            "last_time": format_hhmm_label(keys[-1]) if keys else None,
            "cover_frame": cover,
            "cover_thumb_url": f"/api/cam/archive/stills/{day}/{cover}?thumb=1" if cover else None,
            "has_timelapse": vid is not None,
            "timelapse_bytes": vid[0] if vid else None,
            "timelapse_mtime": int(vid[1]) if vid else None,
            "timelapse_url": f"/api/cam/archive/timelapses/{day}.mp4" if vid else None,
            "timelapse_pinned": f"{day}.mp4" in pinned_videos,
            "pinned_still_count": pin_counts.get(day, 0),
        })

    return {
        "days": days_out,
        "counts": {
            "days": len(days_out),
            "stills": tot_stills,
            "timelapses": len(dated_videos),
            "pinned_stills": len(pinned_stills),
            "pinned_videos": len(pinned_videos),
        },
        "storage_bytes": {"stills": tot_still_b, "timelapses": tot_vid_b},
        "tags": [t for t in ALLOWED_TAGS if t],
    }


def list_day_frames(day: str, **kwargs: Any) -> dict[str, Any] | None:
    valid = validate_day(day)
    if not valid:
        return None
    cfg = _cfg(**kwargs)
    arch = _scan_archived_stills_for_day(cfg["still_archive_dir"], valid)
    live = _scan_live_stills_by_day(cfg["live_dir"]).get(valid, {})
    pinned_stills = _pinned_set(cfg["still_archive_dir"] / "pinned", SAFE_STILL_NAME_RE)
    pinned_videos = _pinned_set(cfg["video_archive_dir"] / "pinned", SAFE_VIDEO_NAME_RE)

    frames = []
    for hhmm in sorted(set(arch) | set(live)):
        path, st, src = _pick_frame_pair(arch.get(hhmm), live.get(hhmm))
        pin_id = f"{valid}_{hhmm}.jpg"
        pm = pinned_stills.get(pin_id)
        frames.append({
            "hhmm": hhmm,
            "time_label": format_hhmm_label(hhmm),
            "filename": path.name,
            "source": src,
            "size_bytes": int(st.st_size),
            "mtime": int(st.st_mtime),
            "url": f"/api/cam/archive/stills/{valid}/{path.name}",
            "thumb_url": f"/api/cam/archive/stills/{valid}/{path.name}?thumb=1",
            "pinned": pm is not None,
            "pin_id": pin_id if pm is not None else None,
            "pin_label": str(pm.get("label") or "") if pm is not None else "",
            "pin_tag": str(pm.get("tag") or "") if pm is not None else "",
        })

    tl_info = None
    tl_path = resolve_timelapse_path(valid, **kwargs)
    if tl_path is not None:
        try:
            st = tl_path.stat()
            vid_id = f"{valid}.mp4"
            vm = pinned_videos.get(vid_id)
            tl_info = {
                "date": valid,
                "filename": vid_id,
                "size_bytes": int(st.st_size),
                "mtime": int(st.st_mtime),
                "url": f"/api/cam/archive/timelapses/{vid_id}",
                "pinned": vm is not None,
                "pin_id": vid_id if vm is not None else None,
                "pin_label": str(vm.get("label") or "") if vm is not None else "",
                "pin_tag": str(vm.get("tag") or "") if vm is not None else "",
            }
        except OSError:
            tl_info = None

    return {
        "date": valid,
        "still_count": len(frames),
        "has_live": any(f["source"] == "live" for f in frames),
        "frames": frames,
        "timelapse": tl_info,
    }


def list_pins(**kwargs: Any) -> dict[str, Any]:
    cfg = _cfg(**kwargs)
    still_dir = cfg["still_archive_dir"] / "pinned"
    video_dir = cfg["video_archive_dir"] / "pinned"
    still_meta = _read_pins_meta(still_dir) if still_dir.is_dir() else {}
    video_meta = _read_pins_meta(video_dir) if video_dir.is_dir() else {}

    stills: list[dict[str, Any]] = []
    if still_dir.is_dir():
        for p in still_dir.iterdir():
            if not p.is_file() or not SAFE_STILL_NAME_RE.match(p.name):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            mi = still_meta.get(p.name)
            parsed = PIN_STILL_RE.match(p.name)
            day = (mi or {}).get("date") or (parsed.group(1) if parsed else _mtime_day_aest(st.st_mtime))
            hhmm = (mi or {}).get("hhmm") or (parsed.group(2) if parsed else "")
            stills.append({
                "id": p.name,
                "kind": "still",
                "date": day,
                "hhmm": hhmm,
                "time_label": format_hhmm_label(hhmm) if hhmm else "",
                "label": str((mi or {}).get("label") or ""),
                "tag": str((mi or {}).get("tag") or ""),
                "pinned_at": (mi or {}).get("pinned_at"),
                "pinned_by": (mi or {}).get("pinned_by") or "",
                "manual": mi is None,
                "size_bytes": int(st.st_size),
                "mtime": int(st.st_mtime),
                "url": f"/api/cam/archive/pinned/still/{p.name}",
                "thumb_url": f"/api/cam/archive/pinned/still/{p.name}?thumb=1",
            })
    stills.sort(key=lambda x: (x["date"] or "", x["hhmm"] or "", x["id"]), reverse=True)

    videos: list[dict[str, Any]] = []
    if video_dir.is_dir():
        for p in video_dir.iterdir():
            if not p.is_file() or not SAFE_VIDEO_NAME_RE.match(p.name):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            mi = video_meta.get(p.name)
            parsed = PIN_VIDEO_RE.match(p.name)
            day = (mi or {}).get("date") or (parsed.group(1) if parsed else _mtime_day_aest(st.st_mtime))
            videos.append({
                "id": p.name,
                "kind": "video",
                "date": day,
                "label": str((mi or {}).get("label") or ""),
                "tag": str((mi or {}).get("tag") or ""),
                "pinned_at": (mi or {}).get("pinned_at"),
                "pinned_by": (mi or {}).get("pinned_by") or "",
                "manual": mi is None,
                "size_bytes": int(st.st_size),
                "mtime": int(st.st_mtime),
                "url": f"/api/cam/archive/pinned/video/{p.name}",
            })
    videos.sort(key=lambda x: (x["date"] or "", x["id"]), reverse=True)

    return {
        "stills": stills,
        "videos": videos,
        "counts": {"stills": len(stills), "videos": len(videos)},
        "tags": [t for t in ALLOWED_TAGS if t],
    }


def pin_still(
    day: str,
    filename: str,
    *,
    label: str = "",
    tag: str = "",
    pinned_by: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    valid = validate_day(day)
    hhmm = parse_capture_name(filename)
    if not valid or not hhmm:
        raise ValueError("Invalid date or still filename")

    src, _ = resolve_still_path(valid, filename, **kwargs)
    pinned_dir = _cfg(**kwargs)["still_archive_dir"] / "pinned"
    pin_id = f"{valid}_{hhmm}.jpg"
    dest = pinned_dir / pin_id
    if src is None and not dest.is_file():
        raise FileNotFoundError(f"Still {filename} not found for {valid}")

    clean_label, clean_tag = sanitize_label(label), sanitize_tag(tag)
    now_iso = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")

    with _PIN_LOCK:
        pinned_dir.mkdir(parents=True, exist_ok=True)
        if src is not None:
            _atomic_copy_file(src, dest)
        meta = _read_pins_meta(pinned_dir)
        prev = meta.get(pin_id, {})
        meta[pin_id] = {
            "date": valid,
            "hhmm": hhmm,
            "source_filename": filename,
            "label": clean_label,
            "tag": clean_tag,
            "pinned_at": prev.get("pinned_at") or now_iso,
            "updated_at": now_iso,
            "pinned_by": str(pinned_by or prev.get("pinned_by") or ""),
        }
        _write_pins_meta(pinned_dir, meta)

    return {
        "id": pin_id,
        "kind": "still",
        "date": valid,
        "hhmm": hhmm,
        "time_label": format_hhmm_label(hhmm),
        "label": clean_label,
        "tag": clean_tag,
        "size_bytes": int(dest.stat().st_size),
        "url": f"/api/cam/archive/pinned/still/{pin_id}",
        "thumb_url": f"/api/cam/archive/pinned/still/{pin_id}?thumb=1",
    }


def pin_timelapse(
    day: str,
    *,
    label: str = "",
    tag: str = "",
    pinned_by: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    valid = validate_day(day)
    if not valid:
        raise ValueError("Invalid date")

    src = resolve_timelapse_path(valid, **kwargs)
    pinned_dir = _cfg(**kwargs)["video_archive_dir"] / "pinned"
    pin_id = f"{valid}.mp4"
    dest = pinned_dir / pin_id
    if src is None and not dest.is_file():
        raise FileNotFoundError(f"Timelapse not found for {valid}")

    clean_label, clean_tag = sanitize_label(label), sanitize_tag(tag)
    now_iso = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")

    with _PIN_LOCK:
        pinned_dir.mkdir(parents=True, exist_ok=True)
        if src is not None:
            _atomic_copy_file(src, dest)
        meta = _read_pins_meta(pinned_dir)
        prev = meta.get(pin_id, {})
        meta[pin_id] = {
            "date": valid,
            "label": clean_label,
            "tag": clean_tag,
            "pinned_at": prev.get("pinned_at") or now_iso,
            "updated_at": now_iso,
            "pinned_by": str(pinned_by or prev.get("pinned_by") or ""),
        }
        _write_pins_meta(pinned_dir, meta)

    return {
        "id": pin_id,
        "kind": "video",
        "date": valid,
        "label": clean_label,
        "tag": clean_tag,
        "size_bytes": int(dest.stat().st_size),
        "url": f"/api/cam/archive/pinned/video/{pin_id}",
    }


def update_pin_meta(
    kind: str,
    pin_id: str,
    *,
    label: str = "",
    tag: str = "",
    updated_by: str = "",
    **kwargs: Any,
) -> dict[str, Any]:
    target = resolve_pinned_path(kind, pin_id, **kwargs)
    if target is None:
        raise FileNotFoundError(f"Pinned {kind} '{pin_id}' not found")
    pinned_dir = target.parent
    clean_label, clean_tag = sanitize_label(label), sanitize_tag(tag)
    now_iso = datetime.datetime.now(TZ_AEST).isoformat(timespec="seconds")

    with _PIN_LOCK:
        meta = _read_pins_meta(pinned_dir)
        entry = dict(meta.get(pin_id) or {})
        if "date" not in entry:
            m = PIN_STILL_RE.match(pin_id) if kind == "still" else PIN_VIDEO_RE.match(pin_id)
            entry["date"] = m.group(1) if m else _mtime_day_aest(target.stat().st_mtime)
        if kind == "still" and "hhmm" not in entry:
            m = PIN_STILL_RE.match(pin_id)
            if m:
                entry["hhmm"] = m.group(2)
        entry["label"] = clean_label
        entry["tag"] = clean_tag
        entry.setdefault("pinned_at", now_iso)
        entry["updated_at"] = now_iso
        if updated_by:
            entry.setdefault("pinned_by", updated_by)
        meta[pin_id] = entry
        _write_pins_meta(pinned_dir, meta)

    return {"id": pin_id, "kind": kind, "label": clean_label, "tag": clean_tag, "date": entry["date"]}


def unpin_item(kind: str, pin_id: str, **kwargs: Any) -> bool:
    target = resolve_pinned_path(kind, pin_id, **kwargs)
    if target is None:
        return False
    pinned_dir = target.parent
    with _PIN_LOCK:
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        meta = _read_pins_meta(pinned_dir)
        if pin_id in meta:
            meta.pop(pin_id, None)
            _write_pins_meta(pinned_dir, meta)
    return True


def get_or_build_thumbnail(
    src_path: Path,
    *,
    thumb_dir: str | Path | None = None,
    width: int = DEFAULT_THUMB_WIDTH,
    quality: int = DEFAULT_THUMB_QUALITY,
) -> tuple[bytes, str]:
    w = max(80, min(640, int(width)))
    q = max(40, min(90, int(quality)))
    st = src_path.stat()
    key = f"{src_path.resolve()}|{st.st_mtime_ns}|{st.st_size}|{w}|{q}".encode("utf-8")
    digest = hashlib.sha1(key).hexdigest()[:20]
    tdir = Path(os.path.expanduser(str(thumb_dir or default_config()["thumb_cache_dir"])))
    cache_file = tdir / f"weatherwall_cam_thumb_{digest}.jpg"

    if cache_file.is_file():
        try:
            data = cache_file.read_bytes()
            if len(data) > 256:
                return data, "hit"
        except OSError:
            pass

    with Image.open(src_path) as raw:
        rgb = ImageOps.exif_transpose(raw).convert("RGB")
        rgb.thumbnail((w, w), Image.Resampling.LANCZOS)
        buf = BytesIO()
        rgb.save(buf, format="JPEG", quality=q, optimize=True, progressive=True)
        out = buf.getvalue()

    try:
        _atomic_write_bytes(cache_file, out)
    except OSError:
        pass
    return out, "miss"


def prune_thumbnail_cache(
    *,
    thumb_dir: str | Path | None = None,
    max_age_s: float = 7 * 86400.0,
) -> int:
    tdir = Path(os.path.expanduser(str(thumb_dir or default_config()["thumb_cache_dir"])))
    if not tdir.is_dir():
        return 0
    now_ts = time.time()
    removed = 0
    for p in tdir.glob("weatherwall_cam_thumb_*.jpg"):
        try:
            if (now_ts - p.stat().st_mtime) > max_age_s:
                p.unlink()
                removed += 1
        except OSError:
            continue
    return removed
