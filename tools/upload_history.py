"""
Copy the portfolio history in memory/ into DynamoDB for one user. Safe to repeat.

    python -m tools.upload_history --user <discord id>
"""
import argparse
import os

import config
from agent.context import LOCAL_USER
from storage.local import LocalStorage
from tools.portfolio_history import (
    CHANGES_FILE,
    LATEST_SNAPSHOT_FILE,
    LATEST_WATCHLIST_FILE,
    SNAPSHOTS_FILE,
    WATCHLIST_FILE,
)


def upload(source, target, user_id):
    """Returns the number of events copied from the local user's history."""
    count = 0
    for name in (SNAPSHOTS_FILE, CHANGES_FILE, WATCHLIST_FILE):
        for event in source.read_events(LOCAL_USER, name):
            target.append_event(user_id, name, event)
            count += 1
    # The cloud's own "latest" copies are newer, if it has any.
    for name in (LATEST_SNAPSHOT_FILE, LATEST_WATCHLIST_FILE):
        data = source.read_json(LOCAL_USER, name)
        if data is not None and not target.exists(user_id, name):
            target.write_json(user_id, name, data)
    return count


def main():
    parser = argparse.ArgumentParser(description="Upload local portfolio history to DynamoDB.")
    parser.add_argument("--user", required=True, help="your Discord user id")
    args = parser.parse_args()

    config.load_env()
    os.environ["STORAGE_BACKEND"] = "dynamodb"
    from storage.store import get_backend

    count = upload(LocalStorage(), get_backend(), args.user)
    print(f"Copied {count} events for user {args.user}.")


if __name__ == "__main__":
    main()
