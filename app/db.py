"""Where the gateway's data lives: a SQLite file (the default, nothing to set up) or Postgres.

open_database(target) picks the engine from the target: a file path or ":memory:" opens SQLite,
a postgres:// URL opens Postgres. Both give the same small interface, so the ledger, the key
store and the checkout simulators write their SQL once:

- `?` placeholders (translated for Postgres), rows as dicts
- `INSERT ... ON CONFLICT DO NOTHING` and `RETURNING`, which both engines run
- db.execute(sql, args) runs one statement; inside db.transaction() it joins that transaction
- db.transaction() is a write transaction that holds the store's write lock until it ends, so a
  budget check and the reservation after it can't interleave with another writer. SQLite does
  this with BEGIN IMMEDIATE; Postgres with a transaction-scoped advisory lock, which also holds
  across every server instance using the database.

On Postgres each store keeps its tables in its own schema (store_us, store_in), the way each
store has its own folder with SQLite.
"""
from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
from typing import Any

Args = Sequence[Any]


class DatabaseError(Exception):
    """A storage failure, whichever engine raised it."""


class IntegrityError(DatabaseError):
    """A constraint said no: a duplicate key, a missing parent row."""


class Result:
    """What a statement returned: its rows (as dicts) and how many rows it changed."""

    def __init__(self, rows: list[dict], rowcount: int):
        self.rows = rows
        self.rowcount = rowcount

    def fetchone(self) -> dict | None:
        return self.rows[0] if self.rows else None

    def fetchall(self) -> list[dict]:
        return self.rows

    def __iter__(self) -> Iterator[dict]:
        return iter(self.rows)


class Transaction:
    """The handle db.transaction() yields: statements run inside that transaction."""

    def __init__(self, run):
        self._run = run

    def execute(self, sql: str, args: Args = ()) -> Result:
        return self._run(sql, args)


class Database:
    kind = ""

    def __init__(self) -> None:
        self._local = threading.local()

    def current(self) -> Transaction | None:
        """This thread's open transaction, if it is inside one."""
        return getattr(self._local, "tx", None)

    def execute(self, sql: str, args: Args = ()) -> Result:
        tx = self.current()
        return tx.execute(sql, args) if tx else self._once(sql, args)

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        tx = self.current()
        if tx is not None:  # already inside one on this thread: join it
            yield tx
            return
        with self._begin() as tx:
            self._local.tx = tx
            try:
                yield tx
            finally:
                self._local.tx = None

    def script(self, sql: str) -> None:
        """Run several statements with no arguments, e.g. a schema."""
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def _once(self, sql: str, args: Args) -> Result:
        raise NotImplementedError

    def _begin(self):
        raise NotImplementedError


# ----------------------------------------------------------------------------- SQLite
class SQLiteDatabase(Database):
    """One file (or memory), one connection. Every statement and every transaction holds the
    lock, so threads take turns; BEGIN IMMEDIATE makes other processes on the file wait too."""

    kind = "sqlite"

    def __init__(self, path: str | Path):
        super().__init__()
        if sqlite3.sqlite_version_info < (3, 35):
            raise DatabaseError(f"SQLite {sqlite3.sqlite_version} is too old: 3.35 or newer is needed (for RETURNING).")
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        # The web server and the MCP server open the same file; wait for each other's writes.
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self._conn.execute("PRAGMA foreign_keys = ON")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL")  # readers don't block the writer, across processes

    def _run(self, sql: str, args: Args) -> Result:
        try:
            cur = self._conn.execute(sql, tuple(args))
            rows = [dict(r) for r in cur.fetchall()] if cur.description else []
            return Result(rows, cur.rowcount)  # with RETURNING, rowcount is known once the rows are read
        except sqlite3.IntegrityError as exc:
            raise IntegrityError(str(exc)) from exc
        except sqlite3.Error as exc:
            raise DatabaseError(str(exc)) from exc

    def _once(self, sql: str, args: Args) -> Result:
        with self._lock:
            return self._run(sql, args)

    @contextmanager
    def _begin(self) -> Iterator[Transaction]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield Transaction(self._run)
                self._conn.execute("COMMIT")
            except BaseException:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def script(self, sql: str) -> None:
        with self._lock:
            self._conn.executescript(sql)

    def close(self) -> None:
        with self._lock:
            self._conn.close()


# ----------------------------------------------------------------------------- Postgres
_SCHEMA_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


