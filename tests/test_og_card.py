import datetime
import os
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

from PIL import Image

sys.path.insert(0, "/home/dave/WeatherWall")
import og_card as og


class TestOgCard(unittest.TestCase):
    def _open_jpeg(self, data: bytes) -> Image.Image:
        im = Image.open(BytesIO(data))
        self.assertEqual(im.format, "JPEG")
        self.assertEqual(im.size, (1200, 630))
        return im

    def test_day_card_with_live_cam_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            cam_path = Path(td) / "capture_20261209_090000.jpg"
            # Bright blue sky synthetic snapshot
            sky = Image.new("RGB", (1920, 1080), (72, 145, 220))
            sky.save(cam_path, format="JPEG", quality=85)

            data, info = og.render_og_card(og._demo_snapshot("day"), cam_dir=td)
            self._open_jpeg(data)
            self.assertEqual(info["cam_status"], "live")
            self.assertLessEqual(len(data), og.MAX_JPEG_BYTES)

    def test_night_card_when_cam_dir_empty(self):
        with tempfile.TemporaryDirectory() as td:
            data, info = og.render_og_card(og._demo_snapshot("night"), cam_dir=td)
            self._open_jpeg(data)
            self.assertEqual(info["cam_status"], "night")
            self.assertLess(len(data), 150_000)

    def test_pitch_black_cam_frame_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            cam_path = Path(td) / "capture_20261209_040000.jpg"
            dark = Image.new("RGB", (1280, 720), (2, 2, 3))
            dark.save(cam_path, format="JPEG", quality=90)
            # Pad file above MIN_CAM_BYTES if tiny
            if cam_path.stat().st_size < og.MIN_CAM_BYTES:
                cam_path.write_bytes(cam_path.read_bytes() + b"\x00" * og.MIN_CAM_BYTES)

            data, info = og.render_og_card(og._demo_snapshot("day"), cam_dir=td)
            self._open_jpeg(data)
            self.assertEqual(info["cam_status"], "dark_frame")

    def test_long_alert_title_and_lightning_level(self):
        snap = og._demo_snapshot("storm")
        snap["alert_text"] = "Severe Thunderstorm Warning for Damaging Winds, Large Hailstones and Heavy Rainfall for Brisbane, Moreton Bay and Somerset"
        snap["alert_level"] = "warning"
        data, _ = og.render_og_card(snap, cam_dir=None)
        self._open_jpeg(data)

        snap["alert_level"] = "lightning"
        snap["alert_text"] = "Lightning detected 6 km WNW (3 strikes in 15 min)"
        data2, _ = og.render_og_card(snap, cam_dir=None)
        self._open_jpeg(data2)

    def test_all_none_snapshot_is_safe(self):
        data, info = og.render_og_card({}, cam_dir=None)
        self._open_jpeg(data)
        self.assertEqual(info["cam_status"], "no_dir")

    def test_ten_minute_bucket_and_meta(self):
        dt = datetime.datetime(2026, 12, 9, 4, 27, 51, tzinfo=og.TZ_AEST)
        self.assertEqual(og.ten_minute_bucket(dt), "202612090420")
        meta = og.format_og_meta(og._demo_snapshot("day"), now_local=dt)
        self.assertIn("26.8°C", meta["og_title"])
        self.assertIn("Partly Cloudy", meta["og_title"])
        self.assertEqual(meta["og_description"], og.DEFAULT_OG_TAGLINE)
        self.assertNotIn("Rain", meta["og_description"])
        self.assertIn("Rain 2.4 mm", meta["og_image_alt"])
        self.assertEqual(meta["cache_bucket"], "202612090420")

    def test_cache_hit_and_force_refresh(self):
        with tempfile.TemporaryDirectory() as td:
            cpath = Path(td) / "weatherwall_og_current_cache.jpg"
            calls = {"n": 0}

            def load():
                calls["n"] += 1
                return og._demo_snapshot("night")

            d1, i1 = og.get_or_render_og_jpeg(load, cache_path=cpath, ttl_seconds=300)
            d2, i2 = og.get_or_render_og_jpeg(load, cache_path=cpath, ttl_seconds=300)
            d3, i3 = og.get_or_render_og_jpeg(load, cache_path=cpath, ttl_seconds=300, force_refresh=True)
            self.assertEqual(i1["cache"], "miss")
            self.assertEqual(i2["cache"], "hit")
            self.assertEqual(i3["cache"], "miss")
            self.assertEqual(calls["n"], 2)
            self.assertEqual(d1, d2)
            self.assertTrue(len(d3) > 5000)

    def test_size_guard_steps_down_quality_on_noisy_frame(self):
        with tempfile.TemporaryDirectory() as td:
            cam_path = Path(td) / "capture_noisy.jpg"
            # High-entropy RGB noise frame
            noise = Image.frombytes("RGB", (800, 800), os.urandom(800 * 800 * 3))
            noise.save(cam_path, format="JPEG", quality=95)
            data, info = og.render_og_card(og._demo_snapshot("day"), cam_image_path=cam_path, max_bytes=120_000)
            self._open_jpeg(data)
            self.assertIn(info["quality"], og.QUALITY_STEPS)
            self.assertLess(info["quality"], 85)


if __name__ == "__main__":
    unittest.main(verbosity=2)
