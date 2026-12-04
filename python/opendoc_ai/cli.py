"""Command-line entry point.

    opendoc parse document.pdf --json out.json --md out.md
"""

from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

from opendoc_ai.engines.native_pdf import NativePdfEngine
from opendoc_ai.export.markdown import to_markdown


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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="opendoc", description="OpenDoc AI CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    parse = sub.add_parser("parse", help="Parse a PDF into canonical JSON")
    parse.add_argument("source", help="Path to a PDF file")
    parse.add_argument("--json", help="Write canonical JSON to this path")
    parse.add_argument("--md", help="Also write a Markdown export to this path")
    parse.set_defaults(func=_cmd_parse)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
