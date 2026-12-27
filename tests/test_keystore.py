"""The server's signing keys, sealed at rest (roadmap step 3): AES-256-GCM under a KEK that
is not in the database, PEM keys from older versions moved in once, and never a silently
new key when the stored one can't be opened."""
import base64
import dataclasses
import importlib
import logging
import os
import threading

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

import app.config
import app.keystore
from app.crypto import Identity, verify_jws
from app.keystore import KeyStore, KeystoreError, kek_id, load_kek, new_kek, parse_kek
from app.ledger import Ledger
from tests.conftest import sqlite_only

KEK, OTHER_KEK = bytes(range(32)), bytes(range(1, 33))


def store(db, kek=KEK) -> KeyStore:
    return KeyStore(Ledger(db), kek)


def write_pem(path) -> Identity:
    key = Ed25519PrivateKey.generate()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return Identity("pem", key)


def sealed_rows(db) -> dict:
    return {r["name"]: dict(r) for r in Ledger(db).db.execute("SELECT * FROM server_keys")}


# ----------------------------------------------------------------------------- sealing
def test_a_key_is_created_once_and_signs_after_a_restart(tmp_path):
    db = tmp_path / "m.db"
    first = store(db).identity("agent")
    again = store(db).identity("agent")
    assert again.did == first.did
    assert verify_jws(again.sign({"x": 1}), expected_signer=first.did)[0] == {"x": 1}


def test_the_database_holds_no_private_key_in_the_clear(tmp_path):
    db = tmp_path / "m.db"
    identity = store(db).identity("user")
    raw = identity.private_bytes()
    Ledger(db).db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    stored = b"".join(p.read_bytes() for p in tmp_path.iterdir() if p.is_file())
    assert raw not in stored and base64.b64encode(raw) not in stored
    assert sealed_rows(db)["user"]["kek_id"] == kek_id(KEK)


def test_wrong_kek_is_an_error_and_never_a_new_key(tmp_path):
    db = tmp_path / "m.db"
    did = store(db).identity("user").did
    with pytest.raises(KeystoreError, match="different MANDATE_KEK"):
        store(db, OTHER_KEK).identity("user")
    assert [r["did"] for r in sealed_rows(db).values()] == [did]


@pytest.mark.parametrize("edit", ["flip a byte", "swap with another key", "claim another DID", "move another key's whole row"])
def test_an_edited_sealed_key_does_not_open(tmp_path, edit):
    db = tmp_path / "m.db"
    keys = store(db)
    keys.identity("user")
    keys.identity("agent")
    conn = keys.ledger.db
    if edit == "flip a byte":
        sealed = bytearray(sealed_rows(db)["user"]["sealed"])
        sealed[0] ^= 1
        conn.execute("UPDATE server_keys SET sealed = ? WHERE name = 'user'", (bytes(sealed),))
    elif edit == "swap with another key":  # the agent's sealed key stored as the user's
        agent = sealed_rows(db)["agent"]
        conn.execute("UPDATE server_keys SET nonce = ?, sealed = ? WHERE name = 'user'", (agent["nonce"], agent["sealed"]))
    elif edit == "claim another DID":
        conn.execute("UPDATE server_keys SET did = ? WHERE name = 'user'", (Identity.generate("x").did,))
    else:  # the agent's whole row renamed to 'user' (and the other way round)
        conn.execute("UPDATE server_keys SET name = 'swap' WHERE name = 'user'")
        conn.execute("UPDATE server_keys SET name = 'user' WHERE name = 'agent'")
        conn.execute("UPDATE server_keys SET name = 'agent' WHERE name = 'swap'")
    with pytest.raises(KeystoreError, match="damaged or edited"):
        store(db).identity("user")


def test_web_and_mcp_servers_starting_together_get_one_key(tmp_path):
    db = tmp_path / "m.db"
    stores = [store(db), store(db)]
    dids, errors = [], []

    def load(keys):
        try:
            dids.append(keys.identity("merchant").did)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=load, args=(stores[i % 2],)) for i in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(set(dids)) == 1


def test_rewrap_moves_every_key_to_a_new_kek(tmp_path):
    db = tmp_path / "m.db"
    before = {name: store(db).identity(name).did for name in ("user", "agent")}
    assert store(db).rewrap(OTHER_KEK) == 2
    assert {name: store(db, OTHER_KEK).identity(name).did for name in before} == before
    with pytest.raises(KeystoreError):
        store(db).identity("user")


