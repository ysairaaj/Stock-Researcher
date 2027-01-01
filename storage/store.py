"""A storage backend bound to one user."""
import os
from functools import lru_cache

import config
from agent.context import current_user
from storage.base import SHARED
from storage.local import LocalStorage


@lru_cache(maxsize=1)
def get_backend():
    """STORAGE_BACKEND=local (default) or dynamodb."""
    name = os.environ.get("STORAGE_BACKEND", "").strip().lower() or "local"
    if name == "local":
        return LocalStorage()
    if name == "dynamodb":
        from storage.dynamo import DynamoStorage

        settings = config.section("storage")
        return DynamoStorage.from_aws(settings["table"], settings["region"], settings["key_parameter"])
    raise ValueError(f"STORAGE_BACKEND must be local or dynamodb, not {name!r}")


class UserStore:
    def __init__(self, backend, user_id):
        self._backend = backend
        self.user_id = user_id

    def read_json(self, name, default=None):
        return self._backend.read_json(self.user_id, name, default)

    def write_json(self, name, data):
        self._backend.write_json(self.user_id, name, data)

    def read_text(self, name, default=None):
        return self._backend.read_text(self.user_id, name, default)

    def write_text(self, name, text):
        self._backend.write_text(self.user_id, name, text)

    def append_event(self, name, event):
        self._backend.append_event(self.user_id, name, event)

    def read_events(self, name, limit=None):
        return self._backend.read_events(self.user_id, name, limit)

    def list_names(self, prefix):
        return self._backend.list_names(self.user_id, prefix)

    def exists(self, name):
        return self._backend.exists(self.user_id, name)

    def delete(self, name):
        self._backend.delete(self.user_id, name)

    def lock(self, name):
        return self._backend.lock(self.user_id, name)

    def claim(self, name, seconds):
        return self._backend.claim(self.user_id, name, seconds)

    def release(self, name):
        self._backend.release(self.user_id, name)

    def compare_and_write(self, name, expected, data):
        return self._backend.compare_and_write(self.user_id, name, expected, data)


def user_store(user_id=None):
    """Store for `user_id`, or for the current user when omitted."""
    return UserStore(get_backend(), current_user() if user_id is None else str(user_id))


def shared_store():
    """Public data only: everyone's requests read and write it."""
    return UserStore(get_backend(), SHARED)
