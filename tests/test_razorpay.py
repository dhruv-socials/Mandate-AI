"""UPI and cards through Razorpay test mode: manual capture, so money moves only when the gateway captures.

Razorpay is replaced by FakeRazorpay over httpx.MockTransport: no network, no keys.
"""
import dataclasses
import hashlib
import hmac
import itertools
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

import app.rails
from app.catalog import LocalCatalog
from app.crypto import Identity
from app.gateway import MandateGateway
from app.ledger import Ledger
from app.models import Constraints
from app.rails import RazorpayCard, RazorpayError, RazorpayUPI, make_card, make_rails, make_upi
from app.rails.razorpay import paise
from tests.conftest import fresh_db

DATA = Path(__file__).resolve().parent.parent / "data"
KEY, SECRET, HOOK_SECRET = "rzp_test_key", "test-secret", "hook-secret"


class FakeRazorpay:
    """Just enough of Razorpay's orders and payments API, with failures to order."""

    def __init__(self):
        self.orders: dict[str, dict] = {}
        self.payments: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail: dict[tuple[str, str], str] = {}  # (method, path prefix) -> "timeout" | "refused" | "500"
        self.captures = 0
        self._ids = itertools.count(1)

    def authorize(self, order_id: str, method: str = "upi") -> str:
        """The buyer approves (in their UPI app, or a card with the bank's OTP): Razorpay holds the payment, uncaptured."""
        pid = f"pay_{next(self._ids)}"
        o = self.orders[order_id]
        self.payments[pid] = {"id": pid, "order_id": order_id, "amount": o["amount"], "currency": o["currency"],
                              "method": method, "status": "authorized"}
        return pid

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        for (m, prefix), kind in list(self.fail.items()):
            if m == method and path.startswith(prefix):
                del self.fail[(m, prefix)]
                if kind == "refused":
                    raise httpx.ConnectError("connection refused", request=request)
                if kind == "timeout":
                    raise httpx.ReadTimeout("no answer", request=request)
                if kind == "timeout-after":  # Razorpay acted, but the answer never arrived
                    self._route(method, path, request)
                    raise httpx.ReadTimeout("no answer", request=request)
                return httpx.Response(500, json={"error": {"description": "server error"}})
        return self._route(method, path, request)

    def _route(self, method: str, path: str, request: httpx.Request) -> httpx.Response:
        missing = httpx.Response(400, json={"error": {"code": "BAD_REQUEST_ERROR", "description": "The id provided does not exist"}})
        parts = path.strip("/").split("/")
        if method == "POST" and path == "/v1/orders":
            body = json.loads(request.content)
            oid = f"order_{next(self._ids)}"
            self.orders[oid] = {"id": oid, "entity": "order", "status": "created", **body}
            return httpx.Response(200, json=self.orders[oid])
        if parts[:2] == ["v1", "orders"] and len(parts) >= 3:
            o = self.orders.get(parts[2])
            if o is None:
                return missing
            if len(parts) == 4 and parts[3] == "payments":
                return httpx.Response(200, json={"items": [p for p in self.payments.values() if p["order_id"] == o["id"]]})
            return httpx.Response(200, json=o)
        if parts[:2] == ["v1", "payments"] and len(parts) >= 3:
            p = self.payments.get(parts[2])
            if p is None:
                return missing
            if method == "POST" and parts[-1] == "capture":
                if p["status"] == "captured":
                    return httpx.Response(400, json={"error": {"description": "This payment has already been captured"}})
                body = json.loads(request.content)
                assert body == {"amount": p["amount"], "currency": p["currency"]}
                p["status"] = "captured"
                self.captures += 1
            return httpx.Response(200, json=p)
        return httpx.Response(404, json={"error": {"description": "no such route"}})


def razorpay(fake: FakeRazorpay, cls=RazorpayUPI, **kw):
    rail = cls(KEY, SECRET, base_url="https://razorpay.test", webhook_secret=HOOK_SECRET,
                       hold_minutes=200, site_url="https://shop.test/in", transport=httpx.MockTransport(fake), **kw)
    rail.retry_delay = 0
    return rail


