"""
The daily run. No model is used.

For each user: load holdings and watchlist (which also saves a dated snapshot
and the latest copy), refresh the shared price cache once for every stock
involved, then write a short summary with any opportunities.

    python -m jobs.daily                 # the local user; prints the summary
    python -m jobs.daily --user <id>     # repeatable
"""
import argparse
import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import config
from agent.context import LOCAL_USER, user_context
from brokers.registry import get_adapters
from storage import user_store
from tools.holdings_aggregator import fetch_watchlist, get_portfolio_snapshot
from tools.price_history import get_recent_history, get_weekly_history
from tools.scanner_engine import MAX_WORKERS, NEAR_SUPPORT_PCT
from tools.signal_engine import analyze_structure
from tools.trade_planner import get_risk_settings, max_order_usd, plan_trade

LATEST_SUMMARY_FILE = "daily/latest.json"
REGIME_SYMBOL = "SPY"
MOVERS = 3
SOLID = ("STRONG", "MEDIUM")
SELL_FRACTION = 0.5


def _load_account(user_id):
    """One user's holdings and watchlist, and what stopped us getting them."""
    with user_context(user_id):
        account = {"user_id": user_id, "snapshot": None, "watchlist": [], "needs_signin": [], "problems": []}
        snapshot = get_portfolio_snapshot(refresh=True)
        # Checked after the fetch: a renewal that fails for good ends the sign-in.
        account["needs_signin"] = [a.name for a in get_adapters("all") if not a.is_connected()]
        if "error" in snapshot:
            if not account["needs_signin"]:
                account["problems"].append("Holdings could not be loaded.")
        else:
            account["snapshot"] = snapshot
            account["problems"].extend(snapshot["warnings"])
        account["watchlist"] = fetch_watchlist()["tickers"]
        return account


def _refresh_ticker(ticker):
    """Download fresh bars for every cached view of `ticker`. True on success."""
    try:
        frames = [
            get_weekly_history(ticker, refresh=True),
            get_recent_history(ticker, "1d", refresh=True),
            get_recent_history(ticker, "1wk", refresh=True),
        ]
        return all(f is not None and not f.empty for f in frames)
    except Exception as e:
        print(f"[daily] could not refresh {ticker}: {e}")
        return False


def _last_two_closes(ticker):
    frame = get_recent_history(ticker, "1d")
    closes = frame["Close"].dropna() if frame is not None and not frame.empty else []
    if len(closes) < 2:
        return None
    return {
        "close": float(closes.iloc[-1]),
        "previous": float(closes.iloc[-2]),
        "date": closes.index[-1].date().isoformat(),
    }


def _moves(holdings):
    """How the current holdings moved in the latest trading day."""
    moves = []
    for h in holdings:
        closes = _last_two_closes(h["ticker"])
        if not closes:
            continue
        change = closes["close"] - closes["previous"]
        moves.append({
            "ticker": h["ticker"],
            "change_pct": round(change / closes["previous"] * 100, 2),
            "change_usd": round(change * h["quantity"], 2),
            "date": closes["date"],
        })
    return moves


def _broke_support(ticker):
    """A solid level the latest close fell through, or None."""
    closes = _last_two_closes(ticker)
    structure = analyze_structure(ticker)
    if not closes or "error" in structure:
        return None
    broken = [
        zone["price"] for zone in structure["supports"] + structure["resistance"]
        if zone["strength"] in SOLID and closes["close"] < zone["price"] <= closes["previous"]
    ]
    return {"level": round(max(broken), 2), "close": round(closes["close"], 2)} if broken else None


def _near_support(ticker):
    """The close and the solid support just under it, or None."""
    closes = _last_two_closes(ticker)
    structure = analyze_structure(ticker)
    if not closes or "error" in structure or not structure["supports"]:
        return None
    support = structure["supports"][0]
    distance = (closes["close"] - support["price"]) / closes["close"] * 100
    if support["strength"] not in SOLID or not 0 <= distance <= NEAR_SUPPORT_PCT:
        return None
    return {"close": closes["close"], "support": round(support["price"], 2), "distance_pct": round(distance, 2)}


def _target_pct():
    return float(config.section("risk_defaults")["default_target_pct"])


def _stop_pct():
    return float(get_risk_settings()["default_stop_pct"])


