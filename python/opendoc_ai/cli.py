"""Command-line entry point.

    opendoc parse document.pdf --json out.json --md out.md
    opendoc batch ./pdfs --out ./out
    opendoc validate document.pdf
    opendoc info document.pdf
    opendoc eval --manifest manifest.json [--engine text|native-pdf] [--out report.json]
"""

from __future__ import annotations

import argparse
import glob
import json
import sys
import uuid
from pathlib import Path

from opendoc_ai.config import get_settings
from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.export.markdown import to_markdown
from opendoc_ai.ingestion.validate import ValidationError, validate_upload


def _cmd_parse(args: argparse.Namespace) -> int:
    source = Path(args.source)
    if not source.is_file():
        print(f"error: file not found: {source}", file=sys.stderr)
        return 2

    engine = NativePdfEngine()
    document_id = f"doc_{uuid.uuid4().hex[:12]}"
    processing_run_id = f"run_{uuid.uuid4().hex[:12]}"

    result = engine.process(
        source,
        document_id=document_id,
        processing_run_id=processing_run_id,
    )

    payload = result.model_dump_json(indent=2)
    if args.json:
        Path(args.json).write_text(payload, encoding="utf-8")
        print(f"wrote {args.json}")
    else:
        print(payload)

    if args.md:
        Path(args.md).write_text(to_markdown(result), encoding="utf-8")
        print(f"wrote {args.md}")

    if result.warnings:
        print(f"{len(result.warnings)} warning(s):", file=sys.stderr)
        for warning in result.warnings:
            print(f"  - {warning.code} (page {warning.page_number}): {warning.message}", file=sys.stderr)

    return 0


def _resolve_inputs(target: str) -> list[Path]:
    """Resolve a directory, glob pattern, or single file into a sorted PDF list."""
    # A glob pattern is anything containing shell wildcard metacharacters.
    if any(ch in target for ch in "*?["):
        return sorted(Path(p) for p in glob.glob(target) if Path(p).is_file() and Path(p).suffix.lower() == ".pdf")

    path = Path(target)
    if path.is_dir():
        return sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() == ".pdf")
    if path.is_file():
        return [path]
    return []


