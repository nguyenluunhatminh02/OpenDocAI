#!/usr/bin/env python3
"""Benchmark runner CLI for document intelligence engines.

Reads a YAML config and manifest, runs engines over samples, computes CER/WER
via opendoc_ai.eval.metrics, and writes JSON + Markdown reports.

Usage:
    python benchmarks/runner.py --config benchmarks/configs/ocr_vi.yaml \\
                               --manifest datasets/samples/manifest.json

Or via Makefile:
    make benchmark

Report schema (Master Plan §15.5 / §15.6):
    engine/version, dataset version, per-document + aggregate metrics,
    error examples, runtime and memory, hardware, cold/warm runs,
    and a failure taxonomy.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import resource
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Import-guarded YAML
try:
    import yaml
except ImportError:
    yaml = None  # type: ignore[assignment]

# Import the eval runner and metrics
try:
    from opendoc_ai.eval.runner import EvalSample, load_manifest
    from opendoc_ai.eval.metrics import char_error_rate, word_error_rate
except ImportError as e:
    print(f"Error: opendoc_ai.eval modules not available: {e}", file=sys.stderr)
    sys.exit(1)


FAILURE_TAXONOMY = [
    "missing_text",
    "hallucinated_extraction",
    "wrong_character_diacritic",
    "wrong_reading_order",
    "page_failure",
]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_config(config_path: Path) -> dict[str, Any]:
    """Load benchmark configuration from YAML file.

    Args:
        config_path: Path to YAML config file.

    Returns:
        Configuration dictionary.

    Raises:
        RuntimeError: If PyYAML is not installed.
        FileNotFoundError: If config file does not exist.
    """
    if yaml is None:
        raise RuntimeError(
            "PyYAML is required to load benchmark configs. "
            "Install with: pip install pyyaml"
        )

    if not config_path.is_file():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    text = config_path.read_text(encoding="utf-8")
    config = yaml.safe_load(text)

    if not isinstance(config, dict):
        raise ValueError(f"Config must be a YAML object, got {type(config).__name__}")

    return config


# ---------------------------------------------------------------------------
# Engine resolution
# ---------------------------------------------------------------------------


def resolve_engine(engine_name: str, engine_config: dict[str, Any] | None = None):
    """Resolve engine name to a callable.

    Engines are resolved by name. Heavy dependencies (docling, paddleocr, etc.)
    are import-guarded so the runner works without them installed.

    Args:
        engine_name: Name of the engine (e.g., "docling", "tesseract", "native-pdf").
        engine_config: Optional engine-specific configuration.

    Returns:
        Callable that takes a document path (str) and returns extracted text.

    Raises:
        ValueError: If engine is not recognized or its dependencies are missing.
    """
    engine_config = engine_config or {}

    if engine_name == "native-pdf":
        # Native PDF text extraction (no OCR)
        def native_pdf_engine(path: str) -> str:
            try:
                import pymupdf
            except ImportError:
                raise RuntimeError("pymupdf is required for native-pdf engine")

            text_parts = []
            with pymupdf.open(path) as doc:
                for page in doc:
                    text_parts.append(page.get_text())
            return "\n".join(text_parts)

        return native_pdf_engine

    elif engine_name == "tesseract":
        # Tesseract OCR
        def tesseract_engine(path: str) -> str:
            try:
                import pytesseract
                from PIL import Image
            except ImportError as e:
                raise RuntimeError(
                    f"tesseract engine requires pytesseract and Pillow: {e}"
                )

            # For PDFs, we'd need to render pages first. For now, assume image input.
            # A full implementation would use pymupdf to render PDF pages.
            if path.lower().endswith(".pdf"):
                try:
                    import pymupdf
                except ImportError:
                    raise RuntimeError("pymupdf is required to render PDF pages for tesseract")

                text_parts = []
                with pymupdf.open(path) as doc:
                    for page in doc:
                        pix = page.get_pixmap(dpi=engine_config.get("dpi", 300))
                        img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                        text = pytesseract.image_to_string(
                            img,
                            lang=engine_config.get("language", "vie+eng")
                        )
                        text_parts.append(text)
                return "\n".join(text_parts)
            else:
                img = Image.open(path)
                return pytesseract.image_to_string(
                    img,
                    lang=engine_config.get("language", "vie+eng")
                )

        return tesseract_engine

    elif engine_name == "docling":
        # Docling engine
        def docling_engine(path: str) -> str:
            try:
                from docling.document_converter import DocumentConverter
            except ImportError as e:
                raise RuntimeError(
                    f"docling engine requires the docling package: {e}"
                )

            converter = DocumentConverter()
            result = converter.convert(path)
            return result.document.export_to_markdown()

        return docling_engine

    elif engine_name == "paddleocr":
        # PaddleOCR engine
        def paddleocr_engine(path: str) -> str:
            try:
                from paddleocr import PaddleOCR
            except ImportError as e:
                raise RuntimeError(
                    f"paddleocr engine requires the paddleocr package: {e}"
                )

            ocr = PaddleOCR(
                use_angle_cls=True,
                lang=engine_config.get("language", "vi")
            )
            result = ocr.ocr(path, cls=True)

            text_parts = []
            if result and result[0]:
                for line in result[0]:
                    if line and len(line) >= 2:
                        text_parts.append(line[1][0])
            return "\n".join(text_parts)

        return paddleocr_engine

    else:
        raise ValueError(
            f"Unknown engine: {engine_name}. "
            f"Supported engines: native-pdf, tesseract, docling, paddleocr"
        )


def engine_status(engine_name: str) -> dict[str, Any]:
    """Detect whether an engine's dependencies are installed and its version.

    Returns ``{"available": bool, "version": str|None, "requires": [str], "error": str|None}``.
    """
    status: dict[str, Any] = {
        "available": False,
        "version": None,
        "requires": [],
        "error": None,
    }

    if engine_name == "native-pdf":
        status["requires"] = ["pymupdf"]
        try:
            import pymupdf

            status["available"] = True
            status["version"] = getattr(pymupdf, "__version__", None)
        except ImportError as e:
            status["error"] = str(e)
        return status

    if engine_name == "tesseract":
        status["requires"] = ["pytesseract", "Pillow"]
        try:
            import pytesseract

            status["available"] = True
            status["version"] = getattr(pytesseract, "__version__", None)
        except ImportError as e:
            status["error"] = str(e)
        return status

    if engine_name == "docling":
        status["requires"] = ["docling"]
        try:
            import docling

            status["available"] = True
            status["version"] = getattr(docling, "__version__", None)
        except ImportError as e:
            status["error"] = str(e)
        return status

    if engine_name == "paddleocr":
        status["requires"] = ["paddleocr"]
        try:
            import paddleocr

            status["available"] = True
            status["version"] = getattr(paddleocr, "__version__", None)
        except ImportError as e:
            status["error"] = str(e)
        return status

    # Unknown engine names are left to resolve_engine() to report.
    status["available"] = True
    status["error"] = "unknown engine; dependencies unknown"
    return status


# ---------------------------------------------------------------------------
# Report helpers (runtime / memory / hardware / dataset / taxonomy)
# ---------------------------------------------------------------------------


def _peak_rss_mb() -> float:
    """Peak resident set size of this process, in MiB."""
    try:
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except (OSError, ValueError):  # pragma: no cover - platform dependent
        return 0.0
    # ru_maxrss is bytes on macOS, kilobytes on Linux.
    divisor = 1024.0 * 1024.0 if sys.platform == "darwin" else 1024.0
    return round(peak / divisor, 2)


def hardware_info() -> dict[str, Any]:
    """Snapshot of the hardware/software the benchmark ran on (§15.6)."""
    info: dict[str, Any] = {
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "processor": platform.processor() or platform.machine(),
        "python_version": platform.python_version(),
        "cpu_count": os.cpu_count(),
        "cpu_model": None,
        "total_memory_gb": None,
        "peak_rss_mb": _peak_rss_mb(),
        "cuda_available": False,
    }

    # Best-effort CPU model / total RAM (Linux, guarded).
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            for line in fh:
                if line.lower().startswith("model name"):
                    info["cpu_model"] = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    kb = float(line.split()[1])
                    info["total_memory_gb"] = round(kb / (1024.0 * 1024.0), 2)
                    break
    except OSError:
        pass

    try:
        import torch  # type: ignore

        info["cuda_available"] = bool(torch.cuda.is_available())
    except Exception:
        info["cuda_available"] = False

    return info


# ---------------------------------------------------------------------------
# §15.6 fair-comparison metadata
# ---------------------------------------------------------------------------


def _module_present(module_name: str) -> bool:
    """Return whether *module_name* is importable, without importing it."""
    try:
        return importlib.util.find_spec(module_name) is not None
    except (ImportError, ValueError, AttributeError, ModuleNotFoundError):
        return False


def _distribution_version(distribution: str) -> str | None:
    """Return the installed distribution version, or None if absent."""
    try:
        return importlib.metadata.version(distribution)
    except importlib.metadata.PackageNotFoundError:
        return None
    except Exception:  # pragma: no cover - defensive
        return None


def _pin_engine_version(engine_name: str, status: dict[str, Any]) -> str | None:
    """Resolve the pinned version string for an engine.

    Prefers the version detected by :func:`engine_status`, falling back to
    importlib.metadata for the corresponding distribution.
    """
    version = status.get("version")
    if version is not None:
        return str(version)

    distribution_by_engine = {
        "native-pdf": "pymupdf",
        "tesseract": "pytesseract",
        "docling": "docling",
        "paddleocr": "paddleocr",
    }
    distribution = distribution_by_engine.get(engine_name)
    if distribution is None:
        return None
    return _distribution_version(distribution)


def collect_metadata(
    engine_versions: dict[str, str | None] | None = None,
    cold_start_samples: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Capture Master Plan §15.6 fair-comparison metadata.

    Records the processor, Python version, torch/paddle availability, CPU
    count, pinned engine versions, and which sample per engine was the
    cold-start (first) sample.

    Args:
        engine_versions: Mapping of engine name to pinned version string.
        cold_start_samples: Mapping of engine name to the id of its first
            (cold-start) sample.

    Returns:
        Metadata dictionary stored under ``report["metadata"]``.
    """
    return {
        "processor": platform.processor() or platform.machine(),
        "python_version": platform.python_version(),
        "torch_present": _module_present("torch"),
        "paddle_present": _module_present("paddle") or _module_present("paddleocr"),
        "cpu_count": os.cpu_count(),
        "engine_versions": dict(engine_versions or {}),
        "cold_start_first_sample": dict(cold_start_samples or {}),
    }


