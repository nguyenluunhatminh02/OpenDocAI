"""Generate golden files for regression testing.

Usage:
  python tests/make_golden.py --update

CI guard: refuses to run when CI=true is set.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pymupdf

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
GOLDEN = HERE / "golden"

sys.path.insert(0, str(HERE.parent / "python"))

from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.export.json_export import to_json_str
from opendoc_ai.export.markdown import to_markdown
from opendoc_ai.export.text import canonical_to_text


def _ensure_fixtures() -> None:
    """Create multi-page and table fixtures if missing."""
    FIXTURES.mkdir(parents=True, exist_ok=True)

    multi = FIXTURES / "multi_page.pdf"
    if not multi.exists():
        doc = pymupdf.open()
        p1 = doc.new_page(width=400, height=500)
        p1.insert_text((30, 50), "Page One Title", fontsize=14)
        p1.insert_text((30, 80), "First page content here.", fontsize=11)
        p2 = doc.new_page(width=400, height=500)
        p2.insert_text((30, 50), "Page Two Title", fontsize=14)
        p2.insert_text((30, 80), "Second page body text.", fontsize=11)
        p3 = doc.new_page(width=400, height=500)
        p3.insert_text((30, 50), "Final Page", fontsize=14)
        doc.save(multi)

    table = FIXTURES / "table.pdf"
    if not table.exists():
        doc = pymupdf.open()
        p = doc.new_page(width=500, height=600)
        p.insert_text((40, 50), "Data Table Example", fontsize=14)
        p.insert_text((40, 100), "Name", fontsize=11)
        p.insert_text((150, 100), "Age", fontsize=11)
        p.insert_text((250, 100), "City", fontsize=11)
        p.insert_text((40, 130), "Alice", fontsize=11)
        p.insert_text((150, 130), "30", fontsize=11)
        p.insert_text((250, 130), "Hanoi", fontsize=11)
        p.insert_text((40, 160), "Bob", fontsize=11)
        p.insert_text((150, 160), "25", fontsize=11)
        p.insert_text((250, 160), "HCMC", fontsize=11)
        doc.save(table)


def _normalize(doc_dict: dict) -> dict:
    """Strip dynamic fields for stable comparison."""
    doc_dict = json.loads(json.dumps(doc_dict))
    if "processing" in doc_dict:
        doc_dict["processing"].pop("processing_run_id", None)
        doc_dict["processing"].pop("started_at", None)
        doc_dict["processing"].pop("completed_at", None)
    if "document" in doc_dict:
        doc_dict["document"].pop("id", None)
    return doc_dict


def _generate(pdf_path: Path) -> dict:
    """Process PDF and return normalized canonical dict + exports."""
    engine = NativePdfEngine()
    doc = engine.process(
        pdf_path,
        document_id="golden_doc",
        processing_run_id="golden_run",
    )
    canonical_json = json.loads(to_json_str(doc))
    normalized = _normalize(canonical_json)
    return {
        "source": pdf_path.name,
        "canonical": normalized,
        "text": canonical_to_text(doc),
        "markdown": to_markdown(doc),
    }


def main() -> int:
    if "--update" not in sys.argv:
        print("Usage: python tests/make_golden.py --update")
        return 0

    if os.environ.get("CI", "").lower() == "true":
        print("ERROR: --update is forbidden in CI", file=sys.stderr)
        return 1

    _ensure_fixtures()
    GOLDEN.mkdir(parents=True, exist_ok=True)

    pdfs = sorted(FIXTURES.glob("*.pdf"))
    if not pdfs:
        print("No PDFs found in", FIXTURES)
        return 1

    for pdf in pdfs:
        print(f"Processing {pdf.name}...")
        result = _generate(pdf)
        out = GOLDEN / f"{pdf.stem}.golden.json"
        out.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"  -> {out.name}")

    print(f"\nGenerated {len(pdfs)} golden files in {GOLDEN}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
