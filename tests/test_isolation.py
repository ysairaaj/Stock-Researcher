"""
Two users must never see each other's data, and long sessions get summarised.

    ./venv/bin/python -m unittest discover -s tests -v

No network, broker or model is used.
"""
import inspect
import io
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import agent.agent_controller as controller
import brokers.registry as registry
import tools.research_pipeline as research
from agent.context import LOCAL_USER, NoUserError, user_context
from agent.memory_engine import add_message, clear_conversation, compact_conversation, load_conversation
from agent.strategy_engine import get_strategy, set_strategy
from agent.tool_registry import TOOLS
from brokers.base import Holding
from storage import user_store
from storage.local import LocalStorage
from tools.holdings_aggregator import fetch_watchlist, get_portfolio_snapshot
from tools.portfolio_history import get_portfolio_history
from tools.trade_planner import get_risk_settings, set_risk_settings
from tools.watchlist_memory import add_to_watchlist, get_local_watchlist

ALICE, BOB = "1111", "2222"
OWNED = {ALICE: "AAPL", BOB: "TSLA"}


class FakeBroker:
    name = "indmoney"
    supported_markets = ["US"]

    def __init__(self, user_id):
        self.user_id = user_id

    def is_connected(self):
        return self.user_id in OWNED

    def fetch_holdings(self, market="US"):
        return [Holding(OWNED[self.user_id], 2, 100, 110, 200, 220, 20, 10, broker=self.name)]

    def fetch_cash(self, market="US"):
        return 500.0

    def fetch_watchlist(self, market="US"):
        return {"tickers": [OWNED[self.user_id]], "lists": []}


class TempMemory(unittest.TestCase):
    """Each test gets empty storage and the fake broker."""

    def make_backend(self):
        return LocalStorage()

    def setUp(self):
        self.old_cwd = os.getcwd()
        self.workdir = tempfile.mkdtemp()
        os.chdir(self.workdir)
        backend = self.make_backend()
        patches = [
            mock.patch("storage.store.get_backend", return_value=backend),
            mock.patch.dict(registry.BROKERS, {"indmoney": FakeBroker}, clear=True),
            redirect_stdout(io.StringIO()),
        ]
        for patch in patches:
            patch.__enter__()
            self.addCleanup(patch.__exit__, None, None, None)

    def tearDown(self):
        os.chdir(self.old_cwd)
        shutil.rmtree(self.workdir, ignore_errors=True)