def _take_profit(holding, failed):
    """
    Sell half the current position once price is 30% above the average buy.
    Fractional US shares are kept. A holding of 1 share or less is sold in full.
    """
    ticker = holding["ticker"]
    if ticker in failed:
        return None
    avg = float(holding.get("avg_price") or 0)
    closes = _last_two_closes(ticker)
    price = closes["close"] if closes else float(holding.get("current_price") or 0)
    held = float(holding.get("quantity") or 0)
    if avg <= 0 or price <= 0 or held <= 0 or price < avg * (1 + _target_pct() / 100):
        return None
    # A holding of 1 share or less is sold in full, using the live quantity at Confirm.
    # A larger holding is sold as half its current dollar value, rounded down to the cent,
    # so the order never asks for more shares than are owned.
    sell_all = held <= 1
    amount = None if sell_all else math.floor(price * held * SELL_FRACTION * 100) / 100
    if not sell_all and amount <= 0:
        return None
    return {
        "kind": "take_profit",
        "ticker": ticker,
        "avg_price": round(avg, 2),
        "close": round(price, 2),
        "gain_pct": round((price - avg) / avg * 100, 2),
        "shares": held if sell_all else None,
        "amount_usd": amount,
        "held": held,
        "sell_all": sell_all,
    }


def _stop_loss(holding, failed):
    """
    Sell the whole holding once price is at or below the saved stop under the
    average buy. Confirm uses the live quantity, so fractional shares are kept.
    """
    ticker = holding["ticker"]
    if ticker in failed:
        return None
    avg = float(holding.get("avg_price") or 0)
    closes = _last_two_closes(ticker)
    price = closes["close"] if closes else float(holding.get("current_price") or 0)
    held = float(holding.get("quantity") or 0)
    stop_pct = _stop_pct()
    if avg <= 0 or price <= 0 or held <= 0 or price > avg * (1 - stop_pct / 100):
        return None
    return {
        "kind": "stop_loss",
        "ticker": ticker,
        "avg_price": round(avg, 2),
        "close": round(price, 2),
        "loss_pct": round((avg - price) / avg * 100, 2),
        "stop_pct": stop_pct,
        "shares": held,
        "held": held,
        "sell_all": True,
    }


def _buy_idea(ticker, near, cash, limit, held=False):
    plan = plan_trade(ticker, near["close"])
    if plan.get("decision") not in ("fit", "reduce"):
        return None
    constraints = plan.get("constraints_applied") or []
    # Never more than the cash, or than one order may be. Rounded down.
    amount = math.floor(min(plan["position_value"], limit, cash) * 100) / 100
    if amount <= 0:
        return None
    return {
        "kind": "near_support",
        "ticker": ticker,
        "held": held,
        "close": round(near["close"], 2),
        "support": near["support"],
        "distance_pct": near["distance_pct"],
        "decision": plan.get("decision"),
        "cash_cut": plan.get("decision") == "reduce" and "cash" in constraints,
        "amount_usd": amount,
        "stop": round(plan["stop_loss"], 2),
        "target": round(plan["target_price"], 2),
    }


def _opportunities(snapshot, watchlist, failed):
    """
    Holdings and watchlist: sells at the stop, sells at the target, holdings
    that broke support, then adds or new buys near support that plan_trade accepts.
    """
    held = {h["ticker"]: h for h in snapshot["holdings"]}
    cash = snapshot["totals"]["cash_available"]
    stops, sells, broke, buys, no_room = [], [], [], [], 0
    limit = max_order_usd()

    for ticker, holding in sorted(held.items()):
        try:
            stopped = _stop_loss(holding, failed)
            if stopped:
                stops.append(stopped)
            profit = _take_profit(holding, failed)
            if profit:
                sells.append(profit)
            if ticker in failed:
                continue
            found = _broke_support(ticker)
            if found:
                broke.append({"kind": "broke_support", "ticker": ticker, **found})
            if stopped:
                continue
            near = _near_support(ticker)
            if not near:
                continue
            idea = _buy_idea(ticker, near, cash, limit, held=True)
            if idea:
                buys.append(idea)
            else:
                no_room += 1
        except Exception as e:
            print(f"[daily] could not check {ticker}: {e}")

    for ticker in sorted(set(watchlist) - set(held) - failed):
        try:
            near = _near_support(ticker)
            if not near:
                continue
            idea = _buy_idea(ticker, near, cash, limit, held=False)
            if idea:
                buys.append(idea)
            else:
                no_room += 1
        except Exception as e:
            print(f"[daily] could not check {ticker}: {e}")

    buys.sort(key=lambda b: b["distance_pct"])
    return stops + sells + broke + buys, no_room


def _summarise(account, failed):
    report = {
        "as_of": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "needs_signin": account["needs_signin"],
        "problems": list(account["problems"]),
        "portfolio": None,
        "opportunities": [],
        "no_room": 0,
    }
    watch_failed = sorted(failed & set(account["watchlist"]))
    snapshot = account["snapshot"]

    if snapshot:
        totals = snapshot["totals"]
        moves = _moves([h for h in snapshot["holdings"] if h["ticker"] not in failed])
        change = round(sum(m["change_usd"] for m in moves), 2)
        before = totals["current_value"] - change
        report["portfolio"] = {
            "value": totals["current_value"],
            "cash": totals["cash_available"],
            "change_usd": change,
            "change_pct": round(change / before * 100, 2) if before else 0.0,
            "price_date": max((m["date"] for m in moves), default=None),
            "movers": sorted(moves, key=lambda m: abs(m["change_pct"]), reverse=True)[:MOVERS],
        }
        report["opportunities"], report["no_room"] = _opportunities(snapshot, account["watchlist"], failed)
        watch_failed = sorted(failed & (set(account["watchlist"]) | {h["ticker"] for h in snapshot["holdings"]}))

    if watch_failed:
        report["problems"].append(f"No fresh prices for: {', '.join(watch_failed)}")

    report["text"] = format_summary(report)
    return report


