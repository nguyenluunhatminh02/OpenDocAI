from pathlib import Path

import pytest

from opendoc_ai.ingestion.validate import ValidationError, validate_upload

FIXTURES = Path(__file__).parent / "fixtures"


def _validate(name: str, **kw):
    data = (FIXTURES / name).read_bytes()
    params = dict(max_bytes=50 * 1024 * 1024, max_pages=300)
    params.update(kw)
    return validate_upload(name, data, **params)


def test_valid_pdf():
    info = _validate("simple.pdf")
    assert info.mime_type == "application/pdf"
    assert info.page_count == 1
    assert len(info.sha256) == 64


def test_empty_rejected():
    with pytest.raises(ValidationError) as exc:
        validate_upload("x.pdf", b"", max_bytes=10, max_pages=1)
    assert exc.value.code == "INVALID_FILE"


def test_oversize_rejected():
    with pytest.raises(ValidationError) as exc:
        _validate("simple.pdf", max_bytes=10)
    assert exc.value.code == "FILE_TOO_LARGE"


def test_bad_signature_rejected():
    with pytest.raises(ValidationError) as exc:
        validate_upload("x.pdf", b"hello world", max_bytes=1000, max_pages=1)
    assert exc.value.code == "UNSUPPORTED_FORMAT"


def test_page_limit():
    with pytest.raises(ValidationError) as exc:
        _validate("simple.pdf", max_pages=0)
    assert exc.value.code == "PAGE_LIMIT_EXCEEDED"


def test_mime_mismatch():
    with pytest.raises(ValidationError) as exc:
        _validate("simple.pdf", declared_mime="image/png")
    assert exc.value.code == "INVALID_FILE"
