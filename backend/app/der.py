"""Minimal DER encoder/decoder, X.509 self-signed certificates, CMS SignedData.

To be filled in (S2): only the structures the signatures need. The certificate is X.509 v3,
valid config.SIGNING_KEY_TTL_DAYS days, KeyUsage digitalSignature + nonRepudiation,
CN = username, O = TCancy. CMS SignedData (adbe.pkcs7.detached) carries the certificate and the
signed attributes contentType, messageDigest and signingTime. The decoder rejects broken DER.
"""