def format_summary(report):
    lines = []
    for broker in report["needs_signin"]:
        lines.append(f"Sign-in needed for {broker}: use /connect.")

    portfolio = report["portfolio"]
    if portfolio:
        sign = "+" if portfolio["change_usd"] >= 0 else "-"
        lines.append(
            f"Portfolio ${portfolio['value']:,.2f} ({sign}${abs(portfolio['change_usd']):,.2f}, "
            f"{portfolio['change_pct']:+.2f}% on {portfolio['price_date']}), cash ${portfolio['cash']:,.2f}"
        )
        if portfolio["movers"]:
            movers = ", ".join(f"{m['ticker']} {m['change_pct']:+.2f}%" for m in portfolio["movers"])
            lines.append(f"Biggest moves: {movers}")

    if report["opportunities"]:
        lines.append("")
        lines.append("Worth a look:")
    for item in report["opportunities"]:
        if item["kind"] == "broke_support":
            lines.append(
                f"- {item['ticker']} (held) closed at ${item['close']:,.2f}, "
                f"below support ${item['level']:,.2f}"
            )
        elif item["kind"] == "stop_loss":
            lines.append(
                f"- {item['ticker']} (held) is {item['loss_pct']}% below the average buy "
                f"${item['avg_price']:,.2f}. Sell card: all {item['held']:g} shares"
            )
        elif item["kind"] == "take_profit":
            lines.append(
                f"- {item['ticker']} (held) is {item['gain_pct']}% above the average buy "
                f"${item['avg_price']:,.2f}. Sell card: "
                + ("all shares" if item.get("sell_all") else f"${item['amount_usd']:,.2f}")
                + f" of {item['held']:g} shares"
            )
        else:
            owned = " (held)" if item.get("held") else ""
            cut = " Cash cut the size." if item.get("cash_cut") else (
                " Size was reduced by the risk limits." if item.get("decision") == "reduce" else ""
            )
            lines.append(
                f"- {item['ticker']}{owned} at ${item['close']:,.2f} is {item['distance_pct']}% above support "
                f"${item['support']:,.2f}. Up to ${item['amount_usd']:,.2f} "
                f"(stop ${item['stop']:,.2f}, target ${item['target']:,.2f}).{cut}"
            )
    amounts = [i["amount_usd"] for i in report["opportunities"] if i["kind"] == "near_support"]
    if portfolio and len(amounts) > 1 and sum(amounts) > portfolio["cash"]:
        lines.append("Each amount is on its own; your cash does not cover all of them.")
    if report["no_room"]:
        lines.append(f"{report['no_room']} more near support, but your cash and risk limits leave no room.")

    for problem in report["problems"]:
        lines.append(f"Note: {problem}")
    return "\n".join(lines)


def run_daily(user_ids):
    """Returns {user_id: report}. One user or ticker failing does not stop the rest."""
    accounts, reports = [], {}
    for user_id in user_ids:
        try:
            accounts.append(_load_account(user_id))
        except Exception as e:
            print(f"[daily] could not load user {user_id}: {e}")
            reports[user_id] = {"error": str(e)}

    tickers = {REGIME_SYMBOL}
    for account in accounts:
        tickers.update(account["watchlist"])
        tickers.update(h["ticker"] for h in (account["snapshot"] or {}).get("holdings", []))
    ordered = sorted(tickers)
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, config.get("daily", "max_parallel_downloads"))) as pool:
        failed = {t for t, ok in zip(ordered, pool.map(_refresh_ticker, ordered)) if not ok}
    print(f"[daily] refreshed {len(ordered) - len(failed)} of {len(ordered)} stocks")

    for account in accounts:
        user_id = account["user_id"]
        try:
            with user_context(user_id):
                reports[user_id] = _summarise(account, failed)
                user_store().write_json(LATEST_SUMMARY_FILE, reports[user_id])
        except Exception as e:
            print(f"[daily] could not summarise for user {user_id}: {e}")
            reports[user_id] = {"error": str(e)}
    return reports


def main():
    parser = argparse.ArgumentParser(description="Refresh caches and build the daily summary.")
    parser.add_argument("--user", action="append", help="user id (default: local)")
    args = parser.parse_args()

    config.load_env()
    for user_id, report in run_daily(args.user or [LOCAL_USER]).items():
        print(f"\n===== {user_id} =====")
        print(report.get("text") or report.get("error"))


if __name__ == "__main__":
    main()
