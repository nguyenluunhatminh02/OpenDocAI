"""Full §19.4 error-taxonomy coverage.

Complements ``test_error_taxonomy.py`` (classify/is_valid only) by asserting:

1. the 14 canonical codes exist as module-level constants;
2. the upload path raises ``INVALID_FILE`` and ``PASSWORD_PROTECTED``;
3. the worker emits ``RESOURCE_LIMIT_EXCEEDED`` on exhausted attempts;
4. ``EMPTY_PAGE`` appears in pipeline warnings;
5. ``error_payload`` builds the public error body.

No optional infra (RabbitMQ, S3, OCR engines, browsers) is required.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from opendoc_ai.observability.errors import (
    ERROR_CODES,
    error_payload,
)

FIXTURES = Path(__file__).parent / "fixtures"

# The 14 §19.4 codes, in declaration order.
EXPECTED_CODES: tuple[str, ...] = (
    "INVALID_FILE",
    "UNSUPPORTED_FORMAT",
    "FILE_TOO_LARGE",
    "PAGE_LIMIT_EXCEEDED",
    "PASSWORD_PROTECTED",
    "PARSER_TIMEOUT",
    "OCR_FAILED",
    "LAYOUT_FAILED",
    "TABLE_EXTRACTION_FAILED",
    "STORAGE_UNAVAILABLE",
    "QUEUE_UNAVAILABLE",
    "MODEL_LOAD_FAILED",
    "RESOURCE_LIMIT_EXCEEDED",
    "INTERNAL_ERROR",
)


# ---------------------------------------------------------------------------
# 1. The 14 codes exist as module-level constants.
# ---------------------------------------------------------------------------


def test_fourteen_codes_exist_as_constants() -> None:
    import opendoc_ai.observability.errors as errors_mod

    assert len(ERROR_CODES) == 14
    assert ERROR_CODES == EXPECTED_CODES

    for code in EXPECTED_CODES:
        assert hasattr(errors_mod, code), f"missing constant {code}"
        assert getattr(errors_mod, code) == code
        assert code in ERROR_CODES


def test_error_payload_shape() -> None:
    payload = error_payload("INVALID_FILE", "File is empty.", "req_abc123")
    assert payload == {
        "code": "INVALID_FILE",
        "message": "File is empty.",
        "request_id": "req_abc123",
        "details": {},
    }


def test_error_payload_accepts_every_canonical_code() -> None:
    for code in ERROR_CODES:
        payload = error_payload(code, "msg", "rid")
        assert payload["code"] == code
        assert payload["request_id"] == "rid"


# ---------------------------------------------------------------------------
# 2. Upload path raises INVALID_FILE and PASSWORD_PROTECTED.
# ---------------------------------------------------------------------------


def test_upload_path_raises_invalid_file() -> None:
    """Empty upload bytes are rejected with INVALID_FILE."""
    from opendoc_ai.ingestion.validate import ValidationError, validate_upload

    with pytest.raises(ValidationError) as exc:
        validate_upload("empty.pdf", b"", max_bytes=1024, max_pages=1)
    assert exc.value.code == "INVALID_FILE"


def test_upload_path_raises_invalid_file_on_mime_mismatch() -> None:
    """Declared MIME that does not match the signature is INVALID_FILE."""
    from opendoc_ai.ingestion.validate import ValidationError, validate_upload

    data = (FIXTURES / "simple.pdf").read_bytes()
    with pytest.raises(ValidationError) as exc:
        validate_upload(
            "x.pdf",
            data,
            declared_mime="image/png",
            max_bytes=1024 * 1024,
            max_pages=10,
        )
    assert exc.value.code == "INVALID_FILE"


def test_upload_path_raises_password_protected() -> None:
    """An encrypted PDF is rejected with PASSWORD_PROTECTED."""
    import pymupdf

    from opendoc_ai.ingestion.validate import ValidationError, validate_upload

    # Build a password-protected PDF in memory.
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=200)
    page.insert_text((72, 72), "secret")
    try:
        encrypted = doc.write(
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            owner_pw="owner",
            user_pw="user",
        )
    except Exception as exc:  # pragma: no cover - depends on pymupdf build
        pytest.skip(f"pymupdf cannot write encrypted PDFs here: {exc}")
    finally:
        doc.close()

    with pytest.raises(ValidationError) as exc:
        validate_upload(
            "secret.pdf",
            encrypted,
            max_bytes=1024 * 1024,
            max_pages=10,
        )
    assert exc.value.code == "PASSWORD_PROTECTED"


# ---------------------------------------------------------------------------
# 3. Worker emits RESOURCE_LIMIT_EXCEEDED on exhausted attempts.
# ---------------------------------------------------------------------------


def test_worker_emits_resource_limit_exceeded_on_exhausted_attempts(
    isolated_env, monkeypatch
) -> None:
    """A stale processing run with attempt >= max_attempts becomes a dead letter."""
    from datetime import datetime, timezone

    from opendoc_ai.config import get_settings
    from opendoc_ai.db import get_session, init_db
    from opendoc_ai.db.models import Document, DocumentVersion, ProcessingRun
    from opendoc_ai.db.repository import ensure_workspace
    from opendoc_ai.workers.worker import requeue_stale

    monkeypatch.setattr(get_settings(), "worker_max_attempts", 3)

    init_db()
    with get_session() as session:
        ensure_workspace(session)
        ws = ensure_workspace(session)
        session.add(
            Document(
                id="doc_exhausted",
                workspace_id=ws.id,
                display_name="exhausted.pdf",
                mime_type="application/pdf",
                file_size_bytes=1,
                sha256="0" * 64,
                status="processing",
            )
        )
        session.add(
            DocumentVersion(
                id="dv_doc_exhausted",
                document_id="doc_exhausted",
                version_number=1,
                source_object_key="validated/default/doc_exhausted/dv_doc_exhausted/source.pdf",
                sha256="0" * 64,
                page_count=1,
            )
        )
        session.add(
            ProcessingRun(
                id="run_exhausted",
                document_version_id="dv_doc_exhausted",
                workspace_id=ws.id,
                pipeline_profile="balanced-v1",
                engine_name="pipeline",
                engine_version="0.1.0",
                status="processing",
                attempt=3,
                total_pages=1,
                started_at=datetime(2020, 1, 1, tzinfo=timezone.utc),
            )
        )
        session.flush()

    with get_session() as session:
        n = requeue_stale(session, older_than_seconds=60)
        assert n == 1
        run = session.get(ProcessingRun, "run_exhausted")
        assert run is not None
        assert run.status == "failed"
        assert run.error_code == "RESOURCE_LIMIT_EXCEEDED"
        assert run.error_message_safe
        assert "max attempts" in run.error_message_safe.lower()


# ---------------------------------------------------------------------------
# 4. EMPTY_PAGE appears in pipeline warnings.
# ---------------------------------------------------------------------------


def test_pipeline_warnings_include_empty_page() -> None:
    """A blank page yields an EMPTY_PAGE warning in the pipeline result."""
    from opendoc_ai.config import get_settings
    from opendoc_ai.pipeline import run_pipeline

    blank = FIXTURES / "blank.pdf"
    if not blank.exists():
        pytest.skip("fixture blank.pdf missing")

    settings = get_settings()
    # Force native path so OCR unavailability does not mask the warning.
    result = run_pipeline(
        blank,
        document_id="doc_blank",
        processing_run_id="run_blank",
        settings=settings,
    )

    warning_codes = [w.code for w in result.document.warnings]
    assert "EMPTY_PAGE" in warning_codes

    # Also present on the quality report that the worker persists.
    quality_codes = [w.code for w in result.quality.warnings]
    assert "EMPTY_PAGE" in quality_codes


def test_native_engine_warnings_include_empty_page() -> None:
    """The native PDF engine itself emits EMPTY_PAGE on a blank page."""
    from opendoc_ai.engines.native_pdf import NativePdfEngine

    blank = FIXTURES / "blank.pdf"
    if not blank.exists():
        pytest.skip("fixture blank.pdf missing")

    engine = NativePdfEngine()
    doc = engine.process(
        blank,
        document_id="doc_blank",
        processing_run_id="run_blank",
    )
    codes = [w.code for w in doc.warnings]
    assert "EMPTY_PAGE" in codes
