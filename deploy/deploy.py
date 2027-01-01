"""
Create the AWS resources, using the signed-in AWS CLI.

    python deploy/deploy.py storage          # table and encryption key (safe to repeat)
    python deploy/deploy.py remove-storage   # deletes both, and all stored data
    python deploy/deploy.py bot              # the Discord bot (safe to repeat; ships current code)
    python deploy/deploy.py remove-bot       # removes the bot, keeps stored data
    python deploy/deploy.py approve <id>     # let a Discord user use the bot
    python deploy/deploy.py unapprove <id>
    python deploy/deploy.py daily             # run the morning job now

Names and region come from config/settings.json.
"""
import base64
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config

SETTINGS = config.section("storage")
TABLE = SETTINGS["table"]
KEY_PARAMETER = SETTINGS["key_parameter"]


def aws(*args, check=True):
    result = subprocess.run(
        ["aws", *args, "--region", SETTINGS["region"], "--no-cli-pager"],
        capture_output=True, text=True,
    )
    if check and result.returncode:
        sys.exit(f"aws {args[0]} {args[1]} failed:\n{result.stderr.strip()}")
    return result


def create_table():
    if aws("dynamodb", "describe-table", "--table-name", TABLE, check=False).returncode == 0:
        print(f"Table {TABLE} already exists.")
    else:
        aws("dynamodb", "create-table", "--table-name", TABLE,
            "--attribute-definitions", "AttributeName=pk,AttributeType=S", "AttributeName=sk,AttributeType=S",
            "--key-schema", "AttributeName=pk,KeyType=HASH", "AttributeName=sk,KeyType=RANGE",
            "--billing-mode", "PAY_PER_REQUEST",
            "--deletion-protection-enabled")
        aws("dynamodb", "wait", "table-exists", "--table-name", TABLE)
        print(f"Created table {TABLE}.")

    ttl = aws("dynamodb", "describe-time-to-live", "--table-name", TABLE).stdout
    if '"ENABLED"' not in ttl and '"ENABLING"' not in ttl:
        aws("dynamodb", "update-time-to-live", "--table-name", TABLE,
            "--time-to-live-specification", "Enabled=true,AttributeName=expires_at")
        print("Turned on automatic deletion of expired items.")


def create_key():
    """Never overwrites: a new key would make stored data unreadable."""
    if aws("ssm", "get-parameter", "--name", KEY_PARAMETER, check=False).returncode == 0:
        print(f"Encryption key {KEY_PARAMETER} already exists.")
        return
    # Passed in a private file so the key never appears in the process list.
    with tempfile.NamedTemporaryFile("w") as f:
        f.write(base64.b64encode(os.urandom(32)).decode())
        f.flush()
        aws("ssm", "put-parameter", "--name", KEY_PARAMETER, "--type", "SecureString",
            "--value", f"file://{f.name}")
    print(f"Created encryption key {KEY_PARAMETER}.")


def remove_storage():
    answer = input(f"This deletes table {TABLE} and its key. Type {TABLE} to confirm: ")
    if answer.strip() != TABLE:
        sys.exit("Nothing deleted.")
    aws("dynamodb", "update-table", "--table-name", TABLE, "--no-deletion-protection-enabled", check=False)
    aws("dynamodb", "delete-table", "--table-name", TABLE, check=False)
    aws("ssm", "delete-parameter", "--name", KEY_PARAMETER, check=False)
    print("Deleted.")


def main():
    command = " ".join(sys.argv[1:])
    if command.startswith(("bot", "remove-bot", "approve ", "unapprove ", "daily")):
        import bot

        if command == "bot":
            create_table()
            create_key()
            bot.deploy()
        elif command == "remove-bot":
            bot.remove()
        elif command == "daily":
            bot.run_daily_now()
        elif len(sys.argv) == 3 and sys.argv[1] in ("approve", "unapprove"):
            bot.set_approved(sys.argv[2], sys.argv[1] == "approve")
        else:
            sys.exit(__doc__)
    elif command == "storage":
        create_table()
        create_key()
    elif command == "remove-storage":
        remove_storage()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
