import os

# Tests never reach a real payment provider, whatever a developer's .env says: these win over
# .env, which app.config loads without overriding variables that are already set.
os.environ.update({"PAYPAL_MODE": "mock", "UPI_MODE": "mock", "RAZORPAY_KEY_ID": "", "RAZORPAY_KEY_SECRET": "",
                   "RAZORPAY_WEBHOOK_SECRET": "", "ANTHROPIC_API_KEY": ""})

import importlib
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import app.gateway
import app.ledger
from app.catalog import LocalCatalog
from app.crypto import Identity
from app.gateway import MandateGateway
from app.ledger import Ledger
from app.models import CartItem, CartMandate, Constraints, utcnow
from app.rails.paypal import MockPayPal, SandboxPayPal

CATALOG = Path(__file__).resolve().parent.parent / "data" / "catalog.json"


class PayPalDouble:
    """Base for test stand-ins that replace the PayPal rail (gw.paypal = ...): its identity."""
    name = "paypal"
    label = "PayPal"
    mode = "mock"
    currencies = ("USD",)


def make_gateway(vault_enabled: bool = False) -> MandateGateway:
    return MandateGateway(
        ledger=Ledger(":memory:"),
        paypal=MockPayPal(),
        catalog=LocalCatalog(CATALOG),
        user=Identity.generate("user"),
        agent=Identity.generate("agent"),
        merchant_identity=Identity.generate("merchant"),
        vault_enabled=vault_enabled,
    )


@pytest.fixture
def gw() -> MandateGateway:
    return make_gateway()


@pytest.fixture
def constraints() -> Constraints:
    return Constraints(
        per_txn_max=Decimal("60"),
        total_max=Decimal("120"),
        step_up_above=Decimal("40"),
        allowed_categories=["groceries", "household"],
    )


@pytest.fixture
def mandate(gw, constraints) -> str:
    return gw.create_mandate("Kitchen restock", constraints)["mandate_id"]


@pytest.fixture
def clock(monkeypatch):
    """Lets a test move the gateway's and ledger's notion of 'now'."""
    state = {"now": utcnow()}
    monkeypatch.setattr(app.gateway, "utcnow", lambda: state["now"])
    monkeypatch.setattr(app.ledger, "utcnow", lambda: state["now"])
    return state


@pytest.fixture
def client(tmp_path, monkeypatch) -> TestClient:
    """The real FastAPI app on a fresh DATA_DIR, in mock PayPal mode. Paths without a store prefix
    reach the US demo store (dollars, PayPal), which most API tests drive; /in/... is the Indian store."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAYPAL_MODE", "mock")
    monkeypatch.setenv("DEFAULT_STORE", "us")
    import app.config
    import app.container
    import app.main
    importlib.reload(app.config)
    importlib.reload(app.container)
    importlib.reload(app.main)
    return TestClient(app.main.app)


# ----------------------------------------------------------------------------- shared helpers
def use_saved_wallet(gw: MandateGateway, mandate: str) -> None:
    """Purchases under this mandate now pay with a saved PayPal wallet (no buyer step)."""
    gw.vault_enabled = True
    gw.ledger.set_vault_id(mandate, "VAULT-1")


def order_of(gw: MandateGateway, mandate: str) -> dict:
    """The mandate's only order."""
    [order] = gw.ledger.list_orders(mandate)
    return order


def event_types(gw: MandateGateway, mandate: str) -> list[str]:
    return [e["type"] for e in gw.ledger.events(mandate)]


def make_cart(price: str = "9.99") -> CartMandate:
    now = utcnow()
    item = CartItem(product_id="p", name="Rice", category="groceries", merchant_id="m", unit_price=Decimal(price), quantity=1)
    return CartMandate(id="cart_1", intent_id="im_1", merchant="did:key:z", items=[item], currency="USD",
                       total=Decimal(price), created_at=now, expires_at=now)


# Fake PayPal sandbox: a real SandboxPayPal whose HTTP traffic goes to a handler, not the network.
ORDER_CREATED = {"id": "PP-ORDER-1", "status": "PAYER_ACTION_REQUIRED",
                 "links": [{"rel": "payer-action", "href": "https://paypal.test/approve/PP-ORDER-1"}]}
ORDER_CAPTURED = {"id": "PP-ORDER-1", "status": "COMPLETED",
                  "purchase_units": [{"payments": {"captures": [{"id": "PP-CAP-1"}]}}]}
TOKEN_OK = {"access_token": "token", "expires_in": 3600}


def sandbox(handler, *, webhook_id: str = "", token: httpx.Response | None = None) -> SandboxPayPal:
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/oauth2/token":
            return token if token is not None else httpx.Response(200, json=TOKEN_OK)
        return handler(request)

    pp = SandboxPayPal("client-id", "secret", "https://paypal.test", webhook_id=webhook_id,
                       transport=httpx.MockTransport(route))
    pp.retry_delay = 0
    return pp


def timeout(request):
    raise httpx.ReadTimeout("no answer", request=request)


def refused(request):
    raise httpx.ConnectError("connection refused", request=request)


def answer(status: int, **kw):
    """A handler that always answers with this response."""
    return lambda request: httpx.Response(status, **kw)
