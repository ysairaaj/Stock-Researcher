"""
General query and arithmetic tools, and the number check. No network or model.

    ./venv/bin/python -m unittest discover -s tests -v
"""
import json
import unittest
from unittest import mock

import agent.agent_controller as controller
import test_isolation as local
import test_daily as daily_tests
from agent.context import user_context
from agent.number_check import unverified_numbers
from tools.calculator import calculate, query_data


class QueryTest(daily_tests.WithYahoo):
    def setUp(self):
        super().setUp()
        self.yahoo.frames = {"AAPL": daily_tests.bars(100.0, 110.0)}

    def test_totals_are_computed_for_the_chosen_stocks(self):
        with user_context(local.ALICE):
            result = query_data(tickers=["aapl", "NVDA"])
        self.assertEqual(result["matched"], 1)
        self.assertTrue(result["scope"].startswith("Only"))
        with user_context(local.ALICE):
            self.assertTrue(query_data()["scope"].startswith("ALL"))
        self.assertEqual(result["not_found"], ["NVDA"])
        self.assertEqual(result["matched_totals"]["current_value"], 220.0)
        self.assertEqual(result["matched_totals"]["weight_pct_of_portfolio"], round(220 / 720 * 100, 2))
        self.assertEqual(result["matched_totals"]["pct_of_holdings_value"], 100.0)

    def test_price_filters_and_bad_requests(self):
        with user_context(local.ALICE):
            up = query_data(where=[{"field": "change_1d_pct", "op": ">", "value": 5}])
            none = query_data(where={"field": "change_1d_pct", "op": "<", "value": 0})
            bad = query_data(where=[{"field": "__class__", "op": ">", "value": 1}])
        self.assertEqual(up["rows"][0]["change_1d_pct"], 10.0)
        self.assertEqual(none["matched"], 0)
        self.assertEqual(bad["error"], "bad_query")

    def test_each_user_queries_only_their_own_holdings(self):
        with user_context(local.BOB):
            rows = query_data()["rows"]
        self.assertEqual([r["ticker"] for r in rows], ["TSLA"])


class CalculateTest(unittest.TestCase):
    def test_arithmetic(self):
        self.assertEqual(calculate("4200.5 * 0.15")["result"], 630.075)
        self.assertEqual(calculate("avg(10, 20, 60) + max(1, 2)")["result"], 32.0)

    def test_nothing_but_arithmetic_runs(self):
        for expression in ("__import__('os')", "open('.env')", "().__class__", "'a' * 3",
                           "9**9**9", "1/0", "x + 1", "(-8) ** 0.5", "-" * 400 + "1" * 200):
            self.assertIn("error", calculate(expression), expression)


class NumberCheckTest(unittest.TestCase):
    DATA = "{'current_value': 21533.54, 'weight': 46.97, 'risk_percent': 0.02, 'pnl': -222.54}"

    def test_quoted_and_rounded_figures_pass(self):
        answer = ("Worth $21,533.54 (about $21.5K), top three 46.97% (~47%), down $222.54, "
                  "risk 2% over 5 stocks using the 50-week average and 1M / 3M returns in 2027.")
        self.assertEqual(unverified_numbers(answer, self.DATA), [])

    def test_invented_figures_are_found(self):
        self.assertEqual(
            unverified_numbers("Top three are 46.0% worth $9,850 of $21,533.54.", self.DATA),
            ["46.0%", "$9,850"],
        )


class AgentNumberCheckTest(local.TempMemory):
    def ask(self, *replies):
        prompts = []
        queue = list(replies)

        def fake_llm(prompt, model=None, **kwargs):
            prompts.append(prompt)
            return json.dumps(queue.pop(0) if len(queue) > 1 else queue[0])

        with mock.patch.object(controller, "ask_llm", fake_llm), user_context(local.ALICE):
            return controller.run_agent("What is fifteen percent of 4200.5?"), prompts

    def test_a_made_up_figure_is_sent_back(self):
        answer, prompts = self.ask(
            {"final_answer": "It is $999.99."},
            {"tool": "calculate", "args": {"expression": "4200.5 * 0.15"}},
            {"final_answer": "It is $630.08."},
        )
        self.assertEqual(answer, "It is $630.08.")
        self.assertIn("unverified_numbers", prompts[1])

    def test_a_figure_that_stays_unconfirmed_is_flagged(self):
        answer, prompts = self.ask({"final_answer": "It is $999.99."})
        self.assertIn("could not confirm", answer)
        self.assertEqual(len(prompts), 3)

    def test_ordinary_portfolio_questions_skip_the_full_research_run(self):
        self.assertFalse(controller.needs_research_portfolio("How much of my portfolio is in chips?"))
        self.assertTrue(controller.needs_research_portfolio("Analyze my portfolio"))


if __name__ == "__main__":
    unittest.main()
