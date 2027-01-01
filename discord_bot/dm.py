"""
Send a direct message. Unlike a reply to a command, this needs the bot token,
because Discord did not start the conversation.
"""
import time

import requests

from discord_bot.reply import API, HEADERS, split

TIMEOUT = 30


def send_dm(token, user_id, text, components=None):
    """Open (or reuse) the DM with `user_id` and post `text`, split if needed."""
    headers = {**HEADERS, "Authorization": f"Bot {token}"}
    channel = _discord("POST", f"{API}/users/@me/channels", headers, {"recipient_id": str(user_id)})
    chunks = split(text or "(empty message)")
    for i, chunk in enumerate(chunks):
        payload = {"content": chunk, "allowed_mentions": {"parse": []}}
        if components and i == len(chunks) - 1:
            payload["components"] = components
        _discord("POST", f"{API}/channels/{channel['id']}/messages", headers, payload)


def _discord(method, url, headers, payload):
    for attempt in range(3):
        r = requests.request(method, url, headers=headers, timeout=TIMEOUT, json=payload)
        if r.status_code != 429 or attempt == 2:
            break
        time.sleep(min(float(r.json().get("retry_after", 1)), 10))
    if not r.ok:
        raise RuntimeError(f"Discord refused the message ({r.status_code})")
    return r.json() if r.content else {}
