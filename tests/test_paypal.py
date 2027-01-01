"""The PayPal client on its own: how sandbox failures are classified, the offline mock's
store, and webhook signature checks. Gateway-level effects are in test_gateway.py."""
import json
from datetime import timedelta

import httpx
import pytest

from app.models import utcnow
from app.rails.paypal import MockPayPal, PayPalError
from tests.conftest import answer, make_cart, refused, sandbox, timeout

# ----------------------------------------------------------------------------- sandbox failures
# PayPal's answers to attempt 1 and 2 -> (may PayPal have acted?, attempts made). Ambiguous
# failures are retried once; once any attempt was ambiguous the final error stays ambiguous.
FAILURES = {
    "connect error: never sent": ([refused], False, 1),
    "4xx: PayPal refused": ([answer(422, json={"name": "UNPROCESSABLE_ENTITY"})], False, 1),
    "timeout twice": ([timeout, timeout], True, 2),
    "5xx twice": ([answer(503, text="busy")] * 2, True, 2),
    "timeout then 4xx": ([timeout, answer(422, json={})], True, 2),
    "timeout then unreachable": ([timeout, refused], True, 2),
    "garbage body twice": ([answer(201, text="<html>")] * 2, True, 2),
    "order without id": ([answer(201, json={"id": None, "status": "COMPLETED"})], True, 1),
    "absurdly nested JSON": ([answer(201, text="[" * 100_000 + "]" * 100_000)] * 2, True, 2),
    "unreadable token: orders API never called": ([], False, 0),
}


@pytest.mark.parametrize("case", FAILURES)
def test_sandbox_failure_says_whether_paypal_may_have_acted(case):
    responses, ambiguous, attempts = FAILURES[case]
    calls: list = []

    def handler(request):
        calls.append(request.headers["PayPal-Request-Id"])
        return responses[len(calls) - 1](request)

    token = httpx.Response(200, text='{"access_token": "t", "expires_in": Infinity}') if not responses else None
    with pytest.raises(PayPalError) as err:
        sandbox(handler, token=token).create_order(make_cart(), "req-1", "req-1")
    assert err.value.ambiguous is ambiguous
    assert len(calls) == attempts
    assert len(set(calls)) <= 1  # a retry reuses the idempotency key, so PayPal can't act twice


# ----------------------------------------------------------------------------- offline mock store
def test_mock_store_survives_restarts_and_is_shared_between_processes(tmp_path):
    """The web server and MCP server share DATA_DIR, and either may restart mid-checkout."""
    db = tmp_path / "mock_paypal.db"
    web, mcp = MockPayPal(db), MockPayPal(db)  # both open before any order exists
    order = mcp.create_order(make_cart(), "req-1", "req-1")
    assert order.status == "PAYER_ACTION_REQUIRED"

    restarted = MockPayPal(db)
    assert restarted.create_order(make_cart(), "req-1", "req-1").order_id == order.order_id  # still idempotent
    web.approve(order.order_id)
    first = web.capture(order.order_id, "req-1")
    assert first.status == "COMPLETED" and first.capture_id
    # Capturing again from anywhere returns the same capture: no second charge.
    assert mcp.capture(order.order_id, "req-1").capture_id == first.capture_id
    assert MockPayPal(db).capture(order.order_id, "req-1").capture_id == first.capture_id


def test_mock_storage_failure_is_a_definite_paypal_error(tmp_path):
    broken = MockPayPal(tmp_path / "mock_paypal.db")
    broken._db.close()  # any further write fails, like a read-only or locked file
    with pytest.raises(PayPalError) as err:
        broken.create_order(make_cart(), "req-1", "req-1")
    assert err.value.status == 503 and not err.value.ambiguous  # so the gateway releases the budget


# ----------------------------------------------------------------------------- webhook signatures
EVENT = b'{"id":"WH-1",  "event_type":"X","resource":{"amount":{"value":"1.50"}}}'  # odd spacing must survive
SUCCESS = answer(200, json={"verification_status": "SUCCESS"})


