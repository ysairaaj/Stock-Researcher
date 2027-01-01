"""
What `front` and `worker` share about Discord's requests. Kept free of the rest
of the project, because `front` is deployed with only this and itself.
"""
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

# Interaction types (incoming)
PING = 1
COMMAND = 2
BUTTON = 3
MODAL_SUBMIT = 5

# Response types (outgoing)
PONG = 1
MESSAGE = 4
DEFERRED_MESSAGE = 5
DEFERRED_UPDATE = 6  # button or edit popup: update the card already on screen
MODAL = 9

ONLY_YOU = 64  # message flag
BOT_DM = 1     # interaction context


def verify(public_key_hex, signature_hex, timestamp, body, max_age_seconds):
    """True only if Discord signed exactly this body, recently."""
    try:
        if abs(time.time() - int(timestamp)) > max_age_seconds:
            return False
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        key.verify(bytes.fromhex(signature_hex), str(timestamp).encode() + body.encode())
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def user_id(interaction):
    """Who Discord says is asking: `member` in servers, `user` in direct messages."""
    user = interaction.get("user") or (interaction.get("member") or {}).get("user") or {}
    return str(user.get("id") or "")


def approved_ids(text):
    return {part.strip() for part in str(text or "").split(",") if part.strip().isdigit()}
