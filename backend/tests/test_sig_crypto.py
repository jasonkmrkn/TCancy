"""A3 S1 (Axel): hand-written RSA-3072 PKCS#1 v1.5 signatures and the password-wrapped private key."""
import base64
import hashlib
import inspect
import json
import logging
import uuid
from pathlib import Path

import pytest
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA
from Crypto.Signature import pkcs1_15
from fastapi import HTTPException

from app import config, sig_crypto

V = json.loads((Path(__file__).parent / "sig_crypto_vectors.json").read_text())
KEY = RSA.import_key(base64.b64decode(V["key"]["private_pkcs8_b64"]))
N, E, D = KEY.n, KEY.e, KEY.d
K = (N.bit_length() + 7) // 8
PKCS8 = base64.b64decode(V["key"]["private_pkcs8_b64"])
USER, KEY_ID = uuid.UUID(int=1), uuid.UUID(int=2)


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    monkeypatch.setattr(config, "SIGN_PBKDF2_ITERATIONS", 1000)


def digest(text="isi kontrak") -> bytes:
    return hashlib.sha256(text.encode()).digest()


def flip(data: bytes, at: int) -> bytes:
    out = bytearray(data)
    out[at] ^= 1
    return bytes(out)


def raw_em(padding: int, info=sig_crypto.SHA256_DIGEST_INFO, h=None) -> bytes:
    """An EM built by hand, possibly malformed; padded at the end to k bytes when padding is short."""
    t = info + (h or digest())
    em = b"\x00\x01" + b"\xff" * padding + b"\x00" + t
    return em + b"\x00" * (K - len(em))


# --- vectors and the pycryptodome reference ------------------------------------------------


def test_vector_is_reproduced():
    h = bytes.fromhex(V["sha256_hex"])
    assert hashlib.sha256(V["message_utf8"].encode()).digest() == h
    assert sig_crypto.emsa_pkcs1_v15(h, K).hex() == V["em_hex"]
    assert sig_crypto.sign_digest(D, N, E, h).hex() == V["signature_hex"]
    assert sig_crypto.verify_digest(N, E, h, bytes.fromhex(V["signature_hex"]))
    assert (int(V["key"]["n_hex"], 16), int(V["key"]["d_hex"], 16)) == (N, D)
    spki = base64.b64decode(V["key"]["public_spki_b64"])
    assert sig_crypto.fingerprint(spki) == V["key"]["fingerprint_sha256_hex"]


@pytest.mark.parametrize("text", ["", "a", "kontrak magang TCancy", "x" * 10_000])
def test_signature_is_byte_identical_to_pkcs1_15(text):
    reference = pkcs1_15.new(KEY).sign(SHA256.new(text.encode()))
    ours = sig_crypto.sign_digest(D, N, E, digest(text))
    assert ours == reference and len(ours) == K == 384
    assert sig_crypto.verify_digest(N, E, digest(text), reference)


def test_pkcs1_15_accepts_our_signature():
    pkcs1_15.new(KEY.public_key()).verify(SHA256.new(b"abc"), sig_crypto.sign_digest(D, N, E, digest("abc")))


def test_generate_keypair():
    pair = sig_crypto.generate_keypair()
    assert pair.n.bit_length() == 3072 and pair.e == 65537
    pub, priv = RSA.import_key(pair.spki), RSA.import_key(pair.pkcs8)
    assert (pub.n, pub.e) == (pair.n, pair.e) and not pub.has_private()
    assert (priv.n, priv.d) == (pair.n, pair.d)
    assert sig_crypto.private_numbers(pair.pkcs8) == (pair.n, pair.e, pair.d)
    assert sig_crypto.fingerprint(pair.spki) == hashlib.sha256(pair.spki).hexdigest()
    s = sig_crypto.sign_digest(pair.d, pair.n, pair.e, digest())
    assert sig_crypto.verify_digest(pair.n, pair.e, digest(), s)


def test_private_numbers_refuses_a_public_key():
    with pytest.raises(ValueError):
        sig_crypto.private_numbers(base64.b64decode(V["key"]["public_spki_b64"]))


# --- rejection ------------------------------------------------------------------------------


