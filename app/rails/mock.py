"""Offline stand-ins for payment providers: same interface, no network, no money.

MockRail holds the shared behaviour (idempotent create, approve, capture, durable storage);
MockPayPal and MockUPI only differ in names, ids, currencies and their approval page.

With storage, orders live in a database table (the mock's own "provider side", apart from
the gateway's records): a small SQLite file of its own, or a table in the store's Postgres
schema. Every call reads it fresh, so orders waiting for approval survive a restart and are
visible to every process or server instance sharing it (e.g. the web server and the MCP
server). Without storage, orders live in memory only, which is what tests and the isolated
attack gateway use.

Storage failures are raised as PaymentError, so the gateway's existing error path marks the
order failed and releases its budget instead of leaving it reserved.
"""
from __future__ import annotations

import json
import threading
import uuid
from pathlib import Path

from ..config import settings
from ..db import Database, DatabaseError, IntegrityError, open_database
from .base import OrderResult, PaymentError

Storage = Database | Path | None  # where a store keeps its simulators' orders: a database, a data folder, or nowhere


def mock_storage(storage: Storage, filename: str) -> Database | Path | None:
    """A store's database as it is, or the simulator's own SQLite file in a data folder."""
    if isinstance(storage, Path):
        return storage / filename
    return storage


