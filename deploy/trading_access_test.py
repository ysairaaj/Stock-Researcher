"""
Check that an INDstocks access token can reach the US (Global) Stocks API.

    python deploy/trading_access_test.py

Read-only: it makes one GET for the US wallet balance and places no orders.
Put the token in .env as INDSTOCKS_TOKEN. It expires at 07:00 IST.
"""
import os
import sys

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WALLET_URL = "https://api.indmoney.com/global/v1/wallet"


def read_token():
    with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            if key == "INDSTOCKS_TOKEN":
                return value.strip().strip("\"'")
    return ""


def main():
    token = read_token()
    if not token:
        sys.exit("INDSTOCKS_TOKEN is empty in .env")

    try:
        r = requests.get(WALLET_URL, headers={"Authorization": token}, timeout=30)
    except requests.RequestException as e:
        sys.exit(f"Could not reach INDstocks: {type(e).__name__}")

    if not r.ok:
        sys.exit(f"Refused (HTTP {r.status_code}): {r.text[:500]}")

    wallets = (r.json().get("data") or {}).get("wallets") or []
    if not wallets:
        print("The token works, but no US stocks wallet was returned.")
        return
    print("The token works for the US Stocks API.")
    for w in wallets:
        print(f"  {w.get('wallet')}: ${w.get('trading_balance')} available to trade")


if __name__ == "__main__":
    main()
