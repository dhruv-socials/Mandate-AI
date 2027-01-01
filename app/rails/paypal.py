"""The PayPal rail: Orders v2 client (sandbox) plus an offline mock with the same interface.

Real mode uses:
  POST /v1/oauth2/token                       client-credentials access token
  POST /v2/checkout/orders                    create order (PayPal-Request-Id = Payment Mandate id)
  POST /v2/checkout/orders/{id}/capture       capture after buyer approval
  GET  /v2/checkout/orders/{id}               read status / saved-wallet vault id
  POST /v1/notifications/verify-webhook-signature   check a webhook really came from PayPal

The buyer approves on PayPal's own checkout. In sandbox mode an order's approve link points
at our page /paypal/pay/{order_id} first: it shows the order and which sandbox buyer to log
in with, then sends the buyer on to PayPal (payer_action_url()).

Saved wallet ("vault"): the first approved order can save the buyer's PayPal wallet
(store_in_vault=ON_SUCCESS). Later in-mandate purchases then pay with vault_id and need
no redirect. Purchases above the step-up threshold never use the vault, so the human
must approve them on PayPal. Saving wallets must be enabled for your sandbox app.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import urlparse

import httpx

from ..config import settings
from ..models import CartMandate, utcnow
from .base import OrderResult, PaymentError
from .mock import MockRail, Storage, mock_storage


class PayPalError(PaymentError):
    """A PayPal call failed (see PaymentError for what `ambiguous` means)."""


# Errors raised before the request left this machine: PayPal cannot have acted.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError,
             httpx.UnsupportedProtocol, httpx.InvalidURL)
# What r.json() can raise on a malformed body (RecursionError: absurdly nested JSON).
_BAD_JSON = (ValueError, RecursionError)


log = logging.getLogger(__name__)

# PayPal retries a delivery for up to 3 days. Older transmissions are refused, so a
# captured genuine delivery can't be replayed once its event id has been forgotten
# (the gateway remembers ids for longer than this: WEBHOOK_RETENTION).
WEBHOOK_MAX_AGE = timedelta(days=4)

# Headers PayPal signs every webhook delivery with.
WEBHOOK_HEADERS = ("paypal-auth-algo", "paypal-cert-url", "paypal-transmission-id",
                   "paypal-transmission-sig", "paypal-transmission-time")


def _money(v: Decimal, currency: str) -> dict:
    return {"currency_code": currency, "value": f"{v:.2f}"}


def build_order_body(cart: CartMandate, custom_id: str, *, vault_id: str | None, save_wallet: bool,
                     site_url: str | None = None) -> dict:
    site = site_url or settings.public_base_url
    items = [
        {
            "name": item.name[:127],
            "sku": item.product_id[:127],
            "quantity": str(item.quantity),
            "unit_amount": _money(item.unit_price, cart.currency),
            "category": "PHYSICAL_GOODS",
        }
        for item in cart.items
    ]
    if vault_id:
        paypal_source: dict[str, Any] = {"vault_id": vault_id}
    else:
        paypal_source = {
            "experience_context": {
                "brand_name": settings.brand_name[:127],
                "user_action": "PAY_NOW",
                "shipping_preference": "NO_SHIPPING",
                "return_url": f"{site}/paypal/return",
                "cancel_url": f"{site}/paypal/cancel",
            }
        }
        if save_wallet:
            paypal_source["attributes"] = {
                "vault": {"store_in_vault": "ON_SUCCESS", "usage_type": "MERCHANT", "customer_type": "CONSUMER"}
            }
    return {
        "intent": "CAPTURE",
        "payment_source": {"paypal": paypal_source},
        "purchase_units": [
            {
                "reference_id": cart.id[:256],
                "custom_id": custom_id[:127],
                "description": f"Agent purchase under mandate {cart.intent_id}"[:127],
                "amount": {**_money(cart.total, cart.currency), "breakdown": {"item_total": _money(cart.total, cart.currency)}},
                "items": items,
            }
        ],
    }


def _parse_order(data: dict) -> OrderResult:
    approve = next((link["href"] for link in data.get("links", []) if link.get("rel") in ("payer-action", "approve")), None)
    capture_id = None
    for pu in data.get("purchase_units", []):
        for cap in (pu.get("payments") or {}).get("captures", []) or []:
            capture_id = cap.get("id")
    vault_id = (((data.get("payment_source") or {}).get("paypal") or {}).get("attributes") or {}).get("vault", {}).get("id")
    if not isinstance(data.get("id"), str) or not data["id"]:
        raise ValueError("order has no id")
    return OrderResult(order_id=data["id"], status=data.get("status", "UNKNOWN"), approve_url=approve, capture_id=capture_id, vault_id=vault_id, raw=data)


# PayPal charges in many currencies; these are the ones this app offers it for. India's
# domestic payments go over UPI instead (PayPal India accepts only international payments).
PAYPAL_CURRENCIES: tuple[str, ...] = ("USD", "EUR", "GBP", "AUD", "CAD")


class SandboxPayPal:
    name = "paypal"
    label = "PayPal"
    mode = "sandbox"
    currencies: tuple[str, ...] = PAYPAL_CURRENCIES

    def __init__(self, client_id: str, client_secret: str, base_url: str, *, webhook_id: str = "",
                 transport: httpx.BaseTransport | None = None, site_url: str | None = None):
        if not client_id or not client_secret:
            raise PayPalError("PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET are required in sandbox mode")
        self._auth = (client_id, client_secret)
        self._http = httpx.Client(base_url=base_url, timeout=30, transport=transport)  # transport: tests only
        self._token: str | None = None
        self._token_exp = 0.0
        self._lock = threading.Lock()
        self.retry_delay = 0.5  # seconds before the single retry of an ambiguous call
        self.webhook_id = webhook_id  # from the PayPal developer dashboard; empty = webhooks off
        self.site_url = site_url  # the store's address PayPal sends the buyer back to; None = PUBLIC_BASE_URL
        self._api_host = urlparse(base_url).hostname or ""
        # where PayPal's checkout lives for these credentials, if PayPal's answer has no link
        self.checkout_host = "www.sandbox.paypal.com" if "sandbox" in self._api_host else "www.paypal.com"

    def _access_token(self) -> str:
        """Fetch or reuse an OAuth token. Failures here never reach the orders API, so are never ambiguous."""
        with self._lock:
            if self._token and time.time() < self._token_exp - 60:
                return self._token
            try:
                r = self._http.post("/v1/oauth2/token", data={"grant_type": "client_credentials"}, auth=self._auth)
            except httpx.HTTPError as exc:
                raise PayPalError(f"Could not get a PayPal access token: {exc}") from exc
            if r.status_code != 200:
                raise PayPalError("PayPal auth failed", r.status_code, r.text)
            try:
                body = r.json()
                self._token = body["access_token"]
                self._token_exp = time.time() + int(body.get("expires_in", 300))
            except Exception as exc:  # bad JSON, missing field, absurd expires_in, ...
                raise PayPalError("PayPal returned an unreadable token response", r.status_code, r.text[:500]) from exc
            return self._token

    def _request(self, method: str, path: str, request_id: str, json: dict | None = None) -> dict:
        """Call PayPal, retrying once if the outcome is unknown.

        The retry reuses the same PayPal-Request-Id, so PayPal returns the original result
        instead of acting twice. Once any attempt was ambiguous, a final failure stays
        ambiguous: the first attempt may still have gone through.
        """
        last: PayPalError | None = None
        for attempt in range(2):
            if attempt:
                time.sleep(self.retry_delay)
            try:
                headers = {
                    "Authorization": f"Bearer {self._access_token()}",
                    "Content-Type": "application/json",
                    "PayPal-Request-Id": request_id[:108],
                    "Prefer": "return=representation",
                }
                r = self._http.request(method, path, headers=headers, json=json if json is not None or method != "POST" else {})
            except PayPalError as exc:  # token failure
                exc.ambiguous = last is not None
                raise
            except _NOT_SENT as exc:
                if last is not None:
                    raise last from exc
                raise PayPalError(f"Could not reach PayPal for {method} {path}: {exc}") from exc
            except httpx.HTTPError as exc:  # sent, but no reliable answer (e.g. read timeout)
                last = PayPalError(f"No reliable answer from PayPal for {method} {path}: {exc}", ambiguous=True)
                continue

            if r.status_code >= 500:
                last = PayPalError(f"PayPal {method} {path} failed", r.status_code, _details(r), ambiguous=True)
                continue
            if r.status_code == 401:
                with self._lock:
                    self._token = None  # revoked or expired early: fetch a fresh one next call
            if r.status_code >= 400:
                raise PayPalError(f"PayPal {method} {path} failed", r.status_code, _details(r), ambiguous=last is not None)
            try:
                return r.json()
            except _BAD_JSON:
                last = PayPalError(f"PayPal {method} {path} returned an unreadable response", r.status_code, r.text[:500], ambiguous=True)
        assert last is not None
        raise last

    def create_order(self, cart, request_id, custom_id, *, vault_id=None, save_wallet=False) -> OrderResult:
        body = build_order_body(cart, custom_id, vault_id=vault_id, save_wallet=save_wallet, site_url=self.site_url)
        result = _parse_or_raise(self._request("POST", "/v2/checkout/orders", request_id, body))
        if result.approve_url:  # our payment step first; it sends the buyer on to PayPal
            result.approve_url = f"{self.site_url or settings.public_base_url}/paypal/pay/{result.order_id}"
        return result

    def payer_action_url(self, order_id: str) -> tuple[str, str | None]:
        """The order's state now, and where the buyer approves it on PayPal (None unless it is
        still waiting for the buyer). The link comes from PayPal's own answer and must point at
        PayPal, so our payment step can never send anyone elsewhere."""
        order = self.lookup(order_id)
        if order is None:
            raise PayPalError("PayPal has no such order", 404)
        if order.status != "PAYER_ACTION_REQUIRED":
            return order.status, None
        link = order.approve_url
        if not link or not self._trusted(link):
            link = f"https://{self.checkout_host}/checkoutnow?token={order_id}"
        return order.status, link

    def _trusted(self, url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        return parsed.scheme == "https" and (host == "paypal.com" or host.endswith(".paypal.com") or host == self._api_host)

    def capture(self, order_id, request_id) -> OrderResult:
        return _parse_or_raise(self._request("POST", f"/v2/checkout/orders/{order_id}/capture", f"cap-{request_id}"))

    def lookup(self, order_id) -> OrderResult | None:
        try:
            data = self._request("GET", f"/v2/checkout/orders/{order_id}", f"get-{order_id}")
        except PayPalError as exc:
            if exc.status == 404 and not exc.ambiguous:
                return None
            raise
        return _parse_or_raise(data)

    def verify_webhook(self, headers, body) -> bool:
        if not self.webhook_id:
            log.warning("Rejected a PayPal webhook: PAYPAL_WEBHOOK_ID is not set")
            return False
        h = {k.lower(): v for k, v in headers.items()}
        if not all(h.get(k) for k in WEBHOOK_HEADERS):
            return False
        try:
            sent = datetime.fromisoformat(h["paypal-transmission-time"].replace("Z", "+00:00"))
            age = utcnow() - sent
        except (ValueError, TypeError):  # unparseable, or no timezone
            return False
        if not timedelta(hours=-1) < age < WEBHOOK_MAX_AGE:
            return False
        try:
            raw = body.decode("utf-8")
            if not isinstance(json.loads(raw), dict):
                return False
        except (UnicodeDecodeError, *_BAD_JSON):
            return False
        meta = {
            "auth_algo": h["paypal-auth-algo"], "cert_url": h["paypal-cert-url"],
            "transmission_id": h["paypal-transmission-id"], "transmission_sig": h["paypal-transmission-sig"],
            "transmission_time": h["paypal-transmission-time"], "webhook_id": self.webhook_id,
        }
        # The event must be passed exactly as received: re-serialising it can change bytes
        # (key order, spacing, number format) and PayPal then reports a failed signature.
        payload = json.dumps(meta)[:-1] + ', "webhook_event": ' + raw + "}"
        try:
            r = self._http.post("/v1/notifications/verify-webhook-signature", content=payload.encode("utf-8"),
                                headers={"Authorization": f"Bearer {self._access_token()}", "Content-Type": "application/json"})
        except httpx.HTTPError as exc:
            raise PayPalError(f"Could not reach PayPal to verify a webhook: {exc}") from exc
        if r.status_code == 401:
            with self._lock:
                self._token = None
        if r.status_code == 400:  # PayPal rejected the delivery's fields: not genuine
            return False
        if r.status_code != 200:
            raise PayPalError("PayPal webhook verification failed", r.status_code, _details(r))
        try:
            ok = r.json().get("verification_status") == "SUCCESS"
        except (*_BAD_JSON, AttributeError) as exc:
            raise PayPalError("PayPal returned an unreadable webhook verification", r.status_code, r.text[:500]) from exc
        if not ok:
            log.warning("PayPal did not verify a webhook signature (forged, or PAYPAL_WEBHOOK_ID is wrong)")
        return ok


def _details(r: httpx.Response) -> Any:
    try:
        return r.json()
    except _BAD_JSON:
        return r.text[:500]


def _parse_or_raise(data: Any) -> OrderResult:
    """A success response we can't understand is ambiguous: PayPal did act, we just can't tell how."""
    try:
        return _parse_order(data)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise PayPalError("PayPal returned an order we could not read", None, str(data)[:500], ambiguous=True) from exc


class MockPayPal(MockRail):
    """PayPal's checkout, simulated offline (see MockRail). Idempotent on request_id."""

    name = "paypal"
    label = "PayPal"
    currencies: tuple[str, ...] = PAYPAL_CURRENCIES
    id_prefix = "MOCK-"
    approve_path = "/mock-paypal/approve"
    error = PayPalError
    table = "mock_orders"


def make_paypal(storage: Storage = None, site_url: str | None = None) -> SandboxPayPal | MockPayPal:
    """Sandbox client, or the offline mock (kept in `storage`: the store's database, or its data
    folder). site_url is the store's address, which return and approve links point at."""
    if settings.paypal_mode == "sandbox":
        return SandboxPayPal(settings.paypal_client_id, settings.paypal_client_secret, settings.paypal_base_url,
                             webhook_id=settings.paypal_webhook_id, site_url=site_url)
    return MockPayPal(mock_storage(storage, "mock_paypal.db"), site_url=site_url)
