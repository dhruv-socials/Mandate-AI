"""HTTP-level checks for the endpoints the web app depends on."""
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def _mandate(client) -> str:
    r = client.post("/api/mandates", json={
        "description": "Kitchen basics", "total_max": "120", "per_txn_max": "60",
        "step_up_above": "40", "allowed_categories": ["groceries", "household"],
    })
    assert r.status_code == 200
    return r.json()["mandate_id"]


def test_blocked_attempt_shows_in_state(client):
    m = _mandate(client)
    r = client.post("/api/purchase", json={"mandate_id": m, "product_id": "gc-visa-500", "quantity": 1})
    assert r.json()["status"] == "denied"
    denials = client.get("/api/state").json()["denials"]
    assert len(denials) == 1
    d = denials[0]
    assert d["product"] == "Visa Prepaid Gift Card, $500"
    assert d["amount"] == "500.00"
    assert "item.blocked_category" in d["rules"]


def test_approve_flow_over_http(client):
    m = _mandate(client)
    r = client.post("/api/purchase", json={"mandate_id": m, "product_id": "gro-rice-5kg", "quantity": 1}).json()
    assert r["status"] == "awaiting_approval"
    page = client.get(f"/mock-paypal/approve/{r['order_id']}")
    assert page.status_code == 200 and "PayPal checkout simulator" in page.text
    done = client.post(f"/mock-paypal/approve/{r['order_id']}", data={"decision": "approve"}, follow_redirects=True)
    assert done.status_code == 200
    orders = client.get("/api/state").json()["orders"]
    assert orders[0]["status"] == "captured"
    ev = client.get(f"/api/evidence/{r['order_id']}").json()
    assert ev["hash_links"]["payment_mandate_id_matches"]


def test_pending_order_can_be_approved_after_restart(client):
    import app.container
    import app.main

    m = _mandate(client)
    r = client.post("/api/purchase", json={"mandate_id": m, "product_id": "gro-rice-5kg", "quantity": 1}).json()
    assert r["status"] == "awaiting_approval"

    importlib.reload(app.container)  # simulate a server restart: new gateway, everything reloaded from disk
    importlib.reload(app.main)
    restarted = TestClient(app.main.app)

    assert restarted.get(f"/mock-paypal/approve/{r['order_id']}").status_code == 200
    restarted.post(f"/mock-paypal/approve/{r['order_id']}", data={"decision": "approve"}, follow_redirects=True)
    orders = restarted.get("/api/state").json()["orders"]
    assert orders[0]["status"] == "captured"


def test_mandate_validation(client):
    r = client.post("/api/mandates", json={"description": "x" * 5, "total_max": "50", "per_txn_max": "60", "step_up_above": "10"})
    assert r.status_code == 422


def test_attacks_never_touch_real_data(client):
    import app.container

    m = _mandate(client)
    real = app.container.get_gateway()
    before = (real.ledger.list_mandates(real.user_id), real.ledger.list_orders(), real.ledger.verify_chain())

    suite = client.post("/api/attacks/run").json()
    one = client.post("/api/attacks/injected_gift_card").json()

    assert suite["blocked"] == suite["total"] == 17 and suite["money_outside_mandate"] == "0.00"
    assert one["blocked"]
    assert (real.ledger.list_mandates(real.user_id), real.ledger.list_orders(), real.ledger.verify_chain()) == before
    assert [x["id"] for x in client.get("/api/state").json()["mandates"]] == [m]


def test_server_starts_and_stops_the_cleanup_job(client):
    with client:  # runs the app's startup and shutdown
        assert client.get("/api/state").status_code == 200


# ----------------------------------------------------------------------------- hosting on Vercel
VERCEL_ADDRESSES = {
    "production": ({"VERCEL_ENV": "production", "VERCEL_PROJECT_PRODUCTION_URL": "shop.example.com",
                    "VERCEL_URL": "shop-abc123.vercel.app"}, "https://shop.example.com"),
    "preview": ({"VERCEL_ENV": "preview", "VERCEL_BRANCH_URL": "shop-git-demo.vercel.app",
                 "VERCEL_URL": "shop-abc123.vercel.app"}, "https://shop-git-demo.vercel.app"),
    "not on Vercel": ({}, ""),
}


@pytest.mark.parametrize("case", VERCEL_ADDRESSES.values(), ids=VERCEL_ADDRESSES.keys())
def test_on_vercel_checkout_links_use_the_sites_own_address(monkeypatch, case):
    env, address = case
    for name in ("VERCEL_ENV", "VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_BRANCH_URL", "VERCEL_URL"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    from app.config import _vercel_url
    assert _vercel_url() == address


def test_the_root_entry_point_loads_when_imported_by_path():
    """Vercel loads one file by path under a name of its own; app/main.py alone can't be loaded that way."""
    from importlib import util
    spec = util.spec_from_file_location("__host_entry", Path(__file__).resolve().parent.parent / "index.py")
    assert spec and spec.loader
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.app.title


def test_pyproject_lists_the_same_dependencies_as_requirements_txt():
    """Vercel installs from pyproject.toml when it exists; without these the deployed app can't import FastAPI."""
    import tomllib
    root = Path(__file__).resolve().parent.parent
    listed = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    required = [line.strip() for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines()
                if line.strip() and not line.startswith("#")]
    assert sorted(listed) == sorted(required)


# ----------------------------------------------------------------------------- clean-up for Vercel Cron
@pytest.mark.parametrize("secret,header,allowed", [
    ("", "", False),                          # no CRON_SECRET: always refused
    ("", "Bearer ", False),
    ("s3cret-value", "", False),
    ("s3cret-value", "Bearer wrong", False),
    ("s3cret-value", "Bearer s3cret-value", True),
])
def test_cron_cleanup_needs_the_secret(client, monkeypatch, secret, header, allowed):
    import dataclasses

    import app.main
    monkeypatch.setattr(app.main, "settings", dataclasses.replace(app.main.settings, cron_secret=secret))
    r = client.get("/api/cron/cleanup", headers={"Authorization": header} if header else {})
    assert r.status_code == (200 if allowed else 403)
    if allowed:
        assert set(r.json()) == {"us", "in"} and "orders_expired" in r.json()["in"]


def test_a_shared_database_without_mandate_kek_refuses_to_start(monkeypatch):
    """With DATABASE_URL, instances can't each make up a KEK: start-up stops, before connecting."""
    import dataclasses

    import app.container
    from app.keystore import KeystoreError
    from app.stores import stores
    monkeypatch.setattr(app.container, "settings", dataclasses.replace(
        app.container.settings, database_url="postgresql://nobody@127.0.0.1:1/none", mandate_kek=""))
    with pytest.raises(KeystoreError, match="MANDATE_KEK"):
        app.container._build(stores()["us"])
