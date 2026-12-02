"""A3 S5 (Axel): storing, signing and verifying contracts."""
import hashlib
import logging
import os
import random
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app import config, contract_signing, der, pdf_sign, sig_crypto, storage
from app.db import SessionLocal
from app.models import Application, Contract, ContractCopy, ContractSignature, Job, User, UserSigningKey
from test_job import make_user
from test_pdf_sign import append_revision, contract, patch_byte_range

PASSWORD = "rahasia123"
_PAIRS: list = []


def pair(i):
    while len(_PAIRS) <= i:
        _PAIRS.append(sig_crypto.generate_keypair())
    return _PAIRS[i]


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    monkeypatch.setattr(config, "SIGN_PBKDF2_ITERATIONS", 1000)


def now():
    return datetime.now(timezone.utc).replace(microsecond=0)


def certificate(p, cn, when=None):
    return der.build_certificate(p.spki, cn, lambda h: sig_crypto.sign_digest(p.d, p.n, p.e, h), now=when or now())


def add_key(db, user_id, username, p):
    key_id = uuid.uuid4()
    cert = certificate(p, username)
    info = der.parse_certificate(cert)
    db.add(UserSigningKey(
        id=key_id, user_id=user_id, algorithm="RSA-3072-PKCS1v15-SHA256", public_key_spki=p.spki,
        certificate_der=cert, cert_serial=format(info.serial, "x"), fingerprint=sig_crypto.fingerprint(p.spki),
        expires_at=info.not_after, **sig_crypto.wrap_private_key(p.pkcs8, PASSWORD, user_id, key_id),
    ))


@pytest.fixture
def deal(client):
    owner = uuid.UUID(make_user(client, "pemilik", "alumni"))
    applicant = uuid.UUID(make_user(client, "pelamar", "applicant"))
    other = uuid.UUID(make_user(client, "orang_lain", "alumni"))
    with SessionLocal() as db:
        job = Job(owner_id=owner, title="Backend Intern", company="Acme", type="internship",
                  work_mode="remote", description="x")
        db.add(job)
        db.flush()
        application = Application(job_id=job.id, applicant_id=applicant)
        db.add(application)
        db.flush()
        add_key(db, owner, "pemilik", pair(0))
        add_key(db, applicant, "pelamar", pair(1))
        add_key(db, other, "orang_lain", pair(2))
        c = Contract(application_id=application.id, owner_id=owner, applicant_id=applicant)
        contract_signing.put_contract_revision(db, c, pdf_sign.normalise(contract()))
        return SimpleNamespace(owner=owner, applicant=applicant, other=other, id=c.id)


def sign_as(deal, user_id, password=PASSWORD):
    with SessionLocal() as db:
        return contract_signing.sign(db, db.get(Contract, deal.id), db.get(User, user_id), password)


def pdf_of(deal):
    with SessionLocal() as db:
        return b"".join(contract_signing.open_contract(db, db.get(Contract, deal.id)))


def verify(pdf, deal=None):
    with SessionLocal() as db:
        expected = contract_signing.expected_for(db.get(Contract, deal.id)) if deal else None
        return contract_signing.verify_pdf(db, pdf, expected)


def statuses(pdf, deal=None):
    return [s["status"] for s in verify(pdf, deal)["signatures"]]


def sign_bytes(pdf, p, cn):
    """What sign() does, with any key and certificate: an attacker's tool."""
    prepared = pdf_sign.prepare(pdf, cn, "x", now())
    digest = hashlib.sha256(pdf_sign.signed_content(prepared.pdf, prepared.byte_range)).digest()
    cms = der.build_cms(digest, certificate(p, cn), lambda h: sig_crypto.sign_digest(p.d, p.n, p.e, h), now())
    return pdf_sign.embed(prepared, cms)


def state(deal):
    """Everything sign() may change: row, copies, signatures, files on disk."""
    with SessionLocal() as db:
        c = db.get(Contract, deal.id)
        copies = sorted(db.scalars(select(ContractCopy.storage_key).where(ContractCopy.contract_id == deal.id)))
        sigs = list(db.scalars(select(ContractSignature.party).where(ContractSignature.contract_id == deal.id)))
        return (c.status, c.sha256, c.size, c.sent_at, copies, sigs, files())


def files():
    root = os.environ["UPLOAD_DIR"]
    return sorted(os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs)


def owner_signed(deal):
    sign_as(deal, deal.owner)
    return pdf_of(deal)


# ---------- storage ----------

def test_a_revision_is_stored_as_three_copies_and_reads_back(deal):
    assert pdf_of(deal) == pdf_sign.normalise(contract())
    with SessionLocal() as db:
        algs = sorted(db.scalars(select(ContractCopy.algorithm).where(ContractCopy.contract_id == deal.id)))
    assert algs == ["aes", "des", "rc4"] and len(files()) == 3


