import argparse
import webbrowser

try:
    # Without readline, macOS cuts off pasted input at 1024 characters.
    import readline  # noqa: F401
except ImportError:
    pass

import config
from agent.agent_controller import run_agent
from agent.context import LOCAL_USER, user_context
from agent.llm_interface import llm_provider
from agent.memory_engine import clear_conversation
from tools.holdings_aggregator import disconnect_broker, finish_broker_login, start_broker_login


def connect():
    link = start_broker_login()
    print("\nSign in to INDmoney (the link should open in your browser):\n")
    print(link)
    webbrowser.open(link)
    print("\nAfterwards the page says it can't connect. That is expected.")
    pasted = input("Paste that page's whole address here (Enter to cancel): ").strip()
    if not pasted:
        print("\nCancelled.\n")
        return
    try:
        finish_broker_login(pasted)
    except ValueError as e:
        print(f"\n{e}\n")
        return
    print("\nINDmoney connected.\n")


parser = argparse.ArgumentParser()

parser.add_argument(
    "--model",
    type=str,
    help="Override model"
)

args = parser.parse_args()

config.load_env()

print("==== LOCAL TRADING AI ====\n")
print(f"Model provider: {llm_provider()}")
print("Commands: /connect, /disconnect, /new (fresh conversation).\n")

while True:

    try:
        query = input("Ask: ")
    except (EOFError, KeyboardInterrupt):
        print()
        break

    with user_context(LOCAL_USER):

        if query.strip() == "/new":
            clear_conversation()
            print("\nStarted a new conversation.\n")
            continue

        if query.strip() == "/connect":
            connect()
            continue

        if query.strip() == "/disconnect":
            disconnect_broker()
            print("\nINDmoney disconnected.\n")
            continue

        result = run_agent(query, model=args.model)

    print("\nAI:\n")
    print(result)
    print("\n-----------------\n")
