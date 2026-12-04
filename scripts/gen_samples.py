"""Generate synthetic Vietnamese PDF samples and a dataset manifest.

The samples are entirely fictional: fake invoices, reports and receipts with
invented company names and round-number amounts.  No real personal data is
used.  Documents are written with PyMuPDF, so the extracted text is fully
searchable and can be used for native-PDF parsing and OCR benchmarks.

Usage::

    python scripts/gen_samples.py
    python scripts/gen_samples.py --out-dir /tmp/samples --manifest /tmp/m.json

The default output is ``datasets/samples/`` plus ``datasets/samples/manifest.json``.
The manifest follows ``datasets/manifests/schema.json`` and is also accepted by
:func:`opendoc_ai.eval.runner.load_manifest`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

try:  # PyMuPDF is a core dependency but keep the module import-safe.
    import pymupdf
except ImportError:  # pragma: no cover - exercised only without pymupdf
    pymupdf = None  # type: ignore[assignment]

GENERATOR = "scripts/gen_samples.py"
SCHEMA_VERSION = "1.0"

# Candidate Unicode fonts.  Vietnamese diacritics require a TTF with the
# Latin Extended Additional block; DejaVu/Noto cover it well.
_FONT_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "C:/Windows/Fonts/arial.ttf",
)
_BOLD_FONT_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
)

FOOTER = "Tài liệu tổng hợp – không chứa dữ liệu cá nhân thật."


# ---------------------------------------------------------------------------
# Sample definitions (deterministic, no randomness)
# ---------------------------------------------------------------------------


def _money(amount: int) -> str:
    """Format an integer amount with dots as thousands separators (vi-VN)."""

    return f"{amount:,}".replace(",", ".")


def _invoice(
    index: int,
    number: str,
    date: str,
    vendor: str,
    buyer: str,
    items: list[tuple[str, int, int]],
    vat_rate: float,
) -> dict[str, Any]:
    subtotal = sum(quantity * unit for _, quantity, unit in items)
    vat = int(round(subtotal * vat_rate))
    total = subtotal + vat

    lines: list[str] = [
        "HÓA ĐƠN BÁN HÀNG",
        vendor,
        f"Số hóa đơn: {number}",
        f"Ngày: {date}",
        f"Khách hàng: {buyer}",
        "",
        "Mặt hàng | Số lượng | Đơn giá | Thành tiền",
    ]
    for name, quantity, unit in items:
        lines.append(f"{name} | {quantity} | {_money(unit)} | {_money(quantity * unit)}")
    lines.extend(
        [
            "",
            f"Tạm tính: {_money(subtotal)} VND",
            f"Thuế GTGT ({int(vat_rate * 100)}%): {_money(vat)} VND",
            f"Tổng thanh toán: {_money(total)} VND",
            FOOTER,
        ]
    )

    fields = {
        "invoice_number": number,
        "issue_date": _iso_date(date),
        "vendor": vendor,
        "buyer": buyer,
        "subtotal": str(subtotal),
        "vat_amount": str(vat),
        "total_amount": str(total),
        "currency": "VND",
    }
    return {
        "id": f"synthetic-invoice-{index:03d}",
        "filename": f"invoice_{index:03d}.pdf",
        "split": "test",
        "document_type": "invoice",
        "language": "vi",
        "lines": lines,
        "fields": fields,
    }


def _report(
    index: int,
    title: str,
    department: str,
    period: str,
    metrics: list[str],
) -> dict[str, Any]:
    lines: list[str] = [title, department, f"Kỳ báo cáo: {period}", ""]
    lines.extend(metrics)
    lines.append(FOOTER)

    fields: dict[str, Any] = {
        "title": title,
        "department": department,
        "period": period,
    }
    for metric in metrics:
        key, _, value = metric.partition(":")
        if value:
            fields[_slug(key)] = value.strip()
    return {
        "id": f"synthetic-report-{index:03d}",
        "filename": f"report_{index:03d}.pdf",
        "split": "val" if index == 1 else "test",
        "document_type": "report",
        "language": "vi",
        "lines": lines,
        "fields": fields,
    }


def _receipt(index: int, code: str, date: str, items: list[tuple[str, int]]) -> dict[str, Any]:
    total = sum(price for _, price in items)
    lines: list[str] = [
        "PHIẾU THU TIỀN",
        f"Mã phiếu: {code}",
        f"Ngày: {date}",
        "",
    ]
    for name, price in items:
        lines.append(f"{name}: {_money(price)} VND")
    lines.extend(["", f"Tổng cộng: {_money(total)} VND", FOOTER])
    return {
        "id": f"synthetic-receipt-{index:03d}",
        "filename": f"receipt_{index:03d}.pdf",
        "split": "test",
        "document_type": "receipt",
        "language": "vi",
        "lines": lines,
        "fields": {
            "receipt_code": code,
            "issue_date": _iso_date(date),
            "total_amount": str(total),
            "currency": "VND",
        },
    }


def _iso_date(ddmmyyyy: str) -> str:
    day, month, year = ddmmyyyy.split("/")
    return f"{year}-{month}-{day}"


def _slug(text: str) -> str:
    replacements = {
        "đ": "d",
        "Đ": "d",
        " ": "_",
    }
    out = text.strip().lower()
    for src, dst in replacements.items():
        out = out.replace(src, dst)
    return "".join(ch for ch in out if ch.isalnum() or ch == "_")


def build_samples() -> list[dict[str, Any]]:
    """Return the ten synthetic sample definitions (no file I/O)."""

    samples: list[dict[str, Any]] = [
        # invoice_001 / report_001 reuse the ids and paths shown in example.json;
        # the generated text is richer (adds buyer/table/footer lines).
        _invoice(
            1,
            "HD-2026-0001",
            "01/03/2026",
            "Công ty TNHH Mẫu An Phú",
            "Công ty CP Thử Nghiệm Bình Minh",
            [("Dịch vụ tư vấn", 1, 3_000_000)],
            0.10,
        ),
        _invoice(
            2,
            "HD-2026-0142",
            "12/03/2026",
            "Công ty TNHH Văn Phòng Xanh",
            "Trường THCS Hòa Bình",
            [("Giấy in A4", 20, 65_000), ("Mực in đen", 4, 320_000)],
            0.10,
        ),
        _invoice(
            3,
            "HD-2026-0287",
            "25/04/2026",
            "Cửa hàng Thiết Bị Minh Khai",
            "Công ty TNHH Xây Dựng Đông Á",
            [("Máy tính xách tay", 2, 15_500_000), ("Chuột không dây", 5, 250_000)],
            0.08,
        ),
        _invoice(
            4,
            "HD-2026-0310",
            "02/05/2026",
            "Công ty CP Dịch Vụ Sao Mai",
            "Hợp tác xã Nông nghiệp Tân Thịnh",
            [("Phí bảo trì", 12, 450_000), ("Vật tư thay thế", 3, 780_000)],
            0.10,
        ),
        _invoice(
            5,
            "HD-2026-0441",
            "18/06/2026",
            "Nhà sách Trí Tuệ",
            "Trung tâm Giáo dục Ánh Dương",
            [("Sách giáo khoa", 40, 95_000), ("Vở học sinh", 120, 12_000)],
            0.05,
        ),
        _report(
            1,
            "BÁO CÁO TỔNG KẾT QUÝ I",
            "Phòng Kinh doanh",
            "Quý I năm 2026",
            ["Doanh thu đạt 125% kế hoạch.", "Chi phí vận hành giảm 8%."],
        ),
        _report(
            2,
            "BÁO CÁO TÀI CHÍNH THÁNG 4",
            "Phòng Kế toán",
            "Tháng 4 năm 2026",
            ["Tổng thu: 1.850.000.000 VND", "Tổng chi: 1.320.000.000 VND", "Lợi nhuận: 530.000.000 VND"],
        ),
        _report(
            3,
            "BÁO CÁO NHÂN SỰ NỬA ĐẦU NĂM",
            "Phòng Nhân sự",
            "Sáu tháng đầu năm 2026",
            ["Nhân viên mới: 24 người", "Tỷ lệ nghỉ việc: 4,5%", "Số phòng ban: 8"],
        ),
        _report(
            4,
            "BÁO CÁO CHẤT LƯỢNG DỊCH VỤ",
            "Phòng Chăm sóc Khách hàng",
            "Quý II năm 2026",
            ["Điểm hài lòng trung bình: 4,6/5", "Số khiếu nại: 37", "Thời gian phản hồi trung bình: 2,1 giờ"],
        ),
        _receipt(1, "PT-2026-0099", "30/06/2026", [("Phí gửi xe", 50_000), ("Phí photo tài liệu", 120_000)]),
    ]
    return samples


# ---------------------------------------------------------------------------
# PDF rendering
# ---------------------------------------------------------------------------


def _pick_font(candidates: tuple[str, ...], fallback: str) -> Any:
    if pymupdf is None:  # pragma: no cover
        raise RuntimeError("PyMuPDF is required to generate samples: pip install pymupdf")
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            try:
                return pymupdf.Font(fontfile=str(path))
            except Exception:  # pragma: no cover - corrupt font file
                continue
    return pymupdf.Font(fontname=fallback)


def _fonts() -> tuple[Any, Any]:
    regular = _pick_font(_FONT_CANDIDATES, "helv")
    bold = _pick_font(_BOLD_FONT_CANDIDATES, "hebo")
    return regular, bold


def render_pdf(path: Path, lines: list[str], *, title: str) -> None:
    """Render ``lines`` into a single-page A4 PDF at ``path``."""

    if pymupdf is None:  # pragma: no cover
        raise RuntimeError("PyMuPDF is required to generate samples: pip install pymupdf")

    regular, bold = _fonts()
    document = pymupdf.open()
    page = document.new_page(width=595, height=842)

    # Thin decorative rule under the title, purely visual.
    page.draw_line(pymupdf.Point(56, 68), pymupdf.Point(539, 68), color=(0.6, 0.6, 0.6), width=1)

    y = 56.0
    for position, line in enumerate(lines):
        if not line:
            y += 12.0
            continue
        is_title = position == 0
        font = bold if is_title else regular
        size = 16.0 if is_title else 11.0
        writer = pymupdf.TextWriter(page.rect)
        writer.append((56, y), line, font=font, fontsize=size)
        writer.write_text(page)
        y += 24.0 if is_title else 19.0

    page.draw_line(pymupdf.Point(56, 812), pymupdf.Point(539, 812), color=(0.8, 0.8, 0.8), width=0.5)

    document.set_metadata(
        {
            "title": title,
            "author": "OpenDoc AI synthetic generator",
            "subject": "Synthetic Vietnamese document",
            "keywords": "synthetic, vietnamese, opendoc",
            "creator": GENERATOR,
            "producer": "PyMuPDF",
        }
    )
    # Embed only the glyphs actually used (~1.5 MB full font -> a few KB).
    try:
        document.subset_fonts()
    except Exception:  # pragma: no cover - older PyMuPDF builds
        pass
    document.save(str(path), garbage=4, deflate=True)
    document.close()


# ---------------------------------------------------------------------------
# Manifest + orchestration
# ---------------------------------------------------------------------------


def sample_to_manifest_entry(sample: dict[str, Any]) -> dict[str, Any]:
    """Convert an internal sample definition into a schema-valid entry."""

    return {
        "id": sample["id"],
        "path": sample["filename"],
        "split": sample["split"],
        "license": "synthetic",
        "source": GENERATOR,
        "document_type": sample["document_type"],
        "language": sample["language"],
        "ground_truth_text": "\n".join(sample["lines"]),
        "ground_truth_fields": sample["fields"],
    }


def generate(
    out_dir: Path | str,
    manifest_path: Path | str | None = None,
) -> Path:
    """Write the PDFs and manifest; return the manifest path.

    Files are produced deterministically, so re-running overwrites them with
    byte-identical content (aside from PDF metadata timestamps, which are not
    set).
    """

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = []
    for sample in build_samples():
        render_pdf(out / sample["filename"], sample["lines"], title=sample["lines"][0])
        entries.append(sample_to_manifest_entry(sample))

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "name": "opendoc-synthetic-vi",
        "description": (
            "Ten synthetic Vietnamese invoices, reports and one receipt. "
            "Generated for pipeline and OCR evaluation; contains no real personal data."
        ),
        "generator": GENERATOR,
        "samples": entries,
    }

    target = Path(manifest_path) if manifest_path is not None else out / "manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=repo_root / "datasets" / "samples",
        help="Directory for generated PDFs (default: datasets/samples).",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=None,
        help="Manifest path (default: <out-dir>/manifest.json).",
    )
    args = parser.parse_args(argv)

    try:
        manifest_path = generate(args.out_dir, args.manifest)
    except RuntimeError as exc:  # missing PyMuPDF
        print(f"error: {exc}", file=sys.stderr)
        return 1

    count = len(build_samples())
    print(f"generated {count} PDFs in {Path(args.out_dir).resolve()}")
    print(f"manifest: {manifest_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