def _cmd_batch(args: argparse.Namespace) -> int:
    sources = _resolve_inputs(args.source)
    if not sources:
        print(f"error: no PDF files found for: {args.source}", file=sys.stderr)
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    engine = NativePdfEngine()
    failures = 0
    for source in sources:
        try:
            result = engine.process(
                source,
                document_id=f"doc_{uuid.uuid4().hex[:12]}",
                processing_run_id=f"run_{uuid.uuid4().hex[:12]}",
            )
        except Exception as exc:  # one bad file must not abort the batch
            failures += 1
            print(f"error: failed to parse {source}: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue

        json_path = out_dir / f"{source.stem}.json"
        md_path = out_dir / f"{source.stem}.md"
        json_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        md_path.write_text(to_markdown(result), encoding="utf-8")
        print(f"wrote {json_path} and {md_path}")

    print(f"processed {len(sources) - failures}/{len(sources)} file(s)", file=sys.stderr)
    return 0 if failures == 0 else 1


def _cmd_validate(args: argparse.Namespace) -> int:
    source = Path(args.file)
    if not source.is_file():
        print(f"error: file not found: {source}", file=sys.stderr)
        return 2

    settings = get_settings()
    try:
        info = validate_upload(
            source.name,
            source.read_bytes(),
            max_bytes=settings.max_upload_bytes,
            max_pages=settings.max_pages,
            allowed_mime_types=settings.allowed_mime_types,
        )
    except ValidationError as exc:
        print(f"ValidationError: {exc.code} - {exc.message}", file=sys.stderr)
        return 2

    print("valid")
    print(f"mime_type: {info.mime_type}")
    print(f"size_bytes: {info.size_bytes}")
    print(f"page_count: {info.page_count}")
    print(f"sha256: {info.sha256}")
    return 0


def _cmd_info(args: argparse.Namespace) -> int:
    source = Path(args.file)
    if not source.is_file():
        print(f"error: file not found: {source}", file=sys.stderr)
        return 2

    settings = get_settings()
    try:
        info = validate_upload(
            source.name,
            source.read_bytes(),
            max_bytes=settings.max_upload_bytes,
            max_pages=settings.max_pages,
            allowed_mime_types=settings.allowed_mime_types,
        )
    except ValidationError as exc:
        print(f"ValidationError: {exc.code} - {exc.message}", file=sys.stderr)
        return 2

    print(f"name: {source.name}")
    print(f"mime_type: {info.mime_type}")
    print(f"page_count: {info.page_count}")
    print(f"size_bytes: {info.size_bytes}")
    print(f"sha256: {info.sha256}")
    return 0


def _resolve_eval_engine(name: str):
    """Return a callable ``path -> text`` for the requested eval engine.

    Engines:
        text    read a UTF-8 text file as-is (offline, no PDF dependency);
        native-pdf  extract the PDF text layer via pymupdf (no OCR).
    """
    if name == "text":

        def text_engine(path: str) -> str:
            return Path(path).read_text(encoding="utf-8")

        return text_engine

    if name == "native-pdf":

        def native_pdf_engine(path: str) -> str:
            try:
                import pymupdf
            except ImportError as exc:  # pragma: no cover - env dependent
                raise RuntimeError("pymupdf is required for the native-pdf engine") from exc
            parts: list[str] = []
            with pymupdf.open(path) as doc:
                for page in doc:
                    parts.append(page.get_text())
            return "\n".join(parts)

        return native_pdf_engine

    raise ValueError(f"unknown engine: {name!r} (supported: text, native-pdf)")


def _cmd_eval(args: argparse.Namespace) -> int:
    """Run a CER/WER benchmark over a manifest of samples."""
    from opendoc_ai.eval.runner import load_manifest, run_benchmark

    manifest = Path(args.manifest)
    if not manifest.is_file():
        print(f"error: manifest not found: {manifest}", file=sys.stderr)
        return 2

    try:
        samples = load_manifest(manifest, base_dir=args.base_dir)
    except Exception as exc:
        print(f"error: failed to load manifest: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    if not samples:
        print("error: manifest contains no samples", file=sys.stderr)
        return 2

    try:
        engine = _resolve_eval_engine(args.engine)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        report = run_benchmark(samples, engine)
    except Exception as exc:
        print(f"error: benchmark failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2

    aggregate = report["aggregate"]
    total = len(report["samples"])
    failed = sum(1 for s in report["samples"] if s.get("error"))
    print(f"samples:  {total}")
    print(f"scored:   {aggregate['count']}")
    print(f"failed:   {failed}")
    print(f"mean_cer: {aggregate['mean_cer']:.4f}")
    print(f"mean_wer: {aggregate['mean_wer']:.4f}")

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"wrote {out_path}")

    # Non-zero only when every sample failed (or nothing scored).
    if aggregate["count"] == 0:
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opendoc", description="OpenDoc AI CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    parse = sub.add_parser("parse", help="Parse a PDF into canonical JSON")
    parse.add_argument("source", help="Path to a PDF file")
    parse.add_argument("--json", help="Write canonical JSON to this path")
    parse.add_argument("--md", help="Also write a Markdown export to this path")
    parse.set_defaults(func=_cmd_parse)

    batch = sub.add_parser("batch", help="Parse every PDF in a directory/glob")
    batch.add_argument("source", help="Directory, glob pattern, or PDF file")
    batch.add_argument("--out", required=True, help="Output directory for .json/.md files")
    batch.set_defaults(func=_cmd_batch)

    validate = sub.add_parser("validate", help="Validate a file with the upload guard")
    validate.add_argument("file", help="Path to validate")
    validate.set_defaults(func=_cmd_validate)

    info = sub.add_parser("info", help="Print page count, size, and sha256")
    info.add_argument("file", help="Path to inspect")
    info.set_defaults(func=_cmd_info)

    eval_cmd = sub.add_parser(
        "eval",
        help="Run a CER/WER benchmark over a manifest of samples",
    )
    eval_cmd.add_argument(
        "--manifest",
        required=True,
        help="Path to a JSON/JSONL manifest of {id, path, ground_truth_text} samples",
    )
    eval_cmd.add_argument(
        "--engine",
        default="text",
        choices=("text", "native-pdf"),
        help="Extraction engine (default: text — reads UTF-8 files as-is)",
    )
    eval_cmd.add_argument(
        "--base-dir",
        help="Base directory for resolving relative sample paths (default: manifest parent)",
    )
    eval_cmd.add_argument("--out", help="Write the full JSON report to this path")
    eval_cmd.set_defaults(func=_cmd_eval)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
