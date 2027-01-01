"""Payment rails: the mandate signs one, the gateway pays only through it, and old data still opens."""
import importlib
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import attacks
from app.catalog import LocalCatalog
from app.crypto import Identity
from app.gateway import MandateGateway
from app.ledger import SCHEMA, Ledger
from app.models import Constraints
from app.money import money_text
from app.rails import MockPayPal, MockUPI
from tests.conftest import fresh_db

DATA = Path(__file__).resolve().parent.parent / "data"


def rails_gateway(catalog: str = "catalog-in.json") -> MandateGateway:
    return MandateGateway(
        ledger=Ledger(fresh_db()), catalog=LocalCatalog(DATA / catalog),
        user=Identity.generate("user"), agent=Identity.generate("agent"), merchant_identity=Identity.generate("merchant"),
        rails={"upi": MockUPI(), "paypal": MockPayPal()},
    )


def rupee_mandate(gw: MandateGateway, **changes) -> str:
    fields = dict(currency="INR", per_txn_max=Decimal("6000"), total_max=Decimal("12000"), step_up_above=Decimal("4000"),
                  allowed_categories=["groceries", "household"], payment_rail="upi")
    return gw.create_mandate("Kirana for the month", Constraints(**{**fields, **changes}))["mandate_id"]


def test_upi_purchase_is_approved_in_the_upi_app_then_captured():
    gw = rails_gateway()
    m = rupee_mandate(gw)
    r = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval" and r["rail"] == "upi" and r["amount"] == "1499.00"
    assert r["order_id"].startswith("UPI-") and "/mock-upi/approve/" in r["approve_url"]
    gw.rails["upi"].approve(r["order_id"])
    done = gw.complete_approval(r["order_id"])
    assert done["status"] == "captured"
    order = gw.ledger.get_order(r["order_id"])
    assert order["rail"] == "upi" and order["currency"] == "INR"
    assert gw.evidence(r["order_id"])["rail"] == "upi"
    captured = [e for e in gw.ledger.events() if e["type"] == "payment.captured"]
    assert captured and captured[0]["payload"]["rail"] == "upi"
    assert gw.rails["paypal"].lookup(r["order_id"]) is None  # never touched the other rail


# A mandate the gateway must refuse before any rail is called, and the rule that says why.
REFUSED = {
    "rail this server doesn't offer": dict(changes={"payment_rail": "stripe"}, rule="rail.unavailable"),
    "UPI asked to charge dollars": dict(catalog="catalog.json", changes={"currency": "USD"}, rule="rail.currency"),
    "rupee mandate in a dollar store": dict(catalog="catalog.json", changes={"payment_rail": "paypal", "currency": "INR"},
                                            rule="rail.currency"),
    "dollar mandate in a rupee store": dict(changes={"currency": "USD", "payment_rail": "paypal"}, rule="cart.currency"),
}


@pytest.mark.parametrize("case", REFUSED.values(), ids=REFUSED.keys())
def test_mandate_that_cannot_be_paid_as_signed_is_refused(case):
    gw = rails_gateway(case.get("catalog", "catalog-in.json"))
    m = rupee_mandate(gw, **case["changes"])
    r = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))
    assert r["status"] == "denied" and r["rules"] == [case["rule"]]
    assert gw.ledger.list_orders(m) == []


def test_an_order_stays_with_its_rail_even_if_the_server_drops_it():
    gw = rails_gateway()
    m = rupee_mandate(gw)
    r = gw.purchase(gw.sign_request(m, "gro-dal-2kg", 1))
    upi = gw.rails.pop("upi")
    upi.approve(r["order_id"])
    failed = gw.complete_approval(r["order_id"])
    assert failed["status"] == "error" and failed["rules"] == ["payment.error"]
    assert gw.ledger.get_order(r["order_id"])["status"] == "awaiting_approval"  # nothing charged; still payable
    gw.rails["upi"] = upi
    assert gw.complete_approval(r["order_id"])["status"] == "captured"


@pytest.mark.parametrize("currency", ["USD", "INR"])
def test_attack_suite_moves_nothing_in_either_store(currency):
    report = attacks.run_all(attacks.isolated_gateway(currency))
    assert report["rail"] == {"USD": "paypal", "INR": "upi"}[currency]
    assert [a["name"] for a in report["attacks"] if not a["blocked"]] == []
    assert report["money_outside_mandate"] == "0.00" and report["audit_chain"]["valid"]


def test_indian_catalogue_is_the_same_store_at_100x():
    usd, inr = LocalCatalog(DATA / "catalog.json"), LocalCatalog(DATA / "catalog-in.json")
    assert (usd.currency, inr.currency) == ("USD", "INR")
    assert usd.products.keys() == inr.products.keys()
    for pid, p in usd.products.items():
        q = inr.products[pid]
        assert Decimal(q["price"]) == Decimal(p["price"]) * 100 and q["category"] == p["category"], pid