def dataset_version(manifest_path: Path) -> dict[str, Any]:
    """Extract dataset identity/version from a manifest file (§15.5)."""
    meta: dict[str, Any] = {
        "manifest": str(manifest_path),
        "name": None,
        "schema_version": None,
        "version": None,
        "generator": None,
        "sha256": None,
        "sample_count": None,
    }

    if not manifest_path.is_file():
        return meta

    raw = manifest_path.read_bytes()
    meta["sha256"] = hashlib.sha256(raw).hexdigest()[:16]

    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return meta

    if isinstance(data, dict):
        meta["name"] = data.get("name")
        meta["schema_version"] = data.get("schema_version")
        meta["version"] = data.get("version")
        meta["generator"] = data.get("generator")
        if isinstance(data.get("samples"), list):
            meta["sample_count"] = len(data["samples"])
    elif isinstance(data, list):
        meta["sample_count"] = len(data)

    return meta


def _coerce_engine_text(result: Any) -> str:
    """Normalize engine output to a plain string."""
    if isinstance(result, str):
        return result
    if isinstance(result, (bytes, bytearray)):
        return bytes(result).decode("utf-8", errors="replace")
    if isinstance(result, dict):
        for key in ("text", "markdown", "content"):
            if key in result and result[key] is not None:
                return str(result[key])
        raise TypeError(
            "engine returned a mapping without a 'text', 'markdown' or 'content' field"
        )
    for attribute in ("text", "markdown"):
        value = getattr(result, attribute, None)
        if isinstance(value, str):
            return value
    raise TypeError(f"engine returned unsupported type: {type(result).__name__}")


