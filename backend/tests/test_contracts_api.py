"""A3 S6 (Axel): the contract API, end to end, and the attack PDFs through /signatures/verify."""
import logging
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app import config, pdf_sign, ratelimit
from app.db import SessionLocal
from app.models import Application, Contract, Job, UserSigningKey
from test_contract_signing import PASSWORD, add_key, now, pair, sign_bytes
from test_job import login, make_user
from test_pdf_sign import append_revision, contract, patch_byte_range

API = "/api/v1"


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    monkeypatch.setattr(config, "SIGN_PBKDF2_ITERATIONS", 1000)


def job_with_application(owner, applicant, status="accepted"):
    with SessionLocal() as db:
        job = Job(owner_id=owner, title="Backend Intern", company="Acme", type="internship",
                  work_mode="remote", description="x")
        db.add(job)
        db.flush()
        application = Application(job_id=job.id, applicant_id=applicant, status=status)
        db.add(application)
        db.commit()
        return application.id


@pytest.fixture
def world(client):
    """Owner pemilik (alumni), applicant pelamar, an outsider, each with a signing key."""
    ids = {}
    for i, (name, role) in enumerate((("pemilik", "alumni"), ("pelamar", "applicant"), ("orang_lain", "alumni"))):
        ids[name] = uuid.UUID(make_user(client, name, role))
        with SessionLocal() as db:
            add_key(db, ids[name], name, pair(i))
            db.commit()
    ids["application"] = job_with_application(ids["pemilik"], ids["pelamar"])
    return ids


def upload(client, application_id, content=None):
    return client.post("%s/applications/%s/contract" % (API, application_id),
                       files={"file": ("kontrak.pdf", content or contract())})


def as_(client, name):
    client.cookies.clear()
    login(client, name)


def sign(client, cid, password=PASSWORD):
    return client.post("%s/contracts/%s/sign" % (API, cid), json={"password": password})


def drafted(client, world):
    as_(client, "pemilik")
    r = upload(client, world["application"])
    assert r.status_code == 201, r.text
    return r.json()["id"]


def verify(client, pdf):
    r = client.post(API + "/signatures/verify", files={"file": ("x.pdf", pdf)})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- the whole flow ----------

def test_both_parties_sign_and_download_the_final_pdf(client, world):
    cid = drafted(client, world)
    r = sign(client, cid)
    assert r.status_code == 200 and r.json()["status"] == "awaiting_applicant"
    as_(client, "pelamar")
    assert client.get(API + "/me/contracts").json()[0]["role"] == "applicant"
    r = sign(client, cid)
    body = r.json()
    assert r.status_code == 200 and body["status"] == "completed"
    assert [(s["party"], s["signer"]) for s in body["signatures"]] == [("owner", "pemilik"), ("applicant", "pelamar")]
    pdf = client.get("%s/contracts/%s/file" % (API, cid))
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-")
    assert verify(client, pdf.content)["overall"] == "VALID"
    v = client.get("%s/contracts/%s/verification" % (API, cid)).json()
    assert v["overall"] == "VALID" and [s["status"] for s in v["signatures"]] == ["VALID", "VALID"]


def test_signing_out_of_turn_is_a_state_error(client, world):
    cid = drafted(client, world)
    as_(client, "pelamar")
    assert sign(client, cid).json()["detail"] == "CONTRACT_STATE"  # owner first
    as_(client, "pemilik")
    sign(client, cid)
    r = sign(client, cid)  # not twice
    assert (r.status_code, r.json()["detail"]) == (409, "CONTRACT_STATE")


def test_the_applicant_cannot_sign_over_a_broken_owner_signature(client, world):
    from app import contract_signing
    cid = drafted(client, world)
    sign(client, cid)
    with SessionLocal() as db:
        c = db.get(Contract, uuid.UUID(cid))
        broken = b"".join(contract_signing.open_contract(db, c)) + b"\n"
        contract_signing.put_contract_revision(db, c, broken)
    as_(client, "pelamar")
    r = sign(client, cid)
    assert (r.status_code, r.json()["detail"]) == (409, "OWNER_SIGNATURE_INVALID")


