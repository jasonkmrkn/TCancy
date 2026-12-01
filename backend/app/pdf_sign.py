"""PDF structure for signatures, without any cryptography (owner: Jason).

pypdf reads and writes the PDF objects; everything about signatures is done here:
  - normalise: rewrite an uploaded PDF once with pypdf (one revision, classic xref table)
  - prepare: append a signature revision as an incremental update with a classic xref section
    (/Sig dictionary with /Adobe.PPKLite and /adbe.pkcs7.detached, an invisible widget, the
    AcroForm), a placeholder /Contents of config.SIG_PLACEHOLDER_BYTES and a /ByteRange
  - embed: patch the CMS into the placeholder; the length never changes, so offsets stay valid
  - extract: every signature with its ByteRange and CMS, sorted by where its revision ends
  - check: structure per signature (plan section 5, rules 1, 3 and 4)
The CMS, hashes and keys belong to app.der, app.sig_crypto and app.contract_signing (S5).
"""
import io
import re
from datetime import datetime, timezone
from typing import NamedTuple

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import (
    ArrayObject,
    ByteStringObject,
    DictionaryObject,
    IndirectObject,
    NameObject,
    NumberObject,
    PdfObject,
    StreamObject,
    TextStringObject,
)

from app import config

MAX_SIGNATURES = 2
_PLACEHOLDER_NUMBER = 9_999_999_999  # ten digits: room for any offset below 10 GB
_BYTE_RANGE_PLACEHOLDER = b"/ByteRange [ 0 %d %d %d ]" % ((_PLACEHOLDER_NUMBER,) * 3)
_EOF = re.compile(rb"%%EOF(\r\n|\r|\n)?")
_HEX_GAP = re.compile(rb"<[0-9A-Fa-f]*>")

# Keys a later revision may change on an object that already existed (rule 4).
_CATALOG_KEYS = {"/AcroForm"}
_PAGE_KEYS = {"/Annots"}
_ACROFORM_KEYS = {"/Fields", "/SigFlags"}


