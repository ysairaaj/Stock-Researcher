"""
Composer through the Cursor SDK, used as a plain text model.

The agent loop runs the tools itself, so the SDK agent gets none: it sees an
empty folder and only returns text. Usage is billed to CURSOR_API_KEY's account.
"""
import atexit
import os
import shutil
import tempfile
from functools import lru_cache

import config

# A custom system_prompt is not enabled for every account, so this is prepended.
INSTRUCTION = (
    "You are the text model inside a stock research program. You cannot run "
    "anything yourself. The program runs tools for you when you reply with the "
    "JSON its instructions describe. Reply with that JSON only."
)


@lru_cache(maxsize=1)
def _empty_folder():
    path = tempfile.mkdtemp(prefix="stock-llm-")
    atexit.register(shutil.rmtree, path, ignore_errors=True)
    return path


def ask_composer(prompt, model_override=None):
    from cursor_sdk import Agent, AgentOptions, LocalAgentOptions, ModelParameterValue, ModelSelection

    api_key = os.environ.get("CURSOR_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("LLM_PROVIDER=composer needs CURSOR_API_KEY (see .env.example)")

    model = model_override or config.get("model", "composer")
    # Composer's default variant is "fast", which costs more, so always say which.
    params = []
    if model.startswith("composer"):
        fast = "true" if config.get("model", "composer_fast") else "false"
        params = [ModelParameterValue(id="fast", value=fast)]

    result = Agent.prompt(f"{INSTRUCTION}\n\n{prompt}", AgentOptions(
        api_key=api_key,
        model=ModelSelection(id=model, params=params),
        tools=[],
        local=LocalAgentOptions(cwd=_empty_folder()),
    ))
    if result.status != "finished":
        raise RuntimeError(f"Composer run {result.status}: {result.error_message}")

    usage = result.usage
    if usage:
        print(f"[model] {model}: {usage.input_tokens} tokens in, {usage.output_tokens} out")
        from tools.spend import record_model_usage
        record_model_usage(usage)
    return result.result or ""
