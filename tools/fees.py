"""Estimated INDmoney US-stock charges. The live order preview can still differ."""

# From INDmoney's published US charges. IFSCA is stated as including GST.
PLANS = {
    "A": {"rate": 0.0025, "minimum": 0.0, "maximum": 25.0},
    "B": {"rate": 0.0010, "minimum": 0.6, "maximum": 10.0},
}
GST = 0.18
SEC_SELL = 0.0000206
IFSCA = 0.00005


def estimate(order_usd, side, plan="A"):
    plan = str(plan or "A").upper()
    if plan not in PLANS:
        plan = "A"
    rules = PLANS[plan]
    brokerage = min(rules["maximum"], max(rules["minimum"], order_usd * rules["rate"]))
    gst = brokerage * GST
    sec = max(0.01, order_usd * SEC_SELL) if str(side).upper() == "SELL" and order_usd else 0.0
    ifsca = max(0.01, order_usd * IFSCA) if order_usd else 0.0
    total = brokerage + gst + sec + ifsca
    return {
        "plan": plan,
        "brokerage": round(brokerage, 2),
        "gst": round(gst, 2),
        "sec": round(sec, 2),
        "ifsca": round(ifsca, 2),
        "total": round(total, 2),
    }
