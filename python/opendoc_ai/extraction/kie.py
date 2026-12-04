"""Rule-based Key Information Extraction (KIE) with verifiable evidence.

The extractor is deliberately conservative: it locates a field with a regular
expression, normalizes the matched substring, and records exactly where the
match came from (page, element id, character span). It never invents a value.
Every field result carries a status of ``found`` / ``uncertain`` / ``not_found``:

- ``found``      one unambiguous value was located and normalized;
- ``uncertain``  the value was located but normalization failed, or several
                 conflicting values were found (the caller must review);
- ``not_found``  nothing matched; ``value`` is ``None`` and ``evidence`` is
                 ``None`` -- the extractor does not fall back to a guess.

:func:`extract_fields` accepts either a plain string or anything exposing the
canonical document shape (``.pages[].elements[]`` with ``.text``, ``.id`` and
``.page_number``), so it can run directly on a
:class:`opendoc_ai.schemas.CanonicalDocument`.

Pure standard library; no optional heavy dependency is imported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from opendoc_ai.extraction.schema import (
    DEFAULT_INVOICE_SCHEMA,
    FieldSpec,
    identity,
    resolve_normalizer,
)

__all__ = [
    "STATUS_FOUND",
    "STATUS_UNCERTAIN",
    "STATUS_NOT_FOUND",
    "Block",
    "extract_fields",
    "extract_invoice_fields",
    "extract_from_document",
]

STATUS_FOUND = "found"
STATUS_UNCERTAIN = "uncertain"
STATUS_NOT_FOUND = "not_found"


@dataclass(frozen=True)
class Block:
    """A contiguous run of searchable text tied to one source element."""

    text: str
    page: int | None
    element_id: str | None


def _coerce_field_specs(
    fields: Iterable[FieldSpec] | Mapping[str, FieldSpec] | None,
) -> list[FieldSpec]:
    if fields is None:
        return list(DEFAULT_INVOICE_SCHEMA)
    if isinstance(fields, Mapping):
        specs = list(fields.values())
    else:
        specs = list(fields)
    for spec in specs:
        if not isinstance(spec, FieldSpec):
            raise TypeError(f"expected FieldSpec, got {type(spec).__name__}")
    return specs


def _blocks_from_document(source: Any) -> list[Block]:
    """Turn a canonical document (or list of pages/elements) into blocks."""
    pages = getattr(source, "pages", None)
    if pages is not None:
        blocks: list[Block] = []
        for page in pages:
            page_number = getattr(page, "page_number", None)
            for element in getattr(page, "elements", []) or []:
                text = getattr(element, "text", "") or ""
                if text.strip():
                    blocks.append(
                        Block(text=text, page=page_number, element_id=getattr(element, "id", None))
                    )
        return blocks

    blocks = []
    for item in source:
        if isinstance(item, dict):
            text = str(item.get("text", "") or "")
            if text.strip():
                blocks.append(
                    Block(
                        text=text,
                        page=item.get("page") or item.get("page_number"),
                        element_id=item.get("element_id") or item.get("id"),
                    )
                )
            continue
        elements = getattr(item, "elements", None)
        if elements is not None:  # a Page object
            page_number = getattr(item, "page_number", None)
            for element in elements:
                text = getattr(element, "text", "") or ""
                if text.strip():
                    blocks.append(
                        Block(
                            text=text,
                            page=page_number,
                            element_id=getattr(element, "id", None),
                        )
                    )
            continue
        text = getattr(item, "text", "") or ""
        if text.strip():  # an Element object
            provenance = getattr(item, "provenance", None)
            blocks.append(
                Block(
                    text=text,
                    page=getattr(provenance, "page_number", None),
                    element_id=getattr(item, "id", None),
                )
            )
    return blocks


def _as_blocks(source: Any) -> list[Block]:
    if isinstance(source, str):
        return [Block(text=source, page=1, element_id=None)] if source.strip() else []
    if source is None:
        return []
    if isinstance(source, (list, tuple)):
        return _blocks_from_document(source)
    return _blocks_from_document(source)


def _join_blocks(blocks: list[Block]) -> tuple[str, list[tuple[int, int, Block]]]:
    """Concatenate blocks with newlines and record each block's span."""
    parts: list[str] = []
    spans: list[tuple[int, int, Block]] = []
    cursor = 0
    for block in blocks:
        if parts:
            parts.append("\n")
            cursor += 1
        start = cursor
        parts.append(block.text)
        cursor += len(block.text)
        spans.append((start, cursor, block))
    return "".join(parts), spans


def _block_for(spans: list[tuple[int, int, Block]], position: int) -> Block | None:
    for start, end, block in spans:
        if start <= position <= end:
            return block
    return None


