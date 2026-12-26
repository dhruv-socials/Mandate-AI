"""What every payment rail provides, so the gateway never depends on one provider.

A rail turns a merchant-signed cart into a payment at a provider (PayPal, UPI, later Stripe).
Mandate never holds the money: the provider moves it, and the gateway only decides whether it
may. Every rail speaks the same order lifecycle, whatever its own words for it are:

  PAYER_ACTION_REQUIRED  created; the buyer must approve it at the provider (approve_url)
  APPROVED               the buyer approved; nothing is charged until capture()
  COMPLETED              captured: money moved (capture_id says which payment)
  CREATED, SAVED, VOIDED other states in which no money has moved

The gateway reads only these, so its budget, approval and cleanup logic is the same on every rail.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

# Order states in which the order exists but no money has moved.
NOT_CAPTURED = ("CREATED", "SAVED", "APPROVED", "PAYER_ACTION_REQUIRED", "VOIDED")


class PaymentError(Exception):
    """A call to a payment provider failed.

    ambiguous=True means the provider may have acted anyway (the request was sent but no
    reliable answer came back), so the caller must not assume nothing happened.
    ambiguous=False means the provider certainly did not act (never reached, or refused).
    """

    def __init__(self, message: str, status: int | None = None, details: Any = None, *, ambiguous: bool = False):
        super().__init__(message)
        self.status = status
        self.details = details
        self.ambiguous = ambiguous


@dataclass
class OrderResult:
    order_id: str
    status: str  # one of the lifecycle states above
    approve_url: str | None = None
    capture_id: str | None = None
    vault_id: str | None = None
    raw: dict | None = None


class PaymentRail(Protocol):
    name: str  # stable id stored with each order and signed into mandates: "paypal", "upi"
    label: str  # what people read: "PayPal", "UPI"
    mode: str  # "mock", "sandbox", "test" or "live"
    currencies: tuple[str, ...]  # the currencies this rail can charge in

    def create_order(self, cart: Any, request_id: str, custom_id: str, *, vault_id: str | None = None,
                     save_wallet: bool = False) -> OrderResult:
        """Create a payment for the cart. request_id is the idempotency key: the same id
        always returns the same order, never a second one."""
        ...

    def capture(self, order_id: str, request_id: str) -> OrderResult:
        """Take the money for an approved order. Idempotent."""
        ...

    def lookup(self, order_id: str) -> OrderResult | None:
        """Read an order's current state without changing it. None: the provider has no such order."""
        ...

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        """True only if the provider confirms it sent this webhook. Raises PaymentError if it can't tell now."""
        ...
