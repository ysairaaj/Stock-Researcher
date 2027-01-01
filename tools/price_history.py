"""
Shared price history loaders, served from the daily cache.

yfinance only accepts fixed period strings (1y, 2y, 5y, 10y, max...), so a
7-year window is requested by start date instead of period.
"""
from datetime import date, timedelta

import yfinance as yf

from tools.market_cache import cached_history

LOOKBACK_YEARS = 7
INTERVAL = "1wk"
RECENT_PERIOD = "2y"


def get_weekly_history(ticker, years=LOOKBACK_YEARS, refresh=False):
    """
    Return weekly OHLCV bars for the last `years` years (about 52 bars/year),
    including the current, unfinished week. Empty when no data is available.
    """
    def download():
        start = date.today() - timedelta(days=int(years * 365.25))
        return yf.Ticker(ticker).history(start=start.isoformat(), interval=INTERVAL)

    return cached_history(ticker, f"weekly-{years}y", download, refresh)


def get_recent_history(ticker, interval="1d", refresh=False):
    """The last two years of daily ("1d") or weekly ("1wk") bars."""
    def download():
        return yf.Ticker(ticker).history(period=RECENT_PERIOD, interval=interval)

    return cached_history(ticker, f"recent-{interval}", download, refresh)
