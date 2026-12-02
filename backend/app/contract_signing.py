"""Contract signing service (A3 S5, owner: Axel). No endpoints: routers/contracts.py (S6) calls in.

  put_contract_revision(db, contract, pdf)  store a revision as A1 copies (aes, des, rc4 under
                                            ENCRYPTION_POLICY=assignment); replaces the old copies
  open_contract(db, contract)               plaintext of the latest revision, sha256 checked first
  sign(db, contract, user, password)        the next signature: owner in draft, applicant in
                                            awaiting_applicant
  verify_pdf(db, pdf, expected=None)        status per signature, never raises for a bad PDF
  expected_for(contract)                    the expected signers of a contract, for verify_pdf

Statuses, first hit wins: MALFORMED (rule 1 or an unreadable CMS), TAMPERED (range hash is not
messageDigest), BAD_SIGNATURE, MODIFIED_AFTER_SIGNING (rules 3 and 4, from app.pdf_sign),
UNKNOWN_SIGNER (fingerprint not in user_signing_keys), WRONG_SIGNER (key of another user than
expected), VALID. Trust comes from the key's fingerprint in our database: a revoked key still
verifies, so contracts signed before a key change stay valid.

The password and the private key are never stored or logged; their variables are deleted after
use (best effort: Python may keep copies). Audit and rate limiting belong to the router.
"""
import functools
import hashlib
import hmac
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone

from fastapi import HTTPException
from pypdf.errors import PyPdfError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crypto, der, documents, pdf_sign, sig_crypto, storage
from app.models import Contract, ContractCopy, ContractSignature, User, UserSigningKey
from app.routers.signing_keys import active_key

CHUNK_SIZE = crypto.CHUNK_SIZE
PARTIES = ("owner", "applicant")  # signature 1, signature 2
_REASONS = {"owner": "Pemilik lowongan - kontrak TCancy", "applicant": "Pelamar - kontrak TCancy"}
# status -> (party, column holding the signer, next status, timestamp column)
_TURNS = {
    "draft": ("owner", "owner_id", "awaiting_applicant", "sent_at"),
    "awaiting_applicant": ("applicant", "applicant_id", "completed", "completed_at"),
}
_WRAP_COLUMNS = ("private_key_wrapped", "kdf_salt", "kdf_iterations", "wrap_nonce")
_PDF_ERRORS = (pdf_sign.PdfSignError, PyPdfError, ValueError, KeyError, TypeError, AttributeError,
               IndexError, RecursionError, AssertionError)


def _item(contract_id: uuid.UUID) -> str:
    return "contract:%s" % contract_id


def _encrypt(data: bytes, alg: str, salt: bytes, nonce: bytes | None, item: str):
    for index, chunk in enumerate(documents._rechunk([data])):
        yield documents._ENCRYPT[alg](chunk, salt, nonce, item, index)


# --- storage -------------------------------------------------------------------------------


def put_contract_revision(db: Session, contract: Contract, pdf: bytes) -> None:
    """Store pdf as the contract's latest revision and commit everything pending in the session.

    New files first; on any failure the session is rolled back and the new files deleted
    (StorageError -> 500 STORAGE_ERROR). The old copies' files are deleted only after the commit.
    """
    if contract.id is None:
        contract.id = uuid.uuid4()
    item = _item(contract.id)
    new_keys = []
    try:
        copies = []
        for alg in documents._algorithms():
            salt, nonce = crypto.new_params(alg, item)
            key = storage.write(_encrypt(pdf, alg, salt, nonce, item))
            new_keys.append(key)
            copies.append(ContractCopy(
                contract_id=contract.id, algorithm=alg, salt=salt, nonce=nonce, storage_key=key,
                chunk_size=CHUNK_SIZE, ciphertext_size=len(pdf),
            ))
        old = list(db.scalars(select(ContractCopy).where(ContractCopy.contract_id == contract.id)))
        old_keys = [c.storage_key for c in old]
        for c in old:
            db.delete(c)
        contract.size = len(pdf)
        contract.sha256 = hashlib.sha256(pdf).hexdigest()
        db.add(contract)
        db.flush()  # old copies gone before the new ones: (contract_id, algorithm) is unique
        db.add_all(copies)
        db.commit()
    except Exception as e:
        db.rollback()
        for key in new_keys:
            storage.delete(key)
        if isinstance(e, storage.StorageError):
            raise HTTPException(status_code=500, detail="STORAGE_ERROR") from e
        raise
    for key in old_keys:
        storage.delete(key)


