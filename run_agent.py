import argparse

import config
from agent.agent_controller import run_agent
from agent.context import LOCAL_USER, user_context
from agent.llm_interface import llm_provider
from agent.memory_engine import clear_conversation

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
print("Type /new to start a fresh conversation.\n")

while True:

    query = input("Ask: ")

    with user_context(LOCAL_USER):

        if query.strip() == "/new":
            clear_conversation()
            print("\nStarted a new conversation.\n")
            continue

        result = run_agent(query, model=args.model)

    print("\nAI:\n")
    print(result)
    print("\n-----------------\n")
