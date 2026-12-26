"""
Append-only portfolio history trail for fresh INDmoney (broker) fetches.

Writes JSONL under memory/portfolio_history/:
  snapshots.jsonl       full holdings+cash per fresh fetch
  changes.jsonl         inferred deltas vs previous snapshot
  watchlist.jsonl       watchlist snapshot + diff
  latest_snapshot.json  fast baseline for diffs
  latest_watchlist.json

Cashflow note (MCP probe 2026-12-15): INDmoney MCP list_tools has no
dividend / transaction / order / ledger tools. changes.jsonl events are
provenance="inferred" diffs only. If a cashflow tool appears later, add a
recorder that appends type="broker_cashflow" lines alongside inferred diffs.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any, Optional

HISTORY_DIR = os.path.join("memory", "portfolio_history")
SNAPSHOTS_FILE = os.path.join(HISTORY_DIR, "snapshots.jsonl")
CHANGES_FILE = os.path.join(HISTORY_DIR, "changes.jsonl")
WATCHLIST_FILE = os.path.join(HISTORY_DIR, "watchlist.jsonl")
LATEST_SNAPSHOT_FILE = os.path.join(HISTORY_DIR, "latest_snapshot.json")
LATEST_WATCHLIST_FILE = os.path.join(HISTORY_DIR, "latest_watchlist.json")

HOLDING_KEYS = (
    "ticker",
    "name",
    "quantity",
    "avg_price",
    "current_price",
    "invested_value",
    "current_value",
    "pnl",
    "pnl_pct",
    "brokers",
    "extra",
)


# ---------------------------------------------------------------------------
# IO helpers
# ---------------------------------------------------------------------------

def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _ensure_dir() -> None:
    os.makedirs(HISTORY_DIR, exist_ok=True)


def _append_jsonl(path: str, event: dict) -> None:
    _ensure_dir()
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(event, default=str) + "\n")


def _read_json(path: str) -> Optional[dict]:
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _write_json(path: str, data: dict) -> None:
    _ensure_dir()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, default=str)


def _f(val: Any, default: float = 0.0) -> float:
    try:
        if val is None:
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Snapshot normalisation
# ---------------------------------------------------------------------------

def _slim_holding(h: dict) -> dict:
    out = {}
    for k in HOLDING_KEYS:
        if k in h and h[k] is not None:
            out[k] = h[k]
    if "ticker" not in out and h.get("ticker"):
        out["ticker"] = h["ticker"]
    return out


def _holdings_index(holdings: list) -> dict:
    idx = {}
    for h in holdings or []:
        t = str(h.get("ticker", "")).upper()
        if t:
            idx[t] = h
    return idx


def build_portfolio_snapshot_event(cache_payload: dict, ts: Optional[str] = None) -> dict:
    """Build a portfolio_snapshot event from a holdings_cache-style payload."""
    holdings_raw = cache_payload.get("holdings") or []
    holdings = [_slim_holding(h) for h in holdings_raw]
    invested = sum(_f(h.get("invested_value")) for h in holdings)
    current = sum(_f(h.get("current_value")) for h in holdings)
    cash = _f(cache_payload.get("cash_available"))
    portfolio_size = current + cash
    unrealised = current - invested

    brokers = cache_payload.get("brokers") or []
    source = "indmoney"
    if isinstance(brokers, list) and brokers:
        source = "+".join(str(b) for b in brokers)
    elif cache_payload.get("broker") and cache_payload.get("broker") != "all":
        source = str(cache_payload["broker"])

    return {
        "type": "portfolio_snapshot",
        "ts": ts or cache_payload.get("as_of") or _utc_now(),
        "source": source,
        "as_of": cache_payload.get("as_of"),
        "cash_available": round(cash, 2),
        "cash_source": cache_payload.get("cash_source"),
        "invested_value": round(invested, 2),
        "current_value": round(current, 2),
        "unrealised_pnl": round(unrealised, 2),
        "unrealised_pnl_pct": round(unrealised / invested * 100, 2) if invested else 0.0,
        "portfolio_size": round(portfolio_size, 2),
        "holdings": holdings,
        "warnings": cache_payload.get("warnings") or [],
        "brokers": brokers,
    }


# ---------------------------------------------------------------------------
# Diffs (inferred)
# ---------------------------------------------------------------------------

def diff_portfolio_snapshots(prev: dict, curr: dict) -> dict:
    """
    Inferred portfolio_change between two snapshot events.
    provenance is always 'inferred' — not broker-confirmed cashflows.
    """
    prev_idx = _holdings_index(prev.get("holdings") or [])
    curr_idx = _holdings_index(curr.get("holdings") or [])

    added = []
    removed = []
    changed = []

    for t, h in curr_idx.items():
        if t not in prev_idx:
            added.append({
                "ticker": t,
                "quantity": _f(h.get("quantity")),
                "avg_price": _f(h.get("avg_price")),
                "current_value": _f(h.get("current_value")),
            })
            continue
        p = prev_idx[t]
        qty_delta = _f(h.get("quantity")) - _f(p.get("quantity"))
        avg_delta = _f(h.get("avg_price")) - _f(p.get("avg_price"))
        price_delta = _f(h.get("current_price")) - _f(p.get("current_price"))
        value_delta = _f(h.get("current_value")) - _f(p.get("current_value"))
        if abs(qty_delta) > 1e-9 or abs(avg_delta) > 1e-6:
            changed.append({
                "ticker": t,
                "quantity_delta": round(qty_delta, 6),
                "avg_price_delta": round(avg_delta, 4),
                "price_delta": round(price_delta, 4),
                "value_delta": round(value_delta, 2),
                "quantity": _f(h.get("quantity")),
                "avg_price": _f(h.get("avg_price")),
            })

    for t, p in prev_idx.items():
        if t not in curr_idx:
            removed.append({
                "ticker": t,
                "quantity": _f(p.get("quantity")),
                "avg_price": _f(p.get("avg_price")),
                "current_value": _f(p.get("current_value")),
            })

    cash_delta = _f(curr.get("cash_available")) - _f(prev.get("cash_available"))
    value_delta = _f(curr.get("current_value")) - _f(prev.get("current_value"))
    pnl_delta = _f(curr.get("unrealised_pnl")) - _f(prev.get("unrealised_pnl"))

    notes = []
    # Cash up without an obvious full exit → possible deposit/dividend (unconfirmed)
    if cash_delta > 0.01 and not removed:
        sold_qty = any(_f(c.get("quantity_delta")) < -1e-9 for c in changed)
        if not sold_qty:
            notes.append(
                "cash_increased_without_position_exit; possible_deposit_or_dividend_unconfirmed"
            )

    return {
        "type": "portfolio_change",
        "provenance": "inferred",
        "ts": curr.get("ts") or _utc_now(),
        "from_ts": prev.get("ts"),
        "to_ts": curr.get("ts"),
        "cash_delta": round(cash_delta, 2),
        "value_delta": round(value_delta, 2),
        "pnl_delta": round(pnl_delta, 2),
        "portfolio_size_delta": round(
            _f(curr.get("portfolio_size")) - _f(prev.get("portfolio_size")), 2
        ),
        "positions_added": added,
        "positions_removed": removed,
        "positions_changed": changed,
        "notes": notes,
    }


def diff_watchlists(prev: dict, curr: dict) -> tuple[list, list]:
    prev_set = {str(t).upper() for t in (prev.get("tickers") or []) if t}
    curr_set = {str(t).upper() for t in (curr.get("tickers") or []) if t}
    added = sorted(curr_set - prev_set)
    removed = sorted(prev_set - curr_set)
    return added, removed


# ---------------------------------------------------------------------------
# Public recorders
# ---------------------------------------------------------------------------

def record_portfolio_snapshot(cache_payload: dict) -> dict:
    """
    Append a portfolio snapshot from a fresh holdings cache payload, then
    append an inferred change event vs latest_snapshot.json (if any).
    Returns {"snapshot": ..., "change": ...|None}.
    """
    if not cache_payload or cache_payload.get("error"):
        return {"snapshot": None, "change": None, "skipped": True}

    snapshot = build_portfolio_snapshot_event(cache_payload)
    _append_jsonl(SNAPSHOTS_FILE, snapshot)

    prev = _read_json(LATEST_SNAPSHOT_FILE)
    change = None
    if prev and prev.get("type") == "portfolio_snapshot":
        change = diff_portfolio_snapshots(prev, snapshot)
        _append_jsonl(CHANGES_FILE, change)

    _write_json(LATEST_SNAPSHOT_FILE, snapshot)
    print(
        f"[tools] portfolio_history: recorded snapshot "
        f"value=${snapshot['current_value']:,.2f} cash=${snapshot['cash_available']:,.2f}"
        + (f" change cash_delta={change['cash_delta']}" if change else " (first snapshot)")
    )
    return {"snapshot": snapshot, "change": change}


def record_watchlist_snapshot(watchlist_payload: dict) -> dict:
    """
    Append a watchlist snapshot (+ added/removed vs previous).
    """
    if not watchlist_payload:
        return {"event": None, "skipped": True}

    ts = _utc_now()
    tickers = [str(t).upper() for t in (watchlist_payload.get("tickers") or []) if t]
    lists = watchlist_payload.get("lists") or []
    lists_summary = [
        {
            "name": lst.get("name"),
            "watchlist_id": lst.get("watchlist_id"),
            "ticker_count": len(lst.get("tickers") or []),
        }
        for lst in lists
    ]

    prev = _read_json(LATEST_WATCHLIST_FILE) or {}
    added, removed = diff_watchlists(prev, {"tickers": tickers})

    event = {
        "type": "watchlist_snapshot",
        "ts": ts,
        "source": watchlist_payload.get("source"),
        "brokers": watchlist_payload.get("brokers") or [],
        "tickers": tickers,
        "lists": lists_summary,
        "added": added,
        "removed": removed,
        "warnings": watchlist_payload.get("warnings") or [],
    }
    _append_jsonl(WATCHLIST_FILE, event)
    _write_json(LATEST_WATCHLIST_FILE, event)
    print(
        f"[tools] portfolio_history: recorded watchlist n={len(tickers)} "
        f"added={len(added)} removed={len(removed)}"
    )
    return {"event": event}


def get_portfolio_history(limit: int = 20, kind: str = "snapshots") -> dict:
    """
    Thin reader over JSONL trails. kind: snapshots | changes | watchlist.
    Not registered as an agent tool in v1.
    """
    path_map = {
        "snapshots": SNAPSHOTS_FILE,
        "changes": CHANGES_FILE,
        "watchlist": WATCHLIST_FILE,
    }
    path = path_map.get(kind)
    if not path:
        return {"error": "bad_kind", "allowed": list(path_map)}

    if not os.path.exists(path):
        return {"kind": kind, "events": [], "count": 0}

    lines = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    lines.append(line)
    except OSError as e:
        return {"error": str(e)}

    limit = max(1, int(limit))
    selected = lines[-limit:]
    events = []
    for line in selected:
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return {"kind": kind, "events": events, "count": len(events)}