def test_a_new_revision_replaces_the_old_files(deal):
    before = files()
    sign_as(deal, deal.owner)
    after = files()
    assert len(after) == 3 and not set(before) & set(after)


def test_a_wrong_hash_is_an_integrity_error(deal):
    with SessionLocal() as db:
        db.get(Contract, deal.id).sha256 = "0" * 64
        db.commit()
    with pytest.raises(HTTPException) as e:
        pdf_of(deal)
    assert (e.value.status_code, e.value.detail) == (500, "INTEGRITY_ERROR")


# ---------- signing ----------

def test_two_signatures_in_turn_are_valid(deal):
    row = sign_as(deal, deal.owner)
    assert (row.party, row.revision) == ("owner", 2)
    row = sign_as(deal, deal.applicant)
    assert (row.party, row.revision) == ("applicant", 3)
    pdf = pdf_of(deal)
    result = verify(pdf, deal)
    assert result["overall"] == "VALID"
    first, second = result["signatures"]
    assert (first["party"], first["signer"]["username"], first["covers_revision"]) == ("owner", "pemilik", 2)
    assert (second["party"], second["signer"]["username"], second["covers_revision"]) == ("applicant", "pelamar", 3)
    assert first["signer"]["fingerprint"] == sig_crypto.fingerprint(pair(0).spki)
    assert verify(pdf)["overall"] == "VALID"
    with SessionLocal() as db:
        c = db.get(Contract, deal.id)
        assert c.status == "completed" and c.sent_at and c.completed_at


def test_it_is_somebody_elses_turn(deal):
    for who in (deal.applicant, deal.other):
        with pytest.raises(HTTPException) as e:
            sign_as(deal, who)
        assert e.value.detail == "NOT_YOUR_TURN"
    sign_as(deal, deal.owner)
    with pytest.raises(HTTPException) as e:
        sign_as(deal, deal.owner)
    assert e.value.detail == "NOT_YOUR_TURN"


def test_a_wrong_password_changes_nothing(deal):
    before = state(deal)
    with pytest.raises(HTTPException) as e:
        sign_as(deal, deal.owner, "salah")
    assert (e.value.status_code, e.value.detail) == (403, "INVALID_PASSWORD")
    assert state(deal) == before


def test_an_expired_key_is_refused(deal):
    with SessionLocal() as db:
        key = db.scalar(select(UserSigningKey).where(UserSigningKey.user_id == deal.owner))
        key.expires_at = now() - timedelta(seconds=1)
        db.commit()
    before = state(deal)
    with pytest.raises(HTTPException) as e:
        sign_as(deal, deal.owner)
    assert (e.value.status_code, e.value.detail) == (409, "SIGNING_KEY_EXPIRED")
    assert state(deal) == before


def test_the_applicant_needs_a_valid_owner_signature(deal):
    pdf = owner_signed(deal)
    with SessionLocal() as db:
        contract_signing.put_contract_revision(db, db.get(Contract, deal.id), pdf + b"\n")
    with pytest.raises(HTTPException) as e:
        sign_as(deal, deal.applicant)
    assert e.value.detail == "OWNER_SIGNATURE_INVALID"


def test_a_storage_failure_leaves_no_half_revision(deal, monkeypatch):
    before = state(deal)
    real, calls = storage.write, []

    def write(chunks):
        calls.append(1)
        if len(calls) == 2:
            raise storage.StorageError("disk full")
        return real(chunks)

    monkeypatch.setattr(storage, "write", write)
    with pytest.raises(HTTPException) as e:
        sign_as(deal, deal.owner)
    assert e.value.detail == "STORAGE_ERROR"
    assert state(deal) == before


def test_a_database_failure_leaves_no_half_revision(deal):
    with SessionLocal() as db:  # an owner signature row already there: the insert will fail
        key = db.scalar(select(UserSigningKey.id).where(UserSigningKey.user_id == deal.owner))
        db.add(ContractSignature(contract_id=deal.id, party="owner", signing_key_id=key, revision=2, byte_range_end=1))
        db.commit()
    before = state(deal)
    with pytest.raises(Exception):
        sign_as(deal, deal.owner)
    assert state(deal) == before
    assert pdf_of(deal) == pdf_sign.normalise(contract())


def test_no_password_or_private_key_in_the_log(deal, caplog):
    with caplog.at_level(logging.DEBUG):
        sign_as(deal, deal.owner)
        sign_as(deal, deal.applicant)
        with pytest.raises(HTTPException):
            sign_as(deal, deal.owner, "kata-sandi-salah")
    text = caplog.text
    for secret in (PASSWORD, "kata-sandi-salah", pair(0).pkcs8.hex(), "%x" % pair(0).d, "%d" % pair(0).d):
        assert secret not in text


