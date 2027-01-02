"""
Order cards. The model and the slash commands only create cards. A card is sent
only when its owner taps Confirm, and only when orders are switched on.
"""
import os
import secrets
import time

import config
from brokers.indmoney.trading import IndstocksTrading, TradingError
from storage import user_store
from tools.fees import estimate
from tools.trade_planner import max_order_usd

# Tests replace this. Production uses the current user's INDstocks connection.
_broker_factory = IndstocksTrading


FINAL = ("FILLED", "CANCELLED", "REJECTED", "FAILED", "EXPIRED")
# Tests replace this so cancel and status checks do not wait.
_pause = time.sleep


def orders_enabled():
    flag = os.environ.get("ORDERS_ENABLED", "").strip().lower()
    if flag in ("0", "false", "no"):
        on = False
    elif flag in ("1", "true", "yes"):
        on = True
    else:
        on = bool(config.get("orders", "enabled"))
    if not on:
        return False
    allowed = {part.strip() for part in os.environ.get("ORDERS_ALLOWED_USERS", "").split(",") if part.strip()}
    if not allowed:
        return False
    from agent.context import current_user

    try:
        return str(current_user()) in allowed
    except Exception:
        return False


def broker():
    from agent.context import current_user

    return _broker_factory(current_user())


def _name(card_id):
    return f"orders/{card_id}.json"


def _plan():
    prefs = user_store().read_json("preferences.json", default={})
    return str(prefs.get("brokerage_plan") or config.get("orders", "default_plan")).upper()


def load(card_id):
    return user_store().read_json(_name(card_id))


def save(card):
    user_store().write_json(_name(card["id"]), card)
    return card


def create_card(ticker, side, order_type, reason="", amount_usd=None, shares=None, limit_price=None,
                stop=None, target=None, sell_all=False):
    """A ready card. Raises ValueError with a sentence the user can read."""
    ticker = str(ticker).upper().strip()
    side = str(side).upper()
    order_type = str(order_type).upper()
    if side not in ("BUY", "SELL") or order_type not in ("MARKET", "LIMIT"):
        raise ValueError("Side must be buy or sell, and type market or limit.")
    if order_type == "MARKET" and side == "BUY" and not amount_usd:
        raise ValueError("A market buy needs a dollar amount.")
    if order_type == "LIMIT" and (not shares or not limit_price):
        raise ValueError("A limit order needs shares and a price.")
    if order_type == "MARKET" and side == "SELL" and not sell_all and not shares and not amount_usd:
        raise ValueError("A market sell needs a share count, a dollar amount, or sell-all.")

    # A market sell has no price yet. Confirm checks the live holding and the limit.
    if order_type == "MARKET" and side == "SELL":
        if sell_all:
            pass
        elif amount_usd is not None:
            if float(amount_usd) <= 0:
                raise ValueError("The order size must be above zero.")
            if float(amount_usd) > max_order_usd():
                raise ValueError(f"That is above your order limit of ${max_order_usd():,.0f}.")
        elif float(shares) <= 0:
            raise ValueError("The order size must be above zero.")
    else:
        value = float(amount_usd or 0) or float(shares or 0) * float(limit_price or 0)
        if value <= 0:
            raise ValueError("The order size must be above zero.")
        if value > max_order_usd():
            raise ValueError(f"That is above your order limit of ${max_order_usd():,.0f}.")

    now = int(time.time())
    card = {
        "id": secrets.token_hex(4),
        "version": 1,
        "status": "ready",
        "ticker": ticker,
        "side": side,
        "order_type": order_type,
        "amount_usd": None if amount_usd is None else round(float(amount_usd), 2),
        "shares": None if shares is None else float(shares),
        "sell_all": bool(sell_all),
        "limit_price": None if limit_price is None else round(float(limit_price), 2),
        "stop": stop,
        "target": target,
        "reason": str(reason or "")[:180],
        "created_at": now,
        "expires_at": now + int(config.get("orders", "card_hours") * 3600),
        "confirm_by": None,
        "order_id": None,
        "result": None,
    }
    return save(card)


