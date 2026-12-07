"""Document classification package (Phase 3.4).

Rule-based, offline-by-default classification of documents into a fixed set
of types (invoice, receipt, contract, report, form, id_card, other).
"""

from opendoc_ai.classify.document_class import (
    DOC_TYPES,
    Classification,
    classify_document,
    classify_with_llm,
    persist_classification,
)

__all__ = [
    "DOC_TYPES",
    "Classification",
    "classify_document",
    "classify_with_llm",
    "persist_classification",
]
