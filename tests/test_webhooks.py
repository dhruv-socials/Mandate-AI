"""PayPal webhooks: the HTTP endpoint and what each event does. Signature verification
itself is in test_paypal.py. Every event either records what really happened at PayPal
or is ignored; nothing unverified changes state."""
import json
from datetime import timedelta

import httpx
import pytest

from app.gateway import WEBHOOK_RETENTION
from app.models import utcnow
from tests.conftest import PayPalDouble, answer, event_types, order_of, refused, sandbox, timeout, use_saved_wallet

HEADERS = {"PAYPAL-AUTH-ALGO": "SHA256withRSA", "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/certs/C",
           "PAYPAL-TRANSMISSION-ID": "tx-1", "PAYPAL-TRANSMISSION-SIG": "sig"}


def event(event_type: str, resource: dict, event_id: str = "WH-1") -> dict:
    return {"id": event_id, "event_type": event_type, "resource": resource}


def capture_completed(pm_id: str, order_id: str | None = None, amount: str = "14.99") -> dict:
    res = {"id": "PP-CAP-9", "status": "COMPLETED", "custom_id": pm_id, "amount": {"currency_code": "USD", "value": amount}}
    if order_id:
        res["supplementary_data"] = {"related_ids": {"order_id": order_id}}
    return event("PAYMENT.CAPTURE.COMPLETED", res)


def pm_id(gw, mandate) -> str:
    return order_of(gw, mandate)["payment_mandate_id"]


def captured_order(gw, mandate) -> str:
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])
    return r["order_id"]


# ----------------------------------------------------------------------------- HTTP endpoint
# How PayPal's verify API answers (None: leave the mock client, which accepts nothing) -> HTTP status.
# 400 = not genuine, 503 = couldn't verify now; PayPal retries every non-2xx for 3 days.
ENDPOINT = {
    "verified": (answer(200, json={"verification_status": "SUCCESS"}), b"", 200),
    "forged": (answer(200, json={"verification_status": "FAILURE"}), b"", 400),
    "PayPal unreachable": (refused, b"", 503),
    "mock mode": (None, b"", 400),
    "too large": (None, b"x" * 300_000, 413),
}