def classify_failure(error: str) -> str:
    """Map an engine exception message to the §15.5 failure taxonomy.

    All current exception paths (missing file, import error, engine crash)
    are treated as ``page_failure``; text-level classes come from
    :func:`classify_error` on successful hypotheses.
    """
    return "page_failure"


def classify_error(ref: str, hyp: str, cer: float) -> str:
    """Bucket a high-error sample into the §15.5 failure taxonomy."""
    if not hyp.strip():
        return "missing_text"
    if len(hyp) > 3 * max(len(ref), 1):
        return "hallucinated_extraction"
    if not ref.strip():
        return "hallucinated_extraction"
    if cer >= 0.05:
        return "wrong_character_diacritic"
    return "ok"


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    k = (len(ordered) - 1) * (pct / 100.0)
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    frac = k - low
    return round(ordered[low] * (1 - frac) + ordered[high] * frac, 2)


def _evaluate_samples(
    samples: list[EvalSample],
    engine_fn: Any,
    *,
    failed_samples: list[dict[str, Any]],
    durations_ms: list[float],
    examples: list[dict[str, Any]],
    taxonomy_counts: dict[str, int],
) -> list[dict[str, Any]]:
    """Run engine over samples, collecting per-doc metrics + taxonomy signals."""
    results: list[dict[str, Any]] = []

    for sample in samples:
        started = time.perf_counter()
        try:
            raw = engine_fn(sample.path)
            hypothesis = _coerce_engine_text(raw)
            duration_ms = (time.perf_counter() - started) * 1000.0

            ref = sample.ground_truth_text
            cer = _safe_cer(ref, hypothesis)
            wer = _safe_wer(ref, hypothesis)
            failure_class = classify_error(ref, hypothesis, cer)

            taxonomy_counts[failure_class] = taxonomy_counts.get(failure_class, 0) + 1
            durations_ms.append(duration_ms)

            entry: dict[str, Any] = {
                "id": sample.id,
                "cer": cer,
                "wer": wer,
                "failure_class": failure_class,
                "duration_ms": round(duration_ms, 2),
                "ref_chars": len(ref),
                "hyp_chars": len(hypothesis),
                "status": "ok",
            }
            if failure_class != "ok" and len(examples) < 10:
                examples.append(
                    {
                        "id": sample.id,
                        "failure_class": failure_class,
                        "cer": cer,
                        "ref_excerpt": ref[:160],
                        "hyp_excerpt": hypothesis[:160],
                    }
                )
            results.append(entry)
        except Exception as exc:
            duration_ms = (time.perf_counter() - started) * 1000.0
            error = f"{type(exc).__name__}: {exc}"
            failure_class = classify_failure(error)

            taxonomy_counts[failure_class] = taxonomy_counts.get(failure_class, 0) + 1
            durations_ms.append(duration_ms)

            results.append(
                {
                    "id": sample.id,
                    "cer": None,
                    "wer": None,
                    "failure_class": failure_class,
                    "duration_ms": round(duration_ms, 2),
                    "error": error,
                    "status": "error",
                }
            )
            failed_samples.append({"id": sample.id, "error": error})
            if len(examples) < 10:
                examples.append(
                    {"id": sample.id, "failure_class": failure_class, "error": error}
                )

    return results


