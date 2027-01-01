"""
The storage interface and the key rules every backend shares.

Some key parts (tickers, report IDs) come from model-chosen tool arguments, so
they are checked here: a key can never step outside its owner's data.
"""
import re
from typing import Any, List, Protocol

_SEGMENT = re.compile(r"[A-Za-z0-9_^=\-][A-Za-z0-9._^=\-]*")
_USER_ID = re.compile(r"[a-z0-9_\-]+")

# Owner of public data such as price history. Never a real user.
SHARED = "_shared"


def is_safe_segment(text):
    return bool(_SEGMENT.fullmatch(str(text)))


def check_user_id(user_id):
    if not _USER_ID.fullmatch(user_id):
        raise ValueError(f"invalid user id: {user_id!r}")
    return user_id


def split_name(name):
    parts = str(name).split("/")
    if not all(is_safe_segment(p) for p in parts):
        raise ValueError(f"invalid storage name: {name!r}")
    return parts


class Storage(Protocol):
    def read_json(self, user_id: str, name: str, default: Any = None) -> Any: ...

    def write_json(self, user_id: str, name: str, data: Any) -> None: ...

    def read_text(self, user_id: str, name: str, default: Any = None) -> Any: ...

    def write_text(self, user_id: str, name: str, text: str) -> None: ...

    def append_event(self, user_id: str, name: str, event: dict) -> None: ...

    def read_events(self, user_id: str, name: str, limit: int) -> List[dict]: ...

    def list_names(self, user_id: str, prefix: str) -> List[str]: ...

    def exists(self, user_id: str, name: str) -> bool: ...

    def delete(self, user_id: str, name: str) -> None: ...

    def claim(self, user_id: str, name: str, seconds: int) -> bool:
        """True for the first caller only, until released or `seconds` pass."""

    def release(self, user_id: str, name: str) -> None: ...

    def compare_and_write(self, user_id: str, name: str, expected: Any, data: Any) -> bool:
        """Write `data` only if the stored JSON still equals `expected`. True if written."""
