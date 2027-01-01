"""Defaults for the whole app, read from config/settings.json."""
import json
import os
from functools import lru_cache

SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")


@lru_cache(maxsize=1)
def _read():
    with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def get(section, key):
    return _read()[section][key]


def section(name):
    return dict(_read()[name])
