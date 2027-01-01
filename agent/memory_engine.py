"""The current user's chat session and small saved items."""
import config
from storage import user_store

CONVERSATION_FILE = "conversation.json"

SUMMARY_ROLE = "summary"


def load_memory(file):
    return user_store().read_json(file, default={})


def save_memory(file, data):
    user_store().write_json(file, data)


# --------------------------
# Conversation Memory
# --------------------------

def load_conversation():
    return user_store().read_json(CONVERSATION_FILE, default=[])


def save_conversation(history):
    user_store().write_json(CONVERSATION_FILE, history)


def add_message(role, content):
    history = load_conversation()
    history.append({"role": role, "content": content})
    save_conversation(history)
    return history


def clear_conversation():
    user_store().delete(CONVERSATION_FILE)


def _size(messages):
    return sum(len(str(m.get("content", ""))) for m in messages)


def compact_conversation(summarise, max_chars=None):
    """
    Once the session passes `max_chars`, replace its older part with a summary
    so that about half of `max_chars` remains.

    `summarise(messages, max_summary_chars)` returns the summary text. If it
    fails, the session is left alone and summarised on a later message.
    """
    max_chars = max_chars or config.get("session", "max_chars")
    history = load_conversation()
    if _size(history) <= max_chars:
        return history

    summary_chars = max_chars // 8
    keep_chars = max_chars // 2 - summary_chars

    # Keep the newest messages that fit; the latest one is always kept.
    start = len(history) - 1
    while start > 0 and _size(history[start - 1:]) <= keep_chars:
        start -= 1
    older, recent = history[:start], history[start:]
    if not older:
        return history

    try:
        summary = (summarise(older, summary_chars) or "").strip()
    except Exception as e:
        print(f"[memory] could not summarise the session: {e}")
        return history
    if not summary:
        return history

    history = [{"role": SUMMARY_ROLE, "content": summary[:summary_chars]}] + recent
    save_conversation(history)
    print(f"[memory] summarised {len(older)} older messages")
    return history
