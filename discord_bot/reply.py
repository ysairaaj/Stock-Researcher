"""
Fill in the "thinking..." message, using the token Discord sent with the
request (valid for 15 minutes). No bot token is needed.
"""
import json
import time

import requests

API = "https://discord.com/api/v10"
# Discord's edge rejects the default Python user agent.
HEADERS = {"User-Agent": "DiscordBot (https://github.com/ysairaaj/Stock-Researcher, 1.0)"}
LIMIT = 2000          # characters in one message
MAX_MESSAGES = 3      # longer answers are attached as a file
TIMEOUT = 30


def split(text, limit=LIMIT):
    """Break at blank lines, then lines, then spaces."""
    chunks = []
    text = text.strip()
    while len(text) > limit:
        window = text[:limit]
        cut = next((i for i in (window.rfind("\n\n"), window.rfind("\n"), window.rfind(" ")) if i > limit // 2), limit)
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    return chunks + [text] if text else chunks


def reply_button():
    return [{"type": 1, "components": [{"type": 2, "style": 2, "label": "Reply", "custom_id": "reply"}]}]


class Reply:
    def __init__(self, application_id, token):
        self._url = f"{API}/webhooks/{application_id}/{token}"

    def _send(self, method, url, payload, file=None):
        payload = {"allowed_mentions": {"parse": []}, **payload}
        for attempt in range(3):
            if file:
                name, content = file
                body = content if isinstance(content, (bytes, bytearray)) else content.encode()
                kind = "image/png" if str(name).endswith(".png") else "application/octet-stream"
                r = requests.request(method, url, headers=HEADERS, timeout=TIMEOUT,
                                     data={"payload_json": json.dumps(payload)},
                                     files={"files[0]": (name, body, kind)})
            else:
                r = requests.request(method, url, headers=HEADERS, timeout=TIMEOUT, json=payload)
            if r.status_code != 429 or attempt == 2:
                break
            time.sleep(min(float(r.json().get("retry_after", 1)), 10))
        if not r.ok:
            raise RuntimeError(f"Discord refused the reply ({r.status_code})")

    def edit(self, content, components=None, file=None):
        self._send("PATCH", f"{self._url}/messages/@original",
                   {"content": content[:LIMIT], "components": components or []}, file)

    def add(self, content, components=None, file=None):
        self._send("POST", self._url, {"content": content[:LIMIT], "components": components or []}, file)

    def add_image(self, png, name="chart.png"):
        self.add(name, file=(name, png))

    def answer(self, text, components=None):
        """The whole answer: split, or attached when very long. Buttons go last."""
        chunks = split(text or "(empty answer)")
        if len(chunks) > MAX_MESSAGES:
            note = "\n\n*The full answer is attached.*"
            self.edit(split(text, LIMIT - len(note))[0] + note, components, file=("answer.md", text))
            return
        for i, chunk in enumerate(chunks):
            buttons = components if i == len(chunks) - 1 else None
            (self.edit if i == 0 else self.add)(chunk, buttons)