@pytest.mark.parametrize("bit", [0, 7, 100, 255])
def test_one_bit_of_the_hash_is_rejected(bit):
    s = sig_crypto.sign_digest(D, N, E, digest())
    changed = bytearray(digest())
    changed[bit // 8] ^= 1 << (bit % 8)
    assert not sig_crypto.verify_digest(N, E, bytes(changed), s)


@pytest.mark.parametrize("at", [0, 1, 200, K - 1])
def test_one_bit_of_the_signature_is_rejected(at):
    s = sig_crypto.sign_digest(D, N, E, digest())
    assert not sig_crypto.verify_digest(N, E, digest(), flip(s, at))


@pytest.mark.parametrize("at", [1, 2, K - 40, K - 1])
def test_one_bit_of_em_is_rejected(at):
    em = sig_crypto.emsa_pkcs1_v15(digest(), K)
    s = sig_crypto.sign_raw(D, N, E, em)
    assert sig_crypto.verify_raw(N, E, s, em)
    assert not sig_crypto.verify_raw(N, E, s, flip(em, at))


@pytest.mark.parametrize("padding", [0, 1, 7])
def test_short_ff_padding_is_rejected(padding):
    forged = sig_crypto.sign_raw(D, N, E, raw_em(padding))  # a validly computed RSA value of a bad EM
    assert not sig_crypto.verify_digest(N, E, digest(), forged)


def test_wrong_digest_info_is_rejected():
    sha1_info = bytes.fromhex("3021300906052b0e03021a05000414")
    h = hashlib.sha1(b"isi kontrak").digest() + b"\x00" * 12  # SHA-1 DigestInfo around 32 bytes
    em = b"\x00\x01" + b"\xff" * (K - len(sha1_info) - len(h) - 3) + b"\x00" + sha1_info + h
    forged = sig_crypto.sign_raw(D, N, E, em)
    assert not sig_crypto.verify_digest(N, E, h, forged)
    md5_like = flip(sig_crypto.SHA256_DIGEST_INFO, 5)  # one byte of the OID changed
    em = b"\x00\x01" + b"\xff" * (K - len(md5_like) - 35) + b"\x00" + md5_like + digest()
    assert not sig_crypto.verify_digest(N, E, digest(), sig_crypto.sign_raw(D, N, E, em))


def test_s_not_below_n_and_wrong_length_are_rejected():
    s = sig_crypto.sign_digest(D, N, E, digest())
    assert not sig_crypto.verify_digest(N, E, digest(), N.to_bytes(K, "big"))
    assert not sig_crypto.verify_digest(N, E, digest(), (int.from_bytes(s, "big") + N).to_bytes(K + 1, "big"))
    assert not sig_crypto.verify_digest(N, E, digest(), s[1:])
    assert not sig_crypto.verify_digest(N, E, digest(), b"\x00" + s)
    assert not sig_crypto.verify_digest(N, E, digest(), b"")


def test_other_exponents_are_rejected():
    s = sig_crypto.sign_digest(D, N, E, digest())
    for e in (3, 17, 65539):
        assert not sig_crypto.verify_digest(N, e, digest(), s)
        with pytest.raises(ValueError):
            sig_crypto.sign_digest(D, N, e, digest())


def test_bad_inputs_to_sign_raise():
    with pytest.raises(ValueError):
        sig_crypto.emsa_pkcs1_v15(b"short", K)
    with pytest.raises(ValueError):
        sig_crypto.emsa_pkcs1_v15(digest(), 40)  # no room for 8 bytes of padding
    with pytest.raises(ValueError):
        sig_crypto.sign_raw(D, N, E, b"\x01" * (K - 1))
    with pytest.raises(ValueError):
        sig_crypto.sign_raw(D, N, E, b"\xff" * K)  # EM >= n
    assert not sig_crypto.verify_digest(N, E, b"short", b"\x00" * K)


# --- blinding and the check -----------------------------------------------------------------


def test_blinded_result_equals_the_plain_exponentiation():
    em = sig_crypto.emsa_pkcs1_v15(digest(), K)
    plain = pow(int.from_bytes(em, "big"), D, N).to_bytes(K, "big")
    assert {sig_crypto.sign_raw(D, N, E, em) for _ in range(3)} == {plain}


def test_blinding_uses_a_fresh_r(monkeypatch):
    seen = []
    real = sig_crypto.secrets.randbelow
    monkeypatch.setattr(sig_crypto.secrets, "randbelow", lambda n: seen.append(real(n)) or seen[-1])
    em = sig_crypto.emsa_pkcs1_v15(digest(), K)
    sig_crypto.sign_raw(D, N, E, em)
    sig_crypto.sign_raw(D, N, E, em)
    assert len(seen) >= 2 and seen[0] != seen[1]


def test_check_refuses_a_faulty_result(monkeypatch):
    def faulty_pow(base, exp, mod=None):
        result = pow(base, exp, mod)
        return (result + 1) % mod if exp == D else result  # a fault in the private operation

    monkeypatch.setattr(sig_crypto, "pow", faulty_pow, raising=False)
    with pytest.raises(RuntimeError):
        sig_crypto.sign_digest(D, N, E, digest())


# --- wrapping the private key ---------------------------------------------------------------


def test_wrap_and_unwrap():
    w = sig_crypto.wrap_private_key(PKCS8, "rahasia123", USER, KEY_ID)
    assert set(w) == {"private_key_wrapped", "kdf_salt", "kdf_iterations", "wrap_nonce"}
    assert len(w["kdf_salt"]) == 16 and len(w["wrap_nonce"]) == 12 and w["kdf_iterations"] == 1000
    assert len(w["private_key_wrapped"]) == len(PKCS8) + 16 and PKCS8 not in w["private_key_wrapped"]
    assert sig_crypto.unwrap_private_key(w, "rahasia123", USER, KEY_ID) == PKCS8


def test_real_iteration_count(monkeypatch):
    monkeypatch.setattr(config, "SIGN_PBKDF2_ITERATIONS", 600_000)
    w = sig_crypto.wrap_private_key(PKCS8, "rahasia123", USER, KEY_ID)
    assert w["kdf_iterations"] == 600_000
    monkeypatch.setattr(config, "SIGN_PBKDF2_ITERATIONS", 1000)  # unwrap follows the row, not the config
    assert sig_crypto.unwrap_private_key(w, "rahasia123", USER, KEY_ID) == PKCS8


def test_salt_and_nonce_differ_per_wrap():
    a = sig_crypto.wrap_private_key(PKCS8, "pw", USER, KEY_ID)
    b = sig_crypto.wrap_private_key(PKCS8, "pw", USER, KEY_ID)
    assert a["kdf_salt"] != b["kdf_salt"] and a["wrap_nonce"] != b["wrap_nonce"]
    assert a["private_key_wrapped"] != b["private_key_wrapped"]


def _changed(w, **over):
    return {**w, **over}


BAD_UNWRAPS = {
    "wrong password": lambda w: (w, "rahasia124", USER, KEY_ID),
    "empty password": lambda w: (w, "", USER, KEY_ID),
    "other user": lambda w: (w, "rahasia123", uuid.UUID(int=3), KEY_ID),
    "other key": lambda w: (w, "rahasia123", USER, uuid.UUID(int=3)),
    "swapped ids": lambda w: (w, "rahasia123", KEY_ID, USER),
    "tag": lambda w: (_changed(w, private_key_wrapped=flip(w["private_key_wrapped"], -1)), "rahasia123", USER, KEY_ID),
    "ciphertext": lambda w: (_changed(w, private_key_wrapped=flip(w["private_key_wrapped"], 5)), "rahasia123", USER, KEY_ID),
    "nonce": lambda w: (_changed(w, wrap_nonce=flip(w["wrap_nonce"], 0)), "rahasia123", USER, KEY_ID),
    "salt": lambda w: (_changed(w, kdf_salt=flip(w["kdf_salt"], 0)), "rahasia123", USER, KEY_ID),
    "iterations": lambda w: (_changed(w, kdf_iterations=1001), "rahasia123", USER, KEY_ID),
    "truncated": lambda w: (_changed(w, private_key_wrapped=w["private_key_wrapped"][:10]), "rahasia123", USER, KEY_ID),
    "empty": lambda w: (_changed(w, private_key_wrapped=b""), "rahasia123", USER, KEY_ID),
    "short nonce": lambda w: (_changed(w, wrap_nonce=b""), "rahasia123", USER, KEY_ID),
}


@pytest.mark.parametrize("case", list(BAD_UNWRAPS))
def test_every_unwrap_failure_is_the_same_error(case):
    w = sig_crypto.wrap_private_key(PKCS8, "rahasia123", USER, KEY_ID)
    with pytest.raises(HTTPException) as e:
        sig_crypto.unwrap_private_key(*BAD_UNWRAPS[case](w))
    assert (e.value.status_code, e.value.detail) == (403, "INVALID_PASSWORD")
    assert e.value.__cause__ is None and e.value.__suppress_context__


# --- hygiene --------------------------------------------------------------------------------


def test_nothing_secret_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    w = sig_crypto.wrap_private_key(PKCS8, "rahasia123", USER, KEY_ID)
    pkcs8 = sig_crypto.unwrap_private_key(w, "rahasia123", USER, KEY_ID)
    n, e, d = sig_crypto.private_numbers(pkcs8)
    sig_crypto.verify_digest(n, e, digest(), sig_crypto.sign_digest(d, n, e, digest()))
    with pytest.raises(HTTPException):
        sig_crypto.unwrap_private_key(w, "salah", USER, KEY_ID)
    assert caplog.records == []


def test_source_rules():
    source = inspect.getsource(sig_crypto)
    for banned in ("import logging", "import random", "MODE_ECB", "pkcs1_15.new", "Crypto.Signature"):
        assert banned not in source
