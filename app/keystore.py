"""Keys the server holds (the demo user, the built-in agent, the merchant), sealed at rest.

Each private key is stored in the database encrypted with AES-256-GCM under a
key-encryption key (KEK) that is not in the database: `MANDATE_KEK`, or in demo mode a
file generated once in the data folder. A copy of the database alone reveals no key.
The seal is bound to the key's name, its DID and the KEK's id, so a sealed key moved to
another row, or opened under another KEK, fails instead of silently signing as someone else.

    python -m app.keystore new-kek      print a fresh KEK for MANDATE_KEK
    python -m app.keystore rotate       re-seal every key from MANDATE_KEK to MANDATE_KEK_NEW
"""
from __future__ import annotations

import base64
import binascii
import logging
import os
import sys
import time
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .crypto import Identity, b64url, sha256_hex
from .ledger import Ledger
from .models import utcnow

log = logging.getLogger(__name__)

KEK_BYTES = 32
SERVER_KEY_NAMES = ("user", "agent", "merchant")


class KeystoreError(Exception):
    """The keys can't be opened: missing or wrong KEK, or a damaged/edited sealed key."""


# ----------------------------------------------------------------------------- the KEK
def new_kek() -> str:
    return b64url(os.urandom(KEK_BYTES))


def parse_kek(text: str, source: str = "MANDATE_KEK") -> bytes:
    """A KEK is 32 random bytes, written as base64 (standard or URL-safe, padding optional).
    `source` names where the text came from, for the error message."""
    raw = text.strip()
    try:
        kek = base64.b64decode(raw.replace("-", "+").replace("_", "/") + "=" * (-len(raw) % 4), validate=True)
    except (binascii.Error, ValueError):
        kek = b""
    if len(kek) != KEK_BYTES:
        raise KeystoreError(f"{source} must be {KEK_BYTES} random bytes in base64 (AES-256). "
                            "Make one with: python -m app.keystore new-kek")
    return kek


def kek_id(kek: bytes) -> str:
    """A short fingerprint, stored next to each sealed key to tell which KEK sealed it."""
    return sha256_hex(b"mandate-ai/kek-id/v1|" + kek)[:16]


def load_kek(configured: str, kek_file: Path, allow_generate: bool) -> bytes:
    """MANDATE_KEK if set. Otherwise, in demo mode only, a KEK file in the data folder.

    That file sits next to the database, so it protects copies of the database (backups,
    a file sent by mistake) but not the server's disk: set MANDATE_KEK, kept somewhere
    else, for anything real.
    """
    if configured.strip():
        return parse_kek(configured)
    if not allow_generate:
        raise KeystoreError("Set MANDATE_KEK to the key that seals the server's signing keys "
                            "(make one with: python -m app.keystore new-kek).")
    if not kek_file.exists() and _create_kek_file(kek_file):
        log.warning("Generated a key-encryption key at %s (demo mode). It only protects copies of the "
                    "database; set MANDATE_KEK, stored outside the data folder, for real use.", kek_file)
    return _read_kek_file(kek_file)