def test_sign_errors(client, world, monkeypatch):
    cid = drafted(client, world)
    r = sign(client, cid, "salah-salah")
    assert (r.status_code, r.json()["detail"]) == (403, "INVALID_PASSWORD")
    with SessionLocal() as db:
        db.execute(update(UserSigningKey).where(UserSigningKey.user_id == world["pemilik"])
                   .values(expires_at=now() - timedelta(seconds=1)))
        db.commit()
    assert sign(client, cid).json()["detail"] == "SIGNING_KEY_EXPIRED"
    with SessionLocal() as db:
        db.execute(update(UserSigningKey).where(UserSigningKey.user_id == world["pemilik"])
                   .values(revoked_at=now()))
        db.commit()
    r = sign(client, cid)
    assert (r.status_code, r.json()["detail"]) == (409, "NO_SIGNING_KEY")
    with SessionLocal() as db:
        assert db.get(Contract, uuid.UUID(cid)).status == "draft"


def test_too_many_sign_attempts_are_429(client, world, monkeypatch):
    ratelimit.use_backend(ratelimit.MemoryBackend())
    monkeypatch.setattr(config, "SIGN_LIMIT", 2)
    cid = drafted(client, world)
    for _ in range(2):
        assert sign(client, cid, "salah-salah").status_code == 403
    assert sign(client, cid).status_code == 429


# ---------- upload ----------

def test_only_an_accepted_application_gets_a_contract(client, world):
    other = job_with_application(world["pemilik"], world["orang_lain"], status="shortlisted")
    as_(client, "pemilik")
    r = upload(client, other)
    assert (r.status_code, r.json()["detail"]) == (409, "APPLICATION_NOT_ACCEPTED")


def test_one_active_contract_per_application(client, world):
    cid = drafted(client, world)
    r = upload(client, world["application"], contract(b"Gaji: Rp 12.000.000"))  # a draft is replaced
    assert r.status_code == 201 and r.json()["id"] == cid
    sign(client, cid)
    r = upload(client, world["application"])
    assert (r.status_code, r.json()["detail"]) == (409, "CONTRACT_EXISTS")
    client.post("%s/contracts/%s/cancel" % (API, cid))
    assert upload(client, world["application"]).status_code == 201  # a closed one does not count


def test_a_race_on_the_unique_index_is_contract_exists(client, world, monkeypatch):
    drafted(client, world)
    with SessionLocal() as db:  # the first draft moves on behind the router's back
        db.execute(update(Contract).values(status="completed"))
        db.commit()
    from app.routers import contracts
    real = contracts.select

    def no_existing(*args):  # the router does not see it, the index does
        q = real(*args)
        return q.where(Contract.id.is_(None)) if args == (Contract,) else q

    monkeypatch.setattr(contracts, "select", no_existing)
    r = upload(client, world["application"])
    assert (r.status_code, r.json()["detail"]) == (409, "CONTRACT_EXISTS")


def test_upload_file_checks(client, world):
    as_(client, "pemilik")
    assert upload(client, world["application"], b"\x89PNG\r\n\x1a\n" + b"0" * 64).status_code == 415
    r = upload(client, world["application"], b"%PDF-1.7\nnot really")
    assert (r.status_code, r.json()["detail"]) == (422, "PDF_UNSUPPORTED")


def test_strangers_get_404(client, world):
    cid = drafted(client, world)
    as_(client, "orang_lain")
    for path in ("", "/file", "/verification"):
        r = client.get("%s/contracts/%s%s" % (API, cid, path))
        assert (r.status_code, r.json()["detail"]) == (404, "CONTRACT_NOT_FOUND")
    for action in ("sign", "reject", "cancel"):
        r = client.post("%s/contracts/%s/%s" % (API, cid, action), json={"password": PASSWORD})
        assert r.status_code == 404
    assert client.get(API + "/me/contracts").json() == []
    r = upload(client, world["application"])  # someone else's vacancy
    assert (r.status_code, r.json()["detail"]) == (404, "APPLICATION_NOT_FOUND")


# ---------- reject and cancel ----------

def test_reject_locks_the_contract(client, world):
    cid = drafted(client, world)
    as_(client, "pelamar")
    assert client.post("%s/contracts/%s/reject" % (API, cid)).json()["detail"] == "CONTRACT_STATE"  # draft
    as_(client, "pemilik")
    sign(client, cid)
    as_(client, "pelamar")
    body = client.post("%s/contracts/%s/reject" % (API, cid)).json()
    assert (body["status"], body["close_reason"]) == ("rejected", "rejected_by_applicant") and body["closed_at"]
    assert sign(client, cid).json()["detail"] == "CONTRACT_STATE"
    as_(client, "pemilik")
    assert client.post("%s/contracts/%s/cancel" % (API, cid)).json()["detail"] == "CONTRACT_STATE"


