"""The richer mandate rules: daily limits, category caps, the shop list, the circuit breaker,
and refusing a mandate with a rule the gateway doesn't know (fail closed)."""
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.crypto import b64url_decode
from app.models import Constraints
from app.policy import Usage, day_window, evaluate
from tests.test_policy import NOW, cart, intent


def make(gw, **rules) -> str:
    cons = Constraints(per_txn_max=Decimal("60"), total_max=Decimal("120"), step_up_above=Decimal("60"),
                       allowed_categories=["groceries", "household"], **rules)
    return gw.create_mandate("Rules", cons)["mandate_id"]


def buy(gw, mandate: str, product: str = "gro-rice-5kg", qty: int = 1) -> dict:
    return gw.purchase(gw.sign_request(mandate, product, qty))


def age_orders(gw, mandate: str, by: timedelta) -> None:
    """Move every order of this mandate back in time (as if made earlier)."""
    for o in gw.ledger.list_orders(mandate):
        when = datetime.fromisoformat(o["created_at"]) - by
        gw.ledger.db.execute("UPDATE orders SET created_at = ? WHERE provider_order_id = ?", (when.isoformat(), o["provider_order_id"]))


# ----------------------------------------------------------------------------- the policy alone
RULES = {
    # rules, usage, cart (price, category) -> outcome and the rule that fires
    "fourth purchase of three a day": (dict(max_purchases_per_day=3), Usage(purchases_today=3), ("5.00", "groceries"),
                                       "deny", "velocity.daily_count"),
    "third purchase of three a day": (dict(max_purchases_per_day=3), Usage(purchases_today=2), ("5.00", "groceries"),
                                      "allow", "all_passed"),
    "over today's spending": (dict(max_spend_per_day=Decimal("50")), Usage(spent_today=Decimal("45.01")), ("5.00", "groceries"),
                              "deny", "velocity.daily_spend"),
    "exactly today's spending": (dict(max_spend_per_day=Decimal("50")), Usage(spent_today=Decimal("45.00")), ("5.00", "groceries"),
                                 "allow", "all_passed"),
    "over the category cap": (dict(category_caps={"groceries": Decimal("30")}), Usage(by_category={"groceries": Decimal("25.01")}),
                              ("5.00", "groceries"), "deny", "budget.category_cap"),
    "another category is uncapped": (dict(category_caps={"household": Decimal("1")}, allowed_categories=["groceries", "household"]),
                                     Usage(), ("50.00", "groceries"), "step_up", "budget.step_up"),
    "paused agent": (dict(), Usage(paused=True), ("5.00", "groceries"), "deny", "mandate.paused"),
}


@pytest.mark.parametrize("case", RULES)
def test_new_rules_in_the_policy(case):
    rules, usage, (price, category), outcome, rule = RULES[case]
    d = evaluate(intent(**rules), cart(price, category=category), usage.committed, NOW, usage)
    assert d.outcome == outcome and rule in d.rules, d


def test_without_usage_the_new_rules_see_no_earlier_purchases():
    i = intent(max_purchases_per_day=1, max_spend_per_day=Decimal("20"), category_caps={"groceries": Decimal("20")})
    assert evaluate(i, cart("20.00"), Decimal("0"), NOW).outcome == "allow"
    assert evaluate(i, cart("20.01"), Decimal("0"), NOW).rules == ["velocity.daily_spend", "budget.category_cap"]


def test_a_day_is_the_users_calendar_day():
    i = intent(timezone="Asia/Kolkata")
    # 19:00 UTC on 28 December is 00:30 on 29 December in India: a new day there.
    start, end = day_window(i, datetime(2026, 12, 28, 19, 0, tzinfo=UTC))
    assert start == datetime(2026, 12, 28, 18, 30, tzinfo=UTC) and end - start == timedelta(days=1)
    # The day a US clock springs forward is 23 hours long.
    start, end = day_window(intent(timezone="America/New_York"), datetime(2026, 3, 8, 17, 0, tzinfo=UTC))
    assert end.astimezone(UTC) - start.astimezone(UTC) == timedelta(hours=23)


def test_an_unknown_time_zone_or_a_zero_cap_is_refused():
    with pytest.raises(ValueError):
        intent(timezone="Mars/Olympus")
    with pytest.raises(ValueError):
        intent(category_caps={"groceries": Decimal("0")})


@settings(max_examples=200, deadline=None)
@given(limit=st.integers(min_value=1, max_value=5), day_cap=st.integers(min_value=5, max_value=60),
       prices=st.lists(st.decimals(min_value=Decimal("0.50"), max_value=Decimal("40"), places=2), min_size=1, max_size=20))
