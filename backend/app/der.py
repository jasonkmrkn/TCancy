"""Minimal DER encoder/decoder, X.509 self-signed certificates, CMS SignedData (owner: Axel).

Only the structures the signatures need. The certificate is X.509 v3, self-signed, valid
config.SIGNING_KEY_TTL_DAYS days, KeyUsage digitalSignature + nonRepudiation (critical) and a
subjectKeyIdentifier, CN = username, O = TCancy, signed with sha256WithRSAEncryption. The CMS is a
detached SignedData (adbe.pkcs7.detached) carrying the certificate and the signed attributes
contentType, messageDigest and signingTime; its signature covers the signed attributes encoded
with the SET tag (0x31), not the [0] tag they carry inside the SignerInfo (RFC 5652, 5.4).

The decoder is strict: definite minimal lengths only, no trailing data, bounded depth and size.
parse_certificate and parse_cms accept exactly the shape built here; anything else raises
DerError. Signing happens through a callback (sig_crypto.sign_digest); checking signatures,
validity and who the signer is belongs to the caller (S5). No database, no logging.
"""
import functools
import hashlib
import re
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from app import config

SignCallback = Callable[[bytes], bytes]  # SHA-256 digest -> PKCS#1 v1.5 signature

MAX_DEPTH = 16
MAX_INPUT = 256 * 1024  # a CMS is about 2 KiB; room for the 65535-byte length tests
MAX_LENGTH_BYTES = 4

SEQUENCE, SET = 0x30, 0x31
BOOLEAN, INTEGER, BIT_STRING, OCTET_STRING, NULL, OID = 0x01, 0x02, 0x03, 0x04, 0x05, 0x06
UTF8_STRING, PRINTABLE_STRING, UTC_TIME = 0x0C, 0x13, 0x17

OID_RSA = "1.2.840.113549.1.1.1"
OID_SHA256_RSA = "1.2.840.113549.1.1.11"
OID_SHA256 = "2.16.840.1.101.3.4.2.1"
OID_DATA = "1.2.840.113549.1.7.1"
OID_SIGNED_DATA = "1.2.840.113549.1.7.2"
OID_CONTENT_TYPE = "1.2.840.113549.1.9.3"
OID_MESSAGE_DIGEST = "1.2.840.113549.1.9.4"
OID_SIGNING_TIME = "1.2.840.113549.1.9.5"
OID_CN = "2.5.4.3"
OID_O = "2.5.4.10"
OID_KEY_USAGE = "2.5.29.15"
OID_SKI = "2.5.29.14"

ORGANIZATION = "TCancy"
MAX_CN = 64  # ub-common-name, RFC 5280
SERIAL_BYTES = 16
DIGEST_BYTES = 32


class DerError(ValueError):
    """Every decoding or structure failure."""


class Node(NamedTuple):
    tag: int
    value: bytes  # the content octets
    raw: bytes  # the whole TLV
    children: tuple["Node", ...] | None  # for constructed tags


class CertInfo(NamedTuple):
    spki: bytes
    subject: dict[str, str]  # {"CN": username, "O": "TCancy"}
    serial: int
    not_before: datetime
    not_after: datetime
    tbs: bytes  # tbsCertificate DER, what the self-signature covers (sha256)
    signature: bytes


class CmsInfo(NamedTuple):
    cert_der: bytes
    content_hash: bytes  # messageDigest, SHA-256 of the signed bytes
    signed_attrs_der: bytes  # tag 0x31: sha256 of this is what the signature covers
    signature: bytes
    signing_time: datetime


# --- encoder ------------------------------------------------------------------------------


