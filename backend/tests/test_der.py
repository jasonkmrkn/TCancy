"""A3 S2 (Axel): DER encoder/decoder, self-signed X.509 certificate and detached CMS SignedData."""
import base64
import hashlib
import json
import random
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import config, der, sig_crypto

V = json.loads((Path(__file__).parent / "sig_crypto_vectors.json").read_text())
N, E, D = sig_crypto.private_numbers(base64.b64decode(V["key"]["private_pkcs8_b64"]))
SPKI = base64.b64decode(V["key"]["public_spki_b64"])
DATA = b"%PDF-1.7 isi kontrak yang ditandatangani"
HASH = hashlib.sha256(DATA).digest()
NOW = datetime(2026, 12, 1, 10, 30, 15, tzinfo=timezone.utc)
OPENSSL = shutil.which("openssl")


def sign(h: bytes) -> bytes:
    return sig_crypto.sign_digest(D, N, E, h)


@pytest.fixture(scope="module")
def cert():
    return der.build_certificate(SPKI, "budi", sign, now=NOW)


@pytest.fixture(scope="module")
def cms(cert):
    return der.build_cms(HASH, cert, sign, NOW)


def flip(data: bytes, at: int) -> bytes:
    out = bytearray(data)
    out[at] ^= 1
    return bytes(out)


def verifies(cms_der: bytes) -> bool:
    """The full check S5 will do: parse, then both signatures with the S1 functions."""
    try:
        info = der.parse_cms(cms_der)
    except der.DerError:
        return False
    c = der.parse_certificate(info.cert_der)
    n, e = der.rsa_public_numbers(c.spki)
    return (
        sig_crypto.verify_digest(n, e, hashlib.sha256(c.tbs).digest(), c.signature)
        and sig_crypto.verify_digest(n, e, hashlib.sha256(info.signed_attrs_der).digest(), info.signature)
        and info.content_hash == HASH
    )


# --- encoder / decoder --------------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 1, 127, 128, 255, 256, 65535])
def test_length_round_trip(size):
    encoded = der.octet_string(b"\xab" * size)
    header = {0: 2, 1: 2, 127: 2, 128: 3, 255: 3, 256: 4, 65535: 4}[size]
    assert len(encoded) == size + header
    node = der.decode(encoded)
    assert node.tag == der.OCTET_STRING and node.value == b"\xab" * size and node.raw == encoded


@pytest.mark.parametrize("v, hex_", [
    (0, "020100"), (127, "02017f"), (128, "02020080"), (256, "02020100"),
    (-1, "0201ff"), (-128, "020180"), (-129, "0202ff7f"),
])
def test_integer_encoding(v, hex_):
    assert der.integer(v).hex() == hex_
    assert der.read_integer(der.decode(der.integer(v))) == v


def test_big_integer_round_trip():
    for v in (N, 2 ** 3071, 2 ** 127 - 1):
        assert der.read_integer(der.decode(der.integer(v))) == v


@pytest.mark.parametrize("dotted", [
    der.OID_RSA, der.OID_SHA256, der.OID_SIGNED_DATA, der.OID_CN, "2.999.3", "1.2.840.113549.1.9.16.2.47",
])
def test_oid_round_trip(dotted):
    assert der.read_oid(der.decode(der.oid(dotted))) == dotted


def test_known_encodings():
    assert der.oid(der.OID_SHA256_RSA).hex() == "06092a864886f70d01010b"
    assert der.null().hex() == "0500"
    assert der.boolean(True).hex() == "0101ff"
    assert der.bit_string(b"\xc0", 6).hex() == "030206c0"
    assert der.utc_time(NOW) == b"\x17\x0d" + b"261201103015Z"
    assert der.printable_string("TCancy").hex() == "1306" + b"TCancy".hex()
    with pytest.raises(ValueError):
        der.printable_string("bad*char")


def test_utc_time_round_trip_and_range():
    for dt in (NOW, datetime(1950, 1, 1, tzinfo=timezone.utc), datetime(2049, 12, 31, 23, 59, 59, tzinfo=timezone.utc)):
        assert der.read_utc_time(der.decode(der.utc_time(dt))) == dt
    for bad in (datetime(2050, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 1)):
        with pytest.raises(ValueError):
            der.utc_time(bad)