def upi_gateway(fake: FakeRazorpay) -> MandateGateway:
    return MandateGateway(
        ledger=Ledger(fresh_db()), catalog=LocalCatalog(DATA / "catalog-in.json"),
        user=Identity.generate("user"), agent=Identity.generate("agent"), merchant_identity=Identity.generate("merchant"),
        rails={"upi": razorpay(fake), "card": razorpay(fake, RazorpayCard)},
    )


def rupee_mandate(gw: MandateGateway, rail: str = "upi") -> str:
    return gw.create_mandate("Kirana for the month", Constraints(
        currency="INR", per_txn_max=Decimal("6000"), total_max=Decimal("12000"), step_up_above=Decimal("4000"),
        allowed_categories=["groceries", "household"], payment_rail=rail))["mandate_id"]


def checkout_signature(order_id: str, payment_id: str) -> str:
    return hmac.new(SECRET.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


# ----------------------------------------------------------------------------- the rail inside the gateway
def test_money_moves_only_when_the_gateway_captures_an_approved_upi_payment():
    fake = FakeRazorpay()
    gw = upi_gateway(fake)
    m = rupee_mandate(gw)
    r = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval" and r["rail"] == "upi"
    order_id = r["order_id"]
    assert r["approve_url"] == f"https://shop.test/in/upi/pay/{order_id}"
    sent = fake.orders[order_id]
    assert sent["amount"] == 149900 and sent["currency"] == "INR"
    assert sent["payment"] == {"capture": "manual", "capture_options": {"manual_expiry_period": 200, "refund_speed": "normal"}}

    early = gw.complete_approval(order_id)  # back before approving in the UPI app
    assert early["status"] == "error" and fake.captures == 0
    assert gw.ledger.get_order(order_id)["status"] == "awaiting_approval"  # still payable, budget still held

    pid = fake.authorize(order_id)
    done = gw.complete_approval(order_id)
    assert done["status"] == "captured" and done["capture_id"] == pid and fake.captures == 1
    assert gw.complete_approval(order_id)["status"] == "captured" and fake.captures == 1  # never twice


def test_an_approval_after_the_mandate_is_revoked_is_never_captured():
    fake = FakeRazorpay()
    gw = upi_gateway(fake)
    m = rupee_mandate(gw)
    order_id = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))["order_id"]
    gw.revoke_mandate(m)
    fake.authorize(order_id)  # the buyer approves anyway; Razorpay refunds it when the hold ends
    assert gw.complete_approval(order_id)["status"] == "denied"
    assert fake.captures == 0



# ----------------------------------------------------------------------------- cards: their own rail
def test_a_card_mandate_is_paid_by_card_through_razorpay():
    fake = FakeRazorpay()
    gw = upi_gateway(fake)
    m = rupee_mandate(gw, "card")
    r = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval" and r["rail"] == "card"
    order_id = r["order_id"]
    assert r["approve_url"] == f"https://shop.test/in/card/pay/{order_id}"
    assert fake.orders[order_id]["notes"]["method"] == "card"
    pid = fake.authorize(order_id, "card")  # card details and the bank's OTP on Razorpay's checkout
    done = gw.complete_approval(order_id)
    assert done["status"] == "captured" and done["capture_id"] == pid and fake.captures == 1


@pytest.mark.parametrize(("rail", "paid_with"), [("card", "upi"), ("upi", "card")])
def test_a_payment_made_another_way_than_the_mandate_says_is_never_taken(rail, paid_with):
    """The checkout offers only the signed method; if a payment of another kind reaches the
    order anyway, the gateway leaves it, and Razorpay refunds it when the hold ends."""
    fake = FakeRazorpay()
    gw = upi_gateway(fake)
    order_id = gw.purchase(gw.sign_request(rupee_mandate(gw, rail), "gro-rice-5kg", 1))["order_id"]
    fake.authorize(order_id, paid_with)
    assert gw.complete_approval(order_id)["status"] == "error" and fake.captures == 0
    assert gw.ledger.get_order(order_id)["status"] == "awaiting_approval"  # still payable the right way
    pid = fake.authorize(order_id, rail)
    assert gw.complete_approval(order_id)["capture_id"] == pid and fake.captures == 1

