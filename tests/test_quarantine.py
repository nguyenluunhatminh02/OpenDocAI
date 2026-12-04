from pathlib import Path

import pytest

from opendoc_ai.storage.local import LocalObjectStore
from opendoc_ai.storage.quarantine import (
    QUARANTINE_PREFIX,
    VALIDATED_PREFIX,
    PromotedObject,
    QuarantineError,
    generate_internal_key,
    move_object,
    promote_from_quarantine,
)
from opendoc_ai.ingestion.validate import ValidationError

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def store(tmp_path):
    return LocalObjectStore(tmp_path / "storage")


def test_generate_internal_key_structure():
    key = generate_internal_key("ws1", "up1", "doc.pdf")
    assert key.startswith(QUARANTINE_PREFIX)
    assert "ws1" in key
    assert "up1" in key
    assert key.endswith(".pdf")


def test_generate_internal_key_no_extension():
    key = generate_internal_key("ws1", "up1", "noext")
    assert key.startswith(QUARANTINE_PREFIX)
    assert not key.endswith(".")


def test_generate_internal_key_rejects_empty_ids():
    with pytest.raises(ValueError):
        generate_internal_key("", "up1", "doc.pdf")
    with pytest.raises(ValueError):
        generate_internal_key("ws1", "", "doc.pdf")


def test_move_object_success(store):
    src = "quarantine/ws1/up1/file.txt"
    dst = "validated/ws1/doc1/v1/source.txt"
    store.put(src, b"test data")

    result = move_object(store, src, dst)

    assert result == dst
    assert not store.exists(src)
    assert store.get(dst) == b"test data"


def test_move_object_missing_source(store):
    with pytest.raises(QuarantineError) as exc:
        move_object(store, "missing/key", "dst/key")
    assert exc.value.code == "OBJECT_NOT_FOUND"


def test_promote_valid_pdf(store):
    pdf_data = (FIXTURES / "simple.pdf").read_bytes()
    qkey = "quarantine/ws1/up1/upload123.pdf"
    store.put(qkey, pdf_data)

    promoted = promote_from_quarantine(
        store,
        qkey,
        workspace_id="ws1",
        document_id="doc1",
        document_version_id="v1",
        filename="simple.pdf",
    )

    assert isinstance(promoted, PromotedObject)
    assert promoted.validated_key.startswith(VALIDATED_PREFIX)
    assert "ws1" in promoted.validated_key
    assert "doc1" in promoted.validated_key
    assert "v1" in promoted.validated_key
    assert promoted.validated_key.endswith(".pdf")
    assert promoted.mime_type == "application/pdf"
    assert promoted.page_count == 1
    assert len(promoted.sha256) == 64
    assert promoted.size_bytes == len(pdf_data)
    assert not store.exists(qkey)
    assert store.exists(promoted.validated_key)


def test_promote_invalid_prefix(store):
    store.put("bad/prefix/file.pdf", b"data")
    with pytest.raises(QuarantineError) as exc:
        promote_from_quarantine(
            store,
            "bad/prefix/file.pdf",
            workspace_id="ws1",
            document_id="doc1",
            document_version_id="v1",
            filename="file.pdf",
        )
    assert exc.value.code == "INVALID_PREFIX"


def test_promote_missing_object(store):
    with pytest.raises(QuarantineError) as exc:
        promote_from_quarantine(
            store,
            "quarantine/ws1/up1/missing.pdf",
            workspace_id="ws1",
            document_id="doc1",
            document_version_id="v1",
            filename="missing.pdf",
        )
    assert exc.value.code == "OBJECT_NOT_FOUND"


def test_promote_invalid_content_deletes(store):
    qkey = "quarantine/ws1/up1/bad.pdf"
    store.put(qkey, b"not a pdf")

    with pytest.raises(ValidationError) as exc:
        promote_from_quarantine(
            store,
            qkey,
            workspace_id="ws1",
            document_id="doc1",
            document_version_id="v1",
            filename="bad.pdf",
        )
    assert exc.value.code == "UNSUPPORTED_FORMAT"
    assert not store.exists(qkey)


def test_promote_invalid_content_keep_on_failure(store):
    qkey = "quarantine/ws1/up1/bad.pdf"
    store.put(qkey, b"not a pdf")

    with pytest.raises(ValidationError):
        promote_from_quarantine(
            store,
            qkey,
            workspace_id="ws1",
            document_id="doc1",
            document_version_id="v1",
            filename="bad.pdf",
            delete_on_failure=False,
        )
    assert store.exists(qkey)


def test_promote_oversize_file(store):
    pdf_data = (FIXTURES / "simple.pdf").read_bytes()
    qkey = "quarantine/ws1/up1/big.pdf"
    store.put(qkey, pdf_data)

    with pytest.raises(ValidationError) as exc:
        promote_from_quarantine(
            store,
            qkey,
            workspace_id="ws1",
            document_id="doc1",
            document_version_id="v1",
            filename="big.pdf",
            max_bytes=10,
        )
    assert exc.value.code == "FILE_TOO_LARGE"
    assert not store.exists(qkey)


def test_promote_page_limit(store):
    pdf_data = (FIXTURES / "simple.pdf").read_bytes()
    qkey = "quarantine/ws1/up1/pages.pdf"
    store.put(qkey, pdf_data)

    with pytest.raises(ValidationError) as exc:
        promote_from_quarantine(
            store,
            qkey,
            workspace_id="ws1",
            document_id="doc1",
            document_version_id="v1",
            filename="pages.pdf",
            max_pages=0,
        )
    assert exc.value.code == "PAGE_LIMIT_EXCEEDED"


def test_path_traversal_in_quarantine_key(store):
    with pytest.raises(ValueError):
        store.put("quarantine/../../../etc/passwd", b"malicious")


def test_path_traversal_in_validated_key(store):
    src = "quarantine/ws1/up1/file.txt"
    store.put(src, b"data")
    with pytest.raises(ValueError):
        move_object(store, src, "validated/../../etc/passwd")
