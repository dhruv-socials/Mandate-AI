"""Roadmap #4: the sweeper releases budget that can no longer become a payment, and
never releases budget for money that may have moved."""
from datetime import timedelta

import httpx
import pytest

from app.gateway import APPROVAL_GRACE, OUTCOME_CHECK_DELAY, STUCK_AFTER
from tests.test_gateway import _vault, sandbox


class CrashingPayPal:
    """The process dies while talking to PayPal: the order stays `reserved`."""
    mode = "mock"

    def create_order(self, *a, **kw):
        raise RuntimeError("process killed")


def stuck_order(gw, mandate) -> None:
    real, gw.paypal = gw.paypal, CrashingPayPal()
    with pytest.raises(RuntimeError):
        gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.paypal = real
    assert gw.ledger.list_orders(mandate)[0]["status"] == "reserved"


def status(gw, mandate) -> str:
    return gw.ledger.list_orders(mandate)[0]["status"]


def events(gw, mandate) -> list[str]:
    return [e["type"] for e in gw.ledger.events(mandate)]


# ----------------------------------------------------------------------------- stuck reservations
def test_stuck_reservation_expires_and_frees_budget(gw, mandate, clock):
    stuck_order(gw, mandate)
    start = clock["now"]

    assert gw.cleanup(start + STUCK_AFTER - timedelta(seconds=1))["orders_expired"] == 0
    assert gw.budget(mandate)["committed"] == "14.99"  # might still be in flight

    assert gw.cleanup(start + STUCK_AFTER + timedelta(seconds=1))["orders_expired"] == 1
    assert status(gw, mandate) == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"
    assert "order.expired" in events(gw, mandate)
    assert gw.ledger.verify_chain()["valid"]


def test_stuck_saved_wallet_reservation_stays_held(gw, mandate, clock):
    """The crash may have come after PayPal charged the saved wallet."""
    _vault(gw, mandate)
    stuck_order(gw, mandate)

    result = gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(seconds=1))
    assert result["outcomes_held"] == 1
    assert status(gw, mandate) == "outcome_unknown"
    assert gw.budget(mandate)["committed"] == "14.99"

    # No PayPal order id to ask about, and re-sending could charge: it waits, held.
    later = gw.cleanup(clock["now"] + timedelta(days=7))
    assert later["outcomes_resolved"] == 0 and later["orders_expired"] == 0
    assert gw.budget(mandate)["committed"] == "14.99"


# ----------------------------------------------------------------------------- unapproved orders
def test_approval_inside_window_still_captures(gw, mandate, clock):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    clock["now"] += gw.approval_timeout - timedelta(minutes=1)
    gw.paypal.approve(r["order_id"])
    assert gw.complete_approval(r["order_id"])["status"] == "captured"


def test_late_approval_is_refused_and_nothing_is_charged(gw, mandate, clock):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    clock["now"] += gw.approval_timeout + timedelta(minutes=1)
    gw.paypal.approve(r["order_id"])
    done = gw.complete_approval(r["order_id"])
    assert done["status"] == "denied" and done["rules"] == ["order.not_payable"]
    assert status(gw, mandate) == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"
    assert gw.paypal.get_order(r["order_id"])["status"] != "COMPLETED"


def test_sweeper_expires_unapproved_order_after_grace(gw, mandate, clock):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    deadline = clock["now"] + gw.approval_timeout

    assert gw.cleanup(deadline + APPROVAL_GRACE - timedelta(seconds=1))["orders_expired"] == 0
    assert gw.cleanup(deadline + APPROVAL_GRACE + timedelta(seconds=1))["orders_expired"] == 1
    assert status(gw, mandate) == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"


def test_sweeper_never_overwrites_a_newer_state(gw, mandate, clock, monkeypatch):
    """The sweeper read the order as awaiting approval, then the capture landed first."""
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    stale_view = gw.ledger.orders_in_status(("awaiting_approval",))
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])

    monkeypatch.setattr(gw.ledger, "orders_in_status", lambda statuses: stale_view)
    assert gw.cleanup(clock["now"] + timedelta(days=1))["orders_expired"] == 0
    assert status(gw, mandate) == "captured"
    assert gw.budget(mandate)["captured"] == "14.99"


