"""Wires the gateways together from settings: one per store (app/stores.py), per process."""

from __future__ import annotations

import os
import threading
from datetime import timedelta
from pathlib import Path

from .catalog import LocalCatalog
from .config import settings
from .gateway import MandateGateway
from .keystore import SERVER_KEY_NAMES, KeyStore, load_kek
from .ledger import Ledger
from .rails import make_rails
from .stores import Store, current_store, stores

_gateways: dict[str, MandateGateway] = {}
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


def _build(store: Store) -> MandateGateway:
    # Vercel has a read-only filesystem except for /tmp
    base = Path("/tmp/app-data") if os.getenv("VERCEL") else settings.data_dir
    data_dir = base / store.subdir if store.subdir else base

    data_dir.mkdir(parents=True, exist_ok=True)

    key_dir = data_dir / "keys"
    ledger = Ledger(data_dir / "mandate.db")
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
        rails=make_rails(data_dir, site_url=f"{settings.public_base_url}{store.prefix}"),
    )
