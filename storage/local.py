"""
Files under memory/.

The local CLI user keeps the files directly in memory/, where they have always
been. Every other user gets memory/users/<id>/.
"""
import fcntl
import json
import os
import tempfile
import time
from contextlib import contextmanager

from agent.context import LOCAL_USER
from storage.base import SHARED, check_user_id, split_name

USERS_DIR = "users"


class LocalStorage:
    def __init__(self, root="memory"):
        self.root = root

    def _path(self, user_id, name):
        check_user_id(user_id)
        parts = split_name(name)
        if user_id == SHARED:
            return os.path.join(self.root, "cache", *parts)
        if user_id != LOCAL_USER:
            return os.path.join(self.root, USERS_DIR, user_id, *parts)
        # The local user's folder contains everyone else's; keep it out of reach.
        if parts[0].lower() == USERS_DIR:
            raise ValueError(f"invalid storage name: {name!r}")
        return os.path.join(self.root, *parts)

    def read_text(self, user_id, name, default=None):
        path = self._path(user_id, name)
        if not os.path.exists(path):
            return default
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def write_text(self, user_id, name, text):
        """Replace the file in one step, readable by its owner only."""
        path = self._path(user_id, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd, temp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.remove(temp)

    def read_json(self, user_id, name, default=None):
        """`default` also covers a damaged file."""
        try:
            text = self.read_text(user_id, name)
            return default if text is None else json.loads(text)
        except (OSError, json.JSONDecodeError):
            return default

    def write_json(self, user_id, name, data):
        self.write_text(user_id, name, json.dumps(data, indent=2, default=str))

    def append_event(self, user_id, name, event):
        path = self._path(user_id, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(event, default=str) + "\n")

    def read_events(self, user_id, name, limit=None):
        """The newest `limit` events, oldest first; all of them when None."""
        text = self.read_text(user_id, name, default="")
        lines = [line for line in text.splitlines() if line.strip()]
        if limit is not None:
            lines = lines[-max(1, int(limit)):]
        events = []
        for line in lines:
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return events

    def list_names(self, user_id, prefix):
        """Names of the files directly under `prefix`."""
        folder = self._path(user_id, prefix)
        if not os.path.isdir(folder):
            return []
        return sorted(
            f"{prefix}/{entry}" for entry in os.listdir(folder)
            if os.path.isfile(os.path.join(folder, entry))
        )

    def exists(self, user_id, name):
        return os.path.exists(self._path(user_id, name))

    def delete(self, user_id, name):
        path = self._path(user_id, name)
        if os.path.exists(path):
            os.remove(path)

    def compare_and_write(self, user_id, name, expected, data):
        with self.lock(user_id, f"cas-{name}"):
            if self.read_json(user_id, name) != expected:
                return False
            self.write_json(user_id, name, data)
            return True

    def claim(self, user_id, name, seconds):
        with self.lock(user_id, f"claim-{name}"):
            held_until = self.read_json(user_id, f"{name}.claim", default=0)
            if held_until > time.time():
                return False
            self.write_json(user_id, f"{name}.claim", time.time() + seconds)
            return True

    def release(self, user_id, name):
        self.delete(user_id, f"{name}.claim")

    @contextmanager
    def lock(self, user_id, name):
        """Only one holder at a time, across processes on this machine."""
        path = self._path(user_id, f"{name}.lock")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)
