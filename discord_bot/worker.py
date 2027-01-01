"""
Does the work for one Discord request, then fills in the reply.

The user comes only from the request Discord signed; it is checked here again,
along with the approved list, before any of their data is touched.
"""
import contextlib
import json
import logging
import os
import signal
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

import config
from agent.agent_controller import needs_research_portfolio, run_agent
from agent.context import user_context
from agent.memory_engine import clear_conversation
from discord_bot import protocol
from discord_bot.reply import Reply, reply_button
from storage import user_store
from tools.holdings_aggregator import (
    CACHE_FILE,
    broker_status,
    disconnect_broker,
    finish_broker_login,
    start_broker_login,
)
from tools.trade_planner import get_risk_settings, max_order_usd, set_risk_settings

log = logging.getLogger("worker")
log.setLevel(logging.INFO)

# Older than the token Discord gave us to reply with.
MAX_AGE_SECONDS = 15 * 60
# Stop this long before Lambda would, so there is time to say so.
STOP_EARLY_SECONDS = 20
USAGE_FILE = "usage.json"

PHONE_STYLE = """

SCREEN: the user reads this in Discord on a phone. Keep the final answer short
(under 1800 characters unless they ask for detail). No tables. Use short
headings in bold and bullet lists.
"""


class OutOfTime(BaseException):
    """Not an Exception, so nothing on the way out swallows it."""


# ---------------------------------------------------------------------------
# Daily question limit
# ---------------------------------------------------------------------------

def _today():
    return datetime.now(ZoneInfo(config.get("timezone", "name"))).date().isoformat()


def _daily_limit():
    preferences = user_store().read_json("preferences.json", default={})
    return int(preferences.get("daily_questions") or config.get("limits", "daily_questions"))


def _used_today():
    usage = user_store().read_json(USAGE_FILE, default={})
    return usage.get("used", 0) if usage.get("day") == _today() else 0


def _charge(weight):
    """Add to today's count; False, and nothing added, if it would pass the limit."""
    with user_store().lock("usage"):
        used = _used_today()
        if weight > 0 and used + weight > _daily_limit():
            return False
        user_store().write_json(USAGE_FILE, {"day": _today(), "used": max(0, used + weight)})
    return True


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def _ask(question, reply):
    research = needs_research_portfolio(question)
    weight = config.get("limits", "research_weight") if research else 1
    store = user_store()
    # Two at once would overwrite each other's chat history.
    if not store.claim("busy", config.get("bot", "worker_timeout_seconds")):
        reply.answer("I'm still working on your previous question. Ask again when it has answered.")
        return
    try:
        if not _charge(weight):
            reply.answer(f"You have used today's limit ({_used_today()} of {_daily_limit()}). "
                         "It resets at midnight IST.")
            return
        try:
            if research:
                reply.edit("Researching your holdings and watchlist. This takes a few minutes.")
            answer = run_agent(question, instructions=PHONE_STYLE)
        except BaseException:
            _charge(-weight)  # a failed question does not count
            raise
        quoted = question if len(question) <= 200 else question[:197] + "..."
        reply.answer(f"> {' '.join(quoted.split())}\n\n{answer}", reply_button())
    finally:
        store.release("busy")


def _connect(reply):
    link = start_broker_login()
    buttons = [{"type": 2, "style": 1, "label": "Paste address", "custom_id": "connect_paste"}]
    text = ("**Connect INDmoney**\n"
            "1. Open the sign-in link and sign in.\n"
            "2. The page afterwards says it can't connect. That is expected.\n"
            "3. Copy that page's whole address, then tap **Paste address**.")
    if len(link) <= 512:  # Discord's limit for a link button
        buttons.insert(0, {"type": 2, "style": 5, "label": "Sign in", "url": link})
    else:
        text += f"\n\n<{link}>"
    reply.edit(text, [{"type": 1, "components": buttons}])


def _status():
    cache = user_store().read_json(CACHE_FILE, default={})
    lines = [f"{name}: {'connected' if s['connected'] else 'not connected (use /connect)'}"
             for name, s in broker_status().items()]
    lines.append(f"Holdings last read: {cache.get('as_of') or 'not yet'}")
    lines.append(f"Questions today: {_used_today()} of {_daily_limit()}")
    lines.append(f"Order limit: ${max_order_usd():,.0f}")
    return "\n".join(lines)


def _settings(options):
    ceiling = config.get("limits", "max_order_usd_ceiling")
    order_limit = options.get("max_order_usd")
    if order_limit is not None:
        if not 0 < order_limit <= ceiling:
            return f"The order limit must be above $0 and at most ${ceiling:,.0f}."
        with user_store().lock("preferences"):
            preferences = user_store().read_json("preferences.json", default={})
            preferences["max_order_usd"] = float(order_limit)
            user_store().write_json("preferences.json", preferences)

    changes = {}
    for option, setting in (("risk_percent", "risk_percent"), ("max_position_percent", "max_position_pct")):
        value = options.get(option)
        if value is not None:
            if not 0 < value <= 100:
                return f"{option} must be between 0 and 100."
            changes[setting] = value / 100
    if changes:
        result = set_risk_settings(**changes)
        if isinstance(result, dict) and result.get("error"):
            return f"Could not change that: {result['error']}"

    risk = get_risk_settings()
    return (f"Order limit: ${max_order_usd():,.0f}\n"
            f"Risk per trade: {risk['risk_percent'] * 100:g}%\n"
            f"Largest position: {risk['max_position_pct'] * 100:g}%\n"
            f"Questions a day: {_daily_limit()}")


