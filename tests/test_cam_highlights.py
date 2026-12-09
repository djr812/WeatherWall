import datetime
import os
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, "/home/dave/WeatherWall")
import cam_archive as ca
import cam_highlights as ch


def _aest_ts(day: str, hh: int, mm: int) -> int:
    d = datetime.date.fromisoformat(day)
    return int(datetime.datetime(d.year, d.month, d.day, hh, mm, tzinfo=ca.TZ_AEST).timestamp())


def _make_jpg(path: Path, color=(70, 120, 190), ts: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (320, 240), color).save(path, format="JPEG", quality=80)
    if path.stat().st_size < ca.MIN_STILL_BYTES:
        path.write_bytes(path.read_bytes() + b"\x00" * ca.MIN_STILL_BYTES)
    if ts is not None:
        os.utime(path, (ts, ts))


def _frames_range(day: str, start_h: int, start_m: int, count: int) -> list[dict]:
    base = _aest_ts(day, start_h, start_m)
    out = []
    for i in range(count):
        dt = datetime.datetime.fromtimestamp(base + i * 300, ca.TZ_AEST)
        hhmm = dt.strftime("%H%M")
        out.append({"hhmm": hhmm, "filename": f"capture_{hhmm}.jpg"})
    return out


def _metric_row(day: str, hh: int, mm: int, **kw) -> dict:
    base = {
        "ts": _aest_ts(day, hh, mm),
        "hhmm": f"{hh:02d}{mm:02d}",
        "temp_c": 24.0,
        "dewpoint_c": 16.0,
        "humidity": 65.0,
        "rain_mm": 0.0,
        "rain_rate_mmh": 0.0,
        "gust_kmh": 12.0,
        "wind_kmh": 6.0,
        "baro_hpa": 1013.0,
        "rad_wm2": 400.0,
        "max_rad_wm2": 500.0,
        "strikes": 0,
        "lightning_km": None,
    }
    base.update(kw)
    return base


class _FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=None):
        return None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, rows):
        self._rows = rows

    def cursor(self):
        return _FakeCursor(self._rows)

    def close(self):
        return None