CAPTURE_TROUBLE = [
    {"name": "answer lost, but Razorpay captured", "fail": "timeout-after", "status": "COMPLETED"},
    {"name": "answer lost, nothing captured", "fail": "timeout", "ambiguous": True},
    {"name": "Razorpay down", "fail": "500", "ambiguous": True},
    {"name": "never reached Razorpay", "fail": "refused", "ambiguous": False},
]


@pytest.mark.parametrize("case", CAPTURE_TROUBLE, ids=lambda c: c["name"])
def test_a_capture_that_goes_wrong_is_settled_by_razorpays_own_record(case):
    fake = FakeRazorpay()
    rail = razorpay(fake)
    order = rail.create_order(type("Cart", (), {"currency": "INR", "total": Decimal("1499.00"),
                                                "items": [type("Item", (), {"name": "Rice"})()]})(), "pm_1", "pm_1")
    pid = fake.authorize(order.order_id)
    fake.fail[("POST", f"/v1/payments/{pid}/capture")] = case["fail"]
    if "status" in case:
        res = rail.capture(order.order_id, "pm_1")
        assert res.status == case["status"] and res.capture_id == pid
        return
    with pytest.raises(RazorpayError) as err:
        rail.capture(order.order_id, "pm_1")
    # Unknown outcome: the gateway holds the budget and the sweeper asks Razorpay later
    assert err.value.ambiguous is case["ambiguous"]
    assert fake.payments[pid]["status"] == "authorized"


LOOKUPS = [
    {"name": "not approved yet", "approve": False, "capture": False, "status": "PAYER_ACTION_REQUIRED"},
    {"name": "approved, not captured", "approve": True, "capture": False, "status": "APPROVED"},
    {"name": "captured", "approve": True, "capture": True, "status": "COMPLETED"},
]


@pytest.mark.parametrize("case", LOOKUPS, ids=lambda c: c["name"])
def test_lookup_reads_the_order_into_the_shared_lifecycle(case):
    fake = FakeRazorpay()
    rail = razorpay(fake)
    oid = rail.create_order(type("Cart", (), {"currency": "INR", "total": Decimal("10.00"),
                                              "items": [type("Item", (), {"name": "Dal"})()]})(), "pm_2", "pm_2").order_id
    if case["approve"]:
        pid = fake.authorize(oid)
        if case["capture"]:
            fake.payments[pid]["status"] = "captured"
    assert rail.lookup(oid).status == case["status"]


def test_lookup_of_an_order_razorpay_never_made_is_none():
    assert razorpay(FakeRazorpay()).lookup("order_nope") is None


@pytest.mark.parametrize("cls", [RazorpayUPI, RazorpayCard])
def test_only_test_keys_are_accepted(cls):
    with pytest.raises(RazorpayError, match="test keys"):
        cls("rzp_live_abc", "secret")
    with pytest.raises(RazorpayError, match="required"):
        cls("", "")


def test_upi_mode_test_builds_the_razorpay_rail(monkeypatch):
    monkeypatch.setattr(app.rails, "settings", dataclasses.replace(
        app.rails.settings, upi_mode="test", razorpay_key_id=KEY, razorpay_key_secret=SECRET, approval_timeout_minutes=180))
    rail = make_upi(site_url="https://shop.test/in")
    assert isinstance(rail, RazorpayUPI) and rail.hold_minutes == 200 and rail.site_url == "https://shop.test/in"