def test_every_seal_uses_a_fresh_nonce(tmp_path):
    keys = store(tmp_path / "m.db")
    for name in ("user", "agent", "merchant"):
        keys.identity(name)
    nonces = [bytes(r["nonce"]) for r in sealed_rows(tmp_path / "m.db").values()]
    again = [keys._seal("user", keys.identity("user"))[1] for _ in range(20)]
    assert len(set(nonces + again)) == len(nonces) + len(again)
    assert all(len(n) == 12 for n in nonces + again)


def test_rewrap_is_all_or_nothing(tmp_path):
    db = tmp_path / "m.db"
    keys = store(db)
    user = keys.identity("user").did
    keys.identity("agent")
    sealed = bytearray(sealed_rows(db)["agent"]["sealed"])
    sealed[-1] ^= 1
    keys.ledger.db.execute("UPDATE server_keys SET sealed = ? WHERE name = 'agent'", (bytes(sealed),))
    with pytest.raises(KeystoreError):
        keys.rewrap(OTHER_KEK)
    assert {r["kek_id"] for r in sealed_rows(db).values()} == {kek_id(KEK)}
    assert store(db).identity("user").did == user


def rotate(tmp_path, monkeypatch, current: str, new: str):
    monkeypatch.setattr(app.config, "settings", dataclasses.replace(app.config.settings, data_dir=tmp_path, mandate_kek=current))
    monkeypatch.setenv("MANDATE_KEK_NEW", new)
    return app.keystore.main(["rotate"])


def test_rotate_command(tmp_path, monkeypatch, capsys):
    did = KeyStore(Ledger(tmp_path / "mandate.db"), KEK).identity("user").did
    new = new_kek()
    monkeypatch.setattr(app.config, "settings", dataclasses.replace(app.config.settings, data_dir=tmp_path,
                                                                    mandate_kek=base64.b64encode(KEK).decode()))
    monkeypatch.setenv("MANDATE_KEK_NEW", new)
    assert app.keystore.main(["rotate"]) == 0
    assert "Re-sealed 1 keys" in capsys.readouterr().out
    assert KeyStore(Ledger(tmp_path / "mandate.db"), parse_kek(new)).identity("user").did == did


def test_rotate_from_the_demo_kek_file(tmp_path, monkeypatch, capsys):
    kek = load_kek("", tmp_path / "keys" / "kek", allow_generate=True)
    did = KeyStore(Ledger(tmp_path / "mandate.db"), kek).identity("agent").did
    new = new_kek()
    assert rotate(tmp_path, monkeypatch, "", new) == 0
    out = capsys.readouterr().out
    assert "demo KEK" in out and "MANDATE_KEK must be set" in out
    assert KeyStore(Ledger(tmp_path / "mandate.db"), parse_kek(new)).identity("agent").did == did


def test_rotate_without_a_database_creates_none(tmp_path, monkeypatch, capsys):
    assert rotate(tmp_path, monkeypatch, base64.b64encode(KEK).decode(), new_kek()) == 2
    assert str(tmp_path / "mandate.db") in capsys.readouterr().err
    assert not (tmp_path / "mandate.db").exists()


def test_rotate_with_no_sealed_keys_is_not_a_success(tmp_path, monkeypatch, capsys):
    Ledger(tmp_path / "mandate.db")
    assert rotate(tmp_path, monkeypatch, base64.b64encode(KEK).decode(), new_kek()) == 1
    assert "nothing was re-sealed" in capsys.readouterr().err


@pytest.mark.parametrize("case", ["wrong current KEK", "bad new KEK"])
def test_rotate_refuses_and_changes_nothing(tmp_path, monkeypatch, capsys, case):
    did = KeyStore(Ledger(tmp_path / "mandate.db"), KEK).identity("user").did
    current, new = base64.b64encode(OTHER_KEK if case == "wrong current KEK" else KEK).decode(), new_kek()
    if case == "bad new KEK":
        new = base64.b64encode(bytes(16)).decode()
    assert rotate(tmp_path, monkeypatch, current, new) == 1
    err = capsys.readouterr().err
    assert "Nothing was changed" in err and ("MANDATE_KEK_NEW" in err if case == "bad new KEK" else "different MANDATE_KEK" in err)
    assert KeyStore(Ledger(tmp_path / "mandate.db"), KEK).identity("user").did == did


