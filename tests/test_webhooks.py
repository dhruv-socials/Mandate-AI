"""Roadmap #5: PayPal webhooks. Nothing is trusted until PayPal verifies it, and every
event either records what really happened at PayPal or is ignored."""
import importlib
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.models import utcnow
from app.paypal import MockPayPal, PayPalError
from tests.test_gateway import _timeout, _vault, sandbox

SIGNED = {
    "PAYPAL-AUTH-ALGO": "SHA256withRSA",
    "PAYPAL-CERT-URL": "https://api.sandbox.paypal.com/v1/notifications/certs/CERT-1",
    "PAYPAL-TRANSMISSION-ID": "tx-1",
    "PAYPAL-TRANSMISSION-SIG": "sig",
    "PAYPAL-TRANSMISSION-TIME": utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
}


def event(event_type: str, resource: dict, event_id: str = "WH-1") -> dict:
    return {"id": event_id, "event_type": event_type, "resource": resource}


def capture_completed(pm_id: str, order_id: str | None = None, amount: str = "14.99", event_id: str = "WH-1") -> dict:
    res = {"id": "PP-CAP-9", "status": "COMPLETED", "custom_id": pm_id, "amount": {"currency_code": "USD", "value": amount}}
    if order_id:
        res["supplementary_data"] = {"related_ids": {"order_id": order_id}}
    return event("PAYMENT.CAPTURE.COMPLETED", res, event_id)


def only_order(gw, mandate) -> dict:
    [order] = gw.ledger.list_orders(mandate)
    return order


def events(gw, mandate) -> list[str]:
    return [e["type"] for e in gw.ledger.events(mandate)]


# ----------------------------------------------------------------------------- signature verification
def verifier(status: str = "SUCCESS", seen: list | None = None, fail: Exception | None = None):
    def handler(request):
        if request.url.path == "/v1/notifications/verify-webhook-signature":
            if seen is not None:
                seen.append(request.content)
            if fail:
                raise fail
            return httpx.Response(200, json={"verification_status": status})
        return httpx.Response(404)

    pp = sandbox(handler)
    pp.webhook_id = "WH-ID-1"
    return pp


def test_verification_sends_the_body_exactly_as_received():
    seen: list = []
    body = b'{"id":"WH-1",  "event_type":"X","resource":{"amount":{"value":"1.50"}}}'  # odd spacing kept
    assert verifier(seen=seen).verify_webhook(SIGNED, body) is True
    sent = seen[0].decode()
    assert sent.endswith('"webhook_event": ' + body.decode() + "}")
    meta = json.loads(sent)
    assert meta["webhook_id"] == "WH-ID-1" and meta["transmission_id"] == "tx-1"


def test_verification_failure_is_rejected():
    assert verifier("FAILURE").verify_webhook(SIGNED, b'{"id":"WH-1"}') is False


@pytest.mark.parametrize("headers, body", [
    pytest.param({k: v for k, v in SIGNED.items() if k != "PAYPAL-TRANSMISSION-SIG"}, b'{"id":"WH-1"}', id="missing signature"),
    pytest.param(SIGNED, b"not json", id="not json"),
    pytest.param(SIGNED, b"[1, 2]", id="not an object"),
    pytest.param(SIGNED, b"\xff\xfe", id="not utf-8"),
])
def test_malformed_deliveries_rejected_without_asking_paypal(headers, body):
    seen: list = []
    assert verifier(seen=seen).verify_webhook(headers, body) is False
    assert seen == []


def test_no_webhook_id_configured_rejects_everything():
    pp = verifier()
    pp.webhook_id = ""
    assert pp.verify_webhook(SIGNED, b'{"id":"WH-1"}') is False


def test_verification_unavailable_raises():
    pp = verifier(fail=httpx.ConnectError("down"))
    with pytest.raises(PayPalError):
        pp.verify_webhook(SIGNED, b'{"id":"WH-1"}')


