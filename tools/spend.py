"""
Current-month spend: AWS from Cost Explorer, model from recorded bot tokens.

Model dollars are a list-rate estimate. Cursor does not give this bot's API key
the official billed total. AWS figures can lag by about a day.
"""
from datetime import datetime, timedelta, timezone

import config
from storage import shared_store

MODEL_FILE = "spend/model.json"


def _utc_today():
    return datetime.now(timezone.utc).date()


def _month():
    return _utc_today().strftime("%Y-%m")


def _empty_model():
    return {
        "month": _month(),
        "calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
    }


def record_model_usage(usage):
    """Add one Composer call to this month's bot totals. Never raises."""
    if not usage:
        return
    try:
        store = shared_store()
        with store.lock("spend"):
            saved = store.read_json(MODEL_FILE, default=None) or _empty_model()
            if saved.get("month") != _month():
                saved = _empty_model()
            saved["calls"] = int(saved.get("calls") or 0) + 1
            saved["input_tokens"] = int(saved.get("input_tokens") or 0) + int(getattr(usage, "input_tokens", 0) or 0)
            saved["output_tokens"] = int(saved.get("output_tokens") or 0) + int(getattr(usage, "output_tokens", 0) or 0)
            saved["cache_read_tokens"] = int(saved.get("cache_read_tokens") or 0) + int(getattr(usage, "cache_read_tokens", 0) or 0)
            saved["cache_write_tokens"] = int(saved.get("cache_write_tokens") or 0) + int(getattr(usage, "cache_write_tokens", 0) or 0)
            store.write_json(MODEL_FILE, saved)
    except Exception as e:
        print(f"[spend] could not record model usage: {e}")


def model_totals():
    saved = shared_store().read_json(MODEL_FILE, default=None) or _empty_model()
    if saved.get("month") != _month():
        return _empty_model()
    return saved


def estimate_model_usd(totals=None):
    """List-rate estimate. Cache reads and writes are already inside input_tokens."""
    totals = totals or model_totals()
    rates = config.section("model")
    cache_read = int(totals.get("cache_read_tokens") or 0)
    cache_write = int(totals.get("cache_write_tokens") or 0)
    plain_input = max(0, int(totals.get("input_tokens") or 0) - cache_read - cache_write)
    million = 1_000_000
    return (
        plain_input * float(rates["input_usd_per_million"])
        + cache_read * float(rates["cache_read_usd_per_million"])
        + cache_write * float(rates["input_usd_per_million"])
        + int(totals.get("output_tokens") or 0) * float(rates["output_usd_per_million"])
    ) / million


def aws_month_spend():
    """Month-to-date unblended AWS cost in USD, or None if Cost Explorer cannot be read."""
    import boto3

    start = _utc_today().replace(day=1)
    end = _utc_today() + timedelta(days=1)
    client = boto3.client("ce", region_name="us-east-1")
    result = client.get_cost_and_usage(
        TimePeriod={"Start": start.isoformat(), "End": end.isoformat()},
        Granularity="MONTHLY",
        Metrics=["UnblendedCost"],
    )
    amount = 0.0
    estimated = False
    for row in result.get("ResultsByTime") or []:
        amount += float(((row.get("Total") or {}).get("UnblendedCost") or {}).get("Amount") or 0)
        estimated = estimated or bool(row.get("Estimated"))
    return {"usd": amount, "estimated": estimated, "start": start.isoformat()}


def format_spend():
    month = _month()
    lines = [f"**Spend for {month}**"]

    aws_usd = None
    try:
        aws = aws_month_spend()
        aws_usd = aws["usd"]
        note = "estimated, Cost Explorer" if aws["estimated"] else "Cost Explorer"
        lines.append(f"AWS: ${aws_usd:,.2f} ({note})")
    except Exception:
        lines.append("AWS: could not be read.")

    totals = model_totals()
    model_usd = estimate_model_usd(totals)
    if totals["calls"]:
        lines.append(
            f"Model: ${model_usd:,.4f} estimated from {totals['calls']} bot calls, "
            f"{totals['input_tokens']:,} tokens in, {totals['output_tokens']:,} out"
        )
    else:
        lines.append("Model: $0.00 (no bot calls recorded yet this month)")

    if aws_usd is None:
        lines.append(f"Total: AWS unread, model ${model_usd:,.4f}")
    else:
        lines.append(f"Total: ${aws_usd + model_usd:,.4f}")

    lines.append("Model dollars are a list-rate estimate of this bot only. AWS can lag by about a day.")
    return "\n".join(lines)
