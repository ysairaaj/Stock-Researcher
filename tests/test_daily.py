"""
Price cache, daily run and history upload. No network or model is used.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import time
import unittest
from unittest import mock

import pandas as pd

import jobs.daily as daily
import test_isolation as local
import tools.price_history as price_history
from agent.context import user_context
from storage import shared_store, user_store
from storage.local import LocalStorage
from tools.holdings_aggregator import get_portfolio_snapshot
from tools.portfolio_history import LATEST_SNAPSHOT_FILE, SNAPSHOTS_FILE
from tools.trade_planner import set_risk_settings
from tools.upload_history import upload


def bars(*closes):
    index = pd.date_range("2026-12-01", periods=len(closes), freq="D", tz="America/New_York", name="Date")
    return pd.DataFrame(
        {"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": [100] * len(closes)},
        index=index,
    )


class FakeYahoo:
    def __init__(self, frames=None):
        self.frames = frames or {}
        self.downloads = []

    def Ticker(self, ticker):
        def history(**kwargs):
            self.downloads.append((ticker, kwargs.get("interval")))
            if ticker == "BAD":
                raise RuntimeError("no data")
            return self.frames.get(ticker, bars(100.0, 101.0))

        return mock.Mock(history=history)


class WithYahoo(local.TempMemory):
    def setUp(self):
        super().setUp()
        self.yahoo = FakeYahoo()
        patch = mock.patch.object(price_history, "yf", self.yahoo)
        patch.start()
        self.addCleanup(patch.stop)


class CacheTest(WithYahoo):
    def test_second_request_is_served_from_the_cache_for_any_user(self):
        with user_context(local.ALICE):
            first = price_history.get_weekly_history("AAPL")
        with user_context(local.BOB):
            second = price_history.get_weekly_history("aapl")
        self.assertEqual(len(self.yahoo.downloads), 1)
        pd.testing.assert_frame_equal(first, second, check_freq=False, check_index_type=False)
        self.assertEqual(str(second.index.tz), "America/New_York")
        self.assertTrue(second.attrs["fetched_at"])

    def test_old_or_forced_data_is_downloaded_again(self):
        price_history.get_weekly_history("AAPL")
        price_history.get_weekly_history("AAPL", refresh=True)
        later = time.time() + 25 * 3600
        with mock.patch("tools.market_cache.time.time", return_value=later):
            price_history.get_weekly_history("AAPL")
        self.assertEqual(len(self.yahoo.downloads), 3)

    def test_a_broken_cache_or_odd_ticker_still_returns_data(self):
        with mock.patch("tools.market_cache.shared_store", side_effect=RuntimeError("down")):
            self.assertEqual(len(price_history.get_weekly_history("AAPL")), 2)
        self.assertEqual(len(price_history.get_weekly_history("../etc")), 2)
        self.assertFalse(shared_store().list_names("bars/etc"))

    def test_nobody_can_be_the_shared_owner(self):
        with self.assertRaises(ValueError):
            with user_context("_shared"):
                pass


class DailyTest(WithYahoo):
    def setUp(self):
        super().setUp()
        self.yahoo.frames = {
            "AAPL": bars(100.0, 110.0),   # Alice holds it
            "TSLA": bars(200.0, 180.0),   # Bob holds it
        }

    def run_daily(self, users=(local.ALICE, local.BOB), structure=None):
        flat = {"supports": [], "resistance": []}
        with mock.patch.object(daily, "analyze_structure", structure or (lambda t: dict(flat))):
            return daily.run_daily(list(users))

    def test_each_user_gets_only_their_own_summary_and_snapshot(self):
        reports = self.run_daily()
        self.assertEqual(reports[local.ALICE]["portfolio"]["movers"][0]["ticker"], "AAPL")
        self.assertEqual(reports[local.ALICE]["portfolio"]["change_usd"], 20.0)
        self.assertEqual(reports[local.BOB]["portfolio"]["change_usd"], -40.0)
        self.assertNotIn("TSLA", reports[local.ALICE]["text"])
        with user_context(local.BOB):
            self.assertEqual(user_store().read_json(daily.LATEST_SUMMARY_FILE), reports[local.BOB])
            self.assertEqual(len(user_store().read_events(SNAPSHOTS_FILE)), 1)

    def test_failures_do_not_stop_the_run_and_sign_in_is_reported(self):
        with user_context(local.ALICE):
            from tools.watchlist_memory import add_to_watchlist
            add_to_watchlist("BAD")
        reports = self.run_daily(users=("9999", local.ALICE))
        self.assertEqual(reports["9999"]["needs_signin"], ["indmoney"])
        self.assertIn("/connect", reports["9999"]["text"])
        self.assertIn("No fresh prices for: BAD", reports[local.ALICE]["text"])
        self.assertIsNotNone(reports[local.ALICE]["portfolio"])

    def test_opportunities_respect_the_order_limit_and_room(self):
        with user_context(local.ALICE):
            from tools.watchlist_memory import add_to_watchlist
            add_to_watchlist("NEAR")
        self.yahoo.frames.update({"NEAR": bars(100.0, 100.0), "AAPL": bars(120.0, 110.0)})

        def structure(ticker):
            zone = {"price": 98.0, "strength": "STRONG"} if ticker == "NEAR" else {"price": 115.0, "strength": "MEDIUM"}
            side = "supports" if ticker == "NEAR" else "resistance"
            return {"supports": [], "resistance": [], side: [zone]}

        plan = {"decision": "fit", "position_value": 9000.0, "stop_loss": 85.0, "target_price": 130.0}
        with mock.patch.object(daily, "plan_trade", return_value=plan):
            report = self.run_daily(users=(local.ALICE,), structure=structure)[local.ALICE]
        broke, near = report["opportunities"]
        self.assertEqual((broke["kind"], broke["ticker"], broke["level"]), ("broke_support", "AAPL", 115.0))
        self.assertEqual((near["ticker"], near["amount_usd"]), ("NEAR", 500.0))  # only $500 of cash

        with user_context(local.ALICE):
            user_store().write_json("preferences.json", {"max_order_usd": 100})
        with mock.patch.object(daily, "plan_trade", return_value=plan):
            report = self.run_daily(users=(local.ALICE,), structure=structure)[local.ALICE]
        self.assertEqual(report["opportunities"][1]["amount_usd"], 100.0)  # their own order limit

        with user_context(local.ALICE):
            set_risk_settings(max_position_pct=0.2)
        with mock.patch.object(daily, "plan_trade", return_value={"decision": "reject"}):
            report = self.run_daily(users=(local.ALICE,), structure=structure)[local.ALICE]
        self.assertEqual(report["no_room"], 1)
        self.assertIn("leave no room", report["text"])

    def test_held_stocks_near_support_are_sized_and_a_cash_cut_is_named(self):
        self.yahoo.frames["AAPL"] = bars(100.0, 101.0)

        def structure(ticker):
            return {"supports": [{"price": 98.0, "strength": "STRONG"}], "resistance": []}

        plan = {"decision": "reduce", "position_value": 200.0, "stop_loss": 85.0,
                "target_price": 130.0, "constraints_applied": ["cash"]}
        with mock.patch.object(daily, "plan_trade", return_value=plan) as planned:
            report = self.run_daily(users=(local.ALICE,), structure=structure)[local.ALICE]
        planned.assert_called()
        buy = next(item for item in report["opportunities"] if item["kind"] == "near_support")
        self.assertEqual((buy["ticker"], buy["held"], buy["cash_cut"], buy["amount_usd"]),
                         ("AAPL", True, True, 200.0))
        self.assertIn("Cash cut the size", report["text"])

    def test_a_30_percent_gain_sells_half_the_position_including_fractions(self):
        self.yahoo.frames["AAPL"] = bars(100.0, 130.0)
        report = self.run_daily(users=(local.ALICE,))[local.ALICE]
        sell = next(item for item in report["opportunities"] if item["kind"] == "take_profit")
        self.assertEqual((sell["ticker"], sell["amount_usd"], sell["avg_price"], sell["sell_all"]),
                         ("AAPL", 130.0, 100.0, False))
        self.assertIn("Sell card: $130.00 of 2 shares", report["text"])

        half = daily._take_profit({"ticker": "AAPL", "avg_price": 100.0, "quantity": 2.5,
                                   "current_price": 130.0}, failed=set())
        self.assertEqual(half["amount_usd"], 162.5)
        whole = daily._take_profit({"ticker": "AAPL", "avg_price": 100.0, "quantity": 1.0,
                                    "current_price": 130.0}, failed=set())
        self.assertEqual((whole["shares"], whole["sell_all"], whole["amount_usd"]), (1.0, True, None))
        tiny = daily._take_profit({"ticker": "AAPL", "avg_price": 100.0, "quantity": 0.67458,
                                   "current_price": 130.0}, failed=set())
        self.assertEqual((tiny["shares"], tiny["sell_all"]), (0.67458, True))

        self.yahoo.frames["AAPL"] = bars(100.0, 129.0)
        report = self.run_daily(users=(local.ALICE,))[local.ALICE]
        self.assertFalse(any(item["kind"] == "take_profit" for item in report["opportunities"]))

    def test_a_15_percent_loss_drafts_a_sell_all_and_does_not_add(self):
        self.yahoo.frames["AAPL"] = bars(100.0, 85.0)

        def structure(ticker):
            return {"supports": [{"price": 84.0, "strength": "STRONG"}], "resistance": []}

        plan = {"decision": "fit", "position_value": 200.0, "stop_loss": 72.0, "target_price": 110.0}
        with mock.patch.object(daily, "plan_trade", return_value=plan):
            report = self.run_daily(users=(local.ALICE,), structure=structure)[local.ALICE]
        stop = next(item for item in report["opportunities"] if item["kind"] == "stop_loss")
        self.assertEqual((stop["ticker"], stop["avg_price"], stop["sell_all"], stop["shares"]),
                         ("AAPL", 100.0, True, 2.0))
        self.assertFalse(any(item["kind"] == "near_support" for item in report["opportunities"]))
        self.assertIn("Sell card: all 2 shares", report["text"])

        self.yahoo.frames["AAPL"] = bars(100.0, 85.1)
        report = self.run_daily(users=(local.ALICE,))[local.ALICE]
        self.assertFalse(any(item["kind"] == "stop_loss" for item in report["opportunities"]))

        with user_context(local.ALICE):
            set_risk_settings(default_stop_pct=10)
        self.yahoo.frames["AAPL"] = bars(100.0, 90.0)
        report = self.run_daily(users=(local.ALICE,))[local.ALICE]
        stop = next(item for item in report["opportunities"] if item["kind"] == "stop_loss")
        self.assertEqual(stop["stop_pct"], 10.0)

        from tools.order_cards import confirm, create_card
        with user_context(local.ALICE):
            card = create_card("AAPL", "SELL", "MARKET", sell_all=True, reason="Stop")
            with self.assertRaises(ValueError):
                confirm(card["id"], card["version"], schedule_check=lambda c: True)

    def test_top_positions_total_is_computed_by_code(self):
        with user_context(local.ALICE):
            concentration = get_portfolio_snapshot()["concentration"]
        self.assertEqual(concentration["top_positions_weight_pct"], round(220 / 720 * 100, 2))


class UploadTest(local.TempMemory):
    def test_history_is_copied_once_however_often_it_runs(self):
        source = LocalStorage()
        for day in (2, 1):
            source.append_event("local", SNAPSHOTS_FILE, {"ts": f"2027-01-0{day}T00:00:00+00:00", "day": day})
        source.write_json("local", LATEST_SNAPSHOT_FILE, {"day": 2})

        from moto import mock_aws
        import test_cloud_storage as cloud

        with mock_aws():
            target = cloud.simulated_storage("upload-test")
            upload(source, target, local.ALICE)
            upload(source, target, local.ALICE)
            self.assertEqual([e["day"] for e in target.read_events(local.ALICE, SNAPSHOTS_FILE)], [1, 2])
            self.assertEqual(target.read_json(local.ALICE, LATEST_SNAPSHOT_FILE), {"day": 2})
            self.assertEqual(target.read_events(local.BOB, SNAPSHOTS_FILE), [])


if __name__ == "__main__":
    unittest.main()