# ----------------------------------------------------------------------------- the KEK
@pytest.mark.parametrize("text", [base64.b64encode(KEK).decode(), base64.urlsafe_b64encode(KEK).decode().rstrip("="), f"  {base64.b64encode(KEK).decode()}\n"])
def test_kek_accepts_standard_or_url_safe_base64(text):
    assert parse_kek(text) == KEK


@pytest.mark.parametrize("text", ["", "not base64!!", base64.b64encode(b"short").decode(), base64.b64encode(bytes(16)).decode(),
                                  base64.b64encode(bytes(24)).decode(), base64.b64encode(bytes(33)).decode()])
def test_kek_must_be_32_bytes(text):
    """AES-128/192 sized keys too: only a 32-byte KEK (AES-256) is accepted."""
    with pytest.raises(KeystoreError, match="32"):
        parse_kek(text)
    with pytest.raises(KeystoreError, match="MANDATE_KEK_NEW must be"):
        parse_kek(text, source="MANDATE_KEK_NEW")


@pytest.mark.parametrize("size", [16, 24, 33])
def test_keystore_needs_a_32_byte_kek(tmp_path, size):
    with pytest.raises(KeystoreError):
        KeyStore(Ledger(tmp_path / "m.db"), bytes(size))


def test_a_damaged_kek_file_names_the_file(tmp_path):
    kek_file = tmp_path / "keys" / "kek"
    kek_file.parent.mkdir()
    kek_file.write_text("")  # e.g. the process creating it died before writing
    with pytest.raises(KeystoreError, match="KEK file"):
        app.keystore._read_kek_file(kek_file, wait_s=0)


def test_a_kek_file_being_written_is_read_once_complete(tmp_path):
    kek_file = tmp_path / "kek"
    kek_file.write_text("")
    text = base64.b64encode(KEK).decode()
    threading.Timer(0.2, lambda: kek_file.write_text(text)).start()
    assert app.keystore._read_kek_file(kek_file, wait_s=2) == KEK


def test_kek_setting_wins_over_the_demo_file(tmp_path):
    (tmp_path / "kek").write_text(new_kek())
    assert load_kek(base64.b64encode(KEK).decode(), tmp_path / "kek", allow_generate=True) == KEK


def test_without_demo_mode_a_kek_must_be_set(tmp_path):
    with pytest.raises(KeystoreError, match="Set MANDATE_KEK"):
        load_kek("", tmp_path / "kek", allow_generate=False)
    assert not (tmp_path / "kek").exists()


def test_demo_mode_generates_one_kek_and_keeps_it(tmp_path):
    results, errors = [], []

    def load():
        try:
            results.append(load_kek("", tmp_path / "keys" / "kek", allow_generate=True))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=load) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and len(set(results)) == 1 and len(results[0]) == 32
    assert sorted(p.name for p in (tmp_path / "keys").iterdir()) == ["kek"]  # no temp files left
    if os.name != "nt":  # Windows has no POSIX file modes
        assert (tmp_path / "keys" / "kek").stat().st_mode & 0o077 == 0
    assert load_kek("", tmp_path / "keys" / "kek", allow_generate=True) == results[0]


# ----------------------------------------------------------------------------- PEM keys from older versions
def test_pem_key_moves_into_the_keystore_once(tmp_path, caplog):
    pem = tmp_path / "keys" / "user.pem"
    old = write_pem(pem)
    keys = store(tmp_path / "m.db")
    with caplog.at_level(logging.WARNING, logger="app.keystore"):
        assert keys.import_pem("user", pem) == "imported"
    assert "delete it" in caplog.text
    assert keys.identity("user").did == old.did
    assert not pem.exists() and (tmp_path / "keys" / "user.pem.imported").exists()
    assert keys.import_pem("user", pem) == "none"


def test_pem_key_already_in_the_keystore_is_just_renamed(tmp_path):
    pem = tmp_path / "keys" / "agent.pem"
    write_pem(pem)
    store(tmp_path / "m.db").import_pem("agent", pem)
    (tmp_path / "keys" / "agent.pem.imported").rename(pem)  # restored from a backup
    assert store(tmp_path / "m.db").import_pem("agent", pem) == "already"
    assert not pem.exists()


def test_a_different_pem_key_is_left_alone_and_not_used(tmp_path, caplog):
    keys = store(tmp_path / "m.db")
    stored = keys.identity("user").did
    pem = tmp_path / "keys" / "user.pem"
    write_pem(pem)
    with caplog.at_level(logging.WARNING, logger="app.keystore"):
        assert keys.import_pem("user", pem) == "conflict"
    assert "not used" in caplog.text and pem.exists()
    assert keys.identity("user").did == stored