def _length(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def encode(tag: int, value: bytes) -> bytes:
    return bytes([tag]) + _length(len(value)) + value


def integer(v: int) -> bytes:
    size = (v if v >= 0 else ~v).bit_length() // 8 + 1  # minimal two's complement
    return encode(INTEGER, v.to_bytes(size, "big", signed=True))


def boolean(v: bool) -> bytes:
    return encode(BOOLEAN, b"\xff" if v else b"\x00")


def null() -> bytes:
    return encode(NULL, b"")


def octet_string(data: bytes) -> bytes:
    return encode(OCTET_STRING, data)


def bit_string(data: bytes, unused: int = 0) -> bytes:
    return encode(BIT_STRING, bytes([unused]) + data)


def utf8_string(text: str) -> bytes:
    return encode(UTF8_STRING, text.encode())


def printable_string(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9 '()+,\-./:=?]*", text):
        raise ValueError("not a PrintableString")
    return encode(PRINTABLE_STRING, text.encode())


def _base128(n: int) -> bytes:
    out = [n & 0x7F]
    n >>= 7
    while n:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    return bytes(reversed(out))


def oid(dotted: str) -> bytes:
    arcs = [int(a) for a in dotted.split(".")]
    if len(arcs) < 2 or arcs[0] > 2 or (arcs[0] < 2 and arcs[1] > 39):
        raise ValueError("bad OID")
    return encode(OID, _base128(40 * arcs[0] + arcs[1]) + b"".join(_base128(a) for a in arcs[2:]))


def utc_time(dt: datetime) -> bytes:
    if dt.tzinfo is None:
        raise ValueError("time must be timezone-aware")
    dt = dt.astimezone(timezone.utc)
    if not 1950 <= dt.year <= 2049:  # RFC 5280: UTCTime up to 2049
        raise ValueError("year out of UTCTime range")
    return encode(UTC_TIME, dt.strftime("%y%m%d%H%M%SZ").encode())


def sequence(*items: bytes) -> bytes:
    return encode(SEQUENCE, b"".join(items))


def set_of(*items: bytes) -> bytes:
    """DER SET OF: elements sorted by their encodings."""
    return encode(SET, b"".join(sorted(items)))


def explicit(n: int, der: bytes) -> bytes:
    return encode(0xA0 | n, der)


def implicit(n: int, value: bytes, constructed: bool = True) -> bytes:
    return encode((0xA0 if constructed else 0x80) | n, value)


# --- decoder ------------------------------------------------------------------------------


def _tlv(data: bytes, pos: int, end: int) -> tuple[int, int, int]:
    """(tag, value start, value end) of the TLV at pos, within data[:end]."""
    if pos + 2 > end:
        raise DerError("truncated")
    tag = data[pos]
    if tag & 0x1F == 0x1F:
        raise DerError("high tag numbers are not used")
    first = data[pos + 1]
    pos += 2
    if first < 0x80:
        length = first
    elif first == 0x80:
        raise DerError("indefinite length")
    else:
        count = first & 0x7F
        if count > MAX_LENGTH_BYTES or pos + count > end:
            raise DerError("bad length")
        if data[pos] == 0:
            raise DerError("non-minimal length")
        length = int.from_bytes(data[pos:pos + count], "big")
        if length < 0x80:
            raise DerError("non-minimal length")
        pos += count
    if pos + length > end:
        raise DerError("length past the data")
    return tag, pos, pos + length


def _node(data: bytes, pos: int, end: int, depth: int) -> tuple[Node, int]:
    if depth > MAX_DEPTH:
        raise DerError("too deep")
    tag, start, stop = _tlv(data, pos, end)
    children = None
    if tag & 0x20:
        kids, p = [], start
        while p < stop:
            kid, p = _node(data, p, stop, depth + 1)
            kids.append(kid)
        children = tuple(kids)
    return Node(tag, data[start:stop], data[pos:stop], children), stop


def decode(data: bytes) -> Node:
    """One DER element, with nothing after it."""
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_INPUT:
        raise DerError("input too large or not bytes")
    data = bytes(data)
    node, end = _node(data, 0, len(data), 1)
    if end != len(data):
        raise DerError("trailing data")
    return node


def _expect(node: Node, tag: int, count: int | None = None) -> Node:
    if node.tag != tag:
        raise DerError("unexpected tag %#x" % node.tag)
    if count is not None and (node.children is None or len(node.children) != count):
        raise DerError("unexpected number of elements")
    return node


def read_integer(node: Node) -> int:
    v = _expect(node, INTEGER).value
    if not v or (len(v) > 1 and ((v[0] == 0 and v[1] < 0x80) or (v[0] == 0xFF and v[1] >= 0x80))):
        raise DerError("non-minimal INTEGER")
    return int.from_bytes(v, "big", signed=True)


def read_oid(node: Node) -> str:
    v = _expect(node, OID).value
    if not v or v[-1] & 0x80:
        raise DerError("bad OID")
    arcs, n, fresh = [], 0, True
    for b in v:
        if fresh and b == 0x80:
            raise DerError("non-minimal OID")
        n = (n << 7) | (b & 0x7F)
        fresh = not b & 0x80
        if fresh:
            arcs.append(n)
            n = 0
    first = min(arcs[0] // 40, 2)
    return ".".join(str(a) for a in [first, arcs[0] - 40 * first] + arcs[1:])


def read_utc_time(node: Node) -> datetime:
    v = _expect(node, UTC_TIME).value
    if not re.fullmatch(rb"\d{12}Z", v):
        raise DerError("UTCTime must be YYMMDDHHMMSSZ")
    try:
        dt = datetime.strptime(v.decode(), "%y%m%d%H%M%SZ")
    except ValueError:
        raise DerError("bad UTCTime") from None
    year = dt.year % 100
    return dt.replace(year=(2000 if year < 50 else 1900) + year, tzinfo=timezone.utc)


def read_bit_string(node: Node) -> bytes:
    """The bits of a BIT STRING with no unused bits."""
    v = _expect(node, BIT_STRING).value
    if not v or v[0] != 0:
        raise DerError("BIT STRING with unused bits")
    return v[1:]


def read_utf8(node: Node) -> str:
    try:
        return _expect(node, UTF8_STRING).value.decode()
    except UnicodeDecodeError:
        raise DerError("bad UTF8String") from None


def _strict(fn):
    """Whatever goes wrong while reading untrusted DER comes out as DerError."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except DerError:
            raise
        except (ValueError, IndexError, TypeError, OverflowError, AttributeError) as e:
            raise DerError("malformed: %s" % type(e).__name__) from None
    return wrapper


# --- shared structures ---------------------------------------------------------------------

_ALG_SHA256_RSA = sequence(oid(OID_SHA256_RSA), null())
_ALG_RSA = sequence(oid(OID_RSA), null())
_ALG_SHA256 = sequence(oid(OID_SHA256))  # parameters absent (RFC 5754)
_KEY_USAGE = sequence(oid(OID_KEY_USAGE), boolean(True), octet_string(bit_string(b"\xc0", 6)))


def _name(cn: str) -> bytes:
    return sequence(
        set_of(sequence(oid(OID_O), utf8_string(ORGANIZATION))),
        set_of(sequence(oid(OID_CN), utf8_string(cn))),
    )


def _read_name(node: Node) -> dict[str, str]:
    _expect(node, SEQUENCE, 2)
    out = {}
    for rdn, (want, key) in zip(node.children, ((OID_O, "O"), (OID_CN, "CN"))):
        atv = _expect(_expect(rdn, SET, 1).children[0], SEQUENCE, 2)
        if read_oid(atv.children[0]) != want:
            raise DerError("unexpected name attribute")
        out[key] = read_utf8(atv.children[1])
    if out["O"] != ORGANIZATION or not 1 <= len(out["CN"]) <= MAX_CN:
        raise DerError("unexpected name")
    return out


def _spki_bits(spki: bytes) -> bytes:
    node = _expect(decode(spki), SEQUENCE, 2)
    if node.children[0].raw != _ALG_RSA:
        raise DerError("not an RSA key")
    return read_bit_string(node.children[1])


@_strict
def rsa_public_numbers(spki: bytes) -> tuple[int, int]:
    """(n, e) of an RSA SubjectPublicKeyInfo, for sig_crypto.verify_digest."""
    key = _expect(decode(_spki_bits(spki)), SEQUENCE, 2)
    n, e = read_integer(key.children[0]), read_integer(key.children[1])
    if n <= 0 or e <= 0:
        raise DerError("bad RSA key")
    return n, e


def _ski(spki: bytes) -> bytes:
    return hashlib.sha1(_spki_bits(spki)).digest()  # RFC 5280 4.2.1.2, method 1


def _extensions(spki: bytes) -> bytes:
    return explicit(3, sequence(_KEY_USAGE, sequence(oid(OID_SKI), octet_string(octet_string(_ski(spki))))))


# --- certificate ----------------------------------------------------------------------------


def build_certificate(
    spki: bytes, subject_cn: str, sign: SignCallback, *,
    now: datetime | None = None, days: int = config.SIGNING_KEY_TTL_DAYS,
) -> bytes:
    """A self-signed X.509 v3 certificate (DER) for the key in `spki`, signed through `sign`."""
    if not 1 <= len(subject_cn) <= MAX_CN:
        raise ValueError("subject CN must be 1 to 64 characters")
    rsa_public_numbers(spki)  # one RSA SPKI, nothing else
    serial = 0
    while not serial:  # positive, at most 16 bytes as DER
        serial = int.from_bytes(secrets.token_bytes(SERIAL_BYTES), "big") >> 1
    start = (now or datetime.now(timezone.utc)).replace(microsecond=0)
    name = _name(subject_cn)
    tbs = sequence(
        explicit(0, integer(2)), integer(serial), _ALG_SHA256_RSA, name,
        sequence(utc_time(start), utc_time(start + timedelta(days=days))),
        name, spki, _extensions(spki),
    )
    return sequence(tbs, _ALG_SHA256_RSA, bit_string(sign(hashlib.sha256(tbs).digest())))


def _parse_certificate(der: bytes) -> tuple[CertInfo, bytes]:
    cert = _expect(decode(der), SEQUENCE, 3)
    tbs, alg, sig = cert.children
    _expect(tbs, SEQUENCE, 8)
    version, serial, tbs_alg, issuer, validity, subject, spki, extensions = tbs.children
    if _expect(version, 0xA0, 1).children[0].raw != integer(2):
        raise DerError("not an X.509 v3 certificate")
    number = read_integer(serial)
    if number <= 0 or len(serial.value) > 20:
        raise DerError("bad serial number")
    if tbs_alg.raw != _ALG_SHA256_RSA or alg.raw != _ALG_SHA256_RSA:
        raise DerError("unexpected signature algorithm")
    if issuer.raw != subject.raw:
        raise DerError("not self-signed")
    names = _read_name(subject)
    _expect(validity, SEQUENCE, 2)
    not_before, not_after = (read_utc_time(t) for t in validity.children)
    if not_after <= not_before:
        raise DerError("bad validity")
    if extensions.raw != _extensions(spki.raw):  # also checks the SPKI is one RSA key
        raise DerError("unexpected extensions")
    info = CertInfo(spki.raw, names, number, not_before, not_after, tbs.raw, read_bit_string(sig))
    return info, issuer.raw


@_strict
def parse_certificate(der: bytes) -> CertInfo:
    return _parse_certificate(der)[0]


# --- CMS ------------------------------------------------------------------------------------


def _attribute(attr_oid: str, value: bytes) -> bytes:
    return sequence(oid(attr_oid), set_of(value))


def build_cms(content_hash: bytes, cert_der: bytes, sign: SignCallback, signing_time: datetime) -> bytes:
    """A detached CMS SignedData (ContentInfo DER) over content whose SHA-256 is content_hash."""
    if len(content_hash) != DIGEST_BYTES:
        raise ValueError("content_hash must be a SHA-256 hash")
    cert, issuer = _parse_certificate(cert_der)
    signed_attrs = set_of(
        _attribute(OID_CONTENT_TYPE, oid(OID_DATA)),
        _attribute(OID_MESSAGE_DIGEST, octet_string(content_hash)),
        _attribute(OID_SIGNING_TIME, utc_time(signing_time.replace(microsecond=0))),
    )
    signature = sign(hashlib.sha256(signed_attrs).digest())  # over the SET-tagged encoding
    signer = sequence(
        integer(1), sequence(issuer, integer(cert.serial)), _ALG_SHA256,
        b"\xa0" + signed_attrs[1:],  # the same attributes as [0] IMPLICIT
        _ALG_RSA, octet_string(signature),
    )
    signed_data = sequence(
        integer(1), set_of(_ALG_SHA256), sequence(oid(OID_DATA)),
        implicit(0, cert_der), set_of(signer),
    )
    return sequence(oid(OID_SIGNED_DATA), explicit(0, signed_data))


def _single_value(attr: Node, want: str) -> Node:
    _expect(attr, SEQUENCE, 2)
    if read_oid(attr.children[0]) != want:
        raise DerError("unexpected signed attribute")
    return _expect(attr.children[1], SET, 1).children[0]


@_strict
def parse_cms(der: bytes) -> CmsInfo:
    """The parts of a CMS built by build_cms. Anything else raises DerError."""
    root = _expect(decode(der), SEQUENCE, 2)
    if read_oid(root.children[0]) != OID_SIGNED_DATA:
        raise DerError("not SignedData")
    sd = _expect(_expect(root.children[1], 0xA0, 1).children[0], SEQUENCE, 5)
    version, digests, encap, certs, signers = sd.children
    if read_integer(version) != 1:
        raise DerError("unexpected SignedData version")
    if _expect(digests, SET, 1).children[0].raw != _ALG_SHA256:
        raise DerError("unexpected digest algorithm")
    if encap.raw != sequence(oid(OID_DATA)):  # id-data, no embedded content
        raise DerError("content must be detached id-data")
    cert_der = _expect(certs, 0xA0, 1).children[0].raw
    cert, issuer = _parse_certificate(cert_der)

    si = _expect(_expect(signers, SET, 1).children[0], SEQUENCE, 6)
    si_version, sid, digest_alg, attrs, sig_alg, signature = si.children
    if read_integer(si_version) != 1:
        raise DerError("unexpected SignerInfo version")
    _expect(sid, SEQUENCE, 2)
    if sid.children[0].raw != issuer or read_integer(sid.children[1]) != cert.serial:
        raise DerError("signer does not match the certificate")
    if digest_alg.raw != _ALG_SHA256 or sig_alg.raw != _ALG_RSA:
        raise DerError("unexpected algorithm")
    _expect(attrs, 0xA0, 3)
    raws = [a.raw for a in attrs.children]
    if raws != sorted(raws):
        raise DerError("signed attributes not in DER order")
    found = {}
    for attr in attrs.children:
        attr_oid = read_oid(_expect(attr, SEQUENCE, 2).children[0])
        if attr_oid in found:
            raise DerError("duplicate signed attribute")
        found[attr_oid] = _single_value(attr, attr_oid)
    if set(found) != {OID_CONTENT_TYPE, OID_MESSAGE_DIGEST, OID_SIGNING_TIME}:
        raise DerError("unexpected signed attributes")
    if read_oid(found[OID_CONTENT_TYPE]) != OID_DATA:
        raise DerError("unexpected content type")
    content_hash = _expect(found[OID_MESSAGE_DIGEST], OCTET_STRING).value
    if len(content_hash) != DIGEST_BYTES:
        raise DerError("messageDigest is not SHA-256")
    sig = _expect(signature, OCTET_STRING).value
    if not sig:
        raise DerError("empty signature")
    return CmsInfo(
        cert_der, content_hash, b"\x31" + attrs.raw[1:], sig, read_utc_time(found[OID_SIGNING_TIME]),
    )