def test_cancel_locks_the_contract(client, world):
    cid = drafted(client, world)
    as_(client, "pelamar")
    assert client.post("%s/contracts/%s/cancel" % (API, cid)).json()["detail"] == "CONTRACT_STATE"
    as_(client, "pemilik")
    body = client.post("%s/contracts/%s/cancel" % (API, cid)).json()
    assert (body["status"], body["close_reason"]) == ("cancelled", "cancelled_by_owner")
    assert sign(client, cid).json()["detail"] == "CONTRACT_STATE"


# ---------- attack PDFs through /signatures/verify ----------

@pytest.fixture
def attacks(client, world):
    """Built with the S3/S5 functions at test time: no binary files in the repo."""
    cid = drafted(client, world)
    sign(client, cid)
    one = client.get("%s/contracts/%s/file" % (API, cid)).content
    as_(client, "pelamar")
    sign(client, cid)
    two = client.get("%s/contracts/%s/file" % (API, cid)).content
    at = two.index(b"10.000.000")
    _, a, b, d = pdf_sign.extract(one)[0].byte_range

    def raise_salary(w):
        w.pages[0]["/Contents"].get_object().set_data(b"BT /F1 12 Tf 20 200 Td (Gaji: Rp 99.000.000) Tj ET")

    return {
        "byte_changed": (two[:at] + b"9" + two[at + 1:], ["TAMPERED", "TAMPERED"]),
        "content_changed": (sign_bytes(append_revision(one, raise_salary), pair(1), "pelamar"),
                            ["MODIFIED_AFTER_SIGNING", "VALID"]),
        "bytes_appended": (two + b"% more\n", ["MODIFIED_AFTER_SIGNING", "MODIFIED_AFTER_SIGNING"]),
        "attacker_key": (sign_bytes(one, pair(5), "pelamar"), ["VALID", "UNKNOWN_SIGNER"]),
        "short_byte_range": (patch_byte_range(one, 1, (0, a, b, d - 10)), ["MALFORMED"]),
        "unsigned": (pdf_sign.normalise(contract()), []),
    }


def test_every_attack_pdf_gets_its_status(client, attacks):
    for name, (pdf, expected) in attacks.items():
        result = verify(client, pdf)
        assert [s["status"] for s in result["signatures"]] == expected, name
    assert verify(client, attacks["unsigned"][0])["overall"] == "NOT_SIGNED"


def test_another_users_key_is_the_wrong_signer_on_the_contract(client, world):
    cid = drafted(client, world)
    sign(client, cid)
    one = client.get("%s/contracts/%s/file" % (API, cid)).content
    forged = sign_bytes(one, pair(2), "pelamar")  # orang_lain's registered key
    from app import contract_signing
    with SessionLocal() as db:
        c = db.get(Contract, uuid.UUID(cid))
        contract_signing.put_contract_revision(db, c, forged)
    v = client.get("%s/contracts/%s/verification" % (API, cid)).json()
    assert [s["status"] for s in v["signatures"]] == ["VALID", "WRONG_SIGNER"]
    assert [s["status"] for s in verify(client, forged)["signatures"]] == ["VALID", "VALID"]  # no expected


def test_verify_checks_type_and_needs_a_login(client, world):
    as_(client, "orang_lain")
    r = client.post(API + "/signatures/verify", files={"file": ("x.txt", b"hello world, not a pdf")})
    assert r.status_code == 415
    client.cookies.clear()
    assert client.post(API + "/signatures/verify", files={"file": ("x.pdf", contract())}).status_code == 401


# ---------- secrets ----------

def test_the_password_never_shows_up(client, world, caplog):
    with caplog.at_level(logging.DEBUG):
        cid = drafted(client, world)
        bodies = [sign(client, cid, "kata-sandi-salah").text, sign(client, cid).text]
        as_(client, "pelamar")
        bodies.append(sign(client, cid).text)
    for secret in (PASSWORD, "kata-sandi-salah"):
        assert secret not in caplog.text and not any(secret in b for b in bodies)
    with SessionLocal() as db:
        assert db.scalar(select(Contract.status)) == "completed"
