"""Rule-based document classification (Phase 3.4).

Pure, offline heuristics: keyword/regex scores in Vietnamese *and* English
plus light layout signals (table density, signature lines). No network calls
happen on the rules path.

The optional LLM path (:func:`classify_with_llm`) is a stub that refuses to
run unless a client *and* ``OPENDOC_LLM_PROVIDER`` are configured; it is never
invoked by :func:`classify_document`.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable

__all__ = [
    "Classification",
    "DOC_TYPES",
    "classify_document",
    "classify_with_llm",
    "persist_classification",
]

DOC_TYPES: tuple[str, ...] = (
    "invoice",
    "receipt",
    "contract",
    "report",
    "form",
    "id_card",
    "other",
)

# Score that saturates confidence at 1.0 (clipped normalized score).
_SATURATION = 2.0
# Tie confidence ceiling — deliberately low so ambiguous docs read as uncertain.
_TIE_CONFIDENCE_CAP = 0.35

# Element types that signal a tabular (line-item) layout.
_TABLE_TYPES = frozenset({"table", "table_row", "table_cell"})

# Signature cues (matched against diacritic-stripped, casefolded text).
_SIGNATURE_RE = re.compile(
    r"\b(?:chu ky|ky ten|signature|signed by|authorized signature)\b"
)

# Keyword rules: (compiled pattern, weight). Patterns run against normalized
# text (NFD-stripped, đ→d, casefolded, whitespace-collapsed), so "hóa đơn"
# and "hoa don" hit the same rule.
_RULES: dict[str, tuple[tuple[re.Pattern[str], float], ...]] = {
    "invoice": (
        (re.compile(r"\bhoa don\b"), 1.2),
        (re.compile(r"\binvoice\b"), 1.2),
        (re.compile(r"\bgtgt\b"), 0.6),
        (re.compile(r"\bvat\b"), 0.6),
        (re.compile(r"\bmst\b|\bma so thue\b"), 0.5),
        (re.compile(r"\bbilling\b|\bbill to\b"), 0.5),
    ),
    "receipt": (
        (re.compile(r"\bbien lai\b"), 1.2),
        (re.compile(r"\breceipt\b"), 1.2),
        (re.compile(r"\bphieu thu\b"), 1.0),
        (re.compile(r"\bcashier\b"), 0.5),
    ),
    "contract": (
        (re.compile(r"\bhop dong\b"), 1.2),
        (re.compile(r"\bcontract\b"), 1.2),
        (re.compile(r"\bagreement\b"), 1.0),
        (re.compile(r"\bterms and conditions\b"), 0.8),
        (re.compile(r"\bdieu khoan\b"), 0.6),
    ),
    "report": (
        (re.compile(r"\bbao cao\b"), 1.2),
        (re.compile(r"\breport\b"), 1.0),
        (re.compile(r"\bthong ke\b|\bstatistic"), 0.5),
    ),
    "form": (
        (re.compile(r"\bdon dang ky\b"), 1.2),
        (re.compile(r"\bbieu mau\b"), 1.2),
        (re.compile(r"\bform\b"), 1.0),
        (re.compile(r"\bphieu dang ky\b"), 1.0),
        (re.compile(r"\bmau don\b"), 0.8),
    ),
    "id_card": (
        (re.compile(r"\bcmnd\b"), 1.2),
        (re.compile(r"\bcccc\b|\bcccd\b"), 1.2),
        (re.compile(r"\bcan cuoc\b"), 1.2),
        (re.compile(r"\bidentity card\b|\bid card\b"), 1.2),
        (re.compile(r"\bpassport\b"), 1.1),
        (re.compile(r"\bho chieu\b"), 1.1),
        (re.compile(r"\bgiay to tuy than\b"), 1.0),
    ),
}


@dataclass
class Classification:
    """Result of a document classification pass."""

    doc_type: str
    confidence: float
    method: str = "rules"
    evidence: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        # Always clip into [0, 1] regardless of caller.
        self.confidence = min(1.0, max(0.0, float(self.confidence)))
        if self.doc_type not in DOC_TYPES:
            self.doc_type = "other"


def _normalize(text: str) -> str:
    """NFD-strip diacritics, fold đ→d, casefold, collapse whitespace.

    Makes "hóa đơn" == "hoa don" and "đăng ký" == "dang ky" so the same
    regex rules fire on accented and unaccented Vietnamese alike.
    """

    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("đ", "d").replace("Đ", "D")
    text = re.sub(r"\s+", " ", text)
    return text.casefold().strip()


def _element_type(el: Any) -> str:
    if isinstance(el, dict):
        value = el.get("type", "")
    else:
        value = getattr(el, "type", "")
    return str(getattr(value, "value", value) or "").lower()


def _element_text(el: Any) -> str:
    if isinstance(el, dict):
        return str(el.get("text") or "")
    return str(getattr(el, "text", "") or "")


def _layout_scores(elements: Iterable[Any]) -> tuple[dict[str, float], list[str]]:
    """Derive small score bonuses from table density and signature lines."""

    elems = list(elements)
    scores: dict[str, float] = {}
    evidence: list[str] = []
    if not elems:
        return scores, evidence

    table_count = sum(1 for el in elems if _element_type(el) in _TABLE_TYPES)
    density = table_count / len(elems)
    if table_count and density >= 0.3:
        # Line-item tables are typical of invoices/forms; mild boost only.
        scores["invoice"] = scores.get("invoice", 0.0) + 0.5
        scores["form"] = scores.get("form", 0.0) + 0.3
        evidence.append(
            f"layout: table density {density:.2f} ({table_count}/{len(elems)})"
        )

    joined = _normalize(" ".join(_element_text(el) for el in elems))
    if _SIGNATURE_RE.search(joined):
        scores["contract"] = scores.get("contract", 0.0) + 0.6
        scores["form"] = scores.get("form", 0.0) + 0.3
        scores["id_card"] = scores.get("id_card", 0.0) + 0.2
        evidence.append("layout: signature line detected")

    return scores, evidence


def classify_document(text: str, elements: list | None = None) -> Classification:
    """Classify a document from its text and (optional) layout elements.

    Returns a :class:`Classification` with ``method="rules"``. Confidence is
    the winning score normalized by :data:`_SATURATION` and clipped to
    ``[0, 1]``. Exact ties between distinct types fall back to ``other`` with
    a low confidence; no signals at all also yields ``other`` at 0.0.
    """

    normalized = _normalize(text or "")
    scores: dict[str, float] = {doc_type: 0.0 for doc_type in DOC_TYPES}
    evidence: list[str] = []

    for doc_type, rules in _RULES.items():
        for pattern, weight in rules:
            match = pattern.search(normalized)
            if match:
                scores[doc_type] += weight
                evidence.append(f"{doc_type}: matched '{match.group(0)}' (+{weight})")

    layout_scores, layout_evidence = _layout_scores(elements or [])
    evidence.extend(layout_evidence)
    for doc_type, bonus in layout_scores.items():
        scores[doc_type] = scores.get(doc_type, 0.0) + bonus

    top_score = max(scores.values())
    if top_score <= 0.0:
        return Classification(
            doc_type="other",
            confidence=0.0,
            method="rules",
            evidence=["no keyword or layout signals matched"],
        )

    winners = [
        doc_type
        for doc_type, score in scores.items()
        if abs(score - top_score) < 1e-9
    ]
    if len(winners) > 1:
        # Ambiguous: report ``other`` with low confidence rather than guessing.
        tie_confidence = min(_TIE_CONFIDENCE_CAP, top_score * 0.25)
        evidence.append(f"tie between {', '.join(sorted(winners))}")
        return Classification(
            doc_type="other",
            confidence=tie_confidence,
            method="rules",
            evidence=evidence,
        )

    confidence = min(1.0, top_score / _SATURATION)
    return Classification(
        doc_type=winners[0],
        confidence=confidence,
        method="rules",
        evidence=evidence,
    )


def classify_with_llm(client: Any, text: str) -> Classification | None:
    """Optional LLM classification stub (never called from the rules path).

    Raises a clear error when ``client`` is ``None`` or when
    ``OPENDOC_LLM_PROVIDER`` is unset, so no network traffic can happen by
    default. The actual request implementation is left for a later phase.
    """

    if client is None:
        raise ValueError(
            "classify_with_llm: client is required; set OPENDOC_LLM_PROVIDER "
            "to enable LLM classification (rules path needs no client)"
        )

    from opendoc_ai.config import get_settings

    if not get_settings().llm_provider:
        raise RuntimeError(
            "LLM classification disabled: OPENDOC_LLM_PROVIDER is not set"
        )

    # Stub: provider configured but no request implementation yet.
    raise NotImplementedError(
        "classify_with_llm: LLM classification request is not implemented yet"
    )


def persist_classification(
    session: Any,
    document_id: str,
    run_id: str | None,
    workspace_id: str | None,
    result: Classification,
) -> str | None:
    """Write ``result`` into ``document_classifications``.

    ``workspace_id`` is part of the workspace-scoped API contract; the row is
    linked to the workspace through ``document_id`` (the model has no direct
    workspace column). Returns the new row id, or ``None`` when the table is
    missing (e.g. before Phase 3 migrations ran) — never raises for that case.
    """

    from sqlalchemy import inspect
    from sqlalchemy.exc import OperationalError, ProgrammingError

    from opendoc_ai.db.models import DocumentClassification

    bind = getattr(session, "bind", None)
    if bind is not None:
        try:
            table_names = inspect(bind).get_table_names()
        except Exception:  # pragma: no cover - dialect/inspection failures
            table_names = []
        if table_names and "document_classifications" not in table_names:
            return None

    row = DocumentClassification(
        document_id=document_id,
        run_id=run_id,
        doc_type=result.doc_type,
        confidence=result.confidence,
        method=result.method,
        evidence_json=json.dumps(result.evidence, ensure_ascii=False),
    )
    session.add(row)
    try:
        session.flush()
    except (OperationalError, ProgrammingError):
        # Table disappeared between the check and the insert — degrade quietly.
        return None
    return str(row.id)
