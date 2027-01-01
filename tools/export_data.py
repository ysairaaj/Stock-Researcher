"""
Download one user's portfolio snapshots and history.

    python -m tools.export_data                                  # local files
    STORAGE_BACKEND=dynamodb python -m tools.export_data --user <discord id>
"""
import argparse
import json
import os

import config
from agent.context import LOCAL_USER
from storage import user_store
from tools.portfolio_history import (
    CHANGES_FILE,
    LATEST_SNAPSHOT_FILE,
    LATEST_WATCHLIST_FILE,
    SNAPSHOTS_FILE,
    WATCHLIST_FILE,
)


def export(user_id, folder):
    """Write the files under `folder` and return their paths."""
    store = user_store(user_id)
    written = []

    def save(name, text):
        path = os.path.join(folder, *name.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        written.append(path)

    for name in (SNAPSHOTS_FILE, CHANGES_FILE, WATCHLIST_FILE):
        events = store.read_events(name)
        if events:
            save(name, "".join(json.dumps(e, default=str) + "\n" for e in events))

    for name in (LATEST_SNAPSHOT_FILE, LATEST_WATCHLIST_FILE):
        data = store.read_json(name)
        if data is not None:
            save(name, json.dumps(data, indent=2, default=str))

    return written


def main():
    parser = argparse.ArgumentParser(description="Download a user's snapshots and history.")
    parser.add_argument("--user", default=LOCAL_USER)
    parser.add_argument("--out", help="folder to write (default: export/<user>)")
    args = parser.parse_args()

    config.load_env()
    written = export(args.user, args.out or os.path.join("export", args.user))
    print("\n".join(written) if written else f"Nothing stored for user {args.user}.")


if __name__ == "__main__":
    main()
