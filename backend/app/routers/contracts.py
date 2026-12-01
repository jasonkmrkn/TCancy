"""Contracts between a vacancy owner and the accepted applicant.

Endpoints to be filled in (S6):
  POST /applications/{id}/contract   vacancy owner uploads the PDF (draft, or replaces the draft)
  GET  /me/contracts                 contracts as vacancy owner or as applicant
  GET  /contracts/{id}               metadata, status, signature summary (others: 404)
  GET  /contracts/{id}/file          latest revision
  POST /contracts/{id}/sign          {password}, owner in draft, applicant in awaiting_applicant
  POST /contracts/{id}/reject        applicant, in awaiting_applicant
  POST /contracts/{id}/cancel        vacancy owner, in draft or awaiting_applicant
  GET  /contracts/{id}/verification  result per signature + overall
  POST /signatures/verify            any signed PDF, not stored
Signing goes through app.contract_signing; the sign endpoint calls app.limits.sign first.
"""
from fastapi import APIRouter

router = APIRouter(prefix="/api/v1", tags=["contracts"])
