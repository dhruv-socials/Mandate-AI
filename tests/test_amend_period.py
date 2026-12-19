"""Changing a mandate's limits (a signed new version) and weekly / monthly budgets."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from hypothesis import given, settings as hsettings, strategies as st

from app.gateway import MandateNotActive
from app.models import Constraints, IntentMandate
from app.policy import budget_window
from tests.conftest import event_types, make_gateway


@pytest.fixture
def clock(clock, monkeypatch):
    """The shared clock, plus the store's: carts are stamped with the time they were built."""
    import app.catalog
    monkeypatch.setattr(app.catalog, "utcnow", lambda: clock["now"])
    return clock


def limits(total="120", per_txn="60", step_up="40", period="once") -> Constraints:
    return Constraints(per_txn_max=Decimal(per_txn), total_max=Decimal(total), step_up_above=Decimal(step_up),
                       allowed_categories=["groceries", "household"], budget_period=period)


def buy(gw, mandate, product="gro-rice-5kg", qty=1):
    return gw.purchase(gw.sign_request(mandate, product, qty))


def pay(gw, result):
    gw.paypal.approve(result["order_id"])
    return gw.complete_approval(result["order_id"])


# ----------------------------------------------------------------------------- amend
def test_amend_signs_a_linked_version_and_retires_the_old_one(gw, mandate):
    new = gw.amend_mandate(mandate, "Kitchen restock, bigger", limits(total="200"))
    intent, row = gw.load_intent(new["mandate_id"])
    assert intent.supersedes == mandate  # inside the signed payload
    assert row["status"] == "active"
    assert gw.ledger.get_mandate(mandate)["status"] == "superseded"
    assert gw.lineage(new["mandate_id"]) == [new["mandate_id"], mandate]
    assert "mandate.amended" in event_types(gw, new["mandate_id"])


def test_spending_carries_over_to_the_new_version(gw, mandate):
    pay(gw, buy(gw, mandate, qty=2))  # 29.98 paid under v1
    new = gw.amend_mandate(mandate, "Kitchen restock", limits(total="50"))["mandate_id"]
    b = gw.budget(new)
    assert b["committed"] == "29.98" and b["remaining"] == "20.02"
    # 2 x 14.99 = 29.98 would fit a fresh 50 but not what's left of it
    assert buy(gw, new, qty=2)["rules"] == ["budget.total"]


def test_amend_cancels_purchases_waiting_for_approval(gw, mandate):
    waiting = buy(gw, mandate, qty=3)  # 44.97, above the approval amount
    assert waiting["status"] == "step_up_required"
    new = gw.amend_mandate(mandate, "Kitchen restock", limits())
    assert new["cancelled_orders"] == [waiting["order_id"]]
    assert gw.ledger.get_order(waiting["order_id"])["status"] == "cancelled"
    assert gw.budget(new["mandate_id"])["committed"] == "0.00"


def test_old_version_can_no_longer_spend_or_be_amended_again(gw, mandate):
    gw.amend_mandate(mandate, "Kitchen restock", limits())
    assert buy(gw, mandate)["rules"] == ["mandate.superseded"]
    with pytest.raises(MandateNotActive):
        gw.amend_mandate(mandate, "Again", limits())


def test_revoked_mandate_cannot_be_amended(gw, mandate):
    gw.revoke_mandate(mandate)
    with pytest.raises(MandateNotActive):
        gw.amend_mandate(mandate, "Kitchen restock", limits())


def test_evidence_for_an_order_under_the_old_version_still_verifies(gw, mandate):
    done = pay(gw, buy(gw, mandate))
    gw.amend_mandate(mandate, "Kitchen restock", limits(total="80"))
    ev = gw.evidence(done["order_id"])
    assert ev["hash_links"]["payment_mandate_id_matches"]
    assert ev["intent_mandate"]["payload"]["id"] == mandate


def test_three_versions_count_all_spending(gw, mandate):
    pay(gw, buy(gw, mandate))  # 14.99
    v2 = gw.amend_mandate(mandate, "v2", limits())["mandate_id"]
    pay(gw, buy(gw, v2))  # 14.99
    v3 = gw.amend_mandate(v2, "v3", limits())["mandate_id"]
    assert gw.lineage(v3) == [v3, v2, mandate]
    assert gw.budget(v3)["captured"] == "29.98"


# ----------------------------------------------------------------------------- weekly / monthly
def test_weekly_budget_refills_each_week(gw, clock):
    m = gw.create_mandate("Weekly groceries", limits(total="30", period="week"))["mandate_id"]
    pay(gw, buy(gw, m))  # 14.99
    pay(gw, buy(gw, m))  # 29.98 this week
    denied = buy(gw, m)
    assert denied["rules"] == ["budget.total"] and "this week" in denied["reasons"][0]

    clock["now"] += timedelta(days=7, minutes=1)
    b = gw.budget(m)
    assert b["committed"] == "0.00" and b["remaining"] == "30.00"
    assert buy(gw, m)["status"] in ("awaiting_approval", "captured")


def test_budget_reports_the_period_and_when_it_resets(gw, clock):
    m = gw.create_mandate("Monthly", limits(period="month"))["mandate_id"]
    intent, _ = gw.load_intent(m)
    b = gw.budget(m)
    assert b["period"] == "month"
    assert datetime.fromisoformat(b["period_start"]) == intent.valid_from
    assert datetime.fromisoformat(b["resets_at"]) > intent.valid_from


