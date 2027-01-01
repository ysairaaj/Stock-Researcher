"""
INDstocks US trading for one user. The day's token is stored encrypted with the
rest of that user's data and is never logged.
"""
import csv
import io
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from storage import shared_store, user_store

BASE = "https://api.indmoney.com/global"
TOKEN_FILE = "indstocks_token.json"
INSTRUMENTS_FILE = "instruments/us.json"
TIMEOUT = 30


class TradingError(RuntimeError):
    def __init__(self, message, code="", status=0):
        super().__init__(message)
        self.code = code
        self.status = status


def _next_expiry(now=None):
    """Tokens die at 07:00 IST."""
    now = now or datetime.now(ZoneInfo("Asia/Kolkata"))
    expiry = now.replace(hour=7, minute=0, second=0, microsecond=0)
    if now >= expiry:
        expiry += timedelta(days=1)
    return int(expiry.timestamp())


class IndstocksTrading:
    name = "indmoney"

    def __init__(self, user_id):
        self.user_id = str(user_id)

    def _token(self):
        saved = user_store(self.user_id).read_json(TOKEN_FILE, default={})
        if not saved.get("token") or saved.get("expires_at", 0) <= time.time():
            raise TradingError("Today's trading token is missing or expired. Use /token.", "no_token")
        return saved["token"]

    def token_ready(self):
        try:
            self._token()
            return True
        except TradingError:
            return False

    def save_token(self, token):
        token = str(token or "").strip()
        if len(token) < 20:
            raise TradingError("That does not look like a trading token.")
        # A wallet call proves the token works, without placing anything.
        self._request("GET", "/v1/wallet", token=token)
        user_store(self.user_id).write_json(TOKEN_FILE, {
            "token": token, "expires_at": _next_expiry(), "saved_at": int(time.time()),
        })

    def _request(self, method, path, token=None, **kwargs):
        headers = {"Authorization": token or self._token()}
        try:
            r = requests.request(method, f"{BASE}{path}", headers=headers, timeout=TIMEOUT, **kwargs)
        except requests.Timeout as e:
            raise TradingError("INDstocks did not answer in time.", "timeout") from e
        except requests.RequestException as e:
            raise TradingError("Could not reach INDstocks.", "network") from e
        if r.status_code == 503 and "order_outcome_unknown" in r.text:
            raise TradingError("INDstocks could not confirm the order.", "order_outcome_unknown", 503)
        if not r.ok:
            code = ""
            try:
                body = r.json()
                code = body.get("code") or body.get("error") or ""
            except ValueError:
                body = {}
            raise TradingError(f"INDstocks refused the request ({r.status_code}).", str(code), r.status_code)
        if "text/csv" in r.headers.get("content-type", "") or path.endswith("/instruments"):
            return r.text
        return r.json()

    def instrument(self, ticker):
        ticker = ticker.upper()
        cached = shared_store().read_json(INSTRUMENTS_FILE, default={})
        if cached.get("day") != datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat():
            text = self._request("GET", "/v1/market/instruments")
            rows = {}
            for row in csv.DictReader(io.StringIO(text)):
                if row.get("REGION", "US") == "US" and row.get("SYMBOL"):
                    rows[row["SYMBOL"].upper()] = {
                        "security_id": row["SECURITY_ID"],
                        "tradable": str(row.get("IS_TRADABLE", "")).lower() == "true",
                        "fractionable": str(row.get("IS_FRACTIONABLE", "")).lower() == "true",
                    }
            cached = {"day": datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(), "rows": rows}
            shared_store().write_json(INSTRUMENTS_FILE, cached)
        found = (cached.get("rows") or {}).get(ticker)
        if not found:
            raise TradingError(f"{ticker} is not in the INDstocks instrument list.")
        return found

    def quote(self, ticker):
        security_id = self.instrument(ticker)["security_id"]
        data = self._request("GET", f"/v1/market/quotes/ltp?security_ids={security_id}")
        row = (data.get("data") or {}).get(str(security_id)) or {}
        price = row.get("live_price")
        if price is None:
            raise TradingError(f"No live price for {ticker}.")
        return {"price": float(price), "session": row.get("session"), "security_id": security_id}

    def market_open(self):
        data = self._request("GET", "/v1/market/status")
        us = next((row for row in data.get("data") or [] if row.get("exchange") == "US"), {})
        return bool(us.get("is_open") and us.get("session") == "REGULAR")

    def holding_quantity(self, ticker):
        data = self._request("GET", f"/v1/portfolio?symbol={ticker.upper()}&is_active=true&limit=10")
        rows = (data.get("data") or {}).get("holdings") or []
        return float(sum(float(row.get("quantity") or 0) for row in rows if row.get("symbol", "").upper() == ticker.upper()))

    def place(self, order):
        return self._request("POST", "/v1/order/place", json=order)

    def cancel(self, order_id):
        return self._request("POST", "/v1/order/cancel", json={"order_id": str(order_id)})

    def order_book(self):
        data = self._request("GET", "/v1/orders?status=all&limit=10")
        return (data.get("data") or {}).get("orders") or data.get("data") or []

    def get_order(self, order_id):
        data = self._request("GET", f"/v1/orders/{order_id}")
        return data.get("data") or data
