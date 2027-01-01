"""
The scheduled morning run.

Every day: refresh holdings, watchlist and the price cache.
Tuesday to Saturday (India time): send each approved user their summary by
direct message, and add it to their chat so they can ask about it.

A second run on the same day does not send the summary again.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import config
from agent.context import user_context
from agent.memory_engine import add_message
from jobs.daily import run_daily
from storage import user_store

SENT_FILE = "daily/sent.json"
NOTICE = "The morning update failed. Ask me anything as usual; tomorrow's run will try again."


def _today():
    return datetime.now(ZoneInfo(config.get("timezone", "name")))


def summary_day(when=None):
    """True on the days a summary is sent (after a US trading day)."""
    when = when or _today()
    return when.strftime("%a").lower() in config.get("daily", "summary_days")


def _already_sent(day):
    return user_store().read_json(SENT_FILE, default={}).get("day") == day


def _mark_sent(day):
    user_store().write_json(SENT_FILE, {"day": day})


def deliver(user_ids, send, when=None, send_cards=None):
    """
    Run the daily job and message each user. `send(user_id, text)` delivers one
    direct message. Returns {user_id: "sent" | "skipped" | "refreshed" | "failed"}.
    """
    when = when or _today()
    day = when.date().isoformat()
    reports = run_daily(list(user_ids))
    outcome = {}

    for user_id in user_ids:
        report = reports.get(user_id) or {"error": "no report"}
        try:
            with user_context(user_id):
                if not summary_day(when):
                    outcome[user_id] = "refreshed"
                    continue
                with user_store().lock("daily-send"):
                    if _already_sent(day):
                        outcome[user_id] = "skipped"
                        continue

                    failed = "error" in report
                    text = NOTICE if failed else (report.get("text") or NOTICE)
                    # Marked before sending, so a repeated run cannot send twice.
                    _mark_sent(day)
                    try:
                        send(user_id, text)
                    except Exception:
                        user_store().delete(SENT_FILE)
                        raise
                    if not failed:
                        add_message("assistant", text)
                        if send_cards:
                            send_cards(user_id, report.get("opportunities") or [])
                    outcome[user_id] = "failed" if failed else "sent"
        except Exception as e:
            print(f"[morning] could not message user {user_id}: {e}")
            outcome[user_id] = "failed"
            try:
                send(user_id, NOTICE)
            except Exception as notice_error:
                print(f"[morning] could not send the failure notice: {notice_error}")
    return outcome
