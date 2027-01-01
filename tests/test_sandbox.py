"""Private sandboxes for the public demo (VISITOR_SANDBOXES): each browser is a user of its own,
with its own signing key, and never sees or touches another browser's mandates."""
import re

import pytest
from fastapi.testclient import TestClient

BODY = {"description": "Pantry", "total_max": "120", "per_txn_max": "60", "step_up_above": "40",
        "allowed_categories": ["groceries"]}


@pytest.fixture
def browsers(request, monkeypatch):
    """Two browsers on one server with private sandboxes on."""
    monkeypatch.setenv("VISITOR_SANDBOXES", "1")
    first = request.getfixturevalue("client")
    import app.main
    return first, TestClient(app.main.app)


def visitor_cookie(response) -> str | None:
    header = response.headers.get("set-cookie", "")
    match = re.search(r"mandate_visitor=([0-9a-f]{32})", header)
    return match.group(1) if match else None


def test_a_browser_gets_a_private_id_once_in_a_script_proof_cookie(browsers):
    a, _ = browsers
    first = a.get("/api/config")
    assert first.json()["private_sandbox"] is True
    assert visitor_cookie(first) and "HttpOnly" in first.headers["set-cookie"] and "SameSite=Lax" in first.headers["set-cookie"]
    assert "set-cookie" not in a.get("/api/state").headers  # the cookie came back, so no new id


def test_a_forged_id_is_replaced_not_trusted(browsers):
    a, _ = browsers
    a.cookies.set("mandate_visitor", "u_demo")
    assert visitor_cookie(a.get("/api/state")) is not None


def test_each_browser_sees_and_touches_only_its_own_mandates(browsers):
    a, b = browsers
    mine = a.post("/api/mandates", json=BODY).json()["mandate_id"]
    assert [m["id"] for m in a.get("/api/state").json()["mandates"]] == [mine]
    assert b.get("/api/state").json()["mandates"] == []
    assert b.post(f"/api/mandates/{mine}/revoke").status_code == 404
    assert b.post("/api/purchase", json={"mandate_id": mine, "product_id": "gro-rice-5kg"}).status_code == 404
    assert a.post("/api/purchase", json={"mandate_id": mine, "product_id": "gro-rice-5kg"}).json()["status"] in (
        "awaiting_approval", "step_up_required")


def test_a_visitor_signs_with_a_key_of_their_own(browsers):
    a, b = browsers
    demo_key = a.get("/api/config").json()["identities"]["user"]
    assert demo_key is None  # no key until the first mandate is signed
    signed = a.post("/api/mandates", json=BODY).json()
    key = a.get("/api/config").json()["identities"]["user"]
    assert signed["intent"]["issuer"] == key and key.startswith("did:key:")
    b.post("/api/mandates", json=BODY)
    assert b.get("/api/config").json()["identities"]["user"] not in (None, key)


def test_looking_around_leaves_nothing_behind(browsers):
    import app.container
    a, _ = browsers
    a.get("/api/config")
    a.get("/api/state")
    gw = app.container.get_gateway("us")
    assert [r for r in gw.ledger.db.execute("SELECT name FROM server_keys").fetchall() if r["name"].startswith("visitor:")] == []


def test_changing_limits_and_revoking_stay_with_the_visitor(browsers):
    a, _ = browsers
    first = a.post("/api/mandates", json=BODY).json()
    second = a.post(f"/api/mandates/{first['mandate_id']}/amend", json={**BODY, "total_max": "150"}).json()
    assert second["intent"]["issuer"] == first["intent"]["issuer"]
    assert [m["id"] for m in a.get("/api/state").json()["mandates"]][0] == second["mandate_id"]
    assert a.post(f"/api/mandates/{second['mandate_id']}/revoke").json()["status"] == "revoked"


def test_starting_over_gives_an_empty_sandbox(browsers):
    a, _ = browsers
    old = a.post("/api/mandates", json=BODY).json()["mandate_id"]
    reset = a.post("/api/sandbox/reset")
    assert reset.status_code == 200 and visitor_cookie(reset)
    assert a.get("/api/state").json()["mandates"] == []
    assert a.post(f"/api/mandates/{old}/revoke").status_code == 404  # the old sandbox is out of reach


def test_the_stores_share_the_id_but_keep_their_own_books(browsers):
    a, _ = browsers
    a.post("/in/api/mandates", json={**BODY, "total_max": "12000", "per_txn_max": "6000", "step_up_above": "1000"})
    assert a.get("/us/api/state").json()["mandates"] == []
    assert len(a.get("/in/api/state").json()["mandates"]) == 1


def test_without_sandboxes_everyone_is_the_demo_user(client):
    assert client.get("/api/config").json()["private_sandbox"] is False
    assert client.post("/api/sandbox/reset").status_code == 404
    mine = client.post("/api/mandates", json=BODY).json()["mandate_id"]
    import app.main
    other = TestClient(app.main.app)
    assert [m["id"] for m in other.get("/api/state").json()["mandates"]] == [mine]


def test_only_the_demo_user_and_visitors_have_keys(browsers):
    import app.container
    browsers[0].get("/api/config")
    gw = app.container.get_gateway("us")
    for user_id in ("u_other", "v_short", "v_" + "g" * 32):
        with pytest.raises(KeyError):
            gw.signer_for(user_id)