@pytest.mark.parametrize("content", [b"", b"not a key", b"-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"])
def test_an_unreadable_pem_file_does_not_stop_the_app(tmp_path, caplog, content):
    pem = tmp_path / "keys" / "user.pem"
    pem.parent.mkdir()
    pem.write_bytes(content)
    keys = store(tmp_path / "m.db")
    with caplog.at_level(logging.WARNING, logger="app.keystore"):
        assert keys.import_pem("user", pem) == "unreadable"
    assert "left in place and not used" in caplog.text and pem.exists()
    assert keys.identity("user").did  # a new key is made; the unreadable file was never a key we used


def test_a_pem_file_that_cannot_be_renamed_does_not_stop_the_app(tmp_path, caplog, monkeypatch):
    pem = tmp_path / "keys" / "agent.pem"
    old = write_pem(pem)
    keys = store(tmp_path / "m.db")

    def refuse(*_args):
        raise PermissionError("in use")
    monkeypatch.setattr(app.keystore.os, "replace", refuse)
    with caplog.at_level(logging.WARNING, logger="app.keystore"):
        assert keys.import_pem("agent", pem) == "imported"
    assert "delete that plaintext copy yourself" in caplog.text
    assert keys.identity("agent").did == old.did


def start_app(tmp_path, monkeypatch, request=True, **env):
    """Run the real app's start-up (lifespan) on tmp_path with these settings."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PAYPAL_MODE", "mock")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    import app.container
    import app.main
    importlib.reload(app.config)
    importlib.reload(app.container)
    importlib.reload(app.main)
    with TestClient(app.main.app) as client:  # start-up only; a failing case never reaches a request
        return client.get("/api/config").json() if request else None


def test_a_wrong_kek_stops_the_app_at_start_up(tmp_path, monkeypatch):
    first = start_app(tmp_path, monkeypatch, MANDATE_KEK=base64.b64encode(KEK).decode())
    with pytest.raises(KeystoreError, match="different MANDATE_KEK"):
        start_app(tmp_path, monkeypatch, request=False, MANDATE_KEK=base64.b64encode(OTHER_KEK).decode())
    assert start_app(tmp_path, monkeypatch, MANDATE_KEK=base64.b64encode(KEK).decode())["identities"] == first["identities"]


def test_without_demo_mode_a_missing_kek_stops_the_app_at_start_up(tmp_path, monkeypatch):
    with pytest.raises(KeystoreError, match="Set MANDATE_KEK"):
        start_app(tmp_path, monkeypatch, request=False, DEMO_MODE="false", MANDATE_KEK="")
    assert not (tmp_path / "keys" / "kek").exists()


@sqlite_only
def test_upgrade_keeps_the_same_keys_and_mandates(client, tmp_path):
    """An older install: plaintext PEM keys and a mandate they signed. After the upgrade the
    keys are sealed, the PEM files renamed, and the mandate still shows and verifies."""
    from decimal import Decimal

    from app.catalog import LocalCatalog
    from app.gateway import MandateGateway
    from app.models import Constraints
    from app.rails.paypal import MockPayPal
    from tests.conftest import CATALOG

    pems = {name: write_pem(tmp_path / "keys" / f"{name}.pem") for name in ("user", "agent", "merchant")}
    old = MandateGateway(ledger=Ledger(tmp_path / "mandate.db"), paypal=MockPayPal(), catalog=LocalCatalog(CATALOG),
                         user=pems["user"], agent=pems["agent"], merchant_identity=pems["merchant"])
    mandate = old.create_mandate("Kitchen restock", Constraints(per_txn_max=Decimal("60"), total_max=Decimal("120"),
                                                                step_up_above=Decimal("40")))["mandate_id"]
    old.ledger.db.close()

    config = client.get("/api/config").json()
    assert config["identities"] == {name: pems[name].did for name in ("user", "agent", "merchant")}
    assert [m["id"] for m in client.get("/api/state").json()["mandates"]] == [mandate]
    assert sorted(p.name for p in (tmp_path / "keys").iterdir()) == ["agent.pem.imported", "kek", "merchant.pem.imported", "user.pem.imported"]
    assert set(sealed_rows(tmp_path / "mandate.db")) == {"user", "agent", "merchant"}
