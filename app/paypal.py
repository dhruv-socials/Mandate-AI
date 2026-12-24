"""PayPal Orders v2 client (sandbox) plus an offline mock with the same interface.

Real mode uses:
  POST /v1/oauth2/token                       client-credentials access token
  POST /v2/checkout/orders                    create order (PayPal-Request-Id = Payment Mandate id)
  POST /v2/checkout/orders/{id}/capture       capture after buyer approval
  GET  /v2/checkout/orders/{id}               read status / saved-wallet vault id
  POST /v1/notifications/verify-webhook-signature   check a webhook really came from PayPal

Saved wallet ("vault"): the first approved order can save the buyer's PayPal wallet
(store_in_vault=ON_SUCCESS). Later in-mandate purchases then pay with vault_id and need
no redirect. Purchases above the step-up threshold never use the vault, so the human
must approve them on PayPal. Saving wallets must be enabled for your sandbox app.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import httpx

from .config import settings
from .models import CartMandate, utcnow


class PayPalError(Exception):
    """A PayPal call failed.

    ambiguous=True means PayPal may have acted anyway (the request was sent but no
    reliable answer came back), so the caller must not assume nothing happened.
    ambiguous=False means PayPal certainly did not act (never reached, or refused).
    """

    def __init__(self, message: str, status: int | None = None, details: Any = None, *, ambiguous: bool = False):
        super().__init__(message)
        self.status = status
        self.details = details
        self.ambiguous = ambiguous


# Errors raised before the request left this machine: PayPal cannot have acted.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError,
             httpx.UnsupportedProtocol, httpx.InvalidURL)
# What r.json() can raise on a malformed body (RecursionError: absurdly nested JSON).
_BAD_JSON = (ValueError, RecursionError)


@dataclass
class OrderResult:
    order_id: str
    status: str  # PAYER_ACTION_REQUIRED | CREATED | APPROVED | COMPLETED | ...
    approve_url: str | None = None
    capture_id: str | None = None
    vault_id: str | None = None
    raw: dict | None = None


class PayPalClient(Protocol):
    mode: str

    def create_order(self, cart: CartMandate, request_id: str, custom_id: str, *, vault_id: str | None = None, save_wallet: bool = False) -> OrderResult: ...

    def capture(self, order_id: str, request_id: str) -> OrderResult: ...

    def lookup(self, order_id: str) -> OrderResult | None:
        """Read an order's current state without changing it. None: PayPal has no such order."""
        ...

    def verify_webhook(self, headers: Mapping[str, str], body: bytes) -> bool:
        """True only if PayPal confirms it sent this webhook. Raises PayPalError if it can't tell now."""
        ...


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


def build_order_body(cart: CartMandate, custom_id: str, *, vault_id: str | None, save_wallet: bool) -> dict:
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
                "return_url": f"{settings.public_base_url}/paypal/return",
                "cancel_url": f"{settings.public_base_url}/paypal/cancel",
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


class SandboxPayPal:
    mode = "sandbox"

    def __init__(self, client_id: str, client_secret: str, base_url: str, *, webhook_id: str = "",
                 transport: httpx.BaseTransport | None = None):
        if not client_id or not client_secret:
            raise PayPalError("PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET are required in sandbox mode")
        self._auth = (client_id, client_secret)
        self._http = httpx.Client(base_url=base_url, timeout=30, transport=transport)  # transport: tests only
        self._token: str | None = None
        self._token_exp = 0.0
        self._lock = threading.Lock()
        self.retry_delay = 0.5  # seconds before the single retry of an ambiguous call
        self.webhook_id = webhook_id  # from the PayPal developer dashboard; empty = webhooks off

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
        body = build_order_body(cart, custom_id, vault_id=vault_id, save_wallet=save_wallet)
        return _parse_or_raise(self._request("POST", "/v2/checkout/orders", request_id, body))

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


