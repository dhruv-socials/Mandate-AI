"""The money guarantees on Postgres, where several server instances share one database.

Each "instance" here is its own Database (its own connection pool) on the same schema, the way
two Vercel functions share the Neon database. Run with TEST_DATABASE_URL=postgresql://... pytest.
"""
import base64
import dataclasses
import threading
import uuid
from decimal import Decimal

import pytest

import app.config
import app.keystore
from app.catalog import LocalCatalog
from app.crypto import Identity
from app.gateway import MandateGateway
from app.keystore import KeyStore, new_kek, parse_kek
from app.ledger import SCHEMA_VERSION, Ledger
from app.models import Constraints
from app.rails.paypal import MockPayPal
from tests.conftest import CATALOG, PG_URL, fresh_db, needs_postgres

pytestmark = needs_postgres

KEK = bytes(range(32))


def instance(db, user: Identity, agent: Identity, merchant: Identity) -> MandateGateway:
    return MandateGateway(ledger=Ledger(db), paypal=MockPayPal(), catalog=LocalCatalog(CATALOG),
                          user=user, agent=agent, merchant_identity=merchant)


def two_instances() -> tuple[MandateGateway, MandateGateway]:
    keys = Identity.generate("user"), Identity.generate("agent"), Identity.generate("merchant")
    first = fresh_db()
    return instance(first, *keys), instance(fresh_db(first.schema), *keys)


