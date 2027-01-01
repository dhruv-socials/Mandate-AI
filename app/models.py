"""Mandate data model, following the AP2 idea of three linked mandates.

IntentMandate  - signed by the user: what the agent may buy, how much, until when.
CartMandate    - signed by the merchant: the exact items and prices offered.
PaymentMandate - derived by the gateway: hash-links intent and cart; its hash is the
                 payment provider's idempotency key, so a replayed cart can never be charged twice.
"""
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

DEFAULT_BLOCKED_CATEGORIES = ["gift_cards", "crypto", "money_transfer", "prepaid_cards"]


def utcnow() -> datetime:
    return datetime.now(UTC)


class Constraints(BaseModel):
    # A rule this gateway doesn't know must never be skipped: a mandate carrying one is refused
    # (fails closed), as AP2 requires for unknown constraints.
    model_config = ConfigDict(extra="forbid")

    currency: str = "USD"
    per_txn_max: Decimal = Field(gt=0, description="Largest single purchase the agent may make")
    total_max: Decimal = Field(gt=0, description="Total budget across all purchases")
    step_up_above: Decimal = Field(ge=0, description="Purchases above this need the human to approve at the payment provider")
    allowed_categories: list[str] = Field(default_factory=list, description="Empty means any category not blocked")
    blocked_categories: list[str] = Field(default_factory=lambda: list(DEFAULT_BLOCKED_CATEGORIES))
    allowed_merchants: list[str] = Field(default_factory=list, description="Empty means any merchant")
    max_quantity_per_item: int = Field(default=5, ge=1)
    # "once": total_max is the whole budget. "week" / "month": total_max is per period, counted
    # from valid_from, so the budget refills at the start of each period.
    budget_period: Literal["once", "week", "month"] = "once"
    # How purchases are paid: a rail id from app/rails ("upi", "paypal"). Signed with the rest, so
    # a fooled agent can't move the payment to a different provider. Mandates from before rails
    # existed don't carry it and were all paid with PayPal.
    payment_rail: str = Field(default="paypal", min_length=1, max_length=32)

    # Rules added in 2026-12. Each is optional; absent means no limit. Each maps onto an AP2 v0.2
    # constraint: the daily limits onto payment.agent_recurrence and payment.budget, the shop
    # list (allowed_merchants above) onto payment.allowed_payees.
    # Purchases that hold or spent money (waiting or paid) per calendar day in `timezone`.
    max_purchases_per_day: int | None = Field(default=None, ge=1, le=1000)
    # Money held or spent per calendar day in `timezone`.
    max_spend_per_day: Decimal | None = Field(default=None, gt=0)
    # Most that may go to one category, refilling with the budget (never for a one-off budget).
    category_caps: dict[str, Decimal] = Field(default_factory=dict)
    # Circuit breaker: after this many blocked attempts by the agent within 24 hours, the agent
    # is paused until the user resumes it.
    pause_after_blocks: int | None = Field(default=None, ge=1, le=100)
    # The user's time zone (IANA name): where a day starts and ends for the daily limits.
    timezone: str = Field(default="UTC", max_length=64)

    @field_validator("per_txn_max", "total_max", "step_up_above")
    @classmethod
    def _two_places(cls, v: Decimal) -> Decimal:
        return v.quantize(Decimal("0.01"))

    @field_validator("max_spend_per_day")
    @classmethod
    def _two_places_optional(cls, v: Decimal | None) -> Decimal | None:
        return None if v is None else v.quantize(Decimal("0.01"))

    @field_validator("category_caps")
    @classmethod
    def _caps(cls, v: dict[str, Decimal]) -> dict[str, Decimal]:
        if any(cap <= 0 for cap in v.values()):
            raise ValueError("Every category cap must be more than zero.")
        return {k: cap.quantize(Decimal("0.01")) for k, cap in v.items()}

    @field_validator("timezone")
    @classmethod
    def _zone(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"Unknown time zone {v!r}.") from exc
        return v


class IntentMandate(BaseModel):
    model_config = ConfigDict(extra="forbid")  # see Constraints

    type: Literal["IntentMandate"] = "IntentMandate"
    id: str
    issuer: str  # user DID
    agent: str  # agent DID this mandate is delegated to
    description: str
    constraints: Constraints
    valid_from: datetime
    valid_until: datetime
    # Set when this mandate is a new version of an earlier one (changed limits). Signed, so the
    # link is provable; spending under every earlier version counts against this one's budget.
    supersedes: str | None = None


class CartItem(BaseModel):
    product_id: str
    name: str
    category: str
    merchant_id: str
    unit_price: Decimal
    quantity: int = Field(ge=1)

    @property
    def line_total(self) -> Decimal:
        return (self.unit_price * self.quantity).quantize(Decimal("0.01"))


class CartMandate(BaseModel):
    type: Literal["CartMandate"] = "CartMandate"
    id: str
    intent_id: str
    merchant: str  # merchant DID
    items: list[CartItem]
    currency: str
    total: Decimal
    created_at: datetime
    expires_at: datetime


class PaymentMandate(BaseModel):
    type: Literal["PaymentMandate"] = "PaymentMandate"
    id: str  # sha256(intent_hash + cart_hash): also the provider idempotency key (e.g. PayPal-Request-Id)
    intent_id: str
    intent_hash: str
    cart_id: str
    cart_hash: str
    agent: str
    amount: Decimal
    currency: str
    created_at: datetime


class PurchaseRequest(BaseModel):
    """What the agent signs when it asks to buy something."""

    mandate_id: str
    product_id: str
    quantity: int = Field(ge=1)
    nonce: str
    issued_at: datetime
    # Optional merchant-signed cart the agent received earlier. If absent, the gateway
    # asks the merchant for a fresh signed cart.
    cart_jws: str | None = None