def test_card_mode_test_builds_the_razorpay_card_rail(monkeypatch):
    monkeypatch.setattr(app.rails, "settings", dataclasses.replace(
        app.rails.settings, card_mode="test", razorpay_key_id=KEY, razorpay_key_secret=SECRET, approval_timeout_minutes=180))
    rail = make_card(site_url="https://shop.test/in")
    assert isinstance(rail, RazorpayCard) and rail.name == "card" and rail.method == "card" and rail.hold_minutes == 200
    assert list(make_rails(names=("upi", "card"))) == ["upi", "card"]


@pytest.mark.parametrize(("env", "mode"), [({"UPI_MODE": "test"}, "test"), ({"UPI_MODE": "test", "CARD_MODE": "mock"}, "mock")])
def test_card_mode_follows_upi_mode_unless_set(env, mode):
    """Cards use the same Razorpay account, so turning UPI test mode on turns cards on too.
    Settings are read at import, so this runs in a fresh interpreter."""
    import os
    import subprocess
    import sys
    base = {k: v for k, v in os.environ.items() if k not in ("UPI_MODE", "CARD_MODE")}
    out = subprocess.run([sys.executable, "-c", "from app.config import settings; print(settings.card_mode)"],
                         env={**base, **env}, cwd=Path(__file__).resolve().parent.parent,
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == mode


def test_paise_are_exact():
    assert paise("1499.00") == 149900 and paise(Decimal("0.05")) == 5
    with pytest.raises(RazorpayError):
        paise("1.005")


SIGNED = [
    {"name": "genuine", "secret": HOOK_SECRET, "ok": True},
    {"name": "wrong secret", "secret": "guess", "ok": False},
    {"name": "no signature", "secret": None, "ok": False},
]


@pytest.mark.parametrize("case", SIGNED, ids=lambda c: c["name"])
def test_webhooks_count_only_with_razorpays_signature(case):
    body = json.dumps({"event": "payment.authorized"}).encode()
    headers = {} if case["secret"] is None else {
        "X-Razorpay-Signature": hmac.new(case["secret"].encode(), body, hashlib.sha256).hexdigest()}
    assert razorpay(FakeRazorpay()).verify_webhook(headers, body) is case["ok"]


def test_webhooks_are_refused_without_a_webhook_secret():
    rail = RazorpayUPI(KEY, SECRET)
    body = b"{}"
    assert rail.verify_webhook({"X-Razorpay-Signature": hmac.new(b"", body, hashlib.sha256).hexdigest()}, body) is False


# ----------------------------------------------------------------------------- over HTTP, in the Indian store
@pytest.fixture
def upi_site(client):
    """The real app with the Indian store's UPI rail talking to FakeRazorpay."""
    import app.container
    fake = FakeRazorpay()
    app.container.get_gateway("in").rails["upi"] = razorpay(fake)
    body = {"description": "Kirana basics", "total_max": "12000", "per_txn_max": "6000", "step_up_above": "1000",
            "allowed_categories": ["groceries"]}
    mandate = client.post("/in/api/mandates", json=body).json()["mandate_id"]
    order = client.post("/in/api/purchase", json={"mandate_id": mandate, "product_id": "gro-rice-5kg"}).json()
    return client, fake, order["order_id"]


def test_the_pay_page_opens_razorpay_for_this_order(upi_site):
    client, _, order_id = upi_site
    page = client.get(f"/in/upi/pay/{order_id}")
    assert page.status_code == 200 and "checkout.razorpay.com/v1/checkout.js" in page.text
    options = json.loads(page.text.split('id="checkout-options">', 1)[1].split("</script>", 1)[0])
    assert options["key"] == KEY and options["order_id"] == order_id and options["amount"] == 149900
    assert options["callback_url"] == "https://shop.test/in/upi/return" and options["redirect"] is True
    assert "₹1,499.00" in page.text and "Annapurna Kirana Store" in page.text and SECRET not in page.text


def test_returning_with_razorpays_signature_captures(upi_site):
    client, fake, order_id = upi_site
    pid = fake.authorize(order_id)
    back = client.post("/in/upi/return", data={"razorpay_order_id": order_id, "razorpay_payment_id": pid,
                                               "razorpay_signature": checkout_signature(order_id, pid)}, follow_redirects=False)
    assert back.status_code == 303 and back.headers["location"] == f"/in/?payment=captured&order={order_id}"
    assert fake.captures == 1
    # the order is paid now, so its pay page sends the buyer home instead of taking a second payment
    again = client.get(f"/in/upi/pay/{order_id}", follow_redirects=False)
    assert again.headers["location"] == f"/in/?payment=captured&order={order_id}"


def test_a_return_with_a_forged_signature_changes_nothing(upi_site):
    client, fake, order_id = upi_site
    pid = fake.authorize(order_id)
    back = client.post("/in/upi/return", data={"razorpay_order_id": order_id, "razorpay_payment_id": pid,
                                               "razorpay_signature": "forged"}, follow_redirects=False)
    assert back.headers["location"] == f"/in/?payment=unknown&order={order_id}"
    assert fake.captures == 0
    assert client.get("/in/api/state").json()["orders"][0]["status"] == "awaiting_approval"


def test_a_failed_upi_payment_comes_back_as_failed(upi_site):
    client, fake, order_id = upi_site
    back = client.post("/in/upi/return", data={"error[code]": "BAD_REQUEST_ERROR", "error[description]": "Payment failed",
                                               "error[metadata]": json.dumps({"order_id": order_id, "payment_id": "pay_x"})},
                       follow_redirects=False)
    assert back.headers["location"] == f"/in/?payment=failed&order={order_id}"
    assert client.get("/in/api/state").json()["orders"][0]["status"] == "awaiting_approval"


def test_a_declined_order_cannot_be_paid_from_its_pay_page(upi_site):
    client, _, order_id = upi_site
    client.get(f"/in/upi/cancel?token={order_id}")
    page = client.get(f"/in/upi/pay/{order_id}", follow_redirects=False)
    assert page.headers["location"] == f"/in/?payment=denied&order={order_id}"


def test_a_signed_webhook_completes_an_approval_the_buyer_never_returned_from(upi_site):
    client, fake, order_id = upi_site
    pid = fake.authorize(order_id)
    body = json.dumps({"event": "payment.authorized",
                       "payload": {"payment": {"entity": {"id": pid, "order_id": order_id}}}}).encode()
    headers = {"X-Razorpay-Signature": hmac.new(HOOK_SECRET.encode(), body, hashlib.sha256).hexdigest(),
               "X-Razorpay-Event-Id": "evt_1", "Content-Type": "application/json"}
    first = client.post("/in/upi/webhook", content=body, headers=headers)
    assert first.status_code == 200 and first.json()["status"] == "captured" and fake.captures == 1
    assert client.post("/in/upi/webhook", content=body, headers=headers).json() == {"duplicate": True}
    forged = client.post("/in/upi/webhook", content=body, headers={**headers, "X-Razorpay-Signature": "bad", "X-Razorpay-Event-Id": "evt_2"})
    assert forged.status_code == 400


def test_razorpay_pages_are_not_served_by_the_offline_mock(client):
    assert client.get("/in/upi/pay/order_x").status_code == 404
    assert client.post("/in/upi/webhook", content=b"{}").status_code == 404


@pytest.fixture
def card_site(client):
    """The Indian store's card rail talking to FakeRazorpay, with a card mandate and one waiting order."""
    import app.container
    fake = FakeRazorpay()
    app.container.get_gateway("in").rails["card"] = razorpay(fake, RazorpayCard)
    body = {"description": "Kirana basics", "total_max": "12000", "per_txn_max": "6000", "step_up_above": "1000",
            "allowed_categories": ["groceries"], "payment_rail": "card"}
    mandate = client.post("/in/api/mandates", json=body).json()["mandate_id"]
    order = client.post("/in/api/purchase", json={"mandate_id": mandate, "product_id": "gro-rice-5kg"}).json()
    assert order["rail"] == "card"
    return client, fake, order["order_id"]


def test_the_card_pay_page_offers_only_cards_and_shows_the_test_card(card_site):
    client, _, order_id = card_site
    page = client.get(f"/in/card/pay/{order_id}")
    assert page.status_code == 200
    options = json.loads(page.text.split('id="checkout-options">', 1)[1].split("</script>", 1)[0])
    assert options["callback_url"] == "https://shop.test/in/card/return"
    assert options["config"]["display"]["blocks"] == {"card": {"name": "Pay by card", "instruments": [{"method": "card"}]}}
    assert options["config"]["display"]["sequence"] == ["block.card"]
    assert "Pay ₹1,499.00 by card" in page.text and "4100 2800 0000 1007" in page.text
    assert 'data-auto-open="no"' in page.text  # waits, so the test card can be read before Razorpay opens over it
    assert "/in/card/cancel?token=" in page.text
    # a card order isn't served as a UPI payment, and the other way round
    assert client.get(f"/in/upi/pay/{order_id}").status_code == 404


def test_the_upi_pay_page_shows_no_test_card(upi_site):
    client, _, order_id = upi_site
    page = client.get(f"/in/upi/pay/{order_id}")
    assert "4100 2800 0000 1007" not in page.text and "Pay ₹1,499.00 with UPI" in page.text
    assert 'data-auto-open="yes"' in page.text
    options = json.loads(page.text.split('id="checkout-options">', 1)[1].split("</script>", 1)[0])
    assert options["config"]["display"]["sequence"] == ["block.upi"]
    assert client.get(f"/in/card/pay/{order_id}").status_code == 404


def test_returning_from_the_card_checkout_captures(card_site):
    client, fake, order_id = card_site
    pid = fake.authorize(order_id, "card")
    back = client.post("/in/card/return", data={"razorpay_order_id": order_id, "razorpay_payment_id": pid,
                                                "razorpay_signature": checkout_signature(order_id, pid)}, follow_redirects=False)
    assert back.headers["location"] == f"/in/?payment=captured&order={order_id}" and fake.captures == 1


def test_declining_at_the_card_checkout_releases_the_hold(card_site):
    client, fake, order_id = card_site
    back = client.get(f"/in/card/cancel?token={order_id}", follow_redirects=False)
    assert back.headers["location"] == f"/in/?payment=cancelled&order={order_id}"
    assert client.get("/in/api/state").json()["orders"][0]["status"] != "awaiting_approval" and fake.captures == 0


def test_the_one_razorpay_webhook_also_completes_card_payments(card_site):
    client, fake, order_id = card_site
    pid = fake.authorize(order_id, "card")
    body = json.dumps({"event": "payment.authorized",
                       "payload": {"payment": {"entity": {"id": pid, "order_id": order_id, "method": "card"}}}}).encode()
    headers = {"X-Razorpay-Signature": hmac.new(HOOK_SECRET.encode(), body, hashlib.sha256).hexdigest(),
               "X-Razorpay-Event-Id": "evt_card", "Content-Type": "application/json"}
    res = client.post("/in/upi/webhook", content=body, headers=headers)
    assert res.status_code == 200 and res.json()["status"] == "captured" and fake.captures == 1
    import app.container
    hooks = [e for e in app.container.get_gateway("in").ledger.events(ref=order_id) if e["type"] == "payment.webhook"]
    assert [e["payload"]["rail"] for e in hooks] == ["card"]


def test_settings_pasted_with_spaces_or_a_line_break_still_work():
    """Dashboard values often arrive with a trailing space or newline; a key with one fails auth."""
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PAYPAL_", "UPI_", "CARD_"))}
    env.update(PAYPAL_MODE=" Sandbox\n", PAYPAL_CLIENT_ID=" AbC \n", UPI_MODE="TEST ")
    code = "from app.config import settings as s; print(repr((s.paypal_mode, s.paypal_client_id, s.upi_mode, s.card_mode)))"
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parent.parent,
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "('sandbox', 'AbC', 'test', 'test')"