def _safe_cer(ref: str, hyp: str) -> float:
    try:
        value = char_error_rate(ref, hyp)
        if value != value or value in (float("inf"), float("-inf")):  # NaN/inf
            return 1.0 if (ref or hyp) else 0.0
        return round(float(value), 6)
    except Exception:
        return 1.0


def _safe_wer(ref: str, hyp: str) -> float:
    try:
        value = word_error_rate(ref, hyp)
        if value != value or value in (float("inf"), float("-inf")):
            return 1.0 if (ref or hyp) else 0.0
        return round(float(value), 6)
    except Exception:
        return 1.0


# ---------------------------------------------------------------------------
# Config-driven benchmark
# ---------------------------------------------------------------------------


def run_benchmark_from_config(
    config_path: Path,
    manifest_path: Path,
    output_dir: Path | None = None,
    warm_runs: int = 1,
) -> dict[str, Any]:
    """Run benchmark from config and manifest files.

    Args:
        config_path: Path to YAML config file.
        manifest_path: Path to manifest file (JSON or JSONL).
        output_dir: Directory for reports. Defaults to benchmarks/reports.
        warm_runs: Number of warm (post-cold-start) runs per engine.

    Returns:
        Benchmark results dictionary.
    """
    config = load_config(config_path)
    samples = load_manifest(manifest_path)

    if not samples:
        raise ValueError(f"Manifest is empty: {manifest_path}")

    # Resolve engines from config
    engines_config = config.get("engines", {})
    if not engines_config:
        raise ValueError("Config must define at least one engine under 'engines'")

    hardware = hardware_info()
    dataset_meta = dataset_version(manifest_path)
    failed_samples: list[dict[str, Any]] = []
    taxonomy_counts: dict[str, int] = {key: 0 for key in FAILURE_TAXONOMY}
    engine_statuses: dict[str, dict[str, Any]] = {}
    results_by_engine: dict[str, dict[str, Any]] = {}
    engine_versions: dict[str, str | None] = {}
    cold_start_samples: dict[str, str | None] = {}

    for engine_name, engine_params in engines_config.items():
        print(f"[benchmark] Running engine: {engine_name}")
        engine_params = engine_params or {}

        status = engine_status(engine_name)
        engine_statuses[engine_name] = status
        engine_versions[engine_name] = _pin_engine_version(engine_name, status)
        if not status["available"]:
            print(f"  -> SKIP (missing deps: {status['requires']})")
            results_by_engine[engine_name] = {
                "status": "skipped",
                "available": False,
                "version": None,
                "requires": status["requires"],
                "reason": f"missing dependencies: {status['requires']}",
                "samples": [],
                "aggregate": {"mean_cer": None, "mean_wer": None, "count": 0},
            }
            continue

        try:
            engine_fn = resolve_engine(engine_name, engine_params)
        except Exception as e:
            print(f"  -> ERROR: {type(e).__name__}: {e}", file=sys.stderr)
            results_by_engine[engine_name] = {
                "status": "error",
                "error": f"{type(e).__name__}: {e}",
                "samples": [],
                "aggregate": {"mean_cer": None, "mean_wer": None, "count": 0},
            }
            continue

        durations_ms: list[float] = []
        examples: list[dict[str, Any]] = []
        engine_failed: list[dict[str, Any]] = []
        engine_taxonomy: dict[str, int] = {key: 0 for key in FAILURE_TAXONOMY}

        rss_before = _peak_rss_mb()
        run_started = time.perf_counter()

        # Cold start: first pass over the full sample set.
        cold_samples = _evaluate_samples(
            samples,
            engine_fn,
            failed_samples=engine_failed,
            durations_ms=durations_ms,
            examples=examples,
            taxonomy_counts=engine_taxonomy,
        )
        cold_duration_ms = (time.perf_counter() - run_started) * 1000.0

        # Flag the first sample of the cold pass as the cold-start sample.
        for sample_index, entry in enumerate(cold_samples):
            entry["cold_start"] = sample_index == 0
        if cold_samples:
            cold_start_samples[engine_name] = cold_samples[0].get("id")

        # Warm runs: repeat the same input set after the cold start.
        warm_results: list[dict[str, Any]] = []
        for warm_index in range(warm_runs):
            warm_started = time.perf_counter()
            warm_failed: list[dict[str, Any]] = []
            _evaluate_samples(
                samples,
                engine_fn,
                failed_samples=warm_failed,
                durations_ms=[],
                examples=[],
                taxonomy_counts={},  # counts are only taken from the cold pass
            )
            warm_results.append(
                {
                    "run": warm_index + 1,
                    "duration_ms": round((time.perf_counter() - warm_started) * 1000.0, 2),
                }
            )

        total_duration_ms = (time.perf_counter() - run_started) * 1000.0
        rss_after = _peak_rss_mb()

        ok_entries = [s for s in cold_samples if s.get("cer") is not None]
        cer_values = [float(s["cer"]) for s in ok_entries]
        wer_values = [float(s["wer"]) for s in ok_entries]
        count = len(cer_values)
        mean_cer = sum(cer_values) / count if count else 0.0
        mean_wer = sum(wer_values) / count if count else 0.0

        print(
            f"  -> mean_cer={mean_cer:.4f}, "
            f"mean_wer={mean_wer:.4f}, "
            f"count={count}"
        )

        results_by_engine[engine_name] = {
            "status": "completed",
            "available": True,
            "version": status["version"],
            "requires": status["requires"],
            "engine_params": engine_params,
            "samples": cold_samples,
            "aggregate": {
                "mean_cer": round(mean_cer, 6),
                "mean_wer": round(mean_wer, 6),
                "count": count,
                "total_samples": len(cold_samples),
                "failed_samples": len(engine_failed),
                "success_rate": round(
                    count / len(cold_samples) if cold_samples else 0.0, 4
                ),
                "cer_p50": _percentile(cer_values, 50),
                "cer_p95": _percentile(cer_values, 95),
            },
            "runtime": {
                "cold_run_ms": round(cold_duration_ms, 2),
                "cold_mean_ms": round(cold_duration_ms / len(cold_samples), 2)
                if cold_samples
                else 0.0,
                "total_ms": round(total_duration_ms, 2),
                "p50_ms": _percentile(durations_ms, 50),
                "p95_ms": _percentile(durations_ms, 95),
                "warm_runs": warm_results,
            },
            "memory": {
                "peak_rss_mb_before": rss_before,
                "peak_rss_mb_after": rss_after,
                "peak_rss_mb": max(rss_before, rss_after),
            },
            "failure_taxonomy": dict(engine_taxonomy),
            "failed_samples": engine_failed,
            "error_examples": examples,
        }
        failed_samples.extend(engine_failed)
        for key, value in engine_taxonomy.items():
            taxonomy_counts[key] = taxonomy_counts.get(key, 0) + value

    # Build final report (§15.5 / §15.6 schema)
    report = {
        "type": "benchmark",
        "config": str(config_path),
        "manifest": str(manifest_path),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "engines": results_by_engine,
        "engine_status": engine_statuses,
        "dataset": dataset_meta,
        "hardware": hardware,
        "metadata": collect_metadata(engine_versions, cold_start_samples),
        "modes": {
            "cold_start": True,
            "warm_runs": warm_runs,
        },
        "failure_taxonomy": {
            "classes": FAILURE_TAXONOMY,
            "counts": taxonomy_counts,
        },
        "failed_samples": failed_samples,
        "notes": [
            "native-pdf extracts the PDF text layer only — no OCR is performed.",
            (
                "OCR engines (tesseract, docling, paddleocr) are NOT installed in "
                "this environment and were skipped; no OCR-quality claims can be "
                "made from this report."
            ),
            "Failed documents are kept in the report and excluded from aggregates.",
            "CER counts whitespace/line-break differences; WER=0 with small CER>0 "
            "means word content matched exactly.",
        ],
    }

    # Write reports
    if output_dir is None:
        output_dir = config_path.parent.parent / "reports"

    output_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    stem = config_path.stem

    json_path = output_dir / f"benchmark_{stem}_{stamp}.json"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[benchmark] JSON report: {json_path}")

    md_path = output_dir / f"benchmark_{stem}_{stamp}.md"
    md_content = generate_markdown_report(report)
    md_path.write_text(md_content, encoding="utf-8")
    print(f"[benchmark] Markdown report: {md_path}")

    return report