def signed_headers(sent_ago: timedelta = timedelta(0), drop: str = "") -> dict:
    headers = {
        "PAYPAL-AUTH-ALGO": "SHA256withRSA",
        "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1",
        "PAYPAL-TRANSMISSION-ID": "tx-1",
        "PAYPAL-TRANSMISSION-SIG": "sig",
        "PAYPAL-TRANSMISSION-TIME": (utcnow() - sent_ago).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    headers.pop(drop, None)
    return headers


# Rows with `paypal` ask PayPal's verify API (and it answers that way); rows without must be
# rejected before any call. Result: True (genuine), False (rejected) or PayPalError (retry later).
VERIFY = {
    "genuine": dict(paypal=SUCCESS, result=True),
    "PayPal says forged": dict(paypal=answer(200, json={"verification_status": "FAILURE"}), result=False),
    "PayPal rejects the fields (400)": dict(paypal=answer(400, json={"name": "VALIDATION_ERROR"}), result=False),
    "PayPal unreachable": dict(paypal=refused, result=PayPalError),
    "missing signature header": dict(headers=signed_headers(drop="PAYPAL-TRANSMISSION-SIG"), result=False),
    "body not JSON": dict(body=b"not json", result=False),
    "body not an object": dict(body=b"[1, 2]", result=False),
    "body not UTF-8": dict(body=b"\xff\xfe", result=False),
    "sent 5 days ago (replay)": dict(headers=signed_headers(timedelta(days=5)), result=False),
    "sent from the future": dict(headers=signed_headers(timedelta(hours=-2)), result=False),
    "no webhook id configured": dict(webhook_id="", result=False),
}


@pytest.mark.parametrize("case", VERIFY)
def test_webhook_verification(case):
    row = VERIFY[case]
    sent: list[bytes] = []

    def handler(request):
        assert request.url.path == "/v1/notifications/verify-webhook-signature"
        sent.append(request.content)
        return row.get("paypal", SUCCESS)(request)

    pp = sandbox(handler, webhook_id=row.get("webhook_id", "WH-ID-1"))
    body, headers = row.get("body", EVENT), row.get("headers", signed_headers())
    if row["result"] is PayPalError:
        with pytest.raises(PayPalError):
            pp.verify_webhook(headers, body)
    else:
        assert pp.verify_webhook(headers, body) is row["result"]

    if "paypal" not in row:
        assert sent == []  # rejected without spending a PayPal call
    elif sent:  # the event is passed exactly as received: re-serialising breaks the signature
        assert sent[0].decode().endswith('"webhook_event": ' + EVENT.decode() + "}")
        assert json.loads(sent[0])["webhook_id"] == "WH-ID-1"


# ----------------------------------------------------------------------------- the payment step (sandbox)
def paypal_sandbox(state: dict, link: str = "https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-1"):
    """A sandbox whose one order is PAYER_ACTION_REQUIRED until state["status"] says otherwise."""
    def handler(request):
        if request.method == "POST" and request.url.path == "/v2/checkout/orders":
            return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "PAYER_ACTION_REQUIRED",
                                             "links": [{"rel": "payer-action", "href": link}]})
        if request.method == "GET" and request.url.path == "/v2/checkout/orders/PP-ORDER-1":
            status = state.get("status", "PAYER_ACTION_REQUIRED")
            links = [{"rel": "payer-action", "href": link}] if status == "PAYER_ACTION_REQUIRED" else []
            return httpx.Response(200, json={"id": "PP-ORDER-1", "status": status, "links": links})
        if request.url.path == "/v2/checkout/orders/nope":
            return httpx.Response(404, json={"name": "RESOURCE_NOT_FOUND"})
        return httpx.Response(404, json={})
    pp = sandbox(handler)
    pp.site_url = "https://shop.test/us"
    return pp


def test_a_sandbox_order_is_approved_through_our_payment_step_first():
    pp = paypal_sandbox({})
    order = pp.create_order(make_cart(), "req-1", "req-1")
    assert order.approve_url == "https://shop.test/us/paypal/pay/PP-ORDER-1"
    assert pp.payer_action_url("PP-ORDER-1") == ("PAYER_ACTION_REQUIRED", "https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-1")


