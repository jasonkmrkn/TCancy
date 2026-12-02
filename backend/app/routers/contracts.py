"""Contracts between a vacancy owner and the accepted applicant (A3 S6, owner: Axel).

  POST /applications/{id}/contract   vacancy owner uploads the PDF (draft, or replaces the draft)
  GET  /me/contracts                 contracts as vacancy owner or as applicant
  GET  /contracts/{id}               metadata, status, signature summary (others: 404)
  GET  /contracts/{id}/file          latest revision
  POST /contracts/{id}/sign          {password}, owner in draft, applicant in awaiting_applicant
  POST /contracts/{id}/reject        applicant, in awaiting_applicant
  POST /contracts/{id}/cancel        vacancy owner, in draft or awaiting_applicant
  GET  /contracts/{id}/verification  result per signature + overall
  POST /signatures/verify            any signed PDF, not stored

Status: draft -> awaiting_applicant -> completed through signatures (written by
app.contract_signing.sign), rejected and cancelled through _close. Who may do what in which
status is the one table _ALLOWED; every handler checks it with _require.
PDF and crypto work is only called here: app.pdf_sign (normalise), app.contract_signing (S5).
"""
import uuid
from datetime import datetime, timezone

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import config, contract_signing, limits, pdf_sign
from app.db import get_db
from app.deps import get_current_user, require_role
from app.models import Application, Contract, ContractSignature, Job, User, UserSigningKey
from app.upload import MultipartUpload, checked_upload

router = APIRouter(prefix="/api/v1", tags=["contracts"])
OWNER = require_role("alumni", "admin")
PARTY = require_role("admin", "alumni", "applicant")
ACTIVE = ("draft", "awaiting_applicant", "completed")

# (action, party) -> statuses it is allowed in
_ALLOWED = {
    ("sign", "owner"): {"draft"},
    ("sign", "applicant"): {"awaiting_applicant"},
    ("reject", "applicant"): {"awaiting_applicant"},
    ("cancel", "owner"): {"draft", "awaiting_applicant"},
}
_CLOSE = {"reject": ("rejected", "rejected_by_applicant"), "cancel": ("cancelled", "cancelled_by_owner")}
# contract_signing.sign codes -> the codes of this API
_SIGN_CODES = {"NOT_YOUR_TURN": "CONTRACT_STATE", "SIGNING_KEY_NOT_FOUND": "NO_SIGNING_KEY"}


class PasswordIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str = Field(min_length=1, max_length=256)


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def _party(contract: Contract, user: User) -> str | None:
    if user.id == contract.owner_id:
        return "owner"
    if user.id == contract.applicant_id:
        return "applicant"
    return None


def _load(db: Session, contract_id: str, user: User, lock: bool = False) -> Contract:
    """The contract when the user is one of its two parties, else 404 CONTRACT_NOT_FOUND."""
    cid = _uuid(contract_id)
    query = select(Contract).where(Contract.id == cid)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    contract = db.scalar(query) if cid else None
    if contract is None or _party(contract, user) is None:
        raise HTTPException(status_code=404, detail="CONTRACT_NOT_FOUND")
    return contract


def _require(contract: Contract, user: User, action: str) -> None:
    if contract.status not in _ALLOWED.get((action, _party(contract, user)), ()):
        raise HTTPException(status_code=409, detail="CONTRACT_STATE")


def _close(db: Session, contract_id: str, user: User, action: str) -> Contract:
    contract = _load(db, contract_id, user, lock=True)
    try:
        _require(contract, user, action)
        contract.status, contract.close_reason = _CLOSE[action]
        contract.closed_at = datetime.now(timezone.utc)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return contract


def _view(db: Session, contract: Contract, user: User) -> dict:
    sigs = db.execute(
        select(ContractSignature.party, ContractSignature.signed_at, ContractSignature.revision, User.username)
        .join(UserSigningKey, UserSigningKey.id == ContractSignature.signing_key_id)
        .join(User, User.id == UserSigningKey.user_id)
        .where(ContractSignature.contract_id == contract.id)
        .order_by(ContractSignature.revision)
    ).all()
    return {
        "id": str(contract.id), "application_id": str(contract.application_id),
        "status": contract.status, "role": _party(contract, user),
        "size": contract.size, "sha256": contract.sha256, "created_at": contract.created_at,
        "sent_at": contract.sent_at, "completed_at": contract.completed_at,
        "closed_at": contract.closed_at, "close_reason": contract.close_reason,
        "signatures": [
            {"party": s.party, "signer": s.username, "signed_at": s.signed_at, "revision": s.revision}
            for s in sigs
        ],
    }


