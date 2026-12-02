"""RSA signatures for contract signing (owner: Axel).

Library use is limited to key generation, hashing and AES; the rest is written here:
  - an RSA-3072 key pair (pycryptodome RSA.generate), e = 65537
  - EMSA-PKCS1-v1_5 encoding with the SHA-256 DigestInfo (RFC 8017, 9.2), written by hand
  - sign: s = EM^d mod n with blinding, checked against (n, e) before it is returned
  - verify: rebuild the whole EM and compare it in constant time (hmac.compare_digest), so a
    short padding, another DigestInfo or trailing data can never pass
  - wrap/unwrap the private key (PKCS#8 DER) with AES-256-GCM under
    PBKDF2-HMAC-SHA256(password, salt, config.SIGN_PBKDF2_ITERATIONS), AAD = user_id || key_id
pycryptodome's pkcs1_15 is used in tests only, as a reference.

Pure functions: no database, no storage, no logging. Randomness only from secrets.
"""
import hashlib
import hmac
import math
import secrets
import uuid
from collections.abc import Mapping
from typing import NamedTuple

from Crypto.Cipher import AES
from Crypto.PublicKey import RSA
from fastapi import HTTPException

from app import config

RSA_BITS = 3072
RSA_EXPONENT = 65537
DIGEST_BYTES = 32
# DER of DigestInfo { AlgorithmIdentifier { sha256, NULL }, OCTET STRING (32) }, without the hash.
SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")
MIN_PADDING = 8  # at least eight 0xFF bytes (RFC 8017, 9.2 step 5)
SALT_BYTES = 16
NONCE_BYTES = 12
TAG_BYTES = 16
KEY_BYTES = 32


class KeyPair(NamedTuple):
    n: int
    e: int
    d: int
    spki: bytes  # SubjectPublicKeyInfo DER
    pkcs8: bytes  # PKCS#8 PrivateKeyInfo DER, unencrypted: wrap it right away


def generate_keypair() -> KeyPair:
    key = RSA.generate(RSA_BITS, e=RSA_EXPONENT)
    return KeyPair(
        key.n, key.e, key.d,
        key.public_key().export_key("DER"),
        key.export_key("DER", pkcs=8),
    )


def fingerprint(spki: bytes) -> str:
    """SHA-256 of the SPKI DER, lowercase hex."""
    return hashlib.sha256(spki).hexdigest()


def private_numbers(pkcs8: bytes) -> tuple[int, int, int]:
    """(n, e, d) of an unwrapped PKCS#8 key."""
    key = RSA.import_key(pkcs8)
    if not key.has_private():
        raise ValueError("not a private key")
    return key.n, key.e, key.d


def _k(n: int) -> int:
    return (n.bit_length() + 7) // 8


def emsa_pkcs1_v15(digest: bytes, k: int) -> bytes:
    """EM = 00 01 FF..FF 00 || DigestInfo(SHA-256) || H, k bytes long."""
    if len(digest) != DIGEST_BYTES:
        raise ValueError("digest must be a SHA-256 hash")
    t = SHA256_DIGEST_INFO + digest
    if k < len(t) + 3 + MIN_PADDING:
        raise ValueError("modulus too short")
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def sign_raw(d: int, n: int, e: int, em: bytes) -> bytes:
    """s = EM^d mod n as k bytes. Blinded with a random r; checked with (n, e) before returning."""
    k = _k(n)
    if e != RSA_EXPONENT:
        raise ValueError("e must be 65537")
    m = int.from_bytes(em, "big")
    if len(em) != k or m >= n:
        raise ValueError("EM must be k bytes and smaller than n")
    while True:  # r in [2, n-1], invertible mod n
        r = secrets.randbelow(n - 2) + 2
        if math.gcd(r, n) == 1:
            break
    s = pow(m * pow(r, e, n) % n, d, n) * pow(r, -1, n) % n
    if pow(s, e, n) != m:  # a faulty result could leak a factor of n; never hand it out
        raise RuntimeError("signature check failed")
    return s.to_bytes(k, "big")


def verify_raw(n: int, e: int, s: bytes, em: bytes) -> bool:
    k = _k(n)
    if e != RSA_EXPONENT or len(s) != k or len(em) != k:
        return False
    value = int.from_bytes(s, "big")
    if value >= n:
        return False
    return hmac.compare_digest(pow(value, e, n).to_bytes(k, "big"), em)


def sign_digest(d: int, n: int, e: int, digest: bytes) -> bytes:
    return sign_raw(d, n, e, emsa_pkcs1_v15(digest, _k(n)))


def verify_digest(n: int, e: int, digest: bytes, s: bytes) -> bool:
    try:
        em = emsa_pkcs1_v15(digest, _k(n))
    except ValueError:
        return False
    return verify_raw(n, e, s, em)


def _wrap_key(password: str, salt: bytes, iterations: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations, KEY_BYTES)


def _aad(user_id: uuid.UUID, key_id: uuid.UUID) -> bytes:
    return user_id.bytes + key_id.bytes


def wrap_private_key(pkcs8: bytes, password: str, user_id: uuid.UUID, key_id: uuid.UUID) -> dict:
    """The private key under the user's password, as the UserSigningKey columns of the same names.

    key_id must be the id the key row will get, so the caller creates it (uuid4) first.
    """
    salt = secrets.token_bytes(SALT_BYTES)
    nonce = secrets.token_bytes(NONCE_BYTES)
    iterations = config.SIGN_PBKDF2_ITERATIONS
    cipher = AES.new(_wrap_key(password, salt, iterations), AES.MODE_GCM, nonce=nonce)
    cipher.update(_aad(user_id, key_id))
    ciphertext, tag = cipher.encrypt_and_digest(pkcs8)
    return {
        "private_key_wrapped": ciphertext + tag, "kdf_salt": salt,
        "kdf_iterations": iterations, "wrap_nonce": nonce,
    }


def unwrap_private_key(wrapped: Mapping, password: str, user_id: uuid.UUID, key_id: uuid.UUID) -> bytes:
    """The PKCS#8 key. Any failure (wrong password, other user or key, changed bytes) is the same
    403 INVALID_PASSWORD: a wrong password and tampering are deliberately indistinguishable."""
    try:
        blob = bytes(wrapped["private_key_wrapped"])
        if len(blob) <= TAG_BYTES:
            raise ValueError("too short")
        key = _wrap_key(password, bytes(wrapped["kdf_salt"]), int(wrapped["kdf_iterations"]))
        cipher = AES.new(key, AES.MODE_GCM, nonce=bytes(wrapped["wrap_nonce"]))
        cipher.update(_aad(user_id, key_id))
        return cipher.decrypt_and_verify(blob[:-TAG_BYTES], blob[-TAG_BYTES:])
    except (ValueError, TypeError, KeyError):
        raise HTTPException(status_code=403, detail="INVALID_PASSWORD") from None
