import datetime
import os
import shutil
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image

sys.path.insert(0, "/home/dave/WeatherWall")
import cam_archive as ca


def _make_jpg(path: Path, color=(80, 140, 210), size=(640, 480), ts: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="JPEG", quality=85)
    if path.stat().st_size < ca.MIN_STILL_BYTES:
        path.write_bytes(path.read_bytes() + b"\x00" * ca.MIN_STILL_BYTES)
    if ts is not None:
        os.utime(path, (ts, ts))


def _make_mp4(path: Path, payload: bytes = b"mp4", ts: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload * 512)
    if ts is not None:
        os.utime(path, (ts, ts))


def _aest_ts(day: str, hh: int, mm: int) -> float:
    d = datetime.date.fromisoformat(day)
    return datetime.datetime(d.year, d.month, d.day, hh, mm, tzinfo=ca.TZ_AEST).timestamp()


class TestCamArchive(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.cfg = {
            "live_dir": root / "images",
            "still_archive_dir": root / "archive",
            "video_archive_dir": root / "timelapses",
            "latest_video_path": root / "videos" / "latest_tl.mp4",
            "thumb_cache_dir": root / "thumbs",
        }
        for k in ("live_dir", "still_archive_dir", "video_archive_dir", "thumb_cache_dir"):
            self.cfg[k].mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.td.cleanup()

    def test_merges_live_and_archived_without_duplicates(self):
        day = "2026-12-09"
        _make_jpg(self.cfg["still_archive_dir"] / day / "capture_0500.jpg", ts=_aest_ts(day, 5, 0))
        _make_jpg(self.cfg["still_archive_dir"] / day / "capture_0505.jpg", ts=_aest_ts(day, 5, 5))
        _make_jpg(self.cfg["live_dir"] / "capture_0505.jpg", ts=_aest_ts(day, 5, 5) + 10)
        _make_jpg(self.cfg["live_dir"] / "capture_0510.jpg", ts=_aest_ts(day, 5, 10))

        manifest = ca.list_day_frames(day, **self.cfg)
        self.assertEqual([f["hhmm"] for f in manifest["frames"]], ["0500", "0505", "0510"])
        self.assertEqual(manifest["frames"][0]["source"], "archive")
        self.assertEqual(manifest["frames"][1]["source"], "live")
        self.assertEqual(manifest["frames"][2]["time_label"], "5:10 AM")
        _, src = ca.resolve_still_path(day, "capture_0505.jpg", **self.cfg)
        self.assertEqual(src, "live")

    def test_live_frames_grouped_by_mtime_date(self):
        _make_jpg(self.cfg["live_dir"] / "capture_0600.jpg", ts=_aest_ts("2026-12-08", 6, 0))
        _make_jpg(self.cfg["live_dir"] / "capture_0605.jpg", ts=_aest_ts("2026-12-09", 6, 5))

        summary = ca.list_archive_days(**self.cfg)
        self.assertEqual([d["date"] for d in summary["days"]], ["2026-12-09", "2026-12-08"])
        self.assertTrue(all(d["has_live"] for d in summary["days"]))

    def test_path_traversal_and_bad_names_rejected(self):
        self.assertEqual(ca.resolve_still_path("../etc", "capture_0500.jpg", **self.cfg), (None, None))
        self.assertEqual(ca.resolve_still_path("2026-02-30", "capture_0500.jpg", **self.cfg), (None, None))
        self.assertEqual(ca.resolve_still_path("2026-12-09", "../secret.jpg", **self.cfg), (None, None))
        self.assertEqual(ca.resolve_still_path("2026-12-09", "capture_2599.jpg", **self.cfg), (None, None))
        self.assertEqual(ca.resolve_still_path("2026-12-09", "random.jpg", **self.cfg), (None, None))
        self.assertIsNone(ca.resolve_timelapse_path("../../etc/passwd", **self.cfg))
        self.assertIsNone(ca.resolve_pinned_path("still", "../escape.jpg", **self.cfg))
        self.assertIsNone(ca.resolve_pinned_path("video", "notes.txt", **self.cfg))
        self.assertIsNone(ca.resolve_pinned_path("other", "2026-12-09.mp4", **self.cfg))

    def test_pin_still_survives_prune_and_renames(self):
        day = "2026-12-09"
        _make_jpg(self.cfg["still_archive_dir"] / day / "capture_0615.jpg", ts=_aest_ts(day, 6, 15))
        pinned = ca.pin_still(day, "capture_0615.jpg", label="Pink dawn", tag="sunrise", pinned_by="dave", **self.cfg)
        self.assertEqual(pinned["id"], "2026-12-09_0615.jpg")

        shutil.rmtree(self.cfg["still_archive_dir"] / day)
        self.assertIsNotNone(ca.resolve_pinned_path("still", pinned["id"], **self.cfg))

        updated = ca.update_pin_meta("still", pinned["id"], label="Vivid sunrise", tag="SUNRISE", **self.cfg)
        self.assertEqual((updated["label"], updated["tag"]), ("Vivid sunrise", "sunrise"))

        self.assertEqual(ca.list_pins(**self.cfg)["stills"][0]["label"], "Vivid sunrise")
        self.assertTrue(ca.unpin_item("still", pinned["id"], **self.cfg))
        self.assertFalse(ca.unpin_item("still", pinned["id"], **self.cfg))

    def test_pin_timelapse_and_manual_file_discovery(self):
        _make_mp4(self.cfg["video_archive_dir"] / "2026-12-08.mp4", ts=_aest_ts("2026-12-08", 20, 0))
        _make_mp4(self.cfg["video_archive_dir"] / "pinned" / "supercell.mp4", ts=_aest_ts("2026-11-20", 18, 0))

        pinned = ca.pin_timelapse("2026-12-08", label="Afternoon storm", tag="storm", pinned_by="dave", **self.cfg)
        self.assertEqual(pinned["id"], "2026-12-08.mp4")

        pins = ca.list_pins(**self.cfg)
        self.assertEqual(pins["counts"]["videos"], 2)
        by_id = {v["id"]: v for v in pins["videos"]}
        self.assertFalse(by_id["2026-12-08.mp4"]["manual"])
        self.assertTrue(by_id["supercell.mp4"]["manual"])

    def test_latest_timelapse_fallback(self):
        _make_mp4(self.cfg["latest_video_path"], ts=_aest_ts("2026-12-08", 20, 0))
        self.assertEqual(ca.resolve_timelapse_path("2026-12-08", **self.cfg), self.cfg["latest_video_path"])
        day0 = ca.list_archive_days(**self.cfg)["days"][0]
        self.assertEqual((day0["date"], day0["has_timelapse"]), ("2026-12-08", True))

    def test_thumbnail_generation_and_cache_hit(self):
        src = self.cfg["live_dir"] / "capture_0630.jpg"
        _make_jpg(src, size=(1600, 1200), ts=_aest_ts("2026-12-09", 6, 30))

        b1, s1 = ca.get_or_build_thumbnail(src, thumb_dir=self.cfg["thumb_cache_dir"], width=320)
        b2, s2 = ca.get_or_build_thumbnail(src, thumb_dir=self.cfg["thumb_cache_dir"], width=320)
        self.assertEqual((s1, s2), ("miss", "hit"))
        self.assertEqual(b1, b2)
        self.assertEqual(Image.open(BytesIO(b1)).size, (320, 240))

    def test_prune_old_thumbnails(self):
        old_t = self.cfg["thumb_cache_dir"] / "weatherwall_cam_thumb_old.jpg"
        new_t = self.cfg["thumb_cache_dir"] / "weatherwall_cam_thumb_new.jpg"
        old_t.write_bytes(b"x" * 512)
        new_t.write_bytes(b"x" * 512)
        old_ts = datetime.datetime.now(ca.TZ_AEST).timestamp() - 10 * 86400
        os.utime(old_t, (old_ts, old_ts))

        self.assertEqual(ca.prune_thumbnail_cache(thumb_dir=self.cfg["thumb_cache_dir"], max_age_s=7 * 86400), 1)
        self.assertFalse(old_t.exists())
        self.assertTrue(new_t.exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
