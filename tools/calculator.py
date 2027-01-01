"""
General calculations for questions no other tool answers, so the model chooses
what to work out and code does the arithmetic.

query_data filters, sorts and totals the user's holdings or watchlist.
calculate evaluates plain arithmetic. Neither runs model-written code.
"""
import ast
import math
import operator
from concurrent.futures import ThreadPoolExecutor

import config
from tools.holdings_aggregator import fetch_watchlist, get_portfolio_snapshot
from tools.price_history import get_recent_history

# Price fields come from cached daily bars: trading days back from the last close.
PRICE_CHANGES = {"change_1d_pct": 1, "change_1w_pct": 5, "change_1m_pct": 21, "change_1y_pct": 252}
PRICE_FIELDS = ("last_close", *PRICE_CHANGES)
MONEY_FIELDS = ("current_value", "invested_value", "pnl")
HOLDING_FIELDS = ("quantity", "avg_price", "current_price", "invested_value",
                  "current_value", "pnl", "pnl_pct", "weight_pct")

_OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le,
        "==": operator.eq, "!=": operator.ne}


def _price_fields(ticker):
    try:
        closes = get_recent_history(ticker)["Close"].dropna()
        last = float(closes.iloc[-1])
    except Exception:
        return {}
    fields = {"last_close": round(last, 2)}
    for name, days in PRICE_CHANGES.items():
        # A year of bars can be a day or two short of 252.
        back = min(days, len(closes) - 1) if len(closes) > days * 0.95 else None
        if back:
            fields[name] = round((last / float(closes.iloc[-1 - back]) - 1) * 100, 2)
    return fields


def _add_prices(rows):
    with ThreadPoolExecutor(max_workers=int(config.get("daily", "max_parallel_downloads"))) as pool:
        for row, fields in zip(rows, pool.map(_price_fields, [r["ticker"] for r in rows])):
            row.update(fields)


def query_data(source="holdings", tickers=None, where=None, sort_by=None,
               descending=True, limit=None, include_prices=False):
    """
    Rows matching the request, with totals and statistics over every match
    (limit only shortens the rows listed).
    """
    print(f"[tools] query_data source={source} tickers={tickers} where={where} sort_by={sort_by}")

    if source not in ("holdings", "watchlist"):
        return {"error": "source must be 'holdings' or 'watchlist'"}
    where = [where] if isinstance(where, dict) else list(where or [])

    fields = (HOLDING_FIELDS if source == "holdings" else ()) + PRICE_FIELDS
    asked = [c.get("field") for c in where if isinstance(c, dict)] + ([sort_by] if sort_by else [])
    unknown = [f for f in asked if f not in fields]
    if unknown or any(not isinstance(c, dict) or c.get("op") not in _OPS for c in where):
        return {"error": "bad_query", "fields": list(fields), "ops": list(_OPS),
                "where_format": [{"field": "pnl_pct", "op": "<", "value": 0}]}
    try:
        conditions = [(c["field"], _OPS[c["op"]], float(c["value"])) for c in where]
        limit = None if limit is None else max(0, int(limit))
    except (KeyError, TypeError, ValueError):
        return {"error": "bad_query", "message": "every where value and limit must be a number"}

    snapshot = None
    if source == "holdings":
        snapshot = get_portfolio_snapshot()
        if "error" in snapshot:
            return snapshot
        rows = [dict(h) for h in snapshot["holdings"]]
    else:
        rows = [{"ticker": t} for t in fetch_watchlist()["tickers"]]

    not_found = []
    if tickers is not None:
        wanted = [str(t).upper() for t in ([tickers] if isinstance(tickers, str) else tickers)]
        present = {r["ticker"] for r in rows}
        not_found = [t for t in wanted if t not in present]
        rows = [r for r in rows if r["ticker"] in wanted]

    if include_prices or source == "watchlist" or any(f in PRICE_FIELDS for f in asked):
        _add_prices(rows)

    # A row without the field (no price data) cannot satisfy a condition.
    unpriced = [r["ticker"] for r in rows if any(r.get(f) is None for f in asked)]
    rows = [r for r in rows if all(r.get(f) is not None and op(r[f], v) for f, op, v in conditions)]
    if sort_by:
        with_value = sorted((r for r in rows if r.get(sort_by) is not None),
                            key=lambda r: r[sort_by], reverse=bool(descending))
        rows = with_value + [r for r in rows if r.get(sort_by) is None]

    stats = {}
    for field in fields:
        values = [r[field] for r in rows if r.get(field) is not None]
        if not values or field in ("quantity", "avg_price", "current_price", "last_close"):
            continue
        stats[field] = {"average": round(sum(values) / len(values), 2),
                        "min": min(values), "max": max(values), "count": len(values)}

    # Said in words: an unfiltered total was once read as the total of a group.
    if tickers is None and not conditions:
        scope = (f"ALL {len(rows)} stocks in the {source}. Nothing was filtered, by industry or "
                 "otherwise. For a group, call again with its tickers.")
    else:
        scope = f"Only the {len(rows)} stocks matching the tickers / where you passed."
    result = {"scope": scope, "source": source, "matched": len(rows), "stats": stats}

    if source == "holdings":
        totals = {f: round(sum(r[f] for r in rows), 2) for f in MONEY_FIELDS}
        whole = snapshot["totals"]
        totals["pnl_pct"] = (
            round(totals["pnl"] / totals["invested_value"] * 100, 2) if totals["invested_value"] else 0.0
        )
        for name, base in (("weight_pct_of_portfolio", whole["portfolio_size"]),
                           ("pct_of_holdings_value", whole["current_value"])):
            totals[name] = round(totals["current_value"] / base * 100, 2) if base else 0.0
        result["matched_totals"] = totals
        result["portfolio_totals"] = whole

    result["rows"] = [
        {"ticker": r["ticker"], **{f: r[f] for f in fields if f in r}} for r in rows[:limit]
    ]
    if not_found:
        result["not_found"] = not_found
    if unpriced:
        result["no_price_data"] = unpriced
    return result


# ---------------------------------------------------------------------------
# Arithmetic
# ---------------------------------------------------------------------------

_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
           ast.Div: operator.truediv, ast.Mod: operator.mod, ast.Pow: math.pow}
_FUNCTIONS = {
    "min": min, "max": max, "abs": abs, "round": lambda x, n=0: round(x, int(n)),
    "floor": math.floor, "ceil": math.ceil,
    "sum": lambda *v: math.fsum(v), "avg": lambda *v: math.fsum(v) / len(v),
}


def _evaluate(node):
    # Everything is a float, so a huge power fails at once instead of hanging.
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return float(node.value)
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        return _BINARY[type(node.op)](_evaluate(node.left), _evaluate(node.right))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _evaluate(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id in _FUNCTIONS and not node.keywords):
        return _FUNCTIONS[node.func.id](*[_evaluate(a) for a in node.args])
    raise ValueError("only numbers, + - * / % **, and " + ", ".join(_FUNCTIONS))


def calculate(expression):
    """Work out plain arithmetic, e.g. "4200.5 * 0.15" or "sum(10, 20) / 3"."""
    print(f"[tools] calculate {expression}")
    try:
        text = str(expression)
        if len(text) > 500:
            raise ValueError("expression is too long")
        value = _evaluate(ast.parse(text, mode="eval").body)
        if not math.isfinite(value):
            raise ValueError("result is not a finite number")
    except (SyntaxError, ValueError, TypeError, ArithmeticError, RecursionError) as e:
        return {"error": f"could not calculate: {e}"}
    return {"expression": text, "result": round(value, 4)}
