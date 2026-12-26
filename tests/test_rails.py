"""Payment rails: the mandate signs one, the gateway pays only through it, and old data still opens."""
import sqlite3
from decimal import Decimal
from pathlib import Path

import pytest

from app import attacks
from app.catalog import LocalCatalog
from app.crypto import Identity
from app.gateway import MandateGateway
from app.ledger import SCHEMA, Ledger
from app.models import Constraints
from app.money import money_text
from app.rails import MockPayPal, MockUPI

DATA = Path(__file__).resolve().parent.parent / "data"


def rails_gateway(catalog: str = "catalog-in.json") -> MandateGateway:
    return MandateGateway(
        ledger=Ledger(":memory:"), catalog=LocalCatalog(DATA / catalog),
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


def test_attack_suite_moves_nothing():
    report = attacks.run_all(attacks.isolated_gateway("USD"))
    assert report["rail"] == "paypal"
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


ADDRESSES = [
    {"path": "/", "to": "/us/"},
    {"path": "/us", "to": "/us/"},
    {"path": "/?payment=captured&order=X", "to": "/us/?payment=captured&order=X"},  # a return link keeps its message
]


@pytest.mark.parametrize("case", ADDRESSES, ids=lambda c: c["path"])
def test_the_demo_store_has_one_address(client, case):
    r = client.get(case["path"], follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == case["to"]


def test_the_indian_store_is_not_served(client):
    assert client.get("/in/api/config").status_code == 404
    assert client.get("/upi/pay/X").status_code == 404