@pytest.mark.parametrize("case", ENDPOINT)
def test_webhook_endpoint(client, case):
    import app.container
    verify, body, code = ENDPOINT[case]
    gw = app.container.get_gateway()
    if verify:
        gw.paypal = sandbox(verify, webhook_id="WH-ID-1")
    body = body or json.dumps(event("SOMETHING.ELSE", {})).encode()
    headers = {**HEADERS, "PAYPAL-TRANSMISSION-TIME": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")}
    r = client.post("/paypal/webhook", content=body, headers=headers)
    assert r.status_code == code
    assert gw.ledger.webhook_seen("WH-1") is (code == 200)  # only verified events are applied


# ----------------------------------------------------------------------------- capture completed
def test_capture_webhook_resolves_unclear_payment_without_paypal_id(gw, mandate):
    """The case the sweeper can't solve: the saved-wallet create itself got no answer."""
    use_saved_wallet(gw, mandate)
    gw.paypal = sandbox(timeout)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    order = order_of(gw, mandate)
    assert order["status"] == "outcome_unknown" and order["provider_order_id"] is None

    gw.handle_webhook(capture_completed(order["payment_mandate_id"], order_id="PP-ORDER-7"))
    order = order_of(gw, mandate)
    assert order["status"] == "captured" and order["capture_id"] == "PP-CAP-9"
    assert order["provider_order_id"] == "PP-ORDER-7"
    assert gw.budget(mandate)["captured"] == "14.99"
    assert gw.ledger.verify_chain()["valid"]


def test_capture_webhook_for_already_captured_order_changes_nothing(gw, mandate):
    captured_order(gw, mandate)
    before = len(event_types(gw, mandate))
    assert gw.handle_webhook(capture_completed(pm_id(gw, mandate)))["action"] == "none"
    assert len(event_types(gw, mandate)) == before


def test_capture_after_budget_was_released_is_recorded_loudly(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.cancel(r["order_id"])
    assert gw.budget(mandate)["committed"] == "0.00"
    gw.handle_webhook(capture_completed(pm_id(gw, mandate)))
    assert order_of(gw, mandate)["status"] == "captured"
    assert gw.budget(mandate)["committed"] == "14.99"  # money moved, so it counts again
    assert "payment.capture_after_release" in event_types(gw, mandate)


def test_amount_mismatch_is_flagged(gw, mandate):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.handle_webhook(capture_completed(pm_id(gw, mandate), amount="99.00"))
    [ev] = [e for e in gw.ledger.events(mandate) if e["type"] == "payment.captured"]
    assert ev["payload"]["amount_mismatch"] is True


# ----------------------------------------------------------------------------- delivery handling
def test_duplicate_delivery_is_ignored(gw, mandate):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.handle_webhook(capture_completed(pm_id(gw, mandate)))["action"] == "recorded_capture"
    before = len(event_types(gw, mandate))
    assert gw.handle_webhook(capture_completed(pm_id(gw, mandate)))["action"] == "duplicate"
    assert len(event_types(gw, mandate)) == before


def test_event_that_fails_mid_handling_is_retried(gw, mandate, monkeypatch):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    monkeypatch.setattr(gw.ledger, "update_order", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked")))
    with pytest.raises(RuntimeError):
        gw.handle_webhook(capture_completed(pm_id(gw, mandate)))
    monkeypatch.undo()
    assert gw.handle_webhook(capture_completed(pm_id(gw, mandate)))["action"] == "recorded_capture"  # PayPal's retry


def test_old_webhook_ids_are_pruned(gw, clock):
    gw.handle_webhook(event("SOMETHING.ELSE", {}))
    assert gw.cleanup(clock["now"] + WEBHOOK_RETENTION - timedelta(hours=1))["webhooks_pruned"] == 0
    assert gw.cleanup(clock["now"] + WEBHOOK_RETENTION + timedelta(hours=1))["webhooks_pruned"] == 1


@pytest.mark.parametrize("evt", [
    None, [], {"event_type": "PAYMENT.CAPTURE.COMPLETED"}, {"id": 5},
    event("PAYMENT.CAPTURE.COMPLETED", {"custom_id": 123, "supplementary_data": "x", "links": "y"}),
    {"id": "WH-1", "event_type": "PAYMENT.CAPTURE.COMPLETED", "resource": "not a dict"},
    event("CHECKOUT.ORDER.APPROVED", {"id": ["x"]}),
    event("PAYMENT.CAPTURE.REFUNDED", {"links": [None, {"rel": "up", "href": 7}]}),
    event("PAYMENT.CAPTURE.COMPLETED", {"custom_id": "nope", "amount": {"value": "abc"}}),
])
def test_odd_events_are_ignored_safely(gw, mandate, evt):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.handle_webhook(evt)["action"] in ("ignored", "none")
    assert order_of(gw, mandate)["status"] == "awaiting_approval"


# ----------------------------------------------------------------------------- order approved
def test_approval_webhook_captures_when_buyer_never_came_back(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal.approve(r["order_id"])  # buyer approved, then closed the browser
    result = gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"], "status": "APPROVED"}))
    assert result["result"]["status"] == "captured"
    assert gw.budget(mandate)["captured"] == "14.99"


def test_approval_webhook_respects_revocation(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal.approve(r["order_id"])
    gw.revoke_mandate(mandate)
    assert gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"]}))["result"]["status"] == "denied"
    assert gw.paypal.get_order(r["order_id"])["status"] != "COMPLETED"


class NoCapture(PayPalDouble):
    mode = "mock"

    def capture(self, *a):
        raise AssertionError("a capture was started")


@pytest.mark.parametrize("status", ["cancelled", "capturing"])
def test_approval_webhook_leaves_orders_not_waiting_alone(gw, mandate, status):
    """`capturing`: a capture (usually the buyer's return URL) is already running."""
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.ledger.update_order(pm_id(gw, mandate), status=status)
    gw.paypal = NoCapture()
    before = len(event_types(gw, mandate))
    assert gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"]}))["action"] == "none"
    assert len(event_types(gw, mandate)) == before


# ----------------------------------------------------------------------------- denied / refunded
# start status (+ the capture id we recorded), PayPal denies capture -> end status, committed
DENIALS = {
    "unclear payment never happened": ("outcome_unknown", None, "CAP-1", "failed", "0.00"),
    "unclear capture: buyer can pay again": ("capturing", None, "CAP-1", "awaiting_approval", "14.99"),
    "our pending capture was denied": ("captured", "CAP-OURS", "CAP-OURS", "failed", "0.00"),
    "some other capture was denied": ("captured", "CAP-OURS", "CAP-OTHER", "captured", "14.99"),
}


@pytest.mark.parametrize("case", DENIALS)
def test_capture_denied(gw, mandate, case):
    start, ours, denied, end, committed = DENIALS[case]
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.ledger.update_order(pm_id(gw, mandate), status=start, capture_id=ours)
    gw.handle_webhook(event("PAYMENT.CAPTURE.DENIED", {"id": denied, "custom_id": pm_id(gw, mandate), "status": "DECLINED"}))
    assert order_of(gw, mandate)["status"] == end
    assert gw.budget(mandate)["committed"] == committed


def test_refund_is_audited_and_budget_stays_counted(gw, mandate):
    order_id = captured_order(gw, mandate)
    capture_id = gw.ledger.get_order(order_id)["capture_id"]
    refund = {"id": "REF-1", "status": "COMPLETED", "amount": {"value": "14.99"},
              "links": [{"rel": "up", "href": f"https://api.sandbox.paypal.com/v2/payments/captures/{capture_id}"}]}
    assert gw.handle_webhook(event("PAYMENT.CAPTURE.REFUNDED", refund))["event"] == "payment.refunded"
    assert "payment.refunded" in event_types(gw, mandate)
    assert order_of(gw, mandate)["status"] == "captured"
    assert gw.budget(mandate)["committed"] == "14.99"


# ----------------------------------------------------------------------------- races with the other paths
def test_purchase_does_not_overwrite_a_capture_the_webhook_recorded(gw, mandate):
    """The saved-wallet create hangs; PayPal charges and the webhook records it; then the
    create times out. The order must stay captured, not fall back to outcome_unknown."""
    def handler(request):
        if not gw.ledger.webhook_seen("WH-1"):
            gw.handle_webhook(capture_completed(pm_id(gw, mandate), order_id="PP-ORDER-7"))
        raise httpx.ReadTimeout("no answer", request=request)

    use_saved_wallet(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    order = order_of(gw, mandate)
    assert order["status"] == "captured" and order["provider_order_id"] == "PP-ORDER-7"


def test_return_url_racing_the_webhook_is_not_told_denied(gw, mandate):
    mock = gw.paypal
    seen = {}

    class SlowCapture(PayPalDouble):
        mode = "mock"

        def capture(self, order_id, request_id):
            seen["return_url"] = gw.complete_approval(order_id)  # buyer lands while the webhook captures
            return mock.capture(order_id, request_id)

    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    mock.approve(r["order_id"])
    gw.paypal = SlowCapture()
    result = gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"]}))
    assert seen["return_url"]["status"] == "processing"
    assert result["result"]["status"] == "captured"
    assert "payment.capture_refused" not in event_types(gw, mandate)


def test_losing_the_capture_claim_reports_progress_not_denial(gw, mandate, monkeypatch):
    """Webhook and return URL both read 'awaiting_approval'; the webhook claims first."""
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    stale = gw.ledger.get_order(r["order_id"])
    gw.ledger.update_order(stale["payment_mandate_id"], status="capturing")  # the other caller's claim
    monkeypatch.setattr(gw.ledger, "get_order", lambda _id: stale)
    result = gw.complete_approval(r["order_id"])
    monkeypatch.undo()
    assert result["status"] == "processing"
    assert "payment.capture_refused" not in event_types(gw, mandate)


def test_capture_recorded_once_when_webhook_lands_mid_capture(gw, mandate):
    mock = gw.paypal

    class WebhookDuringCapture(PayPalDouble):
        mode = "mock"

        def capture(self, order_id, request_id):
            res = mock.capture(order_id, request_id)
            gw.handle_webhook(capture_completed(pm_id(gw, mandate)))
            return res

    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    mock.approve(r["order_id"])
    gw.paypal = WebhookDuringCapture()
    assert gw.complete_approval(r["order_id"])["status"] == "captured"
    assert event_types(gw, mandate).count("payment.captured") == 1
