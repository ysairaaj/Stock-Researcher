"""
Test signing in to INDmoney from a phone by copying the redirect address back.

    python deploy/phone_login_test.py          # sign in
    python deploy/phone_login_test.py finish   # complete it using the copied address
    python deploy/phone_login_test.py check    # later: does it renew without a new login?

Nothing listens on the redirect address, so the phone shows a "can't connect"
page. That is what would happen with a hosted bot.
"""
import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from urllib.parse import parse_qs, urlencode, urlparse

try:
    # Without readline, macOS cuts off pasted input at 1024 characters.
    import readline  # noqa: F401
except ImportError:
    pass

import requests

BASE = "https://mcp.indmoney.com"
MCP_URL = f"{BASE}/mcp"
REDIRECT_URI = "http://localhost:8765/callback"
SCOPE = "portfolio:read"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_FILE = os.path.join(ROOT, "memory", "indmoney_phone_test.json")

session = requests.Session()
session.headers["User-Agent"] = "stock-researcher-login-test"


def load():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, encoding="utf-8") as f:
        return json.load(f)


def save(data):
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    fd = os.open(STATE_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def stamp(ts):
    return time.strftime("%d %b %Y %H:%M", time.localtime(ts))


def duration(seconds):
    if seconds is None:
        return "not stated"
    if seconds >= 172800:
        return f"{seconds / 86400:.1f} days"
    if seconds >= 3600:
        return f"{seconds / 3600:.1f} hours"
    return f"{seconds / 60:.0f} minutes"


def get_client(data):
    """Register once with INDmoney and reuse that registration afterwards."""
    if data.get("client"):
        return data["client"]
    r = session.post(f"{BASE}/register", timeout=30, json={
        "client_name": "Stock Researcher phone login test",
        "redirect_uris": [REDIRECT_URI],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": SCOPE,
        "token_endpoint_auth_method": "client_secret_post",
    })
    if not r.ok:
        sys.exit(f"Registration failed ({r.status_code}): {r.text}")
    data["client"] = r.json()
    save(data)
    return data["client"]


def request_token(client, **fields):
    fields["client_id"] = client["client_id"]
    fields["client_secret"] = client.get("client_secret", "")
    fields["resource"] = MCP_URL
    return session.post(f"{BASE}/token", data=fields, timeout=30)


def token_works(access_token):
    """Open an MCP session with the token. Reads no portfolio data."""
    r = session.post(MCP_URL, timeout=30, stream=True, headers={
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json, text/event-stream",
    }, json={
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "phone-login-test", "version": "1"},
        },
    })
    r.close()
    return r.status_code


def parse_redirect(pasted, expected_state):
    """Return the one-time code from the pasted address, or raise ValueError."""
    query = urlparse(pasted.strip().strip("<>")).query
    params = parse_qs(query)
    if "error" in params:
        raise ValueError(f"INDmoney returned an error: {params.get('error_description', params['error'])[0]}")
    if "code" not in params:
        raise ValueError(
            "No code in that address. Copy the whole address, starting "
            "http://localhost:8765/callback?code="
        )
    if params.get("state", [None])[0] != expected_state:
        raise ValueError("That address is from a different sign-in link. Use the link from this run.")
    return params["code"][0]


def copy_to_clipboard(text):
    try:
        subprocess.run(["pbcopy"], input=text.encode(), check=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False


def login():
    data = load()
    client = get_client(data)

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    url = f"{BASE}/authorize?" + urlencode({
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPE,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": MCP_URL,
    })

    # Saved so that 'finish' can complete this sign-in from another run.
    data["pending"] = {"verifier": verifier, "state": state}
    save(data)

    print("\n1. Send this link to your phone through a private Discord channel:\n")
    print(url)
    if copy_to_clipboard(url):
        print("\n   (already copied to your clipboard)")
    print("\n2. Open it on the phone and log in.")
    print("3. On the 'can't connect' page, copy the whole address.")
    print("4. Send it back to this Mac and paste it below. Do it promptly; the code expires.\n")

    if not sys.stdin.isatty():
        print("No keyboard input here. Copy the address on this Mac, then run with 'finish'.")
        return

    while True:
        try:
            code = parse_redirect(input("Address (Ctrl+C to stop): "), state)
            break
        except ValueError as e:
            print(f"   {e}")

    exchange(data, code)


def finish():
    """Complete the last sign-in using the address on the clipboard."""
    data = load()
    pending = data.get("pending")
    if not pending:
        sys.exit("No sign-in in progress. Run without arguments first.")
    try:
        pasted = subprocess.run(["pbpaste"], capture_output=True, text=True, check=True).stdout
        code = parse_redirect(pasted, pending["state"])
    except (OSError, subprocess.CalledProcessError):
        sys.exit("Could not read the clipboard.")
    except ValueError as e:
        sys.exit(str(e))
    exchange(data, code)


def exchange(data, code):
    r = request_token(data["client"], grant_type="authorization_code", code=code,
                      redirect_uri=REDIRECT_URI, code_verifier=data["pending"]["verifier"])
    if not r.ok:
        sys.exit(f"\nINDmoney rejected the sign-in ({r.status_code}): {r.text}")

    tokens = r.json()
    now = int(time.time())
    data.update(tokens=tokens, login_at=now, saved_at=now, checks=[])
    data.pop("pending", None)
    save(data)

    print("\nSigned in.")
    print(f"  Access token valid for: {duration(tokens.get('expires_in'))}")
    print(f"  Can renew without a new login: {'yes' if tokens.get('refresh_token') else 'no refresh token given'}")
    status = token_works(tokens["access_token"])
    print(f"  INDmoney accepts the token: {'yes' if status == 200 else f'no (HTTP {status})'}")
    print("\nRun this again with 'check' tomorrow and in 7 days.")


def check():
    data = load()
    tokens = data.get("tokens")
    if not tokens:
        sys.exit("No saved login. Run without 'check' first.")

    print(f"Signed in: {stamp(data['login_at'])} ({duration(time.time() - data['login_at'])} ago)")
    print(f"Token last issued: {stamp(data['saved_at'])}, valid for {duration(tokens.get('expires_in'))}")
    if not tokens.get("refresh_token"):
        sys.exit("No refresh token, so a new login is needed once the access token expires.")

    r = request_token(data["client"], grant_type="refresh_token",
                      refresh_token=tokens["refresh_token"])
    result = {"at": int(time.time()), "status": r.status_code}
    data.setdefault("checks", []).append(result)

    if not r.ok:
        save(data)
        sys.exit(f"Renewal failed ({r.status_code}): {r.text}")

    new = r.json()
    rotated = bool(new.get("refresh_token")) and new["refresh_token"] != tokens["refresh_token"]
    new.setdefault("refresh_token", tokens["refresh_token"])
    data.update(tokens=new, saved_at=result["at"])
    save(data)

    status = token_works(new["access_token"])
    print("Renewed without a new login.")
    print(f"  New access token valid for: {duration(new.get('expires_in'))}")
    print(f"  Refresh token replaced: {'yes' if rotated else 'no'}")
    print(f"  INDmoney accepts the new token: {'yes' if status == 200 else f'no (HTTP {status})'}")


if __name__ == "__main__":
    try:
        {"check": check, "finish": finish}.get(" ".join(sys.argv[1:]), login)()
    except KeyboardInterrupt:
        print("\nStopped.")
    except requests.RequestException as e:
        sys.exit(f"Could not reach INDmoney: {e}")
