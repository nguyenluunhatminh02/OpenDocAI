"""Tests for Pydantic v2 validation of KIE extraction output (Phase 3.2)."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from opendoc_ai.extraction.schema_validate import (
    ExtractionField,
    ExtractionResult,
    extraction_to_dict,
    normalize_kie_for_schema,
    validate_extraction,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _raw_valid() -> dict:
    return {
        "fields": [
            {
                "name": "invoice_number",
                "value": "INV-001",
                "confidence": 0.95,
                "evidence_element_id": "elem-1",
                "page": 1,
                "status": "found",
                "grounded": True,
            },
            {
                "name": "total",
                "value": "1000000",
                "confidence": 0.9,
                "evidence_element_id": "elem-5",
                "page": 2,
                "status": "found",
            },
            {
                "name": "vendor_name",
                "value": None,
                "confidence": 0.0,
                "evidence_element_id": None,
                "page": None,
                "status": "not_found",
            },
        ],
        "provider": "rule_based",
        "model": "regex",
        "prompt_version": "v1",
        "ungrounded": [],
    }


# ---------------------------------------------------------------------------
# Valid roundtrip
# ---------------------------------------------------------------------------


def test_valid_roundtrip():
    raw = _raw_valid()
    result = validate_extraction(raw)
    assert isinstance(result, ExtractionResult)
    assert len(result.fields) == 3
    assert result.provider == "rule_based"
    assert result.model == "regex"
    assert result.prompt_version == "v1"

    first = result.fields[0]
    assert first.name == "invoice_number"
    assert first.value == "INV-001"
    assert first.confidence == pytest.approx(0.95)
    assert first.evidence_element_id == "elem-1"
    assert first.page == 1
    assert first.status == "found"
    assert first.grounded is True

    # serialization roundtrip
    dumped = extraction_to_dict(result)
    assert isinstance(dumped, dict)
    revalidated = ExtractionResult.model_validate(dumped)
    assert revalidated == result

    # stable JSON
    s1 = json.dumps(extraction_to_dict(result), sort_keys=True)
    s2 = json.dumps(extraction_to_dict(revalidated), sort_keys=True)
    assert s1 == s2


# ---------------------------------------------------------------------------
# Confidence out of range
# ---------------------------------------------------------------------------


def test_confidence_out_of_range_rejected():
    raw = _raw_valid()
    raw["fields"][0]["confidence"] = 1.5
    with pytest.raises(ValidationError) as exc:
        validate_extraction(raw)
    assert "confidence" in str(exc.value)

    raw["fields"][0]["confidence"] = -0.1
    with pytest.raises(ValidationError) as exc:
        validate_extraction(raw)
    assert "confidence" in str(exc.value)


def test_confidence_non_numeric_rejected():
    raw = _raw_valid()
    raw["fields"][0]["confidence"] = "high"
    with pytest.raises(ValidationError):
        validate_extraction(raw)


def test_confidence_boundary_accepted():
    for conf in (0.0, 1.0, 0.5):
        raw = _raw_valid()
        raw["fields"][0]["confidence"] = conf
        result = validate_extraction(raw)
        assert result.fields[0].confidence == pytest.approx(conf)


def test_confidence_string_coerced():
    raw = _raw_valid()
    raw["fields"][0]["confidence"] = "0.75"
    result = validate_extraction(raw)
    assert result.fields[0].confidence == pytest.approx(0.75)


# ---------------------------------------------------------------------------
# Missing required
# ---------------------------------------------------------------------------


def test_missing_required_name_rejected():
    raw = _raw_valid()
    del raw["fields"][0]["name"]
    with pytest.raises(ValidationError):
        validate_extraction(raw)


def test_missing_required_confidence_rejected():
    raw = _raw_valid()
    del raw["fields"][0]["confidence"]
    with pytest.raises(ValidationError):
        validate_extraction(raw)


def test_missing_required_status_rejected():
    raw = _raw_valid()
    del raw["fields"][0]["status"]
    with pytest.raises(ValidationError):
        validate_extraction(raw)


def test_missing_fields_list_rejected():
    with pytest.raises(ValidationError):
        validate_extraction({"provider": "x", "model": "y"})


# ---------------------------------------------------------------------------
# Extra keys ignored (extra=ignore)
# ---------------------------------------------------------------------------


def test_extra_keys_ignored():
    raw = _raw_valid()
    raw["fields"][0]["some_unknown_key"] = "whatever"
    raw["another_extra"] = 42
    raw["nested"] = {"deep": True}

    result = validate_extraction(raw)
    assert len(result.fields) == 3
    dumped = extraction_to_dict(result)
    assert "another_extra" not in dumped
    assert "nested" not in dumped
    assert "some_unknown_key" not in dumped["fields"][0]


def test_extra_keys_ignored_on_model_validate():
    field = ExtractionField.model_validate(
        {
            "name": "x",
            "value": "1",
            "confidence": 0.5,
            "status": "found",
            "evidence_element_id": "e",
            "junk": True,
        }
    )
    assert "junk" not in field.model_dump()


# ---------------------------------------------------------------------------
# not_found without value OK
# ---------------------------------------------------------------------------


def test_not_found_without_value_ok():
    raw = {
        "fields": [
            {
                "name": "missing_field",
                "value": None,
                "confidence": 0.0,
                "evidence_element_id": None,
                "page": None,
                "status": "not_found",
            }
        ],
        "provider": "test",
        "model": "test",
    }
    result = validate_extraction(raw)
    f = result.fields[0]
    assert f.status == "not_found"
    assert f.value is None
    assert f.evidence_element_id is None


def test_not_found_with_null_value_and_no_evidence_ok():
    raw = _raw_valid()
    # last field is already not_found with null value
    result = validate_extraction(raw)
    assert result.fields[2].status == "not_found"
    assert result.fields[2].value is None


# ---------------------------------------------------------------------------
# found without evidence_element_id -> status invalid_evidence
# ---------------------------------------------------------------------------


def test_found_without_evidence_becomes_invalid_evidence():
    raw = _raw_valid()
    raw["fields"][0]["evidence_element_id"] = None
    result = validate_extraction(raw)
    f = result.fields[0]
    assert f.status == "invalid_evidence"
    assert f.grounded is False
    # value is preserved
    assert f.value == "INV-001"


def test_found_without_evidence_on_direct_model_validate():
    field = ExtractionField.model_validate(
        {
            "name": "x",
            "value": "1",
            "confidence": 0.5,
            "status": "found",
            "evidence_element_id": None,
        }
    )
    assert field.status == "invalid_evidence"
    assert field.grounded is False


def test_found_with_evidence_stays_found():
    raw = _raw_valid()
    result = validate_extraction(raw)
    assert result.fields[0].status == "found"
    assert result.fields[0].grounded is True


# ---------------------------------------------------------------------------
# Unknown status -> invalid_evidence
# ---------------------------------------------------------------------------


def test_unknown_status_maps_to_invalid_evidence():
    raw = _raw_valid()
    raw["fields"][0]["status"] = "maybe"
    result = validate_extraction(raw)
    assert result.fields[0].status == "invalid_evidence"


# ---------------------------------------------------------------------------
# normalize_kie_for_schema
# ---------------------------------------------------------------------------


def test_normalize_kie_for_schema():
    """Rule-based KIE output (from opendoc_ai.extraction.kie) maps cleanly."""
    kie_output = {
        "invoice_number": {
            "field": "invoice_number",
            "status": "found",
            "value": "INV-42",
            "raw": "Số hóa đơn: INV-42",
            "evidence": {"page": 1, "element_id": "el-9", "char_span": {"start": 0, "end": 5}},
            "required": True,
        },
        "vendor_name": {
            "field": "vendor_name",
            "status": "uncertain",
            "value": None,
            "raw": "Công ty TNHH",
            "evidence": {"page": 1, "element_id": "el-2", "char_span": {"start": 10, "end": 22}},
            "required": False,
            "reason": "conflicting_values",
        },
        "total": {
            "field": "total",
            "status": "not_found",
            "value": None,
            "raw": None,
            "evidence": None,
            "required": True,
        },
    }

    raw = normalize_kie_for_schema(kie_output, provider="rule_based", model="regex")
    result = validate_extraction(raw)

    assert result.provider == "rule_based"
    assert result.model == "regex"

    by_name = {f.name: f for f in result.fields}
    assert by_name["invoice_number"].status == "found"
    assert by_name["invoice_number"].value == "INV-42"
    assert by_name["invoice_number"].evidence_element_id == "el-9"
    assert by_name["invoice_number"].page == 1

    # uncertain -> invalid_evidence
    assert by_name["vendor_name"].status == "invalid_evidence"

    assert by_name["total"].status == "not_found"
    assert by_name["total"].value is None


def test_normalize_kie_for_schema_tracks_ungrounded():
    """A found KIE field without element_id is reported as ungrounded."""
    kie_output = {
        "invoice_number": {
            "field": "invoice_number",
            "status": "found",
            "value": "INV-1",
            "raw": "INV-1",
            "evidence": {"page": None, "element_id": None, "char_span": {"start": 0, "end": 5}},
            "required": True,
        },
    }
    raw = normalize_kie_for_schema(kie_output)
    assert "invoice_number" in raw["ungrounded"]
    result = validate_extraction(raw)
    # The validator downgrades found-without-evidence to invalid_evidence.
    assert result.fields[0].status == "invalid_evidence"
    assert result.fields[0].grounded is False


def test_normalize_kie_for_schema_output_is_json_serializable():
    kie_output = {
        "total": {
            "field": "total",
            "status": "found",
            "value": 1000000,  # non-string value from number normalizer
            "raw": "1.000.000",
            "evidence": {"page": 2, "element_id": "el-3", "char_span": {"start": 0, "end": 8}},
            "required": True,
        },
    }
    raw = normalize_kie_for_schema(kie_output)
    result = validate_extraction(raw)
    assert result.fields[0].value == "1000000"  # coerced to str
    dumped = extraction_to_dict(result)
    json.dumps(dumped)  # must not raise


# ---------------------------------------------------------------------------
# extraction_to_dict stability
# ---------------------------------------------------------------------------


def test_extraction_to_dict_stable_keys():
    result = validate_extraction(_raw_valid())
    d = extraction_to_dict(result)
    assert set(d.keys()) >= {"fields", "provider", "model"}
    for f in d["fields"]:
        assert set(f.keys()) >= {
            "name",
            "value",
            "confidence",
            "evidence_element_id",
            "page",
            "status",
            "grounded",
        }
