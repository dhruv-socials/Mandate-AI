"""The cleanup job (MandateGateway.cleanup): prunes nonces, and sweeps orders whose budget
is held. It releases budget that can no longer become a payment, and never budget for
money that may have moved."""
import sqlite3
import time
import uuid
from datetime import timedelta

import httpx
import pytest

from app.cleanup_job import CleanupJob
from app.gateway import (
    APPROVAL_GRACE,
    MAX_FUTURE_SKEW,
    NONCE_RETENTION,
    OUTCOME_CHECK_DELAY,
    REQUEST_MAX_AGE,
    STUCK_AFTER,
)
from app.ledger import Ledger
from app.models import PurchaseRequest
from tests.conftest import PayPalDouble, event_types, order_of, sandbox, use_saved_wallet


def signed_request(gw, mandate, issued_at) -> str:
    req = PurchaseRequest(mandate_id=mandate, product_id="gro-rice-5kg", quantity=1,
                          nonce=uuid.uuid4().hex, issued_at=issued_at)
    return gw.agent.sign(req.model_dump(mode="json"))


class CrashingPayPal(PayPalDouble):
    """The process dies while talking to PayPal: the order stays `reserved`."""
    mode = "mock"

    def create_order(self, *a, **kw):
        raise RuntimeError("process killed")


def stuck_order(gw, mandate) -> None:
    real, gw.paypal = gw.paypal, CrashingPayPal()
    with pytest.raises(RuntimeError):
        gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal = real
    assert order_of(gw, mandate)["status"] == "reserved"


# ----------------------------------------------------------------------------- nonces (roadmap #21)
def test_nonces_are_pruned_only_after_the_replay_window(gw, mandate, clock):
    jws = signed_request(gw, mandate, clock["now"])
    assert gw.purchase(jws)["status"] == "awaiting_approval"
    gw.purchase(signed_request(gw, mandate, clock["now"]))
    start = clock["now"]

    clock["now"] = start + REQUEST_MAX_AGE - timedelta(seconds=1)  # requests still fresh
    assert gw.cleanup()["nonces_pruned"] == 0
    assert gw.purchase(jws)["rules"] == ["request.replay"]

    clock["now"] = start + NONCE_RETENTION + timedelta(seconds=1)
    gw.purchase(signed_request(gw, mandate, clock["now"]))  # a new, still-live nonce
    assert gw.cleanup()["nonces_pruned"] == 2
    assert gw.ledger.count_nonces() == 1


def test_replay_after_pruning_is_still_rejected_as_stale(gw, mandate, clock):
    """Worst case: the agent's clock is as far ahead as we accept, and the nonce is
    pruned at the earliest possible moment. The replay must still be refused."""
    jws = signed_request(gw, mandate, clock["now"] + MAX_FUTURE_SKEW)
    assert gw.purchase(jws)["status"] == "awaiting_approval"

    clock["now"] += NONCE_RETENTION + timedelta(microseconds=1)
    assert gw.cleanup()["nonces_pruned"] == 1
    again = gw.purchase(jws)
    assert again["status"] == "denied" and again["rules"] == ["request.stale"]
    assert len(gw.ledger.list_orders(mandate)) == 1  # no second order


def test_cleanup_job_runs_in_background_and_survives_errors(gw):
    off = CleanupJob(lambda: gw, interval_seconds=0)
    off.start()
    assert off._thread is None  # 0 = off
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return gw

    job = CleanupJob(flaky, interval_seconds=0.01)
    assert job.run_once() is None  # error logged, not raised
    job.start()
    try:
        for _ in range(200):
            if len(calls) >= 3:
                break
            time.sleep(0.01)
    finally:
        job.stop()
    assert len(calls) >= 3  # kept running after the failure


# ----------------------------------------------------------------------------- stuck reservations
def test_stuck_reservation_expires_and_frees_budget(gw, mandate, clock):
    stuck_order(gw, mandate)
    start = clock["now"]

    assert gw.cleanup(start + STUCK_AFTER - timedelta(seconds=1))["orders_expired"] == 0
    assert gw.budget(mandate)["committed"] == "14.99"  # might still be in flight

    assert gw.cleanup(start + STUCK_AFTER + timedelta(seconds=1))["orders_expired"] == 1
    assert order_of(gw, mandate)["status"] == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"
    assert "order.expired" in event_types(gw, mandate)
    assert gw.ledger.verify_chain()["valid"]


