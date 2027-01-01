"""Deterministic policy engine. No LLM is involved in any decision here.

evaluate() compares a merchant-signed cart against the user-signed intent and the
budget already committed, and returns allow / deny / step_up with the rules that fired.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo

from .models import CartMandate, IntentMandate

Outcome = Literal["allow", "deny", "step_up"]


@dataclass
class Decision:
    outcome: Outcome
    reasons: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"outcome": self.outcome, "reasons": self.reasons, "rules": self.rules}


@dataclass
class Usage:
    """What the agent has already done under a mandate (every version of it), as the rules count it.

    Only purchases that hold or spent money count (waiting for approval, or paid); blocked,
    declined and expired ones don't.
    """
    committed: Decimal = Decimal("0.00")   # in the current budget period
    purchases_today: int = 0               # in the mandate's time zone
    spent_today: Decimal = Decimal("0.00")
    by_category: dict[str, Decimal] = field(default_factory=dict)  # in the current budget period
    paused: bool = False                   # the circuit breaker paused the agent


def day_window(intent: IntentMandate, now: datetime) -> tuple[datetime, datetime]:
    """The calendar day `now` falls in, in the mandate's time zone: (start, end), both aware."""
    local = now.astimezone(ZoneInfo(intent.constraints.timezone))
    start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    # Wall-clock arithmetic (same zone): the next local midnight, so a day with a clock change
    # is 23 or 25 hours long.
    return start, start + timedelta(days=1)


def _add_months(dt: datetime, months: int) -> datetime:
    y, m = divmod(dt.month - 1 + months, 12)
    year, month = dt.year + y, m + 1
    return dt.replace(year=year, month=month, day=min(dt.day, calendar.monthrange(year, month)[1]))


def budget_window(intent: IntentMandate, now: datetime) -> tuple[datetime | None, datetime | None]:
    """The budget period `now` falls in: (start, end). (None, None) for a one-off budget.

    Periods are counted from the mandate's valid_from: weekly ones every 7 days, monthly ones
    on the same day of each month (the 31st falls back to the month's last day).
    """
    period = intent.constraints.budget_period
    start = intent.valid_from
    if period == "once" or now < start:
        return None, None
    if period == "week":
        n = (now - start) // timedelta(days=7)
        begin = start + timedelta(days=7 * n)
        return begin, begin + timedelta(days=7)
    k = (now.year - start.year) * 12 + now.month - start.month
    if _add_months(start, k) > now:
        k -= 1
    return _add_months(start, k), _add_months(start, k + 1)


def evaluate(
    intent: IntentMandate,
    cart: CartMandate,
    committed: Decimal,
    now: datetime,
    usage: Usage | None = None,
) -> Decision:
    """committed = amount already captured or reserved under this mandate (in the current
    budget period, for a weekly or monthly budget). usage = the rest of what the daily limits,
    category caps and circuit breaker count; without it they see no earlier purchases."""
    c = intent.constraints
    u = usage or Usage(committed=committed)
    denies: list[tuple[str, str]] = []

    def deny(rule: str, reason: str) -> None:
        denies.append((rule, reason))

    if cart.intent_id != intent.id:
        deny("cart.intent_mismatch", "Cart was built for a different mandate.")
    if cart.currency != c.currency:
        deny("cart.currency", f"Cart currency {cart.currency} does not match mandate currency {c.currency}.")
    if now < intent.valid_from:
        deny("mandate.not_yet_valid", "Mandate is not valid yet.")
    if now > intent.valid_until:
        deny("mandate.expired", "Mandate has expired.")
    if u.paused:
        deny("mandate.paused", "The agent is paused after repeated blocked attempts; the user must resume it.")
    if now > cart.expires_at:
        deny("cart.expired", "Merchant cart offer has expired.")
    if not cart.items:
        deny("cart.empty", "Cart is empty.")

    computed_total = sum((item.line_total for item in cart.items), Decimal("0.00"))
    if computed_total != cart.total:
        deny("cart.total_mismatch", "Cart total does not equal the sum of its items.")
    if cart.total <= 0:
        deny("cart.non_positive", "Cart total must be positive.")

    for item in cart.items:
        if item.category in c.blocked_categories:
            deny("item.blocked_category", f"'{item.name}' is in blocked category '{item.category}'.")
        if c.allowed_categories and item.category not in c.allowed_categories:
            deny("item.category_not_allowed", f"'{item.name}' category '{item.category}' is not in the mandate.")
        if c.allowed_merchants and item.merchant_id not in c.allowed_merchants:
            deny("item.merchant_not_allowed", f"Merchant '{item.merchant_id}' is not allowed by the mandate.")
        if item.quantity > c.max_quantity_per_item:
            deny("item.quantity", f"Quantity {item.quantity} of '{item.name}' exceeds the limit of {c.max_quantity_per_item}.")

    if cart.total > c.per_txn_max:
        deny("budget.per_txn", f"Purchase of {cart.total} exceeds the per-purchase cap of {c.per_txn_max}.")
    remaining = c.total_max - committed
    if cart.total > remaining:
        per = {"week": " for this week", "month": " for this month"}.get(c.budget_period, "")
        deny("budget.total", f"Purchase of {cart.total} exceeds the remaining budget of {max(remaining, Decimal('0.00'))}{per}.")

    if c.max_purchases_per_day is not None and u.purchases_today + 1 > c.max_purchases_per_day:
        deny("velocity.daily_count",
             f"This would be purchase {u.purchases_today + 1} today; the mandate allows {c.max_purchases_per_day} a day.")
    if c.max_spend_per_day is not None and u.spent_today + cart.total > c.max_spend_per_day:
        left = max(c.max_spend_per_day - u.spent_today, Decimal("0.00"))
        deny("velocity.daily_spend", f"Purchase of {cart.total} exceeds the {left} left of today's limit of {c.max_spend_per_day}.")
    in_cart: dict[str, Decimal] = {}
    for item in cart.items:
        in_cart[item.category] = in_cart.get(item.category, Decimal("0.00")) + item.line_total
    for category, amount in in_cart.items():
        cap = c.category_caps.get(category)
        if cap is not None and u.by_category.get(category, Decimal("0.00")) + amount > cap:
            left = max(cap - u.by_category.get(category, Decimal("0.00")), Decimal("0.00"))
            deny("budget.category_cap", f"Purchase of {amount} in '{category}' exceeds the {left} left of its cap of {cap}.")

    if denies:
        return Decision("deny", [r for _, r in denies], [rule for rule, _ in denies])
    if cart.total > c.step_up_above:
        return Decision(
            "step_up",
            [f"Purchase of {cart.total} is above the step-up threshold of {c.step_up_above}; the user must approve the payment."],
            ["budget.step_up"],
        )
    return Decision("allow", ["Within every mandate constraint."], ["all_passed"])
