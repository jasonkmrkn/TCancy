"""A3 S3 (Jason): PDF structure for signatures. No cryptography: a fake CMS stands in for S1/S2."""
import io
from datetime import datetime, timezone

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject

from app import config, pdf_sign

NOW = datetime(2026, 12, 1, 8, 30, tzinfo=timezone.utc)
OWNER, APPLICANT = ("root", "Pemilik lowongan - kontrak TCancy"), ("sari", "Pelamar - kontrak TCancy")


def contract(text: bytes = b"Gaji: Rp 10.000.000") -> bytes:
    w = PdfWriter()
    page = w.add_blank_page(300, 300)
    content = StreamObject()
    content.set_data(b"BT /F1 12 Tf 20 200 Td (" + text + b") Tj ET")
    page[NameObject("/Contents")] = w._add_object(content)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
    })
    buf = io.BytesIO()
    w.write(buf)
    return buf.getvalue()


def append_revision(pdf: bytes, change) -> bytes:
    """An incremental update written by pypdf itself, as an attacker's tool would."""
    w = PdfWriter(io.BytesIO(pdf), incremental=True)
    change(w)
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


# ---------- normalise ----------

def test_normalise_writes_one_revision_with_a_classic_xref():
    out = pdf_sign.normalise(contract())
    assert out.count(b"%%EOF") == 1 and b"\nxref\n" in out and b"/XRef" not in out
    assert len(PdfReader(io.BytesIO(out)).pages) == 1


def test_normalise_flattens_an_earlier_incremental_history():
    edited = append_revision(contract(), lambda w: w.add_metadata({"/Title": "v2"}))
    assert edited.count(b"%%EOF") == 2
    assert pdf_sign.normalise(edited).count(b"%%EOF") == 1


@pytest.mark.parametrize("data, code", [
    (b"\x89PNG\r\n\x1a\n not a pdf", "NOT_A_PDF"),
    (b"", "NOT_A_PDF"),
    (b"%PDF-1.7\n garbage without objects", "PDF_UNSUPPORTED"),
])
def test_normalise_rejects_what_it_cannot_rewrite(data, code):
    with pytest.raises(pdf_sign.PdfSignError) as e:
        pdf_sign.normalise(data)
    assert e.value.code == code


def test_normalise_rejects_an_encrypted_pdf():
    w = PdfWriter(clone_from=PdfReader(io.BytesIO(contract())))
    w.encrypt("secret", algorithm="AES-256")
    buf = io.BytesIO()
    w.write(buf)
    with pytest.raises(pdf_sign.PdfSignError) as e:
        pdf_sign.normalise(buf.getvalue())
    assert e.value.code == "PDF_UNSUPPORTED"


def fake_cms(fill: int = 1, size: int = 300) -> bytes:
    """Looks like DER (SEQUENCE with a two-byte length) so the zero padding can be cut off."""
    return b"\x30\x82" + (size - 4).to_bytes(2, "big") + bytes([fill]) * (size - 4)


def sign(pdf: bytes, who=OWNER, cms: bytes | None = None) -> bytes:
    prepared = pdf_sign.prepare(pdf, *who, NOW)
    return pdf_sign.embed(prepared, cms or fake_cms())


def two_signed() -> tuple[bytes, bytes, bytes]:
    base = pdf_sign.normalise(contract())
    one = sign(base)
    return base, one, sign(one, APPLICANT, fake_cms(2))


# ---------- prepare and embed ----------

def test_prepare_appends_a_revision_and_leaves_the_old_bytes_alone():
    base = pdf_sign.normalise(contract())
    prepared = pdf_sign.prepare(base, *OWNER, NOW)
    pdf, (a, b, c, d) = prepared
    assert pdf.startswith(base) and len(pdf) > len(base)
    assert a == 0 and c + d == len(pdf)  # covers everything up to the end of the file
    assert pdf[b:c] == b"<" + b"0" * (2 * config.SIG_PLACEHOLDER_BYTES) + b">"  # only the gap is left out
    assert b"/ByteRange [ 0 %d %d %d" % (b, c, d) in pdf
    assert pdf.endswith(b"%%EOF\n") and pdf[len(base):].count(b"\nxref\n") == 1


