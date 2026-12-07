"""Pydantic v2 validation for Key Information Extraction (KIE) output.

This module provides strict validation and normalization for extraction results
from both LLM-based and rule-based KIE systems. It enforces:

- Confidence values in [0, 1]
- Status values: found, not_found, invalid_evidence
- Evidence requirements: found fields must have evidence_element_id
- Stable JSON serialization

The validator accepts raw extraction output (from LLM or rule-based systems) and
coerces it into a validated :class:`ExtractionResult` model.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

__all__ = [
    "ExtractionField",
    "ExtractionResult",
    "validate_extraction",
    "extraction_to_dict",
    "normalize_kie_for_schema",
]


class ExtractionField(BaseModel):
    """A single extracted field with validation metadata.

    Attributes
    ----------
    name:
        Field identifier (e.g., "invoice_number", "total").
    value:
        Extracted value as string, or None if not found.
    confidence:
        Confidence score in [0, 1]. Higher means more certain.
    evidence_element_id:
        ID of the source element providing evidence for this value.
        Required when status is "found".
    page:
        Page number where the evidence was found (1-indexed).
    status:
        Extraction status:
        - "found": value extracted with valid evidence
        - "not_found": field not present in document
        - "invalid_evidence": value extracted but evidence is missing/invalid
    grounded:
        Whether the value is grounded in document evidence. Defaults to True.
    """

    model_config = {"extra": "ignore"}

    name: str
    value: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    evidence_element_id: str | None = None
    page: int | None = None
    status: Literal["found", "not_found", "invalid_evidence"]
    grounded: bool = True

    @field_validator("confidence", mode="before")
    @classmethod
    def coerce_confidence(cls, v: Any) -> float:
        """Coerce confidence to float and validate range."""
        try:
            conf = float(v)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"confidence must be numeric, got {type(v).__name__}") from exc
        if conf < 0.0 or conf > 1.0:
            raise ValueError(f"confidence must be in [0, 1], got {conf}")
        return conf

    @model_validator(mode="after")
    def validate_evidence_requirements(self) -> "ExtractionField":
        """Ensure found fields have evidence, otherwise mark as invalid_evidence."""
        if self.status == "found" and self.evidence_element_id is None:
            self.status = "invalid_evidence"
            self.grounded = False
        return self


class ExtractionResult(BaseModel):
    """Validated extraction result containing multiple fields.

    Attributes
    ----------
    fields:
        List of validated extraction fields.
    provider:
        Extraction provider (e.g., "rule_based", "openai", "anthropic").
    model:
        Model identifier used for extraction (e.g., "regex", "gpt-4o").
    prompt_version:
        Version of the prompt used (for LLM-based extraction).
    ungrounded:
        List of field names that lack proper grounding in evidence.
    """

    model_config = {"extra": "ignore"}

    fields: list[ExtractionField]
    provider: str
    model: str
    prompt_version: str | None = None
    ungrounded: list[str] = Field(default_factory=list)


def normalize_kie_for_schema(
    kie_output: dict[str, dict[str, Any]],
    provider: str = "rule_based",
    model: str = "regex",
    prompt_version: str | None = None,
) -> dict[str, Any]:
    """Normalize rule-based KIE output to the validated schema format.

    The rule-based KIE system produces output with a different shape:
    - status: "found", "uncertain", "not_found"
    - evidence: {page, element_id, char_span}
    - value: extracted value (may be non-string)

    This function maps it to the validated schema:
    - status: "found", "not_found", "invalid_evidence"
    - evidence_element_id: str | None
    - value: str | None
    - confidence: inferred from status (found=0.95, uncertain=0.5, not_found=0.0)

    Parameters
    ----------
    kie_output:
        Output from :func:`opendoc_ai.extraction.kie.extract_fields`.
    provider:
        Provider name for the result metadata.
    model:
        Model name for the result metadata.
    prompt_version:
        Prompt version for the result metadata.

    Returns
    -------
    dict
        Normalized extraction result ready for validation.
    """
    fields = []
    ungrounded = []

    for field_name, field_data in kie_output.items():
        status = field_data.get("status", "not_found")
        value = field_data.get("value")
        evidence = field_data.get("evidence") or {}

        # Map status
        if status == "found":
            mapped_status = "found"
            confidence = 0.95
        elif status == "uncertain":
            mapped_status = "invalid_evidence"
            confidence = 0.5
        else:  # not_found
            mapped_status = "not_found"
            confidence = 0.0

        # Extract evidence
        evidence_element_id = evidence.get("element_id")
        page = evidence.get("page")

        # Convert value to string
        value_str = str(value) if value is not None else None

        # Track ungrounded fields
        if mapped_status == "found" and evidence_element_id is None:
            ungrounded.append(field_name)

        fields.append(
            {
                "name": field_name,
                "value": value_str,
                "confidence": confidence,
                "evidence_element_id": evidence_element_id,
                "page": page,
                "status": mapped_status,
                "grounded": evidence_element_id is not None,
            }
        )

    return {
        "fields": fields,
        "provider": provider,
        "model": model,
        "prompt_version": prompt_version,
        "ungrounded": ungrounded,
    }


def validate_extraction(raw: dict[str, Any]) -> ExtractionResult:
    """Validate and coerce raw extraction output into an ExtractionResult.

    This function accepts extraction output from any source (LLM, rule-based, etc.)
    and validates it against the Pydantic schema. It handles:

    - Confidence range validation (must be in [0, 1])
    - Status normalization (unknown statuses become "invalid_evidence")
    - Evidence requirements (found fields must have evidence_element_id)
    - Extra keys are ignored (extra="ignore")

    Parameters
    ----------
    raw:
        Raw extraction result dict. Expected shape:
        {
            "fields": [
                {
                    "name": str,
                    "value": str | None,
                    "confidence": float,
                    "evidence_element_id": str | None,
                    "page": int | None,
                    "status": str,
                    "grounded": bool (optional, defaults to True)
                }
            ],
            "provider": str,
            "model": str,
            "prompt_version": str | None,
            "ungrounded": list[str] (optional)
        }

    Returns
    -------
    ExtractionResult
        Validated extraction result.

    Raises
    ------
    pydantic.ValidationError
        If the raw data cannot be coerced into a valid ExtractionResult.
    """
    # Normalize status values
    if "fields" not in raw:
        # Let Pydantic raise ValidationError for the missing required key.
        return ExtractionResult.model_validate(raw)

    normalized_fields = []
    for field in raw["fields"]:
        field_copy = dict(field)
        status = field_copy.get("status", "not_found")

        # Map unknown statuses to invalid_evidence
        if status not in ("found", "not_found", "invalid_evidence"):
            field_copy["status"] = "invalid_evidence"

        normalized_fields.append(field_copy)

    normalized_raw = dict(raw)
    normalized_raw["fields"] = normalized_fields

    return ExtractionResult.model_validate(normalized_raw)


def extraction_to_dict(result: ExtractionResult) -> dict[str, Any]:
    """Convert an ExtractionResult to a stable JSON-serializable dict.

    This function ensures consistent serialization by:
    - Using model_dump with mode="json" for proper type conversion
    - Excluding unset optional fields
    - Maintaining field order

    Parameters
    ----------
    result:
        Validated extraction result.

    Returns
    -------
    dict
        JSON-serializable dictionary representation.
    """
    return result.model_dump(mode="json", exclude_unset=False)
