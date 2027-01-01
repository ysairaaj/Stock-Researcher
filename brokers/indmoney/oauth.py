"""
INDmoney sign-in for one user, without a callback server.

1. start_login() returns the sign-in link.
2. The user signs in; the browser lands on a localhost page that cannot load.
3. finish_login() takes that page's address, copied back by the user.

INDmoney only accepts the localhost redirect, and replaces the refresh token on
every renewal. So each renewal runs under a per-user lock and is saved at once.
"""
import base64
import hashlib
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from storage import user_store

BASE = "https://mcp.indmoney.com"
MCP_URL = f"{BASE}/mcp"
REDIRECT_URI = "http://localhost:8765/callback"
SCOPE = "portfolio:read"
CLIENT_NAME = "Stock Researcher"

TOKEN_FILE = "indmoney_oauth.json"
LOCK_NAME = "indmoney_oauth"

# Renew this long before the access token runs out.
RENEW_EARLY_SECONDS = 120
SIGN_IN_VALID_SECONDS = 15 * 60
TIMEOUT = 30


class NotConnected(RuntimeError):
    """The user has to sign in (again)."""


def _read(store):
    return store.read_json(TOKEN_FILE, default={})


def _client(store, data):
    """Register with INDmoney once per user and reuse that registration."""
    if data.get("client"):
        return data["client"]
    r = requests.post(f"{BASE}/register", timeout=TIMEOUT, json={
        "client_name": CLIENT_NAME,
        "redirect_uris": [REDIRECT_URI],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": SCOPE,
        "token_endpoint_auth_method": "client_secret_post",
    })
    if not r.ok:
        raise RuntimeError(f"INDmoney registration failed ({r.status_code})")
    data["client"] = r.json()
    store.write_json(TOKEN_FILE, data)
    return data["client"]


def _request_token(client, **fields):
    fields["client_id"] = client["client_id"]
    fields["client_secret"] = client.get("client_secret", "")
    fields["resource"] = MCP_URL
    return requests.post(f"{BASE}/token", data=fields, timeout=TIMEOUT)


def _keep(data, tokens):
    # A reply without a new refresh token means the old one stays valid.
    old = (data.get("tokens") or {}).get("refresh_token")
    if old:
        tokens.setdefault("refresh_token", old)
    data["tokens"] = tokens
    data["expires_at"] = int(time.time()) + int(tokens.get("expires_in") or 3600)


def start_login(user_id):
    store = user_store(user_id)
    with store.lock(LOCK_NAME):
        data = _read(store)
        client = _client(store, data)
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(24)
        data["pending"] = {"verifier": verifier, "state": state, "at": int(time.time())}
        store.write_json(TOKEN_FILE, data)

    return f"{BASE}/authorize?" + urlencode({
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MCP_URL,
    })


def _parse_redirect(pasted, expected_state):
    """The one-time code from the pasted address, or ValueError."""
    params = parse_qs(urlparse(str(pasted).strip().strip("<>")).query)
    if "error" in params:
        reason = params.get("error_description", params["error"])[0]
        raise ValueError(f"INDmoney returned an error: {reason}")
    if "code" not in params:
        raise ValueError(f"No code in that address. Copy the whole address, starting {REDIRECT_URI}?code=")
    if params.get("state", [None])[0] != expected_state:
        raise ValueError("That address is from a different sign-in link. Use the latest link.")
    return params["code"][0]


def finish_login(user_id, pasted):
    store = user_store(user_id)
    with store.lock(LOCK_NAME):
        data = _read(store)
        pending = data.get("pending")
        if not pending or time.time() - pending["at"] > SIGN_IN_VALID_SECONDS:
            raise ValueError("The sign-in link has expired. Start again with /connect.")
        code = _parse_redirect(pasted, pending["state"])
        r = _request_token(data["client"], grant_type="authorization_code", code=code,
                           redirect_uri=REDIRECT_URI, code_verifier=pending["verifier"])
        if not r.ok:
            raise ValueError(f"INDmoney rejected the sign-in ({r.status_code}). Start again with /connect.")
        data.pop("tokens", None)
        _keep(data, r.json())
        data.pop("pending")
        store.write_json(TOKEN_FILE, data)


def _still_valid(data):
    return bool(data.get("tokens")) and data.get("expires_at", 0) - time.time() > RENEW_EARLY_SECONDS


def access_token(user_id):
    """A usable access token, renewing it if needed."""
    store = user_store(user_id)
    data = _read(store)
    if _still_valid(data):
        return data["tokens"]["access_token"]

    with store.lock(LOCK_NAME):
        # Another request may have renewed while this one waited.
        data = _read(store)
        if _still_valid(data):
            return data["tokens"]["access_token"]
        refresh_token = (data.get("tokens") or {}).get("refresh_token")
        if not refresh_token:
            raise NotConnected("INDmoney is not connected. Use /connect.")

        r = _request_token(data["client"], grant_type="refresh_token", refresh_token=refresh_token)
        if not r.ok:
            if "invalid_grant" in r.text:
                data.pop("tokens", None)
                store.write_json(TOKEN_FILE, data)
                raise NotConnected("The INDmoney sign-in has ended. Use /connect.")
            raise RuntimeError(f"INDmoney could not renew the sign-in ({r.status_code}); try again")

        _keep(data, r.json())
        store.write_json(TOKEN_FILE, data)
        return data["tokens"]["access_token"]


def is_connected(user_id):
    data = _read(user_store(user_id))
    return _still_valid(data) or bool((data.get("tokens") or {}).get("refresh_token"))


def disconnect(user_id):
    store = user_store(user_id)
    with store.lock(LOCK_NAME):
        store.delete(TOKEN_FILE)