def test_the_new_revision_is_a_valid_pdf_with_one_signature_field():
    prepared = pdf_sign.prepare(pdf_sign.normalise(contract()), *OWNER, NOW)
    reader = PdfReader(io.BytesIO(prepared.pdf))
    (field,) = pdf_sign._sig_fields(reader)
    sig = field["/V"].get_object()
    assert field["/T"] == "Signature1" and field["/Rect"] == [0, 0, 0, 0]
    assert (sig["/Filter"], sig["/SubFilter"]) == ("/Adobe.PPKLite", "/adbe.pkcs7.detached")
    assert (sig["/Name"], sig["/M"]) == ("root", "D:20261201083000+00'00'")
    assert reader.trailer["/Root"]["/AcroForm"]["/SigFlags"] == 3


def test_embed_keeps_the_length_and_puts_the_cms_in_the_gap():
    prepared = pdf_sign.prepare(pdf_sign.normalise(contract()), *OWNER, NOW)
    signed = pdf_sign.embed(prepared, fake_cms())
    assert len(signed) == len(prepared.pdf)
    _, a, b, _ = prepared.byte_range
    assert signed[:a] == prepared.pdf[:a] and signed[b:] == prepared.pdf[b:]
    hex_cms = fake_cms().hex().encode()
    assert signed[a + 1:a + 1 + len(hex_cms)] == hex_cms
    assert set(signed[a + 1 + len(hex_cms):b - 1]) == {ord("0")}  # the rest is zero padding


def test_signed_content_is_the_file_without_the_gap():
    prepared = pdf_sign.prepare(pdf_sign.normalise(contract()), *OWNER, NOW)
    _, a, b, _ = prepared.byte_range
    assert pdf_sign.signed_content(prepared.pdf, prepared.byte_range) == prepared.pdf[:a] + prepared.pdf[b:]


def test_a_cms_that_does_not_fit_is_refused():
    prepared = pdf_sign.prepare(pdf_sign.normalise(contract()), *OWNER, NOW)
    with pytest.raises(pdf_sign.PdfSignError) as e:
        pdf_sign.embed(prepared, fake_cms(size=config.SIG_PLACEHOLDER_BYTES + 1))
    assert e.value.code == "SIGNATURE_TOO_LARGE"


def test_the_second_revision_never_changes_the_first():
    base, one, two = two_signed()
    assert two.startswith(one) and one.startswith(base)
    reader = PdfReader(io.BytesIO(two))
    assert len(reader.pages) == 1
    assert [f["/T"] for f in pdf_sign._sig_fields(reader)] == ["Signature1", "Signature2"]


def test_a_third_signature_is_refused():
    _, _, two = two_signed()
    with pytest.raises(pdf_sign.PdfSignError) as e:
        pdf_sign.prepare(two, *OWNER, NOW)
    assert e.value.code == "TOO_MANY_SIGNATURES"


def test_new_objects_never_reuse_a_number_from_an_earlier_update():
    # pypdf's own update stores its XRef stream under the next free number.
    _, one, _ = two_signed()
    edited = append_revision(one, lambda w: w.add_metadata({"/Title": "v2"}))
    two = sign(edited, APPLICANT, fake_cms(2))
    sigs = [f["/V"].get_object() for f in pdf_sign._sig_fields(PdfReader(io.BytesIO(two)))]
    assert [s["/Name"] for s in sigs] == ["root", "sari"]


def test_normalise_rejects_a_pdf_that_is_already_signed():
    _, one, _ = two_signed()
    with pytest.raises(pdf_sign.PdfSignError) as e:
        pdf_sign.normalise(one)
    assert e.value.code == "PDF_UNSUPPORTED"


def statuses(pdf: bytes) -> list[str | None]:
    return [c.status for c in pdf_sign.check(pdf)]


# ---------- extract ----------

def test_extract_reads_both_signatures_back_in_order():
    _, one, two = two_signed()
    first, second = pdf_sign.extract(two)
    assert (first.index, first.name, first.reason) == (1, "root", OWNER[1])
    assert (second.index, second.name, second.reason) == (2, "sari", APPLICANT[1])
    assert first.cms == fake_cms() and second.cms == fake_cms(2)  # zero padding cut off
    assert first.end == len(one) and second.end == len(two)
    assert first.signing_time == "D:20261201083000+00'00'"


def test_an_unsigned_pdf_has_no_signatures():
    unsigned = pdf_sign.normalise(contract())
    assert pdf_sign.extract(unsigned) == [] and pdf_sign.check(unsigned) == []


def test_two_valid_signatures_have_a_sound_structure():
    _, _, two = two_signed()
    assert statuses(two) == [None, None]


