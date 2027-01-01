"""
Send a direct message. Unlike a reply to a command, this needs the bot token,
because Discord did not start the conversation.
"""
import time

import requests

from discord_bot.reply import API, HEADERS, split

TIMEOUT = 30


def send_dm(token, user_id, text):
    """Open (or reuse) the DM with `user_id` and post `text`, split if needed."""
    headers = {**HEADERS, "Authorization": f"Bot {token}"}
    channel = _discord("POST", f"{API}/users/@me/channels", headers, {"recipient_id": str(user_id)})
    for chunk in split(text or "(empty message)"):
        _discord("POST", f"{API}/channels/{channel['id']}/messages", headers, {
            "content": chunk,
            "allowed_mentions": {"parse": []},
        })


def _discord(method, url, headers, payload):
    for attempt in range(3):
        r = requests.request(method, url, headers=headers, timeout=TIMEOUT, json=payload)
        if r.status_code != 429 or attempt == 2:
            break
        time.sleep(min(float(r.json().get("retry_after", 1)), 10))
    if not r.ok:
        raise RuntimeError(f"Discord refused the message ({r.status_code})")
    return r.json() if r.content else {}