def test_stuck_normal_order_expires_even_if_a_wallet_was_saved_later(gw, mandate, clock):
    gw.vault_enabled = True  # wallet allowed, but not saved yet: this purchase can't use it
    stuck_order(gw, mandate)
    gw.ledger.set_vault_id(mandate, "VAULT-1")  # saved afterwards by another order
    assert gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(seconds=1))["orders_expired"] == 1
    assert gw.budget(mandate)["committed"] == "0.00"


def test_stuck_saved_wallet_payment_stays_held(gw, mandate, clock):
    """The crash may have come after PayPal charged the saved wallet. Decided from what the
    purchase did, not from current settings."""
    use_saved_wallet(gw, mandate)
    stuck_order(gw, mandate)
    gw.vault_enabled = False  # e.g. the sweeping process runs with another config

    assert gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(seconds=1))["outcomes_held"] == 1
    assert order_of(gw, mandate)["status"] == "outcome_unknown"
    # No PayPal order id to ask about, and re-sending could charge: it waits, held.
    later = gw.cleanup(clock["now"] + timedelta(days=7))
    assert later["outcomes_resolved"] == 0 and later["orders_expired"] == 0
    assert gw.budget(mandate)["committed"] == "14.99"


# ----------------------------------------------------------------------------- unapproved orders
@pytest.mark.parametrize("offset, result, status, committed", [
    (timedelta(minutes=-1), "captured", "captured", "14.99"),
    (timedelta(minutes=1), "denied", "expired", "0.00"),
], ids=["inside window", "late"])
def test_approval_window(gw, mandate, clock, offset, result, status, committed):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    clock["now"] += gw.approval_timeout + offset
    gw.paypal.approve(r["order_id"])
    assert gw.complete_approval(r["order_id"])["status"] == result
    assert order_of(gw, mandate)["status"] == status
    assert gw.budget(mandate)["committed"] == committed
    assert (gw.paypal.get_order(r["order_id"])["status"] == "COMPLETED") == (result == "captured")


def test_sweeper_expires_unapproved_order_after_grace(gw, mandate, clock):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    deadline = clock["now"] + gw.approval_timeout

    assert gw.cleanup(deadline + APPROVAL_GRACE - timedelta(seconds=1))["orders_expired"] == 0
    assert gw.cleanup(deadline + APPROVAL_GRACE + timedelta(seconds=1))["orders_expired"] == 1
    assert order_of(gw, mandate)["status"] == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"


# ----------------------------------------------------------------------------- asking PayPal about unclear payments
def unclear(gw, mandate, start: str, lookup) -> None:
    """Put the order in `start` (outcome_unknown: a saved-wallet capture got no answer;
    capturing: a normal capture got no answer). `lookup` answers GET /orders/{id}."""
    first_status = "APPROVED" if start == "outcome_unknown" else "PAYER_ACTION_REQUIRED"

    def handler(request):
        if request.method == "GET":
            return lookup(request)
        if request.url.path.endswith("/capture"):
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": first_status})

    if start == "outcome_unknown":
        use_saved_wallet(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    if start == "capturing":
        gw.complete_approval("PP-ORDER-1")
    assert order_of(gw, mandate)["status"] == start


def paypal_order(status: str):
    body = {"id": "PP-ORDER-1", "status": status}
    if status == "COMPLETED":
        body["purchase_units"] = [{"payments": {"captures": [{"id": "PP-CAP-1"}]}}]
    return lambda request: httpx.Response(200, json=body)


def paypal_times_out(request):
    raise httpx.ReadTimeout("no answer", request=request)


# start state, PayPal's answer -> end state, committed budget. Only a clear answer moves it.
LOOKUPS = {
    "unclear payment, PayPal: captured": ("outcome_unknown", paypal_order("COMPLETED"), "captured", "14.99"),
    "unclear payment, PayPal: not captured": ("outcome_unknown", paypal_order("APPROVED"), "failed", "0.00"),
    "unclear payment, PayPal: 404": ("outcome_unknown", lambda r: httpx.Response(404, json={}), "outcome_unknown", "14.99"),
    "unclear payment, PayPal: no answer": ("outcome_unknown", paypal_times_out, "outcome_unknown", "14.99"),
    "unclear payment, PayPal: unknown status": ("outcome_unknown", paypal_order("SOMETHING_NEW"), "outcome_unknown", "14.99"),
    "unclear capture, PayPal: captured": ("capturing", paypal_order("COMPLETED"), "captured", "14.99"),
    "unclear capture, PayPal: not captured": ("capturing", paypal_order("APPROVED"), "awaiting_approval", "14.99"),
}


@pytest.mark.parametrize("case", LOOKUPS)
def test_sweeper_asks_paypal_about_unclear_payments(gw, mandate, clock, case):
    start, lookup, end, committed = LOOKUPS[case]
    unclear(gw, mandate, start, lookup)
    result = gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))
    order = order_of(gw, mandate)
    assert order["status"] == end
    assert gw.budget(mandate)["committed"] == committed
    assert result["outcomes_resolved"] == (end != start)
    if end == "captured":
        assert order["capture_id"] == "PP-CAP-1" and "payment.outcome_resolved" in event_types(gw, mandate)


