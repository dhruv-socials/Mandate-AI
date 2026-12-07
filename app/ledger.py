"""SQLite store: mandates, orders and a hash-chained, append-only audit log.

Each event stores the hash of the previous event, so editing or deleting any row
breaks the chain and verify_chain() reports the first broken sequence number.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Iterator

from .crypto import canonical_json, sha256_hex
from .models import utcnow

log = logging.getLogger(__name__)


def _ts(dt: datetime) -> str:
    """Fixed-width UTC timestamp, so stored values sort and compare correctly as text."""
    return dt.isoformat(timespec="microseconds")

GENESIS = "0" * 64
# Order states that count against the budget.
# Order statuses:
#   reserved -> awaiting_approval -> capturing -> captured   normal flow
#   reserved -> captured                                      saved-wallet payment
#   failed, cancelled, expired                                final, budget released
#   capturing        our capture call is running, or got no reliable answer
#   outcome_unknown  a saved-wallet payment PayPal may have taken without telling us
# The last two are held until confirmed with PayPal (MandateGateway.cleanup).
# Orders whose amount counts against the mandate budget:
COMMITTED_STATES = ("reserved", "awaiting_approval", "capturing", "captured", "outcome_unknown")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mandates (
    id TEXT PRIMARY KEY,
    jws TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    vault_id TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    payment_mandate_id TEXT PRIMARY KEY,
    mandate_id TEXT NOT NULL,
    paypal_order_id TEXT UNIQUE,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL,
    step_up INTEGER NOT NULL DEFAULT 0,
    approve_url TEXT,
    capture_id TEXT,
    cart_jws TEXT NOT NULL,
    request_jws TEXT NOT NULL,
    decision TEXT NOT NULL,
    vault_payment INTEGER,  -- 1: paid with the saved wallet (no buyer step). NULL: older row, unknown
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS nonces (
    nonce TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nonces_seen_at ON nonces(seen_at);
CREATE TABLE IF NOT EXISTS webhook_events (
    id TEXT PRIMARY KEY,          -- PayPal's event id (WH-...); PayPal retries deliveries
    received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    mandate_id TEXT,
    ref TEXT,
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
"""


