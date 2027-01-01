"""
One way to ask the model, whichever provider is configured.

LLM_PROVIDER=ollama (default) runs a local model; composer uses the Cursor SDK.
There is no fallback from one to the other, so usage is never billed by surprise.
"""
import os

from agent.composer_model import ask_composer
from agent.model_manager import ask_with_fallback

PROVIDERS = ("ollama", "composer")


def llm_provider():
    provider = os.environ.get("LLM_PROVIDER", "").strip().lower() or "ollama"
    if provider not in PROVIDERS:
        raise ValueError(f"LLM_PROVIDER must be one of {', '.join(PROVIDERS)}, not {provider!r}")
    return provider


def ask_llm(prompt, model=None, num_predict=None):
    """`num_predict` caps the reply length on Ollama; Composer has no such setting."""
    if llm_provider() == "composer":
        return ask_composer(prompt, model_override=model)

    return ask_with_fallback(prompt, model_override=model, num_predict=num_predict)
