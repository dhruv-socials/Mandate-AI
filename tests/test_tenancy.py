"""Users, their keys and agents (roadmap step 2): who owns a mandate, how mandates from
before owners existed get one, and that one user never sees or touches another's data.

Until accounts exist there is one built-in user, u_demo, and the server holds its key."""
import dataclasses
import sqlite3
import uuid
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute

import app.main
from app.catalog import LocalCatalog
from app.crypto import Identity, SignatureError
from app.db import IntegrityError
from app.gateway import DEMO_USER_ID, MandateGateway, agent_id_for
from app.ledger import SCHEMA, Ledger
from app.models import IntentMandate, utcnow
from app.rails.paypal import MockPayPal
from tests.conftest import CATALOG


def gateway_on(db, user: Identity, agent: Identity, merchant: Identity) -> MandateGateway:
    return MandateGateway(ledger=Ledger(db), paypal=MockPayPal(), catalog=LocalCatalog(CATALOG),
                          user=user, agent=agent, merchant_identity=merchant)


def signed_mandate(signer: Identity, agent_did: str, constraints, description="Kitchen restock", issuer: str | None = None) -> tuple[str, str]:
    """A mandate JWS as a user's key would sign it. Returns (mandate_id, jws)."""
    now = utcnow()
    intent = IntentMandate(id="im_" + uuid.uuid4().hex[:16], issuer=issuer or signer.did, agent=agent_did, description=description,
                           constraints=constraints, valid_from=now, valid_until=now + timedelta(days=30))
    return intent.id, signer.sign(intent.model_dump(mode="json"))


def add_user(gw: MandateGateway, user_id: str) -> Identity:
    key = Identity.generate(user_id)
    gw.ledger.ensure_user(user_id, user_id)
    gw.ledger.register_user_key(key.did, user_id, "test key", custody="device")
    return key


def add_mandate(gw: MandateGateway, owner: str, key: Identity, constraints, agent_did: str | None = None) -> str:
    """Store a mandate for `owner`, signed with their key (as a device would, not the server)."""
    agent_did = agent_did or gw.agent.did
    mandate_id, jws = signed_mandate(key, agent_did, constraints)
    gw.ledger.save_mandate(mandate_id, jws, user_id=owner, issuer_did=key.did, agent_did=agent_did)
    return mandate_id


def revoke_key(gw: MandateGateway, did: str) -> None:
    """What step 6's key revocation will set; nothing in the app does it yet."""
    gw.ledger.db.execute("UPDATE user_keys SET revoked_at = ? WHERE did = ?", (utcnow().isoformat(), did))


def owner_of(gw: MandateGateway, mandate_id: str) -> tuple:
    row = gw.ledger.get_mandate(mandate_id)
    return row["user_id"], row["status"]


# ----------------------------------------------------------------------------- the built-in user
def test_gateway_registers_the_demo_user_and_its_keys(gw, mandate):
    assert gw.user_id == DEMO_USER_ID and gw.ledger.get_user(DEMO_USER_ID)["is_demo"] == 1
    assert gw.ledger.get_user_key(gw.user.did)["user_id"] == DEMO_USER_ID
    assert gw.ledger.get_agent(gw.agent.did)["id"] == agent_id_for(gw.agent.did)
    row = gw.ledger.get_mandate(mandate)
    assert (row["user_id"], row["issuer_did"], row["agent_did"]) == (DEMO_USER_ID, gw.user.did, gw.agent.did)


