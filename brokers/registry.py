"""
Broker registry. Adding a broker = one adapter class + one entry here.
"""
import config
from agent.context import current_user
from brokers.indmoney.adapter import IndmoneyAdapter

BROKERS = {
    "indmoney": IndmoneyAdapter,
}


def available_brokers():
    """Brokers that exist in code and are enabled in config/settings.json."""
    enabled = config.get("brokers", "enabled")
    return [name for name in BROKERS if name in enabled]


def get_adapters(broker="all"):
    """
    Return adapters bound to the current user. `broker` is a registry name or
    "all". Raises ValueError for an unknown or disabled name.
    """
    user_id = current_user()
    if broker in (None, "all", "*"):
        return [BROKERS[name](user_id) for name in available_brokers()]

    if broker not in available_brokers():
        raise ValueError(
            f"Unknown broker '{broker}'. Available: {', '.join(available_brokers())}"
        )

    return [BROKERS[broker](user_id)]
