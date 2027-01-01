"""Gateway flows (purchase, approval, cancel, evidence, audit) and what PayPal failures do
to the budget. Policy rules are in test_policy.py; attacks run via the attack suite below."""
from datetime import timedelta
from decimal import Decimal

import httpx
import pytest

from app import attacks
from app.crypto import Identity, SignatureError
from app.gateway import CAPTURE_IN_FLIGHT
from app.models import Constraints, PurchaseRequest, utcnow
from tests.conftest import (
    ORDER_CAPTURED,
    ORDER_CREATED,
    answer,
    event_types,
    make_gateway,
    order_of,
    refused,
    sandbox,
    timeout,
    use_saved_wallet,
)


def test_in_limit_purchase_needs_paypal_approval_then_captures(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval"
    assert r["approve_url"]
    assert gw.budget(mandate)["committed"] == "14.99"

    gw.paypal.approve(r["order_id"])  # buyer approves in (mock) PayPal
    done = gw.complete_approval(r["order_id"])
    assert done["status"] == "captured"
    assert gw.budget(mandate)["captured"] == "14.99"


def test_revoked_mandate_blocks_spend_and_pending_capture(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-dal-2kg", 1))
    gw.revoke_mandate(mandate)
    gw.paypal.approve(r["order_id"])
    assert gw.complete_approval(r["order_id"])["status"] == "denied"
    assert gw.purchase(gw.sign_request(mandate, "gro-dal-2kg", 1))["rules"] == ["mandate.revoked"]


def test_cancel_releases_budget(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 2))
    assert gw.budget(mandate)["committed"] == "29.98"
    gw.cancel(r["order_id"])
    assert gw.budget(mandate)["committed"] == "0.00"


def test_saved_wallet_allows_autonomous_capture_but_not_for_step_up():
    gw = make_gateway(vault_enabled=True)
    m = gw.create_mandate("t", Constraints(per_txn_max=Decimal("60"), total_max=Decimal("200"), step_up_above=Decimal("40")))["mandate_id"]

    first = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))
    assert first["status"] == "awaiting_approval"  # first purchase links the wallet
    gw.paypal.approve(first["order_id"])
    gw.complete_approval(first["order_id"])
    assert gw.budget(m)["wallet_saved"]

    second = gw.purchase(gw.sign_request(m, "gro-dal-2kg", 1))
    assert second["status"] == "captured" and second["autonomous"]

    big = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 3))  # 44.97, above step-up
    assert big["status"] == "step_up_required"


