"""Signing keys of the current user.

Endpoints to be filled in (S4):
  POST /me/signing-key               {password}: new key pair + self-signed certificate; the old
                                     key is revoked, never deleted. 403 INVALID_PASSWORD
  GET  /me/signing-key               metadata of the active key; 404 SIGNING_KEY_NOT_FOUND
  GET  /me/signing-key/certificate   the certificate (DER), to trust it in a PDF reader
Rate limited with app.limits.sign; audit sign.key_create (no password, no key material).
"""
from fastapi import APIRouter

router = APIRouter(prefix="/api/v1", tags=["signing-keys"])
