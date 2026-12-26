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