def _add_vault_payment(conn: sqlite3.Connection) -> None:
    """v1: orders.vault_payment, added after the first release."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
    if "vault_payment" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN vault_payment INTEGER")


def _add_indexes(conn: sqlite3.Connection) -> None:
    """v2: indexes for the common lookups, and one audit chain enforced by the database.

    UNIQUE(prev_hash) means no two events can claim the same predecessor, so the chain
    cannot fork even if a future writer forgets to lock. A database that already forked
    (written by an older version from two processes) can't take the index; it still opens,
    and Verify keeps reporting where the chain broke.
    """
    conn.execute("CREATE INDEX IF NOT EXISTS idx_orders_mandate_status ON orders(mandate_id, status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_mandate ON events(mandate_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ref ON events(ref)")
    forked = conn.execute("SELECT prev_hash FROM events GROUP BY prev_hash HAVING COUNT(*) > 1 LIMIT 1").fetchone()
    if forked:
        log.warning("Audit chain is forked (two events follow %s); skipping its unique index. Verify will report the break.", forked["prev_hash"][:12])
    else:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_events_prev_hash ON events(prev_hash)")


# Run in order, once each. A database's PRAGMA user_version is the number it has had.
# Append new steps at the end; never edit or reorder one that has shipped.
MIGRATIONS: list[Callable[[sqlite3.Connection], None]] = [_add_vault_payment, _add_indexes]
SCHEMA_VERSION = len(MIGRATIONS)


class Ledger:
    def __init__(self, db_path: Path | str):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        # The web server and the MCP server open the same file; wait for each other's writes.
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        if self.db_path != ":memory:":
            # Readers don't block the writer (and vice versa) across processes.
            self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Bring databases created by older versions up to the current schema.

        Each step runs in its own write transaction and re-reads the version inside it,
        so two processes starting at once apply every step exactly once.
        """
        for version, step in enumerate(MIGRATIONS, start=1):
            with self.transaction() as conn:
                if conn.execute("PRAGMA user_version").fetchone()[0] >= version:
                    continue
                step(conn)
                conn.execute(f"PRAGMA user_version = {version}")

    # ---- transactions -------------------------------------------------
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Serialised write transaction: budget check and reservation happen atomically."""
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    # ---- audit log ----------------------------------------------------
    def append_event(self, type_: str, payload: dict[str, Any], mandate_id: str | None = None, ref: str | None = None) -> dict:
        """Add an event after the current head of the chain.

        Reading the head and inserting must be one write transaction: the lock only covers
        this process, and another process writing the same file could otherwise read the
        same head and fork the chain. Inside an open transaction() the event joins it and
        commits or rolls back with it.
        """
        with self._lock:
            own = not self._conn.in_transaction
            if own:
                self._conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
                prev = row["hash"] if row else GENESIS
                ts = utcnow().isoformat()
                body = canonical_json(payload)
                digest = sha256_hex(canonical_json({"ts": ts, "type": type_, "mandate_id": mandate_id, "ref": ref, "payload": body, "prev": prev}))
                cur = self._conn.execute(
                    "INSERT INTO events (ts, type, mandate_id, ref, payload, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
                    (ts, type_, mandate_id, ref, body, prev, digest),
                )
                if own:
                    self._conn.execute("COMMIT")
            except BaseException:
                if own and self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise
            return {"seq": cur.lastrowid, "ts": ts, "type": type_, "hash": digest}

    def events(self, mandate_id: str | None = None, ref: str | None = None, limit: int = 200) -> list[dict]:
        sql = "SELECT * FROM events"
        args: list[Any] = []
        clauses = []
        if mandate_id:
            clauses.append("mandate_id = ?")
            args.append(mandate_id)
        if ref:
            clauses.append("ref = ?")
            args.append(ref)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY seq DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def verify_chain(self) -> dict:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM events ORDER BY seq ASC").fetchall()
        prev = GENESIS
        for r in rows:
            expected = sha256_hex(canonical_json({"ts": r["ts"], "type": r["type"], "mandate_id": r["mandate_id"], "ref": r["ref"], "payload": r["payload"], "prev": prev}))
            if r["prev_hash"] != prev or r["hash"] != expected:
                return {"valid": False, "events": len(rows), "broken_at_seq": r["seq"]}
            prev = r["hash"]
        return {"valid": True, "events": len(rows), "head": prev}

    # ---- mandates ----------------------------------------------------
    def save_mandate(self, mandate_id: str, jws: str) -> None:
        with self._lock:
            self._conn.execute("INSERT INTO mandates (id, jws, created_at) VALUES (?,?,?)", (mandate_id, jws, utcnow().isoformat()))

    def get_mandate(self, mandate_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM mandates WHERE id = ?", (mandate_id,)).fetchone()
        return dict(row) if row else None

    def list_mandates(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM mandates ORDER BY created_at DESC").fetchall()]

    def set_mandate_status(self, mandate_id: str, status: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE mandates SET status = ? WHERE id = ?", (status, mandate_id))

    def set_vault_id(self, mandate_id: str, vault_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE mandates SET vault_id = ? WHERE id = ?", (vault_id, mandate_id))

    # ---- budget & orders ---------------------------------------------
    def committed(self, mandate_id: str, conn: sqlite3.Connection | None = None) -> Decimal:
        conn = conn or self._conn
        placeholders = ",".join("?" for _ in COMMITTED_STATES)
        rows = conn.execute(
            f"SELECT amount FROM orders WHERE mandate_id = ? AND status IN ({placeholders})",
            (mandate_id, *COMMITTED_STATES),
        ).fetchall()
        return sum((Decimal(r["amount"]) for r in rows), Decimal("0.00"))

    def captured(self, mandate_id: str) -> Decimal:
        with self._lock:
            rows = self._conn.execute("SELECT amount FROM orders WHERE mandate_id = ? AND status = 'captured'", (mandate_id,)).fetchall()
        return sum((Decimal(r["amount"]) for r in rows), Decimal("0.00"))

    def use_nonce(self, nonce: str, conn: sqlite3.Connection) -> bool:
        """Returns False if the nonce was already used (replayed request)."""
        try:
            conn.execute("INSERT INTO nonces (nonce, seen_at) VALUES (?,?)", (nonce, _ts(utcnow())))
            return True
        except sqlite3.IntegrityError:
            return False

    def prune_nonces(self, seen_before: datetime) -> int:
        """Delete nonces first seen before `seen_before`. Returns how many were deleted.

        Only safe once a replay of those requests would be rejected as stale anyway;
        the gateway decides that cut-off (see MandateGateway.cleanup).
        """
        with self._lock:
            return self._conn.execute("DELETE FROM nonces WHERE seen_at < ?", (_ts(seen_before),)).rowcount

    def webhook_seen(self, event_id: str) -> bool:
        with self._lock:
            return self._conn.execute("SELECT 1 FROM webhook_events WHERE id = ?", (event_id,)).fetchone() is not None

    def claim_webhook(self, event_id: str) -> bool:
        """Record an event id. False if it was already recorded (a repeated delivery)."""
        with self._lock:
            cur = self._conn.execute("INSERT OR IGNORE INTO webhook_events (id, received_at) VALUES (?,?)", (event_id, _ts(utcnow())))
        return cur.rowcount == 1

    def forget_webhook(self, event_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM webhook_events WHERE id = ?", (event_id,))

    def prune_webhooks(self, received_before: datetime) -> int:
        with self._lock:
            return self._conn.execute("DELETE FROM webhook_events WHERE received_at < ?", (_ts(received_before),)).rowcount

    def get_order_by_capture(self, capture_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM orders WHERE capture_id = ?", (capture_id,)).fetchone()
        return dict(row) if row else None

    def count_nonces(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM nonces").fetchone()[0]

    def get_order_by_payment_mandate(self, pm_id: str, conn: sqlite3.Connection | None = None) -> dict | None:
        conn = conn or self._conn
        row = conn.execute("SELECT * FROM orders WHERE payment_mandate_id = ?", (pm_id,)).fetchone()
        return dict(row) if row else None

    def get_order(self, paypal_order_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM orders WHERE paypal_order_id = ?", (paypal_order_id,)).fetchone()
        return dict(row) if row else None

    def insert_order(self, conn: sqlite3.Connection, **fields: Any) -> None:
        now = utcnow().isoformat()
        fields.setdefault("created_at", now)
        fields.setdefault("updated_at", now)
        cols = ",".join(fields)
        conn.execute(f"INSERT INTO orders ({cols}) VALUES ({','.join('?' for _ in fields)})", tuple(fields.values()))

    def update_order(self, payment_mandate_id: str, **fields: Any) -> None:
        fields["updated_at"] = utcnow().isoformat()
        sets = ",".join(f"{k} = ?" for k in fields)
        with self._lock:
            self._conn.execute(f"UPDATE orders SET {sets} WHERE payment_mandate_id = ?", (*fields.values(), payment_mandate_id))

    def transition(self, payment_mandate_id: str, from_status: str, **fields: Any) -> bool:
        """Update an order only if it is still in `from_status`. Returns False if it moved on.

        Used wherever two actors may race (sweeper vs. capture, sweeper in two processes),
        so a stale decision can never overwrite a newer state.
        """
        fields["updated_at"] = utcnow().isoformat()
        sets = ",".join(f"{k} = ?" for k in fields)
        with self._lock:
            cur = self._conn.execute(
                f"UPDATE orders SET {sets} WHERE payment_mandate_id = ? AND status = ?",
                (*fields.values(), payment_mandate_id, from_status),
            )
        return cur.rowcount == 1

    def orders_in_status(self, statuses: tuple[str, ...]) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM orders WHERE status IN ({','.join('?' for _ in statuses)}) ORDER BY created_at",
                statuses,
            ).fetchall()
        return [dict(r) for r in rows]

    def list_orders(self, mandate_id: str | None = None) -> list[dict]:
        with self._lock:
            if mandate_id:
                rows = self._conn.execute("SELECT * FROM orders WHERE mandate_id = ? ORDER BY created_at DESC", (mandate_id,)).fetchall()
            else:
                rows = self._conn.execute("SELECT * FROM orders ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]
