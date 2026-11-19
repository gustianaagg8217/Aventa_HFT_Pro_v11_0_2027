import math
from typing import Any


def convert_usd_to_idr(amount_usd: Any, exchange_rate: Any) -> float | None:
    try:
        amount = float(str(amount_usd).replace("$", "").replace(",", "").strip())
        rate = float(exchange_rate)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(amount) or not math.isfinite(rate) or rate <= 0:
        return None
    return amount * rate


def format_idr(amount: float | None) -> str:
    if amount is None or not math.isfinite(amount):
        return "—"
    return f"Rp {amount:,.0f}".replace(",", ".")
