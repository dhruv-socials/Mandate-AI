"""Wires the gateway together from settings. One instance per process."""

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
from .paypal import make_client

_gateway: MandateGateway | None = None
_lock = threading.Lock()


def get_gateway() -> MandateGateway:
    """Build the gateway once. The lock stops parallel first requests from racing."""
    global _gateway
    if _gateway is None:
        with _lock:
            if _gateway is None:
                _gateway = _build()
    return _gateway


def _build() -> MandateGateway:
    # Vercel has a read-only filesystem except for /tmp
    data_dir = Path("/tmp/app-data") if os.getenv("VERCEL") else settings.data_dir

    data_dir.mkdir(parents=True, exist_ok=True)

    key_dir = data_dir / "keys"
    ledger = Ledger(data_dir / "mandate.db")
    keys = KeyStore(ledger, load_kek(settings.mandate_kek, key_dir / "kek", allow_generate=settings.demo_mode))
    for name in SERVER_KEY_NAMES:  # plaintext PEM keys from older versions move into the keystore once
        keys.import_pem(name, key_dir / f"{name}.pem")

    return MandateGateway(
        ledger=ledger,
        paypal=make_client(data_dir),
        catalog=LocalCatalog(settings.catalog_path),
        # Demo simplification: the user's "device key" lives on the server (sealed at rest).
        # Roadmap step 5 moves it to the user's device.
        user=keys.identity("user"),
        agent=keys.identity("agent"),
        merchant_identity=keys.identity("merchant"),
        vault_enabled=settings.vault_enabled,
        approval_timeout=timedelta(minutes=settings.approval_timeout_minutes),
    )