def _create_kek_file(kek_file: Path) -> bool:
    """Create the KEK file only if no other process has (O_EXCL): every process ends up with the
    same KEK, never one that a second process overwrote. False if it already existed."""
    kek_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(kek_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(new_kek() + "\n")
        f.flush()
        os.fsync(f.fileno())
    return True


def _read_kek_file(kek_file: Path, wait_s: float = 2.0) -> bytes:
    """Read the KEK file. Another process may be writing it this instant, so a short or empty
    file is read again for up to `wait_s` before it counts as damaged."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return parse_kek(kek_file.read_text(encoding="ascii"), source=f"The KEK file {kek_file}")
        except KeystoreError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.05)


# ----------------------------------------------------------------------------- sealed keys
def _aad(name: str, did: str, kid: str) -> bytes:
    return f"mandate-ai/server-key/v1|{name}|{did}|{kid}".encode()


class KeyStore:
    def __init__(self, ledger: Ledger, kek: bytes):
        if len(kek) != KEK_BYTES:
            raise KeystoreError("KEK must be 32 bytes")
        self.ledger = ledger
        self._kek = kek
        self.kek_id = kek_id(kek)

    def identity(self, name: str) -> Identity:
        """The server's key called `name`, created and sealed on first use.

        A stored key that can't be opened is an error, never a reason to make a new one:
        a new key would orphan every mandate the old one signed.
        """
        with self.ledger.transaction() as conn:
            row = conn.execute("SELECT * FROM server_keys WHERE name = ?", (name,)).fetchone()
            if row:
                return self._open(dict(row))
            identity = Identity.generate(name)
            self._insert(conn, identity)
        log.info("Created the server's %s key %s", name, identity.did)
        return identity

    def import_pem(self, name: str, path: Path) -> str:
        """Move a plaintext PEM key from an older version into the keystore.

        The same key in the store: the file is renamed to *.pem.imported (never deleted; delete
        it yourself once the app works). A different key already in the store: the file is left
        alone and not used. A file that can't be read is left alone too; neither stops the app.
        Returns 'none', 'imported', 'already', 'conflict' or 'unreadable'.
        """
        if not path.exists():
            return "none"
        try:
            identity = Identity.from_pem(name, path.read_bytes())
        except FileNotFoundError:  # another process starting at the same time renamed it
            return "none"
        except (OSError, ValueError, TypeError) as exc:
            log.warning("%s could not be read as an Ed25519 key (%s); it was left in place and not used.", path, exc)
            return "unreadable"
        with self.ledger.transaction() as conn:
            row = conn.execute("SELECT did FROM server_keys WHERE name = ?", (name,)).fetchone()
            if row is None:
                self._insert(conn, identity)
                result = "imported"
            else:
                result = "already" if row["did"] == identity.did else "conflict"
        if result == "conflict":
            log.warning("%s holds a different key than the one stored for '%s'; it was left in place and not used.", path, name)
            return result
        done = path.with_name(path.name + ".imported")
        try:
            os.replace(path, done)
        except FileNotFoundError:  # another process starting at the same time renamed it
            pass
        except OSError as exc:
            log.warning("The %s key is in the encrypted keystore, but %s could not be renamed (%s): "
                        "delete that plaintext copy yourself.", name, path, exc)
        if result == "imported":
            log.warning("Moved the %s key from %s into the encrypted keystore. The plaintext copy is now %s: "
                        "delete it once you have checked the app works.", name, path, done)
        return result

    def rewrap(self, new_kek: bytes) -> int:
        """Re-seal every key under a new KEK, all at once. Returns how many keys."""
        new = KeyStore(self.ledger, new_kek)
        with self.ledger.transaction() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM server_keys").fetchall()]
            for row in rows:
                identity = self._open(row)
                kid, nonce, sealed = new._seal(row["name"], identity)
                conn.execute("UPDATE server_keys SET kek_id = ?, nonce = ?, sealed = ? WHERE name = ?", (kid, nonce, sealed, row["name"]))
        return len(rows)

    # ---- internals -----------------------------------------------------
    def _seal(self, name: str, identity: Identity) -> tuple[str, bytes, bytes]:
        nonce = os.urandom(12)
        sealed = AESGCM(self._kek).encrypt(nonce, identity.private_bytes(), _aad(name, identity.did, self.kek_id))
        return self.kek_id, nonce, sealed

    def _insert(self, conn, identity: Identity) -> None:
        kid, nonce, sealed = self._seal(identity.name, identity)
        conn.execute("INSERT INTO server_keys (name, did, kek_id, nonce, sealed, created_at) VALUES (?,?,?,?,?,?)",
                     (identity.name, identity.did, kid, nonce, sealed, utcnow().isoformat()))

    def _open(self, row: dict) -> Identity:
        if row["kek_id"] != self.kek_id:
            raise KeystoreError(f"The server's '{row['name']}' key was sealed with a different MANDATE_KEK "
                                f"(id {row['kek_id']}, this one is {self.kek_id}). Set MANDATE_KEK to the key used before.")
        try:
            raw = AESGCM(self._kek).decrypt(bytes(row["nonce"]), bytes(row["sealed"]), _aad(row["name"], row["did"], row["kek_id"]))
        except InvalidTag as exc:
            raise KeystoreError(f"The server's '{row['name']}' key does not open: the stored copy was damaged or edited.") from exc
        identity = Identity.from_private_bytes(row["name"], raw)
        if identity.did != row["did"]:  # pragma: no cover - the AAD already binds the DID
            raise KeystoreError(f"The server's '{row['name']}' key does not match its DID.")
        return identity


# ----------------------------------------------------------------------------- command line
def main(argv: list[str]) -> int:
    from .config import settings

    command = argv[0] if argv else ""
    if command == "new-kek":
        print(new_kek())
        return 0
    if command == "rotate":
        return _rotate(settings.data_dir, settings.mandate_kek, os.getenv("MANDATE_KEK_NEW", ""), settings.database_url)
    print(__doc__, file=sys.stderr)
    return 2


def _rotate(data_dir: Path, current: str, new_text: str, database_url: str = "") -> int:
    """Re-seal the keys of every store (each has its own) from the current KEK to the new one.

    Every store's keys are opened with the current KEK before any is written, so a wrong KEK
    changes nothing anywhere."""
    from .config import settings
    from .db import open_database
    from .stores import stores

    if not new_text.strip():
        print("Set MANDATE_KEK_NEW to the new KEK (make one with: python -m app.keystore new-kek).", file=sys.stderr)
        return 2
    # (where, ledger, the KEK file demo mode may have made for it)
    targets: list[tuple[str, Ledger, Path | None]] = []
    if database_url:
        probe = open_database(database_url, "public")
        try:
            existing = {r["schema_name"] for r in probe.execute("SELECT schema_name FROM information_schema.schemata")}
        finally:
            probe.close()
        for st in stores().values():
            schema = f"{settings.database_schema_prefix}{st.code}"
            if schema in existing:  # never create an empty store and report success
                targets.append((f"the database's {schema} schema", Ledger(open_database(database_url, schema)), None))
        if not targets:
            print(f"No store schemas ({settings.database_schema_prefix}...) in the database at DATABASE_URL. "
                  "Is it the one the app uses?", file=sys.stderr)
            return 2
    else:
        for st in stores().values():
            folder = data_dir / st.subdir if st.subdir else data_dir
            if (folder / "mandate.db").is_file():  # never create an empty database and report success
                targets.append((str(folder / "mandate.db"), Ledger(folder / "mandate.db"), folder / "keys" / "kek"))
        if not targets:
            print(f"No database at {data_dir / 'mandate.db'}. Set DATA_DIR to the folder the app uses.", file=sys.stderr)
            return 2
    try:
        new = parse_kek(new_text, source="MANDATE_KEK_NEW")
        plan: list[tuple[str, KeyStore]] = []
        for where, ledger, kek_file in targets:
            if current.strip():
                old = parse_kek(current)
            elif kek_file is not None and kek_file.exists():  # demo mode's generated KEK
                old = _read_kek_file(kek_file, wait_s=0)
                print(f"Using the demo KEK from {kek_file}. After this, MANDATE_KEK must be set: the file still "
                      "holds the old key and no longer opens the stored keys.")
            else:
                print("No current KEK: set MANDATE_KEK to the key that sealed the stored keys.", file=sys.stderr)
                return 2
            keys = KeyStore(ledger, old)
            for row in ledger.db.execute("SELECT * FROM server_keys").fetchall():
                keys._open(row)  # raises if this store's keys don't open: nothing has been written yet
            plan.append((where, keys))
        done = [(where, keys.rewrap(new)) for where, keys in plan]
    except KeystoreError as exc:
        print(f"Nothing was changed: {exc}", file=sys.stderr)
        return 1
    count = sum(n for _, n in done)
    if count == 0:
        print(f"{', '.join(w for w, _ in done)} holds no sealed keys, so nothing was re-sealed. "
              "Is DATA_DIR (or DATABASE_URL) the one the app uses?", file=sys.stderr)
        return 1
    print(f"Re-sealed {count} keys in {', '.join(w for w, n in done if n)}. Set MANDATE_KEK to the new value before the next start.")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