class MockRail:
    name = "mock"
    label = "Mock"
    mode = "mock"
    currencies: tuple[str, ...] = ()
    id_prefix = "MOCK-"
    approve_path = ""  # + /{order_id}; main.py serves each rail's checkout simulator there
    error = PaymentError  # the provider's own error type (a PaymentError)
    table = "mock_orders"

    def __init__(self, storage: Database | str | Path | None = None, *, site_url: str | None = None) -> None:
        """storage: a Database, a SQLite file path, or None (memory only)."""
        # Where the approve page is served: the store's address, e.g. {PUBLIC_BASE_URL}/in.
        # None: PUBLIC_BASE_URL, read when the order is made.
        self.site_url = site_url
        self._orders: dict[str, dict] = {}
        self._by_request: dict[str, str] = {}
        self._lock = threading.Lock()
        self._db: Database | None = None
        if storage is not None:
            self._db = storage if isinstance(storage, Database) else open_database(storage)
            with self._db.transaction() as tx:  # under the write lock: two instances may start at once
                tx.execute(f"CREATE TABLE IF NOT EXISTS {self.table} (id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, data TEXT NOT NULL)")

    # ---- storage (caller holds self._lock) ---------------------------------
    def _sql(self, sql: str, args: tuple):
        try:
            return self._db.execute(sql, args)  # type: ignore[union-attr]
        except IntegrityError:
            raise
        except DatabaseError as exc:
            raise self.error(f"Mock {self.label} storage error: {exc}", 503) from exc

    def _get(self, order_id: str) -> dict | None:
        if self._db is None:
            o = self._orders.get(order_id)
            return dict(o) if o else None
        row = self._sql(f"SELECT data FROM {self.table} WHERE id = ?", (order_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def _get_by_request(self, request_id: str) -> dict | None:
        if self._db is None:
            order_id = self._by_request.get(request_id)
            return self._get(order_id) if order_id else None
        row = self._sql(f"SELECT data FROM {self.table} WHERE request_id = ?", (request_id,)).fetchone()
        return json.loads(row["data"]) if row else None

    def _insert(self, o: dict) -> dict:
        """Store a new order; if another process stored one for this request first, return that one."""
        if self._db is None:
            self._orders[o["id"]] = o
            self._by_request[o["request_id"]] = o["id"]
            return o
        try:
            self._sql(f"INSERT INTO {self.table} (id, request_id, data) VALUES (?,?,?)", (o["id"], o["request_id"], json.dumps(o)))
        except IntegrityError:
            existing = self._get_by_request(o["request_id"])
            if existing is None:
                raise self.error(f"Mock {self.label} storage conflict", 409) from None
            return existing
        return o

    def _update(self, old: dict, new: dict) -> bool:
        """Compare-and-swap: only succeeds if the stored order is still `old`."""
        if self._db is None:
            self._orders[new["id"]] = new
            return True
        cur = self._sql(f"UPDATE {self.table} SET data = ? WHERE id = ? AND data = ?", (json.dumps(new), new["id"], json.dumps(old)))
        return cur.rowcount == 1

    @staticmethod
    def _result(o: dict) -> OrderResult:
        return OrderResult(o["id"], o["status"], o.get("approve_url"), o.get("capture_id"), o.get("vault_id"), dict(o))

    def _new_id(self) -> str:
        return self.id_prefix + uuid.uuid4().hex[:12].upper()

    # ---- the rail interface ------------------------------------------------
    def get_order(self, order_id: str) -> dict | None:
        with self._lock:
            return self._get(order_id)

    def lookup(self, order_id: str) -> OrderResult | None:
        o = self.get_order(order_id)
        return self._result(o) if o else None

    def verify_webhook(self, headers, body) -> bool:
        return False  # an offline mock never sends webhooks, so nothing is genuine

    def create_order(self, cart, request_id, custom_id, *, vault_id=None, save_wallet=False) -> OrderResult:
        with self._lock:
            existing = self._get_by_request(request_id)
            if existing:
                return self._result(existing)
            order_id = self._new_id()
            o = {"id": order_id, "request_id": request_id, "amount": str(cart.total), "currency": cart.currency,
                 "custom_id": custom_id, "save_wallet": save_wallet}
            if vault_id:
                o.update(status="COMPLETED", capture_id="CAP-" + uuid.uuid4().hex[:10].upper(), vault_id=vault_id)
            else:
                o.update(status="PAYER_ACTION_REQUIRED", approve_url=f"{self.site_url or settings.public_base_url}{self.approve_path}/{order_id}")
            return self._result(self._insert(o))

    def approve(self, order_id: str) -> None:
        """The buyer approves on the simulator page."""
        with self._lock:
            o = self._get(order_id)
            if o is None:
                raise self.error("order not found", 404)
            if o["status"] == "PAYER_ACTION_REQUIRED":
                self._update(o, {**o, "status": "APPROVED"})  # a lost race means someone else already moved it on

    def capture(self, order_id, request_id) -> OrderResult:
        with self._lock:
            o = self._get(order_id)
            if o is None:
                raise self.error("order not found", 404)
            if o["status"] == "COMPLETED":  # idempotent
                return self._result(o)
            if o["status"] != "APPROVED":
                raise self.error("ORDER_NOT_APPROVED", 422)
            new = {**o, "status": "COMPLETED", "capture_id": "CAP-" + uuid.uuid4().hex[:10].upper()}
            if new.get("save_wallet"):
                new["vault_id"] = "VAULT-" + uuid.uuid4().hex[:8].upper()
            if self._update(o, new):
                return self._result(new)
            # Another process captured it between our read and write: return its capture, never a second one.
            current = self._get(order_id)
            if current and current["status"] == "COMPLETED":
                return self._result(current)
            raise self.error(f"Mock {self.label} order changed during capture", 409)


class MockUPI(MockRail):
    """UPI as the buyer meets it: the app shows a payment request (intent or QR), the buyer
    approves it in their UPI app with their PIN, and the money is then collected.

    Phase B replaces this with Razorpay in test mode; the gateway won't notice the difference.
    "Saved wallet" maps onto a UPI AutoPay mandate there; the mock keeps the same shape.
    """

    name = "upi"
    label = "UPI"
    currencies: tuple[str, ...] = ("INR",)
    id_prefix = "UPI-"
    approve_path = "/mock-upi/approve"
    table = "mock_upi_orders"


class MockCard(MockRail):
    """A card as the buyer meets it online: card details, then the bank's OTP (3-D Secure),
    and the payment is held until the merchant captures it. Stands in for Razorpay's card checkout."""

    name = "card"
    label = "Card"
    currencies: tuple[str, ...] = ("INR",)
    id_prefix = "CARD-"
    approve_path = "/mock-card/approve"
    table = "mock_card_orders"