# ---------- check: rule 1, MALFORMED ----------

def patch_byte_range(pdf: bytes, index: int, new_range) -> bytes:
    """Rewrite one /ByteRange in place, keeping every other byte where it was."""
    sig = pdf_sign.extract(pdf)[index - 1]
    old = b"/ByteRange [ %d %d %d %d" % sig.byte_range
    at = pdf.index(old)
    end = pdf.index(b"]", at)
    patched = (b"/ByteRange [ %d %d %d %d" % tuple(new_range)).ljust(end - at)
    assert len(patched) == end - at
    return pdf[:at] + patched + pdf[end:]


def test_byte_range_that_stops_short_of_the_revision_is_malformed():
    _, one, _ = two_signed()
    _, a, b, d = pdf_sign.extract(one)[0].byte_range
    assert statuses(patch_byte_range(one, 1, (0, a, b, d - 10))) == ["MALFORMED"]


def test_byte_range_that_does_not_start_at_zero_is_malformed():
    _, one, _ = two_signed()
    _, a, b, d = pdf_sign.extract(one)[0].byte_range
    assert statuses(patch_byte_range(one, 1, (10, a - 10, b, d))) == ["MALFORMED"]


def test_byte_range_whose_gap_is_not_the_contents_is_malformed():
    _, one, _ = two_signed()
    _, a, b, d = pdf_sign.extract(one)[0].byte_range
    # A wider gap hides 20 bytes before /Contents from the signature.
    assert statuses(patch_byte_range(one, 1, (0, a - 20, b, d))) == ["MALFORMED"]


# ---------- check: rule 3, bytes after the last signature ----------

def test_a_byte_after_the_last_signature_flags_every_signature():
    _, _, two = two_signed()
    assert statuses(two + b"\n") == ["MODIFIED_AFTER_SIGNING", "MODIFIED_AFTER_SIGNING"]


def test_a_page_added_after_the_last_signature_flags_every_signature():
    _, _, two = two_signed()
    added = append_revision(two, lambda w: w.add_blank_page(300, 300))
    assert statuses(added) == ["MODIFIED_AFTER_SIGNING", "MODIFIED_AFTER_SIGNING"]


def test_a_byte_changed_inside_the_range_is_left_to_the_hash_check():
    _, _, two = two_signed()
    at = two.index(b"Gaji")
    tampered = two[:at] + b"X" + two[at + 1:]
    assert statuses(tampered) == [None, None]  # the structure is intact: S5 reports TAMPERED
    sig = pdf_sign.extract(tampered)[0]
    assert pdf_sign.signed_content(tampered, sig.byte_range) != pdf_sign.signed_content(two, sig.byte_range)


# ---------- check: rule 4, what a later revision may change ----------

def test_salary_changed_in_the_applicants_revision():
    _, one, _ = two_signed()

    def raise_salary(w):
        w.pages[0]["/Contents"].get_object().set_data(b"BT /F1 12 Tf 20 200 Td (Gaji: Rp 99.000.000) Tj ET")

    forged = sign(append_revision(one, raise_salary), APPLICANT, fake_cms(2))
    first, second = pdf_sign.check(forged)
    assert first.status == "MODIFIED_AFTER_SIGNING" and second.status is None
    assert any("changed" in r for r in first.reasons)


def test_an_annotation_slipped_in_before_the_second_signature():
    _, one, _ = two_signed()

    def add_note(w):
        note = DictionaryObject({
            NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/FreeText"),
            NameObject("/Rect"): ArrayObject([NumberObject(10), NumberObject(10), NumberObject(200), NumberObject(40)]),
        })
        w.pages[0][NameObject("/Annots")].append(w._add_object(note))

    forged = sign(append_revision(one, add_note), APPLICANT, fake_cms(2))
    assert statuses(forged) == ["MODIFIED_AFTER_SIGNING", None]


def test_metadata_changed_before_the_second_signature():
    _, one, _ = two_signed()
    forged = sign(append_revision(one, lambda w: w.add_metadata({"/Title": "Kontrak palsu"})), APPLICANT, fake_cms(2))
    assert statuses(forged) == ["MODIFIED_AFTER_SIGNING", None]


def test_a_page_added_before_the_second_signature():
    _, one, _ = two_signed()
    forged = sign(append_revision(one, lambda w: w.add_blank_page(300, 300)), APPLICANT, fake_cms(2))
    assert statuses(forged) == ["MODIFIED_AFTER_SIGNING", None]