# ---------- verifying ----------

def test_an_unsigned_pdf_is_not_signed(deal):
    assert verify(pdf_of(deal)) == {"overall": "NOT_SIGNED", "signatures": []}


def test_a_byte_changed_inside_the_range_is_tampered(deal):
    sign_as(deal, deal.owner)
    sign_as(deal, deal.applicant)
    pdf = pdf_of(deal)
    at = pdf.index(b"10.000.000")
    tampered = pdf[:at] + b"9" + pdf[at + 1:]
    assert statuses(tampered, deal) == ["TAMPERED", "TAMPERED"]


def test_page_content_changed_in_the_applicants_revision(deal):
    def raise_salary(w):
        w.pages[0]["/Contents"].get_object().set_data(b"BT /F1 12 Tf 20 200 Td (Gaji: Rp 99.000.000) Tj ET")

    forged = sign_bytes(append_revision(owner_signed(deal), raise_salary), pair(1), "pelamar")
    assert statuses(forged, deal) == ["MODIFIED_AFTER_SIGNING", "VALID"]


def test_bytes_after_the_last_signature(deal):
    sign_as(deal, deal.owner)
    sign_as(deal, deal.applicant)
    result = verify(pdf_of(deal) + b"% appended\n", deal)
    assert result["overall"] == "MODIFIED_AFTER_SIGNING"
    assert [s["status"] for s in result["signatures"]] == ["MODIFIED_AFTER_SIGNING"] * 2


def test_a_known_key_of_another_user_is_the_wrong_signer(deal):
    two = sign_bytes(owner_signed(deal), pair(2), "pelamar")  # orang_lain's key, the applicant's name
    assert statuses(two, deal) == ["VALID", "WRONG_SIGNER"]
    assert statuses(two) == ["VALID", "VALID"]  # without expected, any known key is accepted
    assert verify(two)["signatures"][1]["signer"]["username"] == "orang_lain"


def test_an_attackers_certificate_and_key_are_unknown(deal):
    attacker = pair(3)  # never stored in user_signing_keys
    two = sign_bytes(owner_signed(deal), attacker, "pelamar")
    assert statuses(two, deal) == ["VALID", "UNKNOWN_SIGNER"]
    alone = sign_bytes(pdf_sign.normalise(contract()), attacker, "pemilik")
    assert verify(alone)["overall"] == "UNKNOWN_SIGNER"


def test_a_signature_with_someone_elses_certificate_but_another_key_is_bad(deal):
    one = owner_signed(deal)
    prepared = pdf_sign.prepare(one, "pelamar", "x", now())
    digest = hashlib.sha256(pdf_sign.signed_content(prepared.pdf, prepared.byte_range)).digest()
    with SessionLocal() as db:  # the applicant's real certificate, signed with the attacker's key
        cert = bytes(db.scalar(select(UserSigningKey.certificate_der).where(UserSigningKey.user_id == deal.applicant)))
    p = pair(3)
    cms = der.build_cms(digest, cert, lambda h: sig_crypto.sign_digest(p.d, p.n, p.e, h), now())
    assert statuses(pdf_sign.embed(prepared, cms), deal) == ["VALID", "BAD_SIGNATURE"]


def test_a_byte_range_that_does_not_cover_the_revision_is_malformed(deal):
    one = owner_signed(deal)
    _, a, b, d = pdf_sign.extract(one)[0].byte_range
    result = verify(patch_byte_range(one, 1, (0, a, b, d - 10)), deal)
    assert result["overall"] == "MALFORMED" and result["signatures"][0]["reasons"]


def test_bad_files_get_a_status_not_an_exception(deal):
    sign_as(deal, deal.owner)
    sign_as(deal, deal.applicant)
    pdf = pdf_of(deal)
    for junk in (b"", b"not a pdf", b"%PDF-1.7\n", pdf[: len(pdf) // 2]):
        assert verify(junk)["overall"] in {"MALFORMED", "NOT_SIGNED"}
    rng = random.Random(5)
    seen = set()
    for _ in range(60):
        broken = bytearray(pdf)
        for _ in range(rng.randint(1, 8)):
            broken[rng.randrange(len(broken))] = rng.randrange(256)
        seen.add(verify(bytes(broken))["overall"])
    assert seen <= {"VALID", "MALFORMED", "TAMPERED", "BAD_SIGNATURE", "MODIFIED_AFTER_SIGNING",
                    "UNKNOWN_SIGNER", "NOT_SIGNED"}