def test_one_off_budget_never_resets(gw, clock, mandate):
    pay(gw, buy(gw, mandate))
    clock["now"] += timedelta(days=20)
    b = gw.budget(mandate)
    assert b["period"] == "once" and b["resets_at"] is None and b["committed"] == "14.99"


def test_amending_a_weekly_budget_keeps_its_periods(gw, clock):
    m = gw.create_mandate("Weekly", limits(total="30", period="week"))["mandate_id"]
    pay(gw, buy(gw, m))
    pay(gw, buy(gw, m))
    clock["now"] += timedelta(days=2)
    new = gw.amend_mandate(m, "Weekly", limits(total="35", period="week"))["mandate_id"]
    # Same week: what was spent still counts, so changing limits can't reset the budget.
    assert gw.budget(new)["remaining"] == "5.02"


def _intent(start: datetime, period: str) -> IntentMandate:
    return IntentMandate(id="im_x", issuer="did:key:u", agent="did:key:a", description="t",
                         constraints=limits(period=period), valid_from=start, valid_until=start + timedelta(days=365))


def test_monthly_periods_fall_back_to_the_last_day_of_short_months():
    start = datetime(2027, 1, 31, 9, 0, tzinfo=timezone.utc)
    begin, end = budget_window(_intent(start, "month"), datetime(2027, 2, 15, tzinfo=timezone.utc))
    assert begin == start and end == datetime(2027, 2, 28, 9, 0, tzinfo=timezone.utc)
    begin, end = budget_window(_intent(start, "month"), datetime(2027, 3, 5, tzinfo=timezone.utc))
    assert begin == datetime(2027, 2, 28, 9, 0, tzinfo=timezone.utc) and end == datetime(2027, 3, 31, 9, 0, tzinfo=timezone.utc)


@hsettings(max_examples=60, deadline=None)
@given(period=st.sampled_from(["week", "month"]), offset_hours=st.integers(min_value=0, max_value=24 * 400))
def test_now_always_falls_inside_its_period(period, offset_hours):
    start = datetime(2027, 1, 31, 9, 0, tzinfo=timezone.utc)
    now = start + timedelta(hours=offset_hours)
    begin, end = budget_window(_intent(start, period), now)
    assert begin <= now < end
    assert timedelta(days=7) == end - begin if period == "week" else timedelta(days=28) <= end - begin <= timedelta(days=31)


@hsettings(max_examples=15, deadline=None)
@given(days=st.lists(st.integers(min_value=0, max_value=3), min_size=1, max_size=12))
def test_weekly_spend_never_exceeds_the_weekly_budget(days):
    """Whatever the agent tries over several weeks, no single week commits more than total_max."""
    gw = make_gateway()
    m = gw.create_mandate("Weekly", limits(total="40", period="week"))["mandate_id"]
    intent, _ = gw.load_intent(m)
    now = intent.valid_from
    import app.catalog as cmod, app.gateway as gmod, app.ledger as lmod
    orig = gmod.utcnow, lmod.utcnow, cmod.utcnow
    placed = 0
    try:
        for d in days:
            now += timedelta(days=d, minutes=1)
            gmod.utcnow = lmod.utcnow = cmod.utcnow = (lambda t=now: t)
            r = buy(gw, m, "gro-dal-2kg")
            if r.get("order_id") and r["status"] == "awaiting_approval":
                pay(gw, r)
                placed += 1
            else:
                assert r["rules"] == ["budget.total"], r  # the only reason allowed to refuse here
            begin, _ = budget_window(intent, now)
            assert gw.ledger.committed([m], since=begin) <= Decimal("40")
        assert placed >= 1
    finally:
        gmod.utcnow, lmod.utcnow, cmod.utcnow = orig


# ----------------------------------------------------------------------------- API
def _body(**over):
    body = {"description": "Kitchen restock", "per_txn_max": "60", "total_max": "120", "step_up_above": "40",
            "allowed_categories": ["groceries"], "max_quantity_per_item": 5, "valid_days": 30}
    return {**body, **over}


def test_api_amend_and_state_show_the_version(client):
    m = client.post("/api/mandates", json=_body(budget_period="week")).json()["mandate_id"]
    r = client.post(f"/api/mandates/{m}/amend", json=_body(total_max="150", budget_period="week"))
    assert r.status_code == 200
    new = r.json()["mandate_id"]
    state = {x["id"]: x for x in client.get("/api/state").json()["mandates"]}
    assert state[new]["version"] == 2 and state[new]["supersedes"] == m
    assert state[new]["budget"]["period"] == "week" and state[new]["budget"]["resets_at"]
    assert state[m]["budget"]["status"] == "superseded"
    assert client.post(f"/api/mandates/{m}/amend", json=_body()).status_code == 409


def test_api_amend_checks_limits_and_ownership(client):
    m = client.post("/api/mandates", json=_body()).json()["mandate_id"]
    assert client.post(f"/api/mandates/{m}/amend", json=_body(per_txn_max="500")).status_code == 422
    assert client.post("/api/mandates/im_nobody/amend", json=_body()).status_code == 404
    assert client.post("/api/mandates", json=_body(budget_period="yearly")).status_code == 422
