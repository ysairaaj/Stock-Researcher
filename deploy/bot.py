"""
The Discord bot's AWS resources. Run through deploy/deploy.py.

Needs Docker, the signed-in AWS CLI, and DISCORD_BOT_TOKEN and CURSOR_API_KEY
in .env. Safe to repeat: running it again ships the current code.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile

import requests

import config
from discord_bot.commands import COMMANDS
from discord_bot.protocol import approved_ids
from discord_bot.reply import API, HEADERS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOT = config.section("bot")
STORAGE = config.section("storage")
REGION = STORAGE["region"]
NAME = BOT["name"]
FRONT = f"{NAME}-front"
WORKER = f"{NAME}-worker"
LOGS_POLICY = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"


def run(*cmd, check=True, **kwargs):
    p = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if check and p.returncode:
        sys.exit(f"{' '.join(cmd[:3])} failed:\n{p.stderr.strip()[-1500:]}")
    return p


def aws(*args, **kwargs):
    return run("aws", *args, "--region", REGION, "--output", "json", "--no-cli-pager", **kwargs)


def _exists(*args):
    return aws(*args, check=False).returncode == 0


def _discord(token, method, path, **kwargs):
    for _ in range(5):
        r = requests.request(method, f"{API}{path}", timeout=30,
                             headers={**HEADERS, "Authorization": f"Bot {token}"}, **kwargs)
        if r.status_code != 429:
            break
        time.sleep(float(r.json().get("retry_after", 2)))
    return r


def _put_parameter(name, value, secret):
    # Passed in a private file so a key never appears in the process list.
    with tempfile.NamedTemporaryFile("w") as f:
        f.write(value)
        f.flush()
        aws("ssm", "put-parameter", "--name", name, "--overwrite",
            "--type", "SecureString" if secret else "String", "--value", f"file://{f.name}")


# ---------------------------------------------------------------------------
# Approved users
# ---------------------------------------------------------------------------

def approved_users():
    p = aws("ssm", "get-parameter", "--name", BOT["approved_parameter"], check=False)
    return approved_ids(json.loads(p.stdout)["Parameter"]["Value"]) if p.returncode == 0 else set()


def set_approved(user_id, approved):
    if not user_id.isdigit():
        sys.exit("A Discord ID is a long number.")
    users = approved_users()
    users = users | {user_id} if approved else users - {user_id}
    if not users:
        sys.exit("At least one person must stay approved.")
    _put_parameter(BOT["approved_parameter"], ",".join(sorted(users)), secret=False)
    print(f"Approved: {', '.join(sorted(users))} (takes effect within a minute)")


# ---------------------------------------------------------------------------
# Deploy
# ---------------------------------------------------------------------------

def _push_image(account):
    registry = f"{account}.dkr.ecr.{REGION}.amazonaws.com"
    image = f"{registry}/{NAME}:{int(time.time())}"
    print("Building the worker image...")
    run("docker", "build", "--platform", "linux/arm64", "--provenance=false",
        "-f", os.path.join(ROOT, "deploy", "Dockerfile"), "-t", image, ROOT)

    if not _exists("ecr", "describe-repositories", "--repository-names", NAME):
        aws("ecr", "create-repository", "--repository-name", NAME)
    # Old images cost storage.
    aws("ecr", "put-lifecycle-policy", "--repository-name", NAME, "--lifecycle-policy-text", json.dumps(
        {"rules": [{"rulePriority": 1, "action": {"type": "expire"}, "selection": {
            "tagStatus": "any", "countType": "imageCountMoreThan", "countNumber": 2}}]}))
    print("Pushing it to AWS (a few minutes the first time)...")
    password = run("aws", "ecr", "get-login-password", "--region", REGION).stdout
    run("docker", "login", "--username", "AWS", "--password-stdin", registry, input=password)
    run("docker", "push", image)
    return image


def _role(name, statements):
    trust = {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    if not _exists("iam", "get-role", "--role-name", name):
        aws("iam", "create-role", "--role-name", name, "--assume-role-policy-document", json.dumps(trust))
    aws("iam", "attach-role-policy", "--role-name", name, "--policy-arn", LOGS_POLICY)
    aws("iam", "put-role-policy", "--role-name", name, "--policy-name", "access",
        "--policy-document", json.dumps({"Version": "2012-10-17", "Statement": statements}))


def _allow(actions, *resources):
    return {"Effect": "Allow", "Action": actions, "Resource": list(resources)}


def _function(account, name, memory, timeout, environment, code, create_only):
    """Create the function, or update its code and settings."""
    settings = ["--memory-size", str(memory), "--timeout", str(timeout),
                "--environment", json.dumps({"Variables": environment})]
    if _exists("lambda", "get-function", "--function-name", name):
        aws("lambda", "update-function-code", "--function-name", name, *code)
        aws("lambda", "wait", "function-updated-v2", "--function-name", name)
        aws("lambda", "update-function-configuration", "--function-name", name, *settings)
        aws("lambda", "wait", "function-updated-v2", "--function-name", name)
    else:
        # create-function takes a container image as --code ImageUri=..., not --image-uri.
        create_code = code
        if code[:1] == ["--image-uri"]:
            create_code = ["--code", f"ImageUri={code[1]}"]
        # A new role takes a few seconds before Lambda can use it.
        for _ in range(12):
            p = aws("lambda", "create-function", "--function-name", name, "--architectures", "arm64",
                    "--role", f"arn:aws:iam::{account}:role/{name}", *settings, *create_code, *create_only,
                    check=False)
            if p.returncode == 0:
                break
            if "cannot be assumed" not in p.stderr:
                sys.exit(f"create-function failed:\n{p.stderr.strip()}")
            time.sleep(5)
        else:
            sys.exit(f"The role for {name} never became usable.")
        aws("lambda", "wait", "function-active-v2", "--function-name", name)

    group = f"/aws/lambda/{name}"
    aws("logs", "create-log-group", "--log-group-name", group, check=False)
    aws("logs", "put-retention-policy", "--log-group-name", group, "--retention-in-days", "14")


def _front_zip(folder):
    """The front function: its own two files and the signature library."""
    packages = os.path.join(folder, "packages")
    run(sys.executable, "-m", "pip", "install", "--quiet", "--target", packages,
        "--platform", "manylinux2014_aarch64", "--implementation", "cp", "--python-version", "3.12",
        "--only-binary=:all:", "cryptography")
    path = os.path.join(folder, "front.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for base, _, files in os.walk(packages):
            for file in files:
                full = os.path.join(base, file)
                z.write(full, os.path.relpath(full, packages))
        for file in ("__init__.py", "front.py", "protocol.py"):
            z.write(os.path.join(ROOT, "discord_bot", file), f"discord_bot/{file}")
    return path


def _public_url():
    if not _exists("lambda", "get-function-url-config", "--function-name", FRONT):
        aws("lambda", "create-function-url-config", "--function-name", FRONT, "--auth-type", "NONE")
    # Public on purpose: the function checks Discord's signature on every request.
    for sid, action, extra in (
        ("public-url", "lambda:InvokeFunctionUrl", ["--function-url-auth-type", "NONE"]),
        ("public-url-invoke", "lambda:InvokeFunction", ["--invoked-via-function-url"]),
    ):
        p = aws("lambda", "add-permission", "--function-name", FRONT, "--statement-id", sid,
                "--action", action, "--principal", "*", *extra, check=False)
        if p.returncode and "ResourceConflictException" not in p.stderr:
            sys.exit(f"add-permission failed:\n{p.stderr.strip()}")
    return json.loads(aws("lambda", "get-function-url-config", "--function-name", FRONT).stdout)["FunctionUrl"]


def deploy():
    config.load_env()
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    cursor_key = os.environ.get("CURSOR_API_KEY", "").strip()
    if not token or not cursor_key:
        sys.exit("Put DISCORD_BOT_TOKEN and CURSOR_API_KEY in .env first.")
    r = _discord(token, "GET", "/applications/@me")
    if not r.ok:
        sys.exit(f"Discord rejected DISCORD_BOT_TOKEN ({r.status_code}).")
    application = r.json()
    app_id, public_key = application["id"], application["verify_key"]
    account = json.loads(aws("sts", "get-caller-identity").stdout)["Account"]

    if not approved_users():
        if application.get("team") or not application.get("owner"):
            sys.exit("Approve yourself first: python deploy/deploy.py approve <your Discord ID>")
        set_approved(application["owner"]["id"], True)
    _put_parameter(BOT["cursor_key_parameter"], cursor_key, secret=True)
    _put_parameter(BOT["bot_token_parameter"], token, secret=True)

    image = _push_image(account)

    def parameter(name):
        return f"arn:aws:ssm:{REGION}:{account}:parameter{name}"

    print("Setting up the worker...")
    _role(WORKER, [
        _allow(["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Query"],
               f"arn:aws:dynamodb:{REGION}:{account}:table/{STORAGE['table']}"),
        _allow(["ssm:GetParameter"], parameter(STORAGE["key_parameter"]),
               parameter(BOT["approved_parameter"]), parameter(BOT["cursor_key_parameter"]),
               parameter(BOT["bot_token_parameter"])),
        _allow(["ce:GetCostAndUsage"], "*"),
        _allow(["scheduler:CreateSchedule", "scheduler:DeleteSchedule", "scheduler:GetSchedule"],
               f"arn:aws:scheduler:{REGION}:{account}:schedule/default/sr-*"),
        {"Effect": "Allow", "Action": ["iam:PassRole"],
         "Resource": [f"arn:aws:iam::{account}:role/{SCHEDULER_ROLE}"],
         "Condition": {"StringEquals": {"iam:PassedToService": "scheduler.amazonaws.com"}}},
    ])
    _function(account, WORKER, BOT["worker_memory_mb"], BOT["worker_timeout_seconds"],
              {"DISCORD_PUBLIC_KEY": public_key, "STORAGE_BACKEND": "dynamodb", "LLM_PROVIDER": "composer",
               "ORDERS_ENABLED": "false",
               "ORDERS_ALLOWED_USERS": "",
               "WORKER_ARN": f"arn:aws:lambda:{REGION}:{account}:function:{WORKER}",
               "SCHEDULER_ROLE_ARN": f"arn:aws:iam::{account}:role/{SCHEDULER_ROLE}"},
              ["--image-uri", image], ["--package-type", "Image"])
    # Never run a request a second time by itself.
    aws("lambda", "put-function-event-invoke-config", "--function-name", WORKER,
        "--maximum-retry-attempts", "0", "--maximum-event-age-in-seconds", "600")

    print("Setting up the front...")
    worker_arn = f"arn:aws:lambda:{REGION}:{account}:function:{WORKER}"
    _role(FRONT, [
        _allow(["ssm:GetParameter"], parameter(BOT["approved_parameter"])),
        _allow(["lambda:InvokeFunction"], worker_arn),
    ])
    with tempfile.TemporaryDirectory() as folder:
        _function(account, FRONT, 512, 10,
                  {"DISCORD_PUBLIC_KEY": public_key, "WORKER_FUNCTION": WORKER,
                   "APPROVED_PARAMETER": BOT["approved_parameter"]},
                  ["--zip-file", f"fileb://{_front_zip(folder)}"],
                  ["--runtime", "python3.12", "--handler", "discord_bot.front.handler"])
    url = _public_url()

    print("Telling Discord where to send requests...")
    r = _discord(token, "PUT", f"/applications/{app_id}/commands", json=COMMANDS)
    if not r.ok:
        sys.exit(f"Registering the commands failed ({r.status_code}): {r.text[:500]}")
    # Discord calls the address to test it, which can fail while it is still new.
    for attempt in range(5):
        r = _discord(token, "PATCH", "/applications/@me", json={"interactions_endpoint_url": url})
        if r.ok:
            break
        time.sleep(5)
    else:
        sys.exit(f"Discord could not use {url} ({r.status_code}): {r.text[:500]}")

    print("Setting up the morning schedule...")
    _schedule(account, worker_arn)

    print("\nDeployed. If the bot is not in your server yet, add it with this link:\n"
          f"https://discord.com/oauth2/authorize?client_id={app_id}"
          "&scope=bot+applications.commands&integration_type=0")


SCHEDULE = f"{NAME}-daily"
SCHEDULER_ROLE = f"{NAME}-scheduler"


def _schedule(account, worker_arn):
    """7:30 IST every day. Safe to repeat: creates or updates the same schedule."""
    daily = config.section("daily")
    timezone = config.get("timezone", "name")
    hour, minute = int(daily["hour"]), int(daily["minute"])
    expression = f"cron({minute} {hour} * * ? *)"

    trust = {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow",
        "Principal": {"Service": "scheduler.amazonaws.com"},
        "Action": "sts:AssumeRole",
        "Condition": {"StringEquals": {"aws:SourceAccount": account}},
    }]}
    if not _exists("iam", "get-role", "--role-name", SCHEDULER_ROLE):
        aws("iam", "create-role", "--role-name", SCHEDULER_ROLE,
            "--assume-role-policy-document", json.dumps(trust))
    aws("iam", "put-role-policy", "--role-name", SCHEDULER_ROLE, "--policy-name", "invoke",
        "--policy-document", json.dumps({
            "Version": "2012-10-17",
            "Statement": [_allow(["lambda:InvokeFunction"], worker_arn)],
        }))

    schedule_arn = f"arn:aws:scheduler:{REGION}:{account}:schedule/default/{SCHEDULE}"
    p = aws("lambda", "add-permission", "--function-name", WORKER, "--statement-id", "daily-schedule",
            "--action", "lambda:InvokeFunction", "--principal", "scheduler.amazonaws.com",
            "--source-arn", schedule_arn, check=False)
    if p.returncode and "ResourceConflictException" not in p.stderr:
        sys.exit(f"add-permission failed:\n{p.stderr.strip()}")

    target = {
        "Arn": worker_arn,
        "RoleArn": f"arn:aws:iam::{account}:role/{SCHEDULER_ROLE}",
        "Input": json.dumps({"job": "daily"}),
        # The job itself is safe to repeat; one retry covers a brief outage.
        "RetryPolicy": {"MaximumRetryAttempts": 1, "MaximumEventAgeInSeconds": 3600},
    }
    args = [
        "--name", SCHEDULE,
        "--schedule-expression", expression,
        "--schedule-expression-timezone", timezone,
        "--flexible-time-window", json.dumps({"Mode": "OFF"}),
        "--target", json.dumps(target),
        "--state", "ENABLED",
    ]
    if _exists("scheduler", "get-schedule", "--name", SCHEDULE):
        aws("scheduler", "update-schedule", *args)
    else:
        # A new role can take a few seconds to be usable.
        for _ in range(8):
            created = aws("scheduler", "create-schedule", *args, check=False)
            if created.returncode == 0:
                break
            time.sleep(5)
        else:
            sys.exit(f"create-schedule failed:\n{created.stderr.strip()}")
    print(f"Morning run scheduled for {hour:02d}:{minute:02d} {timezone}.")


def run_daily_now():
    """Start the morning job once, without waiting for 7:30."""
    aws("lambda", "invoke", "--function-name", WORKER, "--invocation-type", "Event",
        "--cli-binary-format", "raw-in-base64-out",
        "--payload", json.dumps({"job": "daily"}), "/dev/null")
    print("Morning job started. The summary should arrive in Discord shortly.")


# ---------------------------------------------------------------------------
# Remove
# ---------------------------------------------------------------------------

def remove():
    """Everything the bot added; stored data and the encryption key stay."""
    steps = [
        ("scheduler", "delete-schedule", "--name", SCHEDULE),
        ("lambda", "delete-function-url-config", "--function-name", FRONT),
    ]
    for name in (FRONT, WORKER):
        steps += [
            ("lambda", "delete-function", "--function-name", name),
            ("logs", "delete-log-group", "--log-group-name", f"/aws/lambda/{name}"),
            ("iam", "delete-role-policy", "--role-name", name, "--policy-name", "access"),
            ("iam", "detach-role-policy", "--role-name", name, "--policy-arn", LOGS_POLICY),
            ("iam", "delete-role", "--role-name", name),
        ]
    steps += [
        ("ecr", "delete-repository", "--repository-name", NAME, "--force"),
        ("ssm", "delete-parameter", "--name", BOT["approved_parameter"]),
        ("ssm", "delete-parameter", "--name", BOT["cursor_key_parameter"]),
        ("ssm", "delete-parameter", "--name", BOT["bot_token_parameter"]),
        ("iam", "delete-role-policy", "--role-name", SCHEDULER_ROLE, "--policy-name", "invoke"),
        ("iam", "delete-role", "--role-name", SCHEDULER_ROLE),
    ]
    for args in steps:
        p = aws(*args, check=False)
        missing = "NotFound" in p.stderr or "NoSuchEntity" in p.stderr
        if p.returncode and not missing:
            print(p.stderr.strip())
    print("The bot's resources are removed.")