def test_orders_from_before_rails_open_as_paypal(tmp_path):
    db = tmp_path / "v4.db"
    old = sqlite3.connect(db)
    old.executescript(SCHEMA)
    old.execute("PRAGMA user_version = 4")
    old.execute("INSERT INTO orders (payment_mandate_id, mandate_id, paypal_order_id, amount, currency, status, cart_jws, "
                "request_jws, decision, created_at, updated_at) VALUES ('pm1','im1','PAY-1','9.99','USD','captured','c','r','{}','t','t')")
    old.commit()
    old.close()
    ledger = Ledger(db)
    order = ledger.get_order("PAY-1")
    assert order["provider_order_id"] == "PAY-1" and order["rail"] == "paypal"
    assert "paypal_order_id" not in order


MONEY = {
    "dollars": ("1234.5", "USD", "$1,234.50"),
    "rupees, thousands": ("1499", "INR", "₹1,499.00"),
    "rupees, lakh": ("123456", "INR", "₹1,23,456.00"),
    "rupees, crore": ("12345678.9", "INR", "₹1,23,45,678.90"),
    "small": ("4.2", "INR", "₹4.20"),
    "unknown currency": ("10", "JPY", "10.00 JPY"),
}


@pytest.mark.parametrize("case", MONEY.values(), ids=MONEY.keys())
def test_money_is_written_the_way_its_readers_write_it(case):
    amount, currency, text = case
    assert money_text(amount, currency) == text


def test_indian_store_signs_upi_and_pays_through_the_upi_simulator(client):
    c = client
    cfg = c.get("/in/api/config").json()
    assert cfg["store"]["code"] == "in" and cfg["currency"] == "INR" and cfg["default_rail"] == "upi"
    m = c.post("/in/api/mandates", json={"description": "Kirana basics", "total_max": "12000", "per_txn_max": "6000",
                                         "step_up_above": "1000", "allowed_categories": ["groceries"]}).json()
    assert m["intent"]["constraints"]["payment_rail"] == "upi" and m["intent"]["constraints"]["currency"] == "INR"
    r = c.post("/in/api/purchase", json={"mandate_id": m["mandate_id"], "product_id": "gro-rice-5kg", "quantity": 1}).json()
    assert r["status"] == "step_up_required" and r["rail"] == "upi"
    assert r["approve_url"].endswith(f"/in/mock-upi/approve/{r['order_id']}")  # the approve link stays in its store
    page = c.get(f"/in/mock-upi/approve/{r['order_id']}")
    assert page.status_code == 200 and "UPI checkout simulator" in page.text and "₹1,499.00" in page.text
    assert "Annapurna Kirana Store" in page.text and "Approve with UPI PIN" in page.text
    back = c.post(f"/in/mock-upi/approve/{r['order_id']}", data={"decision": "approve"}, follow_redirects=False)
    assert back.headers["location"] == f"/in/upi/return?token={r['order_id']}"
    home = c.get(back.headers["location"], follow_redirects=False)
    assert home.headers["location"] == f"/in/?payment=captured&order={r['order_id']}"
    order = c.get("/in/api/state").json()["orders"][0]
    assert order["rail"] == "upi" and order["status"] == "captured" and order["order_id"] == r["order_id"]
    assert c.get(f"/in/mock-paypal/approve/{r['order_id']}").status_code == 404  # each simulator serves its own rail


def test_changing_limits_keeps_the_rail_unless_asked(client):
    c = client
    body = {"description": "Kirana basics", "total_max": "12000", "per_txn_max": "6000", "step_up_above": "1000"}
    m = c.post("/in/api/mandates", json=body).json()["mandate_id"]
    amended = c.post(f"/in/api/mandates/{m}/amend", json={**body, "total_max": "15000"}).json()
    assert amended["intent"]["constraints"]["payment_rail"] == "upi"
    refused = c.post("/in/api/mandates", json={**body, "payment_rail": "paypal"})
    assert refused.status_code == 422 and "PayPal can't charge in INR" in refused.json()["detail"]



def test_indian_store_offers_card_and_pays_through_the_card_simulator(client):
    c = client
    cfg = c.get("/in/api/config").json()
    offered = [r["name"] for r in cfg["rails"] if "INR" in r["currencies"]]
    assert offered == ["upi", "card"] and cfg["default_rail"] == "upi"  # UPI stays the default; card is a choice
    m = c.post("/in/api/mandates", json={"description": "Kirana basics", "total_max": "12000", "per_txn_max": "6000",
                                         "step_up_above": "1000", "allowed_categories": ["groceries"],
                                         "payment_rail": "card"}).json()
    assert m["intent"]["constraints"]["payment_rail"] == "card"
    r = c.post("/in/api/purchase", json={"mandate_id": m["mandate_id"], "product_id": "gro-rice-5kg"}).json()
    assert r["rail"] == "card" and r["order_id"].startswith("CARD-")
    assert r["approve_url"].endswith(f"/in/mock-card/approve/{r['order_id']}")
    page = c.get(f"/in/mock-card/approve/{r['order_id']}")
    assert page.status_code == 200 and "Card checkout simulator" in page.text and "Confirm with bank OTP" in page.text
    back = c.post(f"/in/mock-card/approve/{r['order_id']}", data={"decision": "approve"}, follow_redirects=False)
    assert back.headers["location"] == f"/in/card/return?token={r['order_id']}"
    home = c.get(back.headers["location"], follow_redirects=False)
    assert home.headers["location"] == f"/in/?payment=captured&order={r['order_id']}"
    order = c.get("/in/api/state").json()["orders"][0]
    assert order["rail"] == "card" and order["status"] == "captured"
    assert c.get(f"/in/mock-upi/approve/{r['order_id']}").status_code == 404  # each simulator serves its own rail