def test_property_one_day_never_breaks_the_daily_limits(limit, day_cap, prices):
    """However the agent spreads its purchases over one day, the daily limits hold."""
    i = intent(total_max=Decimal("1000"), per_txn_max=Decimal("60"), step_up_above=Decimal("60"),
               max_purchases_per_day=limit, max_spend_per_day=Decimal(day_cap))
    u = Usage()
    for p in prices:
        if evaluate(i, cart(str(p)), u.committed, NOW, u).outcome != "deny":
            u.purchases_today += 1
            u.spent_today += p
            u.committed += p
    assert u.purchases_today <= limit and u.spent_today <= day_cap


# ----------------------------------------------------------------------------- through the gateway
def test_daily_purchase_limit_counts_waiting_and_paid_but_not_blocked_or_cancelled(gw):
    m = make(gw, max_purchases_per_day=2)
    first = buy(gw, m)
    assert buy(gw, m, "elec-laptop")["status"] == "denied"  # blocked: doesn't count
    gw.cancel(first["order_id"])                             # cancelled: doesn't count either
    assert buy(gw, m)["status"] == "awaiting_approval"
    assert buy(gw, m)["status"] == "awaiting_approval"
    third = buy(gw, m)
    assert third["status"] == "denied" and third["rules"] == ["velocity.daily_count"]
    b = gw.budget(m)
    assert b["purchases_today"] == 2 and b["spent_today"] == "29.98"


def test_daily_limits_start_again_the_next_day(gw):
    m = make(gw, max_purchases_per_day=1, max_spend_per_day=Decimal("20"))
    assert buy(gw, m)["status"] == "awaiting_approval"
    assert buy(gw, m, "gro-dal-2kg")["rules"] == ["velocity.daily_count", "velocity.daily_spend"]
    age_orders(gw, m, timedelta(days=1))
    assert buy(gw, m, "gro-dal-2kg")["status"] == "awaiting_approval"


def test_category_cap_counts_every_version_and_follows_the_budget_period(gw):
    m = make(gw, category_caps={"groceries": Decimal("25")})
    rice = buy(gw, m)                                                     # $14.99 of groceries
    assert buy(gw, m, "home-tissue-12")["status"] == "awaiting_approval"  # household: not capped
    gw.paypal.approve(rice["order_id"])                                   # paid, so it survives new limits
    assert gw.complete_approval(rice["order_id"])["status"] == "captured"
    cons = gw.load_intent(m)[0].constraints.model_copy(update={"category_caps": {"groceries": Decimal("25")}})
    m2 = gw.amend_mandate(m, "Rules v2", cons)["mandate_id"]
    r = buy(gw, m2, "gro-oil-2l")                                         # $11.25 more would be $26.24
    assert r["status"] == "denied" and r["rules"] == ["budget.category_cap"]
    assert gw.budget(m2)["by_category"] == {"groceries": "14.99"}
    # a weekly budget whose current week began two days ago: last week's groceries no longer count
    cons = Constraints(per_txn_max=Decimal("60"), total_max=Decimal("120"), step_up_above=Decimal("60"),
                       allowed_categories=["groceries"], budget_period="week", category_caps={"groceries": Decimal("25")})
    w = gw.create_mandate("Weekly", cons, valid_from=datetime.now(UTC) - timedelta(days=9))["mandate_id"]
    assert buy(gw, w)["status"] == "awaiting_approval"
    assert buy(gw, w, "gro-oil-2l")["rules"] == ["budget.category_cap"]
    age_orders(gw, w, timedelta(days=3))
    assert buy(gw, w, "gro-oil-2l")["status"] == "awaiting_approval"


def test_shop_list_refuses_other_shops(gw):
    m = make(gw, allowed_merchants=["fresh-basket"])
    assert buy(gw, m)["status"] == "awaiting_approval"
    r = buy(gw, m, "gro-rice-premium")  # sold by DealZone
    assert r["status"] == "denied" and r["rules"] == ["item.merchant_not_allowed"]


def test_circuit_breaker_pauses_the_agent_and_the_user_resumes_it(gw):
    m = make(gw, pause_after_blocks=3)
    waiting = buy(gw, m)
    for _ in range(3):
        assert buy(gw, m, "elec-laptop")["status"] == "denied"
    assert gw.budget(m)["paused"] is True
    r = buy(gw, m)
    assert r["status"] == "denied" and r["rules"] == ["mandate.paused"]
    # the pause stops the agent, not the user: a purchase already waiting can still be approved
    gw.paypal.approve(waiting["order_id"])
    assert gw.complete_approval(waiting["order_id"])["status"] == "captured"
    gw.resume_mandate(m)
    assert gw.budget(m)["paused"] is False and gw.budget(m)["recent_blocks"] == 0
    assert buy(gw, m)["status"] == "awaiting_approval"
    # blocks before the resume don't count toward the next pause
    for _ in range(2):
        buy(gw, m, "elec-laptop")
    assert gw.budget(m)["paused"] is False


