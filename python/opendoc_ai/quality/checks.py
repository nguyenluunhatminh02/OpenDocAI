"""Quality checks (Master Plan §10.2 Stage G).

A warning is not a failure. The report distinguishes succeeded /
review_required / failed.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from opendoc_ai.schemas import CanonicalDocument, Warning


@dataclass
class QualityReport:
    status: str  # succeeded | review_required | failed
    warnings: list[Warning] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)


def run_quality_checks(doc: CanonicalDocument) -> QualityReport:
    warnings: list[Warning] = list(doc.warnings)
    existing = {w.code for w in warnings}

    total_pages = len(doc.pages)
    empty_pages = 0
    low_conf = 0
    element_count = 0

    for page in doc.pages:
        if not page.elements:
            empty_pages += 1
        for el in page.elements:
            element_count += 1
            if el.confidence and el.confidence.value is not None and el.confidence.value < 0.5:
                low_conf += 1

    if total_pages == 0:
        return QualityReport(status="failed", warnings=warnings, metrics={"pages": 0})

    if empty_pages == total_pages and "EMPTY_DOCUMENT" not in existing:
        warnings.append(
            Warning(code="EMPTY_DOCUMENT", message="No elements were extracted from any page.")
        )
        return QualityReport(
            status="failed",
            warnings=warnings,
            metrics={"pages": total_pages, "elements": 0, "empty_pages": empty_pages},
        )

    review_codes = {
        "EMPTY_PAGE",
        "LOW_TEXT_COVERAGE",
        "OCR_LOW_CONFIDENCE",
        "TABLE_STRUCTURE_UNCERTAIN",
        "READING_ORDER_AMBIGUOUS",
        "DUPLICATE_TEXT_SUSPECTED",
        "GARBLED_TEXT_SUSPECTED",
    }
    review_needed = any(w.code in review_codes for w in warnings)

    return QualityReport(
        status="review_required" if review_needed else "succeeded",
        warnings=warnings,
        metrics={
            "pages": float(total_pages),
            "elements": float(element_count),
            "empty_pages": float(empty_pages),
            "low_confidence_elements": float(low_conf),
            "empty_page_ratio": round(empty_pages / total_pages, 4),
        },
    )
