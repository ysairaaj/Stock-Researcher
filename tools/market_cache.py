"""
Price history shared by all users, refreshed once a day.

Every analysis tool works from these downloads, so caching them covers
structure, all-time-high distance, backtests, market regime and scans. Only
public market data goes here. A cache problem never stops an analysis: the data
is simply downloaded.
"""
import time
from datetime import datetime, timezone

import pandas as pd

import config
from storage import is_safe_segment, shared_store


def _to_json(frame):
    return {
        "tz": str(frame.index.tz) if frame.index.tz else None,
        "index": [stamp.isoformat() for stamp in frame.index],
        "index_name": frame.index.name,
        "columns": {column: frame[column].tolist() for column in frame.columns},
    }


def _from_json(data):
    tz = data["tz"]
    index = pd.DatetimeIndex(pd.to_datetime(data["index"], utc=bool(tz)))
    if tz:
        index = index.tz_convert(tz)
    index.name = data["index_name"]
    return pd.DataFrame(data["columns"], index=index)


def _stamp(frame, fetched_at):
    """Record on the frame when its data was downloaded."""
    frame.attrs["fetched_at"] = datetime.fromtimestamp(fetched_at, timezone.utc).isoformat(timespec="minutes")
    return frame


def cached_history(ticker, kind, download, refresh=False):
    """
    The bars `download()` returns for `ticker`, reused while they are fresh.
    `kind` separates different downloads of the same ticker.
    """
    ticker = str(ticker).upper()
    name = f"bars/{ticker}/{kind}.json" if is_safe_segment(ticker) else None
    max_age = config.get("freshness_hours", "stock_data") * 3600

    if name and not refresh:
        try:
            saved = shared_store().read_json(name)
            if saved and time.time() - saved["fetched_at"] < max_age:
                return _stamp(_from_json(saved["frame"]), saved["fetched_at"])
        except Exception as e:
            print(f"[cache] could not read {ticker} {kind}: {e}")

    frame = download()
    if frame is None or frame.empty:
        return frame

    now = time.time()
    if name:
        try:
            shared_store().write_json(name, {"fetched_at": now, "frame": _to_json(frame)})
        except Exception as e:
            print(f"[cache] could not save {ticker} {kind}: {e}")
    return _stamp(frame, now)
