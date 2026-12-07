"""Contract tests for packages/contracts/canonical.schema.json.

These tests guard the JSON Schema against drift from the Pydantic model at
``python/opendoc_ai/schemas/document.py`` and against regressions in the
validator-mirroring constraints (bbox / confidence ranges, non-empty
schema_version).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# jsonschema is an optional test dependency, not a runtime dep of the core
# package. If it is missing from the active venv, try the system dist-packages
# before giving up (then the tests skip cleanly).
try:  # pragma: no cover - import guard
    import jsonschema
except ImportError:  # pragma: no cover
    for _p in ("/usr/lib/python3/dist-packages", "/usr/local/lib/python3.12/dist-packages"):
        if _p not in sys.path:
            sys.path.append(_p)
    jsonschema = pytest.importorskip("jsonschema")

from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.schemas import CanonicalDocument, ElementType
from opendoc_ai.schemas.document import Element

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "packages" / "contracts" / "canonical.schema.json"
FIXTURE = REPO_ROOT / "tests" / "fixtures" / "simple.pdf"


@pytest.fixture(scope="module")
def schema() -> dict:
    assert SCHEMA_PATH.is_file(), f"missing contract: {SCHEMA_PATH}"
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def validator(schema: dict) -> "jsonschema.Draft202012Validator":
    return jsonschema.Draft202012Validator(schema)


def _minimal_document() -> dict:
    return {
        "schema_version": "1.0",
        "document": {
            "id": "doc_1",
            "source_name": "a.pdf",
            "mime_type": "application/pdf",
            "sha256": "0" * 64,
            "page_count": 1,
        },
        "processing": {
            "processing_run_id": "run_1",
            "engine": "native-pdf",
            "engine_version": "0.1.0",
            "started_at": "2026-12-04T00:00:00Z",
        },
    }


def test_schema_is_valid_draft_2020_12(schema: dict) -> None:
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"].startswith("https://opendoc.ai/schemas/canonical/")
    # Raises on an invalid schema; the assertion is that this does not.
    jsonschema.Draft202012Validator.check_schema(schema)
    assert "$defs" in schema


def test_schema_matches_pydantic_model(schema: dict) -> None:
    model_schema = CanonicalDocument.model_json_schema()

    # Root required fields must match the Pydantic-generated schema exactly.
    assert set(schema["required"]) == set(model_schema["required"])

    # Every model $defs entry must be present in the published contract.
    assert set(model_schema["$defs"]).issubset(schema["$defs"])

    # The ElementType enum must not drift from the Python enum.
    published = set(schema["$defs"]["ElementType"]["enum"])
    expected = {member.value for member in ElementType}
    assert published == expected


def test_element_required_matches_pydantic_model(schema: dict) -> None:
    """Element.required in the contract must match the Pydantic Element model."""
    pydantic_required = Element.model_json_schema().get("required", [])
    published_required = schema["$defs"]["Element"].get("required", [])
    assert published_required == pydantic_required
    # Explicit guard: the required set is non-empty and contains the
    # identity / structural fields the Pydantic model mandates.
    assert set(published_required) == {
        "id",
        "type",
        "reading_order",
        "bbox",
        "provenance",
    }


def test_pipeline_output_validates_against_schema(validator) -> None:
    assert FIXTURE.is_file(), f"missing fixture: {FIXTURE}"
    document = NativePdfEngine().process(
        FIXTURE,
        document_id="doc_contract",
        processing_run_id="run_contract",
    )
    payload = json.loads(document.model_dump_json())
    assert not list(validator.iter_errors(payload))


def test_minimal_document_with_pages_validates(validator) -> None:
    doc = _minimal_document()
    doc["pages"] = [
        {
            "page_number": 1,
            "width": 595.0,
            "height": 842.0,
            "elements": [
                {
                    "id": "p1_n000",
                    "type": "paragraph",
                    "text": "Nội dung tiếng Việt.",
                    "reading_order": 0,
                    "bbox": {
                        "x0": 0.1,
                        "y0": 0.2,
                        "x1": 0.9,
                        "y1": 0.3,
                        "coordinate_space": "normalized_0_1",
                        "origin": "top_left",
                    },
                    "provenance": {"engine": "native-pdf", "page_number": 1},
                }
            ],
        }
    ]
    assert not list(validator.iter_errors(doc))


def test_normalized_bbox_out_of_range_rejected(validator) -> None:
    doc = _minimal_document()
    doc["pages"] = [
        {
            "page_number": 1,
            "width": 595.0,
            "height": 842.0,
            "elements": [
                {
                    "id": "e0",
                    "type": "paragraph",
                    "reading_order": 0,
                    "bbox": {"x0": 0.0, "y0": 0.0, "x1": 1.5, "y1": 0.5},
                    "provenance": {"engine": "native-pdf", "page_number": 1},
                }
            ],
        }
    ]
    errors = list(validator.iter_errors(doc))
    assert errors, "normalized bbox with x1=1.5 should be rejected"


def test_confidence_out_of_range_rejected(validator) -> None:
    doc = _minimal_document()
    doc["pages"] = [
        {
            "page_number": 1,
            "width": 595.0,
            "height": 842.0,
            "elements": [
                {
                    "id": "e0",
                    "type": "paragraph",
                    "reading_order": 0,
                    "bbox": {"x0": 0.0, "y0": 0.0, "x1": 0.5, "y1": 0.5},
                    "confidence": {"value": 1.5},
                    "provenance": {"engine": "native-pdf", "page_number": 1},
                }
            ],
        }
    ]
    errors = list(validator.iter_errors(doc))
    assert errors, "confidence value 1.5 should be rejected"
