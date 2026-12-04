"""Golden-file regression tests for NativePdfEngine + exports.

Compares normalized canonical JSON against reviewed baselines in tests/golden/.
Dynamic fields (timestamps, run IDs) are stripped before comparison.
Diff covers: elements, text, reading-order, bbox, warnings.

Master Plan §18.2.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.export.json_export import to_json_str
from opendoc_ai.export.markdown import to_markdown
from opendoc_ai.export.text import canonical_to_text

HERE = Path(__file__).parent
FIXTURES = HERE / "fixtures"
GOLDEN = HERE / "golden"

REQUIRED_FIXTURES = ["simple.pdf", "multi_page.pdf", "table.pdf"]
ALL_PDFS = sorted(p.name for p in FIXTURES.glob("*.pdf"))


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


def _load_golden(name: str) -> dict:
    path = GOLDEN / f"{name}.golden.json"
    if not path.is_file():
        pytest.skip(f"missing golden file: {path} (run: python tests/make_golden.py --update)")
    return json.loads(path.read_text(encoding="utf-8"))


def _process(pdf_path: Path) -> dict:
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


def _diff_elements(actual: list, expected: list, label: str) -> list[str]:
    """Compare element lists and return human-readable diff lines."""
    diffs = []
    if len(actual) != len(expected):
        diffs.append(f"{label}: element count {len(actual)} != {len(expected)}")
    a_ids = {e.get("id") for e in actual}
    e_ids = {e.get("id") for e in expected}
    for missing in sorted(e_ids - a_ids):
        diffs.append(f"{label}: missing element {missing}")
    for extra in sorted(a_ids - e_ids):
        diffs.append(f"{label}: extra element {extra}")

    for i, (a, e) in enumerate(zip(actual, expected)):
        if a.get("text") != e.get("text"):
            diffs.append(f"{label}[{i}].text: {a.get('text')!r} != {e.get('text')!r}")
        if a.get("reading_order") != e.get("reading_order"):
            diffs.append(f"{label}[{i}].reading_order: {a.get('reading_order')} != {e.get('reading_order')}")
        if a.get("type") != e.get("type"):
            diffs.append(f"{label}[{i}].type: {a.get('type')} != {e.get('type')}")
        a_bbox = a.get("bbox", {})
        e_bbox = e.get("bbox", {})
        for k in ("x0", "y0", "x1", "y1"):
            av = a_bbox.get(k)
            ev = e_bbox.get(k)
            if av is not None and ev is not None:
                if abs(av - ev) > 1e-6:
                    diffs.append(f"{label}[{i}].bbox.{k}: {av} != {ev}")
    return diffs


def _diff_pages(actual_pages: list, expected_pages: list) -> list[str]:
    diffs = []
    if len(actual_pages) != len(expected_pages):
        diffs.append(f"page count: {len(actual_pages)} != {len(expected_pages)}")
        return diffs

    for i, (ap, ep) in enumerate(zip(actual_pages, expected_pages)):
        label = f"pages[{i}]"
        if ap.get("page_number") != ep.get("page_number"):
            diffs.append(f"{label}.page_number: {ap.get('page_number')} != {ep.get('page_number')}")
        if abs(ap.get("width", 0) - ep.get("width", 0)) > 1e-3:
            diffs.append(f"{label}.width: {ap.get('width')} != {ep.get('width')}")
        if abs(ap.get("height", 0) - ep.get("height", 0)) > 1e-3:
            diffs.append(f"{label}.height: {ap.get('height')} != {ep.get('height')}")
        diffs.extend(_diff_elements(
            ap.get("elements", []),
            ep.get("elements", []),
            f"{label}.elements",
        ))
    return diffs


def _diff_warnings(actual: list, expected: list) -> list[str]:
    diffs = []
    if len(actual) != len(expected):
        diffs.append(f"warnings count: {len(actual)} != {len(expected)}")
        return diffs
    for i, (a, e) in enumerate(zip(actual, expected)):
        if a.get("code") != e.get("code"):
            diffs.append(f"warnings[{i}].code: {a.get('code')} != {e.get('code')}")
        if a.get("page_number") != e.get("page_number"):
            diffs.append(f"warnings[{i}].page_number: {a.get('page_number')} != {e.get('page_number')}")
        if a.get("message") != e.get("message"):
            diffs.append(f"warnings[{i}].message: {a.get('message')!r} != {e.get('message')!r}")
    return diffs


def _diff_canonical(actual: dict, expected: dict) -> list[str]:
    """Full structural diff of normalized canonical documents."""
    diffs = []

    if actual.get("schema_version") != expected.get("schema_version"):
        diffs.append(f"schema_version: {actual.get('schema_version')} != {expected.get('schema_version')}")

    a_doc = actual.get("document", {})
    e_doc = expected.get("document", {})
    if a_doc.get("sha256") != e_doc.get("sha256"):
        diffs.append(f"document.sha256: {a_doc.get('sha256')} != {e_doc.get('sha256')}")
    if a_doc.get("page_count") != e_doc.get("page_count"):
        diffs.append(f"document.page_count: {a_doc.get('page_count')} != {e_doc.get('page_count')}")
    if a_doc.get("languages") != e_doc.get("languages"):
        diffs.append(f"document.languages: {a_doc.get('languages')} != {e_doc.get('languages')}")

    a_proc = actual.get("processing", {})
    e_proc = expected.get("processing", {})
    if a_proc.get("engine") != e_proc.get("engine"):
        diffs.append(f"processing.engine: {a_proc.get('engine')} != {e_proc.get('engine')}")
    if a_proc.get("engine_version") != e_proc.get("engine_version"):
        diffs.append(f"processing.engine_version: {a_proc.get('engine_version')} != {e_proc.get('engine_version')}")

    diffs.extend(_diff_pages(actual.get("pages", []), expected.get("pages", [])))
    diffs.extend(_diff_warnings(actual.get("warnings", []), expected.get("warnings", [])))

    return diffs


class TestGoldenFixturesPresent:
    def test_required_fixtures_exist(self):
        missing = [f for f in REQUIRED_FIXTURES if not (FIXTURES / f).is_file()]
        assert not missing, f"missing required fixtures: {missing}"

    def test_golden_directory_exists(self):
        assert GOLDEN.is_dir(), f"golden dir missing: {GOLDEN} (run: python tests/make_golden.py --update)"


@pytest.mark.parametrize("pdf_name", ALL_PDFS)
class TestGoldenRegression:
    def test_canonical_matches_golden(self, pdf_name):
        pdf_path = FIXTURES / pdf_name
        if not pdf_path.is_file():
            pytest.skip(f"fixture not found: {pdf_path}")

        golden = _load_golden(pdf_path.stem)
        actual = _process(pdf_path)

        diffs = _diff_canonical(actual["canonical"], golden["canonical"])
        if diffs:
            msg = "\n".join(diffs[:50])
            pytest.fail(f"golden regression for {pdf_name}:\n{msg}")

    def test_text_export_matches_golden(self, pdf_name):
        pdf_path = FIXTURES / pdf_name
        if not pdf_path.is_file():
            pytest.skip(f"fixture not found: {pdf_path}")

        golden = _load_golden(pdf_path.stem)
        actual = _process(pdf_path)

        assert actual["text"] == golden["text"], (
            f"text export differs for {pdf_name}"
        )

    def test_markdown_export_matches_golden(self, pdf_name):
        pdf_path = FIXTURES / pdf_name
        if not pdf_path.is_file():
            pytest.skip(f"fixture not found: {pdf_path}")

        golden = _load_golden(pdf_path.stem)
        actual = _process(pdf_path)

        assert actual["markdown"] == golden["markdown"], (
            f"markdown export differs for {pdf_name}"
        )


class TestGoldenNormalize:
    def test_normalize_strips_dynamic_fields(self):
        sample = {
            "processing": {
                "processing_run_id": "run_abc",
                "started_at": "2026-01-01T00:00:00Z",
                "completed_at": "2026-01-01T00:01:00Z",
                "engine": "native-pdf",
            },
            "document": {"id": "doc_123", "sha256": "abc"},
        }
        result = _normalize(sample)
        assert "processing_run_id" not in result["processing"]
        assert "started_at" not in result["processing"]
        assert "completed_at" not in result["processing"]
        assert "id" not in result["document"]
        assert result["processing"]["engine"] == "native-pdf"
        assert result["document"]["sha256"] == "abc"


class TestMakeGoldenGuard:
    def test_ci_guard_blocks_update(self, monkeypatch):
        """make_golden.py --update must refuse to run when CI=true."""
        monkeypatch.setenv("CI", "true")
        result = subprocess.run(
            [sys.executable, str(HERE / "make_golden.py"), "--update"],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "forbidden in ci" in result.stderr.lower() or "forbidden in ci" in result.stdout.lower()