def test_a_card_mandate_keeps_card_when_its_limits_change_and_can_switch_to_upi(client):
    c = client
    body = {"description": "Kirana basics", "total_max": "12000", "per_txn_max": "6000", "step_up_above": "1000"}
    m = c.post("/in/api/mandates", json={**body, "payment_rail": "card"}).json()["mandate_id"]
    kept = c.post(f"/in/api/mandates/{m}/amend", json={**body, "total_max": "15000"}).json()
    assert kept["intent"]["constraints"]["payment_rail"] == "card"
    switched = c.post(f"/in/api/mandates/{kept['mandate_id']}/amend", json={**body, "payment_rail": "upi"}).json()
    assert switched["intent"]["constraints"]["payment_rail"] == "upi"


def test_the_us_store_does_not_take_cards_through_razorpay(client):
    refused = client.post("/us/api/mandates", json={"description": "Pantry", "total_max": "120", "per_txn_max": "60",
                                                    "step_up_above": "40", "payment_rail": "card"})
    assert refused.status_code == 422 and "Card can't charge in USD" in refused.json()["detail"]

# ----------------------------------------------------------------------------- two stores, one server
ADDRESSES = [  # the client fixture makes the US demo the default store
    {"path": "/", "to": "/us/"},
    {"path": "/us", "to": "/us/"},
    {"path": "/in", "to": "/in/"},
    {"path": "/?payment=captured&order=X", "to": "/us/?payment=captured&order=X"},  # a return link keeps its message
]


@pytest.mark.parametrize("case", ADDRESSES, ids=lambda c: c["path"])
def test_each_store_has_its_own_address(client, case):
    r = client.get(case["path"], follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == case["to"]


def test_the_two_stores_keep_separate_books(client):
    body = {"description": "Groceries", "total_max": "120", "per_txn_max": "60", "step_up_above": "40"}
    us = client.post("/us/api/mandates", json=body).json()["mandate_id"]
    india = client.post("/in/api/mandates", json={**body, "total_max": "12000", "per_txn_max": "6000",
                                                  "step_up_above": "4000"}).json()["mandate_id"]
    assert [m["id"] for m in client.get("/us/api/state").json()["mandates"]] == [us]
    assert [m["id"] for m in client.get("/in/api/state").json()["mandates"]] == [india]
    assert [m["id"] for m in client.get("/api/state").json()["mandates"]] == [us]  # no prefix: the default store
    # a mandate only spends in the store it was signed in
    assert client.post("/us/api/purchase", json={"mandate_id": india, "product_id": "gro-rice-5kg"}).status_code == 404
    assert client.get("/us/api/config").json()["stores"] == [
        {"code": "us", "name": "US store", "currency": "USD", "url": "/us/"},
        {"code": "in", "name": "Indian store", "currency": "INR", "url": "/in/"},
    ]


def test_the_indian_store_is_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DEFAULT_STORE", raising=False)
    import app.config
    import app.container
    import app.main
    try:
        importlib.reload(app.config)
        importlib.reload(app.container)
        importlib.reload(app.main)
        c = TestClient(app.main.app)
        assert c.get("/", follow_redirects=False).headers["location"] == "/in/"
        assert c.get("/api/config").json()["currency"] == "INR"
    finally:
        importlib.reload(app.config)
        importlib.reload(app.container)
        importlib.reload(app.main)


@pytest.mark.parametrize("store", ["us", "in"])
def test_the_suggested_limits_fit_the_stores_prices(client, store):
    # The new-mandate form starts from these. Sized for dollars, they blocked every purchase in rupees.
    limits = client.get(f"/{store}/api/config").json()["suggested_limits"]
    m = client.post(f"/{store}/api/mandates", json={"description": "Kitchen basics", **limits,
                                                     "allowed_categories": ["groceries", "household"]}).json()
    run = client.post(f"/{store}/api/agent/demo", json={"mandate_id": m["mandate_id"], "script": "kitchen_restock"}).json()
    assert len(run["purchases"]) == 3
    assert all(p["status"] in ("awaiting_approval", "step_up_required") for p in run["purchases"]), run["purchases"]