class MockPayPal:
    """Offline stand-in with the same behaviour shape. Idempotent on request_id.

    With db_path, orders live in a small SQLite file (the mock's own "PayPal side",
    separate from the gateway's ledger) and every call reads it fresh. Orders waiting
    for approval therefore survive a server restart, and are visible to every process
    sharing DATA_DIR (e.g. the web server and the MCP server). Without db_path, orders
    live in memory only, which is what tests and the isolated attack gateway use.

    Storage failures are raised as PayPalError, so the gateway's existing error path
    marks the order failed and releases its budget instead of leaving it reserved.
    """

    mode = "mock"

    def __init__(self, db_path: str | Path | None = None) -> None:
        self._orders: dict[str, dict] = {}
        self._by_request: dict[str, str] = {}
        self._lock = threading.Lock()
        self._db: sqlite3.Connection | None = None
        if db_path is not None:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(str(db_path), check_same_thread=False, isolation_level=None, timeout=10)
            self._db.execute(
                "CREATE TABLE IF NOT EXISTS mock_orders (id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, data TEXT NOT NULL)"
            )

    # ---- storage (caller holds self._lock) ---------------------------------
    def _sql(self, sql: str, args: tuple):
        try:
            return self._db.execute(sql, args)  # type: ignore[union-attr]
        except sqlite3.IntegrityError:
            raise
        except sqlite3.Error as exc:
            raise PayPalError(f"Mock PayPal storage error: {exc}", 503) from exc

    def _get(self, order_id: str) -> dict | None:
        if self._db is None:
            o = self._orders.get(order_id)
            return dict(o) if o else None
        row = self._sql("SELECT data FROM mock_orders WHERE id = ?", (order_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _get_by_request(self, request_id: str) -> dict | None:
        if self._db is None:
            order_id = self._by_request.get(request_id)
            return self._get(order_id) if order_id else None
        row = self._sql("SELECT data FROM mock_orders WHERE request_id = ?", (request_id,)).fetchone()
        return json.loads(row[0]) if row else None

    def _insert(self, o: dict) -> dict:
        """Store a new order; if another process stored one for this request first, return that one."""
        if self._db is None:
            self._orders[o["id"]] = o
            self._by_request[o["request_id"]] = o["id"]
            return o
        try:
            self._sql("INSERT INTO mock_orders (id, request_id, data) VALUES (?,?,?)", (o["id"], o["request_id"], json.dumps(o)))
        except sqlite3.IntegrityError:
            existing = self._get_by_request(o["request_id"])
            if existing is None:
                raise PayPalError("Mock PayPal storage conflict", 409) from None
            return existing
        return o

    def _update(self, old: dict, new: dict) -> bool:
        """Compare-and-swap: only succeeds if the stored order is still `old`."""
        if self._db is None:
            self._orders[new["id"]] = new
            return True
        cur = self._sql("UPDATE mock_orders SET data = ? WHERE id = ? AND data = ?", (json.dumps(new), new["id"], json.dumps(old)))
        return cur.rowcount == 1

    @staticmethod
    def _result(o: dict) -> OrderResult:
        return OrderResult(o["id"], o["status"], o.get("approve_url"), o.get("capture_id"), o.get("vault_id"), dict(o))

    # ---- PayPal-shaped API --------------------------------------------------
    def get_order(self, order_id: str) -> dict | None:
        with self._lock:
            return self._get(order_id)

    def lookup(self, order_id: str) -> OrderResult | None:
        o = self.get_order(order_id)
        return self._result(o) if o else None

    def verify_webhook(self, headers, body) -> bool:
        return False  # the offline mock never sends webhooks, so nothing is genuine

    def create_order(self, cart, request_id, custom_id, *, vault_id=None, save_wallet=False) -> OrderResult:
        with self._lock:
            existing = self._get_by_request(request_id)
            if existing:
                return self._result(existing)
            order_id = "MOCK-" + uuid.uuid4().hex[:12].upper()
            o = {"id": order_id, "request_id": request_id, "amount": str(cart.total), "currency": cart.currency,
                 "custom_id": custom_id, "save_wallet": save_wallet}
            if vault_id:
                o.update(status="COMPLETED", capture_id="CAP-" + uuid.uuid4().hex[:10].upper(), vault_id=vault_id)
            else:
                o.update(status="PAYER_ACTION_REQUIRED", approve_url=f"{settings.public_base_url}/mock-paypal/approve/{order_id}")
            return self._result(self._insert(o))

    def approve(self, order_id: str) -> None:
        with self._lock:
            o = self._get(order_id)
            if o is None:
                raise PayPalError("order not found", 404)
            if o["status"] == "PAYER_ACTION_REQUIRED":
                self._update(o, {**o, "status": "APPROVED"})  # a lost race means someone else already moved it on

    def capture(self, order_id, request_id) -> OrderResult:
        with self._lock:
            o = self._get(order_id)
            if o is None:
                raise PayPalError("order not found", 404)
            if o["status"] == "COMPLETED":  # idempotent
                return self._result(o)
            if o["status"] != "APPROVED":
                raise PayPalError("ORDER_NOT_APPROVED", 422)
            new = {**o, "status": "COMPLETED", "capture_id": "CAP-" + uuid.uuid4().hex[:10].upper()}
            if new.get("save_wallet"):
                new["vault_id"] = "VAULT-" + uuid.uuid4().hex[:8].upper()
            if self._update(o, new):
                return self._result(new)
            # Another process captured it between our read and write: return its capture, never a second one.
            current = self._get(order_id)
            if current and current["status"] == "COMPLETED":
                return self._result(current)
            raise PayPalError("Mock PayPal order changed during capture", 409)


def make_client(data_dir: Path | None = None) -> PayPalClient:
    """Sandbox client, or the offline mock (persisted under data_dir when given)."""
    if settings.paypal_mode == "sandbox":
        return SandboxPayPal(settings.paypal_client_id, settings.paypal_client_secret, settings.paypal_base_url,
                             webhook_id=settings.paypal_webhook_id)
    return MockPayPal(data_dir / "mock_paypal.db" if data_dir is not None else None)
