"""UPI and cards through Razorpay: orders with manual capture (UPI_MODE / CARD_MODE=test, with Razorpay test keys).

The buyer pays on Razorpay's checkout, which our page /{upi|card}/pay/{order_id} opens: a
UPI request they approve in their UPI app, or a card they confirm with their bank's OTP.
Razorpay then holds the payment as `authorized`: the buyer has approved it, but the merchant
has nothing until it is captured. The gateway re-checks the mandate and captures (capture()).
An authorization the gateway never captures is refunded to the buyer by Razorpay when the
order's hold period ends (manual_expiry_period, set just past the approval window). So, as
with PayPal, money reaches the merchant only when the gateway captures.

Each method is its own rail ("upi", "card"), because the mandate signs the rail: the checkout
offers only that method, and capture() takes only a payment made with it. A mandate that
says UPI is never paid by card, even if someone gets a card payment onto its order.

A Razorpay order maps onto the shared lifecycle (app/rails/base.py):
  no authorized or captured payment   -> PAYER_ACTION_REQUIRED
  an authorized payment               -> APPROVED
  a captured payment                  -> COMPLETED (capture_id = the payment id)

Live keys (rzp_live_...) are refused until the payment side is ready for real money.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from decimal import Decimal
from typing import Any

import httpx

from ..config import settings
from .base import OrderResult, PaymentError
from .paypal import _BAD_JSON, _NOT_SENT

log = logging.getLogger(__name__)

# Razorpay answers 400 "The id provided does not exist" for an unknown order or payment
_NOT_FOUND = "does not exist"


class RazorpayError(PaymentError):
    """A Razorpay call failed (see PaymentError for what `ambiguous` means)."""


def paise(amount: Decimal | str) -> int:
    """Razorpay counts rupees in paise. Catalogue prices have two decimals, so this is exact."""
    value = Decimal(amount) * 100
    if value != value.to_integral_value():
        raise RazorpayError(f"{amount} is not a whole number of paise")
    return int(value)


def _sign(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


class RazorpayRail:
    """One payment method on Razorpay's checkout; RazorpayUPI and RazorpayCard name which."""

    name = "razorpay"
    label = "Razorpay"
    method = ""  # Razorpay's name for the method: the checkout shows it and capture() insists on it
    checkout_label = ""  # the checkout's button: "Pay with UPI"
    mode = "test"
    currencies: tuple[str, ...] = ("INR",)

    def __init__(self, key_id: str, key_secret: str, *, base_url: str = "https://api.razorpay.com",
                 webhook_secret: str = "", hold_minutes: int = 200, site_url: str | None = None,
                 transport: httpx.BaseTransport | None = None):
        if not key_id or not key_secret:
            raise RazorpayError(f"RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are required for {self.name.upper()}_MODE=test")
        if not key_id.startswith("rzp_test_"):
            raise RazorpayError("Only Razorpay test keys (rzp_test_...) are accepted: real money isn't supported yet")
        self.key_id = key_id  # public: the checkout page needs it
        self._secret = key_secret
        self.webhook_secret = webhook_secret  # from the Razorpay dashboard's webhook settings; empty = webhooks off
        # How long Razorpay holds an approved payment we haven't captured before refunding it (minutes, at least 12)
        self.hold_minutes = max(12, int(hold_minutes))
        self.site_url = site_url  # the store's address, which the checkout page and return link use
        self._http = httpx.Client(base_url=base_url, auth=(key_id, key_secret), timeout=30, transport=transport)
        self.retry_delay = 0.5  # seconds before the single retry of an ambiguous call

    # ---- HTTP ------------------------------------------------------------------
    def _request(self, method: str, path: str, json_body: dict | None = None, *, retry: bool = True) -> dict:
        """Call Razorpay. With retry, a call that got no reliable answer is sent once more:
        only for calls that are safe to repeat (reads, and creating an order, which moves no
        money: a duplicate order is never paid). Once any attempt was ambiguous, a final
        failure stays ambiguous."""
        last: RazorpayError | None = None
        for attempt in range(2 if retry else 1):
            if attempt:
                time.sleep(self.retry_delay)
            try:
                r = self._http.request(method, path, json=json_body)
            except _NOT_SENT as exc:
                if last is not None:
                    raise last from exc
                raise RazorpayError(f"Could not reach Razorpay for {method} {path}: {exc}") from exc
            except httpx.HTTPError as exc:  # sent, but no reliable answer (e.g. read timeout)
                last = RazorpayError(f"No reliable answer from Razorpay for {method} {path}: {exc}", ambiguous=True)
                continue
            if r.status_code >= 500:
                last = RazorpayError(f"Razorpay {method} {path} failed", r.status_code, _details(r), ambiguous=True)
                continue
            if r.status_code >= 400:
                raise RazorpayError(f"Razorpay {method} {path} failed: {_description(r)}", r.status_code, _details(r),
                                    ambiguous=last is not None)
            try:
                data = r.json()
            except _BAD_JSON:
                last = RazorpayError(f"Razorpay {method} {path} returned an unreadable response", r.status_code,
                                     r.text[:500], ambiguous=True)
                continue
            if not isinstance(data, dict):
                last = RazorpayError(f"Razorpay {method} {path} returned an unexpected response", r.status_code,
                                     str(data)[:500], ambiguous=True)
                continue
            return data
        assert last is not None
        raise last

    def _site(self) -> str:
        return self.site_url or settings.public_base_url

    def _result(self, order_id: str, status: str, payment: dict | None, raw: Any) -> OrderResult:
        return OrderResult(order_id=order_id, status=status, capture_id=payment["id"] if payment and status == "COMPLETED" else None,
                           approve_url=f"{self._site()}/{self.name}/pay/{order_id}" if status == "PAYER_ACTION_REQUIRED" else None,
                           raw=raw)

    def _payments(self, order_id: str) -> tuple[dict, dict | None, dict | None]:
        """The order, its captured payment and its capturable payment: authorized, for the full
        amount, and made with this rail's method. A payment made some other way is left alone,
        and Razorpay refunds it when the hold ends."""
        order = self._request("GET", f"/v1/orders/{order_id}")
        items = self._request("GET", f"/v1/orders/{order_id}/payments").get("items") or []
        captured = next((p for p in items if p.get("status") == "captured"), None)
        authorized = next((p for p in items if p.get("status") == "authorized" and p.get("method") == self.method
                           and p.get("amount") == order.get("amount") and p.get("currency") == order.get("currency")), None)
        return order, captured, authorized

    # ---- the PaymentRail calls ----------------------------------------------
    def create_order(self, cart, request_id, custom_id, *, vault_id=None, save_wallet=False) -> OrderResult:
        # vault_id / save_wallet: saved payments (UPI AutoPay, saved cards) come later, so every
        # purchase goes through the buyer's approval.
        if cart.currency not in self.currencies:
            raise RazorpayError(f"{self.label} can't charge in {cart.currency}")
        body = {
            "amount": paise(cart.total),
            "currency": cart.currency,
            "receipt": request_id[:40],
            "notes": {"payment_mandate": custom_id[:256], "item": cart.items[0].name[:256], "method": self.method},
            "payment": {"capture": "manual",
                        "capture_options": {"manual_expiry_period": self.hold_minutes, "refund_speed": "normal"}},
        }
        data = self._request("POST", "/v1/orders", body)
        order_id = data.get("id")
        if not isinstance(order_id, str) or not order_id:
            raise RazorpayError("Razorpay returned an order without an id", None, str(data)[:500], ambiguous=True)
        return self._result(order_id, "PAYER_ACTION_REQUIRED", None, data)

    def capture(self, order_id, request_id) -> OrderResult:
        """Capture the buyer's approved payment. Safe to repeat: an order already captured
        reports COMPLETED with the same payment id, and nothing is captured twice."""
        order, captured, authorized = self._payments(order_id)
        if captured:
            return self._result(order_id, "COMPLETED", captured, order)
        if authorized is None:
            raise RazorpayError(f"The {self.label} payment hasn't been approved yet", 409)
        try:
            self._request("POST", f"/v1/payments/{authorized['id']}/capture",
                          {"amount": authorized["amount"], "currency": authorized["currency"]}, retry=False)
        except RazorpayError as exc:
            # Whatever went wrong (no answer, or "already captured" by an earlier attempt),
            # Razorpay's own record of the payment decides.
            try:
                after = self._request("GET", f"/v1/payments/{authorized['id']}")
            except RazorpayError as check:
                raise RazorpayError(f"Couldn't confirm the {self.label} capture: {exc}", exc.status, exc.details,
                                    ambiguous=True) from check
            if after.get("status") == "captured":
                return self._result(order_id, "COMPLETED", after, order)
            raise
        return self._result(order_id, "COMPLETED", authorized, order)

    def lookup(self, order_id) -> OrderResult | None:
        try:
            order, captured, authorized = self._payments(order_id)
        except RazorpayError as exc:
            if exc.status == 400 and not exc.ambiguous and _NOT_FOUND in str(exc):
                return None
            raise
        if captured:
            return self._result(order_id, "COMPLETED", captured, order)
        return self._result(order_id, "APPROVED" if authorized else "PAYER_ACTION_REQUIRED", None, order)

    def verify_payment(self, order_id: str, payment_id: str, signature: str) -> bool:
        """The signature Razorpay's checkout returns: HMAC-SHA256 of "order_id|payment_id" with the key secret."""
        if not (order_id and payment_id and signature):
            return False
        return hmac.compare_digest(_sign(self._secret, f"{order_id}|{payment_id}".encode()), signature)

    def verify_webhook(self, headers, body) -> bool:
        """X-Razorpay-Signature is HMAC-SHA256 of the raw body with the webhook secret."""
        if not self.webhook_secret:
            log.warning("Rejected a Razorpay webhook: RAZORPAY_WEBHOOK_SECRET is not set")
            return False
        signature = {k.lower(): v for k, v in headers.items()}.get("x-razorpay-signature", "")
        if not signature or not hmac.compare_digest(_sign(self.webhook_secret, body), signature):
            return False
        try:
            return isinstance(json.loads(body), dict)
        except (UnicodeDecodeError, *_BAD_JSON):
            return False


class RazorpayUPI(RazorpayRail):
    """UPI: the buyer approves a request in their UPI app (QR code, intent or UPI id)."""

    name = "upi"
    label = "UPI"
    method = "upi"
    checkout_label = "Pay with UPI"


class RazorpayCard(RazorpayRail):
    """Cards: the buyer enters a card and confirms it with their bank (3-D Secure OTP)."""

    name = "card"
    label = "Card"
    method = "card"
    checkout_label = "Pay by card"


def _details(r: httpx.Response) -> Any:
    try:
        return r.json()
    except _BAD_JSON:
        return r.text[:500]


def _description(r: httpx.Response) -> str:
    details = _details(r)
    if isinstance(details, dict):
        error = details.get("error")
        if isinstance(error, dict) and error.get("description"):
            return str(error["description"])
    return f"HTTP {r.status_code}"
