"""The ledger on its own: audit-chain appends under concurrency, schema migrations, and
transactions. Gateway behaviour is in test_gateway.py."""
import logging
import sqlite3
import threading

import pytest

from app.ledger import GENESIS, SCHEMA, SCHEMA_VERSION, Ledger


def test_two_processes_appending_at_once_keep_one_chain(tmp_path):
    """The web server and the MCP server write the same database. Each Ledger here has its
    own connection and lock, like a separate process; their appends must still form one chain."""
    db = tmp_path / "mandate.db"
    writers = [Ledger(db), Ledger(db)]
    per_thread, threads_per_writer = 60, 3

    def append_many(ledger: Ledger, name: str) -> None:
        for i in range(per_thread):
            ledger.append_event("test.event", {"writer": name, "i": i})

    threads = [threading.Thread(target=append_many, args=(w, f"{n}-{t}"))
               for n, w in enumerate(writers) for t in range(threads_per_writer)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    fresh = Ledger(db)
    total = len(writers) * threads_per_writer * per_thread
    rows = fresh._conn.execute("SELECT prev_hash FROM events").fetchall()
    assert len(rows) == total
    assert len({r["prev_hash"] for r in rows}) == total  # no two events claim the same predecessor
    assert fresh.verify_chain() == {"valid": True, "events": total, "head": fresh.verify_chain()["head"]}


def test_event_inside_a_transaction_commits_and_rolls_back_with_it(tmp_path):
    ledger = Ledger(tmp_path / "mandate.db")
    with ledger.transaction():
        ledger.append_event("kept", {})
    with pytest.raises(RuntimeError):
        with ledger.transaction():
            ledger.append_event("dropped", {})
            raise RuntimeError("reservation failed")
    ledger.append_event("after", {})

    types = [e["type"] for e in Ledger(tmp_path / "mandate.db").events()]
    assert types == ["after", "kept"]
    assert ledger.verify_chain()["valid"]


def test_fresh_database_is_at_the_latest_schema(tmp_path):
    ledger = Ledger(tmp_path / "mandate.db")
    assert ledger._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 3
    assert ledger._conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert {"idx_orders_mandate_status", "idx_events_mandate", "idx_events_ref", "idx_events_prev_hash"} <= indexes(ledger)
    assert {"idx_mandates_user", "idx_mandates_agent", "idx_user_keys_user", "idx_agents_user"} <= indexes(ledger)
    assert {"user_id", "issuer_did", "agent_did"} <= {r["name"] for r in ledger._conn.execute("PRAGMA table_info(mandates)")}


def test_database_from_before_versioning_is_migrated_once(tmp_path):
    """A file written by an older version: no user_version, no vault_payment column, no indexes."""
    db = tmp_path / "old.db"
    old = sqlite3.connect(db)
    old.executescript(SCHEMA.replace("    vault_payment INTEGER,  -- 1: paid with the saved wallet (no buyer step). NULL: older row, unknown\n", ""))
    old.close()
    assert "vault_payment" not in columns(db)

    ledger = Ledger(db)
    ledger.append_event("first", {})
    assert "vault_payment" in columns(db)
    assert ledger._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert "idx_events_prev_hash" in indexes(ledger)

    again = Ledger(db)  # reopening changes nothing
    assert again._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert again.verify_chain() == ledger.verify_chain()


def test_already_forked_database_still_opens(tmp_path, caplog):
    """Written by an older version from two processes at once: two events share a predecessor."""
    db = tmp_path / "forked.db"
    old = sqlite3.connect(db)
    old.executescript(SCHEMA)
    for type_ in ("web.event", "mcp.event"):
        old.execute("INSERT INTO events (ts, type, payload, prev_hash, hash) VALUES (?,?,?,?,?)",
                    ("2026-01-01T00:00:00+00:00", type_, "{}", GENESIS, type_))
    old.commit()
    old.close()

    with caplog.at_level(logging.WARNING, logger="app.ledger"):
        ledger = Ledger(db)
    assert "forked" in caplog.text
    assert "idx_events_prev_hash" not in indexes(ledger)
    assert ledger._conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
    assert ledger.verify_chain()["valid"] is False  # Verify still reports the break
    ledger.append_event("still.writable", {})


def test_the_database_itself_refuses_a_second_event_after_the_same_head(tmp_path):
    ledger = Ledger(tmp_path / "mandate.db")
    head = ledger.append_event("first", {})["hash"]
    ledger.append_event("second", {})
    with pytest.raises(sqlite3.IntegrityError):
        ledger._conn.execute("INSERT INTO events (ts, type, payload, prev_hash, hash) VALUES ('t', 'fork', '{}', ?, 'x')", (head,))


def indexes(ledger: Ledger) -> set[str]:
    return {r["name"] for r in ledger._conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


def columns(db) -> set[str]:
    conn = sqlite3.connect(db)
    try:
        return {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    finally:
        conn.close()