def test_purchase_that_outlives_its_reservation_is_not_revived(gw, mandate, clock):
    """The process stalls mid-call (laptop asleep), another process sweeps the order,
    then PayPal's answer finally arrives. The freed budget must not be counted twice."""
    mock = gw.paypal

    class SlowPayPal:
        mode = "mock"

        def create_order(self, *a, **kw):
            gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(minutes=1))  # the other process
            return mock.create_order(*a, **kw)

    gw.paypal = SlowPayPal()
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error" and r["rules"] == ["order.expired"]
    assert status(gw, mandate) == "expired"
    assert gw.budget(mandate)["committed"] == "0.00"


# ----------------------------------------------------------------------------- unclear saved-wallet payments
@pytest.fixture
def unknown_outcome(gw, mandate):
    """A saved-wallet order PayPal created, whose capture got no reliable answer.
    Returns a dict whose "lookup" entry decides how PayPal answers GET /orders/{id}."""
    paypal = {"lookup": None, "lookups": 0}

    def handler(request):
        if request.method == "GET":
            paypal["lookups"] += 1
            return paypal["lookup"](request)
        if request.url.path.endswith("/capture"):
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "APPROVED"})

    _vault(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert status(gw, mandate) == "outcome_unknown"
    return paypal


def _completed(request):
    return httpx.Response(200, json={"id": "PP-ORDER-1", "status": "COMPLETED",
                                     "purchase_units": [{"payments": {"captures": [{"id": "PP-CAP-1"}]}}]})


def test_unclear_payment_found_captured(gw, mandate, clock, unknown_outcome):
    unknown_outcome["lookup"] = _completed
    result = gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))
    assert result["outcomes_resolved"] == 1
    order = gw.ledger.get_order("PP-ORDER-1")
    assert order["status"] == "captured" and order["capture_id"] == "PP-CAP-1"
    assert gw.budget(mandate)["captured"] == "14.99"
    assert "paypal.outcome_resolved" in events(gw, mandate)


def test_unclear_payment_found_not_captured_frees_budget(gw, mandate, clock, unknown_outcome):
    unknown_outcome["lookup"] = lambda r: httpx.Response(200, json={"id": "PP-ORDER-1", "status": "APPROVED"})
    assert gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))["outcomes_resolved"] == 1
    assert status(gw, mandate) == "failed"
    assert gw.budget(mandate)["committed"] == "0.00"


@pytest.mark.parametrize("answer", [
    pytest.param(lambda r: httpx.Response(404, json={"name": "RESOURCE_NOT_FOUND"}), id="404"),
    pytest.param(lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("no answer", request=r)), id="timeout"),
    pytest.param(lambda r: httpx.Response(200, json={"id": "PP-ORDER-1", "status": "SOMETHING_NEW"}), id="unknown status"),
])
def test_unclear_payment_stays_held_when_paypal_cannot_say(gw, mandate, clock, unknown_outcome, answer):
    unknown_outcome["lookup"] = answer
    gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))
    assert status(gw, mandate) == "outcome_unknown"
    assert gw.budget(mandate)["committed"] == "14.99"


def test_unclear_payment_not_checked_too_early(gw, mandate, clock, unknown_outcome):
    unknown_outcome["lookup"] = _completed
    gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY - timedelta(seconds=1))
    assert unknown_outcome["lookups"] == 0


def test_return_url_cannot_release_an_unclear_payment(gw, mandate, unknown_outcome):
    """Hitting /paypal/return for this order used to mark it cancelled, freeing budget
    for money PayPal may have taken."""
    r = gw.complete_approval("PP-ORDER-1")
    assert r["status"] == "denied"
    assert status(gw, mandate) == "outcome_unknown"
    assert gw.budget(mandate)["committed"] == "14.99"
    gw.cancel("PP-ORDER-1")
    assert gw.budget(mandate)["committed"] == "14.99"


# ----------------------------------------------------------------------------- review findings
def test_unclear_payment_waits_from_when_it_became_unclear(gw, mandate, clock):
    """PayPal calls took minutes, so the order is old by the time it becomes unclear.
    The wait before asking PayPal must start then, not at the purchase."""
    lookups = []

    def handler(request):
        if request.method == "GET":
            lookups.append(1)
            return httpx.Response(200, json={"id": "PP-ORDER-1", "status": "APPROVED"})
        if request.url.path.endswith("/capture"):
            clock["now"] += OUTCOME_CHECK_DELAY  # slow, then no answer
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "APPROVED"})

    _vault(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert status(gw, mandate) == "outcome_unknown"

    gw.cleanup(clock["now"] + timedelta(seconds=1))
    assert lookups == [] and gw.budget(mandate)["committed"] == "14.99"
    gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))
    assert lookups == [1]


