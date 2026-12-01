"""A3 S4 (Raynald): creating, reading and downloading a user's signing key."""
import uuid

import pytest
from sqlalchemy import select

from app import config, der, ratelimit, sig_crypto
from app.db import SessionLocal
from app.models import AuditLog, User, UserSigningKey
from test_job import login, make_user

URL = "/api/v1/me/signing-key"
PASSWORD = "rahasia123"  # what test_job.make_user registers with

_PAIRS: list = []


@pytest.fixture(autouse=True)
def fast_keys(monkeypatch):
    """RSA-3072 generation and 600 000 PBKDF2 rounds are slow on purpose; tests use a small
    pool of real key pairs and fewer rounds. The production values are checked separately."""
    if not _PAIRS:
        _PAIRS.extend(sig_crypto.generate_keypair() for _ in range(2))
    turn = iter(range(10_000))
    monkeypatch.setattr(sig_crypto, "generate_keypair", lambda: _PAIRS[next(turn) % len(_PAIRS)])
    monkeypatch.setattr(config, "SIGN_PBKDF2_ITERATIONS", 1000)


def as_user(client, username, role="alumni", status="active"):
    uid = uuid.UUID(make_user(client, username, role, status))
    login(client, username)
    return uid


def keys_of(user_id):
    with SessionLocal() as db:
        return list(db.scalars(
            select(UserSigningKey).where(UserSigningKey.user_id == user_id).order_by(UserSigningKey.created_at)
        ))


def create(client, password=PASSWORD):
    return client.post(URL, json={"password": password})


# --- create ---------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["alumni", "admin", "applicant"])
def test_every_active_role_can_create_a_key(client, role):
    uid = as_user(client, "u" + role, role)
    r = create(client)
    assert r.status_code == 201, r.text
    body = r.json()
    (key,) = keys_of(uid)
    assert body["fingerprint"] == key.fingerprint == sig_crypto.fingerprint(bytes(key.public_key_spki))
    assert body["cert_serial"] == key.cert_serial and body["expired"] is False
    days = (key.expires_at - key.created_at).days
    assert days == config.SIGNING_KEY_TTL_DAYS


def test_the_certificate_is_self_signed_by_the_new_key_and_names_the_user(client):
    uid = as_user(client, "budi")
    create(client)
    (key,) = keys_of(uid)
    cert = der.parse_certificate(bytes(key.certificate_der))
    assert cert.subject == {"CN": "budi", "O": der.ORGANIZATION}
    assert cert.spki == bytes(key.public_key_spki)
    assert format(cert.serial, "x") == key.cert_serial
    import hashlib

    n, e = der.rsa_public_numbers(cert.spki)
    assert sig_crypto.verify_digest(n, e, hashlib.sha256(cert.tbs).digest(), cert.signature)


def test_wrong_password_creates_nothing(client):
    uid = as_user(client, "budi")
    r = create(client, "salah-salah")
    assert (r.status_code, r.json()["detail"]) == (403, "INVALID_PASSWORD")
    assert keys_of(uid) == []


def test_a_new_key_revokes_the_old_one_and_keeps_it(client):
    uid = as_user(client, "budi")
    first = create(client).json()
    second = create(client).json()
    assert first["fingerprint"] != second["fingerprint"]
    old, new = keys_of(uid)
    assert old.revoked_at is not None and new.revoked_at is None
    assert client.get(URL).json()["fingerprint"] == second["fingerprint"]


def test_the_private_key_is_stored_only_wrapped(client):
    uid = as_user(client, "budi")
    create(client)
    (key,) = keys_of(uid)
    blob = bytes(key.private_key_wrapped)
    pkcs8 = sig_crypto.unwrap_private_key(
        {c: getattr(key, c) for c in ("private_key_wrapped", "kdf_salt", "kdf_iterations", "wrap_nonce")},
        PASSWORD, uid, key.id,
    )
    n, e, d = sig_crypto.private_numbers(pkcs8)
    assert (n, e) == der.rsa_public_numbers(bytes(key.public_key_spki))
    # neither the PKCS#8 DER nor d appears anywhere in the row
    assert pkcs8 not in blob and d.to_bytes(384, "big") not in blob
    assert len(bytes(key.kdf_salt)) == 16 and len(bytes(key.wrap_nonce)) == 12
    from fastapi import HTTPException

    with pytest.raises(HTTPException):  # the wrong password cannot open it
        sig_crypto.unwrap_private_key(
            {c: getattr(key, c) for c in ("private_key_wrapped", "kdf_salt", "kdf_iterations", "wrap_nonce")},
            "salah-salah", uid, key.id,
        )


def test_the_production_settings_are_the_strong_ones():
    assert config.SIGN_PBKDF2_ITERATIONS == 1000  # patched for speed in this module
    import importlib

    fresh = importlib.reload(config)
    try:
        assert fresh.SIGN_PBKDF2_ITERATIONS >= 600_000
    finally:
        importlib.reload(config)


# --- who may --------------------------------------------------------------------------


def test_pending_alumni_and_anonymous_users_cannot_create_keys(client):
    as_user(client, "baru", "alumni", "pending")
    assert create(client).status_code == 403
    client.cookies.clear()
    assert create(client).status_code == 401


def test_too_many_attempts_are_refused_before_the_password_is_checked(client, monkeypatch):
    ratelimit.use_backend(ratelimit.MemoryBackend())
    monkeypatch.setattr(config, "SIGN_LIMIT", 3)
    uid = as_user(client, "budi")
    for _ in range(3):
        assert create(client, "salah-salah").status_code == 403
    r = create(client)  # even the right password: the budget is spent
    assert r.status_code == 429
    assert keys_of(uid) == []


# --- read -----------------------------------------------------------------------------


def test_no_key_yet_is_404(client):
    as_user(client, "budi")
    r = client.get(URL)
    assert (r.status_code, r.json()["detail"]) == (404, "SIGNING_KEY_NOT_FOUND")
    assert client.get(URL + "/certificate").status_code == 404


def test_the_certificate_downloads_as_der(client):
    uid = as_user(client, "budi")
    create(client)
    r = client.get(URL + "/certificate")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pkix-cert"
    assert 'filename="tcancy-budi.cer"' in r.headers["content-disposition"]
    assert r.content == bytes(keys_of(uid)[0].certificate_der)


def test_users_only_see_their_own_key(client):
    as_user(client, "budi")
    mine = create(client).json()
    as_user(client, "sari")
    assert client.get(URL).status_code == 404
    create(client)
    assert client.get(URL).json()["fingerprint"] != mine["fingerprint"]


# --- audit ----------------------------------------------------------------------------


def test_the_audit_entry_names_the_key_and_holds_no_secret(client):
    uid = as_user(client, "budi")
    create(client)
    create(client)
    with SessionLocal() as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.action == "sign.key_create").order_by(AuditLog.created_at)
        ).all()
        keys = keys_of(uid)
        assert [r.details["revoked"] for r in rows] == [0, 1]
        assert [r.details["fingerprint"] for r in rows] == [k.fingerprint for k in keys]
        assert all(r.actor_id == uid for r in rows)
        dumped = repr([r.details for r in rows])
        assert PASSWORD not in dumped and "salah" not in dumped
        assert db.get(User, uid) is not None
