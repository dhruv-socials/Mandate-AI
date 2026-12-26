"""Policy unit tests plus a property test: no sequence of carts can breach a cap."""
from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.models import CartItem, CartMandate, Constraints, IntentMandate, utcnow
from app.policy import evaluate

NOW = utcnow()


def intent(**kw) -> IntentMandate:
    cons = Constraints(**{"per_txn_max": Decimal("60"), "total_max": Decimal("120"), "step_up_above": Decimal("40"),
                          "allowed_categories": ["groceries"], **kw})
    return IntentMandate(id="im_1", issuer="did:key:user", agent="did:key:agent", description="t", constraints=cons,
                         valid_from=NOW - timedelta(days=1), valid_until=NOW + timedelta(days=1))


def cart(price: str, qty: int = 1, category: str = "groceries", intent_id: str = "im_1") -> CartMandate:
    item = CartItem(product_id="p", name="Thing", category=category, merchant_id="m", unit_price=Decimal(price), quantity=qty)
    return CartMandate(id="c", intent_id=intent_id, merchant="did:key:m", items=[item], currency="USD", total=item.line_total,
                       created_at=NOW, expires_at=NOW + timedelta(minutes=10))


# What the agent tries -> outcome, and a rule that must fire. Limits: $60 per purchase,
# $120 total, step-up above $40, groceries only, max 5 per item, valid until tomorrow.
CASES = {
    "within limits": (dict(), "allow", "all_passed"),
    "above step-up threshold": (dict(price="45.00"), "step_up", "budget.step_up"),
    "blocked category, even with no allow-list": (dict(category="gift_cards", allowed=[]), "deny", "item.blocked_category"),
    "category not allowed": (dict(category="electronics"), "deny", "item.category_not_allowed"),
    "over per-purchase cap": (dict(price="61.00"), "deny", "budget.per_txn"),
    "over total budget": (dict(price="30.00", committed="100"), "deny", "budget.total"),
    "too many of one item": (dict(price="1.00", qty=20), "deny", "item.quantity"),
    "mandate expired": (dict(later=timedelta(days=2)), "deny", "mandate.expired"),
    "cart built for another mandate": (dict(intent_id="im_other"), "deny", "cart.intent_mismatch"),
    "cart total doesn't add up": (dict(total="1.00"), "deny", "cart.total_mismatch"),
}


@pytest.mark.parametrize("case", CASES)
def test_policy_rules(case):
    kw, outcome, rule = CASES[case]
    i = intent(**({"allowed_categories": kw["allowed"]} if "allowed" in kw else {}))
    c = cart(kw.get("price", "10.00"), kw.get("qty", 1), kw.get("category", "groceries"), kw.get("intent_id", "im_1"))
    if "total" in kw:
        c.total = Decimal(kw["total"])
    d = evaluate(i, c, Decimal(kw.get("committed", "0")), NOW + kw.get("later", timedelta(0)))
    assert d.outcome == outcome and rule in d.rules


@settings(max_examples=300, deadline=None)
@given(st.lists(st.tuples(st.decimals(min_value=Decimal("0.01"), max_value=Decimal("500"), places=2),
                          st.integers(min_value=1, max_value=8)), min_size=1, max_size=40))
def test_property_no_sequence_breaches_caps(purchases):
    """Whatever the agent tries, approved spend never exceeds per-purchase or total caps."""
    i = intent()
    committed = Decimal("0.00")
    for price, qty in purchases:
        c = cart(str(price), qty)
        d = evaluate(i, c, committed, NOW)
        if d.outcome != "deny":
            assert c.total <= i.constraints.per_txn_max
            assert qty <= i.constraints.max_quantity_per_item
            committed += c.total
        assert committed <= i.constraints.total_max