@lru_cache(maxsize=512)
def _pg_sql(sql: str) -> str:
    """SQLite-style ? placeholders to psycopg's %s (a literal % doubled)."""
    return sql.replace("%", "%%").replace("?", "%s")


def _pg_args(args: Args) -> tuple:
    # Flags are stored as 0/1, as SQLite stores them; Postgres won't put a boolean in an INTEGER column.
    return tuple(int(a) if isinstance(a, bool) else a for a in args)


class PostgresDatabase(Database):
    """A small connection pool. Each transaction first points search_path at the store's schema
    (SET LOCAL, so it works through Neon's transaction-mode pooler), and a write transaction
    takes the store's advisory lock."""

    kind = "postgres"

    def __init__(self, url: str, schema: str):
        super().__init__()
        try:
            import psycopg
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError as exc:  # pragma: no cover - both are in requirements.txt
            raise DatabaseError("DATABASE_URL is set but psycopg isn't installed: pip install -r requirements.txt") from exc
        if not _SCHEMA_NAME.match(schema):
            raise DatabaseError(f"{schema!r} is not a usable schema name (lower-case letters, digits and _)")
        self._psycopg = psycopg
        self.schema = schema
        self._lock_key = int.from_bytes(sha256(f"mandate-ai/write-lock/{schema}".encode()).digest()[:8], "big", signed=True)
        self._pool = ConnectionPool(
            url, min_size=0, max_size=5, max_idle=60, timeout=15, open=True, name=f"mandate-{schema}",
            check=ConnectionPool.check_connection,  # a connection the server dropped while idle is replaced, not handed out
            # prepare_threshold=None: no server-side prepared statements, which a transaction-mode pooler can't keep
            kwargs={"row_factory": dict_row, "prepare_threshold": None, "connect_timeout": 10},
        )

    def _runner(self, conn):
        def run(sql: str, args: Args) -> Result:
            try:
                cur = conn.execute(_pg_sql(sql), _pg_args(args))
                rows = cur.fetchall() if cur.description else []
                return Result(list(rows), cur.rowcount)
            except self._psycopg.IntegrityError as exc:
                raise IntegrityError(str(exc)) from exc
            except self._psycopg.Error as exc:
                raise DatabaseError(str(exc)) from exc
        return run

    @contextmanager
    def _connection(self, lock: bool) -> Iterator[Any]:
        try:
            with self._pool.connection() as conn, conn.transaction():
                conn.execute(f"SET LOCAL search_path TO {self.schema}")
                if lock:
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (self._lock_key,))
                yield conn
        except self._psycopg.IntegrityError as exc:
            raise IntegrityError(str(exc)) from exc
        except self._psycopg.Error as exc:
            raise DatabaseError(str(exc)) from exc
        except self._pool_errors() as exc:
            raise DatabaseError(f"No database connection: {exc}") from exc

    def _pool_errors(self) -> tuple[type[BaseException], ...]:
        from psycopg_pool import PoolTimeout
        return (PoolTimeout,)

    def _once(self, sql: str, args: Args) -> Result:
        with self._connection(lock=False) as conn:
            return self._runner(conn)(sql, args)

    @contextmanager
    def _begin(self) -> Iterator[Transaction]:
        with self._connection(lock=True) as conn:
            yield Transaction(self._runner(conn))

    def script(self, sql: str) -> None:
        with self._connection(lock=True) as conn:
            conn.execute(sql)

    def ensure_schema(self) -> None:
        """Create the store's schema if it isn't there. Under the write lock, so two instances
        starting at once don't race to create it."""
        with self._connection(lock=True) as conn:
            conn.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")

    def drop_schema(self) -> None:
        """Delete the store's schema and everything in it (tests use this to clean up)."""
        with self._connection(lock=True) as conn:
            conn.execute(f"DROP SCHEMA IF EXISTS {self.schema} CASCADE")

    def close(self) -> None:
        self._pool.close()


# ----------------------------------------------------------------------------- choosing
def is_postgres_url(target: str | Path) -> bool:
    return isinstance(target, str) and target.startswith(("postgres://", "postgresql://"))


def open_database(target: str | Path, schema: str = "public") -> Database:
    """SQLite for a path or ":memory:", Postgres for a postgres:// URL (tables in `schema`)."""
    if is_postgres_url(target):
        db = PostgresDatabase(str(target), schema)
        db.ensure_schema()
        return db
    return SQLiteDatabase(target)
