#!/usr/bin/env python3
"""Real-world scan-quality OCR benchmark for OpenDoc AI.

Generates degraded scan samples from the clean synthetic dataset
(``datasets/samples``) into ``datasets/scan_samples``, runs the Vietnamese
OCR path (``Settings(enable_ocr=True)`` + direct engine) over them, and
reports CER/WER against ``ground_truth_text``.

Compared honestly against the clean-render baseline in
``benchmarks/reports/ocr-vi-benchmark-2026-12-04.md``:

* PaddleOCR 3.8 (PP-OCRv6 vi): mean CER 7.8%,  WER 33.4%
* EasyOCR 1.7 (vi+en):         mean CER 14.7%, WER 20.3%

Usage::

    export PYTHONPATH=$PWD/python
    python benchmarks/run_scan_benchmark.py --date 2026-12-05

Writes ``benchmarks/reports/ocr-vi-scan-<date>.json`` and ``.md``.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SAMPLES_DIR = REPO_ROOT / "datasets" / "samples"
DEFAULT_SCAN_DIR = REPO_ROOT / "datasets" / "scan_samples"
DEFAULT_REPORT_DIR = REPO_ROOT / "benchmarks" / "reports"

# Clean-baseline constants (ocr-vi-benchmark-2026-12-04.md); overridden by
# the per-engine JSON reports when present.
_CLEAN_FALLBACK: dict[str, dict[str, float]] = {
    "paddleocr": {"cer": 0.0779, "wer": 0.3337},
    "easyocr": {"cer": 0.1466, "wer": 0.2034},
}
_BASELINE_MD = "benchmarks/reports/ocr-vi-benchmark-2026-12-04.md"
_BASELINE_JSON = {
    "paddleocr": "ocr-vi-paddleocr-2026-12-04.json",
    "easyocr": "ocr-vi-easyocr-2026-12-04.json",
}

# Per-sample seconds observed on the clean 10-doc set (paddle ~38.6s,
# easyocr ~17.3s). Used only for auto engine selection under a time budget.
_PADDLE_SECONDS_PER_SAMPLE = 40.0
_DEFAULT_TIME_BUDGET_S = 480.0

# Scan degradation kinds cycled across source samples. Each PNG gets exactly
# one degrade_type label recorded in the manifest and the report.
DEGRADE_TYPES: tuple[str, ...] = (
    "noise",
    "blur",
    "skew",
    "jpeg",
    "low_contrast",
    "uneven_light",
)

RENDER_DPI = 200


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def _safe_cer(ref: str, hyp: str) -> float:
    try:
        from opendoc_ai.eval.metrics import char_error_rate

        value = char_error_rate(ref, hyp)
        if value != value or value in (float("inf"), float("-inf")):
            return 1.0 if (ref or hyp) else 0.0
        return round(float(value), 6)
    except Exception:
        if not ref:
            return 0.0 if not hyp else 1.0
        # Fallback Levenshtein if metrics module unavailable.
        return round(_levenshtein(ref, hyp) / max(len(ref), 1), 6)


def _safe_wer(ref: str, hyp: str) -> float:
    try:
        from opendoc_ai.eval.metrics import word_error_rate

        value = word_error_rate(ref, hyp)
        if value != value or value in (float("inf"), float("-inf")):
            return 1.0 if (ref or hyp) else 0.0
        return round(float(value), 6)
    except Exception:
        ref_words, hyp_words = ref.split(), hyp.split()
        if not ref_words:
            return 0.0 if not hyp_words else 1.0
        return round(
            _levenshtein_words(ref_words, hyp_words) / max(len(ref_words), 1), 6
        )


def _levenshtein(s1: str, s2: str) -> int:
    if len(s1) < len(s2):
        return _levenshtein(s2, s1)
    if not s2:
        return len(s1)
    previous = list(range(len(s2) + 1))
    for i, c1 in enumerate(s1):
        current = [i + 1]
        for j, c2 in enumerate(s2):
            current.append(
                min(
                    previous[j + 1] + 1,
                    current[j] + 1,
                    previous[j] + (c1 != c2),
                )
            )
        previous = current
    return previous[-1]


def _levenshtein_words(w1: list[str], w2: list[str]) -> int:
    if len(w1) < len(w2):
        return _levenshtein_words(w2, w1)
    if not w2:
        return len(w1)
    previous = list(range(len(w2) + 1))
    for i, a in enumerate(w1):
        current = [i + 1]
        for j, b in enumerate(w2):
            current.append(
                min(previous[j + 1] + 1, current[j] + 1, previous[j] + (a != b))
            )
        previous = current
    return previous[-1]


def _mean(values: list[float]) -> float:
    return round(statistics.fmean(values), 6) if values else 0.0


def _median(values: list[float]) -> float:
    return round(statistics.median(values), 6) if values else 0.0


# ---------------------------------------------------------------------------
# Scan sample generation
# ---------------------------------------------------------------------------


def _pixmap_to_bgr(pix: Any):
    import numpy as np

    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        pix.height, pix.width, pix.n
    )
    if pix.n == 1:
        import cv2

        return cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    if pix.n == 4:
        import cv2

        return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)
    return arr.copy()


def _stack_vertical(images: list[Any]) -> Any:
    import numpy as np

    if len(images) == 1:
        return images[0]
    gap = 24
    width = max(im.shape[1] for im in images)
    height = sum(im.shape[0] for im in images) + gap * (len(images) - 1)
    canvas = np.full((height, width, 3), 255, dtype=np.uint8)
    y = 0
    for im in images:
        h, w = im.shape[:2]
        canvas[y : y + h, :w] = im
        y += h + gap
    return canvas


def _render_pdf_to_bgr(path: Path) -> Any:
    import pymupdf

    pages: list[Any] = []
    with pymupdf.open(path) as doc:
        if doc.page_count == 0:
            raise ValueError(f"empty PDF: {path}")
        for page in doc:
            pix = page.get_pixmap(dpi=RENDER_DPI)
            pages.append(_pixmap_to_bgr(pix))
    return _stack_vertical(pages)


def _apply_degrade(img: Any, kind: str, rng: Any) -> Any:
    """Apply one scan-like degradation. Returns a new uint8 BGR image."""
    import cv2
    import numpy as np

    if kind == "noise":
        sigma = float(rng.uniform(10.0, 28.0))
        noise = rng.normal(0.0, sigma, img.shape)
        return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)

    if kind == "blur":
        k = int(rng.choice([3, 5, 7]))
        return cv2.GaussianBlur(img, (k, k), 0)

    if kind == "skew":
        angle = float(rng.uniform(-3.0, 3.0))
        h, w = img.shape[:2]
        matrix = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
        return cv2.warpAffine(
            img,
            matrix,
            (w, h),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
            borderValue=(255, 255, 255),
        )

    if kind == "jpeg":
        quality = int(rng.integers(25, 55))
        ok, buf = cv2.imencode(
            ".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality]
        )
        if not ok:
            return img
        decoded = cv2.imdecode(buf, cv2.IMREAD_COLOR)
        return decoded if decoded is not None else img

    if kind == "low_contrast":
        alpha = float(rng.uniform(0.50, 0.78))
        beta = float(rng.uniform(-18.0, 18.0))
        return np.clip(img.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)

    if kind == "uneven_light":
        h, w = img.shape[:2]
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        gradient = 0.75 + 0.45 * (xx / max(w - 1, 1))
        out = np.clip(img.astype(np.float32) * gradient[..., None], 0, 255)
        out = np.clip(
            out + rng.normal(0.0, 8.0, out.shape), 0, 255
        ).astype(np.uint8)
        # Light JPEG pass on top for a "photocopied page" feel.
        ok, buf = cv2.imencode(
            ".jpg", out, [int(cv2.IMWRITE_JPEG_QUALITY), 60]
        )
        if ok:
            decoded = cv2.imdecode(buf, cv2.IMREAD_COLOR)
            if decoded is not None:
                return decoded
        return out

    # Unknown kind: return unchanged but keep deterministic.
    return img


def _seed_for(sample_id: str) -> int:
    return zlib.crc32(sample_id.encode("utf-8")) & 0x7FFFFFFF


def generate_scan_samples(
    samples_dir: Path | None = None,
    scan_dir: Path | None = None,
    *,
    force: bool = False,
) -> Path:
    """Render clean sample PDFs and write degraded PNGs + manifest.

    Returns the path to ``datasets/scan_samples/manifest.json``. Skips
    regeneration when the manifest already exists unless ``force=True``.
    """
    samples_dir = samples_dir or DEFAULT_SAMPLES_DIR
    scan_dir = scan_dir or DEFAULT_SCAN_DIR
    manifest_path = scan_dir / "manifest.json"
    if manifest_path.is_file() and not force:
        return manifest_path

    src_manifest_path = samples_dir / "manifest.json"
    if not src_manifest_path.is_file():
        raise FileNotFoundError(
            f"Clean sample manifest not found: {src_manifest_path}. "
            "Run scripts/gen_samples.py first."
        )
    src_manifest = json.loads(src_manifest_path.read_text(encoding="utf-8"))
    src_samples = src_manifest.get("samples", [])
    if not src_samples:
        raise ValueError(f"No samples in {src_manifest_path}")

    scan_dir.mkdir(parents=True, exist_ok=True)
    for stale in scan_dir.glob("*.png"):
        stale.unlink(missing_ok=True)

    entries: list[dict[str, Any]] = []
    for index, src in enumerate(src_samples):
        source_id = str(src.get("id", f"sample-{index}"))
        rel_path = src.get("path")
        if not rel_path:
            continue
        pdf_path = samples_dir / rel_path
        if not pdf_path.is_file():
            print(f"[scan-benchmark] skip missing source: {pdf_path}", file=sys.stderr)
            continue

        degrade_type = DEGRADE_TYPES[index % len(DEGRADE_TYPES)]
        import numpy as np

        rng = np.random.default_rng(_seed_for(source_id))
        img = _render_pdf_to_bgr(pdf_path)
        img = _apply_degrade(img, degrade_type, rng)

        scan_id = f"scan-{source_id}"
        out_name = f"{scan_id}.png"
        out_path = scan_dir / out_name
        import cv2

        if not cv2.imwrite(str(out_path), img):
            raise RuntimeError(f"failed to write scan sample: {out_path}")

        entries.append(
            {
                "id": scan_id,
                "source_id": source_id,
                "path": out_name,
                "degrade_type": degrade_type,
                "ground_truth_text": src.get("ground_truth_text", ""),
                "document_type": src.get("document_type"),
                "language": src.get("language", "vi"),
                "split": src.get("split", "test"),
                "license": src.get("license", "synthetic"),
                "source": "benchmarks/run_scan_benchmark.py",
            }
        )
        print(
            f"[scan-benchmark] generated {out_name} "
            f"(degrade={degrade_type}, from {rel_path})"
        )

    if not entries:
        raise RuntimeError("no scan samples could be generated")

    manifest = {
        "schema_version": "1.0",
        "name": "opendoc-scan-samples",
        "description": (
            "Degraded scan-like PNGs rendered from the clean synthetic PDFs "
            "with one of several scan degradations (noise, blur, skew, jpeg, "
            "low_contrast, uneven_light). Ground truth is copied from the "
            "clean manifest. Contains no real personal data."
        ),
        "generator": "benchmarks/run_scan_benchmark.py",
        "render_dpi": RENDER_DPI,
        "degrade_types": list(DEGRADE_TYPES),
        "samples": entries,
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[scan-benchmark] wrote manifest: {manifest_path}")
    return manifest_path


def ensure_scan_samples(
    samples_dir: Path | None = None,
    scan_dir: Path | None = None,
    *,
    force: bool = False,
) -> Path:
    """Return the scan manifest path, generating samples if missing."""
    return generate_scan_samples(samples_dir, scan_dir, force=force)


# ---------------------------------------------------------------------------
# Engine selection
# ---------------------------------------------------------------------------


def _select_engine(
    preference: str | None,
    n_samples: int,
    time_budget_s: float,
) -> tuple[Any, str]:
    """Pick an OCR engine. Returns ``(engine_or_None, selection_note)``."""
    from opendoc_ai.engines.ocr.registry import (
        available_ocr_engine,
        get_ocr_engine,
    )

    if preference and preference not in ("", "auto"):
        eng = get_ocr_engine(preference)
        if eng is None or not eng.available:
            return None, (
                f"engine '{preference}' requested but not available in this "
                "environment (import-guarded dependency missing)"
            )
        return eng, f"engine={preference} (requested)"

    paddle = get_ocr_engine("paddleocr")
    easy = get_ocr_engine("easyocr")
    paddle_est = n_samples * _PADDLE_SECONDS_PER_SAMPLE

    if paddle is not None and paddle.available:
        if paddle_est <= time_budget_s:
            return paddle, (
                f"engine=paddleocr (auto; est {paddle_est:.0f}s for "
                f"{n_samples} samples within {time_budget_s:.0f}s budget)"
            )
        if easy is not None and easy.available:
            return easy, (
                f"engine=easyocr (auto; paddleocr est {paddle_est:.0f}s "
                f"exceeds {time_budget_s:.0f}s budget — too slow for this "
                "run, fell back to easyocr)"
            )
        return paddle, (
            f"engine=paddleocr (auto; est {paddle_est:.0f}s exceeds budget "
            "but easyocr unavailable — running paddleocr anyway)"
        )

    eng = available_ocr_engine()
    if eng is not None:
        return eng, f"engine={eng.name} (auto fallback; paddleocr unavailable)"
    return None, (
        "no OCR engine available — install paddleocr or easyocr "
        "(both are import-guarded optional deps)"
    )


def _render_path_to_png_bytes(path: Path) -> bytes:
    """Return PNG bytes for a scan sample (PNG passthrough, PDF rendered)."""
    suffix = path.suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg"):
        return path.read_bytes()
    if suffix == ".pdf":
        import cv2
        import numpy as np

        img = _render_pdf_to_bgr(path)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            raise RuntimeError(f"failed to encode PNG for {path}")
        return buf.tobytes()
    raise ValueError(f"unsupported scan sample type: {path}")


def _recognize_with_engine(engine: Any, path: Path, language: str) -> tuple[str, list[float]]:
    png_bytes = _render_path_to_png_bytes(path)
    result = engine.recognize(png_bytes, language=language)
    lines = getattr(result, "lines", None) or []
    texts = [ln.text for ln in lines if getattr(ln, "text", None)]
    confidences = [
        float(ln.confidence)
        for ln in lines
        if getattr(ln, "confidence", None) is not None
    ]
    return "\n".join(texts), confidences


def _sample_warnings(
    ref: str, hyp: str, cer: float | None, confidences: list[float]
) -> list[str]:
    warnings: list[str] = []
    if not hyp.strip():
        warnings.append("empty_ocr_output")
    if confidences:
        mean_conf = sum(confidences) / len(confidences)
        if mean_conf < 0.60:
            warnings.append(f"low_mean_confidence:{mean_conf:.2f}")
    if cer is not None and cer > 0.50:
        warnings.append("high_cer")
    if ref and not hyp.strip():
        warnings.append("missing_text_vs_ground_truth")
    return warnings


# ---------------------------------------------------------------------------
# Baseline loading
# ---------------------------------------------------------------------------


def load_clean_baseline() -> dict[str, dict[str, float]]:
    """Load clean-render CER/WER per engine (JSON reports, else MD fallback)."""
    baseline: dict[str, dict[str, float]] = {}
    for engine, filename in _BASELINE_JSON.items():
        path = DEFAULT_REPORT_DIR / filename
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                baseline[engine] = {
                    "cer": float(data.get("mean_cer", _CLEAN_FALLBACK[engine]["cer"])),
                    "wer": float(data.get("mean_wer", _CLEAN_FALLBACK[engine]["wer"])),
                }
                continue
            except (OSError, ValueError, TypeError):
                pass
        baseline[engine] = dict(_CLEAN_FALLBACK[engine])
    return baseline


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run_scan_benchmark(
    manifest_path: Path,
    *,
    output_dir: Path | None = None,
    date_str: str | None = None,
    engine_name: str | None = "auto",
    enable_ocr: bool = True,
    ocr_fn: Callable[[Path], str] | None = None,
    limit: int | None = None,
    time_budget_s: float = _DEFAULT_TIME_BUDGET_S,
    write_files: bool = True,
) -> dict[str, Any]:
    """Run the scan benchmark over every sample in ``manifest_path``.

    Args:
        manifest_path: Scan manifest JSON (see ``generate_scan_samples``).
        output_dir: Where dated reports are written. Defaults to
            ``benchmarks/reports``.
        date_str: Report date (``YYYY-MM-DD``). Defaults to UTC today.
        engine_name: ``auto`` (default), ``paddleocr``, ``easyocr``, etc.
        enable_ocr: Mirrors ``Settings(enable_ocr=True)``. When False and no
            ``ocr_fn`` is given, OCR is disabled (empty hypothesis).
        ocr_fn: Optional injectable OCR callable ``(path) -> text``. Used by
            tests to mock/disabled OCR without loading models.
        limit: Optional cap on number of samples processed.
        time_budget_s: Budget used by ``auto`` engine selection.
        write_files: Write ``ocr-vi-scan-<date>.{json,md}`` under output_dir.

    Returns:
        Structured report dictionary (always a valid shape, even on failures).
    """
    manifest_path = Path(manifest_path)
    if not manifest_path.is_file():
        raise FileNotFoundError(f"scan manifest not found: {manifest_path}")

    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    samples = raw.get("samples", raw if isinstance(raw, list) else [])
    if not samples:
        raise ValueError(f"scan manifest is empty: {manifest_path}")
    if limit is not None:
        samples = samples[: max(limit, 0)]

    date = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if output_dir is None:
        output_dir = DEFAULT_REPORT_DIR
    output_dir = Path(output_dir)

    from opendoc_ai.config import Settings

    settings = Settings(enable_ocr=enable_ocr)
    language = settings.ocr_language

    engine = None
    selection_note = ""
    if ocr_fn is None and enable_ocr:
        engine, selection_note = _select_engine(
            engine_name, len(samples), time_budget_s
        )
        if engine is None:
            print(f"[scan-benchmark] WARNING: {selection_note}", file=sys.stderr)
    elif ocr_fn is not None:
        selection_note = "engine=mock (injected ocr_fn)"
    else:
        selection_note = "engine=disabled (Settings(enable_ocr=False))"

    engine_version = None
    if engine is not None:
        engine_version = getattr(engine, "version", None)

    baseline = load_clean_baseline()
    results: list[dict[str, Any]] = []
    report_warnings: list[str] = [selection_note] if selection_note else []
    run_started = time.perf_counter()

    for index, sample in enumerate(samples, start=1):
        sample_id = str(sample.get("id", f"sample-{index}"))
        rel_path = sample.get("path", "")
        path = Path(rel_path)
        if not path.is_absolute():
            path = manifest_path.parent / path
        degrade_type = sample.get("degrade_type", "unknown")
        ref = str(sample.get("ground_truth_text", ""))

        started = time.perf_counter()
        hyp = ""
        confidences: list[float] = []
        sample_engine = "unknown"
        try:
            if ocr_fn is not None:
                hyp = ocr_fn(path)
                sample_engine = "mock"
            elif not enable_ocr:
                hyp = ""
                sample_engine = "disabled"
            else:
                if engine is None:
                    raise RuntimeError(selection_note or "no OCR engine available")
                hyp, confidences = _recognize_with_engine(engine, path, language)
                sample_engine = engine.name

            duration_ms = (time.perf_counter() - started) * 1000.0
            cer = _safe_cer(ref, hyp)
            wer = _safe_wer(ref, hyp)
            warnings = _sample_warnings(ref, hyp, cer, confidences)
            entry: dict[str, Any] = {
                "id": sample_id,
                "source_id": sample.get("source_id"),
                "path": str(rel_path),
                "degrade_type": degrade_type,
                "engine": sample_engine,
                "cer": cer,
                "wer": wer,
                "duration_ms": round(duration_ms, 2),
                "status": "ok",
                "ref_chars": len(ref),
                "hyp_chars": len(hyp),
                "warnings": warnings,
            }
        except Exception as exc:  # noqa: BLE001 - record, do not abort the run
            duration_ms = (time.perf_counter() - started) * 1000.0
            error = f"{type(exc).__name__}: {exc}"
            entry = {
                "id": sample_id,
                "source_id": sample.get("source_id"),
                "path": str(rel_path),
                "degrade_type": degrade_type,
                "engine": sample_engine,
                "cer": None,
                "wer": None,
                "duration_ms": round(duration_ms, 2),
                "status": "error",
                "error": error,
                "ref_chars": len(ref),
                "hyp_chars": 0,
                "warnings": ["ocr_failed"],
            }
            if len(report_warnings) < 20:
                report_warnings.append(f"{sample_id}: {error}")

        results.append(entry)
        cer_disp = "-" if entry["cer"] is None else f"{entry['cer']:.4f}"
        print(
            f"[scan-benchmark] {index}/{len(samples)} {sample_id} "
            f"degrade={entry['degrade_type']} cer={cer_disp} "
            f"({entry['duration_ms']:.0f}ms) status={entry['status']}"
        )

    total_run_ms = (time.perf_counter() - run_started) * 1000.0
    ok_results = [r for r in results if r["status"] == "ok"]
    failed_results = [r for r in results if r["status"] != "ok"]

    mean_cer = _mean([r["cer"] for r in ok_results if r["cer"] is not None])
    mean_wer = _mean([r["wer"] for r in ok_results if r["wer"] is not None])

    by_degrade: dict[str, dict[str, Any]] = {}
    for kind in DEGRADE_TYPES:
        group = [r for r in ok_results if r["degrade_type"] == kind]
        if not group:
            continue
        by_degrade[kind] = {
            "count": len(group),
            "mean_cer": _mean([r["cer"] for r in group if r["cer"] is not None]),
            "mean_wer": _mean([r["wer"] for r in group if r["wer"] is not None]),
            "mean_duration_ms": _mean([r["duration_ms"] for r in group]),
        }

    comparison_engine = sample_engine if sample_engine in baseline else None
    if comparison_engine is None and engine is not None:
        comparison_engine = engine.name if engine.name in baseline else None
    clean_entry = baseline.get(comparison_engine or "", None)
    baseline_block: dict[str, Any] = {
        "source_report": _BASELINE_MD,
        "clean_engines": baseline,
        "comparison_engine": comparison_engine,
    }
    if clean_entry is not None:
        baseline_block["clean_mean_cer"] = clean_entry["cer"]
        baseline_block["clean_mean_wer"] = clean_entry["wer"]
        baseline_block["delta_mean_cer"] = round(mean_cer - clean_entry["cer"], 6)
        baseline_block["delta_mean_wer"] = round(mean_wer - clean_entry["wer"], 6)
        baseline_block["note"] = (
            "Positive delta means the scan set is worse (higher error) than "
            "the clean 2026-12-04 baseline for the same engine."
        )
    else:
        baseline_block["note"] = (
            "No same-engine clean baseline available for delta comparison "
            "(mock/disabled run or engine not in baseline reports)."
        )

    notes = [
        "Scan samples are synthetic degradations of the clean PDFs "
        "(datasets/samples), not physical scanner captures.",
        "OCR ran with Settings(enable_ocr=True) via the direct engine "
        "(opendoc_ai.engines.ocr.registry), bypassing the API pipeline.",
        "CER/WER computed against ground_truth_text copied from the clean "
        "manifest.",
        f"Selection: {selection_note or 'n/a'}.",
    ]
    if engine is not None and engine.name == "easyocr" and "too slow" in selection_note:
        notes.append(
            "PaddleOCR was judged too slow for this run and EasyOCR was used "
            "instead; see selection note above."
        )

    report: dict[str, Any] = {
        "type": "scan-benchmark",
        "description": (
            "Real scan-quality OCR benchmark over degraded samples from "
            "datasets/scan_samples, compared to the clean baseline."
        ),
        "date": date,
        "manifest": str(manifest_path),
        "engine": sample_engine if ocr_fn is not None or not enable_ocr else (
            engine.name if engine is not None else None
        ),
        "engine_version": engine_version,
        "selection_note": selection_note,
        "settings": {
            "enable_ocr": bool(settings.enable_ocr),
            "ocr_language": settings.ocr_language,
            "render_dpi": RENDER_DPI,
        },
        "dataset": {
            "name": raw.get("name", "opendoc-scan-samples"),
            "path": str(manifest_path.parent),
            "total_samples": len(samples),
            "degrade_types": list(DEGRADE_TYPES),
        },
        "baseline": baseline_block,
        "samples": results,
        "aggregate": {
            "total_samples": len(results),
            "successful_samples": len(ok_results),
            "failed_samples": len(failed_results),
            "mean_cer": mean_cer,
            "mean_wer": mean_wer,
            "median_cer": _median(
                [r["cer"] for r in ok_results if r["cer"] is not None]
            ),
            "median_wer": _median(
                [r["wer"] for r in ok_results if r["wer"] is not None]
            ),
            "mean_duration_ms": _mean([r["duration_ms"] for r in ok_results]),
            "total_duration_ms": round(
                sum(r["duration_ms"] for r in results), 2
            ),
            "success_rate": round(len(ok_results) / len(results), 4)
            if results
            else 0.0,
            "by_degrade_type": by_degrade,
        },
        "runtime": {
            "cold_run_ms": round(total_run_ms, 2),
        },
        "failed_samples": [
            {"id": r["id"], "error": r.get("error", "unknown")}
            for r in failed_results
        ],
        "warnings": report_warnings,
        "notes": notes,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

    if write_files:
        output_dir.mkdir(parents=True, exist_ok=True)
        json_path = output_dir / f"ocr-vi-scan-{date}.json"
        json_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        md_path = output_dir / f"ocr-vi-scan-{date}.md"
        md_path.write_text(_generate_scan_markdown(report), encoding="utf-8")
        print(f"[scan-benchmark] JSON report: {json_path}")
        print(f"[scan-benchmark] Markdown report: {md_path}")

    return report


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------


def _fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.2f}%"


def _generate_scan_markdown(report: dict[str, Any]) -> str:
    agg = report.get("aggregate", {}) or {}
    baseline = report.get("baseline", {}) or {}
    settings = report.get("settings", {}) or {}
    by_deg = agg.get("by_degrade_type", {}) or {}
    ok = agg.get("successful_samples", 0)
    total = agg.get("total_samples", 0)

    lines: list[str] = []
    lines.append(f"# OCR Vietnamese Scan Benchmark — {report.get('date', '')}")
    lines.append("")
    lines.append("## Methodology")
    lines.append("")
    lines.append(
        "- **Dataset**: degraded scan-like PNGs in `datasets/scan_samples`, "
        "generated by `benchmarks/run_scan_benchmark.py` from the 10 clean "
        "synthetic PDFs (`datasets/samples`) when missing."
    )
    lines.append(
        f"- **Degradations**: {', '.join(report.get('dataset', {}).get('degrade_types', DEGRADE_TYPES))} "
        "(one per sample, deterministic seeds)."
    )
    lines.append(
        f"- **OCR**: direct engine via `Settings(enable_ocr="
        f"{settings.get('enable_ocr', True)})`, language "
        f"`{settings.get('ocr_language', 'vie+eng')}`, "
        f"render DPI {settings.get('render_dpi', RENDER_DPI)}."
    )
    lines.append(
        "- **Metrics**: CER/WER from `opendoc_ai.eval.metrics` against "
        "`ground_truth_text` (copied from the clean manifest)."
    )
    lines.append("- **Hardware**: CPU-only, no GPU.")
    lines.append("")

    lines.append("## Results")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("|---|---|")
    lines.append(f"| Engine | `{report.get('engine') or 'n/a'}` |")
    if report.get("engine_version"):
        lines.append(f"| Engine version | {report['engine_version']} |")
    lines.append(f"| Samples | {ok}/{total} ok |")
    lines.append(f"| Mean CER | {_fmt_pct(agg.get('mean_cer'))} |")
    lines.append(f"| Mean WER | {_fmt_pct(agg.get('mean_wer'))} |")
    lines.append(f"| Median CER | {_fmt_pct(agg.get('median_cer'))} |")
    lines.append(
        f"| Mean time / sample | {agg.get('mean_duration_ms', 0):.0f} ms |"
    )
    lines.append("")

    lines.append("### Per degradation type")
    lines.append("")
    if by_deg:
        lines.append("| Degrade type | N | Mean CER | Mean WER | Mean ms |")
        lines.append("|---|---:|---:|---:|---:|")
        for kind, stats in by_deg.items():
            lines.append(
                f"| {kind} | {stats.get('count', 0)} | "
                f"{_fmt_pct(stats.get('mean_cer'))} | "
                f"{_fmt_pct(stats.get('mean_wer'))} | "
                f"{stats.get('mean_duration_ms', 0):.0f} |"
            )
    else:
        lines.append("_No successful samples to aggregate._")
    lines.append("")

    lines.append("## Comparison to clean baseline (2026-12-04)")
    lines.append("")
    lines.append(
        f"Baseline source: `{baseline.get('source_report', _BASELINE_MD)}`."
    )
    lines.append("")
    clean_engines = baseline.get("clean_engines", {}) or {}
    lines.append("| Engine | Clean mean CER | Clean mean WER |")
    lines.append("|---|---:|---:|")
    for eng, vals in clean_engines.items():
        lines.append(
            f"| {eng} | {_fmt_pct(vals.get('cer'))} | {_fmt_pct(vals.get('wer'))} |"
        )
    lines.append("")
    if baseline.get("comparison_engine") and "delta_mean_cer" in baseline:
        eng = baseline["comparison_engine"]
        lines.append(
            f"**This run ({eng}) vs clean same-engine baseline:**"
        )
        lines.append("")
        lines.append(
            f"- Mean CER: {_fmt_pct(agg.get('mean_cer'))} (scan) vs "
            f"{_fmt_pct(baseline.get('clean_mean_cer'))} (clean) "
            f"→ delta **{baseline.get('delta_mean_cer', 0) * 100:+.2f} pp**"
        )
        lines.append(
            f"- Mean WER: {_fmt_pct(agg.get('mean_wer'))} (scan) vs "
            f"{_fmt_pct(baseline.get('clean_mean_wer'))} (clean) "
            f"→ delta **{baseline.get('delta_mean_wer', 0) * 100:+.2f} pp**"
        )
        lines.append("")
        lines.append(
            "Scan degradations are expected to raise error rates relative to "
            "the clean 200-DPI renders; the size of the gap is the honest "
            "cost of scan noise/skew/compression for this engine."
        )
    else:
        lines.append(
            str(baseline.get("note", "No same-engine baseline delta available."))
        )
    lines.append("")

    lines.append("## Per-sample results")
    lines.append("")
    lines.append("| ID | Degrade | CER | WER | ms | Status | Warnings |")
    lines.append("|---|---|---:|---:|---:|---|---|")
    for s in report.get("samples", []):
        warns = ", ".join(s.get("warnings", []) or []) or "—"
        lines.append(
            f"| {s.get('id')} | {s.get('degrade_type')} | "
            f"{_fmt_pct(s.get('cer'))} | {_fmt_pct(s.get('wer'))} | "
            f"{s.get('duration_ms', 0):.0f} | {s.get('status')} | {warns} |"
        )
    lines.append("")

    notes = report.get("notes", []) or []
    if notes:
        lines.append("## Notes")
        lines.append("")
        for note in notes:
            lines.append(f"- {note}")
        lines.append("")

    warns = report.get("warnings", []) or []
    if warns:
        lines.append("## Warnings")
        lines.append("")
        for w in warns:
            lines.append(f"- {w}")
        lines.append("")

    lines.append("## Limitations")
    lines.append("")
    lines.append(
        "- Synthetic degradations, not physical scanner captures (no paper "
        "texture, no real sensor noise model)."
    )
    lines.append("- Single engine per run; engine auto-selection may vary.")
    lines.append("- CPU-only inference; timings are machine-dependent.")
    lines.append("")

    lines.append("## Reproduction")
    lines.append("")
    lines.append("```bash")
    lines.append("cd /home/kronosss2002/Desktop/AI_APPLIED/OpenDocAI")
    lines.append(". .venv/bin/activate")
    lines.append("export PYTHONPATH=$PWD/python")
    lines.append(
        f"python benchmarks/run_scan_benchmark.py --date "
        f"{report.get('date', 'YYYY-MM-DD')}"
    )
    lines.append("```")
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the scan-quality OCR benchmark and write reports."
    )
    parser.add_argument(
        "--date",
        default=None,
        help="Report date YYYY-MM-DD (default: UTC today).",
    )
    parser.add_argument(
        "--engine",
        default="auto",
        choices=["auto", "paddleocr", "easyocr", "tesseract", "rapid"],
        help="OCR engine (default: auto with paddle-first time budget).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Scan manifest path (default: datasets/scan_samples/manifest.json).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Report directory (default: benchmarks/reports).",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N samples.",
    )
    parser.add_argument(
        "--time-budget",
        type=float,
        default=_DEFAULT_TIME_BUDGET_S,
        help="Seconds budget for auto engine selection (default: 480).",
    )
    parser.add_argument(
        "--no-generate",
        action="store_true",
        help="Do not generate scan samples if the manifest is missing.",
    )
    parser.add_argument(
        "--force-generate",
        action="store_true",
        help="Regenerate scan samples even if the manifest exists.",
    )
    parser.add_argument(
        "--disable-ocr",
        action="store_true",
        help="Run with Settings(enable_ocr=False) (empty hypothesis).",
    )
    args = parser.parse_args(argv)

    if args.manifest is not None:
        manifest = Path(args.manifest)
        if not manifest.is_file() and not args.no_generate:
            # Allow explicit path only if it exists; generation targets the
            # default scan dir.
            manifest = ensure_scan_samples(force=args.force_generate)
    elif args.no_generate:
        manifest = DEFAULT_SCAN_DIR / "manifest.json"
        if not manifest.is_file():
            print(
                f"[scan-benchmark] manifest missing and --no-generate set: "
                f"{manifest}",
                file=sys.stderr,
            )
            return 2
    else:
        manifest = ensure_scan_samples(force=args.force_generate)

    report = run_scan_benchmark(
        manifest,
        output_dir=args.output_dir,
        date_str=args.date,
        engine_name=args.engine,
        enable_ocr=not args.disable_ocr,
        limit=args.limit,
        time_budget_s=args.time_budget,
        write_files=True,
    )

    agg = report.get("aggregate", {})
    print(
        f"[scan-benchmark] done: {agg.get('successful_samples')}/"
        f"{agg.get('total_samples')} ok, mean_cer={agg.get('mean_cer')}, "
        f"mean_wer={agg.get('mean_wer')}"
    )
    return 0 if agg.get("failed_samples", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