def card_text(card):
    size = ("all shares" if card.get("sell_all")
            else f"${card['amount_usd']:,.2f}" if card.get("amount_usd") is not None
            else f"{card['shares']:g} shares")
    price = f" at ${card['limit_price']:,.2f}" if card.get("limit_price") else ""
    lines = [
        f"**{card['side']} {card['ticker']}** · {card['order_type'].title()} · {size}{price}",
    ]
    if card.get("reason"):
        lines.append(card["reason"])
    if card.get("stop") or card.get("target"):
        lines.append(
            f"Suggested stop ${card['stop']}, target ${card['target']} (information only, not sent)."
            if card.get("stop") and card.get("target")
            else "Suggested levels are information only."
        )
    lines.append("Nothing is sent until you tap Review, then Confirm.")
    if not orders_enabled():
        lines.append("Orders are switched off, so Confirm will not send anything.")
    return "\n".join(lines)


def card_buttons(card):
    # Pipes, not dots: dollar amounts and limit prices contain dots.
    edit = "|".join([
        "edit", card["id"], str(card["version"]),
        "m" if card.get("amount_usd") is not None else "q",
        str(card["amount_usd"] if card.get("amount_usd") is not None else (card["shares"] or 0)),
        str(card["limit_price"] or "-"),
    ])
    return [{"type": 1, "components": [
        {"type": 2, "style": 1, "label": "Review", "custom_id": f"review.{card['id']}.{card['version']}"},
        {"type": 2, "style": 2, "label": "Edit", "custom_id": edit[:100]},
        {"type": 2, "style": 4, "label": "Dismiss", "custom_id": f"dismiss.{card['id']}.{card['version']}"},
    ]}]


def propose_order(ticker, side, reason="", order_type="market", amount_usd=None, shares=None,
                  limit_price=None, stop=None, target=None):
    """Model tool: create a card. It cannot place an order."""
    from tools.order_cards import pending

    try:
        card = create_card(ticker, side, order_type, reason, amount_usd, shares, limit_price, stop, target)
    except ValueError as e:
        return {"error": str(e)}
    pending().append(card["id"])
    return {"card_id": card["id"], "status": "ready", "note": "Show nothing as placed. The user must confirm."}


_pending = []


def pending():
    return _pending


def take_pending():
    cards = list(_pending)
    _pending.clear()
    return cards


def edit_card(card_id, version, size, price):
    card = load(card_id)
    if not card or card["status"] != "ready" or card["version"] != int(version):
        raise ValueError("That card changed. Use the latest card.")
    if card.get("sell_all"):
        card["sell_all"] = False
        card["amount_usd"] = None
    if card.get("amount_usd") is not None:
        card["amount_usd"] = round(float(size), 2)
        value = card["amount_usd"]
        if value <= 0 or value > max_order_usd():
            raise ValueError(f"The size must be above $0 and at most ${max_order_usd():,.0f}.")
    else:
        card["shares"] = float(size)
        if price not in (None, "", "-"):
            card["limit_price"] = round(float(price), 2)
        if card["shares"] <= 0:
            raise ValueError("The share count must be above zero.")
        # A market sell has no price yet. Confirm checks the live value and the limit.
        if card.get("limit_price"):
            value = card["shares"] * float(card["limit_price"])
            if value > max_order_usd():
                raise ValueError(f"The size must be above $0 and at most ${max_order_usd():,.0f}.")
    card["version"] += 1
    card["confirm_by"] = None
    return save(card)


def dismiss(card_id, version):
    card = load(card_id)
    if not card or card["version"] != int(version) or card["status"] != "ready":
        raise ValueError("That card is no longer open.")
    card["status"] = "dismissed"
    return save(card)