def _read_pdf(upload: MultipartUpload) -> bytes:
    return b"".join(checked_upload(upload, "contract", config.CONTRACT_MAX_BYTES))


# --- upload --------------------------------------------------------------------------------


def _store(db: Session, user: User, application_id: str, upload: MultipartUpload) -> dict:
    aid = _uuid(application_id)
    application = db.scalar(
        select(Application).join(Job, Job.id == Application.job_id)
        .where(Application.id == aid, Job.owner_id == user.id)
    ) if aid else None
    if application is None:
        raise HTTPException(status_code=404, detail="APPLICATION_NOT_FOUND")
    if application.status != "accepted":
        raise HTTPException(status_code=409, detail="APPLICATION_NOT_ACCEPTED")
    try:
        pdf = pdf_sign.normalise(_read_pdf(upload))
    except pdf_sign.PdfSignError as e:
        raise HTTPException(status_code=422, detail=e.code) from None

    contract = db.scalar(select(Contract).where(
        Contract.application_id == application.id, Contract.status.in_(ACTIVE),
    ).with_for_update())
    if contract is not None and contract.status != "draft":
        db.rollback()
        raise HTTPException(status_code=409, detail="CONTRACT_EXISTS")
    if contract is None:
        contract = Contract(application_id=application.id, owner_id=user.id,
                            applicant_id=application.applicant_id)
    try:
        contract_signing.put_contract_revision(db, contract, pdf)  # rolls back and cleans up on failure
    except IntegrityError:  # another upload won the race: one active contract per application
        raise HTTPException(status_code=409, detail="CONTRACT_EXISTS") from None
    db.refresh(contract)
    return _view(db, contract, user)


@router.post("/applications/{application_id}/contract", status_code=201)
async def upload_contract(
    application_id: str, request: Request, user: User = Depends(OWNER), db: Session = Depends(get_db),
):
    upload = MultipartUpload(request)
    await upload.start()
    return await anyio.to_thread.run_sync(_store, db, user, application_id, upload)


# --- reading -------------------------------------------------------------------------------


@router.get("/me/contracts")
def my_contracts(user: User = Depends(PARTY), db: Session = Depends(get_db)):
    rows = db.scalars(select(Contract).where(
        or_(Contract.owner_id == user.id, Contract.applicant_id == user.id),
    ).order_by(Contract.created_at.desc()))
    return [_view(db, c, user) for c in rows]


@router.get("/contracts/{contract_id}")
def get_contract(contract_id: str, user: User = Depends(PARTY), db: Session = Depends(get_db)):
    return _view(db, _load(db, contract_id, user), user)


@router.get("/contracts/{contract_id}/file")
def contract_file(contract_id: str, user: User = Depends(PARTY), db: Session = Depends(get_db)):
    contract = _load(db, contract_id, user)
    return StreamingResponse(
        contract_signing.open_contract(db, contract), media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="contract-%s.pdf"' % contract.id},
    )


@router.get("/contracts/{contract_id}/verification")
def contract_verification(contract_id: str, user: User = Depends(PARTY), db: Session = Depends(get_db)):
    contract = _load(db, contract_id, user)
    pdf = b"".join(contract_signing.open_contract(db, contract))
    return contract_signing.verify_pdf(db, pdf, contract_signing.expected_for(contract))


# --- status changes ------------------------------------------------------------------------


@router.post("/contracts/{contract_id}/sign")
def sign_contract(
    contract_id: str, body: PasswordIn, request: Request,
    user: User = Depends(PARTY), db: Session = Depends(get_db),
):
    contract = _load(db, contract_id, user)
    limits.sign(request, user.id)  # before the password is looked at
    _require(contract, user, "sign")
    try:
        contract_signing.sign(db, contract, user, body.password)
    except HTTPException as e:
        code = _SIGN_CODES.get(e.detail)
        if code is None:
            raise
        raise HTTPException(status_code=e.status_code, detail=code) from None
    return _view(db, _load(db, contract_id, user), user)


@router.post("/contracts/{contract_id}/reject")
def reject_contract(contract_id: str, user: User = Depends(PARTY), db: Session = Depends(get_db)):
    return _view(db, _close(db, contract_id, user, "reject"), user)


@router.post("/contracts/{contract_id}/cancel")
def cancel_contract(contract_id: str, user: User = Depends(PARTY), db: Session = Depends(get_db)):
    return _view(db, _close(db, contract_id, user, "cancel"), user)


# --- verifying any PDF ---------------------------------------------------------------------


@router.post("/signatures/verify")
async def verify_signatures(
    request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    upload = MultipartUpload(request)
    await upload.start()
    return await anyio.to_thread.run_sync(
        lambda: contract_signing.verify_pdf(db, _read_pdf(upload)))  # not stored