def test_set_of_is_sorted():
    a, b = der.integer(5), der.octet_string(b"x")
    assert der.set_of(b, a) == der.set_of(a, b) == der.encode(der.SET, a + b)


def test_nested_round_trip():
    value = der.sequence(der.integer(1), der.explicit(0, der.sequence(der.null(), der.utf8_string("é"))), der.set_of())
    node = der.decode(value)
    assert [c.tag for c in node.children] == [der.INTEGER, 0xA0, der.SET]
    assert der.read_utf8(node.children[1].children[0].children[1]) == "é"
    assert node.raw == value


@pytest.mark.parametrize("data", [
    b"",                         # nothing
    b"\x04",                     # tag only
    b"\x04\x05abc",              # length past the data
    b"\x30\x80\x02\x01\x00\x00\x00",  # indefinite length
    b"\x04\x81\x05abcde",        # long form for a short length
    b"\x04\x82\x00\x05abcde",    # leading zero in the length
    b"\x04\x85\x00\x00\x00\x00\x01a",  # more than 4 length bytes
    b"\x02\x01\x00\x00",         # trailing data
    b"\x1f\x81\x00\x00",         # high tag number
    b"\x30\x03\x02\x05\x00",     # a child longer than its parent
])
def test_broken_der_is_rejected(data):
    with pytest.raises(der.DerError):
        der.decode(data)


def test_depth_limit():
    value = der.null()
    for _ in range(der.MAX_DEPTH - 1):
        value = der.sequence(value)
    der.decode(value)  # exactly the limit
    with pytest.raises(der.DerError):
        der.decode(der.sequence(value))


def test_size_limit():
    with pytest.raises(der.DerError):
        der.decode(der.octet_string(b"\x00" * der.MAX_INPUT))


@pytest.mark.parametrize("raw, reader", [
    ("0200", der.read_integer), ("02020001", der.read_integer), ("0202ff80", der.read_integer),
    ("0600", der.read_oid), ("0603808001", der.read_oid), ("06022a86", der.read_oid),
    ("170b3236313230313130333033", der.read_utc_time), ("170d323631323031313033303135", der.read_utc_time),
    ("170d3236313333313130333031355a", der.read_utc_time),  # month 13
    ("170f32303236313230313130333031355a", der.read_utc_time),  # GeneralizedTime-length text
    ("030106", der.read_bit_string), ("0302060f", der.read_bit_string),
    ("0c02c328", der.read_utf8), ("0401ff", der.read_integer),
])
def test_bad_primitives_are_rejected(raw, reader):
    with pytest.raises(der.DerError):
        reader(der.decode(bytes.fromhex(raw)))


# --- certificate --------------------------------------------------------------------------


def test_certificate_round_trip(cert):
    info = der.parse_certificate(cert)
    assert info.subject == {"O": "TCancy", "CN": "budi"}
    assert info.spki == SPKI
    assert info.not_before == NOW and info.not_after == NOW + timedelta(days=config.SIGNING_KEY_TTL_DAYS)
    assert 0 < info.serial < 2 ** 128
    assert der.rsa_public_numbers(info.spki) == (N, E)
    assert sig_crypto.verify_digest(N, E, hashlib.sha256(info.tbs).digest(), info.signature)


def test_serial_is_random_and_microseconds_are_dropped():
    a = der.parse_certificate(der.build_certificate(SPKI, "budi", sign))
    b = der.parse_certificate(der.build_certificate(SPKI, "budi", sign))
    assert a.serial != b.serial and a.not_before.microsecond == 0


def test_certificate_inputs_are_checked():
    for cn in ("", "x" * 65):
        with pytest.raises(ValueError):
            der.build_certificate(SPKI, cn, sign)
    with pytest.raises(der.DerError):
        der.build_certificate(b"\x30\x00", "budi", sign)