def test_web_and_mcp_servers_register_the_same_tenant_once(tmp_path):
    """Both processes build a gateway on one database at start-up."""
    keys = [Identity.generate(n) for n in ("user", "agent", "merchant")]
    first, second = gateway_on(tmp_path / "m.db", *keys), gateway_on(tmp_path / "m.db", *keys)
    conn = second.ledger.db
    assert [conn.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"] for t in ("users", "user_keys", "agents")] == [1, 1, 1]
    assert first.user_id == second.user_id == DEMO_USER_ID


def test_a_key_or_agent_belongs_to_one_user_for_good(gw):
    bob = add_user(gw, "u_bob")
    with pytest.raises(ValueError):
        gw.ledger.register_user_key(bob.did, DEMO_USER_ID, "stolen", custody="device")
    with pytest.raises(ValueError):
        gw.ledger.register_agent(agent_id_for(gw.agent.did), "u_bob", gw.agent.did, "stolen", custody="external")
    with pytest.raises(ValueError):  # same key under another agent id
        gw.ledger.register_agent("ag_other", DEMO_USER_ID, gw.agent.did, "copy", custody="server")
    with pytest.raises(IntegrityError):  # keys belong to a user that exists
        gw.ledger.register_user_key(Identity.generate("x").did, "u_nobody", "orphan", custody="device")
    assert gw.ledger.get_user_key(bob.did)["user_id"] == "u_bob"
    assert gw.ledger.get_agent(gw.agent.did)["user_id"] == DEMO_USER_ID


# ----------------------------------------------------------------------------- verifying a mandate against its owner
def test_mandate_signed_by_another_users_key_is_refused(gw, constraints):
    """The owner column alone proves nothing: the key registry must agree."""
    bob = add_user(gw, "u_bob")
    mine = add_mandate(gw, "u_bob", bob, constraints)
    gw.ledger.db.execute("UPDATE mandates SET user_id = ? WHERE id = ?", (DEMO_USER_ID, mine))
    denied = gw.purchase(gw.sign_request(mine, "gro-rice-5kg", 1))
    assert denied["rules"] == ["mandate.signature"]


def test_mandate_signed_by_an_unregistered_key_is_refused(gw, constraints):
    stranger = Identity.generate("stranger")
    mandate_id, jws = signed_mandate(stranger, gw.agent.did, constraints)
    gw.ledger.save_mandate(mandate_id, jws, user_id=DEMO_USER_ID, issuer_did=stranger.did, agent_did=gw.agent.did)
    assert gw.purchase(gw.sign_request(mandate_id, "gro-rice-5kg", 1))["rules"] == ["mandate.signature"]


def test_revoked_key_stops_its_mandates_including_pending_approvals(gw, mandate):
    pending = gw.purchase(gw.sign_request(mandate, "gro-coffee-500g", 1))["order_id"]
    gw.paypal.approve(pending)
    revoke_key(gw, gw.user.did)

    assert gw.purchase(gw.sign_request(mandate, "gro-rice-5kg", 1))["rules"] == ["mandate.signature"]
    assert gw.complete_approval(pending)["rules"] == ["order.not_payable"]  # never captured
    assert gw.ledger.get_order(pending)["status"] == "cancelled"
    with pytest.raises(SignatureError, match="active key"):
        gw.evidence(pending)


def test_evidence_needs_the_mandate_to_still_verify(gw, mandate):
    bob = add_user(gw, "u_bob")
    order = gw.purchase(gw.sign_request(mandate, "gro-coffee-500g", 1))["order_id"]
    gw.ledger.db.execute("UPDATE mandates SET user_id = 'u_bob' WHERE id = ?", (mandate,))
    with pytest.raises(SignatureError, match="active key"):
        gw.evidence(order)
    assert bob  # registered, but it did not sign this mandate


def test_one_mandates_signature_under_another_id_is_refused(gw, constraints, mandate):
    """Both are genuinely signed; the row's id must be the one inside the signature."""
    other = gw.create_mandate("Bigger budget", constraints)["mandate_id"]
    jws = gw.ledger.get_mandate(other)["jws"]
    gw.ledger.db.execute("UPDATE mandates SET jws = ? WHERE id = ?", (jws, mandate))
    with pytest.raises(SignatureError, match="record"):
        gw.load_intent(mandate)


@pytest.mark.parametrize("column", ["issuer_did", "agent_did"])
def test_edited_mandate_row_is_refused(gw, mandate, column):
    gw.ledger.db.execute(f"UPDATE mandates SET {column} = ? WHERE id = ?", (Identity.generate("x").did, mandate))
    with pytest.raises(SignatureError, match="record"):
        gw.load_intent(mandate)


def test_another_users_mandate_verifies_for_them(gw, constraints):
    bob = add_user(gw, "u_bob")
    theirs = add_mandate(gw, "u_bob", bob, constraints)
    assert gw.load_intent(theirs)[0].issuer == bob.did
    assert gw.purchase(gw.sign_request(theirs, "gro-rice-5kg", 1))["status"] == "awaiting_approval"


def test_new_server_key_keeps_old_mandates_valid(tmp_path, constraints):
    """Both the old and the new server-held key are registered to the demo user."""
    agent, merchant = Identity.generate("agent"), Identity.generate("merchant")
    old = gateway_on(tmp_path / "m.db", Identity.generate("user"), agent, merchant)
    mandate = old.create_mandate("Kitchen restock", constraints)["mandate_id"]
    new = gateway_on(tmp_path / "m.db", Identity.generate("user"), agent, merchant)
    assert new.load_intent(mandate)[1]["user_id"] == DEMO_USER_ID
    assert new.purchase(new.sign_request(mandate, "gro-rice-5kg", 1))["status"] == "awaiting_approval"


# ----------------------------------------------------------------------------- databases from before owners existed
def test_old_mandates_get_their_owner_from_the_signing_key(tmp_path, constraints):
    """A database from step 1 (user_version 2): mandates have no owner columns yet."""
    user, agent, merchant, stranger = (Identity.generate(n) for n in ("user", "agent", "merchant", "stranger"))
    rows = {
        "mine": signed_mandate(user, agent.did, constraints),
        "red_team": signed_mandate(user, agent.did, constraints, description="Red-team mandate"),
        "stranger": signed_mandate(stranger, agent.did, constraints),
        "lying_issuer": signed_mandate(user, agent.did, constraints, issuer=stranger.did),
    }
    gw = gateway_on(legacy_db(tmp_path, *rows.values()), user, agent, merchant)
    ids = {name: mandate_id for name, (mandate_id, _) in rows.items()}
    assert {m["id"] for m in gw.ledger.unowned_mandates()} == {ids["stranger"], ids["lying_issuer"]}
    assert owner_of(gw, ids["mine"]) == (DEMO_USER_ID, "active")
    assert owner_of(gw, ids["red_team"]) == (None, "quarantined")
    assert owner_of(gw, ids["stranger"]) == (None, "active")  # kept, hidden, not spendable
    assert owner_of(gw, ids["lying_issuer"]) == (None, "active")
    assert [m["id"] for m in gw.ledger.list_mandates(DEMO_USER_ID)] == [ids["mine"]]
    for name in ("red_team", "stranger", "lying_issuer"):
        assert gw.purchase(gw.sign_request(ids[name], "gro-rice-5kg", 1))["rules"] == ["mandate.signature"], name
    assert gw.purchase(gw.sign_request(ids["mine"], "gro-rice-5kg", 1))["status"] == "awaiting_approval"

    # Registering the stranger's key later gives that mandate its owner; nothing else moves.
    gw.ledger.ensure_user("u_stranger", "Stranger")
    gw.ledger.register_user_key(stranger.did, "u_stranger", "found later", custody="device")
    assert gw.assign_owners() == {"assigned": 1, "quarantined": 0, "unowned": 1}
    assert owner_of(gw, ids["stranger"]) == ("u_stranger", "active")
    assert owner_of(gw, ids["red_team"]) == (None, "quarantined")
    assert {m["id"] for m in gw.ledger.unowned_mandates()} == {ids["lying_issuer"]}
    assert gw.assign_owners() == {"assigned": 0, "quarantined": 0, "unowned": 1}  # nothing left to do


def legacy_db(tmp_path, *jws_by_id: tuple[str, str]):
    """A database from step 1 (user_version 2) holding these mandates, with no owners."""
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.executescript(SCHEMA)
    for mandate_id, jws in jws_by_id:
        old.execute("INSERT INTO mandates (id, jws, created_at) VALUES (?,?,?)", (mandate_id, jws, utcnow().isoformat()))
    old.execute("PRAGMA user_version = 2")
    old.commit()
    old.close()
    return db


def test_old_mandate_signed_by_a_revoked_key_gets_no_owner(tmp_path, constraints):
    user, agent, merchant, lost = (Identity.generate(n) for n in ("user", "agent", "merchant", "lost"))
    mandate_id, jws = signed_mandate(lost, agent.did, constraints)
    gw = gateway_on(legacy_db(tmp_path, (mandate_id, jws)), user, agent, merchant)
    gw.ledger.ensure_user("u_lost", "Lost")
    gw.ledger.register_user_key(lost.did, "u_lost", "lost phone", custody="device")
    revoke_key(gw, lost.did)
    assert gw.assign_owners() == {"assigned": 0, "quarantined": 0, "unowned": 1}
    assert owner_of(gw, mandate_id) == (None, "active")


def test_one_unreadable_old_mandate_does_not_stop_start_up(tmp_path, constraints):
    """A hand-edited or damaged row: the app starts, the row stays hidden and unspendable."""
    user, agent, merchant = (Identity.generate(n) for n in ("user", "agent", "merchant"))
    b64 = lambda obj: __import__("app.crypto").crypto.b64url(__import__("json").dumps(obj).encode())  # noqa: E731
    bad = {"im_list_header": f"{b64([])}.{b64({})}.AAAA", "im_int_kid": f"{b64({'alg': 'EdDSA', 'kid': 123})}.{b64({})}.AAAA"}
    good = signed_mandate(user, agent.did, constraints)
    gw = gateway_on(legacy_db(tmp_path, *bad.items(), good), user, agent, merchant)
    assert owner_of(gw, good[0]) == (DEMO_USER_ID, "active")
    for mandate_id in bad:
        assert owner_of(gw, mandate_id) == (None, "active")
        assert gw.purchase(gw.sign_request(mandate_id, "gro-rice-5kg", 1))["rules"] == ["mandate.signature"]


def test_an_unexpected_error_on_one_old_mandate_does_not_stop_start_up(tmp_path, constraints, monkeypatch):
    """Belt and braces behind verify_jws's own checks: start-up must survive any error."""
    import app.gateway

    user, agent, merchant = (Identity.generate(n) for n in ("user", "agent", "merchant"))
    db = legacy_db(tmp_path, signed_mandate(user, agent.did, constraints))
    monkeypatch.setattr(app.gateway, "verify_mandate_jws", lambda token: 1 / 0)
    assert gateway_on(db, user, agent, merchant).assign_owners() == {"assigned": 0, "quarantined": 0, "unowned": 1}


def test_an_owner_once_set_never_moves(gw, constraints, mandate):
    bob = add_user(gw, "u_bob")
    bobs = add_mandate(gw, "u_bob", bob, constraints)
    assert not gw.ledger.assign_owner(bobs, DEMO_USER_ID, gw.user.did, gw.agent.did)
    assert not gw.ledger.quarantine_mandate(mandate)
    assert owner_of(gw, bobs) == ("u_bob", "active") and owner_of(gw, mandate) == (DEMO_USER_ID, "active")
    gw.ledger.db.execute("UPDATE mandates SET user_id = NULL, status = 'quarantined' WHERE id = ?", (bobs,))
    assert not gw.ledger.assign_owner(bobs, "u_bob", bob.did, gw.agent.did)  # quarantine is for good


# ----------------------------------------------------------------------------- the API, one user at a time
@pytest.fixture
def bobs(client):
    """Another user's mandate, with a paid-for order and a blocked attempt."""
    gw = app.main.get_gateway()
    bob = add_user(gw, "u_bob")
    cons = gw.load_intent(client.post("/api/mandates", json={
        "description": "Mine", "total_max": "120", "per_txn_max": "60", "step_up_above": "40",
        "allowed_categories": ["groceries", "household"]}).json()["mandate_id"])[0].constraints
    theirs = add_mandate(gw, "u_bob", bob, cons)
    order = gw.purchase(gw.sign_request(theirs, "gro-rice-5kg", 1))["order_id"]
    gw.purchase(gw.sign_request(theirs, "gc-visa-500", 1))
    return {"mandate": theirs, "order": order}


def test_state_shows_only_your_own_data(client, bobs):
    state = client.get("/api/state").json()
    assert bobs["mandate"] not in [m["id"] for m in state["mandates"]] and len(state["mandates"]) == 1
    assert state["orders"] == [] and state["denials"] == []
    assert all(e["mandate_id"] != bobs["mandate"] for e in state["events"])


def test_a_busy_other_user_does_not_crowd_out_your_activity(client, bobs):
    """Feeds are cut to the newest N; they must be your newest N, not everyone's."""
    gw = app.main.get_gateway()
    mine = client.get("/api/state").json()["mandates"][0]["id"]
    client.post("/api/purchase", json={"mandate_id": mine, "product_id": "gc-visa-500"})
    for _ in range(105):
        gw.purchase(gw.sign_request(bobs["mandate"], "gc-visa-500", 1))
    state = client.get("/api/state").json()
    assert [d["mandate_id"] for d in state["denials"]] == [mine]
    assert state["events"] and {e["mandate_id"] for e in state["events"]} == {mine}
    assert {e["mandate_id"] for e in gw.ledger.events(user_id="u_bob", limit=500)} == {bobs["mandate"]}


def test_evidence_for_a_mandate_that_no_longer_verifies_is_a_clear_error(client):
    gw = app.main.get_gateway()
    mine = client.post("/api/mandates", json={"description": "Mine", "total_max": "120", "per_txn_max": "60",
                                              "step_up_above": "40", "allowed_categories": ["groceries"]}).json()["mandate_id"]
    order = client.post("/api/purchase", json={"mandate_id": mine, "product_id": "gro-rice-5kg"}).json()["order_id"]
    revoke_key(gw, gw.user.did)
    r = client.get(f"/api/evidence/{order}")
    assert r.status_code == 409 and "no longer verifies" in r.json()["detail"]


def test_someone_elses_mandate_or_order_is_not_found(client, bobs):
    m, o = bobs["mandate"], bobs["order"]
    calls = [
        ("post", f"/api/mandates/{m}/revoke", None),
        ("post", f"/api/mandates/{m}/resume", None),
        ("post", "/api/agent/demo", {"mandate_id": m}),
        ("post", "/api/agent/run", {"mandate_id": m, "task": "buy rice"}),
        ("post", "/api/purchase", {"mandate_id": m, "product_id": "gro-rice-5kg"}),
        ("get", f"/api/evidence/{o}", None),
        ("post", f"/api/orders/{o}/cancel", None),
    ]
    for method, url, body in calls:
        r = getattr(client, method)(url, **({"json": body} if body else {}))
        assert r.status_code == 404, url
    gw = app.main.get_gateway()
    assert gw.ledger.get_mandate(m)["status"] == "active"
    assert gw.ledger.get_order(o)["status"] == "awaiting_approval"


def user_routes() -> list[tuple[str, str]]:
    """Every API route that acts for a signed-in user (depends on current_user)."""
    def depends_on_user(dependant) -> bool:
        return any(d.call is app.main.current_user or depends_on_user(d) for d in dependant.dependencies)
    return [(method, route.path.replace("{", "").replace("}", ""))
            for route in app.main.app.routes if isinstance(route, APIRoute) and depends_on_user(route.dependant)
            for method in route.methods]


def test_without_demo_mode_nobody_is_signed_in(client, monkeypatch):
    routes = user_routes()
    # A route that loses its current_user dependency drops out of this list.
    assert sorted(routes) == sorted([
        ("GET", "/api/state"), ("POST", "/api/mandates"), ("POST", "/api/mandates/mandate_id/revoke"),
        ("POST", "/api/mandates/mandate_id/amend"), ("POST", "/api/mandates/mandate_id/resume"),
        ("POST", "/api/agent/run"), ("POST", "/api/agent/demo"), ("POST", "/api/purchase"),
        ("POST", "/api/attacks/run"), ("POST", "/api/attacks/attack_id"), ("GET", "/api/evidence/order_id"),
        ("GET", "/api/ledger/verify"), ("POST", "/api/orders/order_id/cancel"),
    ])
    monkeypatch.setattr(app.main, "settings", dataclasses.replace(app.main.settings, demo_mode=False))
    for method, url in routes:
        assert client.request(method, url).status_code == 401, (method, url)  # no body: the 401 comes first
    assert client.get("/api/config").json()["demo_mode"] is False
    assert client.get("/api/products").status_code == 200


def test_mcp_server_signs_only_in_demo_mode(monkeypatch):
    import app.mcp_server as mcp

    monkeypatch.setenv("MANDATE_ID", "im_x")
    monkeypatch.setattr(mcp, "settings", dataclasses.replace(mcp.settings, demo_mode=False))
    with pytest.raises(RuntimeError, match="DEMO_MODE"):
        mcp._toolbox()