def test_mock_mode_accepts_no_webhooks():
    assert MockPayPal().verify_webhook(SIGNED, b'{"id":"WH-1"}') is False


# ----------------------------------------------------------------------------- HTTP endpoint
@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAYPAL_MODE", "mock")
    import app.config, app.container, app.main
    importlib.reload(app.config)
    importlib.reload(app.container)
    importlib.reload(app.main)
    return TestClient(app.main.app), app.container.get_gateway()


def test_endpoint_rejects_unverified_events(server):
    client, gw = server
    gw.paypal = verifier("FAILURE")
    r = client.post("/paypal/webhook", content=json.dumps(capture_completed("pm")), headers=SIGNED)
    assert r.status_code == 400
    assert gw.ledger.webhook_seen("WH-1") is False


def test_endpoint_asks_paypal_to_retry_when_it_cannot_verify(server):
    client, gw = server
    gw.paypal = verifier(fail=httpx.ConnectError("down"))
    r = client.post("/paypal/webhook", content=json.dumps(capture_completed("pm")), headers=SIGNED)
    assert r.status_code == 503


def test_endpoint_rejects_everything_in_mock_mode(server):
    client, _ = server
    assert client.post("/paypal/webhook", content=b'{"id":"WH-1"}', headers=SIGNED).status_code == 400


def test_endpoint_applies_verified_events(server):
    client, gw = server
    gw.paypal = verifier()
    r = client.post("/paypal/webhook", content=json.dumps(event("SOMETHING.ELSE", {})), headers=SIGNED)
    assert r.status_code == 200 and r.json()["action"] == "ignored"
    assert gw.ledger.webhook_seen("WH-1")


def test_endpoint_refuses_huge_bodies(server):
    client, _ = server
    assert client.post("/paypal/webhook", content=b"x" * 300_000, headers=SIGNED).status_code == 413


# ----------------------------------------------------------------------------- event handling
def test_capture_webhook_resolves_unclear_payment_without_paypal_id(gw, mandate):
    """The case the sweeper can't solve: the saved-wallet create itself got no answer."""
    _vault(gw, mandate)
    gw.paypal = sandbox(_timeout)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    order = only_order(gw, mandate)
    assert order["status"] == "outcome_unknown" and order["paypal_order_id"] is None

    gw.handle_webhook(capture_completed(order["payment_mandate_id"], order_id="PP-ORDER-7"))
    order = only_order(gw, mandate)
    assert order["status"] == "captured" and order["capture_id"] == "PP-CAP-9"
    assert order["paypal_order_id"] == "PP-ORDER-7"
    assert gw.budget(mandate)["captured"] == "14.99"
    assert gw.ledger.verify_chain()["valid"]


def test_capture_webhook_for_already_captured_order_changes_nothing(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])
    before = len(events(gw, mandate))
    result = gw.handle_webhook(capture_completed(only_order(gw, mandate)["payment_mandate_id"]))
    assert result["action"] == "none"
    assert len(events(gw, mandate)) == before


def test_duplicate_delivery_is_ignored(gw, mandate):
    _vault(gw, mandate)
    gw.paypal = sandbox(_timeout)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    pm_id = only_order(gw, mandate)["payment_mandate_id"]
    assert gw.handle_webhook(capture_completed(pm_id))["action"] == "recorded_capture"
    before = len(events(gw, mandate))
    assert gw.handle_webhook(capture_completed(pm_id))["action"] == "duplicate"
    assert len(events(gw, mandate)) == before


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
    result = gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"]}))
    assert result["result"]["status"] == "denied"
    assert gw.paypal.get_order(r["order_id"])["status"] != "COMPLETED"


