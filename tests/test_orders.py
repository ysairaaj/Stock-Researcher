"""
Order cards. Nothing is sent to INDstocks.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import os
import time
import unittest
from unittest import mock

import test_isolation as local
import tools.order_cards as cards
from agent.context import user_context
from tools.fees import estimate


class FakeBroker:
    def __init__(self):
        self.placed = []
        self.book = []
        self.open = True
        self.held = 2.0
        self.fail = None
        self.cancelled = []
        self.status = "ACCEPTED"

    def token_ready(self):
        return True

    def quote(self, ticker):
        return {"price": 100.0, "session": "REGULAR", "security_id": "1"}

    def market_open(self):
        return self.open

    def holding_quantity(self, ticker):
        return self.held

    def instrument(self, ticker):
        return {"security_id": "1", "tradable": True, "fractionable": True}

    def place(self, order):
        self.placed.append(order)
        if self.fail:
            raise self.fail
        self.book.append({
            "symbol": "AAPL", "txn_type": order["txn_type"], "order_type": order["order_type"],
            "order_id": "9", "order_status": "ACCEPTED",
        })
        return {"data": {"order_id": "9", "order_status": "ACCEPTED"}}

    def order_book(self):
        return list(self.book)

    def get_order(self, order_id):
        return {"order_id": order_id, "order_status": self.status, "remarks": None}

    def cancel(self, order_id):
        self.cancelled.append(order_id)
        self.status = "CANCELLED"
        return {"data": {"order_id": order_id, "order_status": "CANCEL_REQUEST_ACCEPTED"}}


class OrderTest(local.TempMemory):
    def setUp(self):
        super().setUp()
        self.broker = FakeBroker()
        patch = mock.patch.object(cards, "_broker_factory", lambda user_id: self.broker)
        patch.start()
        self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ, {"ORDERS_ENABLED": "false", "ORDERS_ALLOWED_USERS": ""})
        env.start()
        self.addCleanup(env.stop)
        pause = mock.patch.object(cards, "_pause", lambda seconds: None)
        pause.start()
        self.addCleanup(pause.stop)

    def ready_buy(self):
        with user_context(local.ALICE):
            card = cards.create_card("AAPL", "BUY", "MARKET", amount_usd=100)
            cards.review(card["id"], card["version"])
            return cards.load(card["id"])

    def test_confirm_while_switched_off_sends_nothing(self):
        card = self.ready_buy()
        with user_context(local.ALICE):
            _, message = cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertIn("switched off", message)
        self.assertEqual(self.broker.placed, [])

    def test_second_confirm_does_not_place_another_order(self):
        card = self.ready_buy()
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.ALICE}), user_context(local.ALICE):
            cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
            _, message = cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertEqual(len(self.broker.placed), 1)
        self.assertIn("already", message)

    def test_another_user_cannot_load_the_card(self):
        card = self.ready_buy()
        with user_context(local.BOB):
            self.assertIsNone(cards.load(card["id"]))

    def test_expired_confirmation_is_refused(self):
        card = self.ready_buy()
        with user_context(local.ALICE):
            card["confirm_by"] = int(time.time()) - 1
            cards.save(card)
            with self.assertRaises(ValueError):
                cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertEqual(self.broker.placed, [])

    def test_a_market_sell_card_can_be_drafted_from_shares(self):
        with user_context(local.ALICE):
            card = cards.create_card("AAPL", "SELL", "MARKET", shares=1)
        self.assertEqual((card["side"], card["shares"], card["order_type"]), ("SELL", 1.0, "MARKET"))

    def test_sell_all_uses_the_live_quantity(self):
        with user_context(local.ALICE):
            card = cards.create_card("AAPL", "SELL", "MARKET", sell_all=True, reason="Sell all")
            cards.review(card["id"], card["version"])
            card = cards.load(card["id"])
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.ALICE}), user_context(local.ALICE):
            placed, _ = cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertEqual(self.broker.placed[0]["quantity"], 2.0)
        self.assertNotIn("amount", self.broker.placed[0])
        self.assertEqual(placed["shares"], 2.0)

    def test_sell_all_confirm_skips_the_order_limit(self):
        self.broker.held = 30.0
        with user_context(local.ALICE):
            card = cards.create_card("AAPL", "SELL", "MARKET", sell_all=True, reason="Sell all")
            cards.review(card["id"], card["version"])
            card = cards.load(card["id"])
            with self.assertRaises(ValueError):
                cards.create_card("AAPL", "BUY", "MARKET", amount_usd=5000)
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.ALICE}), user_context(local.ALICE):
            placed, _ = cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertEqual(self.broker.placed[0]["quantity"], 30.0)
        self.assertEqual(placed["shares"], 30.0)

    def test_editing_a_sell_all_card_uses_the_new_share_count(self):
        with user_context(local.ALICE):
            card = cards.create_card("AAPL", "SELL", "MARKET", sell_all=True, shares=2, reason="Sell all")
            cards.edit_card(card["id"], card["version"], 1, None)
            card = cards.load(card["id"])
            self.assertFalse(card["sell_all"])
            cards.review(card["id"], card["version"])
            card = cards.load(card["id"])
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.ALICE}), user_context(local.ALICE):
            cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertEqual(self.broker.placed[0]["quantity"], 1.0)

    def test_over_limit_card_is_refused(self):
        with user_context(local.ALICE):
            with self.assertRaises(ValueError):
                cards.create_card("AAPL", "BUY", "MARKET", amount_usd=5000)

    def test_unknown_result_is_checked_and_not_resent(self):
        from brokers.indmoney.trading import TradingError

        card = self.ready_buy()
        self.broker.fail = TradingError("lost", "order_outcome_unknown", 503)
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.ALICE}), user_context(local.ALICE):
            cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
            self.broker.fail = None
            self.broker.book.append({
                "symbol": "AAPL", "txn_type": "BUY", "order_type": "MARKET",
                "order_id": "77", "order_status": "ACCEPTED",
            })
            checked = cards.check_card(card["id"])
            cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertEqual(checked["status"], "placed")
        self.assertEqual(len(self.broker.placed), 1)

    def test_edit_button_keeps_prices_with_dots(self):
        with user_context(local.ALICE):
            card = cards.create_card("AAPL", "BUY", "LIMIT", shares=1, limit_price=10.5)
        custom_id = cards.card_buttons(card)[0]["components"][1]["custom_id"]
        self.assertEqual(custom_id.split("|"), ["edit", card["id"], "1", "q", "1.0", "10.5"])

    def test_edit_invalidates_the_old_confirm_button(self):
        card = self.ready_buy()
        with user_context(local.ALICE):
            cards.edit_card(card["id"], card["version"], 80, None)
            with self.assertRaises(ValueError):
                cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)

    def test_orders_stay_off_for_anyone_not_on_the_allow_list(self):
        card = self.ready_buy()
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.BOB}), user_context(local.ALICE):
            _, message = cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
        self.assertIn("switched off", message)
        self.assertEqual(self.broker.placed, [])

    def test_cancel_withdraws_a_placed_order_once(self):
        card = self.ready_buy()
        with mock.patch.dict(os.environ, {"ORDERS_ENABLED": "true", "ORDERS_ALLOWED_USERS": local.ALICE}), user_context(local.ALICE):
            placed, _ = cards.confirm(card["id"], card["version"], schedule_check=lambda c: True)
            cancelled, message = cards.cancel_placed(placed["id"])
            again, second = cards.cancel_placed(placed["id"])
        self.assertEqual(self.broker.cancelled, ["9"])
        self.assertEqual(cancelled["result"], "CANCELLED")
        self.assertIn("cancelled", message)
        self.assertIn("already", second)
        self.assertEqual(again["result"], "CANCELLED")

    def test_order_book_match_prefers_remarks(self):
        card = {"id": "abcd", "ticker": "AAPL", "side": "BUY", "order_type": "LIMIT"}
        self.assertTrue(cards._same_order(card, {"remarks": "abcd", "symbol": "MSFT"}, 0))
        self.assertFalse(cards._same_order(card, {"remarks": "other", "symbol": "AAPL",
                                                  "txn_type": "BUY", "order_type": "LIMIT"}, 0))

    def test_fee_estimate_uses_the_plan(self):
        plan_a = estimate(1000, "BUY", "A")
        plan_b = estimate(1000, "BUY", "B")
        self.assertEqual(plan_a["brokerage"], 2.5)
        self.assertEqual(plan_b["brokerage"], 1.0)
        self.assertGreater(plan_a["gst"], 0)


if __name__ == "__main__":
    unittest.main()
