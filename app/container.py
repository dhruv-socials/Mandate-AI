"""Wires the gateways together from settings: one per store (app/stores.py), per process."""

from __future__ import annotations

import os
import threading
from datetime import timedelta
from pathlib import Path

from .catalog import LocalCatalog
from .config import settings
from .db import Database, open_database
from .gateway import MandateGateway
from .keystore import SERVER_KEY_NAMES, KeyStore, KeystoreError, load_kek
from .ledger import Ledger
from .rails import make_rails
from .stores import Store, current_store, stores

_gateways: dict[str, MandateGateway] = {}
_databases: list[Database] = []
_lock = threading.Lock()


def get_gateway(store: str | None = None) -> MandateGateway:
    """The gateway of a store (default: the current request's), built once. The lock stops
    parallel first requests from racing."""
    st = stores()[store] if store else current_store()
    gw = _gateways.get(st.code)
    if gw is None:
        with _lock:
            gw = _gateways.get(st.code)
            if gw is None:
                gw = _gateways[st.code] = _build(st)
    return gw


def store_database(store: Store) -> Database | None:
    """The store's Postgres schema when DATABASE_URL is set; None means SQLite files."""
    if not settings.database_url:
        return None
    return open_database(settings.database_url, schema=f"{settings.database_schema_prefix}{store.code}")


def store_data_dir(store: Store) -> Path:
    # Vercel has a read-only filesystem except for /tmp
    base = Path("/tmp/app-data") if os.getenv("VERCEL") else settings.data_dir
    return base / store.subdir if store.subdir else base


def _build(store: Store) -> MandateGateway:
    # Every server instance must open the keys with the same KEK, so with a shared database
    # none may invent one: MANDATE_KEK is required (checked before connecting).
    if settings.database_url and not settings.mandate_kek.strip():
        raise KeystoreError("DATABASE_URL is set, so MANDATE_KEK must be set too: every server instance opens the "
                            "stored keys with it. Make one with: python -m app.keystore new-kek")
    db = store_database(store)
    data_dir = store_data_dir(store)
    key_dir = data_dir / "keys"
    if db is not None:
        _databases.append(db)
        ledger = Ledger(db)
        keys = KeyStore(ledger, load_kek(settings.mandate_kek, key_dir / "kek", allow_generate=False))
    else:
        data_dir.mkdir(parents=True, exist_ok=True)
        ledger = Ledger(data_dir / "mandate.db")
        _databases.append(ledger.db)
        keys = KeyStore(ledger, load_kek(settings.mandate_kek, key_dir / "kek", allow_generate=settings.demo_mode))
        for name in SERVER_KEY_NAMES:  # plaintext PEM keys from older versions move into the keystore once
            keys.import_pem(name, key_dir / f"{name}.pem")

    return MandateGateway(
        ledger=ledger,
        catalog=LocalCatalog(store.catalog_path),
        # Demo simplification: the user's "device key" lives on the server (sealed at rest).
        # Roadmap step 5 moves it to the user's device.
        user=keys.identity("user"),
        agent=keys.identity("agent"),
        merchant_identity=keys.identity("merchant"),
        vault_enabled=settings.vault_enabled,
        approval_timeout=timedelta(minutes=settings.approval_timeout_minutes),
        rails=make_rails(db if db is not None else data_dir, site_url=f"{settings.public_base_url}{store.prefix}"),
        keys=keys,  # visitors of the public demo get keys of their own (VISITOR_SANDBOXES)
    )


def close_all() -> None:
    """Close every store's database (the server is stopping, or a test is done with it)."""
    with _lock:
        for db in _databases:
            db.close()
        _databases.clear()
        _gateways.clear()