def test_capture_after_budget_was_released_is_recorded_loudly(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.cancel(r["order_id"])
    assert gw.budget(mandate)["committed"] == "0.00"
    gw.handle_webhook(capture_completed(only_order(gw, mandate)["payment_mandate_id"]))
    assert only_order(gw, mandate)["status"] == "captured"
    assert gw.budget(mandate)["committed"] == "14.99"  # money moved, so it counts again
    assert "paypal.capture_after_release" in events(gw, mandate)


def test_amount_mismatch_is_flagged(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.handle_webhook(capture_completed(only_order(gw, mandate)["payment_mandate_id"], amount="99.00"))
    [ev] = [e for e in gw.ledger.events(mandate) if e["type"] == "paypal.captured"]
    assert ev["payload"]["amount_mismatch"] is True


@pytest.mark.parametrize("start, ends_as, committed", [("outcome_unknown", "failed", "0.00"),
                                                        ("capturing", "awaiting_approval", "14.99")])
def test_capture_denied(gw, mandate, start, ends_as, committed):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    pm_id = only_order(gw, mandate)["payment_mandate_id"]
    gw.ledger.update_order(pm_id, status=start)
    gw.handle_webhook(event("PAYMENT.CAPTURE.DENIED", {"id": "PP-CAP-1", "custom_id": pm_id, "status": "DECLINED"}))
    assert only_order(gw, mandate)["status"] == ends_as
    assert gw.budget(mandate)["committed"] == committed


def test_capture_denied_does_not_touch_settled_orders(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])
    pm_id = only_order(gw, mandate)["payment_mandate_id"]
    gw.handle_webhook(event("PAYMENT.CAPTURE.DENIED", {"id": "X", "custom_id": pm_id}))
    assert only_order(gw, mandate)["status"] == "captured"


def test_refund_is_audited_and_budget_stays_counted(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal.approve(r["order_id"])
    capture_id = gw.complete_approval(r["order_id"])["capture_id"]
    refund = {"id": "REF-1", "status": "COMPLETED", "amount": {"value": "14.99"},
              "links": [{"rel": "up", "href": f"https://api.sandbox.paypal.com/v2/payments/captures/{capture_id}"}]}
    assert gw.handle_webhook(event("PAYMENT.CAPTURE.REFUNDED", refund))["event"] == "paypal.refunded"
    assert "paypal.refunded" in events(gw, mandate)
    assert only_order(gw, mandate)["status"] == "captured"
    assert gw.budget(mandate)["committed"] == "14.99"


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
    assert only_order(gw, mandate)["status"] == "awaiting_approval"


def test_old_webhook_ids_are_pruned(gw, clock):
    from datetime import timedelta

    from app.gateway import WEBHOOK_RETENTION
    gw.handle_webhook(event("SOMETHING.ELSE", {}))
    assert gw.cleanup(clock["now"] + WEBHOOK_RETENTION - timedelta(hours=1))["webhooks_pruned"] == 0
    assert gw.cleanup(clock["now"] + WEBHOOK_RETENTION + timedelta(hours=1))["webhooks_pruned"] == 1


def test_approval_webhook_for_settled_order_adds_nothing(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.cancel(r["order_id"])
    before = len(events(gw, mandate))
    assert gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"]}))["action"] == "none"
    assert len(events(gw, mandate)) == before


# ----------------------------------------------------------------------------- review findings
from datetime import timedelta  # noqa: E402


@pytest.mark.parametrize("sent", [timedelta(days=5), timedelta(hours=-2)], ids=["too old", "future"])
def test_stale_or_future_transmissions_rejected_without_asking_paypal(sent):
    seen: list = []
    headers = {**SIGNED, "PAYPAL-TRANSMISSION-TIME": (utcnow() - sent).strftime("%Y-%m-%dT%H:%M:%SZ")}
    assert verifier(seen=seen).verify_webhook(headers, b'{"id":"WH-1"}') is False
    assert seen == []


def test_paypal_400_on_verify_means_not_genuine():
    def handler(request):
        return httpx.Response(400, json={"name": "VALIDATION_ERROR"})

    pp = sandbox(handler)
    pp.webhook_id = "WH-ID-1"
    assert pp.verify_webhook(SIGNED, b'{"id":"WH-1"}') is False


def test_purchase_does_not_overwrite_a_capture_the_webhook_recorded(gw, mandate):
    """The saved-wallet create hangs; PayPal charges and the webhook records it; then the
    create times out. The order must stay captured, not fall back to outcome_unknown."""
    def handler(request):
        pm_id = gw.ledger.list_orders(mandate)[0]["payment_mandate_id"]
        if not gw.ledger.webhook_seen("WH-1"):
            gw.handle_webhook(capture_completed(pm_id, order_id="PP-ORDER-7"))
        raise httpx.ReadTimeout("no answer", request=request)

    _vault(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    order = only_order(gw, mandate)
    assert order["status"] == "captured" and order["paypal_order_id"] == "PP-ORDER-7"


def test_return_url_racing_the_webhook_is_not_told_denied(gw, mandate):
    mock = gw.paypal
    seen = {}

    class SlowCapture:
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
    assert "paypal.capture_refused" not in events(gw, mandate)


def test_approval_webhook_never_starts_a_second_capture(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.ledger.update_order(only_order(gw, mandate)["payment_mandate_id"], status="capturing")

    class NoCapture:
        mode = "mock"

        def capture(self, *a):
            raise AssertionError("second capture started")

    gw.paypal = NoCapture()
    assert gw.handle_webhook(event("CHECKOUT.ORDER.APPROVED", {"id": r["order_id"]}))["action"] == "none"


def test_capture_recorded_once_when_webhook_lands_mid_capture(gw, mandate):
    mock = gw.paypal

    class WebhookDuringCapture:
        mode = "mock"

        def capture(self, order_id, request_id):
            res = mock.capture(order_id, request_id)
            pm_id = only_order(gw, mandate)["payment_mandate_id"]
            gw.handle_webhook(capture_completed(pm_id))
            return res

    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    mock.approve(r["order_id"])
    gw.paypal = WebhookDuringCapture()
    assert gw.complete_approval(r["order_id"])["status"] == "captured"
    assert events(gw, mandate).count("paypal.captured") == 1


@pytest.mark.parametrize("denied_id, ends_as, committed", [("CAP-OURS", "failed", "0.00"), ("CAP-OTHER", "captured", "14.99")])
def test_capture_denied_after_pending_capture(gw, mandate, denied_id, ends_as, committed):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    pm_id = only_order(gw, mandate)["payment_mandate_id"]
    gw.ledger.update_order(pm_id, status="captured", capture_id="CAP-OURS")  # recorded while PENDING
    gw.handle_webhook(event("PAYMENT.CAPTURE.DENIED", {"id": denied_id, "custom_id": pm_id, "status": "DECLINED"}))
    assert only_order(gw, mandate)["status"] == ends_as
    assert gw.budget(mandate)["committed"] == committed


def test_event_that_fails_mid_handling_is_retried(gw, mandate, monkeypatch):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    pm_id = only_order(gw, mandate)["payment_mandate_id"]
    monkeypatch.setattr(gw.ledger, "update_order", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db locked")))
    with pytest.raises(RuntimeError):
        gw.handle_webhook(capture_completed(pm_id))
    monkeypatch.undo()
    assert gw.handle_webhook(capture_completed(pm_id))["action"] == "recorded_capture"  # PayPal's retry


def test_losing_the_capture_claim_reports_progress_not_denial(gw, mandate, monkeypatch):
    """Webhook and return URL both read 'awaiting_approval'; the webhook claims first."""
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    stale = gw.ledger.get_order(r["order_id"])
    gw.ledger.update_order(stale["payment_mandate_id"], status="capturing")  # the other caller's claim
    monkeypatch.setattr(gw.ledger, "get_order", lambda _id: stale)
    result = gw.complete_approval(r["order_id"])
    monkeypatch.undo()
    assert result["status"] == "processing"
    assert "paypal.capture_refused" not in events(gw, mandate)