def _read(db: Session, contract: Contract) -> bytes:
    copy = db.scalar(select(ContractCopy).where(
        ContractCopy.contract_id == contract.id, ContractCopy.algorithm == "aes",
    ))
    if copy is None:
        raise HTTPException(status_code=404, detail="CONTRACT_NOT_FOUND")
    try:
        plain = b"".join(documents._decrypt(
            storage.read(copy.storage_key), "aes", copy.salt, copy.nonce, _item(contract.id),
        ))
    except storage.StorageError:
        raise HTTPException(status_code=500, detail="STORAGE_ERROR")
    if len(plain) != contract.size or hashlib.sha256(plain).hexdigest() != contract.sha256:
        raise HTTPException(status_code=500, detail="INTEGRITY_ERROR")
    return plain


def open_contract(db: Session, contract: Contract) -> Iterator[bytes]:
    """The latest revision in chunks of CHUNK_SIZE, checked against Contract.sha256 before
    anything is returned: 404 CONTRACT_NOT_FOUND, 500 STORAGE_ERROR, 500 INTEGRITY_ERROR."""
    plain = _read(db, contract)
    return (plain[i:i + CHUNK_SIZE] for i in range(0, len(plain), CHUNK_SIZE))


# --- signing -------------------------------------------------------------------------------


def expected_for(contract: Contract) -> dict:
    return {"owner": contract.owner_id, "applicant": contract.applicant_id}


def sign(db: Session, contract: Contract, user: User, password: str) -> ContractSignature:
    """Add the user's signature as a new revision. Errors: 409 NOT_YOUR_TURN,
    SIGNING_KEY_NOT_FOUND, SIGNING_KEY_EXPIRED, OWNER_SIGNATURE_INVALID; 403 INVALID_PASSWORD;
    422 with a pdf_sign code; 500 STORAGE_ERROR / INTEGRITY_ERROR. Nothing changes on failure."""
    try:
        contract = db.scalar(select(Contract).where(Contract.id == contract.id).with_for_update()
                             .execution_options(populate_existing=True))
        turn = _TURNS.get(contract.status) if contract is not None else None
        if turn is None or getattr(contract, turn[1]) != user.id:
            raise HTTPException(status_code=409, detail="NOT_YOUR_TURN")
        party, _, next_status, stamp = turn
        key = active_key(db, user.id)
        if key is None:
            raise HTTPException(status_code=409, detail="SIGNING_KEY_NOT_FOUND")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        if key.expires_at <= now:
            raise HTTPException(status_code=409, detail="SIGNING_KEY_EXPIRED")
        pdf = _read(db, contract)
        if party == "applicant":
            found = verify_pdf(db, pdf, expected_for(contract))["signatures"]
            if [s["status"] for s in found] != ["VALID"]:
                raise HTTPException(status_code=409, detail="OWNER_SIGNATURE_INVALID")

        pkcs8 = sig_crypto.unwrap_private_key(
            {c: getattr(key, c) for c in _WRAP_COLUMNS}, password, user.id, key.id)
        del password
        n, e, d = sig_crypto.private_numbers(pkcs8)
        del pkcs8
        prepared = pdf_sign.prepare(pdf, user.username, _REASONS[party], now)
        digest = hashlib.sha256(pdf_sign.signed_content(prepared.pdf, prepared.byte_range)).digest()
        signer = functools.partial(sig_crypto.sign_digest, d, n, e)  # no closure over d
        del d
        cms = der.build_cms(digest, bytes(key.certificate_der), signer, now)
        del signer
        signed = pdf_sign.embed(prepared, cms)

        row = ContractSignature(
            contract_id=contract.id, party=party, signing_key_id=key.id,
            revision=len(pdf_sign._revision_ends(signed)), byte_range_end=len(signed), signed_at=now,
        )
        db.add(row)
        contract.status = next_status
        setattr(contract, stamp, now)
    except pdf_sign.PdfSignError as err:
        db.rollback()
        raise HTTPException(status_code=422, detail=err.code) from None
    except Exception:
        db.rollback()
        raise
    put_contract_revision(db, contract, signed)  # the one commit: revision, row and status
    db.refresh(row)
    return row


