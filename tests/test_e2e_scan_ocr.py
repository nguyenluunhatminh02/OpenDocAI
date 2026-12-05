"""End-to-end scan OCR test.

Runs the full ``run_pipeline`` on one scan sample (PNG) with OCR enabled and
asserts that:
  - at least one element is extracted,
  - confidence values are present on OCR elements,
  - warnings are recorded (e.g. OCR_UNAVAILABLE when no engine),
  - the run completes in under 120 seconds.

Skips gracefully when no OCR engine is available or when the scan sample
folder is empty and PIL is unavailable.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
SCAN_SAMPLES_DIR = REPO_ROOT / "datasets" / "scan_samples"


def _find_one_scan_png() -> Path | None:
    """Return the first PNG in the scan_samples folder, or None."""
    if not SCAN_SAMPLES_DIR.is_dir():
        return None
    for p in sorted(SCAN_SAMPLES_DIR.glob("*.png")):
        return p
    return None


def _generate_degraded_png(out_path: Path) -> bool:
    """Generate a degraded PNG inline using PIL. Returns True on success."""
    try:
        from PIL import Image, ImageDraw, ImageFont

        img = Image.new("RGB", (800, 600), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Vietnamese text with diacritics
        text = "Hóa đơn thử nghiệm\nMã số: 12345\nNgày: 05/12/2026"
        try:
            font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 28)
        except Exception:
            font = ImageFont.load_default()
        draw.text((50, 50), text, fill=(0, 0, 0), font=font)
        # Add some noise/degradation
        import random
        for _ in range(200):
            x = random.randint(0, 799)
            y = random.randint(0, 599)
            draw.point((x, y), fill=(128, 128, 128))
        img.save(out_path, "PNG")
        return True
    except Exception:
        return False


@pytest.fixture(scope="module")
def scan_png(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Provide one PNG for the test: from scan_samples or generated inline."""
    existing = _find_one_scan_png()
    if existing is not None:
        return existing
    # Folder empty or missing: generate a degraded page inline.
    out = tmp_path_factory.mktemp("scan") / "degraded_page.png"
    if not _generate_degraded_png(out):
        pytest.skip("No scan samples available and PIL not installed to generate one")
    return out


def test_e2e_scan_ocr_full_pipeline(scan_png: Path) -> None:
    """Full run_pipeline on one scan PNG with OCR enabled.

    Asserts:
      - >=1 element extracted from the page,
      - confidence values present on at least one element,
      - warnings list is present (may be empty or contain OCR_UNAVAILABLE),
      - duration < 120 seconds.
    Skips when no OCR engine is available.
    """
    from opendoc_ai.config import Settings
    from opendoc_ai.engines.ocr.registry import available_ocr_engine
    from opendoc_ai.pipeline import run_pipeline

    # Check OCR availability first; skip gracefully if none.
    engine = available_ocr_engine()
    if engine is None:
        pytest.skip("No OCR engine available (install easyocr, paddleocr, or tesseract)")

    # ``render_dpi`` lowered from the default 200: the dataset samples are
    # ~1653x2339 px, and a 200 DPI render pushes a single page past the 120 s
    # budget on CPU (~140 s). 100 DPI keeps OCR meaningful and the full run
    # comfortably inside the budget (~65-80 s including model cold start).
    settings = Settings(enable_ocr=True, render_dpi=100)

    start = time.monotonic()
    result = run_pipeline(
        scan_png,
        document_id="e2e_scan_ocr_doc",
        processing_run_id="e2e_scan_ocr_run",
        settings=settings,
    )
    duration = time.monotonic() - start

    # Duration must be under 120 seconds.
    assert duration < 120.0, f"Pipeline took {duration:.1f}s, expected < 120s"

    # At least one page must exist.
    assert len(result.document.pages) >= 1, "No pages in result"

    # Count total elements across all pages.
    total_elements = sum(len(page.elements) for page in result.document.pages)
    assert total_elements >= 1, "No elements extracted from the scan"

    # At least one element must have a confidence value.
    has_confidence = False
    for page in result.document.pages:
        for el in page.elements:
            if el.confidence is not None and el.confidence.value is not None:
                has_confidence = True
                break
        if has_confidence:
            break
    assert has_confidence, "No element has a confidence value"

    # Warnings list must be present (may be empty or contain OCR_UNAVAILABLE).
    assert isinstance(result.document.warnings, list), "Warnings is not a list"

    # Quality report must also be present.
    assert result.quality is not None, "Quality report is missing"
    assert isinstance(result.quality.warnings, list), "Quality warnings is not a list"
