"""Defaults from config/settings.json, and secrets or switches from .env."""
import json
import os
from functools import lru_cache

_HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(_HERE, "settings.json")
ENV_FILE = os.path.join(os.path.dirname(_HERE), ".env")


def load_env(path=ENV_FILE):
    """Add .env values to the environment. Variables already set win."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            value = value.strip().strip("\"'")
            if sep and value and not key.startswith("#"):
                os.environ.setdefault(key.strip(), value)


@lru_cache(maxsize=1)
def _read():
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def get(section, key):
    return _read()[section][key]


def section(name):
    return dict(_read()[name])
