"""The gateway's records: mandates, orders and a hash-chained, append-only audit log.

Each event stores the hash of the previous event, so editing or deleting any row
breaks the chain and verify_chain() reports the first broken sequence number.

The records live in SQLite (a file, or memory) or in Postgres: see app/db.py.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from .crypto import b64url_decode, canonical_json, sha256_hex
from .db import Database, Transaction, open_database
from .models import utcnow
from .policy import Usage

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
#   outcome_unknown  a saved-wallet payment the provider may have taken without telling us
# The last two are held until confirmed with the payment provider (MandateGateway.cleanup).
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
    id TEXT PRIMARY KEY,          -- the provider's event id (PayPal: WH-...); providers retry deliveries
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


def _add_vault_payment(conn: Transaction) -> None:
    """v1: orders.vault_payment, added after the first release."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
    if "vault_payment" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN vault_payment INTEGER")


def _add_indexes(conn: Transaction) -> None:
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


def _add_tenancy(conn: Transaction) -> None:
    """v3: users, their signing keys and their agents; mandates get an owner.

    A mandate's owner is not trusted from this column alone: the gateway checks that the
    mandate is signed by a key registered to that owner (MandateGateway.load_intent).
    Mandates from older databases start with no owner and are assigned one by
    MandateGateway.assign_owners(), which re-verifies each signature first. Orders and
    audit events belong to whoever owns their mandate, so they get no column of their own
    (and nothing outside the event hash decides who sees an event).
    """
    conn.execute("""CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        is_demo INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        disabled_at TEXT
    )""")
    # Keys that sign a user's mandates. custody: 'server' (held by this server, demo) or
    # 'device' (held on the user's device; the server only ever sees the public key).
    conn.execute("""CREATE TABLE IF NOT EXISTS user_keys (
        did TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id),
        label TEXT NOT NULL,
        custody TEXT NOT NULL,
        created_at TEXT NOT NULL,
        revoked_at TEXT  -- a revoked key's mandates stop verifying. Nothing sets it yet (step 6)
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_user_keys_user ON user_keys(user_id)")
    # Agents a user can delegate mandates to. custody: 'server' (the built-in agent) or 'external'.
    conn.execute("""CREATE TABLE IF NOT EXISTS agents (
        id TEXT PRIMARY KEY,
        user_id TEXT NOT NULL REFERENCES users(id),
        did TEXT NOT NULL UNIQUE,
        label TEXT NOT NULL,
        custody TEXT NOT NULL,
        created_at TEXT NOT NULL,
        disabled_at TEXT
    )""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agents_user ON agents(user_id)")
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(mandates)")}
    for col in ("user_id", "issuer_did", "agent_did"):  # copied from the verified JWS
        if col not in cols:
            conn.execute(f"ALTER TABLE mandates ADD COLUMN {col} TEXT")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mandates_user ON mandates(user_id, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mandates_agent ON mandates(agent_did)")


def _add_rails(conn: Transaction) -> None:
    """v5: orders name the payment rail that carries them (app/rails); the provider's order id
    loses its PayPal-only name. Every older order was paid with PayPal."""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(orders)")}
    if "paypal_order_id" in cols:
        conn.execute("ALTER TABLE orders RENAME COLUMN paypal_order_id TO provider_order_id")
    if "rail" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN rail TEXT NOT NULL DEFAULT 'paypal'")


def _add_server_keys(conn: Transaction) -> None:
    """v4: the server's own signing keys, sealed with AES-256-GCM (see app/keystore.py)."""
    conn.execute("""CREATE TABLE IF NOT EXISTS server_keys (
        name TEXT PRIMARY KEY,       -- 'user' (the demo user), 'agent' (built-in), 'merchant'
        did TEXT NOT NULL UNIQUE,
        kek_id TEXT NOT NULL,        -- which key-encryption key sealed it
        nonce BLOB NOT NULL,
        sealed BLOB NOT NULL,        -- AES-256-GCM of the raw private key; AAD binds name, did, kek_id
        created_at TEXT NOT NULL
    )""")


# Run in order, once each. A database's PRAGMA user_version is the number it has had.
# Append new steps at the end; never edit or reorder one that has shipped. SCHEMA above is
# frozen (the first release's tables plus orders.vault_payment, which v1 adds to older files):
# new tables and columns go only in a step here, never in SCHEMA.
MIGRATIONS: list[Callable[[Transaction], None]] = [_add_vault_payment, _add_indexes, _add_tenancy, _add_server_keys, _add_rails]
SCHEMA_VERSION = len(MIGRATIONS)

# Postgres databases start at version 5 with this schema: the SQLite tables after every step
# above, in one go (no Postgres database is older than this). A later step is added to both:
# a function in MIGRATIONS for SQLite and its SQL in PG_MIGRATIONS (for version 6, 7, ...).
# Times and amounts stay TEXT, as in SQLite, so they sort, compare and hash the same way.
PG_BASELINE_VERSION = 5
PG_BASELINE = """
CREATE TABLE IF NOT EXISTS mandates (
    id TEXT PRIMARY KEY,
    jws TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    vault_id TEXT,
    created_at TEXT NOT NULL,
    user_id TEXT,
    issuer_did TEXT,
    agent_did TEXT
);
CREATE INDEX IF NOT EXISTS idx_mandates_user ON mandates(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_mandates_agent ON mandates(agent_did);
CREATE TABLE IF NOT EXISTS orders (
    payment_mandate_id TEXT PRIMARY KEY,
    mandate_id TEXT NOT NULL,
    provider_order_id TEXT UNIQUE,
    amount TEXT NOT NULL,
    currency TEXT NOT NULL,
    status TEXT NOT NULL,
    step_up INTEGER NOT NULL DEFAULT 0,
    approve_url TEXT,
    capture_id TEXT,
    cart_jws TEXT NOT NULL,
    request_jws TEXT NOT NULL,
    decision TEXT NOT NULL,
    vault_payment INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rail TEXT NOT NULL DEFAULT 'paypal'
);
CREATE INDEX IF NOT EXISTS idx_orders_mandate_status ON orders(mandate_id, status);
CREATE TABLE IF NOT EXISTS nonces (
    nonce TEXT PRIMARY KEY,
    seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_nonces_seen_at ON nonces(seen_at);
CREATE TABLE IF NOT EXISTS webhook_events (
    id TEXT PRIMARY KEY,
    received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ts TEXT NOT NULL,
    type TEXT NOT NULL,
    mandate_id TEXT,
    ref TEXT,
    payload TEXT NOT NULL,
    prev_hash TEXT NOT NULL UNIQUE,
    hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_mandate ON events(mandate_id);
CREATE INDEX IF NOT EXISTS idx_events_ref ON events(ref);
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    disabled_at TEXT
);
CREATE TABLE IF NOT EXISTS user_keys (
    did TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    label TEXT NOT NULL,
    custody TEXT NOT NULL,
    created_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_user_keys_user ON user_keys(user_id);
CREATE TABLE IF NOT EXISTS agents (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    did TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL,
    custody TEXT NOT NULL,
    created_at TEXT NOT NULL,
    disabled_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agents_user ON agents(user_id);
CREATE TABLE IF NOT EXISTS server_keys (
    name TEXT PRIMARY KEY,
    did TEXT NOT NULL UNIQUE,
    kek_id TEXT NOT NULL,
    nonce BYTEA NOT NULL,
    sealed BYTEA NOT NULL,
    created_at TEXT NOT NULL
);
"""
PG_MIGRATIONS: list[str] = []  # PG_MIGRATIONS[0] takes a database to version 6, and so on
assert PG_BASELINE_VERSION + len(PG_MIGRATIONS) == SCHEMA_VERSION, "a migration was added for one engine only"


class Ledger:
    def __init__(self, db: Database | Path | str):
        """`db`: an open Database, or where to open one (a SQLite path, ":memory:" or a postgres:// URL)."""
        self.db = db if isinstance(db, Database) else open_database(db)
        if self.db.kind == "sqlite":
            self.db.script(SCHEMA)
            self._migrate_sqlite()
        else:
            self._migrate_postgres()

    def _migrate_sqlite(self) -> None:
        """Bring databases created by older versions up to the current schema.

        Each step runs in its own write transaction and re-reads the version inside it,
        so two processes starting at once apply every step exactly once.
        """
        for version, step in enumerate(MIGRATIONS, start=1):
            with self.transaction() as conn:
                if conn.execute("PRAGMA user_version").fetchone()["user_version"] >= version:  # type: ignore[index]
                    continue
                step(conn)
                conn.execute(f"PRAGMA user_version = {version}")

    def _migrate_postgres(self) -> None:
        """Create the tables on first use, then apply later steps. Under the write lock, so
        several server instances starting at once apply each step once."""
        with self.transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            row = conn.execute("SELECT version FROM schema_version").fetchone()
            version = row["version"] if row else 0
            if version < PG_BASELINE_VERSION:
                for statement in PG_BASELINE.split(";"):
                    if statement.strip():
                        conn.execute(statement)
                version = PG_BASELINE_VERSION
            for number, sql in enumerate(PG_MIGRATIONS, start=PG_BASELINE_VERSION + 1):
                if version < number:
                    for statement in sql.split(";"):
                        if statement.strip():
                            conn.execute(statement)
                    version = number
            if row is None:
                conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
            elif row["version"] != version:
                conn.execute("UPDATE schema_version SET version = ?", (version,))

    def schema_version(self) -> int:
        if self.db.kind == "sqlite":
            return self.db.execute("PRAGMA user_version").fetchone()["user_version"]  # type: ignore[index]
        return self.db.execute("SELECT version FROM schema_version").fetchone()["version"]  # type: ignore[index]

    # ---- transactions -------------------------------------------------
    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        """Serialised write transaction: budget check and reservation happen atomically.
        Ledger calls made inside it on the same thread join it."""
        with self.db.transaction() as tx:
            yield tx

    # ---- audit log ----------------------------------------------------
    def append_event(self, type_: str, payload: dict[str, Any], mandate_id: str | None = None, ref: str | None = None) -> dict:
        """Add an event after the current head of the chain.

        Reading the head and inserting must be one write transaction, so two writers (threads,
        processes or server instances) can't read the same head and fork the chain. Inside an
        open transaction() the event joins it and commits or rolls back with it.
        """
        with self.transaction() as conn:
            row = conn.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
            prev = row["hash"] if row else GENESIS
            ts = utcnow().isoformat()
            body = canonical_json(payload)
            digest = sha256_hex(canonical_json({"ts": ts, "type": type_, "mandate_id": mandate_id, "ref": ref, "payload": body, "prev": prev}))
            inserted = conn.execute(
                "INSERT INTO events (ts, type, mandate_id, ref, payload, prev_hash, hash) VALUES (?,?,?,?,?,?,?) RETURNING seq",
                (ts, type_, mandate_id, ref, body, prev, digest),
            ).fetchone()
        return {"seq": inserted["seq"] if inserted else None, "ts": ts, "type": type_, "hash": digest}

    def events(self, mandate_id: str | None = None, ref: str | None = None, limit: int = 200,
               user_id: str | None = None, type_: str | None = None) -> list[dict]:
        """Newest first. With user_id: only events on that user's mandates."""
        sql = "SELECT * FROM events"
        args: list[Any] = []
        clauses = []
        if mandate_id:
            clauses.append("mandate_id = ?")
            args.append(mandate_id)
        if ref:
            clauses.append("ref = ?")
            args.append(ref)
        if user_id:
            clauses.append("mandate_id IN (SELECT id FROM mandates WHERE user_id = ?)")
            args.append(user_id)
        if type_:
            clauses.append("type = ?")
            args.append(type_)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY seq DESC LIMIT ?"
        args.append(limit)
        rows = self.db.execute(sql, args).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    def verify_chain(self) -> dict:
        rows = self.db.execute("SELECT * FROM events ORDER BY seq ASC").fetchall()
        prev = GENESIS
        for r in rows:
            expected = sha256_hex(canonical_json({"ts": r["ts"], "type": r["type"], "mandate_id": r["mandate_id"], "ref": r["ref"], "payload": r["payload"], "prev": prev}))
            if r["prev_hash"] != prev or r["hash"] != expected:
                return {"valid": False, "events": len(rows), "broken_at_seq": r["seq"]}
            prev = r["hash"]
        return {"valid": True, "events": len(rows), "head": prev}

    # ---- users, keys and agents ---------------------------------------
    def ensure_user(self, user_id: str, display_name: str, is_demo: bool = False) -> None:
        self.db.execute("INSERT INTO users (id, display_name, is_demo, created_at) VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                               (user_id, display_name, int(is_demo), utcnow().isoformat()))

    def get_user(self, user_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None

    def register_user_key(self, did: str, user_id: str, label: str, custody: str) -> None:
        """Register a key that signs `user_id`'s mandates. Idempotent; a key has one owner for good."""
        with self.transaction() as conn:
            conn.execute("INSERT INTO user_keys (did, user_id, label, custody, created_at) VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",
                         (did, user_id, label, custody, utcnow().isoformat()))
            owner = conn.execute("SELECT user_id FROM user_keys WHERE did = ?", (did,)).fetchone()["user_id"]  # type: ignore[index]
        if owner != user_id:
            raise ValueError(f"key {did[:24]}... already belongs to another user")

    def get_user_key(self, did: str) -> dict | None:
        row = self.db.execute("SELECT * FROM user_keys WHERE did = ?", (did,)).fetchone()
        return dict(row) if row else None

    def key_of(self, user_id: str) -> str | None:
        """The DID of `user_id`'s first active key, if they have one yet (nothing is created)."""
        row = self.db.execute("SELECT did FROM user_keys WHERE user_id = ? AND revoked_at IS NULL ORDER BY created_at LIMIT 1",
                              (user_id,)).fetchone()
        return row["did"] if row else None

    def register_agent(self, agent_id: str, user_id: str, did: str, label: str, custody: str) -> None:
        """Register an agent for `user_id`. Idempotent; an agent key belongs to one user for good."""
        with self.transaction() as conn:
            conn.execute("INSERT INTO agents (id, user_id, did, label, custody, created_at) VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                         (agent_id, user_id, did, label, custody, utcnow().isoformat()))
            row = conn.execute("SELECT id, user_id FROM agents WHERE did = ?", (did,)).fetchone()
        if row is None or row["user_id"] != user_id or row["id"] != agent_id:
            raise ValueError(f"agent {did[:24]}... is already registered differently")

    def get_agent(self, did: str) -> dict | None:
        row = self.db.execute("SELECT * FROM agents WHERE did = ?", (did,)).fetchone()
        return dict(row) if row else None

    # ---- mandates ----------------------------------------------------
    def save_mandate(self, mandate_id: str, jws: str, user_id: str, issuer_did: str, agent_did: str) -> None:
        self.db.execute("INSERT INTO mandates (id, jws, created_at, user_id, issuer_did, agent_did) VALUES (?,?,?,?,?,?)",
                               (mandate_id, jws, utcnow().isoformat(), user_id, issuer_did, agent_did))

    def get_mandate(self, mandate_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM mandates WHERE id = ?", (mandate_id,)).fetchone()
        return dict(row) if row else None

    def list_mandates(self, user_id: str) -> list[dict]:
        rows = self.db.execute("SELECT * FROM mandates WHERE user_id = ? ORDER BY created_at DESC", (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def unowned_mandates(self) -> list[dict]:
        """Mandates from before owners existed, not yet assigned one (or never assignable)."""
        rows = self.db.execute("SELECT * FROM mandates WHERE user_id IS NULL AND status != 'quarantined'").fetchall()
        return [dict(r) for r in rows]

    def assign_owner(self, mandate_id: str, user_id: str, issuer_did: str, agent_did: str) -> bool:
        """Set an unowned mandate's owner. Never changes an owner once set."""
        cur = self.db.execute(
                "UPDATE mandates SET user_id = ?, issuer_did = ?, agent_did = ? WHERE id = ? AND user_id IS NULL AND status != 'quarantined'",
                (user_id, issuer_did, agent_did, mandate_id))
        return cur.rowcount == 1

    def quarantine_mandate(self, mandate_id: str) -> bool:
        """Hide an unowned mandate for good: shown to no one, never spendable. The row is kept."""
        cur = self.db.execute("UPDATE mandates SET status = 'quarantined' WHERE id = ? AND user_id IS NULL", (mandate_id,))
        return cur.rowcount == 1

    def transition_mandate(self, mandate_id: str, from_status: str, to_status: str) -> bool:
        """Change a mandate's status only if it is still `from_status` (e.g. two tabs amending at once)."""
        cur = self.db.execute("UPDATE mandates SET status = ? WHERE id = ? AND status = ?", (to_status, mandate_id, from_status))
        return cur.rowcount == 1

    def set_mandate_status(self, mandate_id: str, status: str) -> None:
        self.db.execute("UPDATE mandates SET status = ? WHERE id = ?", (status, mandate_id))

    def set_vault_id(self, mandate_id: str, vault_id: str) -> None:
        self.db.execute("UPDATE mandates SET vault_id = ? WHERE id = ?", (vault_id, mandate_id))

    # ---- budget & orders ---------------------------------------------
    @staticmethod
    def _sum(conn: Database | Transaction, mandate_ids: str | Sequence[str], statuses: tuple[str, ...], since: datetime | None) -> Decimal:
        ids = [mandate_ids] if isinstance(mandate_ids, str) else list(mandate_ids)
        rows = conn.execute(
            f"SELECT amount, created_at FROM orders WHERE mandate_id IN ({','.join('?' for _ in ids)}) "
            f"AND status IN ({','.join('?' for _ in statuses)})",
            (*ids, *statuses),
        ).fetchall()
        # Compared as datetimes, not strings: isoformat() drops the microseconds when they are 0.
        return sum((Decimal(r["amount"]) for r in rows if since is None or datetime.fromisoformat(r["created_at"]) >= since),
                   Decimal("0.00"))

    def committed(self, mandate_ids: str | Sequence[str], conn: Transaction | None = None, since: datetime | None = None) -> Decimal:
        """Money held or spent under these mandates (one, or every version of one). With `since`,
        only orders created from then on: the current period of a weekly or monthly budget."""
        if conn is not None:
            return self._sum(conn, mandate_ids, COMMITTED_STATES, since)
        return self._sum(self.db, mandate_ids, COMMITTED_STATES, since)

    def usage(self, mandate_ids: str | Sequence[str], conn: Transaction | None = None, *,
              period_start: datetime | None = None, day_start: datetime | None = None) -> Usage:
        """What the policy counts: money held or spent in the budget period, purchases and spend
        since `day_start`, and spend per category in the budget period.

        Categories come from each order's merchant-signed cart, which was verified when the order
        was made, so no column has to repeat them.
        """
        ids = [mandate_ids] if isinstance(mandate_ids, str) else list(mandate_ids)
        rows = (conn or self.db).execute(
            f"SELECT amount, created_at, cart_jws FROM orders WHERE mandate_id IN ({','.join('?' for _ in ids)}) "
            f"AND status IN ({','.join('?' for _ in COMMITTED_STATES)})",
            (*ids, *COMMITTED_STATES),
        ).fetchall()
        u = Usage()
        for r in rows:
            created = datetime.fromisoformat(r["created_at"])
            amount = Decimal(r["amount"])
            if day_start is not None and created >= day_start:
                u.purchases_today += 1
                u.spent_today += amount
            if period_start is not None and created < period_start:
                continue
            u.committed += amount
            for item in json.loads(b64url_decode(r["cart_jws"].split(".")[1])).get("items", []):
                line = (Decimal(str(item["unit_price"])) * int(item["quantity"])).quantize(Decimal("0.01"))
                u.by_category[item["category"]] = u.by_category.get(item["category"], Decimal("0.00")) + line
        return u

    # The circuit breaker. Its state is in the audit log: a mandate.paused event, then perhaps a
    # mandate.resumed one. It belongs to one version: signing new limits starts unpaused.
    def is_paused(self, mandate_id: str, conn: Transaction | None = None) -> bool:
        row = (conn or self.db).execute(
            "SELECT type FROM events WHERE mandate_id = ? AND type IN ('mandate.paused','mandate.resumed') ORDER BY seq DESC LIMIT 1",
            (mandate_id,),
        ).fetchone()
        return row is not None and row["type"] == "mandate.paused"

    def recent_blocks(self, mandate_id: str, since: datetime, conn: Transaction | None = None) -> int:
        """Blocked attempts that count toward the circuit breaker: the policy's refusals of the
        delegated agent's own, never-before-seen requests, since `since` and since the last resume.

        Refusals that someone else can cause are left out, so nobody but the agent can pause it:
        another agent's requests, replays, and anything refused before the request was known to
        come from the delegated agent.
        """
        db = conn or self.db
        # after the last resume by position in the log, not by time: clocks can give two events one time
        resumed = db.execute("SELECT seq FROM events WHERE mandate_id = ? AND type = 'mandate.resumed' ORDER BY seq DESC LIMIT 1",
                             (mandate_id,)).fetchone()
        n = 0
        for r in db.execute("SELECT ts, payload FROM events WHERE mandate_id = ? AND type = 'purchase.denied' AND seq > ?",
                            (mandate_id, resumed["seq"] if resumed else 0)):
            if datetime.fromisoformat(r["ts"]) < since:
                continue
            rules = (json.loads(r["payload"]).get("decision") or {}).get("rules")
            if rules and not {"request.replay", "mandate.paused"} & set(rules):
                n += 1
        return n

    def captured(self, mandate_ids: str | Sequence[str], since: datetime | None = None) -> Decimal:
        return self._sum(self.db, mandate_ids, ("captured",), since)

    def use_nonce(self, nonce: str, conn: Transaction) -> bool:
        """Returns False if the nonce was already used (replayed request). No error is raised
        for a repeat: on Postgres an error would abort the purchase's whole transaction."""
        cur = conn.execute("INSERT INTO nonces (nonce, seen_at) VALUES (?,?) ON CONFLICT DO NOTHING", (nonce, _ts(utcnow())))
        return cur.rowcount == 1

    def prune_nonces(self, seen_before: datetime) -> int:
        """Delete nonces first seen before `seen_before`. Returns how many were deleted.

        Only safe once a replay of those requests would be rejected as stale anyway;
        the gateway decides that cut-off (see MandateGateway.cleanup).
        """
        return self.db.execute("DELETE FROM nonces WHERE seen_at < ?", (_ts(seen_before),)).rowcount

    def webhook_seen(self, event_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM webhook_events WHERE id = ?", (event_id,)).fetchone() is not None

    def claim_webhook(self, event_id: str) -> bool:
        """Record an event id. False if it was already recorded (a repeated delivery)."""
        cur = self.db.execute("INSERT INTO webhook_events (id, received_at) VALUES (?,?) ON CONFLICT DO NOTHING", (event_id, _ts(utcnow())))
        return cur.rowcount == 1

    def forget_webhook(self, event_id: str) -> None:
        self.db.execute("DELETE FROM webhook_events WHERE id = ?", (event_id,))

    def prune_webhooks(self, received_before: datetime) -> int:
        return self.db.execute("DELETE FROM webhook_events WHERE received_at < ?", (_ts(received_before),)).rowcount

    def get_order_by_capture(self, capture_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM orders WHERE capture_id = ?", (capture_id,)).fetchone()
        return dict(row) if row else None

    def count_nonces(self) -> int:
        return self.db.execute("SELECT COUNT(*) AS n FROM nonces").fetchone()["n"]  # type: ignore[index]

    def get_order_by_payment_mandate(self, pm_id: str, conn: Transaction | None = None) -> dict | None:
        source: Database | Transaction = conn if conn is not None else self.db
        row = source.execute("SELECT * FROM orders WHERE payment_mandate_id = ?", (pm_id,)).fetchone()
        return dict(row) if row else None

    def get_order(self, provider_order_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM orders WHERE provider_order_id = ?", (provider_order_id,)).fetchone()
        return dict(row) if row else None

    def insert_order(self, conn: Transaction, **fields: Any) -> None:
        now = utcnow().isoformat()
        fields.setdefault("created_at", now)
        fields.setdefault("updated_at", now)
        cols = ",".join(fields)
        conn.execute(f"INSERT INTO orders ({cols}) VALUES ({','.join('?' for _ in fields)})", tuple(fields.values()))

    def update_order(self, payment_mandate_id: str, **fields: Any) -> None:
        fields["updated_at"] = utcnow().isoformat()
        sets = ",".join(f"{k} = ?" for k in fields)
        self.db.execute(f"UPDATE orders SET {sets} WHERE payment_mandate_id = ?", (*fields.values(), payment_mandate_id))

    def transition(self, payment_mandate_id: str, from_status: str, **fields: Any) -> bool:
        """Update an order only if it is still in `from_status`. Returns False if it moved on.

        Used wherever two actors may race (sweeper vs. capture, sweeper in two processes),
        so a stale decision can never overwrite a newer state.
        """
        fields["updated_at"] = utcnow().isoformat()
        sets = ",".join(f"{k} = ?" for k in fields)
        cur = self.db.execute(
                f"UPDATE orders SET {sets} WHERE payment_mandate_id = ? AND status = ?",
                (*fields.values(), payment_mandate_id, from_status),
            )
        return cur.rowcount == 1

    def orders_in_status(self, statuses: tuple[str, ...]) -> list[dict]:
        rows = self.db.execute(
                f"SELECT * FROM orders WHERE status IN ({','.join('?' for _ in statuses)}) ORDER BY created_at",
                statuses,
            ).fetchall()
        return [dict(r) for r in rows]

    def list_orders(self, mandate_id: str | None = None, user_id: str | None = None) -> list[dict]:
        """Newest first. With user_id: only orders on that user's mandates."""
        sql, args = "SELECT * FROM orders", []
        clauses = []
        if mandate_id:
            clauses.append("mandate_id = ?")
            args.append(mandate_id)
        if user_id:
            clauses.append("mandate_id IN (SELECT id FROM mandates WHERE user_id = ?)")
            args.append(user_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        rows = self.db.execute(sql + " ORDER BY created_at DESC", args).fetchall()
        return [dict(r) for r in rows]