@pytest.mark.parametrize("at", [4, 20, 200, 500, -10])
def test_changed_certificate_fails(cert, at):
    changed = flip(cert, at)
    try:
        info = der.parse_certificate(changed)
    except der.DerError:
        return
    n, e = der.rsa_public_numbers(info.spki)
    assert not sig_crypto.verify_digest(n, e, hashlib.sha256(info.tbs).digest(), info.signature)


def test_certificate_shape_is_strict(cert):
    other_cn = der.build_certificate(SPKI, "budi", sign, now=NOW)
    node = der.decode(other_cn)
    tbs = node.children[0]
    kids = [c.raw for c in tbs.children]
    swapped = list(kids)
    swapped[3] = der.sequence(der.set_of(der.sequence(der.oid(der.OID_O), der.utf8_string("Evil"))),
                              der.set_of(der.sequence(der.oid(der.OID_CN), der.utf8_string("budi"))))
    for variant in (
        kids[:7],                                                   # no extensions
        [der.explicit(0, der.integer(1))] + kids[1:],               # version 2
        kids[:2] + [der.sequence(der.oid(der.OID_RSA), der.null())] + kids[3:],  # another algorithm
        swapped,                                                    # issuer differs from subject
        kids[:7] + [der.explicit(3, der.sequence())],              # other extensions
    ):
        forged = der.sequence(der.sequence(*variant), node.children[1].raw, node.children[2].raw)
        with pytest.raises(der.DerError):
            der.parse_certificate(forged)


# --- CMS ----------------------------------------------------------------------------------


def test_cms_round_trip(cms, cert):
    info = der.parse_cms(cms)
    assert info.cert_der == cert and info.content_hash == HASH and info.signing_time == NOW
    assert info.signed_attrs_der[0] == 0x31
    assert info.signed_attrs_der[1:] in cms  # the [0]-tagged copy differs only in its first byte
    assert b"\xa0" + info.signed_attrs_der[1:] in cms
    assert verifies(cms)


def test_signature_is_over_the_set_tag_not_the_0_tag(cms):
    info = der.parse_cms(cms)
    tagged_0 = b"\xa0" + info.signed_attrs_der[1:]
    assert not sig_crypto.verify_digest(N, E, hashlib.sha256(tagged_0).digest(), info.signature)


def test_cms_fits_the_placeholder(cms):
    assert len(cms) < config.SIG_PLACEHOLDER_BYTES


def _offsets(cms, cert):
    info = der.parse_cms(cms)
    cert_at = cms.index(cert)
    attrs_at = cms.index(info.signed_attrs_der[1:])
    sig_at = cms.index(info.signature)
    return {
        "cert": [cert_at + 300, cert_at + len(cert) - 5],  # inside the SPKI, inside the cert signature
        "signedAttrs": [attrs_at + 20, attrs_at + len(info.signed_attrs_der) - 3],  # digest, time
        "signature": [sig_at, sig_at + 200, sig_at + len(info.signature) - 1],
    }


@pytest.mark.parametrize("part", ["cert", "signedAttrs", "signature"])
def test_one_changed_byte_fails(cms, cert, part):
    for at in _offsets(cms, cert)[part]:
        assert not verifies(flip(cms, at)), (part, at)


def test_fuzzing_only_raises_der_error(cms):
    rng = random.Random(1)
    for _ in range(400):
        data = bytearray(cms)
        for _ in range(rng.randint(1, 4)):
            data[rng.randrange(len(data))] = rng.randrange(256)
        if rng.random() < 0.3:
            data = data[:rng.randrange(len(data))]
        try:
            der.parse_cms(bytes(data))
        except der.DerError:
            pass


def _signed_data(cms):
    return der.decode(cms).children[1].children[0]


def _rebuild(cms, **changes):
    sd = _signed_data(cms)
    kids = [c.raw for c in sd.children]
    for index, value in changes.items():
        kids[int(index[1:])] = value
    return der.sequence(der.oid(der.OID_SIGNED_DATA), der.explicit(0, der.sequence(*kids)))