class TestCamHighlights(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.hdir = root / "highlights"
        self.cfg = {
            "live_dir": root / "images",
            "still_archive_dir": root / "archive",
            "video_archive_dir": root / "timelapses",
            "latest_video_path": root / "videos" / "latest_tl.mp4",
            "thumb_cache_dir": root / "thumbs",
        }
        for p in (self.hdir, self.cfg["live_dir"], self.cfg["still_archive_dir"], self.cfg["video_archive_dir"]):
            p.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.td.cleanup()

    def test_normalize_us_units(self):
        raw = {
            "dateTime": _aest_ts("2026-12-09", 15, 0),
            "usUnits": 1,
            "outTemp": 68.0,
            "dewpoint": 59.0,
            "outHumidity": 75.0,
            "rain": 0.5,
            "rainRate": 1.0,
            "windGust": 25.0,
            "windSpeed": 10.0,
            "barometer": 29.92,
            "radiation": 600.0,
            "maxSolarRad": 750.0,
            "lightning_strike_count": 4,
            "lightning_distance": 5.0,
        }
        r = ch.normalize_weewx_row(raw)
        self.assertAlmostEqual(r["temp_c"], 20.0, places=2)
        self.assertAlmostEqual(r["rain_mm"], 12.7, places=2)
        self.assertAlmostEqual(r["gust_kmh"], 40.23, places=1)
        self.assertAlmostEqual(r["baro_hpa"], 1013.2, places=1)
        self.assertAlmostEqual(r["lightning_km"], 8.05, places=1)

    def test_storm_dedupes_overlapping_gust_and_downpour(self):
        day = "2026-12-09"
        frames = _frames_range(day, 14, 0, 24)  # 2:00 PM - 3:55 PM
        rows = [_metric_row(day, 14 + (i * 5) // 60, (i * 5) % 60) for i in range(24)]
        for i in (10, 11, 12):  # 2:50 - 3:00 PM intense storm
            rows[i].update(strikes=6, lightning_km=4.0, rain_mm=3.5, rain_rate_mmh=42.0, gust_kmh=55.0)

        cands = ch.detect_day_candidates(day, frames, rows, now_ts=_aest_ts(day, 16, 30))
        severe = [c for c in cands if c["kind"] in ("storm", "gust_front", "downpour")]
        self.assertEqual(len(severe), 1)
        self.assertEqual(severe[0]["kind"], "storm")
        self.assertIn("lightning", severe[0]["blurb"])

    def test_sunrise_and_mist_detection(self):
        day = "2026-12-09"
        frames = _frames_range(day, 5, 0, 24)  # 5:00 AM - 6:55 AM
        rows = []
        for i in range(24):
            hh, mm = 5 + (i * 5) // 60, (i * 5) % 60
            mrad = 40.0 + i * 20.0
            hum = 96.0 if i < 6 else 80.0
            dew = 19.5 if i < 6 else 16.0
            rows.append(_metric_row(day, hh, mm, temp_c=20.0, dewpoint_c=dew, humidity=hum, rad_wm2=mrad * 0.85, max_rad_wm2=mrad))

        cands = ch.detect_day_candidates(day, frames, rows, now_ts=_aest_ts(day, 7, 30))
        kinds = {c["kind"] for c in cands}
        self.assertIn("sunrise", kinds)
        self.assertIn("mist", kinds)

    def test_gust_front_and_downpour_standalone(self):
        day = "2026-12-09"
        frames = _frames_range(day, 10, 0, 60)  # 10:00 AM - 2:55 PM
        rows = [_metric_row(day, 10 + (i * 5) // 60, (i * 5) % 60, temp_c=29.0) for i in range(60)]
        # Morning downpour at 11:00 AM
        for i in (12, 13, 14):
            rows[i].update(rain_mm=2.0, rain_rate_mmh=24.0)
        # Afternoon dry gust front at 2:00 PM
        for i in (48, 49):
            rows[i].update(gust_kmh=46.0, temp_c=23.5)

        cands = ch.detect_day_candidates(day, frames, rows, now_ts=_aest_ts(day, 15, 30))
        kinds = {c["kind"] for c in cands}
        self.assertIn("downpour", kinds)
        self.assertIn("gust_front", kinds)

    def test_post_shower_sunset(self):
        day = "2026-12-08"
        frames = _frames_range(day, 11, 0, 90)  # 11:00 AM - 6:25 PM (>6h)
        rows = []
        for i in range(90):
            hh, mm = 11 + (i * 5) // 60, (i * 5) % 60
            # Afternoon shower at 4:00 PM, clearing sunset 5:15 - 6:25 PM
            rain = 2.5 if i == 60 else 0.0
            mrad = max(10.0, 200.0 - max(0, i - 72) * 11.0)
            rad = mrad * (0.65 if i % 2 == 0 else 0.45)
            rows.append(_metric_row(day, hh, mm, rain_mm=rain, rad_wm2=rad, max_rad_wm2=mrad))

        cands = ch.detect_day_candidates(day, frames, rows, now_ts=_aest_ts(day, 20, 0))
        sunsets = [c for c in cands if c["kind"] == "sunset"]
        self.assertEqual(len(sunsets), 1)
        self.assertEqual(sunsets[0]["title"], "Post-Shower Sunset")

    def test_build_reuse_pin_and_dismiss_end_to_end(self):
        day = "2026-12-09"
        raw_rows = []
        for i in range(10):
            hh, mm = 14, i * 5
            ts = _aest_ts(day, hh, mm)
            _make_jpg(self.cfg["still_archive_dir"] / day / f"capture_{hh:02d}{mm:02d}.jpg", color=(40 + i * 15, 80, 140), ts=ts)
            raw_rows.append({
                "dateTime": ts, "usUnits": 1, "outTemp": 75.0, "dewpoint": 66.0, "outHumidity": 80.0,
                "rain": 0.12 if i in (4, 5, 6) else 0.0, "rainRate": 1.4 if i in (4, 5, 6) else 0.0,
                "windGust": 32.0 if i in (4, 5) else 8.0, "windSpeed": 12.0, "barometer": 29.80,
                "radiation": 200.0, "maxSolarRad": 700.0,
                "lightning_strike_count": 5 if i == 5 else 0, "lightning_distance": 3.0 if i == 5 else None,
            })

        conn = _FakeConn(raw_rows)
        r1 = ch.scan_and_build(dates=[day], hdir=self.hdir, conn=conn, **self.cfg)
        self.assertEqual(len(r1["built"]), 1)
        self.assertEqual(r1["errors"], [])
        cid = r1["built"][0]
        self.assertIsNotNone(ch.resolve_highlight_media(cid, "video", hdir=self.hdir))
        self.assertIsNotNone(ch.resolve_highlight_media(cid, "poster", hdir=self.hdir))

        # Second scan with unchanged frames reuses existing MP4
        r2 = ch.scan_and_build(dates=[day], hdir=self.hdir, conn=conn, **self.cfg)
        self.assertEqual(r2["built"], [])
        self.assertEqual(r2["reused"], [cid])

        # Pin copies clip into timelapses/pinned/
        pinned = ch.pin_highlight(cid, label="Big storm", tag="storm", pinned_by="dave", hdir=self.hdir, **self.cfg)
        self.assertEqual(pinned["id"], f"{cid}.mp4")
        self.assertTrue(ch.list_highlights(hdir=self.hdir, **self.cfg)["clips"][0]["pinned"])
        self.assertEqual(ca.list_pins(**self.cfg)["counts"]["videos"], 1)

        # Dismiss removes clip and prevents rebuild
        self.assertTrue(ch.dismiss_highlight(cid, hdir=self.hdir))
        self.assertEqual(ch.list_highlights(hdir=self.hdir, **self.cfg)["clips"], [])
        r3 = ch.scan_and_build(dates=[day], hdir=self.hdir, conn=conn, **self.cfg)
        self.assertIn(cid, r3["skipped_dismissed"])

    def test_clip_id_path_guards(self):
        self.assertIsNone(ch.validate_clip_id("../escape"))
        self.assertIsNone(ch.validate_clip_id("bad/id"))
        self.assertIsNone(ch.resolve_highlight_media("../etc/passwd", "video", hdir=self.hdir))
        self.assertIsNone(ch.resolve_highlight_media("2026-12-09_storm_1400", "other", hdir=self.hdir))


    def test_frozen_overnight_frames_trimmed_and_golden_cloudy_sunrise(self):
        day = "2026-12-09"
        # 6 frozen dark overnight frames (05:25..05:50) + 14 live frames (05:55..07:00)
        frames = _frames_range(day, 5, 25, 20)
        rows = []
        visuals = {}
        for i, f in enumerate(frames):
            hh, mm = int(f["hhmm"][:2]), int(f["hhmm"][2:])
            mrad = 30.0 + i * 18.0
            rad = mrad * 0.52  # partly cloudy (< 0.72 clear threshold)
            rows.append(_metric_row(day, hh, mm, temp_c=20.0, rad_wm2=rad, max_rad_wm2=mrad))
            if i < 6:
                visuals[f["filename"]] = {"luma": 42.7, "warm": 0.7, "gold_pct": 0.0, "sun_pct": 0.0, "dark_pct": 100.0, "diff_prev": 999.0 if i == 0 else 0.0, "frozen": i > 0}
            elif f["hhmm"] == "0605":
                visuals[f["filename"]] = {"luma": 166.0, "warm": 2.0, "gold_pct": 17.4, "sun_pct": 3.2, "dark_pct": 0.0, "diff_prev": 14.0, "frozen": False}
            else:
                visuals[f["filename"]] = {"luma": 160.0, "warm": -3.0, "gold_pct": 2.0, "sun_pct": 1.0, "dark_pct": 0.0, "diff_prev": 12.0, "frozen": False}

        cands = ch.detect_day_candidates(day, frames, rows, visuals=visuals, now_ts=_aest_ts(day, 7, 30))
        sr = [c for c in cands if c["kind"] == "sunrise"]
        self.assertEqual(len(sr), 1)
        self.assertEqual(sr[0]["title"], "Golden Cloudy Sunrise")
        self.assertEqual(sr[0]["start_hhmm"], "0555")
        self.assertEqual(sr[0]["poster_filename"], "capture_0605.jpg")


if __name__ == "__main__":
    unittest.main(verbosity=2)