# ---------------------------------------------------------------------------
# Smoke benchmark
# ---------------------------------------------------------------------------


def run_smoke_benchmark(
    manifest_path: Path,
    output_dir: Path | None = None,
    date_str: str = "2026-12-04",
) -> dict[str, Any]:
    """Run a smoke benchmark using NativePdfEngine on the sample dataset.

    This is a minimal validation that the benchmark infrastructure works.
    It uses the engine's own extracted text as the reference (so CER/WER will be 0),
    and records per-sample timing and element counts.

    Args:
        manifest_path: Path to manifest JSON file.
        output_dir: Directory for reports. Defaults to benchmarks/reports.
        date_str: Date string for report filename (e.g., "2026-12-04").

    Returns:
        Smoke benchmark results dictionary.
    """
    try:
        from opendoc_ai.engines.native_pdf import NativePdfEngine
        from opendoc_ai.eval.runner import load_manifest
    except ImportError as e:
        raise RuntimeError(f"Smoke benchmark requires opendoc_ai modules: {e}")

    samples = load_manifest(manifest_path)
    if not samples:
        raise ValueError(f"Manifest is empty: {manifest_path}")

    engine = NativePdfEngine()
    results: list[dict[str, Any]] = []
    total_elements = 0
    total_time_ms = 0.0
    peak_rss_before = _peak_rss_mb()
    run_started = time.perf_counter()

    for sample in samples:
        sample_path = Path(sample.path)
        started = time.perf_counter()
        try:
            canonical = engine.process(
                sample_path,
                document_id=sample.id,
                processing_run_id=f"smoke-{date_str}",
            )
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            element_count = sum(len(pg.elements) for pg in canonical.pages)
            total_elements += element_count
            total_time_ms += elapsed_ms

            results.append({
                "id": sample.id,
                "path": sample_path.name,
                "pages": len(canonical.pages),
                "elements": element_count,
                "duration_ms": round(elapsed_ms, 2),
                "status": "ok",
            })
        except Exception as exc:
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            results.append({
                "id": sample.id,
                "path": sample_path.name,
                "pages": 0,
                "elements": 0,
                "duration_ms": round(elapsed_ms, 2),
                "status": "error",
                "error": f"{type(exc).__name__}: {exc}",
            })

    total_run_ms = (time.perf_counter() - run_started) * 1000.0
    successful = [r for r in results if r["status"] == "ok"]
    failed = [r for r in results if r["status"] != "ok"]

    report = {
        "type": "smoke-benchmark",
        "description": "Minimal validation that the benchmark infrastructure works. Uses NativePdfEngine on sample dataset. CER/WER are not meaningful here (engine text = reference).",
        "date": date_str,
        "manifest": str(manifest_path),
        "engine": "native-pdf",
        "engine_version": engine.version,
        "dataset": dataset_version(manifest_path),
        "hardware": hardware_info(),
        "metadata": collect_metadata(
            {"native-pdf": str(engine.version) if engine.version is not None else None},
            {"native-pdf": samples[0].id if samples else None},
        ),
        "modes": {"cold_start": True, "warm_runs": 0},
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "samples": results,
        "aggregate": {
            "total_samples": len(results),
            "successful_samples": len(successful),
            "failed_samples": len(results) - len(successful),
            "total_elements": total_elements,
            "mean_elements_per_sample": total_elements / len(successful) if successful else 0.0,
            "total_duration_ms": round(total_time_ms, 2),
            "mean_duration_ms": round(total_time_ms / len(successful), 2) if successful else 0.0,
            "p50_ms": _percentile([r["duration_ms"] for r in successful], 50),
            "p95_ms": _percentile([r["duration_ms"] for r in successful], 95),
            "success_rate": round(len(successful) / len(results) if results else 0.0, 4),
        },
        "runtime": {
            "cold_run_ms": round(total_run_ms, 2),
            "peak_rss_mb": max(peak_rss_before, _peak_rss_mb()),
        },
        "failed_samples": [
            {"id": r["id"], "error": r.get("error", "unknown")} for r in failed
        ],
        "notes": [
            "native-pdf extracts the PDF text layer only — no OCR is performed.",
            "OCR engines (tesseract, paddleocr, docling) are NOT installed in this "
            "environment and were not exercised.",
        ],
    }

    # Write reports
    if output_dir is None:
        output_dir = Path(__file__).parent / "reports"
    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / f"smoke-{date_str}.json"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[smoke-benchmark] JSON report: {json_path}")

    md_path = output_dir / f"smoke-{date_str}.md"
    md_content = _generate_smoke_markdown(report)
    md_path.write_text(md_content, encoding="utf-8")
    print(f"[smoke-benchmark] Markdown report: {md_path}")

    return report


