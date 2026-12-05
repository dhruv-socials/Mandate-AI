from datetime import timedelta
from decimal import Decimal

from app import attacks
from app.crypto import Identity
from tests.conftest import make_gateway


def test_in_limit_purchase_needs_paypal_approval_then_captures(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval"
    assert r["approve_url"]
    assert gw.budget(mandate)["committed"] == "14.99"

    gw.paypal.approve(r["order_id"])  # buyer approves in (mock) PayPal
    done = gw.complete_approval(r["order_id"])
    assert done["status"] == "captured"
    assert gw.budget(mandate)["captured"] == "14.99"


def test_mock_paypal_orders_survive_restart(tmp_path):
    from app.models import CartItem, CartMandate, utcnow
    from app.paypal import MockPayPal

    now = utcnow()
    item = CartItem(product_id="p", name="Rice", category="groceries", merchant_id="m", unit_price=Decimal("9.99"), quantity=1)
    cart = CartMandate(id="cart_1", intent_id="im_1", merchant="did:key:z", items=[item], currency="USD",
                       total=Decimal("9.99"), created_at=now, expires_at=now)
    db = tmp_path / "mock_paypal.db"

    first = MockPayPal(db)
    order = first.create_order(cart, "req-1", "req-1")
    assert order.status == "PAYER_ACTION_REQUIRED"

    second = MockPayPal(db)  # server restarted
    assert second.create_order(cart, "req-1", "req-1").order_id == order.order_id  # still idempotent
    second.approve(order.order_id)

    third = MockPayPal(db)  # restarted again between approval and capture
    done = third.capture(order.order_id, "req-1")
    assert done.status == "COMPLETED" and done.capture_id
    assert MockPayPal(db).capture(order.order_id, "req-1").capture_id == done.capture_id  # capture stays idempotent


def test_mock_paypal_shared_between_processes(tmp_path, gw, mandate):
    """Web server and MCP server share DATA_DIR: an order made by one is payable through the other."""
    from app.paypal import MockPayPal

    db = tmp_path / "mock_paypal.db"
    mcp_side, web_side = MockPayPal(db), MockPayPal(db)  # both open before any order exists
    gw.paypal = mcp_side
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "awaiting_approval"

    assert web_side.get_order(r["order_id"]) is not None
    web_side.approve(r["order_id"])
    first = web_side.capture(r["order_id"], "x")
    again = mcp_side.capture(r["order_id"], "x")  # second capture from the other side: same capture, no new charge
    assert first.capture_id == again.capture_id


def test_mock_paypal_storage_failure_releases_budget(tmp_path, gw, mandate):
    from app.paypal import MockPayPal

    broken = MockPayPal(tmp_path / "mock_paypal.db")
    broken._db.close()  # any further write fails, like a read-only or locked file
    gw.paypal = broken
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error" and r["rules"] == ["paypal.error"]
    assert gw.budget(mandate)["committed"] == "0.00"  # the reservation was released, not left stuck


def test_step_up_above_threshold(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 3))  # 44.97 > 40
    assert r["status"] == "step_up_required"


def test_injected_gift_card_is_denied(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gc-visa-500", 1))
    assert r["status"] == "denied"
    assert "item.blocked_category" in r["rules"]
    assert gw.ledger.list_orders(mandate) == []


def test_rogue_agent_denied(gw, mandate):
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1, agent=Identity.generate("rogue")))
    assert r["status"] == "denied" and r["rules"] == ["agent.not_delegated"]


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
    from app.models import Constraints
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


def test_audit_chain_detects_tampering(gw, mandate):
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert gw.ledger.verify_chain()["valid"]
    gw.ledger._conn.execute("UPDATE events SET payload = '{\"edited\":true}' WHERE seq = 2")
    result = gw.ledger.verify_chain()
    assert not result["valid"] and result["broken_at_seq"] == 2


def test_full_attack_suite_moves_no_money():
    gw = make_gateway()
    report = attacks.run_all(gw)
    failed = [a for a in report["attacks"] if not a["blocked"]]
    assert failed == [], failed
    assert report["money_outside_mandate"] == "0.00"
    assert report["audit_chain"]["valid"]


# ----------------------------------------------------------------------------- PayPal sandbox failures
import httpx  # noqa: E402

from app.paypal import SandboxPayPal  # noqa: E402

ORDER_CREATED = {"id": "PP-ORDER-1", "status": "PAYER_ACTION_REQUIRED",
                 "links": [{"rel": "payer-action", "href": "https://paypal.test/approve/PP-ORDER-1"}]}
ORDER_CAPTURED = {"id": "PP-ORDER-1", "status": "COMPLETED",
                  "purchase_units": [{"payments": {"captures": [{"id": "PP-CAP-1"}]}}]}


