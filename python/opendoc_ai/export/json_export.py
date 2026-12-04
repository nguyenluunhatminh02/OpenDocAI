"""Canonical JSON export helpers."""

from __future__ import annotations

import json

from opendoc_ai.schemas import CanonicalDocument


def to_json_bytes(doc: CanonicalDocument) -> bytes:
    return doc.model_dump_json(indent=2).encode("utf-8")


def to_json_str(doc: CanonicalDocument) -> str:
    return doc.model_dump_json(indent=2)


def from_json(raw: str | bytes) -> CanonicalDocument:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    return CanonicalDocument.model_validate(json.loads(raw))
