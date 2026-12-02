"""Signing keys of the current user (A3, owner: Raynald).

  POST /me/signing-key               {password}: new RSA-3072 key pair and a self-signed X.509
                                     certificate; the old key is revoked, never deleted, so
                                     contracts it signed stay verifiable. 403 INVALID_PASSWORD
  GET  /me/signing-key               the active (unrevoked) key; 404 SIGNING_KEY_NOT_FOUND
  GET  /me/signing-key/certificate   the certificate (DER), to trust it in a PDF reader

The private key leaves this module only wrapped: AES-256-GCM under PBKDF2(password), see
app.sig_crypto. The password is asked every time because it both authorises the new key and
seals it; it is used once, never stored and never logged. Every attempt is rate limited
(app.limits.sign) before the password is looked at, like a login.
"""
import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import account, audit, config, der, limits, sig_crypto
from app.db import get_db
from app.deps import require_role
from app.models import User, UserSigningKey

router = APIRouter(prefix="/api/v1", tags=["signing-keys"])
SIGNER = require_role("admin", "alumni", "applicant")  # active accounts only: pending cannot sign
ALGORITHM = "RSA-3072-PKCS1v15-SHA256"
_UNSAFE_FILENAME = re.compile(r"[^a-z0-9._-]+")


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=256)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _view(key: UserSigningKey) -> dict:
    return {
        "id": str(key.id),
        "algorithm": key.algorithm,
        "fingerprint": key.fingerprint,
        "cert_serial": key.cert_serial,
        "created_at": key.created_at,
        "expires_at": key.expires_at,
        "expired": key.expires_at <= _now(),
    }


def active_key(db: Session, user_id: uuid.UUID) -> UserSigningKey | None:
    """The user's unrevoked signing key, expired or not (callers decide what expired means)."""
    return db.scalar(select(UserSigningKey).where(
        UserSigningKey.user_id == user_id, UserSigningKey.revoked_at.is_(None),
    ))


def _signer(pair: sig_crypto.KeyPair):
    """The self-signature of the certificate: the new key signs its own certificate."""
    return lambda digest: sig_crypto.sign_digest(pair.d, pair.n, pair.e, digest)


@router.post("/me/signing-key", status_code=201)
def create_signing_key(
    body: PasswordIn, request: Request, user: User = Depends(SIGNER), db: Session = Depends(get_db),
):
    limits.sign(request, user.id)
    if not account.password_matches(user, body.password):
        raise HTTPException(status_code=403, detail="INVALID_PASSWORD")

    pair = sig_crypto.generate_keypair()
    key_id = uuid.uuid4()  # the wrap's AAD names it, so it is chosen before the row exists
    now = _now().replace(microsecond=0)  # same second as the certificate's notBefore
    certificate = der.build_certificate(
        pair.spki, user.username, _signer(pair), now=now, days=config.SIGNING_KEY_TTL_DAYS,
    )
    cert = der.parse_certificate(certificate)
    wrapped = sig_crypto.wrap_private_key(pair.pkcs8, body.password, user.id, key_id)
    del pair  # best effort: no reference to the plaintext private key outlives this point
    fingerprint = sig_crypto.fingerprint(cert.spki)

    try:
        old = db.scalars(select(UserSigningKey).where(
            UserSigningKey.user_id == user.id, UserSigningKey.revoked_at.is_(None),
        ).with_for_update()).all()
        for key in old:
            key.revoked_at = now
        db.flush()  # the revoke before the insert, for the one-active-key index
        new = UserSigningKey(
            id=key_id, user_id=user.id, algorithm=ALGORITHM,
            public_key_spki=cert.spki, certificate_der=certificate,
            cert_serial=format(cert.serial, "x"), fingerprint=fingerprint,
            created_at=now, expires_at=cert.not_after, **wrapped,
        )
        db.add(new)
        # Fingerprint and counts only: never the password or any key material.
        audit.record(
            db, actor_id=user.id, actor_role=user.role, action="sign.key_create",
            target_type="signing_key", target_id=key_id,
            details=audit.details(
                fingerprint=fingerprint, valid_days=config.SIGNING_KEY_TTL_DAYS, revoked=len(old),
            ),
            **audit.client(request),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(new)
    return _view(new)


@router.get("/me/signing-key")
def current_signing_key(user: User = Depends(SIGNER), db: Session = Depends(get_db)):
    key = active_key(db, user.id)
    if key is None:
        raise HTTPException(status_code=404, detail="SIGNING_KEY_NOT_FOUND")
    return _view(key)


@router.get("/me/signing-key/certificate")
def signing_certificate(user: User = Depends(SIGNER), db: Session = Depends(get_db)):
    key = active_key(db, user.id)
    if key is None:
        raise HTTPException(status_code=404, detail="SIGNING_KEY_NOT_FOUND")
    return Response(
        content=bytes(key.certificate_der),
        media_type="application/pkix-cert",
        # a username may hold quotes or spaces; keep the header to safe characters
        headers={"Content-Disposition": 'attachment; filename="tcancy-%s.cer"'
                 % (_UNSAFE_FILENAME.sub("_", user.username) or "key")},
    )
