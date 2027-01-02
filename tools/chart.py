"""
One-stock weekly chart: nearby support and resistance bands, plus stop and
target ranges. Used only for a single ticker, never for the daily job or
full-portfolio research.
"""
import os
from io import BytesIO

os.environ.setdefault("MPLCONFIGDIR", os.environ.get("HOME") or "/tmp")

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from tools.holdings_aggregator import get_portfolio_snapshot
from tools.price_history import get_recent_history
from tools.signal_engine import analyze_structure
from tools.trade_planner import get_risk_settings

SOLID = ("STRONG", "MEDIUM")
MAX_BANDS = 4
CHART_WEEKS = 104


def _holding(ticker):
    snapshot = get_portfolio_snapshot()
    if not isinstance(snapshot, dict) or "error" in snapshot:
        return None
    return next((h for h in snapshot.get("holdings") or [] if h["ticker"] == ticker), None)


def _range_around(price, tolerance):
    width = max(float(tolerance), 0.01)
    return price * (1 - width), price * (1 + width)


def trade_ranges(ticker, price, plan=None):
    """Stop and target bands. A plan overrides the saved percents."""
    settings = get_risk_settings()
    held = _holding(ticker)
    basis = float(held["avg_price"]) if held and float(held.get("avg_price") or 0) > 0 else float(price)
    if plan and plan.get("stop_loss") and plan.get("target_price"):
        stop = float(plan["stop_loss"])
        target = float(plan["target_price"])
    else:
        stop = basis * (1 - float(settings["default_stop_pct"]) / 100)
        target = basis * (1 + float(settings["default_target_pct"]) / 100)
    return {
        "basis": basis,
        "held": bool(held),
        "stop": stop,
        "target": target,
    }


def _solid_or_only(zones):
    solid = [z for z in zones if z.get("strength") in SOLID]
    if solid:
        return solid
    return list(zones[:1])


def chart_bands(structure, ranges):
    """
    Nearby levels only: nearest support, nearest resistance, then any zone
    between the stop and the target. At most four bands.
    """
    if not structure or structure.get("error"):
        return []
    supports = _solid_or_only(structure.get("supports") or [])
    resistance = _solid_or_only(structure.get("resistance") or [])
    picked = []
    seen = set()

    def add(zone, kind):
        price = round(float(zone["price"]), 4)
        if price in seen or len(picked) >= MAX_BANDS:
            return
        seen.add(price)
        picked.append({
            "price": float(zone["price"]),
            "kind": kind,
            "strength": zone.get("strength"),
        })

    if supports:
        add(supports[0], "support")
    if resistance:
        add(resistance[0], "resistance")
    low, high = ranges["stop"], ranges["target"]
    for zone in supports + resistance:
        if low <= float(zone["price"]) <= high:
            add(zone, "support" if float(zone["price"]) < structure["current_price"] else "resistance")
    return picked


def _draw_candles(ax, frame):
    for i, (_, row) in enumerate(frame.iterrows()):
        open_, high, low, close = (float(row[c]) for c in ("Open", "High", "Low", "Close"))
        color = "#2e7d32" if close >= open_ else "#c62828"
        ax.plot([i, i], [low, high], color=color, linewidth=0.8)
        bottom = min(open_, close)
        height = abs(close - open_) or (high - low) * 0.02 or 0.01
        ax.add_patch(Rectangle((i - 0.3, bottom), 0.6, height, facecolor=color, edgecolor=color, linewidth=0.4))


def render_chart(ticker, plan=None):
    """PNG bytes for one ticker, or raise ValueError with a sentence the user can read."""
    ticker = str(ticker or "").upper().strip()
    if not ticker:
        raise ValueError("Name one stock, for example /chart AAPL.")

    structure = analyze_structure(ticker)
    if not isinstance(structure, dict) or structure.get("error"):
        raise ValueError(f"No chart levels for {ticker}.")

    frame = get_recent_history(ticker, "1wk")
    if frame is None or frame.empty or not {"Open", "High", "Low", "Close"}.issubset(frame.columns):
        raise ValueError(f"No weekly prices for {ticker}.")
    frame = frame.tail(CHART_WEEKS)

    price = float(structure["current_price"])
    ranges = trade_ranges(ticker, price, plan)
    bands = chart_bands(structure, ranges)
    tolerance = float(structure.get("tolerance_pct") or 2) / 100
    as_of = str(frame.index[-1].date()) if hasattr(frame.index[-1], "date") else ""

    fig, ax = plt.subplots(figsize=(8.2, 4.6), dpi=120)
    fig.patch.set_facecolor("white")
    ax.set_facecolor("white")
    _draw_candles(ax, frame)

    stop_low, stop_high = _range_around(ranges["stop"], tolerance)
    target_low, target_high = _range_around(ranges["target"], tolerance)
    ax.axhspan(stop_low, stop_high, color="#ef9a9a", alpha=0.35, zorder=0)
    ax.axhspan(target_low, target_high, color="#a5d6a7", alpha=0.35, zorder=0)
    ax.axhline(price, color="#1565c0", linewidth=0.9, linestyle="--")

    for band in bands:
        low, high = _range_around(band["price"], tolerance)
        color = "#1565c0" if band["kind"] == "support" else "#6a1b9a"
        ax.axhspan(low, high, color=color, alpha=0.18, zorder=0)
        ax.text(len(frame) - 0.4, band["price"], f"{band['kind'][0].upper()} {band['price']:.2f}",
                color=color, fontsize=7, va="center", ha="right")

    ax.set_xlim(-1, len(frame) + 1)
    ax.set_title(f"{ticker}  ·  weekly  ·  {as_of}", loc="left", fontsize=11)
    ax.set_ylabel("Price")
    ax.tick_params(axis="x", labelbottom=False)
    ax.grid(axis="y", linestyle=":", linewidth=0.5, alpha=0.6)
    fig.tight_layout()

    out = BytesIO()
    fig.savefig(out, format="png")
    plt.close(fig)
    return out.getvalue()