def review(card_id, version):
    card = load(card_id)
    if not card or card["status"] != "ready" or int(card["version"]) != int(version):
        raise ValueError("That card is no longer open.")
    if card["expires_at"] <= time.time():
        raise ValueError("That card has expired.")
    trade = broker()
    if not trade.token_ready():
        raise ValueError("Today's trading token is missing. Use /token.")
    quote = trade.quote(card["ticker"])
    if card.get("sell_all"):
        card["shares"] = trade.holding_quantity(card["ticker"])
        value = card["shares"] * quote["price"]
    elif card.get("amount_usd") is not None:
        value = card["amount_usd"]
    else:
        value = card["shares"] * quote["price"]
    if card["order_type"] == "LIMIT":
        value = card["shares"] * card["limit_price"]
    fees = estimate(value, card["side"], _plan())
    card["confirm_by"] = int(time.time()) + int(config.get("orders", "confirm_minutes") * 60)
    card["review_price"] = quote["price"]
    save(card)
    text = (
        f"{card_text(card)}\n\n"
        f"Live price ${quote['price']:,.2f}. Estimated charges ${fees['total']:,.2f} "
        f"(brokerage ${fees['brokerage']:,.2f} + GST ${fees['gst']:,.2f}, plan {fees['plan']}).\n"
        f"Confirm within {config.get('orders', 'confirm_minutes')} minutes."
    )
    buttons = [{"type": 1, "components": [
        {"type": 2, "style": 3, "label": "Confirm", "custom_id": f"confirm.{card['id']}.{card['version']}"},
        {"type": 2, "style": 2, "label": "Cancel", "custom_id": f"cancel.{card['id']}.{card['version']}"},
    ]}]
    return text, buttons


def _same_order(card, row, since):
    if row.get("remarks"):
        return str(row.get("remarks")) == card["id"]
    if str(row.get("symbol", "")).upper() != card["ticker"]:
        return False
    if str(row.get("txn_type", "")).upper() != card["side"]:
        return False
    if str(row.get("order_type", "")).upper() != card["order_type"]:
        return False
    return True


def _refresh_status(card):
    """Read the latest status. Never places or cancels."""
    if not card.get("order_id"):
        return card
    found = broker().get_order(card["order_id"])
    card["result"] = found.get("order_status") or card.get("result")
    if found.get("remarks"):
        card["remarks"] = found.get("remarks")
    return save(card)


def placed_buttons(card):
    if not card or card.get("status") not in ("placed", "unknown"):
        return None
    if card.get("status") == "unknown" or not card.get("order_id"):
        return [{"type": 1, "components": [
            {"type": 2, "style": 1, "label": "Check again", "custom_id": f"check.{card['id']}"},
        ]}]
    if str(card.get("result") or "").upper() in FINAL:
        return None
    return [{"type": 1, "components": [
        {"type": 2, "style": 4, "label": "Cancel order", "custom_id": f"cancel_order.{card['id']}"},
        {"type": 2, "style": 1, "label": "Check again", "custom_id": f"check.{card['id']}"},
    ]}]


def check_card(card_id):
    """Look up an unknown result. Never places or resends."""
    card = load(card_id)
    if not card:
        return None
    if card["status"] == "placed" and card.get("order_id"):
        return _refresh_status(card)
    if card["status"] not in ("sending", "unknown"):
        return card
    trade = broker()
    if card.get("order_id"):
        card["status"] = "placed"
        return _refresh_status(card)
    matches = [row for row in trade.order_book() if _same_order(card, row, card.get("sent_at") or 0)]
    if len(matches) == 1:
        card["order_id"] = matches[0].get("order_id")
        card["status"] = "placed"
        card["result"] = matches[0].get("order_status")
        if matches[0].get("remarks"):
            card["remarks"] = matches[0].get("remarks")
        return save(card)
    card["status"] = "unknown"
    card["result"] = "not confirmed"
    return save(card)


def cancel_placed(card_id):
    """Cancel a live order this user already placed. Safe to tap twice."""
    card = load(card_id)
    if not card or not card.get("order_id"):
        raise ValueError("There is no open order to cancel.")
    trade = broker()
    if not trade.token_ready():
        raise ValueError("Today's trading token is missing. Use /token.")
    card = _refresh_status(card)
    status = str(card.get("result") or "").upper()
    if status in FINAL:
        return card, f"This order is already {status}."

    last_error = None
    for attempt in range(3):
        try:
            trade.cancel(card["order_id"])
            last_error = None
            break
        except TradingError as e:
            last_error = e
            if e.code == "pending_broker_confirmation" and attempt < 2:
                _pause(3)
                continue
            if e.code in ("timeout", "order_outcome_unknown", "network"):
                break
            raise ValueError(str(e)) from e
    if last_error and last_error.code not in ("timeout", "order_outcome_unknown", "network"):
        raise ValueError(str(last_error))

    for wait in (2, 3, 5):
        _pause(wait)
        card = _refresh_status(card)
        if str(card.get("result") or "").upper() in FINAL:
            break
    status = str(card.get("result") or "not confirmed")
    if status.upper() == "CANCELLED":
        return card, "Order cancelled."
    if status.upper() in FINAL:
        return card, f"Order {status}."
    return card, "Cancel requested. The order is not confirmed cancelled yet. Tap Check again."


