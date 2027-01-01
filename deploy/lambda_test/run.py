"""
Run the Lambda test.

    python deploy/lambda_test/run.py local    # in Docker, read-only except /tmp
    python deploy/lambda_test/run.py aws      # deploy, call twice, then delete
    python deploy/lambda_test/run.py cleanup  # delete the AWS resources again

Needs Docker, the AWS CLI (signed in), and CURSOR_API_KEY and INDSTOCKS_TOKEN
in .env.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
NAME = "stock-researcher-lambda-test"
REGION = "ap-south-1"


def run(*cmd, check=True, **kwargs):
    p = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if check and p.returncode:
        sys.exit(f"{' '.join(cmd[:3])} failed:\n{p.stderr.strip()[-1500:]}")
    return p


def aws(*args, **kwargs):
    return run("aws", *args, "--region", REGION, "--output", "json", **kwargs)


def payload():
    env = {}
    with open(os.path.join(ROOT, ".env"), encoding="utf-8") as f:
        for line in f:
            key, sep, value = line.strip().partition("=")
            if sep:
                env[key] = value.strip().strip("\"'")
    missing = [k for k in ("CURSOR_API_KEY", "INDSTOCKS_TOKEN") if not env.get(k)]
    if missing:
        sys.exit(f"Empty in .env: {', '.join(missing)}")
    return {"cursor_api_key": env["CURSOR_API_KEY"], "indstocks_token": env["INDSTOCKS_TOKEN"]}


def build():
    print("Building the image...")
    run("docker", "build", "--platform", "linux/arm64", "--provenance=false", "-t", NAME, HERE)


def local():
    build()
    run("docker", "rm", "-f", NAME, check=False)
    run("docker", "run", "-d", "--name", NAME, "--platform", "linux/arm64",
        "--read-only", "--tmpfs", "/tmp", "--memory", "1024m", "-p", "127.0.0.1:9000:8080", NAME)
    try:
        time.sleep(2)
        for label in ("first call", "second call"):
            r = requests.post("http://127.0.0.1:9000/2015-03-31/functions/function/invocations",
                              json=payload(), timeout=180)
            print(f"\n{label}:\n{json.dumps(r.json(), indent=2)}")
    finally:
        run("docker", "rm", "-f", NAME, check=False)


def deploy():
    build()
    account = json.loads(aws("sts", "get-caller-identity").stdout)["Account"]
    registry = f"{account}.dkr.ecr.{REGION}.amazonaws.com"
    image = f"{registry}/{NAME}:latest"

    print("Pushing the image to AWS...")
    aws("ecr", "create-repository", "--repository-name", NAME, check=False)
    password = run("aws", "ecr", "get-login-password", "--region", REGION).stdout
    run("docker", "login", "--username", "AWS", "--password-stdin", registry, input=password)
    run("docker", "tag", NAME, image)
    run("docker", "push", image)

    print("Creating the function...")
    trust = {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Principal": {"Service": "lambda.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    aws("iam", "create-role", "--role-name", NAME,
        "--assume-role-policy-document", json.dumps(trust), check=False)
    aws("iam", "attach-role-policy", "--role-name", NAME,
        "--policy-arn", "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole")

    # A new role takes a few seconds before Lambda can use it.
    for attempt in range(10):
        p = aws("lambda", "create-function", "--function-name", NAME, "--package-type", "Image",
                "--code", f"ImageUri={image}", "--role", f"arn:aws:iam::{account}:role/{NAME}",
                "--architectures", "arm64", "--memory-size", "1024", "--timeout", "120", check=False)
        if not p.returncode:
            break
        if "cannot be assumed" not in p.stderr:
            sys.exit(f"create-function failed:\n{p.stderr.strip()}")
        time.sleep(5)
    else:
        sys.exit("The role never became usable.")
    aws("lambda", "wait", "function-active-v2", "--function-name", NAME)


def invoke(label, body_file):
    with tempfile.TemporaryDirectory() as tmp:
        out = os.path.join(tmp, "response.json")
        meta = json.loads(aws(
            "lambda", "invoke", "--function-name", NAME, "--log-type", "Tail",
            "--cli-binary-format", "raw-in-base64-out", "--cli-read-timeout", "180",
            "--payload", f"file://{body_file}", out).stdout)
        with open(out, encoding="utf-8") as f:
            response = json.load(f)
    print(f"\n{label}:\n{json.dumps(response, indent=2)}")
    log = base64.b64decode(meta.get("LogResult", "")).decode(errors="replace")
    print("\n".join(line for line in log.splitlines() if line.startswith("REPORT")))


def on_aws():
    body = payload()
    try:
        deploy()
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(body, f)
            f.flush()
            invoke("cold call", f.name)
            invoke("warm call", f.name)
    finally:
        cleanup()


def cleanup():
    print("\nDeleting the test resources...")
    steps = {
        "function": ("lambda", "delete-function", "--function-name", NAME),
        "logs": ("logs", "delete-log-group", "--log-group-name", f"/aws/lambda/{NAME}"),
        "policy link": ("iam", "detach-role-policy", "--role-name", NAME, "--policy-arn",
                        "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"),
        "role": ("iam", "delete-role", "--role-name", NAME),
        "image store": ("ecr", "delete-repository", "--repository-name", NAME, "--force"),
    }
    for label, args in steps.items():
        p = aws(*args, check=False)
        missing = "NotFound" in p.stderr or "NoSuchEntity" in p.stderr
        print(f"  {label}: {'deleted' if not p.returncode else 'not there' if missing else p.stderr.strip()}")


if __name__ == "__main__":
    os.environ["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "")
    commands = {"local": local, "aws": on_aws, "cleanup": cleanup}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(__doc__)
    commands[sys.argv[1]]()