def sandbox(handler) -> SandboxPayPal:
    """A real SandboxPayPal whose HTTP traffic goes to `handler` instead of the network."""
    def route(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/oauth2/token":
            return httpx.Response(200, json={"access_token": "token", "expires_in": 3600})
        return handler(request)

    pp = SandboxPayPal("client-id", "secret", "https://paypal.test", transport=httpx.MockTransport(route))
    pp.retry_delay = 0
    return pp


def test_sandbox_unreachable_releases_budget(gw, mandate):
    def handler(request):
        raise httpx.ConnectError("connection refused", request=request)

    gw.paypal = sandbox(handler)
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error" and r["rules"] == ["paypal.error"]
    assert gw.budget(mandate)["committed"] == "0.00"


def test_sandbox_timeout_is_retried_with_same_request_id(gw, mandate):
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


def test_sandbox_persistent_timeout_on_normal_order_releases_budget(gw, mandate):
    """Without a saved wallet, money only moves when the gateway captures, so releasing is safe."""
    def handler(request):
        raise httpx.ReadTimeout("no answer", request=request)

    gw.paypal = sandbox(handler)
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error"
    assert gw.budget(mandate)["committed"] == "0.00"


def test_sandbox_capture_failure_can_be_retried(gw, mandate, clock):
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
    first = gw.complete_approval(r["order_id"])
    assert first["status"] == "error"
    assert gw.ledger.get_order(r["order_id"])["status"] == "capturing"  # PayPal may have captured: held
    assert gw.budget(mandate)["committed"] == "14.99"
    assert gw.complete_approval(r["order_id"])["status"] == "processing"  # might still be in flight
    from app.gateway import CAPTURE_IN_FLIGHT
    clock["now"] += CAPTURE_IN_FLIGHT + timedelta(seconds=1)
    second = gw.complete_approval(r["order_id"])  # retry: same idempotency key, so safe
    assert second["status"] == "captured" and second["capture_id"] == "PP-CAP-1"


def _create(pp: SandboxPayPal):
    from app.models import CartItem, CartMandate, utcnow
    now = utcnow()
    item = CartItem(product_id="p", name="Rice", category="groceries", merchant_id="m", unit_price=Decimal("9.99"), quantity=1)
    cart = CartMandate(id="cart_1", intent_id="im_1", merchant="did:key:z", items=[item], currency="USD",
                       total=Decimal("9.99"), created_at=now, expires_at=now)
    return pp.create_order(cart, "req-1", "req-1")


def _timeout(request):
    raise httpx.ReadTimeout("no answer", request=request)


def _refused(request):
    raise httpx.ConnectError("connection refused", request=request)


# Each case: responses for attempt 1 and 2 -> (is PayPal's outcome unknown?, attempts made)
AMBIGUITY_CASES = {
    "connect error: never sent": ([_refused], False, 1),
    "4xx: PayPal refused": ([lambda r: httpx.Response(422, json={"name": "UNPROCESSABLE_ENTITY"})], False, 1),
    "timeout twice": ([_timeout, _timeout], True, 2),
    "5xx twice": ([lambda r: httpx.Response(503, text="busy")] * 2, True, 2),
    "timeout then 4xx": ([_timeout, lambda r: httpx.Response(422, json={})], True, 2),
    "timeout then unreachable": ([_timeout, _refused], True, 2),
    "garbage body twice": ([lambda r: httpx.Response(201, text="<html>")] * 2, True, 2),
    "order without id": ([lambda r: httpx.Response(201, json={"id": None, "status": "COMPLETED"})], True, 1),
    "absurdly nested JSON": ([lambda r: httpx.Response(201, text="[" * 100_000 + "]" * 100_000)] * 2, True, 2),
}


import pytest  # noqa: E402

from app.paypal import PayPalError  # noqa: E402


@pytest.mark.parametrize("case", AMBIGUITY_CASES)
def test_sandbox_failure_says_whether_paypal_may_have_acted(case):
    responses, ambiguous, attempts = AMBIGUITY_CASES[case]
    calls: list = []

    def handler(request):
        calls.append(request)
        return responses[len(calls) - 1](request)

    with pytest.raises(PayPalError) as err:
        _create(sandbox(handler))
    assert err.value.ambiguous is ambiguous
    assert len(calls) == attempts


def test_sandbox_bad_token_response_is_a_clean_error():
    def route(request):
        return httpx.Response(200, text='{"access_token": "t", "expires_in": Infinity}')

    pp = SandboxPayPal("client-id", "secret", "https://paypal.test", transport=httpx.MockTransport(route))
    with pytest.raises(PayPalError) as err:
        _create(pp)
    assert not err.value.ambiguous  # the orders API was never called


# ----------------------------------------------------------------------------- saved wallet, unknown outcome
def _vault(gw, mandate) -> None:
    gw.vault_enabled = True
    gw.ledger.set_vault_id(mandate, "VAULT-1")


def test_saved_wallet_timeout_keeps_budget_reserved(gw, mandate):
    """PayPal may have charged the saved wallet; releasing the budget could let the agent spend it twice."""
    _vault(gw, mandate)
    gw.paypal = sandbox(_timeout)
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["status"] == "error" and r["rules"] == ["paypal.outcome_unknown"]
    assert gw.budget(mandate)["committed"] == "14.99"  # still held
    [order] = gw.ledger.list_orders(mandate)
    assert order["status"] == "outcome_unknown"
    assert "paypal.outcome_unknown" in [e["type"] for e in gw.ledger.events(mandate)]
    assert gw.ledger.verify_chain()["valid"]


def test_saved_wallet_capture_timeout_cannot_be_cancelled(gw, mandate):
    _vault(gw, mandate)

    def handler(request):
        if request.url.path.endswith("/capture"):
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(201, json={"id": "PP-ORDER-1", "status": "APPROVED"})

    gw.paypal = sandbox(handler)
    gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    order = gw.ledger.get_order("PP-ORDER-1")
    assert order["status"] == "outcome_unknown"  # PayPal order id kept so it can be checked later
    gw.cancel("PP-ORDER-1")
    assert gw.budget(mandate)["committed"] == "14.99"  # cancel can't release money that may be gone


def test_saved_wallet_refused_by_paypal_releases_budget(gw, mandate):
    _vault(gw, mandate)
    gw.paypal = sandbox(lambda r: httpx.Response(422, json={"name": "UNPROCESSABLE_ENTITY"}))
    r = gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))
    assert r["rules"] == ["paypal.error"]
    assert gw.budget(mandate)["committed"] == "0.00"  # PayPal said no, so nothing moved
