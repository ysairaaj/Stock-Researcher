"""
Throwaway Lambda: can the parts the bot depends on run from inside Lambda?

Secrets arrive in the invoke payload and are never stored or logged.
"""
import os
import time

import requests


def timed(fn):
    started = time.time()
    try:
        ok, detail = True, fn()
    except Exception as e:
        ok, detail = False, f"{type(e).__name__}: {e}"[:400]
    return {"ok": ok, "seconds": round(time.time() - started, 1), "detail": detail}


def composer(api_key):
    from cursor_sdk import Agent, AgentOptions, LocalAgentOptions, ModelParameterValue, ModelSelection

    os.makedirs("/tmp/work", exist_ok=True)
    result = Agent.prompt("Reply with the single word OK.", AgentOptions(
        api_key=api_key,
        model=ModelSelection(id="composer-2.5", params=[ModelParameterValue(id="fast", value="false")]),
        tools=[],
        local=LocalAgentOptions(cwd="/tmp/work"),
    ))
    if result.status != "finished":
        raise RuntimeError(f"run {result.status}: {result.error_message}")
    return result.result


def check_status(r):
    if not r.ok:
        blocked = " (Cloudflare block page)" if "Cloudflare" in r.text else ""
        raise RuntimeError(f"HTTP {r.status_code}{blocked}")
    return f"HTTP {r.status_code}"


def indstocks(token):
    # Read-only wallet call; the balance is deliberately not returned.
    return check_status(requests.get(
        "https://api.indmoney.com/global/v1/wallet", headers={"Authorization": token}, timeout=30))


def indmoney_mcp():
    return check_status(requests.get(
        "https://mcp.indmoney.com/.well-known/oauth-authorization-server", timeout=30))


def yahoo():
    import yfinance

    rows = len(yfinance.Ticker("AAPL").history(period="1mo"))
    if not rows:
        raise RuntimeError("no price rows returned")
    return f"{rows} price rows"


def handler(event, context):
    return {
        "composer": timed(lambda: composer(event["cursor_api_key"])),
        "indstocks": timed(lambda: indstocks(event["indstocks_token"])),
        "indmoney_mcp": timed(indmoney_mcp),
        "yahoo": timed(yahoo),
    }
