"""
The public endpoint. Discord wants a reply within 3 seconds, so this only
checks who is asking, replies "thinking..." and starts the worker.

It cannot read the database. The worker gets Discord's signed request as it
arrived and checks the signature again, so this cannot invent a request.
"""
import base64
import json
import os
import time

from discord_bot import protocol

MAX_AGE_SECONDS = 5 * 60
APPROVED_CACHE_SECONDS = 60

# Buttons that open a popup. Discord only allows that as the first reply.
POPUPS = {
    "reply": ("ask_modal", "Continue the conversation", "question", "Your message"),
    "connect_paste": ("connect_modal", "Connect INDmoney", "address", "Address of the page that failed to load"),
}

_approved = {"ids": set(), "at": 0.0}


def _message(text):
    return {"type": protocol.MESSAGE, "data": {"content": text, "flags": protocol.ONLY_YOU}}


def _popup(custom_id, title, field, label, value=None, required=True):
    text_input = {"type": 4, "custom_id": field, "style": 1, "required": required, "max_length": 4000}
    if value not in (None, ""):
        text_input["value"] = str(value)[:4000]
    return {"type": protocol.MODAL, "data": {
        "custom_id": custom_id, "title": title,
        "components": [{"type": 18, "label": label, "component": text_input}],
    }}


def _edit_popup(custom_id):
    """Prefill from the button itself. The front still does not read the database."""
    parts = custom_id.split("|") if "|" in custom_id else custom_id.split(".")
    if len(parts) != 6:
        return _message("That card can no longer be edited.")
    _, card_id, version, kind, size, price = parts
    size_label = "Dollar amount" if kind == "m" else "Shares"
    fields = [
        {"type": 18, "label": size_label, "component": {
            "type": 4, "custom_id": "size", "style": 1, "required": True, "value": size, "max_length": 20}},
    ]
    if kind == "q":
        fields.append({"type": 18, "label": "Limit price", "component": {
            "type": 4, "custom_id": "price", "style": 1, "required": True,
            "value": "" if price == "-" else price, "max_length": 20}})
    return {"type": protocol.MODAL, "data": {
        "custom_id": f"edit_modal.{card_id}.{version}",
        "title": "Edit order",
        "components": fields,
    }}


def respond(interaction, is_approved, start_worker):
    """The reply to one verified interaction."""
    kind = interaction.get("type")
    if kind == protocol.PING:
        return {"type": protocol.PONG}

    asker = protocol.user_id(interaction)
    if not is_approved(asker):
        return _message(f"You are not approved to use this bot. Your Discord ID is {asker}.")
    if interaction.get("guild_id"):
        return _message("I only work in direct messages.")

    if kind == protocol.COMMAND and (interaction.get("data") or {}).get("name") == "token":
        return _popup("token_modal", "Today's trading token", "token", "Paste today's INDstocks token")

    if kind == protocol.BUTTON:
        custom_id = (interaction.get("data") or {}).get("custom_id") or ""
        popup = POPUPS.get(custom_id)
        if popup:
            return _popup(*popup)
        if custom_id.startswith("edit|") or custom_id.startswith("edit."):
            return _edit_popup(custom_id)
        try:
            start_worker()
        except Exception as e:
            print(f"[front] could not start the worker: {type(e).__name__}: {e}")
            return _message("I could not start on that. Please try again.")
        # Update the card in place. A new "thinking..." message would leave the old buttons live.
        return {"type": protocol.DEFERRED_UPDATE}

    if kind in (protocol.COMMAND, protocol.MODAL_SUBMIT):
        try:
            start_worker()
        except Exception as e:
            print(f"[front] could not start the worker: {type(e).__name__}: {e}")
            return _message("I could not start on that. Please try again.")
        custom_id = (interaction.get("data") or {}).get("custom_id") or ""
        if kind == protocol.MODAL_SUBMIT and custom_id.startswith("edit_modal."):
            return {"type": protocol.DEFERRED_UPDATE}
        return {"type": protocol.DEFERRED_MESSAGE}

    return _message("I don't know how to handle that.")


def _is_approved(user_id):
    if time.time() - _approved["at"] > APPROVED_CACHE_SECONDS:
        import boto3

        value = boto3.client("ssm").get_parameter(Name=os.environ["APPROVED_PARAMETER"])
        _approved.update(ids=protocol.approved_ids(value["Parameter"]["Value"]), at=time.time())
    return user_id in _approved["ids"]


def _reply(status, payload):
    return {"statusCode": status, "headers": {"content-type": "application/json"}, "body": json.dumps(payload)}


def handler(event, context):
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()
    signature = headers.get("x-signature-ed25519", "")
    timestamp = headers.get("x-signature-timestamp", "")

    if not protocol.verify(os.environ["DISCORD_PUBLIC_KEY"], signature, timestamp, body, MAX_AGE_SECONDS):
        return _reply(401, {"error": "bad signature"})

    def start_worker():
        import boto3

        boto3.client("lambda").invoke(
            FunctionName=os.environ["WORKER_FUNCTION"],
            InvocationType="Event",
            Payload=json.dumps({"body": body, "signature": signature, "timestamp": timestamp}),
        )

    return _reply(200, respond(json.loads(body), _is_approved, start_worker))
