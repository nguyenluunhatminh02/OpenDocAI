"""Golden canonical-JSON structure regression for NativePdfEngine.

Runs ``NativePdfEngine`` over ``tests/fixtures/simple.pdf`` and
``rotated90.pdf``, normalizes volatile fields (document/run ids and
timestamps; ``sha256`` is deliberately kept), and diffs document structure —
element type, reading order, text, and bbox rounded to 3 decimals — against
the goldens in ``tests/golden/*.json``.

Golden files are written ONLY when ``OPENDOC_UPDATE_GOLDEN=1`` is set::

    OPENDOC_UPDATE_GOLDEN=1 python -m pytest tests/test_golden_regression.py -q

Without that flag a missing golden fails with regeneration instructions, and
any structural drift fails with a readable field-by-field diff.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

import pytest

from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.export.json_export import to_json_str
from opendoc_ai.export.markdown import to_markdown
from opendoc_ai.export.text import canonical_to_text

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
GOLDEN = HERE / "golden"

UPDATE_ENV = "OPENDOC_UPDATE_GOLDEN"
TARGET_PDFS = ("simple.pdf", "rotated90.pdf")
BBOX_DECIMALS = 3
VOLATILE_PROCESSING_KEYS = ("processing_run_id", "started_at", "completed_at")
MAX_DIFF_LINES = 40


class GoldenMissingError(RuntimeError):
    """Raised when a golden file is absent and updates are not enabled."""


def _updates_enabled() -> bool:
    return os.environ.get(UPDATE_ENV, "").strip().lower() in {"1", "true", "yes"}


def _normalize(canonical: dict) -> dict:
    """Strip volatile ids/timestamps; ``sha256`` and the rest are kept."""
    data = copy.deepcopy(canonical)
    document = data.get("document")
    if isinstance(document, dict):
        document.pop("id", None)
    processing = data.get("processing")
    if isinstance(processing, dict):
        for key in VOLATILE_PROCESSING_KEYS:
            processing.pop(key, None)
    return data


def _round_bbox_value(value) -> float | None:
    if not isinstance(value, (int, float)):
        return None
    return round(float(value), BBOX_DECIMALS)


def _run_native(pdf_path: Path) -> dict:
    """Process a fixture with NativePdfEngine; return a golden-shaped payload."""
    engine = NativePdfEngine()
    doc = engine.process(
        pdf_path,
        document_id="golden_doc",
        processing_run_id="golden_run",
    )
    canonical = json.loads(to_json_str(doc))
    return {
        "source": pdf_path.name,
        "canonical": _normalize(canonical),
        "text": canonical_to_text(doc),
        "markdown": to_markdown(doc),
    }


def _missing_golden_message(golden_path: Path) -> str:
    return (
        f"missing golden file: {golden_path}\n"
        f"Regenerate goldens with: "
        f"{UPDATE_ENV}=1 python -m pytest tests/test_golden_regression.py -q"
    )


def _load_golden(golden_path: Path, produce) -> dict:
    """Load a golden file, writing it first when ``{UPDATE_ENV}=1``.

    Writing happens ONLY when the env var is enabled; otherwise a missing
    golden raises :class:`GoldenMissingError` with regeneration instructions.
    """
    if _updates_enabled():
        payload = produce()
        golden_path.parent.mkdir(parents=True, exist_ok=True)
        golden_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return payload
    if not golden_path.is_file():
        raise GoldenMissingError(_missing_golden_message(golden_path))
    return json.loads(golden_path.read_text(encoding="utf-8"))


def _diff_structure(actual: dict, expected: dict) -> list[str]:
    """Structural diff of two normalized canonical docs (readable lines).

    Compared: schema version, document metadata (sha256 kept), processing
    engine fields, page geometry, element type / reading order / text, and
    bbox coordinates rounded to 3 decimals. Warnings (code, page, message)
    are compared as well.
    """
    diffs: list[str] = []

    if actual.get("schema_version") != expected.get("schema_version"):
        diffs.append(
            f"schema_version: {actual.get('schema_version')!r}"
            f" != {expected.get('schema_version')!r}"
        )

    a_doc = actual.get("document") or {}
    e_doc = expected.get("document") or {}
    for key in ("source_name", "mime_type", "sha256", "page_count", "languages"):
        if a_doc.get(key) != e_doc.get(key):
            diffs.append(
                f"document.{key}: {a_doc.get(key)!r} != {e_doc.get(key)!r}"
            )

    a_proc = actual.get("processing") or {}
    e_proc = expected.get("processing") or {}
    for key in ("engine", "engine_version", "pipeline_profile"):
        if a_proc.get(key) != e_proc.get(key):
            diffs.append(
                f"processing.{key}: {a_proc.get(key)!r} != {e_proc.get(key)!r}"
            )

    a_pages = actual.get("pages") or []
    e_pages = expected.get("pages") or []
    if len(a_pages) != len(e_pages):
        diffs.append(f"page count: {len(a_pages)} != {len(e_pages)}")

    for index, (a_page, e_page) in enumerate(zip(a_pages, e_pages)):
        label = f"pages[{index}]"
        if a_page.get("page_number") != e_page.get("page_number"):
            diffs.append(
                f"{label}.page_number:"
                f" {a_page.get('page_number')!r} != {e_page.get('page_number')!r}"
            )
        for key in ("width", "height"):
            av = _round_bbox_value(a_page.get(key))
            ev = _round_bbox_value(e_page.get(key))
            if av is not None and ev is not None and av != ev:
                diffs.append(f"{label}.{key}: {a_page.get(key)} != {e_page.get(key)}")
        if a_page.get("applied_rotation_deg") != e_page.get("applied_rotation_deg"):
            diffs.append(
                f"{label}.applied_rotation_deg:"
                f" {a_page.get('applied_rotation_deg')!r}"
                f" != {e_page.get('applied_rotation_deg')!r}"
            )

        a_elements = a_page.get("elements") or []
        e_elements = e_page.get("elements") or []
        if len(a_elements) != len(e_elements):
            diffs.append(
                f"{label}.elements: count {len(a_elements)} != {len(e_elements)}"
            )

        for e_index, (a_el, e_el) in enumerate(zip(a_elements, e_elements)):
            e_label = f"{label}.elements[{e_index}]"
            if a_el.get("type") != e_el.get("type"):
                diffs.append(
                    f"{e_label}.type: {a_el.get('type')!r} != {e_el.get('type')!r}"
                )
            if a_el.get("reading_order") != e_el.get("reading_order"):
                diffs.append(
                    f"{e_label}.reading_order:"
                    f" {a_el.get('reading_order')!r} != {e_el.get('reading_order')!r}"
                )
            if a_el.get("text") != e_el.get("text"):
                diffs.append(
                    f"{e_label}.text: {a_el.get('text')!r} != {e_el.get('text')!r}"
                )
            a_bbox = a_el.get("bbox") or {}
            e_bbox = e_el.get("bbox") or {}
            for key in ("x0", "y0", "x1", "y1"):
                av = _round_bbox_value(a_bbox.get(key))
                ev = _round_bbox_value(e_bbox.get(key))
                if av == ev:
                    continue
                diffs.append(f"{e_label}.bbox.{key}: {a_bbox.get(key)} != {e_bbox.get(key)}")

    a_warnings = actual.get("warnings") or []
    e_warnings = expected.get("warnings") or []
    if len(a_warnings) != len(e_warnings):
        diffs.append(f"warnings: count {len(a_warnings)} != {len(e_warnings)}")
    for index, (a_warn, e_warn) in enumerate(zip(a_warnings, e_warnings)):
        for key in ("code", "page_number", "message"):
            if a_warn.get(key) != e_warn.get(key):
                diffs.append(
                    f"warnings[{index}].{key}:"
                    f" {a_warn.get(key)!r} != {e_warn.get(key)!r}"
                )

    return diffs


def _fail_with_diffs(pdf_name: str, golden_path: Path, diffs: list[str]) -> None:
    shown = "\n".join(f"  - {line}" for line in diffs[:MAX_DIFF_LINES])
    extra = len(diffs) - MAX_DIFF_LINES
    suffix = f"\n  ... and {extra} more difference(s)" if extra > 0 else ""
    pytest.fail(
        f"golden structure drift for {pdf_name} (actual vs {golden_path.name}):\n"
        f"{shown}{suffix}\n"
        f"If this change is intentional, regenerate goldens with: "
        f"{UPDATE_ENV}=1 python -m pytest tests/test_golden_regression.py -q"
    )


@pytest.mark.parametrize("pdf_name", TARGET_PDFS)
class TestGoldenStructureRegression:
    """Structure must match tests/golden/<stem>.golden.json for both fixtures."""

    def test_structure_matches_golden(self, pdf_name: str) -> None:
        pdf_path = FIXTURES / pdf_name
        if not pdf_path.is_file():
            pytest.skip(f"fixture not found: {pdf_path}")

        golden_path = GOLDEN / f"{pdf_path.stem}.golden.json"
        produced = _run_native(pdf_path)
        try:
            golden = _load_golden(golden_path, lambda: produced)
        except GoldenMissingError as exc:
            pytest.fail(str(exc))

        diffs = _diff_structure(
            produced["canonical"],
            _normalize(golden.get("canonical") or {}),
        )
        if diffs:
            _fail_with_diffs(pdf_name, golden_path, diffs)


class TestGoldenNormalize:
    """Volatile-field normalization keeps sha256, drops ids/timestamps."""

    def test_strips_ids_and_timestamps_but_keeps_sha256(self) -> None:
        sample = {
            "document": {"id": "doc_abc", "sha256": "deadbeef", "page_count": 1},
            "processing": {
                "processing_run_id": "run_abc",
                "started_at": "2026-01-01T00:00:00Z",
                "completed_at": "2026-01-01T00:01:00Z",
                "engine": "native-pdf",
            },
        }
        result = _normalize(sample)
        assert "id" not in result["document"]
        assert result["document"]["sha256"] == "deadbeef"
        for key in VOLATILE_PROCESSING_KEYS:
            assert key not in result["processing"]
        assert result["processing"]["engine"] == "native-pdf"
        # Input must not be mutated.
        assert sample["document"]["id"] == "doc_abc"
        assert sample["processing"]["processing_run_id"] == "run_abc"


def _minimal_canonical() -> dict:
    return {
        "schema_version": "1.0",
        "document": {
            "source_name": "sample.pdf",
            "mime_type": "application/pdf",
            "sha256": "abc123",
            "page_count": 1,
            "languages": ["en"],
        },
        "processing": {
            "engine": "native-pdf",
            "engine_version": "0.1.0",
            "pipeline_profile": "balanced-v1",
        },
        "pages": [
            {
                "page_number": 1,
                "width": 300.0,
                "height": 400.0,
                "applied_rotation_deg": 0,
                "elements": [
                    {
                        "type": "paragraph",
                        "text": "Hello OpenDoc",
                        "reading_order": 0,
                        "bbox": {"x0": 0.1, "y0": 0.2, "x1": 0.5, "y1": 0.3},
                    }
                ],
            }
        ],
        "warnings": [],
    }


class TestGoldenDiff:
    """Diff must catch structure drift and report it readably."""

    def test_identical_structures_produce_no_diffs(self) -> None:
        base = _minimal_canonical()
        assert _diff_structure(base, copy.deepcopy(base)) == []

    def test_drift_in_type_reading_order_text_and_bbox_is_reported(self) -> None:
        base = _minimal_canonical()
        drifted = copy.deepcopy(base)
        element = drifted["pages"][0]["elements"][0]
        element["type"] = "title"
        element["reading_order"] = 1
        element["text"] = "CHANGED TEXT"
        element["bbox"]["x0"] = 0.999

        diffs = _diff_structure(base, drifted)
        joined = "\n".join(diffs)
        assert "elements[0].type" in joined
        assert "elements[0].reading_order" in joined
        assert "elements[0].text" in joined
        assert "elements[0].bbox.x0" in joined

    def test_bbox_comparison_rounds_to_three_decimals(self) -> None:
        base = _minimal_canonical()
        within = copy.deepcopy(base)
        within["pages"][0]["elements"][0]["bbox"]["x0"] = 0.1004  # rounds to 0.1
        assert _diff_structure(base, within) == []

        beyond = copy.deepcopy(base)
        beyond["pages"][0]["elements"][0]["bbox"]["x0"] = 0.101  # rounds to 0.101
        diffs = _diff_structure(base, beyond)
        assert any("bbox.x0" in line for line in diffs)

    def test_sha256_change_is_reported(self) -> None:
        base = _minimal_canonical()
        changed = copy.deepcopy(base)
        changed["document"]["sha256"] = "ff00"
        diffs = _diff_structure(base, changed)
        assert any("document.sha256" in line for line in diffs)


class TestGoldenUpdateGate:
    """Goldens are written ONLY when OPENDOC_UPDATE_GOLDEN=1."""

    def test_missing_golden_fails_with_instructions_without_env(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(UPDATE_ENV, raising=False)
        target = tmp_path / "missing.golden.json"
        with pytest.raises(GoldenMissingError) as excinfo:
            _load_golden(target, lambda: {"source": "x.pdf"})
        message = str(excinfo.value)
        assert "missing golden file" in message
        assert UPDATE_ENV in message
        assert not target.exists()

    def test_writes_golden_when_update_env_set(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(UPDATE_ENV, "1")
        target = tmp_path / "nested" / "written.golden.json"
        payload = {"source": "x.pdf", "canonical": _minimal_canonical()}
        loaded = _load_golden(target, lambda: payload)
        assert target.is_file()
        assert json.loads(target.read_text(encoding="utf-8")) == payload
        assert loaded == payload

    def test_falsy_update_env_does_not_write(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(UPDATE_ENV, "0")
        target = tmp_path / "nope.golden.json"
        with pytest.raises(GoldenMissingError):
            _load_golden(target, lambda: {"source": "x.pdf"})
        assert not target.exists()
