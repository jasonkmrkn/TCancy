"""RSA signatures for contract signing.

To be filled in (S1). Library use is limited to key generation, hashing and AES; the rest is
written here:
  - generate an RSA-3072 key pair (pycryptodome RSA.generate), e = 65537
  - EMSA-PKCS1-v1_5 encoding with the SHA-256 DigestInfo, written by hand
  - sign: s = pow(EM, d, n) with blinding, checked against (n, e) before it is returned
  - verify: rebuild the whole EM and compare it in constant time (hmac.compare_digest)
  - wrap/unwrap the private key (PKCS#8 DER) with AES-256-GCM under
    PBKDF2-HMAC-SHA256(password, salt, config.SIGN_PBKDF2_ITERATIONS), AAD = user_id || key_id
pycryptodome's pkcs1_15 may be used in tests only, as a reference.
"""
