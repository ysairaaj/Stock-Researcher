"""
One-stock chart levels and PNG. No network or Discord is used.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

import test_isolation as local
import tools.chart as chart
from agent.context import user_context


def weekly(closes):
    index = pd.date_range("2025-01-03", periods=len(closes), freq="W-FRI", tz="America/New_York")
    return pd.DataFrame(
        {"Open": closes, "High": [c + 1 for c in closes], "Low": [c - 1 for c in closes],
         "Close": closes, "Volume": [100] * len(closes)},
        index=index,
    )


STRUCTURE = {
    "ticker": "AAPL",
    "current_price": 110.0,
    "tolerance_pct": 2.0,
    "supports": [
        {"price": 100.0, "strength": "STRONG"},
        {"price": 90.0, "strength": "MEDIUM"},
        {"price": 70.0, "strength": "WEAK"},
        {"price": 60.0, "strength": "STRONG"},
    ],
    "resistance": [
        {"price": 120.0, "strength": "MEDIUM"},
        {"price": 140.0, "strength": "STRONG"},
        {"price": 180.0, "strength": "STRONG"},
    ],
}


class ChartTest(local.TempMemory):
    def test_bands_keep_nearby_levels_and_stop_at_four(self):
        ranges = {"stop": 85.0, "target": 143.0, "band_low": 85.0, "band_high": 143.0}
        bands = chart.chart_bands(STRUCTURE, ranges)
        prices = [b["price"] for b in bands]
        self.assertLessEqual(len(bands), 4)
        self.assertIn(100.0, prices)
        self.assertIn(120.0, prices)
        self.assertNotIn(180.0, prices)
        self.assertNotIn(70.0, prices)

    def test_held_stock_uses_the_average_buy_for_stop_and_target(self):
        with user_context(local.ALICE):
            ranges = chart.trade_ranges("AAPL", 110.0)
        self.assertTrue(ranges["held"])
        self.assertEqual(ranges["basis"], 100.0)
        self.assertEqual(ranges["avg_price"], 100.0)
        self.assertAlmostEqual(ranges["stop"], 85.0)
        self.assertAlmostEqual(ranges["target"], 130.0)

        with user_context(local.ALICE):
            planned = chart.trade_ranges("AAPL", 110.0, {"stop_loss": 92.0, "target_price": 140.0})
        self.assertEqual((planned["stop"], planned["target"]), (85.0, 130.0))
        self.assertEqual((planned["plan_stop"], planned["plan_target"]), (92.0, 140.0))

    def test_unheld_stock_uses_the_current_price(self):
        with user_context(local.ALICE):
            ranges = chart.trade_ranges("MSFT", 200.0)
        self.assertFalse(ranges["held"])
        self.assertIsNone(ranges["avg_price"])
        self.assertAlmostEqual(ranges["stop"], 170.0)
        self.assertAlmostEqual(ranges["target"], 260.0)

    def test_held_chart_keeps_the_average_buy_even_when_a_plan_sets_the_stop(self):
        with user_context(local.ALICE):
            planned = chart.trade_ranges("AAPL", 110.0, {"stop_loss": 92.0, "target_price": 140.0})
        self.assertEqual(planned["avg_price"], 100.0)
        self.assertEqual((planned["stop"], planned["target"]), (85.0, 130.0))
        self.assertEqual((planned["plan_stop"], planned["plan_target"]), (92.0, 140.0))

    def test_render_returns_a_png_with_the_stop_and_target(self):
        with user_context(local.ALICE), \
             mock.patch.object(chart, "analyze_structure", return_value=STRUCTURE), \
             mock.patch.object(chart, "get_recent_history", return_value=weekly([100, 105, 110])):
            png = chart.render_chart("AAPL")
            planned = chart.render_chart("AAPL", {"stop_loss": 92.0, "target_price": 140.0})
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertTrue(planned.startswith(b"\x89PNG"))
        self.assertGreater(len(png), 1000)

    def test_daily_summary_does_not_draw_a_chart(self):
        import jobs.daily as daily
        import jobs.morning as morning
        self.assertFalse(hasattr(daily, "render_chart"))
        self.assertNotIn("render_chart", Path(daily.__file__).read_text(encoding="utf-8"))
        self.assertNotIn("tools.chart", Path(daily.__file__).read_text(encoding="utf-8"))
        self.assertNotIn("render_chart", Path(morning.__file__).read_text(encoding="utf-8"))
