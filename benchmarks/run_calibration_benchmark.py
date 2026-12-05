"""Confidence calibration benchmark on OCR scan samples.

Runs OCR on the degraded scan samples, collects confidence scores, and
computes calibration metrics (Brier score, ECE, reliability bins). Saves
results to benchmarks/reports/calibration-<date>.json.

Usage:
    python benchmarks/run_calibration_benchmark.py

Requires:
    - datasets/scan_samples/manifest_scan.json
    - At least one OCR engine installed (PaddleOCR or EasyOCR)
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pymupdf

from opendoc_ai.config import Settings
from opendoc_ai.engines.ocr.registry import available_ocr_engine
from opendoc_ai.eval.calibration import (
    brier_score,
    expected_calibration_error,
    reliability_bins,
)
from opendoc_ai.eval.metrics import char_error_rate


def render_page_png(pdf_path: Path, dpi: int = 200) -> bytes:
    doc = pymupdf.open(pdf_path)
    pix = doc[0].get_pixmap(dpi=dpi)
    png = pix.tobytes("png")
    doc.close()
    return png


def main():
    samples_dir = Path("datasets/scan_samples")
    manifest_path = samples_dir / "manifest_scan.json"
    if not manifest_path.exists():
        print(f"ERROR: {manifest_path} not found. Run scripts/gen_scan_samples.py first.")
        return

    manifest = json.loads(manifest_path.read_text())
    engine = available_ocr_engine()
    if engine is None:
        print("ERROR: no OCR engine available. Install paddleocr or easyocr.")
        return

    print(f"Using OCR engine: {engine.name}")
    print(f"Processing {len(manifest['samples'])} scan samples...")

    confidences = []
    outcomes = []
    per_sample = []

    for sample in manifest["samples"]:
        pdf_path = samples_dir / sample["path"]
        if not pdf_path.exists():
            print(f"  SKIP {sample['id']}: file not found")
            continue

        ground_truth = sample.get("ground_truth_text", "")
        png_bytes = render_page_png(pdf_path)

        t0 = time.time()
        result = engine.recognize(png_bytes, language="vi")
        duration = time.time() - t0

        # Concatenate OCR text
        ocr_text = "\n".join(line.text for line in result.lines)

        # Compute CER
        cer = char_error_rate(ground_truth, ocr_text)

        # Collect confidence scores and outcomes (1 if CER < 0.1, else 0)
        for line in result.lines:
            if line.confidence is not None:
                confidences.append(line.confidence)
                # Outcome: line is "correct" if its contribution to CER is low
                # Simplified: use overall sample CER as proxy
                outcomes.append(1 if cer < 0.1 else 0)

        per_sample.append(
            {
                "id": sample["id"],
                "cer": cer,
                "duration_s": duration,
                "num_lines": len(result.lines),
                "mean_confidence": (
                    sum(l.confidence for l in result.lines if l.confidence is not None)
                    / len([l for l in result.lines if l.confidence is not None])
                    if any(l.confidence is not None for l in result.lines)
                    else None
                ),
            }
        )
        conf_str = f"{per_sample[-1]['mean_confidence']:.3f}" if per_sample[-1]['mean_confidence'] else "N/A"
        print(f"  {sample['id']}: CER={cer:.3f}, conf={conf_str}, {duration:.2f}s")

    if not confidences:
        print("ERROR: no confidence scores collected.")
        return

    # Compute calibration metrics
    brier = brier_score(confidences, outcomes)
    ece = expected_calibration_error(confidences, outcomes, n_bins=10)
    bins = reliability_bins(confidences, outcomes, n_bins=10)

    report = {
        "engine": engine.name,
        "engine_version": engine.version,
        "num_samples": len(per_sample),
        "num_confidences": len(confidences),
        "brier_score": brier,
        "expected_calibration_error": ece,
        "reliability_bins": [
            {
                "bin_low": b.bin_low,
                "bin_high": b.bin_high,
                "mean_confidence": b.mean_confidence,
                "empirical_rate": b.empirical_rate,
                "count": b.count,
            }
            for b in bins
        ],
        "per_sample": per_sample,
    }

    # Save report
    reports_dir = Path("benchmarks/reports")
    reports_dir.mkdir(exist_ok=True)
    report_path = reports_dir / f"calibration-{engine.name}-2026-12-05.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nSaved calibration report: {report_path}")
    print(f"Brier score: {brier:.4f}")
    print(f"ECE: {ece:.4f}")


if __name__ == "__main__":
    main()
