import datetime
import math
import sys
import unittest

sys.path.insert(0, "/home/dave/WeatherWall")
import battery_sim as bs

TZ = bs.TZ_AEST
TARIFF = {
    "usage_c": 36.64,
    "supply_c": 149.77,
    "fit_t1_c": 8.0,
    "fit_t1_kwh": 8.0,
    "fit_t2_c": 2.0,
}


def make_synthetic_day(date_iso: str, fn) -> list[tuple[int, float, float, float | None, float | None]]:
    """Build 1,440 1-minute rows using ``fn(minute_of_day) -> (gen_w, grid_export_w)``."""
    d0 = datetime.datetime.strptime(date_iso, "%Y-%m-%d").replace(tzinfo=TZ)
    base_ts = int(d0.timestamp())
    rows = []
    for m in range(1440):
        gw, gr = fn(m)
        rows.append((base_ts + m * 60, gw, gr, None, None))
    return rows


class TestBatterySim(unittest.TestCase):
    def test_agl_tiered_fit_boundary(self):
        # 5 kWh export: all Tier 1 (8c)
        s_low = bs.score_day_bill(10.0, 5.0, TARIFF)
        self.assertAlmostEqual(s_low["fit_t1_kwh"], 5.0)
        self.assertAlmostEqual(s_low["fit_t2_kwh"], 0.0)
        self.assertAlmostEqual(s_low["bill_aud"], 1.4977 + 3.664 - 0.40, places=4)

        # 20 kWh export: 8 kWh @ 8c + 12 kWh @ 2c
        s_hi = bs.score_day_bill(10.0, 20.0, TARIFF)
        self.assertAlmostEqual(s_hi["fit_t1_kwh"], 8.0)
        self.assertAlmostEqual(s_hi["fit_t2_kwh"], 12.0)
        self.assertAlmostEqual(s_hi["fit_total_aud"], 0.64 + 0.24, places=4)
        self.assertAlmostEqual(s_hi["bill_aud"], 1.4977 + 3.664 - 0.88, places=4)

    def test_energy_balance_and_trace_invariant(self):
        # 4h of 4 kW surplus (09:00..13:00), 4h of 3 kW deficit (18:00..22:00)
        pts = []
        t0 = int(datetime.datetime(2026, 12, 1, tzinfo=TZ).timestamp())
        for m in range(1440):
            if 540 <= m < 780:
                gr = 4000.0
            elif 1080 <= m < 1320:
                gr = -3000.0
            else:
                gr = 0.0
            pts.append((t0 + m * 60, max(0.0, gr), gr, 1.0 / 60.0))

        eta = math.sqrt(0.90)
        st = bs.step_day(pts, 1.5, 1.5, 15.0, eta, eta, 5000.0, 5000.0, idle_w=0.0, record_trace=True)

        # Internal energy conservation (idle_w == 0)
        expected_delta = st["chg"] * eta - st["dis"] / eta
        self.assertAlmostEqual(st["e_soc"] - 1.5, expected_delta, places=5)
        self.assertGreaterEqual(st["min_soc"], 1.5 - 1e-9)
        self.assertLessEqual(st["max_soc"], 15.0 + 1e-9)

        # Per-minute grid balance: post_grid_w == grid_w - batt_w
        for _, raw_w, batt_w, post_w, soc_pct in st["trace_pts"]:
            self.assertAlmostEqual(post_w, raw_w - batt_w, places=6)
            self.assertGreaterEqual(soc_pct, 10.0 - 1e-6)
            self.assertLessEqual(soc_pct, 100.0 + 1e-6)

        # 5-minute downsample returns exactly 288 slots
        tr = bs.downsample_trace_5m("2026-12-01", t0, st["trace_pts"])
        self.assertEqual(len(tr["labels"]), 288)
        self.assertEqual(tr["labels"][0], "00:00")
        self.assertEqual(tr["labels"][-1], "23:55")

    def test_power_cap_clipping(self):
        # 1h of 8 kW export capped at 5 kW -> ~3 kWh charge clipping on large empty pack
        t0 = int(datetime.datetime(2026, 12, 1, tzinfo=TZ).timestamp())
        pts = [(t0 + m * 60, 8000.0, 8000.0, 1.0 / 60.0) for m in range(60)]
        eta = math.sqrt(0.90)
        st = bs.step_day(pts, 0.0, 0.0, 50.0, eta, eta, 5000.0, 5000.0)
        self.assertAlmostEqual(st["chg"], 5.0, places=4)
        self.assertAlmostEqual(st["clip_chg"], 3.0, places=4)
        self.assertAlmostEqual(st["exp"], 3.0, places=4)

        # 1h of 8 kW import capped at 5 kW -> ~3 kWh discharge clipping on full pack
        pts_d = [(t0 + m * 60, 0.0, -8000.0, 1.0 / 60.0) for m in range(60)]
        st_d = bs.step_day(pts_d, 50.0, 0.0, 50.0, eta, eta, 5000.0, 5000.0)
        self.assertAlmostEqual(st_d["dis"], 5.0, places=4)
        self.assertAlmostEqual(st_d["clip_dis"], 3.0, places=4)
        self.assertAlmostEqual(st_d["imp"], 3.0, places=4)

    def test_goodwe_only_vs_whole_home_coupling(self):
        # GoodWe outputs 2 kW, total net export is 5 kW (3 kW from ABB)
        def profile(m):
            if 600 <= m < 780:  # 3h surplus
                return (2000.0, 5000.0)
            if 1080 <= m < 1380:  # 5h evening load
                return (0.0, -3000.0)
            return (0.0, 0.0)

        rows = make_synthetic_day("2026-12-03", profile)
        wh = bs.run_simulation(rows, capacity_kwh=15.0, coupling="whole_home", seasonal_factor=1.0, today_iso="2026-12-09")
        gw = bs.run_simulation(rows, capacity_kwh=15.0, coupling="goodwe_only", seasonal_factor=1.0, today_iso="2026-12-09")
        self.assertTrue(wh["ok"] and gw["ok"])
        self.assertGreater(wh["selected"]["import_saved_kwh_day"], gw["selected"]["import_saved_kwh_day"] + 5.0)
        self.assertGreater(wh["selected"]["abb_coupling_uplift_aud_yr"], 0.0)
        self.assertAlmostEqual(
            wh["selected"]["abb_coupling_uplift_aud_yr"],
            gw["selected"]["abb_coupling_uplift_aud_yr"],
            places=1,
        )

    def test_gap_clamping_and_partial_day_exclusion(self):
        # Drop 20 minutes from a day -> still >=95% (1420/1440), gap clamped to 60s
        rows = make_synthetic_day("2026-12-03", lambda m: (0.0, -1000.0))
        del rows[100:120]
        # Add partial day (500 rows) -> excluded
        partial = make_synthetic_day("2026-12-04", lambda m: (0.0, -1000.0))[:500]
        g = bs.group_rows_into_days(rows + partial, today_iso="2026-12-09")
        self.assertEqual(len(g["complete"]), 1)
        self.assertEqual(len(g["excluded"]), 1)
        self.assertEqual(g["excluded"][0]["reason"], "partial")
        self.assertEqual(g["gaps_clamped"], 1)

    def test_federal_stc_taper_bands(self):
        self.assertEqual(bs.estimate_federal_stc(10.0, 6.8)["stcs"], 68)
        self.assertEqual(bs.estimate_federal_stc(10.0, 5.7)["stcs"], 57)
        self.assertEqual(bs.estimate_federal_stc(13.5, 5.7)["stcs"], 76)
        self.assertEqual(bs.estimate_federal_stc(15.6, 5.7)["stcs"], 85)
        self.assertEqual(bs.estimate_federal_stc(20.0, 5.7)["stcs"], 100)
        self.assertEqual(bs.estimate_federal_stc(30.0, 5.7)["stcs"], 129)

    def test_target_buy_price_and_verdict(self):
        # 6 yr @ 2%/yr fade -> factor = (1 - 0.98^6) / 0.02 = 5.707881
        mx = bs.max_target_buy_price(1433.1, 6.0, degradation_pct=2.0, tariff_esc_pct=0.0)
        self.assertAlmostEqual(mx, 8180.0, delta=0.5)
        self.assertEqual(bs.evaluate_verdict(8000, 8180, 13108, 6.0)["code"], "worth_a_quote")
        self.assertEqual(bs.evaluate_verdict(11000, 8180, 13108, 6.0)["code"], "borderline")
        self.assertEqual(bs.evaluate_verdict(13560, 8180, 13108, 6.0)["code"], "wait")

    def test_empty_rows_graceful(self):
        res = bs.run_simulation([], today_iso="2026-12-09")
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "no_complete_days")


if __name__ == "__main__":
    unittest.main(verbosity=2)
