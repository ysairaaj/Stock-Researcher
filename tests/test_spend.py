"""
Monthly spend totals. No network or AWS is used.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import unittest
from types import SimpleNamespace
from unittest import mock

import test_isolation as local
import tools.spend as spend
from agent.context import user_context


def usage(inp, out, cache_read=0, cache_write=0):
    return SimpleNamespace(
        input_tokens=inp, output_tokens=out,
        cache_read_tokens=cache_read, cache_write_tokens=cache_write,
    )


class SpendTest(local.TempMemory):
    def test_recorded_calls_add_up_and_use_list_rates(self):
        spend.record_model_usage(usage(1_000_000, 0))
        spend.record_model_usage(usage(0, 1_000_000))
        totals = spend.model_totals()
        self.assertEqual((totals["calls"], totals["input_tokens"], totals["output_tokens"]), (2, 1_000_000, 1_000_000))
        self.assertAlmostEqual(spend.estimate_model_usd(totals), 3.00)

    def test_cache_reads_are_not_charged_twice(self):
        spend.record_model_usage(usage(1_000_000, 0, cache_read=1_000_000))
        self.assertAlmostEqual(spend.estimate_model_usd(), 0.20)

    def test_a_new_month_starts_from_zero(self):
        spend.record_model_usage(usage(100, 20))
        with mock.patch.object(spend, "_month", return_value="2099-01"):
            self.assertEqual(spend.model_totals()["calls"], 0)
            spend.record_model_usage(usage(5, 1))
            self.assertEqual(spend.model_totals()["input_tokens"], 5)

    def test_the_reply_adds_aws_and_the_model_estimate(self):
        spend.record_model_usage(usage(1_000_000, 0))
        with mock.patch.object(spend, "aws_month_spend", return_value={
            "usd": 1.25, "estimated": True, "start": "2027-01-01",
        }):
            text = spend.format_spend()
        self.assertIn("AWS: $1.25", text)
        self.assertIn("Model: $0.5000", text)
        self.assertIn("Total: $1.7500", text)

    def test_unread_aws_still_shows_the_model_estimate(self):
        with mock.patch.object(spend, "aws_month_spend", side_effect=RuntimeError("denied")):
            text = spend.format_spend()
        self.assertIn("AWS: could not be read.", text)
        self.assertIn("Total: AWS unread", text)

    def test_spend_is_stored_once_for_the_bot_not_per_user(self):
        with user_context(local.ALICE):
            spend.record_model_usage(usage(10, 1))
        with user_context(local.BOB):
            self.assertEqual(spend.model_totals()["calls"], 1)