def test_cms_shape_is_strict(cms, cert):
    sd = _signed_data(cms)
    signer = sd.children[4].children[0].raw
    other_cert = der.build_certificate(SPKI, "budi", sign, now=NOW)
    for forged in (
        _rebuild(cms, i4=der.encode(der.SET, signer + signer)),                       # two signers
        _rebuild(cms, i2=der.sequence(der.oid(der.OID_DATA), der.explicit(0, der.octet_string(DATA)))),  # embedded
        _rebuild(cms, i2=der.sequence(der.oid(der.OID_SIGNED_DATA))),                # other content type
        _rebuild(cms, i0=der.integer(3)),                                             # version
        _rebuild(cms, i1=der.set_of(der.sequence(der.oid("2.16.840.1.101.3.4.2.3")))),  # SHA-512
        _rebuild(cms, i3=der.implicit(0, cert + cert)),                               # two certificates
        _rebuild(cms, i3=der.implicit(0, other_cert)),                                # signer serial mismatch
        der.sequence(der.oid(der.OID_DATA), der.explicit(0, sd.raw)),                 # outer OID
        cms + b"\x00",                                                                # trailing byte
    ):
        with pytest.raises(der.DerError):
            der.parse_cms(forged)


def test_signed_attributes_are_strict(cms):
    sd = _signed_data(cms)
    si = sd.children[4].children[0]
    kids = [c.raw for c in si.children]
    attrs = [a.raw for a in si.children[3].children]

    def with_attrs(items, sort=True):
        body = b"".join(sorted(items) if sort else items)
        new_si = der.sequence(*kids[:3], der.encode(0xA0, body), *kids[4:])
        return _rebuild(cms, i4=der.set_of(new_si))

    extra = der.sequence(der.oid("1.2.840.113549.1.9.52"), der.set_of(der.null()))
    for forged in (
        with_attrs(attrs[:2]),                    # one missing
        with_attrs(attrs + [extra]),              # one too many
        with_attrs(attrs[::-1], sort=False),      # not in DER order
        with_attrs([attrs[0], attrs[0], attrs[1]]),  # duplicated
    ):
        with pytest.raises(der.DerError):
            der.parse_cms(forged)


def test_build_cms_checks_its_inputs(cert):
    with pytest.raises(ValueError):
        der.build_cms(b"short", cert, sign, NOW)
    with pytest.raises(der.DerError):
        der.build_cms(HASH, flip(cert, 1), sign, NOW)


# --- OpenSSL ------------------------------------------------------------------------------

needs_openssl = pytest.mark.skipif(OPENSSL is None, reason="openssl is not installed; install it to check interop")


def _run(*args):
    return subprocess.run([OPENSSL, *args], capture_output=True, text=True, timeout=30)


@needs_openssl
def test_openssl_reads_the_certificate(tmp_path, cert):
    (tmp_path / "c.der").write_bytes(cert)
    r = _run("x509", "-inform", "DER", "-in", str(tmp_path / "c.der"), "-text", "-noout")
    assert r.returncode == 0, r.stderr
    text = r.stdout.replace(" = ", "=")  # OpenSSL < 3.2 prints "O = TCancy", newer "O=TCancy"
    assert "Subject: O=TCancy, CN=budi" in text and "Issuer: O=TCancy, CN=budi" in text
    assert "X509v3 Key Usage: critical" in r.stdout
    assert "Digital Signature, Non Repudiation" in r.stdout
    assert "X509v3 Subject Key Identifier" in r.stdout and "sha256WithRSAEncryption" in r.stdout
    assert "Public-Key: (3072 bit)" in r.stdout


@needs_openssl
def test_openssl_verifies_the_cms(tmp_path, cms):
    (tmp_path / "s.der").write_bytes(cms)
    (tmp_path / "d.bin").write_bytes(DATA)
    (tmp_path / "x.bin").write_bytes(DATA + b" ")
    args = ["cms", "-verify", "-inform", "DER", "-in", str(tmp_path / "s.der"), "-binary", "-noverify",
            "-out", str(tmp_path / "out")]
    ok = _run(*args, "-content", str(tmp_path / "d.bin"))
    assert ok.returncode == 0 and "Verification successful" in ok.stderr, ok.stderr
    bad = _run(*args, "-content", str(tmp_path / "x.bin"))
    assert bad.returncode != 0