class IsolationTest(TempMemory):
    def test_holdings_watchlist_and_history(self):
        for user in (ALICE, BOB):
            with user_context(user):
                get_portfolio_snapshot()
                fetch_watchlist()
        for user in (ALICE, BOB):
            with user_context(user):
                snapshot = get_portfolio_snapshot()
                self.assertTrue(snapshot["cache_hit"])
                self.assertEqual([h["ticker"] for h in snapshot["holdings"]], [OWNED[user]])
                events = get_portfolio_history()["events"]
                self.assertEqual(len(events), 1)
                self.assertEqual(events[0]["holdings"][0]["ticker"], OWNED[user])
                self.assertEqual(get_portfolio_history(kind="watchlist")["events"][0]["tickers"], [OWNED[user]])

    def test_sessions_settings_strategy_and_local_watchlist(self):
        with user_context(ALICE):
            add_message("user", "alice secret")
            set_risk_settings(risk_percent=5)
            set_strategy({"name": "alice"})
            add_to_watchlist("AMD")
        with user_context(BOB):
            self.assertEqual(load_conversation(), [])
            self.assertEqual(get_risk_settings()["risk_percent"], 0.02)
            self.assertEqual(get_strategy(), {})
            self.assertEqual(get_local_watchlist()["tickers"], [])
            clear_conversation()
        with user_context(ALICE):
            self.assertEqual(load_conversation()[0]["content"], "alice secret")
            self.assertEqual(get_risk_settings()["risk_percent"], 0.05)

    def test_reports(self):
        row = {"ticker": "AAPL", "source": "holding", "price": 110}
        with mock.patch.object(research, "detect_market_regime", return_value={"trend": "bull"}), \
             mock.patch.object(research, "scan_stocks", return_value={"results": [row]}), \
             mock.patch.object(research, "deep_dive_ticker", return_value={"summary": {"ticker": "AAPL"}}), \
             user_context(ALICE):
            run_id = research.research_portfolio()["run_id"]
            research.save_research_narrative("AAPL", "alice note")
            self.assertEqual(research.load_research_narratives(), {"AAPL": "alice note"})
        with user_context(BOB):
            self.assertEqual(research.get_research_report()["error"], "no_research_run")
            self.assertEqual(research.get_research_report(run_id)["error"], "report_missing")
            self.assertEqual(research.get_research_status(run_id)["error"], "todos_missing")
            self.assertEqual(research.load_research_narratives(run_id), {})
        with user_context(ALICE):
            self.assertEqual(research.get_research_report()["run_id"], run_id)

    def test_model_chosen_names_cannot_leave_the_users_folder(self):
        with user_context(ALICE):
            user_store().write_json("reports/run1/tickers/AAPL.json", {"secret": True})
        with user_context(BOB):
            escape = f"../../{ALICE}/reports/run1"
            self.assertEqual(research.get_research_report(escape)["error"], "no_research_run")
            self.assertEqual(research.get_research_ticker(f"../../{ALICE}/x", "run1")["error"], "bad_ticker")
        for user in (LOCAL_USER, BOB):
            with user_context(user):
                for name in ("../x", "/etc/passwd", f"a/../../{ALICE}/conversation.json"):
                    with self.assertRaises(ValueError):
                        user_store().read_json(name)

    def test_local_user_cannot_read_the_folder_holding_the_others(self):
        with user_context(LOCAL_USER), self.assertRaises(ValueError):
            LocalStorage().read_json(LOCAL_USER, f"Users/{ALICE}/conversation.json")

    def test_no_user_means_no_data(self):
        for call in (load_conversation, get_risk_settings, get_portfolio_snapshot, registry.get_adapters):
            with self.assertRaises(NoUserError):
                call()

    def test_no_tool_lets_the_model_pick_a_user(self):
        for name, tool in TOOLS.items():
            params = inspect.signature(tool).parameters
            self.assertFalse([p for p in params if "user" in p.lower()], name)


class SessionTest(TempMemory):
    def test_long_session_is_summarised_to_about_half(self):
        with user_context(ALICE):
            for i in range(20):
                add_message("user", f"{i:02d}" + "x" * 98)
            seen = []

            def summarise(messages, size):
                seen.extend(messages)
                return "earlier talk"

            history = compact_conversation(summarise, max_chars=1000)
            self.assertEqual(history[0], {"role": "summary", "content": "earlier talk"})
            self.assertTrue(history[-1]["content"].startswith("19"))
            self.assertEqual(len(seen) + len(history) - 1, 20)
            self.assertLessEqual(sum(len(m["content"]) for m in history), 500)
            self.assertEqual(load_conversation(), history)

    def test_short_session_and_failed_summary_change_nothing(self):
        def fail(messages, size):
            raise RuntimeError("model down")

        with user_context(ALICE):
            add_message("user", "x" * 100)
            add_message("user", "y" * 100)
            self.assertEqual(len(compact_conversation(fail, max_chars=1000)), 2)
            self.assertEqual(len(compact_conversation(fail, max_chars=150)), 2)

    def test_agent_summarises_then_new_clears(self):
        def fake_llm(prompt, model=None, num_predict=None):
            if prompt.startswith("Summarise"):
                return '{"summary": "talked about AAPL"}'
            self.assertIn("summary: talked about AAPL", prompt)
            return '{"final_answer": "ok"}'

        with mock.patch.object(controller, "ask_llm", fake_llm), user_context(ALICE):
            for _ in range(30):
                add_message("user", "z" * 1000)
            self.assertEqual(controller.run_agent("hello"), "ok")
            clear_conversation()
            self.assertEqual(load_conversation(), [])


if __name__ == "__main__":
    unittest.main()