def _generate_smoke_markdown(report: dict[str, Any]) -> str:
    """Generate Markdown for smoke benchmark report."""
    dataset = report.get("dataset", {}) or {}
    hardware = report.get("hardware", {}) or {}
    agg = report.get("aggregate", {}) or {}
    runtime = report.get("runtime", {}) or {}

    lines = [
        "# Smoke Benchmark Report",
        "",
        f"**Date:** {report.get('date', 'N/A')}",
        f"**Engine:** {report.get('engine', 'N/A')} (v{report.get('engine_version', 'N/A')})",
        f"**Manifest:** {report.get('manifest', 'N/A')}",
        f"**Dataset:** {dataset.get('name') or 'N/A'} "
        f"(schema {dataset.get('schema_version') or 'N/A'}, "
        f"sha256 {dataset.get('sha256') or 'N/A'})",
        f"**Timestamp:** {report.get('timestamp', 'N/A')}",
        "",
        "## Hardware",
        "",
        f"- Platform: {hardware.get('platform', 'N/A')}",
        f"- CPU: {hardware.get('cpu_model') or hardware.get('processor', 'N/A')} "
        f"({hardware.get('cpu_count', 'N/A')} cores)",
        f"- Memory: {hardware.get('total_memory_gb', 'N/A')} GB total, "
        f"peak RSS {runtime.get('peak_rss_mb', hardware.get('peak_rss_mb', 'N/A'))} MiB",
        f"- Python: {hardware.get('python_version', 'N/A')}",
        "",
        "> **Note:** This is a smoke benchmark for infrastructure validation only.",
        "> CER/WER are not meaningful here (engine text = reference).",
        "> native-pdf extracts the PDF text layer only — no OCR is performed.",
        "> OCR engines (tesseract, paddleocr, docling) are NOT installed in this",
        "> environment and were not exercised.",
        "> For quality claims, run a full benchmark with ground-truth transcriptions.",
        "",
        "## Summary",
        "",
        f"- Total samples: {agg.get('total_samples', 0)}",
        f"- Successful: {agg.get('successful_samples', 0)}",
        f"- Failed: {agg.get('failed_samples', 0)}",
        f"- Success rate: {agg.get('success_rate', 0.0):.1%}",
        f"- Total elements extracted: {agg.get('total_elements', 0)}",
        f"- Mean elements per sample: {agg.get('mean_elements_per_sample', 0.0):.1f}",
        f"- Total duration: {agg.get('total_duration_ms', 0.0):.2f} ms "
        f"(cold run: {runtime.get('cold_run_ms', 0.0):.2f} ms)",
        f"- Mean duration per sample: {agg.get('mean_duration_ms', 0.0):.2f} ms",
        f"- Latency p50/p95: {agg.get('p50_ms', 'N/A')} / {agg.get('p95_ms', 'N/A')} ms",
        "",
        "## Per-Sample Results",
        "",
        "| Sample ID | Pages | Elements | Duration (ms) | Status |",
        "|-----------|-------|----------|---------------|--------|",
    ]

    for sample in report["samples"]:
        status_icon = "OK" if sample["status"] == "ok" else "FAIL"
        lines.append(
            f"| {sample['id']} | {sample['pages']} | {sample['elements']} "
            f"| {sample['duration_ms']:.2f} | {status_icon} |"
        )

    lines.append("")

    # Show errors if any
    failed = [s for s in report["samples"] if s["status"] == "error"]
    if failed:
        lines.append("## Errors")
        lines.append("")
        for sample in failed:
            lines.append(f"- **{sample['id']}**: {sample.get('error', 'Unknown error')}")
        lines.append("")

    for note in report.get("notes", []):
        lines.append(f"> {note}")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------