def _value_group(match: re.Match[str]) -> tuple[str, int, int]:
    """Return (raw, span_start, span_end) for a match's value group."""
    if "value" in match.re.groupindex:
        start, end = match.span("value")
    elif match.re.groups >= 1 and match.group(1) is not None:
        start, end = match.span(1)
    else:
        start, end = match.span(0)
    if start < 0 or end < 0:  # pragma: no cover - defensive
        start, end = match.span(0)
    return match.string[start:end], start, end


def _evidence(
    spans: list[tuple[int, int, Block]], start: int, end: int
) -> dict[str, Any]:
    block = _block_for(spans, start)
    if block is None:
        return {
            "page": None,
            "element_id": None,
            "char_span": {"start": start, "end": end},
        }
    return {
        "page": block.page,
        "element_id": block.element_id,
        "char_span": {"start": start, "end": end},
    }


def _not_found(name: str, required: bool) -> dict[str, Any]:
    return {
        "field": name,
        "status": STATUS_NOT_FOUND,
        "value": None,
        "raw": None,
        "evidence": None,
        "required": required,
    }


def _extract_one(
    spec: FieldSpec, text: str, spans: list[tuple[int, int, Block]]
) -> dict[str, Any]:
    normalizer = resolve_normalizer(spec)
    pattern = re.compile(spec.pattern, re.MULTILINE | re.IGNORECASE)

    found: list[dict[str, Any]] = []
    for match in pattern.finditer(text):
        raw, start, end = _value_group(match)
        raw = raw.strip()
        if not raw:
            continue
        status = STATUS_FOUND
        value: Any = None
        try:
            value = normalizer(raw)
        except Exception:  # a bad normalizer must not fabricate a value
            status = STATUS_UNCERTAIN
        found.append(
            {
                "raw": raw,
                "value": value,
                "status": status,
                "evidence": _evidence(spans, start, end),
            }
        )

    if not found:
        return _not_found(spec.name, spec.required)

    successful = [item for item in found if item["status"] == STATUS_FOUND]
    candidates: list[Any] = []
    for item in successful:
        try:
            already = any(item["value"] == existing for existing in candidates)
        except Exception:  # pragma: no cover - exotic equality
            already = False
        if not already:
            candidates.append(item["value"])

    if not successful:
        first = found[0]
        return {
            "field": spec.name,
            "status": STATUS_UNCERTAIN,
            "value": None,
            "raw": first["raw"],
            "evidence": first["evidence"],
            "required": spec.required,
            "reason": "normalization_failed",
        }

    if len(candidates) > 1:
        first = successful[0]
        return {
            "field": spec.name,
            "status": STATUS_UNCERTAIN,
            "value": None,
            "raw": first["raw"],
            "evidence": first["evidence"],
            "required": spec.required,
            "reason": "conflicting_values",
            "candidates": candidates,
        }

    first = successful[0]
    return {
        "field": spec.name,
        "status": STATUS_FOUND,
        "value": first["value"],
        "raw": first["raw"],
        "evidence": first["evidence"],
        "required": spec.required,
    }


def extract_fields(
    text: Any,
    fields: Iterable[FieldSpec] | Mapping[str, FieldSpec] | None = None,
) -> dict[str, dict[str, Any]]:
    """Extract ``fields`` from ``text`` with evidence, never guessing.

    Parameters
    ----------
    text:
        A plain string or a canonical document / list of pages / list of
        elements (anything with ``.text``, ``.id`` and ``.page_number``).
    fields:
        Iterable or mapping of :class:`FieldSpec`. Defaults to the built-in
        invoice schema from :mod:`opendoc_ai.extraction.schema`.

    Returns
    -------
    dict
        ``name -> {field, status, value, raw, evidence, required}`` where
        ``evidence`` is ``{page, element_id, char_span}`` or ``None``.
    """
    specs = _coerce_field_specs(fields)
    blocks = _as_blocks(text)
    if not blocks:
        return {spec.name: _not_found(spec.name, spec.required) for spec in specs}

    combined, spans = _join_blocks(blocks)
    return {spec.name: _extract_one(spec, combined, spans) for spec in specs}


def extract_invoice_fields(text: Any) -> dict[str, dict[str, Any]]:
    """Convenience wrapper using the default invoice schema."""
    return extract_fields(text, DEFAULT_INVOICE_SCHEMA)


def extract_from_document(document: Any) -> dict[str, dict[str, Any]]:
    """Extract invoice fields from a canonical document with real evidence."""
    return extract_fields(document, DEFAULT_INVOICE_SCHEMA)


# Re-exported for callers that build custom schemas.
_ = identity