LINKS = {
    "PayPal's own link": ("https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-1", "https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-1"),
    "a link off PayPal": ("https://evil.example/checkoutnow?token=PP-ORDER-1", "https://www.paypal.com/checkoutnow?token=PP-ORDER-1"),
    "a look-alike host": ("https://paypal.com.evil.example/x", "https://www.paypal.com/checkoutnow?token=PP-ORDER-1"),
    "not https": ("http://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-1", "https://www.paypal.com/checkoutnow?token=PP-ORDER-1"),
}


@pytest.mark.parametrize("case", LINKS)
def test_the_payment_step_only_ever_sends_the_buyer_to_paypal(case):
    given, expected = LINKS[case]
    assert paypal_sandbox({}, given).payer_action_url("PP-ORDER-1")[1] == expected


def test_an_order_already_approved_has_no_link_and_an_unknown_one_is_an_error():
    assert paypal_sandbox({"status": "APPROVED"}).payer_action_url("PP-ORDER-1") == ("APPROVED", None)
    with pytest.raises(PayPalError):
        paypal_sandbox({}).payer_action_url("nope")


@pytest.fixture
def paypal_site(client, monkeypatch):
    """The US store paying through a fake PayPal sandbox, with a sandbox buyer configured."""
    import dataclasses

    import app.container
    import app.main
    monkeypatch.setattr(app.main, "settings", dataclasses.replace(
        app.main.settings, paypal_sandbox_buyer_email="buyer@personal.example.com", paypal_sandbox_buyer_password="sandbox-pass"))
    state: dict = {}
    app.container.get_gateway("us").rails["paypal"] = paypal_sandbox(state)
    mandate = client.post("/us/api/mandates", json={"description": "Pantry", "total_max": "120", "per_txn_max": "60",
                                                   "step_up_above": "40", "allowed_categories": ["groceries"]}).json()["mandate_id"]
    order = client.post("/us/api/purchase", json={"mandate_id": mandate, "product_id": "gro-rice-5kg"}).json()
    assert order["approve_url"] == "https://shop.test/us/paypal/pay/PP-ORDER-1"
    return client, state


def test_the_paypal_step_shows_the_sandbox_buyer_then_goes_to_paypal(paypal_site):
    client, _ = paypal_site
    page = client.get("/us/paypal/pay/PP-ORDER-1")
    assert page.status_code == 200 and "$14.99" in page.text
    assert "buyer<wbr>@personal.example.com" in page.text and "sandbox-pass" in page.text
    assert 'href="https://www.sandbox.paypal.com/checkoutnow?token=PP-ORDER-1"' in page.text
    assert "/us/paypal/cancel?token=PP-ORDER-1" in page.text


def test_the_paypal_step_without_a_sandbox_buyer_says_where_to_find_one(paypal_site, monkeypatch):
    import dataclasses

    import app.main
    client, _ = paypal_site
    monkeypatch.setattr(app.main, "settings", dataclasses.replace(app.main.settings, paypal_sandbox_buyer_password=""))
    page = client.get("/us/paypal/pay/PP-ORDER-1")
    assert "personal.example.com" not in page.text and "Sandbox Accounts" in page.text


def test_an_order_approved_at_paypal_is_finished_instead_of_shown_again(paypal_site):
    client, state = paypal_site
    state["status"] = "APPROVED"
    page = client.get("/us/paypal/pay/PP-ORDER-1", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"] == "/us/paypal/return?token=PP-ORDER-1"


def test_a_declined_paypal_order_cannot_be_paid_from_its_step(paypal_site):
    client, _ = paypal_site
    client.get("/us/paypal/cancel?token=PP-ORDER-1")
    page = client.get("/us/paypal/pay/PP-ORDER-1", follow_redirects=False)
    assert page.headers["location"] == "/us/?paypal=denied&order=PP-ORDER-1"


def test_the_paypal_step_is_not_served_by_the_offline_mock(client):
    assert client.get("/us/paypal/pay/MOCK-X").status_code == 404