def test_cancel_cannot_overwrite_a_capture(gw, mandate, monkeypatch):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    stale = gw.ledger.get_order(r["order_id"])  # cancel reads "awaiting_approval"...
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])  # ...then the capture lands
    monkeypatch.setattr(gw.ledger, "get_order", lambda _id: stale)
    gw.cancel(r["order_id"])
    monkeypatch.undo()
    assert status(gw, mandate) == "captured"
    assert gw.budget(mandate)["committed"] == "14.99"


def test_budget_stays_held_while_capture_is_in_flight(gw, mandate, clock):
    mock = gw.paypal
    during = {}

    class SlowCapture:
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
    assert status(gw, mandate) == "captured"


def test_definite_capture_failure_goes_back_to_waiting(gw, mandate):
    def handler(request):
        if request.url.path.endswith("/capture"):
            return httpx.Response(422, json={"name": "ORDER_NOT_APPROVED"})
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "PAYER_ACTION_REQUIRED"})

    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.complete_approval("PP-ORDER-1")["status"] == "error"
    assert status(gw, mandate) == "awaiting_approval"  # PayPal refused, so nothing moved


@pytest.mark.parametrize("paypal_says, ends_as", [("COMPLETED", "captured"), ("APPROVED", "awaiting_approval")])
def test_sweeper_resolves_an_unclear_capture(gw, mandate, clock, paypal_says, ends_as):
    def handler(request):
        if request.method == "GET":
            body = {"id": "PP-ORDER-1", "status": paypal_says}
            if paypal_says == "COMPLETED":
                body["purchase_units"] = [{"payments": {"captures": [{"id": "PP-CAP-1"}]}}]
            return httpx.Response(200, json=body)
        if request.url.path.endswith("/capture"):
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "PAYER_ACTION_REQUIRED"})

    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    gw.complete_approval("PP-ORDER-1")
    assert status(gw, mandate) == "capturing"
    assert gw.cleanup(clock["now"] + OUTCOME_CHECK_DELAY + timedelta(seconds=1))["outcomes_resolved"] == 1
    assert status(gw, mandate) == ends_as
    assert gw.budget(mandate)["committed"] == "14.99"  # either way still counted (paid, or payable)


def test_stuck_normal_order_expires_even_if_a_wallet_was_saved_later(gw, mandate, clock):
    gw.vault_enabled = True  # wallet allowed, but not saved yet: this purchase can't use it
    stuck_order(gw, mandate)
    gw.ledger.set_vault_id(mandate, "VAULT-1")  # saved afterwards by another order
    assert gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(seconds=1))["orders_expired"] == 1
    assert gw.budget(mandate)["committed"] == "0.00"


def test_stuck_wallet_payment_held_even_if_wallets_are_now_off(gw, mandate, clock):
    _vault(gw, mandate)
    stuck_order(gw, mandate)
    gw.vault_enabled = False  # e.g. the sweeping process runs with another config
    assert gw.cleanup(clock["now"] + STUCK_AFTER + timedelta(seconds=1))["outcomes_held"] == 1
    assert gw.budget(mandate)["committed"] == "14.99"


def test_old_database_gets_the_new_column(tmp_path):
    import sqlite3

    from app.ledger import Ledger
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE orders (payment_mandate_id TEXT PRIMARY KEY, mandate_id TEXT NOT NULL, paypal_order_id TEXT UNIQUE, "
                "amount TEXT NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL, step_up INTEGER NOT NULL DEFAULT 0, "
                "approve_url TEXT, capture_id TEXT, cart_jws TEXT NOT NULL, request_jws TEXT NOT NULL, decision TEXT NOT NULL, "
                "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)")
    old.commit()
    old.close()
    ledger = Ledger(db)
    cols = {r["name"] for r in ledger._conn.execute("PRAGMA table_info(orders)")}
    assert "vault_payment" in cols
    Ledger(db)  # opening again is a no-op