def confirm(card_id, version, schedule_check=None, schedule_refresh=None):
    """
    Send at most once. Returns (card, message).
    `schedule_check(card)` must succeed before a live send.
    """
    stored = load(card_id)
    if not stored:
        raise ValueError("That card was not found.")
    card = dict(stored)
    if card["status"] != "ready":
        return card, f"This order is already {card['status']}."
    if int(card["version"]) != int(version):
        raise ValueError("That card was edited. Review the latest card.")
    if not card.get("confirm_by") or card["confirm_by"] < time.time():
        raise ValueError("The confirmation expired. Tap Review again.")
    if card["expires_at"] <= time.time():
        raise ValueError("That card has expired.")

    trade = broker()
    if not trade.token_ready():
        raise ValueError("Today's trading token is missing. Use /token.")

    if card["side"] == "SELL":
        held = trade.holding_quantity(card["ticker"])
        if held <= 0:
            raise ValueError("The live portfolio does not show enough shares to sell.")
        if card.get("sell_all"):
            card["shares"] = held
            card["amount_usd"] = None
        elif card.get("amount_usd") is not None:
            live_value = held * trade.quote(card["ticker"])["price"]
            if card["amount_usd"] > live_value:
                raise ValueError("The live portfolio is worth less than this sell amount.")
        elif (card.get("shares") or 0) > held:
            raise ValueError("The live portfolio does not show enough shares to sell.")

    value = card["amount_usd"]
    if value is None:
        price = card["limit_price"] or trade.quote(card["ticker"])["price"]
        value = (card["shares"] or 0) * price
    # A sell-all exit closes a holding. The per-order cap is for new size.
    if value > max_order_usd() and not card.get("sell_all"):
        raise ValueError(f"That is above your order limit of ${max_order_usd():,.0f}.")
    if card["order_type"] == "MARKET" and not trade.market_open():
        raise ValueError("The market is closed for market orders. Edit this into a limit order.")

    if not orders_enabled():
        return card, "Orders are switched off. Nothing was sent."

    sending = dict(card, status="sending", sent_at=int(time.time()))
    if not user_store().compare_and_write(_name(card_id), stored, sending):
        current = load(card_id)
        return current, f"This order is already {current['status']}."

    if schedule_check is None or not schedule_check(sending):
        sending["status"] = "ready"
        save(sending)
        raise ValueError("Could not arrange the follow-up check, so the order was not sent.")

    instrument = trade.instrument(card["ticker"])
    payload = {
        "security_id": instrument["security_id"],
        "txn_type": card["side"],
        "order_type": card["order_type"],
        "validity": "DAY",
        "remarks": card["id"],
    }
    if card.get("sell_all"):
        payload["quantity"] = card["shares"]
    elif card.get("amount_usd") is not None:
        payload["amount"] = card["amount_usd"]
    else:
        payload["quantity"] = card["shares"]
    if card["order_type"] == "LIMIT":
        payload["price"] = card["limit_price"]

    try:
        placed = trade.place(payload)
    except TradingError as e:
        if e.code in ("timeout", "order_outcome_unknown", "network"):
            sending["status"] = "unknown"
            save(sending)
            return check_card(card_id), "Not confirmed yet. I will not send it again."
        sending["status"] = "rejected"
        sending["result"] = str(e)
        save(sending)
        return sending, str(e)

    data = placed.get("data") or placed
    sending["order_id"] = data.get("order_id")
    sending["status"] = "placed"
    sending["result"] = data.get("order_status")
    save(sending)
    if sending.get("order_id"):
        _pause(2)
        sending = _refresh_status(sending)
    if schedule_refresh:
        schedule_refresh(sending)
    status = sending.get("result") or "sent"
    extra = ""
    if str(status).upper() not in FINAL:
        extra = " Tap Cancel order if you want to withdraw it."
    return sending, f"Order {status}.{extra}"