def test_unclear_payment_waits_from_when_it_became_unclear(gw, mandate, clock):
    """PayPal calls took long, so the order is old by the time it becomes unclear. The wait
    before asking PayPal must start then, not at the purchase."""
    lookups = []

    def handler(request):
        if request.method == "GET":
            lookups.append(1)
            return httpx.Response(200, json={"id": "PP-ORDER-1", "status": "APPROVED"})
        if request.url.path.endswith("/capture"):
            clock["now"] += OUTCOME_CHECK_DELAY  # slow, then no answer
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "APPROVED"})

    use_saved_wallet(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert order_of(gw, mandate)["status"] == "outcome_unknown"

    gw.cleanup(clock["now"] + timedelta(seconds=1))
    assert lookups == [] and gw.budget(mandate)["committed"] == "14.99"
    gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))
    assert lookups == [1]


# ----------------------------------------------------------------------------- races
def test_sweeper_never_overwrites_a_newer_state(gw, mandate, clock, monkeypatch):
    """The sweeper read the order as awaiting approval, then the capture landed first."""
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    stale_view = gw.ledger.orders_in_status(("awaiting_approval",))
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])

    monkeypatch.setattr(gw.ledger, "orders_in_status", lambda statuses: stale_view)
    assert gw.cleanup(clock["now"] + timedelta(days=1))["orders_expired"] == 0
    assert order_of(gw, mandate)["status"] == "captured"
    assert gw.budget(mandate)["captured"] == "14.99"


def test_purchase_that_outlives_its_reservation_is_not_revived(gw, mandate, clock):
    """The process stalls mid-call (laptop asleep), another process sweeps the order,
    then PayPal's answer finally arrives. The freed budget must not be counted twice."""
    mock = gw.paypal

    class SlowPayPal(PayPalDouble):
        mode = "mock"

        def create_order(self, *a, **kw):
            gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(minutes=1))  # the other process
            return mock.create_order(*a, **kw)

    gw.paypal = SlowPayPal()
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error" and r["rules"] == ["order.expired"]
    assert order_of(gw, mandate)["status"] == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"


def test_cancel_cannot_overwrite_a_capture(gw, mandate, monkeypatch):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    stale = gw.ledger.get_order(r["order_id"])  # cancel reads "awaiting_approval"...
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])  # ...then the capture lands
    monkeypatch.setattr(gw.ledger, "get_order", lambda _id: stale)
    gw.cancel(r["order_id"])
    monkeypatch.undo()
    assert order_of(gw, mandate)["status"] == "captured"
    assert gw.budget(mandate)["committed"] == "14.99"


def test_budget_stays_held_while_capture_is_in_flight(gw, mandate, clock):
    mock = gw.paypal
    during = {}

    class SlowCapture(PayPalDouble):
        mode = "mock"

        def capture(self, order_id, request_id):
            # Another process sweeps (long after the deadline) and the user hits cancel.
            during["swept"] = gw.cleanup(clock["now"] + gw.approval_timeout + APPROVAL_GRACE + timedelta(hours=1))
            gw.cancel(order_id)
            during["committed"] = gw.budget(mandate)["committed"]
            return mock.capture(order_id, request_id)

    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    mock.approve(r["order_id"])
    gw.paypal = SlowCapture()
    assert gw.complete_approval(r["order_id"])["status"] == "captured"
    assert during["swept"]["orders_expired"] == 0 and during["committed"] == "14.99"
    assert order_of(gw, mandate)["status"] == "captured"


# ----------------------------------------------------------------------------- schema migration
def test_old_database_gets_the_new_column(tmp_path):
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE orders (payment_mandate_id TEXT PRIMARY KEY, mandate_id TEXT NOT NULL, provider_order_id TEXT UNIQUE, "
                "amount TEXT NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL, step_up INTEGER NOT NULL DEFAULT 0, "
                "approve_url TEXT, capture_id TEXT, cart_jws TEXT NOT NULL, request_jws TEXT NOT NULL, decision TEXT NOT NULL, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    old.commit()
    old.close()
    ledger = Ledger(db)
    assert "vault_payment" in {r["name"] for r in ledger._conn.execute("PRAGMA table_info(orders)")}
    Ledger(db)  # opening again is a no-op