class PdfSignError(ValueError):
    """code: NOT_A_PDF, PDF_UNSUPPORTED, TOO_MANY_SIGNATURES or SIGNATURE_TOO_LARGE."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(detail or code)
        self.code = code


class Prepared(NamedTuple):
    pdf: bytes  # the new revision, /Contents still zeros
    byte_range: tuple[int, int, int, int]


class Signature(NamedTuple):
    index: int  # 1, 2: order of the revisions
    byte_range: tuple[int, ...]
    cms: bytes  # the DER inside /Contents, zero padding removed
    name: str | None
    reason: str | None
    signing_time: str | None  # /M as written, e.g. D:20261201083000+00'00'

    @property
    def end(self) -> int:
        br = self.byte_range
        return br[2] + br[3] if len(br) == 4 else -1


class Check(NamedTuple):
    index: int
    status: str | None  # None, "MALFORMED" or "MODIFIED_AFTER_SIGNING"
    reasons: list[str]


# --- reading -------------------------------------------------------------------------------


def _reader(data: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            raise PdfSignError("PDF_UNSUPPORTED", "encrypted PDF")
        if len(reader.pages) == 0:
            raise PdfSignError("PDF_UNSUPPORTED", "no pages")
        return reader
    except PdfSignError:
        raise
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as e:
        raise PdfSignError("PDF_UNSUPPORTED", "pypdf cannot read it: %s" % type(e).__name__) from e


def _sig_fields(reader: PdfReader) -> list[DictionaryObject]:
    """Signature fields in AcroForm order (each one is also its widget)."""
    acro = reader.trailer["/Root"].get("/AcroForm")
    if acro is None:
        return []
    out = []
    for ref in acro.get_object().get("/Fields", []):
        field = ref.get_object()
        if field.get("/FT") == "/Sig":
            out.append(field)
    return out


def signed_content(pdf: bytes, byte_range) -> bytes:
    """The bytes a signature covers: both ranges of its /ByteRange joined."""
    a, b, c, d = byte_range
    return pdf[a:a + b] + pdf[c:c + d]


# --- writing -------------------------------------------------------------------------------


def normalise(data: bytes) -> bytes:
    """Rewrite an uploaded PDF once: a single revision with a classic xref table."""
    if not data.startswith(b"%PDF-"):
        raise PdfSignError("NOT_A_PDF")
    reader = _reader(data)
    if _sig_fields(reader):
        raise PdfSignError("PDF_UNSUPPORTED", "already has signature fields")
    try:
        writer = PdfWriter(clone_from=reader)
        out = io.BytesIO()
        writer.write(out)
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
        raise PdfSignError("PDF_UNSUPPORTED", "pypdf cannot rewrite it") from e
    return out.getvalue()


def _pdf_date(when: datetime) -> str:
    return when.astimezone(timezone.utc).strftime("D:%Y%m%d%H%M%S+00'00'")


def _serialise(obj: PdfObject) -> bytes:
    buf = io.BytesIO()
    obj.write_to_stream(buf)
    return buf.getvalue()


def _append_update(base: bytes, writer: PdfWriter, prev_startxref: int, size_before: int) -> bytes:
    """The new and changed objects, a classic xref section and a trailer with /Prev."""
    out = io.BytesIO()
    out.write(base)
    if not base.endswith((b"\n", b"\r")):
        out.write(b"\n")
    positions = {}
    for ref in writer.list_objects_in_increment():
        positions[ref.idnum] = out.tell()
        out.write(b"%d 0 obj\n" % ref.idnum)
        out.write(_serialise(ref.get_object()))
        out.write(b"\nendobj\n")
    xref_at = out.tell()
    out.write(b"xref\n")
    ids = sorted(positions)
    start = 0
    while start < len(ids):  # one subsection per run of consecutive object numbers
        end = start
        while end + 1 < len(ids) and ids[end + 1] == ids[end] + 1:
            end += 1
        out.write(b"%d %d\n" % (ids[start], end - start + 1))
        for idnum in ids[start:end + 1]:
            out.write(b"%010d 00000 n \n" % positions[idnum])
        start = end + 1
    trailer = DictionaryObject({
        NameObject("/Size"): NumberObject(max(size_before, ids[-1] + 1)),
        NameObject("/Root"): writer.root_object.indirect_reference,
        NameObject("/Prev"): NumberObject(prev_startxref),
    })
    old_trailer = writer._reader.trailer
    for key in ("/Info", "/ID"):
        if key in old_trailer:
            trailer[NameObject(key)] = old_trailer.raw_get(key)
    out.write(b"trailer\n" + _serialise(trailer) + b"\nstartxref\n%d\n%%%%EOF\n" % xref_at)
    return out.getvalue()


def prepare(data: bytes, name: str, reason: str, signing_time: datetime) -> Prepared:
    """Append a signature revision whose /Contents is still a placeholder."""
    reader = _reader(data)
    count = len(_sig_fields(reader))
    if count >= MAX_SIGNATURES:
        raise PdfSignError("TOO_MANY_SIGNATURES")
    writer = PdfWriter(io.BytesIO(data), incremental=True)
    size_before = int(reader.trailer["/Size"])
    # New objects get numbers from /Size up. pypdf numbers them after the objects it loaded,
    # which can reuse a number an earlier update took for its XRef stream.
    writer._objects.extend([None] * (size_before - 1 - len(writer._objects)))

    sig = DictionaryObject({
        NameObject("/Type"): NameObject("/Sig"),
        NameObject("/Filter"): NameObject("/Adobe.PPKLite"),
        NameObject("/SubFilter"): NameObject("/adbe.pkcs7.detached"),
        NameObject("/ByteRange"): ArrayObject([NumberObject(0)] + [NumberObject(_PLACEHOLDER_NUMBER)] * 3),
        NameObject("/Contents"): ByteStringObject(b"\0" * config.SIG_PLACEHOLDER_BYTES),
        NameObject("/M"): TextStringObject(_pdf_date(signing_time)),
        NameObject("/Name"): TextStringObject(name),
        NameObject("/Reason"): TextStringObject(reason),
    })
    sig_ref = writer._add_object(sig)
    page = writer.pages[0]
    widget = DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"),
        NameObject("/Subtype"): NameObject("/Widget"),
        NameObject("/FT"): NameObject("/Sig"),
        NameObject("/T"): TextStringObject("Signature%d" % (count + 1)),
        NameObject("/V"): sig_ref,
        NameObject("/Rect"): ArrayObject([NumberObject(0)] * 4),  # invisible signature
        NameObject("/F"): NumberObject(132),  # Print + Locked
        NameObject("/P"): page.indirect_reference,
    })
    widget_ref = writer._add_object(widget)

    annots = page.get("/Annots")
    if isinstance(annots, IndirectObject):
        annots.get_object().append(widget_ref)
    else:
        page[NameObject("/Annots")] = ArrayObject(list(annots or []) + [widget_ref])
    root = writer.root_object
    acro = root.get("/AcroForm")
    if acro is None:
        root[NameObject("/AcroForm")] = DictionaryObject({
            NameObject("/Fields"): ArrayObject([widget_ref]),
            NameObject("/SigFlags"): NumberObject(3),  # SignaturesExist + AppendOnly
        })
    else:
        acro = acro.get_object()
        fields = acro.get("/Fields")
        if isinstance(fields, IndirectObject):
            fields.get_object().append(widget_ref)
        else:
            acro[NameObject("/Fields")] = ArrayObject(list(fields or []) + [widget_ref])
        acro[NameObject("/SigFlags")] = NumberObject(3)

    pdf = bytearray(_append_update(data, writer, reader._startxref, size_before))
    update_at = len(data)
    a = pdf.index(b"/Contents <", update_at) + len(b"/Contents ")
    b = pdf.index(b">", a) + 1
    if b - a != 2 + 2 * config.SIG_PLACEHOLDER_BYTES:
        raise AssertionError("placeholder not found")
    byte_range = (0, a, b, len(pdf) - b)
    at = pdf.index(_BYTE_RANGE_PLACEHOLDER, update_at)
    patched = b"/ByteRange [ %d %d %d %d" % byte_range
    patched = patched.ljust(len(_BYTE_RANGE_PLACEHOLDER) - 2) + b" ]"
    pdf[at:at + len(_BYTE_RANGE_PLACEHOLDER)] = patched
    return Prepared(bytes(pdf), byte_range)


def embed(prepared: Prepared, cms: bytes) -> bytes:
    """Put the CMS (DER) into the placeholder, padded with zeros."""
    hex_cms = cms.hex().encode()
    _, a, b, _ = prepared.byte_range
    room = b - a - 2
    if len(hex_cms) > room:
        raise PdfSignError("SIGNATURE_TOO_LARGE")
    return prepared.pdf[:a + 1] + hex_cms.ljust(room, b"0") + prepared.pdf[b - 1:]


# --- extracting and checking ---------------------------------------------------------------


def _der_length(data: bytes) -> int:
    """Length of the outer TLV, so the zero padding after the DER can be cut off."""
    if len(data) < 2:
        return 0
    first = data[1]
    if first < 0x80:
        return 2 + first
    n = first & 0x7F
    if n == 0 or n > 4 or len(data) < 2 + n:
        return 0
    return 2 + n + int.from_bytes(data[2:2 + n], "big")


def _text(value) -> str | None:
    return None if value is None else str(value)


def extract(data: bytes) -> list[Signature]:
    """Every signature in the AcroForm, sorted by the end of its ByteRange."""
    reader = _reader(data)
    found = []
    for field in _sig_fields(reader):
        sig = field.get("/V")
        sig = sig.get_object() if sig is not None else None
        if not isinstance(sig, DictionaryObject):
            continue
        try:
            byte_range = tuple(int(x) for x in sig.get("/ByteRange", []))
        except (TypeError, ValueError):
            byte_range = ()
        contents = sig.get("/Contents")
        if isinstance(contents, TextStringObject):
            raw = contents.get_original_bytes()
        elif isinstance(contents, ByteStringObject):
            raw = bytes(contents)
        else:
            raw = b""
        found.append((byte_range, raw[:_der_length(raw)], sig))
    found.sort(key=lambda f: f[0][2] + f[0][3] if len(f[0]) == 4 else -1)
    return [
        Signature(i, br, cms, _text(sig.get("/Name")), _text(sig.get("/Reason")), _text(sig.get("/M")))
        for i, (br, cms, sig) in enumerate(found, start=1)
    ]


def _revision_ends(data: bytes) -> set[int]:
    return {m.end() for m in _EOF.finditer(data)}


def _rule1(data: bytes, sig: Signature, ends: set[int]) -> list[str]:
    """ByteRange starts at 0, its gap is exactly this signature's hex /Contents, it ends on a %%EOF."""
    br = sig.byte_range
    if len(br) != 4 or any(x < 0 for x in br):
        return ["ByteRange is not four non-negative numbers"]
    a, b, c, d = br
    reasons = []
    if a != 0:
        reasons.append("ByteRange does not start at 0")
    if c + d > len(data):
        reasons.append("ByteRange runs past the end of the file")
    gap = data[b:c]
    if c <= b or not _HEX_GAP.fullmatch(gap) or len(gap) % 2:
        reasons.append("the gap is not a hex string")
    else:
        inside = bytes.fromhex(gap[1:-1].decode())
        if not sig.cms or inside != sig.cms.ljust(len(inside), b"\0"):
            reasons.append("the gap is not this signature's /Contents")
        elif not data[:b].rstrip().endswith(b"/Contents"):
            reasons.append("the gap is not the /Contents value")
    if c + d not in ends:
        reasons.append("ByteRange does not end at the end of a revision")
    return reasons


def check(data: bytes) -> list[Check]:
    """Structure of every signature: rule 1 (MALFORMED), rules 3 and 4 (MODIFIED_AFTER_SIGNING).

    status None means the structure is fine; the CMS still has to be checked (rule 2, S5).
    """
    sigs = extract(data)
    ends = _revision_ends(data)
    trailing = bool(sigs) and sigs[-1].end != len(data)
    results, seen = [], set()
    for sig in sigs:
        reasons = _rule1(data, sig, ends)
        if sig.end in seen:
            reasons.append("two signatures end at the same revision")
        seen.add(sig.end)
        if reasons:
            results.append(Check(sig.index, "MALFORMED", reasons))
        elif trailing:  # rule 3
            results.append(Check(sig.index, "MODIFIED_AFTER_SIGNING", ["bytes follow the last signature"]))
        else:
            results.append(Check(sig.index, None, []))
    return results
