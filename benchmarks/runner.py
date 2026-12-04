#!/usr/bin/env python3
"""Benchmark runner CLI for document intelligence engines.

Reads a YAML config and manifest, runs engines over samples, computes CER/WER
via opendoc_ai.eval.metrics, and writes JSON + Markdown reports.

Usage:
    python -m benchmarks.runner --config benchmarks/configs/ocr_vi.yaml \\
                                 --manifest datasets/manifests/vi_ocr.json

Or via Makefile:
    make benchmark
"""

from __future__ import annotations

import argparse
import json
import sys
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
    from opendoc_ai.eval.runner import load_manifest, run_benchmark
    from opendoc_ai.eval.metrics import char_error_rate, word_error_rate
except ImportError as e:
    print(f"Error: opendoc_ai.eval modules not available: {e}", file=sys.stderr)
    sys.exit(1)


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


def run_benchmark_from_config(
    config_path: Path,
    manifest_path: Path,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Run benchmark from config and manifest files.

    Args:
        config_path: Path to YAML config file.
        manifest_path: Path to manifest file (JSON or JSONL).
        output_dir: Directory for reports. Defaults to benchmarks/reports.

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

    results_by_engine: dict[str, dict[str, Any]] = {}

    for engine_name, engine_params in engines_config.items():
        print(f"[benchmark] Running engine: {engine_name}")
        engine_params = engine_params or {}

        try:
            engine_fn = resolve_engine(engine_name, engine_params)
            result = run_benchmark(samples, engine_fn)
            results_by_engine[engine_name] = result

            agg = result.get("aggregate", {})
            print(
                f"  -> mean_cer={agg.get('mean_cer', 0):.4f}, "
                f"mean_wer={agg.get('mean_wer', 0):.4f}, "
                f"count={agg.get('count', 0)}"
            )
        except Exception as e:
            print(f"  -> ERROR: {type(e).__name__}: {e}", file=sys.stderr)
            results_by_engine[engine_name] = {
                "samples": [],
                "aggregate": {"mean_cer": None, "mean_wer": None, "count": 0},
                "error": f"{type(e).__name__}: {e}",
            }

    # Build final report
    report = {
        "config": str(config_path),
        "manifest": str(manifest_path),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "engines": results_by_engine,
    }

    # Write reports
    if output_dir is None:
        output_dir = config_path.parent.parent / "reports"

    output_dir.mkdir(parents=True, exist_ok=True)

    # JSON report
    json_path = output_dir / f"benchmark_{config_path.stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"[benchmark] JSON report: {json_path}")

    # Markdown report
    md_path = output_dir / f"benchmark_{config_path.stem}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    md_content = generate_markdown_report(report)
    md_path.write_text(md_content, encoding="utf-8")
    print(f"[benchmark] Markdown report: {md_path}")

    return report


def generate_markdown_report(report: dict[str, Any]) -> str:
    """Generate a Markdown summary of benchmark results.

    Args:
        report: Benchmark results dictionary.

    Returns:
        Markdown-formatted report string.
    """
    lines = [
        "# Benchmark Report",
        "",
        f"**Config:** {report.get('config', 'N/A')}",
        f"**Manifest:** {report.get('manifest', 'N/A')}",
        f"**Timestamp:** {report.get('timestamp', 'N/A')}",
        "",
        "## Summary",
        "",
        "| Engine | Mean CER | Mean WER | Samples |",
        "|--------|----------|----------|---------|",
    ]

    engines = report.get("engines", {})
    for engine_name, result in engines.items():
        agg = result.get("aggregate", {})
        mean_cer = agg.get("mean_cer")
        mean_wer = agg.get("mean_wer")
        count = agg.get("count", 0)

        cer_str = f"{mean_cer:.4f}" if mean_cer is not None else "N/A"
        wer_str = f"{mean_wer:.4f}" if mean_wer is not None else "N/A"

        lines.append(f"| {engine_name} | {cer_str} | {wer_str} | {count} |")

    lines.append("")

    # Per-engine details
    for engine_name, result in engines.items():
        lines.append(f"## {engine_name}")
        lines.append("")

        if "error" in result:
            lines.append(f"**Error:** {result['error']}")
            lines.append("")
            continue

        samples = result.get("samples", [])
        if samples:
            lines.append("### Sample Results")
            lines.append("")
            lines.append("| Sample ID | CER | WER | Error |")
            lines.append("|-----------|-----|-----|-------|")

            for sample in samples:
                sample_id = sample.get("id", "N/A")
                cer = sample.get("cer")
                wer = sample.get("wer")
                error = sample.get("error")

                cer_str = f"{cer:.4f}" if cer is not None else "N/A"
                wer_str = f"{wer:.4f}" if wer is not None else "N/A"
                error_str = error if error else ""

                lines.append(f"| {sample_id} | {cer_str} | {wer_str} | {error_str} |")

            lines.append("")

    return "\n".join(lines)


def main() -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Run document intelligence benchmarks",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--config",
        type=Path,
        required=True,
        help="Path to benchmark config YAML file",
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

    args = parser.parse_args()

    try:
        run_benchmark_from_config(args.config, args.manifest, args.output_dir)
        return 0
    except Exception as e:
        print(f"Error: {type(e).__name__}: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