def generate_markdown_report(report: dict[str, Any]) -> str:
    """Generate a Markdown summary of benchmark results.

    Args:
        report: Benchmark results dictionary.

    Returns:
        Markdown-formatted report string.
    """
    dataset = report.get("dataset", {}) or {}
    hardware = report.get("hardware", {}) or {}
    modes = report.get("modes", {}) or {}
    taxonomy = report.get("failure_taxonomy", {}) or {}
    counts = taxonomy.get("counts", {}) or {}

    lines = [
        "# Benchmark Report",
        "",
        f"**Config:** {report.get('config', 'N/A')}",
        f"**Manifest:** {report.get('manifest', 'N/A')}",
        f"**Timestamp:** {report.get('timestamp', 'N/A')}",
        "",
        "## Dataset",
        "",
        f"- Name: {dataset.get('name') or 'N/A'}",
        f"- Schema version: {dataset.get('schema_version') or 'N/A'}",
        f"- Version: {dataset.get('version') or 'N/A'}",
        f"- Generator: {dataset.get('generator') or 'N/A'}",
        f"- SHA256 (truncated): {dataset.get('sha256') or 'N/A'}",
        f"- Sample count: {dataset.get('sample_count', 'N/A')}",
        "",
        "## Hardware",
        "",
        f"- Platform: {hardware.get('platform', 'N/A')}",
        f"- CPU: {hardware.get('cpu_model') or hardware.get('processor', 'N/A')} "
        f"({hardware.get('cpu_count', 'N/A')} cores)",
        f"- Memory: {hardware.get('total_memory_gb', 'N/A')} GB total, "
        f"peak RSS {hardware.get('peak_rss_mb', 'N/A')} MiB",
        f"- Python: {hardware.get('python_version', 'N/A')}",
        f"- CUDA available: {hardware.get('cuda_available', False)}",
        "",
        "## Modes",
        "",
        f"- Cold start measured: {modes.get('cold_start', False)}",
        f"- Warm runs per engine: {modes.get('warm_runs', 0)}",
        "",
    ]

    metadata = report.get("metadata") or {}
    if metadata:
        versions = metadata.get("engine_versions") or {}
        cold_first = metadata.get("cold_start_first_sample") or {}
        lines.extend(
            [
                "## Metadata (§15.6)",
                "",
                f"- Processor: {metadata.get('processor', 'N/A')}",
                f"- Python: {metadata.get('python_version', 'N/A')}",
                f"- CPU count: {metadata.get('cpu_count', 'N/A')}",
                f"- torch present: {metadata.get('torch_present', False)}",
                f"- paddle present: {metadata.get('paddle_present', False)}",
                "- Pinned engine versions: "
                + (
                    ", ".join(f"{name}={version or 'N/A'}" for name, version in versions.items())
                    if versions
                    else "N/A"
                ),
                "- Cold-start (first) sample per engine: "
                + (
                    ", ".join(
                        f"{name}={sample_id}" for name, sample_id in cold_first.items()
                    )
                    if cold_first
                    else "N/A"
                ),
                "",
            ]
        )

    lines.extend(
        [
            "## Summary",
            "",
            "| Engine | Status | Version | Mean CER | Mean WER | Samples |",
            "|--------|--------|---------|----------|----------|---------|",
        ]
    )

    engines = report.get("engines", {})
    for engine_name, result in engines.items():
        agg = result.get("aggregate", {}) or {}
        mean_cer = agg.get("mean_cer")
        mean_wer = agg.get("mean_wer")
        count = agg.get("count", 0)

        cer_str = f"{mean_cer:.4f}" if isinstance(mean_cer, (int, float)) else "N/A"
        wer_str = f"{mean_wer:.4f}" if isinstance(mean_wer, (int, float)) else "N/A"
        status = result.get("status", "completed")
        version = result.get("version") or "N/A"

        lines.append(
            f"| {engine_name} | {status} | {version} | {cer_str} | {wer_str} | {count} |"
        )

    lines.append("")

    if counts:
        lines.append("## Failure taxonomy (cold run)")
        lines.append("")
        lines.append("| Class | Count |")
        lines.append("|-------|-------|")
        for key in taxonomy.get("classes", FAILURE_TAXONOMY):
            lines.append(f"| {key} | {counts.get(key, 0)} |")
        lines.append("")

    # Per-engine details
    for engine_name, result in engines.items():
        lines.append(f"## {engine_name}")
        lines.append("")

        if result.get("error"):
            lines.append(f"**Error:** {result['error']}")
            lines.append("")
            continue

        if result.get("status") == "skipped":
            lines.append(f"**Skipped:** {result.get('reason', 'dependencies missing')}")
            lines.append("")
            continue

        agg = result.get("aggregate", {}) or {}
        runtime = result.get("runtime", {}) or {}
        memory = result.get("memory", {}) or {}
        engine_tax = result.get("failure_taxonomy", {}) or {}

        lines.append(f"- Version: {result.get('version') or 'N/A'}")
        lines.append(
            f"- Runtime: cold run {runtime.get('cold_run_ms', 'N/A')} ms, "
            f"p50 {runtime.get('p50_ms', 'N/A')} ms, "
            f"p95 {runtime.get('p95_ms', 'N/A')} ms"
        )
        warm_runs = runtime.get("warm_runs", []) or []
        if warm_runs:
            warm_str = ", ".join(f"#{w.get('run')}: {w.get('duration_ms')} ms" for w in warm_runs)
            lines.append(f"- Warm runs: {warm_str}")
        lines.append(
            f"- Memory: peak RSS {memory.get('peak_rss_mb', 'N/A')} MiB"
        )
        lines.append(
            f"- Success rate: {agg.get('success_rate', 0.0):.1%} "
            f"({agg.get('count', 0)}/{agg.get('total_samples', 0)})"
        )
        if agg.get("cer_p50") is not None:
            lines.append(
                f"- CER p50/p95: {agg.get('cer_p50')} / {agg.get('cer_p95')}"
            )
        if engine_tax:
            tax_str = ", ".join(
                f"{k}={v}" for k, v in engine_tax.items() if v
            ) or "none"
            lines.append(f"- Failure taxonomy: {tax_str}")
        lines.append("")

        samples = result.get("samples", [])
        if samples:
            lines.append("### Sample Results")
            lines.append("")
            lines.append("| Sample ID | CER | WER | Class | Duration (ms) | Error |")
            lines.append("|-----------|-----|-----|-------|---------------|-------|")

            for sample in samples:
                sample_id = sample.get("id", "N/A")
                cer = sample.get("cer")
                wer = sample.get("wer")
                error = sample.get("error")
                failure_class = sample.get("failure_class", "ok")
                duration = sample.get("duration_ms")

                cer_str = f"{cer:.4f}" if isinstance(cer, (int, float)) else "N/A"
                wer_str = f"{wer:.4f}" if isinstance(wer, (int, float)) else "N/A"
                dur_str = f"{duration:.2f}" if isinstance(duration, (int, float)) else "N/A"
                error_str = error if error else ""

                lines.append(
                    f"| {sample_id} | {cer_str} | {wer_str} | {failure_class} "
                    f"| {dur_str} | {error_str} |"
                )

            lines.append("")

        error_examples = result.get("error_examples", []) or []
        if error_examples:
            lines.append("### Error examples")
            lines.append("")
            for example in error_examples:
                if "error" in example:
                    lines.append(
                        f"- **{example.get('id')}** "
                        f"[{example.get('failure_class')}]: {example['error']}"
                    )
                else:
                    lines.append(
                        f"- **{example.get('id')}** "
                        f"[{example.get('failure_class')}, "
                        f"CER={example.get('cer')}]: "
                        f"ref=`{example.get('ref_excerpt', '')}` "
                        f"hyp=`{example.get('hyp_excerpt', '')}`"
                    )
            lines.append("")

        failed_samples = result.get("failed_samples", []) or []
        if failed_samples:
            lines.append("### Failed documents (kept in report, excluded from aggregates)")
            lines.append("")
            for failure in failed_samples:
                lines.append(f"- **{failure.get('id')}**: {failure.get('error', 'unknown')}")
            lines.append("")

    for note in report.get("notes", []):
        lines.append(f"> {note}")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Run document intelligence benchmarks",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=False,
        default=None,
        help="Path to benchmark config YAML file (required unless --smoke)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        required=True,
        help="Path to manifest file (JSON or JSONL)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Output directory for reports (default: benchmarks/reports)",
    )
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="Run smoke benchmark with NativePdfEngine (element counts + timings)",
    )
    parser.add_argument(
        "--warm-runs",
        type=int,
        default=1,
        help="Number of warm runs after the cold start (default: 1)",
    )
    parser.add_argument(
        "--date",
        type=str,
        default="2026-12-04",
        help="Date string for smoke report filename (default: 2026-12-04)",
    )

    args = parser.parse_args()

    try:
        if args.smoke:
            run_smoke_benchmark(args.manifest, args.output_dir, args.date)
        else:
            if args.config is None:
                parser.error("--config is required unless --smoke is set")
            run_benchmark_from_config(
                args.config, args.manifest, args.output_dir, warm_runs=args.warm_runs
            )
        return 0
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
