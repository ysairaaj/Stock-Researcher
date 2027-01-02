"""The slash commands, registered with Discord by deploy/deploy.py."""

STRING, NUMBER = 3, 10


def _command(name, description, *options):
    return {
        "name": name, "description": description, "type": 1, "options": list(options),
        # Direct messages with the bot only.
        "contexts": [1], "integration_types": [0, 1],
    }


def _option(kind, name, description, required=False):
    return {"type": kind, "name": name, "description": description, "required": required}


COMMANDS = [
    _command("ask", "Ask about stocks or your portfolio",
             _option(STRING, "question", "Your question", required=True)),
    _command("chart", "Weekly chart of one stock with nearby levels",
             _option(STRING, "ticker", "Stock symbol", required=True)),
    _command("research", "Full research of your holdings and watchlist (takes a few minutes)"),
    _command("connect", "Sign in to INDmoney"),
    _command("disconnect", "Sign out of INDmoney"),
    _command("new", "Start a fresh conversation"),
    _command("status", "Your connection, usage and limits"),
    _command("spend", "This month's AWS and bot model spend"),
    _command("token", "Open the token page and save today's trading token"),
    _command("buy", "Draft a buy for you to review",
             _option(STRING, "ticker", "Stock symbol", required=True),
             _option(NUMBER, "amount", "Dollars to spend, for a market buy"),
             _option(NUMBER, "shares", "Shares, for a limit buy"),
             _option(NUMBER, "price", "Limit price")),
    _command("sell", "Draft a sell for you to review",
             _option(STRING, "ticker", "Stock symbol", required=True),
             _option(NUMBER, "shares", "Shares to sell", required=True),
             _option(NUMBER, "price", "Limit price; leave empty for a market sell")),
    _command("settings", "See or change your limits",
             _option(STRING, "brokerage_plan", "INDmoney US plan: A or B"),
             _option(NUMBER, "max_order_usd", "Most one order may be, in dollars"),
             _option(NUMBER, "risk_percent", "Risk per trade, as a percent of the portfolio"),
             _option(NUMBER, "max_position_percent", "Largest share of the portfolio in one stock")),
]