def _fields(components):
    """Text typed into a popup, whatever it is nested in."""
    values = {}
    for item in components or []:
        if "value" in item and "custom_id" in item:
            values[item["custom_id"]] = item["value"]
        nested = item.get("components") or ([item["component"]] if "component" in item else [])
        values.update(_fields(nested))
    return values


def dispatch(interaction, reply):
    """Run one command for the current user (see user_context)."""
    data = interaction.get("data") or {}
    if interaction.get("type") == protocol.MODAL_SUBMIT:
        fields = _fields(data.get("components"))
        if data.get("custom_id") == "ask_modal":
            _ask(fields.get("question", "").strip(), reply)
        elif data.get("custom_id") == "connect_modal":
            try:
                finish_broker_login(fields.get("address", ""))
            except ValueError as e:
                reply.answer(str(e))
                return
            reply.answer("INDmoney connected.")
        return

    name = data.get("name")
    options = {o["name"]: o.get("value") for o in data.get("options") or []}
    if name == "ask":
        _ask(str(options.get("question", "")).strip(), reply)
    elif name == "research":
        _ask("Analyze my portfolio", reply)
    elif name == "connect":
        _connect(reply)
    elif name == "disconnect":
        disconnect_broker()
        reply.answer("INDmoney disconnected.")
    elif name == "new":
        clear_conversation()
        reply.answer("Started a new conversation.")
    elif name == "status":
        reply.answer(_status())
    elif name == "settings":
        reply.answer(_settings(options))
    else:
        reply.answer("I don't know that command.")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def _quiet():
    """The tools print portfolio values; keep those out of the cloud logs."""
    with open(os.devnull, "w") as devnull, contextlib.redirect_stdout(devnull):
        yield


def handle(event, approved, make_reply=Reply, max_age_seconds=MAX_AGE_SECONDS):
    body = event.get("body") or ""
    if not protocol.verify(os.environ["DISCORD_PUBLIC_KEY"], event.get("signature", ""),
                           event.get("timestamp", ""), body, max_age_seconds):
        log.warning("refused a request with a bad or old signature")
        return
    interaction = json.loads(body)
    asker = protocol.user_id(interaction)
    if asker not in approved or interaction.get("guild_id"):
        log.warning("refused a request from %s", asker)
        return

    reply = make_reply(interaction["application_id"], interaction["token"])
    with user_context(asker):
        # Discord or Lambda may deliver the same request twice.
        if not user_store().claim(f"seen-{interaction['id']}", 24 * 3600):
            return
        name = (interaction.get("data") or {}).get("name") or (interaction.get("data") or {}).get("custom_id")
        started = time.time()
        try:
            with _quiet():
                dispatch(interaction, reply)
            log.info("user %s %s done in %.1fs", asker, name, time.time() - started)
        except OutOfTime:
            log.error("user %s %s ran out of time", asker, name)
            reply.edit("That took too long and I stopped. Try a narrower question.")
        except Exception:
            reference = uuid.uuid4().hex[:8]
            log.exception("user %s %s failed (%s)", asker, name, reference)
            reply.edit(f"Something went wrong (reference {reference}). Please try again.")


def _load_secrets():
    """API keys from Parameter Store into the environment, once per instance."""
    if os.environ.get("CURSOR_API_KEY"):
        return
    import boto3

    value = boto3.client("ssm").get_parameter(
        Name=config.get("bot", "cursor_key_parameter"), WithDecryption=True)
    os.environ["CURSOR_API_KEY"] = value["Parameter"]["Value"]


def _approved():
    import boto3

    value = boto3.client("ssm").get_parameter(Name=config.get("bot", "approved_parameter"))
    return protocol.approved_ids(value["Parameter"]["Value"])


def _stop(signum, frame):
    raise OutOfTime()


def _bot_token():
    if os.environ.get("DISCORD_BOT_TOKEN"):
        return os.environ["DISCORD_BOT_TOKEN"]
    import boto3

    value = boto3.client("ssm").get_parameter(
        Name=config.get("bot", "bot_token_parameter"), WithDecryption=True)
    os.environ["DISCORD_BOT_TOKEN"] = value["Parameter"]["Value"]
    return os.environ["DISCORD_BOT_TOKEN"]


def run_morning():
    """The scheduled daily job. Safe to run twice."""
    from discord_bot.dm import send_dm
    from jobs.morning import deliver

    token = _bot_token()
    approved = _approved()
    with _quiet():
        outcome = deliver(sorted(approved), lambda user_id, text: send_dm(token, user_id, text))
    log.info("morning run: %s", outcome)
    return outcome


def handler(event, context):
    signal.signal(signal.SIGALRM, _stop)
    signal.alarm(max(1, int(context.get_remaining_time_in_millis() / 1000) - STOP_EARLY_SECONDS))
    try:
        if isinstance(event, dict) and event.get("job") == "daily":
            return run_morning()
        _load_secrets()
        handle(event, _approved())
    finally:
        signal.alarm(0)