def test_only_the_agents_own_new_requests_trip_the_breaker(gw):
    from app.crypto import Identity
    m = make(gw, pause_after_blocks=2)
    rogue = Identity.generate("rogue")
    for _ in range(3):  # another agent's requests: refused, but they can't pause this agent
        gw.purchase(rogue.sign(json.loads(b64url_decode(gw.sign_request(m, "elec-laptop", 1).split(".")[1]))))
    request = gw.sign_request(m, "elec-laptop", 1)
    gw.purchase(request)
    for _ in range(3):  # replays of one request count once
        assert gw.purchase(request)["rules"] == ["request.replay"]
    assert gw.budget(m)["paused"] is False and gw.budget(m)["recent_blocks"] == 1
    buy(gw, m, "elec-laptop")
    assert gw.budget(m)["paused"] is True


def test_new_limits_start_unpaused(gw):
    m = make(gw, pause_after_blocks=1)
    buy(gw, m, "elec-laptop")
    assert gw.budget(m)["paused"] is True
    m2 = gw.amend_mandate(m, "Rules v2", gw.load_intent(m)[0].constraints)["mandate_id"]
    assert gw.budget(m2)["paused"] is False and buy(gw, m2)["status"] == "awaiting_approval"


def test_a_mandate_with_an_unknown_rule_is_refused(gw):
    m = make(gw)
    row = gw.ledger.get_mandate(m)
    payload = json.loads(b64url_decode(row["jws"].split(".")[1]))
    payload["constraints"]["max_purchases_per_hour"] = 1  # a rule from a newer version of the gateway
    gw.ledger.db.execute("UPDATE mandates SET jws = ? WHERE id = ?", (gw.user.sign(payload), m))
    r = buy(gw, m)
    assert r["status"] == "denied" and r["rules"] == ["mandate.unsupported"]
    assert gw.ledger.list_orders(m) == []


# ----------------------------------------------------------------------------- the API
def body(**kw) -> dict:
    return {"description": "Kitchen", "total_max": "120", "per_txn_max": "60", "step_up_above": "40",
            "allowed_categories": ["groceries", "household"], **kw}


BAD = {
    "unknown shop": (dict(allowed_merchants=["nowhere"]), "Unknown shop"),
    "daily spend over the budget": (dict(max_spend_per_day="121"), "daily spending limit"),
    "cap on a blocked category": (dict(category_caps={"gift_cards": "10"}), "never allowed"),
    "cap on a category not allowed": (dict(category_caps={"electronics": "10"}), "isn't one of the allowed"),
    "cap over the budget": (dict(category_caps={"groceries": "500"}), "cannot exceed the total budget"),
}


@pytest.mark.parametrize("case", BAD)
def test_the_api_explains_rules_that_dont_fit(client, case):
    extra, message = BAD[case]
    r = client.post("/api/mandates", json=body(**extra))
    assert r.status_code == 422 and message in r.text


def test_the_api_signs_the_rules_in_the_stores_time_zone(client):
    cfg = client.get("/in/api/config").json()
    assert cfg["timezone"] == "Asia/Kolkata" and {"id": "fresh-basket", "name": "Annapurna Kirana Store"} in cfg["merchants"]
    m = client.post("/in/api/mandates", json=body(total_max="6000", per_txn_max="3000", step_up_above="2000", allowed_merchants=["fresh-basket"],
                                                  max_purchases_per_day=2, max_spend_per_day="3000",
                                                  category_caps={"groceries": "2500"}, pause_after_blocks=5)).json()
    c = m["intent"]["constraints"]
    assert c["timezone"] == "Asia/Kolkata" and c["allowed_merchants"] == ["fresh-basket"] and c["max_purchases_per_day"] == 2
    assert c["category_caps"] == {"groceries": "2500.00"} and c["pause_after_blocks"] == 5
    client.post("/in/api/purchase", json={"mandate_id": m["mandate_id"], "product_id": "gro-rice-5kg"})
    state = client.get("/in/api/state").json()["mandates"][0]["budget"]
    assert state["purchases_today"] == 1 and state["by_category"] == {"groceries": "1499.00"} and state["paused"] is False
    assert client.post(f"/in/api/mandates/{m['mandate_id']}/resume").json() == {"mandate_id": m["mandate_id"], "paused": False}