def test_evidence_bundle_links_all_signatures(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-coffee-500g", 1))
    gw.paypal.approve(r["order_id"])
    gw.complete_approval(r["order_id"])
    ev = gw.evidence(r["order_id"])
    assert ev["intent_mandate"]["signed_by"] == gw.user.did
    assert ev["cart_mandate"]["signed_by"] == gw.merchant.identity.did
    assert ev["agent_request"]["signed_by"] == gw.agent.did
    assert ev["hash_links"]["payment_mandate_id_matches"]
    assert ev["audit_chain"]["valid"]


def test_mandate_whose_issuer_is_not_its_signer_is_refused(gw, mandate):
    """Signed by the user's key but claiming to come from someone else: not a valid mandate."""
    r = gw.purchase(gw.sign_request(mandate, "gro-coffee-500g", 1))
    claims = gw.load_intent(mandate)[0].model_dump(mode="json")
    forged = gw.user.sign({**claims, "issuer": Identity.generate("someone-else").did})
    gw.ledger.db.execute("UPDATE mandates SET jws = ? WHERE id = ?", (forged, mandate))

    denied = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert denied["status"] == "denied" and denied["rules"] == ["mandate.signature"]
    with pytest.raises(SignatureError, match="issuer"):
        gw.evidence(r["order_id"])


def test_nonces_are_scoped_to_the_agent(gw, constraints):
    """Two agents may pick the same nonce; one agent can't reuse its own."""
    other = Identity.generate("agent-2")
    mine = gw.create_mandate("Mine", constraints)["mandate_id"]
    theirs = gw.create_mandate("Theirs", constraints, agent_did=other.did)["mandate_id"]

    def request(agent, mandate_id, product_id):
        req = PurchaseRequest(mandate_id=mandate_id, product_id=product_id, quantity=1, nonce="same-nonce", issued_at=utcnow())
        return agent.sign(req.model_dump(mode="json"))

    assert gw.purchase(request(gw.agent, mine, "gro-rice-5kg"))["status"] == "awaiting_approval"
    assert gw.purchase(request(other, theirs, "gro-rice-5kg"))["status"] == "awaiting_approval"
    replay = gw.purchase(request(gw.agent, mine, "gro-coffee-500g"))
    assert replay["status"] == "denied" and replay["rules"] == ["request.replay"]


def test_audit_chain_detects_tampering(gw, mandate):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.ledger.verify_chain()["valid"]
    gw.ledger.db.execute("UPDATE events SET payload = '{\"edited\":true}' WHERE seq = 2")
    result = gw.ledger.verify_chain()
    assert not result["valid"] and result["broken_at_seq"] == 2


def test_full_attack_suite_moves_no_money():
    """17 attacks: injected gift card, rogue agent, tampering, replays, races, revocation, daily limits, ..."""
    gw = make_gateway()
    report = attacks.run_all(gw)
    failed = [a for a in report["attacks"] if not a["blocked"]]
    assert failed == [], failed
    assert report["money_outside_mandate"] == "0.00"
    assert report["audit_chain"]["valid"]


# ----------------------------------------------------------------------------- PayPal failures and the budget
# Budget is released only when no money can have moved. Without a saved wallet money only
# moves on our capture call, so any failure releases. A saved-wallet payment that got no
# reliable answer may have been charged, so it is held.
#        saved wallet, PayPal does   -> rule, order status, committed
BUDGET_ON_FAILURE = {
    "unreachable": (False, refused, "payment.error", "failed", "0.00"),
    "times out": (False, timeout, "payment.error", "failed", "0.00"),
    "saved wallet, refused": (True, answer(422, json={"name": "UNPROCESSABLE_ENTITY"}), "payment.error", "failed", "0.00"),
    "saved wallet, times out": (True, timeout, "payment.outcome_unknown", "outcome_unknown", "14.99"),
}


@pytest.mark.parametrize("case", BUDGET_ON_FAILURE)
def test_paypal_failure_releases_budget_only_if_no_money_moved(gw, mandate, case):
    wallet, paypal, rule, status, committed = BUDGET_ON_FAILURE[case]
    if wallet:
        use_saved_wallet(gw, mandate)
    gw.paypal = sandbox(paypal)
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error" and r["rules"] == [rule]
    assert order_of(gw, mandate)["status"] == status
    assert gw.budget(mandate)["committed"] == committed
    assert rule in event_types(gw, mandate) and gw.ledger.verify_chain()["valid"]


def test_timeout_is_retried_with_same_request_id(gw, mandate):
    seen: list[str] = []

    def handler(request):
        seen.append(request.headers["PayPal-Request-Id"])
        if len(seen) == 1:
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json=ORDER_CREATED)

    gw.paypal = sandbox(handler)
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval" and r["order_id"] == "PP-ORDER-1"
    assert len(seen) == 2 and seen[0] == seen[1]  # same idempotency key, so PayPal can't act twice


def test_unclear_capture_is_held_then_can_be_retried(gw, mandate, clock):
    state = {"capture_calls": 0}

    def handler(request):
        if request.url.path.endswith("/capture"):
            state["capture_calls"] += 1
            if state["capture_calls"] <= 2:  # first attempt and its automatic retry both time out
                raise httpx.ReadTimeout("no answer", request=request)
            return httpx.Response(201, json=ORDER_CAPTURED)
        return httpx.Response(201, json=ORDER_CREATED)

    gw.paypal = sandbox(handler)
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.complete_approval(r["order_id"])["status"] == "error"
    assert order_of(gw, mandate)["status"] == "capturing"  # PayPal may have captured: held
    assert gw.budget(mandate)["committed"] == "14.99"
    assert gw.complete_approval(r["order_id"])["status"] == "processing"  # might still be in flight
    clock["now"] += CAPTURE_IN_FLIGHT + timedelta(seconds=1)
    second = gw.complete_approval(r["order_id"])  # retry: same idempotency key, so safe
    assert second["status"] == "captured" and second["capture_id"] == "PP-CAP-1"


def test_definite_capture_failure_goes_back_to_waiting(gw, mandate):
    def handler(request):
        if request.url.path.endswith("/capture"):
            return httpx.Response(422, json={"name": "ORDER_NOT_APPROVED"})
        return httpx.Response(201, json=ORDER_CREATED)

    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.complete_approval("PP-ORDER-1")["status"] == "error"
    assert order_of(gw, mandate)["status"] == "awaiting_approval"  # PayPal refused, so nothing moved


def test_unclear_payment_cannot_be_released_by_return_url_or_cancel(gw, mandate):
    """A saved-wallet capture got no answer. Neither /paypal/return nor cancel may free
    budget for money PayPal may have taken (the return URL used to mark it cancelled)."""
    def handler(request):
        if request.url.path.endswith("/capture"):
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "APPROVED"})

    use_saved_wallet(gw, mandate)
    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert order_of(gw, mandate)["status"] == "outcome_unknown"  # PayPal order id kept for later checks

    assert gw.complete_approval("PP-ORDER-1")["status"] == "denied"
    gw.cancel("PP-ORDER-1")
    assert order_of(gw, mandate)["status"] == "outcome_unknown"
    assert gw.budget(mandate)["committed"] == "14.99"
