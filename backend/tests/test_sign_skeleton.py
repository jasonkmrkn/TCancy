"""A3 S0 (Raynald): the shared pieces the signing stages build on."""
import pytest

from app import config, filetype
from app.main import app
from app.middleware import BodySizeLimitMiddleware

MiB = 1024 * 1024


def body_limits():
    entry = next(m for m in app.user_middleware if m.cls is BodySizeLimitMiddleware)
    return BodySizeLimitMiddleware(None, **entry.kwargs)


@pytest.mark.parametrize("method, path, limit", [
    ("POST", "/api/v1/applications/0b6a2f0e-1c2d-4e5f-8a9b-0c1d2e3f4a5b/contract", 11 * MiB),
    ("POST", "/api/v1/signatures/verify", 11 * MiB),
    ("POST", "/api/v1/me/documents", 51 * MiB),        # exact limits still win
    ("GET", "/api/v1/applications/x/contract", 1 * MiB),   # other methods keep the default
    ("POST", "/api/v1/applications/x/y/contract", 1 * MiB),  # a pattern matches the whole path only
    ("POST", "/api/v1/applications/x/contract/extra", 1 * MiB),
])
def test_contract_uploads_get_room_for_a_10_mib_pdf(method, path, limit):
    assert body_limits()._limit_for(method, path) == limit
    assert config.CONTRACT_MAX_BYTES < 11 * MiB


def test_a_contract_is_a_pdf_and_nothing_else():
    assert filetype.detect(b"%PDF-1.7\n%...", "contract") == "pdf"
    assert filetype.detect(b"\x89PNG\r\n\x1a\n" + b"x" * 8, "contract") is None
    assert filetype.detect(b"\xff\xd8\xff\xe0" + b"x" * 8, "contract") is None


def test_signing_settings_follow_the_plan():
    assert config.SIGN_PBKDF2_ITERATIONS >= 600_000  # OWASP, PBKDF2-HMAC-SHA256
    assert config.SIGNING_KEY_TTL_DAYS == 365
    assert config.SIG_PLACEHOLDER_BYTES >= 8192


def test_pypdf_can_append_a_revision_without_touching_the_old_bytes():
    import io

    from pypdf import PdfWriter

    first = PdfWriter()
    first.add_blank_page(200, 200)
    buf = io.BytesIO()
    first.write(buf)
    base = buf.getvalue()

    second = PdfWriter(io.BytesIO(base), incremental=True)
    second.add_metadata({"/Title": "revision 2"})
    out = io.BytesIO()
    second.write(out)
    assert out.getvalue().startswith(base) and len(out.getvalue()) > len(base)
