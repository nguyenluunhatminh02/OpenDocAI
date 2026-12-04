"""Command-line entry point.

    opendoc parse document.pdf --json out.json --md out.md
    opendoc batch ./pdfs --out ./out
    opendoc validate document.pdf
    opendoc info document.pdf
"""

from __future__ import annotations

import argparse
import glob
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

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