# --- verifying -----------------------------------------------------------------------------


def _verify_one(db: Session, data: bytes, sig: pdf_sign.Signature, check: pdf_sign.Check,
                ends: set[int], expected: dict | None) -> dict:
    party = PARTIES[sig.index - 1] if sig.index <= len(PARTIES) else None
    out = {"index": sig.index, "party": party, "status": "MALFORMED", "signer": None,
           "signed_at": None, "covers_revision": None, "reasons": list(check.reasons)}
    if check.status == "MALFORMED":
        return out
    out["covers_revision"] = sum(1 for end in ends if end <= sig.end)
    try:
        info = der.parse_cms(sig.cms)
        cert = der.parse_certificate(info.cert_der)
        n, e = der.rsa_public_numbers(cert.spki)
    except der.DerError:
        out["reasons"] = ["the signature is not a CMS this service reads"]
        return out
    fingerprint = sig_crypto.fingerprint(cert.spki)
    found = db.execute(
        select(UserSigningKey.user_id, User.username).join(User, User.id == UserSigningKey.user_id)
        .where(UserSigningKey.fingerprint == fingerprint).limit(1)
    ).first()
    out["signer"] = {"username": found.username if found else None, "fingerprint": fingerprint}
    out["signed_at"] = info.signing_time

    content = hashlib.sha256(pdf_sign.signed_content(data, sig.byte_range)).digest()
    if not hmac.compare_digest(content, info.content_hash):
        out.update(status="TAMPERED", reasons=["the signed bytes do not match messageDigest"])
    elif not sig_crypto.verify_digest(n, e, hashlib.sha256(info.signed_attrs_der).digest(), info.signature):
        out.update(status="BAD_SIGNATURE", reasons=["the signature does not verify with the certificate's key"])
    elif check.status:
        out["status"] = check.status
    elif found is None:
        out.update(status="UNKNOWN_SIGNER", reasons=["the key is not a TCancy signing key"])
    elif expected is not None and expected.get(party) != found.user_id:
        out.update(status="WRONG_SIGNER", reasons=["the key does not belong to the expected %s" % party])
    else:
        out.update(status="VALID", reasons=[])
    return out


def verify_pdf(db: Session, pdf: bytes, expected: dict | None = None) -> dict:
    """{overall, signatures: [{index, party, status, signer, signed_at, covers_revision, reasons}]}.

    expected: {"owner": user_id, "applicant": user_id} (expected_for); without it any key in
    user_signing_keys is accepted. overall: NOT_SIGNED, VALID, or the first signature's status
    that is not VALID; a file that cannot be read is MALFORMED with no signatures.
    """
    try:
        sigs = pdf_sign.extract(pdf)
        checks = pdf_sign.check(pdf)
        ends = pdf_sign._revision_ends(pdf)
    except _PDF_ERRORS:
        return {"overall": "MALFORMED", "signatures": []}
    results = [_verify_one(db, pdf, s, c, ends, expected) for s, c in zip(sigs, checks)]
    if not results:
        overall = "NOT_SIGNED"
    else:
        overall = next((r["status"] for r in results if r["status"] != "VALID"), "VALID")
    return {"overall": overall, "signatures": results}
