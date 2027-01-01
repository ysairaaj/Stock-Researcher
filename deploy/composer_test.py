"""
Run the existing agent loop with Composer 2.5 in place of Ollama.

    pip install -r requirements.txt cursor-sdk
    python deploy/composer_test.py                    # sample questions
    python deploy/composer_test.py "your question"

Uses CURSOR_API_KEY from .env and bills that account. It runs in a temporary
folder with a made-up portfolio, so no real holdings or chat history are read,
sent or changed.
"""
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cursor_sdk import Agent, AgentOptions, LocalAgentOptions, ModelParameterValue, ModelSelection

import agent.agent_controller as controller
from agent.context import LOCAL_USER, user_context
import tools.holdings_aggregator as holdings
from storage import user_store

QUESTIONS = [
    "What can you help me with?",
    "What is the structure of AAPL right now?",
    "Should I buy NVDA? Size the position for me.",
]

# The default variant of composer-2.5 is "fast", which costs more.
MODEL = ModelSelection(id="composer-2.5", params=[ModelParameterValue(id="fast", value="false")])

SYSTEM_PROMPT = (
    "You are the text model inside a stock research program. You cannot run "
    "anything yourself. The program runs tools for you when you reply with the "
    "JSON its instructions describe. Reply with that JSON only."
)

calls = []


def read_env():
    with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            if sep and value and not key.startswith("#"):
                os.environ.setdefault(key, value.strip().strip("\"'"))


def make_ask(workdir):
    def ask(prompt, model=None, num_predict=None):
        started = time.time()
        # A custom system_prompt is not enabled for every account, so prepend it.
        result = Agent.prompt(f"{SYSTEM_PROMPT}\n\n{prompt}", AgentOptions(
            api_key=os.environ["CURSOR_API_KEY"],
            model=MODEL,
            tools=[],
            local=LocalAgentOptions(cwd=workdir),
        ))
        calls.append({"seconds": time.time() - started, "usage": result.usage, "model": result.model})
        if result.status != "finished":
            raise RuntimeError(f"Composer run {result.status}: {result.error_message}")
        print(f"[composer] {calls[-1]['seconds']:.1f}s  {result.usage}")
        return result.result or ""

    return ask


def use_sample_portfolio():
    """Replace the brokers with a fixed, made-up portfolio."""
    rows = [("MSFT", 5, 400.0, 430.0), ("KO", 20, 60.0, 62.0)]
    items = []
    for ticker, qty, avg, price in rows:
        items.append({
            "ticker": ticker, "name": ticker, "quantity": qty,
            "avg_price": avg, "current_price": price,
            "invested_value": qty * avg, "current_value": qty * price,
            "pnl": qty * (price - avg), "pnl_pct": round((price - avg) / avg * 100, 2),
            "brokers": ["sample"],
        })
    holdings.get_adapters = lambda *_: []
    user_store().write_json(holdings.CACHE_FILE, {
        "cache_key": "", "market": "US", "holdings": items,
        "cash_available": 5000.0, "cash_source": "sample", "brokers": ["sample"],
        "as_of": "sample", "fetched_at_epoch": time.time(),
    })


def main():
    read_env()
    if not os.environ.get("CURSOR_API_KEY"):
        sys.exit("CURSOR_API_KEY is empty in .env")

    workdir = tempfile.mkdtemp(prefix="composer-test-")
    settings = os.path.join(ROOT, "memory", "risk_settings.json")
    try:
        os.chdir(workdir)
        os.makedirs("memory")
        if os.path.exists(settings):
            shutil.copy(settings, "memory")
        controller.ask_llm = make_ask(workdir)

        with user_context(LOCAL_USER):
            for question in sys.argv[1:] or QUESTIONS:
                # Fresh history and portfolio, so each question is measured alone.
                if os.path.exists("memory/conversation.json"):
                    os.remove("memory/conversation.json")
                use_sample_portfolio()
                print(f"\n{'=' * 70}\nQUESTION: {question}\n{'=' * 70}")
                before, started = len(calls), time.time()
                try:
                    answer = controller.run_agent(question)
                except Exception as e:
                    answer = f"FAILED: {type(e).__name__}: {e}"
                print(f"\nANSWER:\n{answer}")
                print(f"\n-> {len(calls) - before} model calls, {time.time() - started:.1f}s total")

        if calls:
            print(f"\nModel used: {calls[-1]['model']}")
    finally:
        os.chdir(ROOT)
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
