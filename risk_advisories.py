"""Pure helpers for risk-block recommendations and notification deduplication."""

import time
import math


def minimum_lot_recommendation(
    *,
    symbol,
    currency,
    minimum_lot_risk,
    available_risk,
    risk_limit,
    broker_minimum_lot,
    usable_capital,
    risk_percent,
    capital_usage_percent=50.0,
    daily_available_risk=None,
    per_trade_risk_cap=None,
    total_open_risk_remaining=None,
    volume_step,
    tick_size,
    tick_value,
    contract_size,
    sl_distance_points,
):
    """Build a data-driven, advisory-only explanation for minimum-lot risk blocks."""
    currency = (currency or "account currency").upper() if currency else "account currency"
    risk_value = float(minimum_lot_risk)
    budget = float(available_risk)
    capital = float(usable_capital)
    pct = float(risk_percent)
    required_pct = risk_value / capital * 100.0 if capital > 0 else None
    required_capital = risk_value / (pct / 100.0) if pct > 0 else None
    usage_pct = float(capital_usage_percent)
    required_equity = required_capital / (usage_pct / 100.0) if required_capital is not None and usage_pct > 0 else None
    lot_guidance = (
        f"Broker SYMBOL_VOLUME_MIN is {broker_minimum_lot:g}; volume step is {float(volume_step):g}. "
        "The minimum is the smallest permitted lot; do not submit below it."
    )

    lines = [
        "AVENTA RISK MANAGEMENT",
        f"Entry {symbol} blocked: minimum-lot stop risk exceeds currently available risk.",
        "",
        f"Minimum Lot Risk : {currency} {risk_value:.2f}",
        f"Available Risk   : {currency} {budget:.2f}",
        f"Current Risk Cap : {currency} {float(risk_limit):.2f}",
        f"Broker Min Lot   : {float(broker_minimum_lot):g}",
        f"Usable Capital   : {currency} {capital:.2f}",
        f"Capital Usage    : {usage_pct:g}% of account equity",
        f"Per-Trade Cap    : {currency} {float(per_trade_risk_cap if per_trade_risk_cap is not None else risk_limit):.2f}",
        f"Daily Risk Left  : {currency} {float(daily_available_risk if daily_available_risk is not None else budget):.2f}",
        f"Open-Risk Left   : {currency} {float(total_open_risk_remaining if total_open_risk_remaining is not None else budget):.2f}",
        f"SL Distance      : {float(sl_distance_points):.2f} points",
        "",
        "SUGGESTIONS (advisory only):",
        "1. Confirm this symbol's tick size, tick value, contract size, and account currency with the broker.",
        "2. Check the existing Stop Loss distance; it was not changed automatically.",
        f"3. {lot_guidance}",
    ]
    if required_pct is not None:
        lines.append(f"4. Required risk percentage for this minimum lot: {required_pct:.4f}% of usable capital.")
    else:
        lines.append("4. Required risk percentage cannot be calculated because usable capital is unavailable.")
    if required_capital is not None:
        lines.append(
            f"5. Usable capital required at the current {pct:g}% setting: {currency} {required_capital:.2f}. "
            "Equivalent account equity at the configured capital-usage percentage: "
            f"{currency} {required_equity:.2f}. This is informational, not a recommendation to add funds."
        )
    else:
        lines.append("5. Capital needed cannot be calculated because the configured risk percentage is invalid.")
    lines.extend([
        f"Symbol specification: tick size={float(tick_size):g}, tick value={float(tick_value):g}, "
        f"contract size={float(contract_size):g}.",
        "",
        "Entry is NOT allowed with the current limits. Do not raise risk or alter the strategy to force it.",
    ])
    return "\n".join(lines)


class RiskNotificationDeduplicator:
    """Suppress repeat GUI notifications while leaving warning logging untouched."""

    def __init__(self, cooldown_seconds=300.0):
        self.cooldown_seconds = max(0.0, float(cooldown_seconds))
        self._last = {}

    def should_notify(self, key, fingerprint, now=None):
        now = time.monotonic() if now is None else float(now)
        previous = self._last.get(key)
        if previous is not None:
            previous_fingerprint, previous_time = previous
            if previous_fingerprint == fingerprint and now - previous_time < self.cooldown_seconds:
                return False
        self._last[key] = (fingerprint, now)
        return True


def fit_volume_to_risk_budget(*, minimum_volume, maximum_volume, volume_step, risk_budget, risk_for_volume):
    """Return the largest broker-step volume whose measured risk fits the budget.

    The risk callback must return risk in account currency. No minimum-lot override
    or upward rounding is performed.
    """
    minimum_volume = float(minimum_volume)
    maximum_volume = float(maximum_volume)
    volume_step = float(volume_step)
    risk_budget = float(risk_budget)
    if minimum_volume <= 0 or maximum_volume < minimum_volume or volume_step <= 0 or risk_budget < 0:
        return None

    minimum_risk = risk_for_volume(minimum_volume)
    if minimum_risk is None or float(minimum_risk) > risk_budget + 1e-10:
        return None

    precision = len(f"{volume_step:.10f}".rstrip("0").rstrip(".").partition(".")[2])
    risk_per_volume = float(minimum_risk) / minimum_volume
    maximum_steps = int(math.floor((maximum_volume - minimum_volume) / volume_step + 1e-10))
    budget_steps = int(math.floor((risk_budget / risk_per_volume - minimum_volume) / volume_step + 1e-10))
    step_count = min(maximum_steps, max(0, budget_steps))
    volume = round(minimum_volume + step_count * volume_step, precision)

    while volume >= minimum_volume - 1e-12:
        measured_risk = risk_for_volume(volume)
        if measured_risk is not None and float(measured_risk) <= risk_budget + 1e-10:
            return volume, float(measured_risk)
        volume = round(volume - volume_step, precision)
    return None
