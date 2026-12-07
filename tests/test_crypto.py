import json

import pytest

from app.crypto import Identity, SignatureError, b64url, b64url_decode, public_key_from_did, verify_jws


def test_sign_and_verify_roundtrip():
    alice = Identity.generate("alice")
    token = alice.sign({"hello": "world", "n": 1})
    payload, signer = verify_jws(token, expected_signer=alice.did)
    assert payload == {"hello": "world", "n": 1}
    assert signer == alice.did


def test_did_key_roundtrip():
    alice = Identity.generate("alice")
    assert alice.did.startswith("did:key:z6Mk")
    public_key_from_did(alice.did)  # does not raise


def test_tampered_payload_is_rejected():
    alice = Identity.generate("alice")
    h, p, s = alice.sign({"amount": "10.00"}).split(".")
    forged = f"{h}.{b64url(b64url_decode(p).replace(b'10.00', b'99.00'))}.{s}"
    with pytest.raises(SignatureError):
        verify_jws(forged)


def test_wrong_expected_signer_is_rejected():
    alice, bob = Identity.generate("alice"), Identity.generate("bob")
    with pytest.raises(SignatureError):
        verify_jws(alice.sign({"x": 1}), expected_signer=bob.did)


def test_kid_swap_is_rejected():
    """Claiming to be Bob while signing with Alice's key fails verification."""
    alice, bob = Identity.generate("alice"), Identity.generate("bob")
    token = alice.sign({"x": 1})
    h, p, s = token.split(".")
    fake_header = b64url(b64url_decode(h).replace(alice.did.encode(), bob.did.encode()))
    with pytest.raises(SignatureError):
        verify_jws(f"{fake_header}.{p}.{s}")


def _token(header, payload=None) -> str:
    return f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(payload or {}).encode())}.AAAA"


MALFORMED = {
    "not three parts": "not-a-jws",
    "header is a list": _token([]),
    "payload is a list": _token({"alg": "EdDSA", "kid": Identity.generate("a").did}, []),
    "no kid": _token({"alg": "EdDSA"}),
    "kid is a number": _token({"alg": "EdDSA", "kid": 123}),
    "kid is null": _token({"alg": "EdDSA", "kid": None}),
    "kid not base58": _token({"alg": "EdDSA", "kid": "did:key:z0OIl"}),
    "kid not a did:key": _token({"alg": "EdDSA", "kid": "did:web:example.com"}),
}


@pytest.mark.parametrize("case", MALFORMED)
def test_malformed_token_is_a_signature_error_not_a_crash(case):
    with pytest.raises(SignatureError):
        verify_jws(MALFORMED[case])


def test_concurrent_key_creation_yields_one_key(tmp_path):
    """Parallel first requests must not read a half-written key or create two keys."""
    import threading
    dids, errors = [], []

    def load():
        try:
            dids.append(Identity.load_or_create("user", tmp_path).did)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=load) for _ in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(set(dids)) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["user.pem"]