def test_two_instances_racing_for_the_last_budget_never_overspend():
    a, b = two_instances()
    m = a.create_mandate("Race", Constraints(per_txn_max=Decimal("60"), total_max=Decimal("30"), step_up_above=Decimal("60"),
                                             allowed_categories=["groceries"]))["mandate_id"]
    results: list[dict] = []
    lock = threading.Lock()

    def buy(gw: MandateGateway) -> None:
        r = gw.purchase(gw.sign_request(m, "gro-rice-5kg", 1))  # $14.99: two fit in $30
        with lock:
            results.append(r)

    threads = [threading.Thread(target=buy, args=(a if i % 2 else b,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    accepted = [r for r in results if r["status"] not in ("denied", "error")]
    assert len(results) == 10 and len(accepted) == 2
    assert a.ledger.committed(m) == b.ledger.committed(m) == Decimal("29.98")
    assert len(b.ledger.list_orders(m)) == len(a.ledger.list_orders(m)) == 2  # each instance sees both orders
    assert a.ledger.verify_chain()["valid"]


def test_two_instances_racing_past_the_daily_limits_and_the_circuit_breaker():
    a, b = two_instances()
    m = a.create_mandate("Daily", Constraints(per_txn_max=Decimal("60"), total_max=Decimal("500"), step_up_above=Decimal("60"),
                                              allowed_categories=["groceries"], max_purchases_per_day=3))["mandate_id"]
    results: list[dict] = []
    lock = threading.Lock()

    def buy(gw: MandateGateway, mandate: str, product: str) -> None:
        r = gw.purchase(gw.sign_request(mandate, product, 1))
        with lock:
            results.append(r)

    threads = [threading.Thread(target=buy, args=(a if i % 2 else b, m, "gro-dal-2kg")) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r["status"] not in ("denied", "error") for r in results) == 3
    assert a.budget(m)["purchases_today"] == 3

    # ten refusals at once on two instances: the breaker trips exactly once, at its limit
    p = a.create_mandate("Breaker", Constraints(per_txn_max=Decimal("60"), total_max=Decimal("500"), step_up_above=Decimal("60"),
                                                allowed_categories=["groceries"], pause_after_blocks=4))["mandate_id"]
    threads = [threading.Thread(target=buy, args=(a if i % 2 else b, p, "elec-laptop")) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert [e["type"] for e in a.ledger.events(mandate_id=p)].count("mandate.paused") == 1
    assert b.budget(p)["paused"] and a.ledger.verify_chain()["valid"]


def test_two_instances_writing_at_once_keep_one_audit_chain():
    first = fresh_db()
    writers = [Ledger(first), Ledger(fresh_db(first.schema))]

    def append_many(ledger: Ledger, name: str) -> None:
        for i in range(25):
            ledger.append_event("test.event", {"writer": name, "i": i})

    threads = [threading.Thread(target=append_many, args=(w, f"{n}-{t}")) for n, w in enumerate(writers) for t in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    check = writers[0].verify_chain()
    assert check["valid"] and check["events"] == 2 * 3 * 25


def test_two_instances_starting_at_once_make_one_set_of_keys():
    first = fresh_db()
    dbs = [first, fresh_db(first.schema)]
    dids: list[str] = []

    def start(db) -> None:
        dids.append(KeyStore(Ledger(db), KEK).identity("agent").did)

    threads = [threading.Thread(target=start, args=(db,)) for db in dbs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(dids) == 2 and dids[0] == dids[1]


def test_a_restart_keeps_mandates_orders_and_simulator_orders():
    keys = Identity.generate("user"), Identity.generate("agent"), Identity.generate("merchant")
    db = fresh_db()
    before = MandateGateway(ledger=Ledger(db), paypal=MockPayPal(db), catalog=LocalCatalog(CATALOG),
                            user=keys[0], agent=keys[1], merchant_identity=keys[2])
    m = before.create_mandate("Kitchen restock", Constraints(per_txn_max=Decimal("60"), total_max=Decimal("120"),
                                                             step_up_above=Decimal("10")))["mandate_id"]
    r = before.purchase(before.sign_request(m, "gro-rice-5kg", 1))
    assert r["status"] == "step_up_required"
    db.close()

    again = fresh_db(db.schema)  # a new instance, after the old one is gone
    after = MandateGateway(ledger=Ledger(again), paypal=MockPayPal(again), catalog=LocalCatalog(CATALOG),
                           user=keys[0], agent=keys[1], merchant_identity=keys[2])
    assert after.ledger.schema_version() == SCHEMA_VERSION
    assert [o["provider_order_id"] for o in after.ledger.list_orders(m)] == [r["order_id"]]
    after.rails["paypal"].approve(r["order_id"])  # the simulator's order survived too
    assert after.complete_approval(r["order_id"])["status"] == "captured"
    assert after.ledger.verify_chain()["valid"]


def test_rotate_reseals_every_stores_keys_in_the_database(monkeypatch, capsys):
    prefix = f"t_{uuid.uuid4().hex[:16]}_"
    dids = {code: KeyStore(Ledger(fresh_db(f"{prefix}{code}")), KEK).identity("user").did for code in ("us", "in")}
    new = new_kek()
    monkeypatch.setattr(app.config, "settings", dataclasses.replace(
        app.config.settings, database_url=PG_URL, database_schema_prefix=prefix, mandate_kek=base64.b64encode(KEK).decode()))
    monkeypatch.setenv("MANDATE_KEK_NEW", new)
    assert app.keystore.main(["rotate"]) == 0
    assert "Re-sealed 2 keys" in capsys.readouterr().out
    for code, did in dids.items():
        assert KeyStore(Ledger(fresh_db(f"{prefix}{code}")), parse_kek(new)).identity("user").did == did


def test_the_baseline_matches_what_sqlite_reaches():
    """A Postgres database and a fully migrated SQLite file have the same tables and columns."""
    pg = Ledger(fresh_db())
    lite = Ledger(":memory:")
    tables = ("mandates", "orders", "nonces", "webhook_events", "events", "users", "user_keys", "agents", "server_keys")
    for table in tables:
        pg_cols = {r["column_name"] for r in pg.db.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = ?", (table,))}
        lite_cols = {r["name"] for r in lite.db.execute(f"PRAGMA table_info({table})")}
        assert pg_cols == lite_cols, table


@pytest.mark.parametrize("statement", ["UPDATE events SET payload = '{}' WHERE seq = 1"])
def test_an_edited_event_breaks_the_chain(statement):
    ledger = Ledger(fresh_db())
    ledger.append_event("first", {"a": 1})
    ledger.append_event("second", {"b": 2})
    ledger.db.execute(statement)
    assert ledger.verify_chain()["valid"] is False


def test_rotate_never_creates_a_store_in_the_wrong_database(monkeypatch, capsys):
    prefix = f"t_{uuid.uuid4().hex[:16]}_"
    monkeypatch.setattr(app.config, "settings", dataclasses.replace(
        app.config.settings, database_url=PG_URL, database_schema_prefix=prefix, mandate_kek=base64.b64encode(KEK).decode()))
    monkeypatch.setenv("MANDATE_KEK_NEW", new_kek())
    assert app.keystore.main(["rotate"]) == 2
    assert "No store schemas" in capsys.readouterr().err
    probe = fresh_db()
    assert not probe.execute("SELECT 1 FROM information_schema.schemata WHERE schema_name LIKE ?", (f"{prefix}%",)).fetchall()
