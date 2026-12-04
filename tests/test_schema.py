import pytest
from pydantic import ValidationError

from opendoc_ai.schemas import (
    BBox,
    CanonicalDocument,
    DocumentMeta,
    Processing,
)


def _minimal_doc(**overrides):
    kwargs = dict(
        schema_version="1.0",
        document=DocumentMeta(
            id="doc_1",
            source_name="a.pdf",
            mime_type="application/pdf",
            sha256="0" * 64,
            page_count=0,
        ),
        processing=Processing(
            processing_run_id="run_1",
            engine="native-pdf",
            engine_version="0.1.0",
            started_at="2026-12-04T00:00:00Z",
            completed_at="2026-12-04T00:00:01Z",
        ),
    )
    kwargs.update(overrides)
    return CanonicalDocument(**kwargs)


def test_schema_version_is_string():
    assert _minimal_doc().schema_version == "1.0"


def test_bbox_rejects_inverted():
    with pytest.raises(ValidationError):
        BBox(x0=0.5, y0=0.1, x1=0.4, y1=0.2)


def test_normalized_bbox_rejects_out_of_range():
    with pytest.raises(ValidationError):
        BBox(x0=-0.1, y0=0.0, x1=0.5, y1=0.5)


def test_page_points_bbox_allows_large_values():
    box = BBox(x0=0, y0=0, x1=595, y1=842, coordinate_space="page_points_top_left")
    assert box.x1 == 595


def test_confidence_out_of_range_rejected():
    from opendoc_ai.schemas import Confidence

    with pytest.raises(ValidationError):
        Confidence(value=1.5)

    with pytest.raises(ValidationError):
        Confidence(value=-0.1)
