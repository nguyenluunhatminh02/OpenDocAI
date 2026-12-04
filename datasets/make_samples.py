"""Generate synthetic varied PDF samples and an enriched manifest.

Produces 12 fictional PDFs covering Master Plan §15.3 benchmark groups:
multi-column layouts, borderless tables, header/footer contamination,
Vietnamese-English mixed text, and slight rotation/skew. Content is fully
synthetic (fake companies, round numbers, invented IDs) — no real personal
data, no third-party copyrighted text.

Usage::

    python datasets/make_samples.py
    python datasets/make_samples.py --out-dir /tmp/varied

Default output: ``datasets/samples/varied/`` (PDFs + manifest.json).

Manifest entries carry: id, path, split, license, source, document_type,
category, language, ground_truth_text, ground_truth_fields — per schema
``datasets/manifests/schema.json`` and annotation guidelines
``datasets/annotation-guidelines/README.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

try:
    import pymupdf
except ImportError:  # pragma: no cover
    pymupdf = None  # type: ignore[assignment]

GENERATOR = "datasets/make_samples.py"
SCHEMA_VERSION = "1.0"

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

DISCLAIMER = "Fictional synthetic document for testing only."

# Page geometry (points, A4)
PAGE_W, PAGE_H = 595.0, 842.0
MARGIN_X = 56.0
CONTENT_W = PAGE_W - 2 * MARGIN_X  # 483


# ---------------------------------------------------------------------------
# Sample definitions
# ---------------------------------------------------------------------------


def _block(
    kind: str,
    text: str,
    *,
    role: str = "body",
    column: int = 0,
    size: float | None = None,
    style: str = "regular",
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": kind,
        "text": text,
        "role": role,
        "column": column,
        "style": style,
    }
    if size is not None:
        entry["size"] = size
    return entry


def _make_sample(
    index: int,
    *,
    prefix: str,
    doc_type: str,
    category: str,
    language: str,
    layout: str,
    blocks: list[dict[str, Any]],
    fields: dict[str, Any],
    pages: int = 1,
    skew_deg: float = 0.0,
    split: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    reading = [b["text"] for b in blocks]
    return {
        "id": f"varied-{prefix}-{index:03d}",
        "filename": f"{prefix}_{index:03d}.pdf",
        "split": split or "test",
        "document_type": doc_type,
        "category": category,
        "language": language,
        "layout": layout,
        "blocks": blocks,
        "reading": reading,
        "ground_truth_text": "\n".join(reading),
        "fields": fields,
        "pages": pages,
        "skew_deg": skew_deg,
        "layout_note": note,
    }


def build_samples() -> list[dict[str, Any]]:
    """Return 12 varied synthetic sample definitions (no file I/O)."""

    return [
        # 1 — multi-column report (column-major reading order)
        _make_sample(
            1,
            prefix="multicol",
            doc_type="report",
            category="multi_column",
            language="vi",
            layout="two_columns",
            note="Two-column text flow: column 1 then column 2 (reading order).",
            blocks=[
                _block("title", "BÁO CÁO THỊ TRƯỜNG NGÀNH CÔNG NGHỆ", role="title", size=15),
                _block("header", "Công ty TNHH Mẫu Mê Linh — Tài liệu nội bộ", role="header"),
                _block("paragraph", "Nền kinh tế số duy trì tốc độ tăng trưởng ổn định trong quý.", column=0),
                _block("paragraph", "Các doanh nghiệp nhỏ chuyển đổi dần sang mô hình trực tuyến.", column=0),
                _block("paragraph", "Doanh thu thương mại điện tử tăng trưởng hai chữ số mỗi năm.", column=0),
                _block("section_heading", "Xu hướng chính", column=0),
                _block("list_item", "Tăng cường hạ tầng dữ liệu vùng nông thôn", column=0),
                _block("list_item", "Mở rộng thanh toán số không tiền mặt", column=0),
                _block("paragraph", "Hạ tầng băng thông rộng phủ sóng phần lớn khu vực đô thị.", column=1),
                _block("paragraph", "Chi phí lưu trữ giảm tạo điều kiện cho doanh nghiệp vừa và nhỏ.", column=1),
                _block("section_heading", "Rủi ro cần theo dõi", column=1),
                _block("list_item", "Biến động tỷ giá ảnh hưởng chi phí nhập khẩu", column=1),
                _block("list_item", "Thiếu hụt nhân lực kỹ thuật cấp cao", column=1),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={"title": "BÁO CÁO THỊ TRƯỜNG NGÀNH CÔNG NGHỆ", "columns": "2"},
        ),
        # 2 — two-column English report
        _make_sample(
            2,
            prefix="multicol",
            doc_type="report",
            category="multi_column",
            language="en",
            layout="two_columns",
            blocks=[
                _block("title", "Quarterly Operations Review", role="title", size=15),
                _block("header", "Meridian Logistics Ltd — Internal", role="header"),
                _block("paragraph", "Throughput improved across all distribution hubs this quarter.", column=0),
                _block("paragraph", "Average dwell time fell after the warehouse scheduling update.", column=0),
                _block("section_heading", "Key metrics", column=0),
                _block("list_item", "On-time dispatch rate 96 percent", column=0),
                _block("list_item", "Damage claims down 12 percent year over year", column=0),
                _block("paragraph", "Fleet utilisation reached 87 percent despite seasonal demand.", column=1),
                _block("paragraph", "Energy consumption per pallet decreased slightly.", column=1),
                _block("section_heading", "Next steps", column=1),
                _block("list_item", "Pilot automated sorting line in Q4", column=1),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={"title": "Quarterly Operations Review", "columns": "2"},
        ),
        # 3 — single-column Vietnamese report with header/footer
        _make_sample(
            3,
            prefix="report",
            doc_type="report",
            category="with_headers_footers",
            language="vi",
            layout="single_column",
            note="Repeated header and footer lines must be labeled header/footer.",
            blocks=[
                _block("header", "Công ty TNHH Vệ Tinh Mẫu — Báo cáo vận hành", role="header"),
                _block("title", "BÁO CÁO VẬN HÀNH THÁNG 6", role="title", size=16),
                _block("section_heading", "Tổng quan"),
                _block("paragraph", "Hoạt động vận hành ổn định trong tháng, không xảy ra sự cố nghiêm trọng."),
                _block("paragraph", "Đội kỹ thuật hoàn thành bảo trì định kỳ cho toàn bộ thiết bị trọng yếu."),
                _block("section_heading", "Số liệu nổi bật"),
                _block("list_item", "Thời gian hoạt động trung bình: 99,2%"),
                _block("list_item", "Sự cố kỹ thuật: 3 (mức nhẹ)"),
                _block("list_item", "Số phiếu hỗ trợ đã xử lý: 148"),
                _block("paragraph", "Kế hoạch tháng tới tập trung vào tối ưu quy trình ghi nhận sự cố."),
                _block("footer", "Trang 1/1 — " + DISCLAIMER, role="footer"),
                _block("page_number", "Trang 1/1", role="page_number"),
            ],
            fields={"title": "BÁO CÁO VẬN HÀNH THÁNG 6", "downtime_percent": "99.2"},
        ),
        # 4 — bilingual (vi-en) formal contract
        _make_sample(
            4,
            prefix="contract",
            doc_type="contract",
            category="vi_en_mixed",
            language="vi-en",
            layout="single_column",
            note="Vietnamese clauses interleaved with English clauses.",
            blocks=[
                _block("title", "HỢP ĐỒNG THUÊ DỊCH VỤ / SERVICE AGREEMENT", role="title", size=14),
                _block("header", "Đơn vị thuê: Công ty TNHH Mẫu Mê Linh / Client: Me Linh Sample Co., Ltd", role="header"),
                _block("section_heading", "Điều 1. Phạm vi công việc / Article 1. Scope"),
                _block("paragraph", "Bên A cung cấp dịch vụ tư vấn chuyển đổi số cho Bên B."),
                _block("paragraph", "Party A shall deliver digital transformation advisory services to Party B."),
                _block("section_heading", "Điều 2. Thời hạn / Article 2. Term"),
                _block("paragraph", "Hợp đồng có hiệu lực từ ngày 01/07/2026 đến hết ngày 31/12/2026."),
                _block("paragraph", "The Agreement is effective from July 1, 2026 until December 31, 2026."),
                _block("section_heading", "Điều 3. Phí dịch vụ / Article 3. Fees"),
                _block("paragraph", "Tổng phí dịch vụ: 450.000.000 VND (bốn trăm năm mươi triệu đồng)."),
                _block("paragraph", "Total service fee: VND 450,000,000 (four hundred fifty million dong)."),
                _block("footer", "Hai bản có giá trị pháp lý như nhau / Both copies carry equal legal force.", role="footer"),
            ],
            fields={
                "title": "HỢP ĐỒNG THUÊ DỊCH VỤ / SERVICE AGREEMENT",
                "effective_date": "2026-07-01",
                "end_date": "2026-12-31",
                "total_fee_vnd": "450000000",
            },
        ),
        # 5 — mixed-language form / key-value
        _make_sample(
            5,
            prefix="form",
            doc_type="form",
            category="vi_en_mixed",
            language="vi-en",
            layout="single_column",
            note="Labeled key-value fields in both languages.",
            blocks=[
                _block("title", "PHIẾU ĐĂNG KÝ DỊCH VỤ / SERVICE REGISTRATION FORM", role="title", size=13),
                _block("header", "Bộ phận tiếp nhận / Receiving desk — Số 12, Đường Mẫu, Hà Nội", role="header"),
                _block("key_value", "Họ và tên / Full name: Nguyễn Văn An"),
                _block("key_value", "Ngày sinh / Date of birth: 15/03/1990"),
                _block("key_value", "Số điện thoại / Phone: 0900 000 123"),
                _block("key_value", "Email: an.nguyen@mau.example"),
                _block("key_value", "Địa chỉ / Address: 45 Đường Hoa, Quận Mẫu, TP. Mẫu"),
                _block("key_value", "Loại hình dịch vụ / Service type: Tư vấn số / Digital consulting"),
                _block("key_value", "Thời gian mong muốn / Preferred schedule: Thứ Hai đến Thứ Sáu / Mon–Fri"),
                _block("paragraph", "Tôi xác nhận các thông tin trên là chính xác. / I confirm the information above is accurate."),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={
                "full_name": "Nguyễn Văn An",
                "phone": "0900 000 123",
                "email": "an.nguyen@mau.example",
            },
        ),
        # 6 — borderless table (spacing-based columns)
        _make_sample(
            6,
            prefix="borderless",
            doc_type="report",
            category="borderless_table",
            language="vi",
            layout="borderless_table",
            note="Table rendered without grid lines; alignment carries structure.",
            blocks=[
                _block("title", "BẢNG CHI PHÍ VẬN HÀNH KHÔNG VIỀN", role="title", size=14),
                _block("header", "Phòng Kế toán — Mẫu nội bộ", role="header"),
                _block("table", "Hạng mục          | Số lượng | Đơn giá   | Thành tiền"),
                _block("table_row", "Điện năng         | 1200 kWh | 1.850     | 2.220.000"),
                _block("table_row", "Nước sạch        | 85 m3    | 12.000    | 1.020.000"),
                _block("table_row", "Văn phòng phẩm   | 1 bộ     | 3.500.000 | 3.500.000"),
                _block("table_row", "Bảo trì thiết bị  | 2 lần    | 1.250.000 | 2.500.000"),
                _block("paragraph", "Ghi chú: Đơn giá đã bao gồm thuế giá trị gia tăng theo quy định hiện hành."),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={"table_name": "chi_phi_van_hanh", "currency": "VND", "row_count": "4"},
        ),
        # 7 — dense table
        _make_sample(
            7,
            prefix="table",
            doc_type="report",
            category="dense_table",
            language="vi",
            layout="bordered_table",
            note="Many rows/columns, bordered grid.",
            blocks=[
                _block("title", "BẢNG THEO DÕI TIẾN ĐỘ DỰ ÁN (DENSE)", role="title", size=13),
                _block("table", "Mã    | Hạng mục              | Bắt đầu    | Kết thúc    | Trạng thái | Tiến độ"),
                _block("table_row", "P-01 | Khảo sát hiện trạng    | 01/04/2026 | 15/04/2026  | Hoàn thành | 100%"),
                _block("table_row", "P-02 | Thiết kế giải pháp     | 16/04/2026 | 30/05/2026  | Hoàn thành | 100%"),
                _block("table_row", "P-03 | Phát triển lõi         | 01/05/2026 | 20/07/2026  | Đang chạy  | 72%"),
                _block("table_row", "P-04 | Tích hợp hệ thống      | 21/07/2026 | 15/09/2026  | Đang chạy  | 35%"),
                _block("table_row", "P-05 | Kiểm thử toàn diện    | 16/09/2026 | 10/10/2026  | Chưa bắt đầu | 0%"),
                _block("table_row", "P-06 | Đào tạo người dùng    | 11/10/2026 | 25/10/2026  | Chưa bắt đầu | 0%"),
                _block("table_row", "P-07 | Vận hành thử nghiệm   | 26/10/2026 | 15/11/2026  | Chưa bắt đầu | 0%"),
                _block("table_row", "P-08 | Bàn giao chính thức    | 16/11/2026 | 30/11/2026  | Chưa bắt đầu | 0%"),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={"project_code": "P-01..P-08", "row_count": "8"},
        ),
        # 8 — plain invoice
        _make_sample(
            8,
            prefix="invoice",
            doc_type="invoice",
            category="digital_pdf",
            language="vi",
            layout="single_column",
            blocks=[
                _block("title", "HÓA ĐƠN BÁN HÀNG", role="title", size=16),
                _block("header", "Công ty TNHH Mẫu An Phú — MST 0100000001", role="header"),
                _block("key_value", "Số hóa đơn: HD-2026-0888"),
                _block("key_value", "Ngày: 15/08/2026"),
                _block("key_value", "Khách hàng: Trường THCS Mẫu Lập"),
                _block("table", "Mặt hàng            | Số lượng | Đơn giá    | Thành tiền"),
                _block("table_row", "Giấy in A4          | 30       | 65.000     | 1.950.000"),
                _block("table_row", "Mực in đen          | 6        | 320.000    | 1.920.000"),
                _block("table_row", "Bút xóa             | 24       | 12.000     | 288.000"),
                _block("paragraph", "Tạm tính: 4.158.000 VND"),
                _block("paragraph", "Thuế GTGT (10%): 415.800 VND"),
                _block("paragraph", "Tổng thanh toán: 4.573.800 VND"),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={
                "invoice_number": "HD-2026-0888",
                "issue_date": "2026-08-15",
                "vendor": "Công ty TNHH Mẫu An Phú",
                "total_amount": "4573800",
                "currency": "VND",
            },
        ),
        # 9 — English report
        _make_sample(
            9,
            prefix="report",
            doc_type="report",
            category="digital_pdf",
            language="en",
            layout="single_column",
            blocks=[
                _block("title", "Annual Sustainability Summary", role="title", size=15),
                _block("header", "Harbor Green Energy Co — Public summary", role="header"),
                _block("section_heading", "Overview"),
                _block("paragraph", "Renewable generation supplied 64 percent of total output this year."),
                _block("paragraph", "Grid stability remained within national tolerance bands throughout."),
                _block("section_heading", "Highlights"),
                _block("list_item", "Installed capacity grew by 180 megawatts"),
                _block("list_item", "Community programme reached 12 districts"),
                _block("list_item", "Safety incident rate improved by 31 percent"),
                _block("paragraph", "The full technical annex is available on request from the office."),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={"title": "Annual Sustainability Summary", "renewable_share_percent": "64"},
        ),
        # 10 — receipt
        _make_sample(
            10,
            prefix="receipt",
            doc_type="receipt",
            category="digital_pdf",
            language="vi",
            layout="single_column",
            blocks=[
                _block("title", "PHIẾU THU TIỀN DỊCH VỤ", role="title", size=15),
                _block("key_value", "Mã phiếu: PT-2026-0455"),
                _block("key_value", "Ngày: 20/09/2026"),
                _block("key_value", "Đơn vị: Trung tâm Giáo dục Ánh Dương"),
                _block("paragraph", "Phí đào tạo nội bộ: 2.500.000 VND"),
                _block("paragraph", "Tài liệu in: 350.000 VND"),
                _block("paragraph", "Phí quản lý: 150.000 VND"),
                _block("paragraph", "Tổng cộng: 3.000.000 VND"),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={
                "receipt_code": "PT-2026-0455",
                "issue_date": "2026-09-20",
                "total_amount": "3000000",
                "currency": "VND",
            },
        ),
        # 11 — slightly skewed scanned-style form
        _make_sample(
            11,
            prefix="skew",
            doc_type="form",
            category="rotated_skewed",
            language="vi",
            layout="single_column",
            skew_deg=1.4,
            note="Slight 1.4 degree rotation applied to body text (scan skew simulation).",
            blocks=[
                _block("title", "PHIẾU GHI NHẬN YÊU CẦU HỖ TRỢ", role="title", size=15),
                _block("header", "Bộ phận Chăm sóc khách hàng — Đường dây mẫu", role="header"),
                _block("key_value", "Mã yêu cầu: YC-2026-1024"),
                _block("key_value", "Ngày tiếp nhận: 02/10/2026"),
                _block("key_value", "Khách hàng: Hợp tác xã Nông nghiệp Tân Thịnh"),
                _block("key_value", "Kênh: Điện thoại / Phone"),
                _block("paragraph", "Nội dung: Khách hàng phản hồi chậm trễ khiếu nại về chất lượng dịch vụ."),
                _block("paragraph", "Mức độ ưu tiên: Cao / High"),
                _block("paragraph", "Nhân viên tiếp nhận: Trần Thị Mai"),
                _block("footer", DISCLAIMER, role="footer"),
            ],
            fields={
                "request_code": "YC-2026-1024",
                "priority": "Cao / High",
                "received_date": "2026-10-02",
            },
        ),
        # 12 — mixed-language contract variant, skewed
        _make_sample(
            12,
            prefix="skew_contract",
            doc_type="contract",
            category="vi_en_mixed",
            language="vi-en",
            layout="single_column",
            skew_deg=-1.2,
            split="val",
            note="Vietnamese-English clauses with slight negative rotation (skew).",
            blocks=[
                _block("title", "PHỤ LỤC HỢP ĐỒNG SỐ 02 / CONTRACT ANNEX 02", role="title", size=13),
                _block("header", "Ghép với Hợp đồng dịch vụ / Annex to the Service Agreement", role="header"),
                _block("section_heading", "Mục 1. Phạm vi bổ sung / Section 1. Additional scope"),
                _block("paragraph", "Bên A bổ sung dịch vụ đào tạo người dùng cuối trong quý IV."),
                _block("paragraph", "Party A adds end-user training services during the fourth quarter."),
                _block("section_heading", "Mục 2. Ngân sách / Section 2. Budget"),
                _block("paragraph", "Ngân sách đào tạo: 120.000.000 VND (một trăm hai mươi triệu đồng)."),
                _block("paragraph", "Training budget: VND 120,000,000 (one hundred twenty million dong)."),
                _block("footer", "Phụ lục này có hiệu lực từ ngày ký / This annex is effective from signature date.", role="footer"),
            ],
            fields={
                "annex_number": "02",
                "training_budget_vnd": "120000000",
                "language_mix": "vi-en",
            },
        ),
    ]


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
            except Exception:  # pragma: no cover
                continue
    return pymupdf.Font(fontname=fallback)


def _fonts() -> tuple[Any, Any]:
    return _pick_font(_FONT_CANDIDATES, "helv"), _pick_font(_BOLD_FONT_CANDIDATES, "hebo")


def _rotate_matrix(degrees: float) -> Any:
    """Return a pure PyMuPDF Matrix that rotates by ``degrees``.

    Combined with ``write_text(page, morph=(pivot, matrix))`` using the page
    centre as pivot, this simulates slight scan skew while keeping the text
    layer intact.
    """

    rad = math.radians(degrees)
    cos_a, sin_a = math.cos(rad), math.sin(rad)
    return pymupdf.Matrix(cos_a, sin_a, -sin_a, cos_a, 0, 0)


def _morph_for(skew_deg: float) -> tuple[Any, Any] | None:
    if abs(skew_deg) < 1e-9:
        return None
    pivot = pymupdf.Point(PAGE_W / 2, PAGE_H / 2)
    return (pivot, _rotate_matrix(skew_deg))


def _wrap(text: str, max_chars: int) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        if not current:
            current = word
        elif len(current) + 1 + len(word) <= max_chars:
            current = f"{current} {word}"
        else:
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines or [""]


def _render_blocks_two_column(
    page: Any,
    blocks: list[dict[str, Any]],
    *,
    regular: Any,
    bold: Any,
    morph: tuple[Any, Any] | None,
) -> None:
    col_gap = 18.0
    col_w = (CONTENT_W - col_gap) / 2
    col_x = {0: MARGIN_X, 1: MARGIN_X + col_w + col_gap}
    col_y = {0: 110.0, 1: 110.0}

    for block in blocks:
        kind = block.get("kind", "paragraph")
        role = block.get("role", "body")
        text = block["text"]

        if kind == "header" or role == "header":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, 36), text, font=regular, fontsize=8.5)
            writer.write_text(page, morph=morph)
            page.draw_line(
                pymupdf.Point(MARGIN_X, 44),
                pymupdf.Point(PAGE_W - MARGIN_X, 44),
                color=(0.7, 0.7, 0.7),
                width=0.5,
            )
            continue
        if kind == "footer" or role == "footer":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, PAGE_H - 34), text, font=regular, fontsize=8.5)
            writer.write_text(page, morph=morph)
            page.draw_line(
                pymupdf.Point(MARGIN_X, PAGE_H - 44),
                pymupdf.Point(PAGE_W - MARGIN_X, PAGE_H - 44),
                color=(0.7, 0.7, 0.7),
                width=0.5,
            )
            continue
        if kind == "title" or role == "title":
            size = float(block.get("size", 15))
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, 72), text, font=bold, fontsize=size)
            writer.write_text(page, morph=morph)
            page.draw_line(
                pymupdf.Point(MARGIN_X, 80),
                pymupdf.Point(PAGE_W - MARGIN_X, 80),
                color=(0.6, 0.6, 0.6),
                width=0.8,
            )
            continue

        col = int(block.get("column", 0))
        x = col_x[col]
        y = col_y[col]
        size = 12.0 if kind == "section_heading" else 10.5
        font = bold if block.get("style") == "bold" or kind == "section_heading" else regular
        max_chars = max(20, int(col_w / (size * 0.55)))
        for line in _wrap(text, max_chars):
            writer = pymupdf.TextWriter(page.rect)
            writer.append((x, y), line, font=font, fontsize=size)
            writer.write_text(page, morph=morph)
            y += size + 4.5
        col_y[col] = y + (8 if kind == "section_heading" else 6)


def _render_blocks_single_column(
    page: Any,
    blocks: list[dict[str, Any]],
    *,
    regular: Any,
    bold: Any,
    morph: tuple[Any, Any] | None,
) -> None:
    y = 72.0
    max_chars = 95

    for block in blocks:
        role = block.get("role", "body")
        kind = block.get("kind", "paragraph")
        style = block.get("style", "regular")
        is_bold = style == "bold" or role in {"title", "section_heading"} or kind in {"title", "section_heading", "table"}
        font = bold if is_bold else regular
        size = float(block.get("size", 15 if role == "title" else 10.5))
        text = block["text"]

        if role == "header":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, 36), text, font=regular, fontsize=8.5)
            writer.write_text(page, morph=morph)
            page.draw_line(
                pymupdf.Point(MARGIN_X, 44),
                pymupdf.Point(PAGE_W - MARGIN_X, 44),
                color=(0.7, 0.7, 0.7),
                width=0.5,
            )
            continue
        if role == "footer":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, PAGE_H - 34), text, font=regular, fontsize=8.5)
            writer.write_text(page, morph=morph)
            page.draw_line(
                pymupdf.Point(MARGIN_X, PAGE_H - 44),
                pymupdf.Point(PAGE_W - MARGIN_X, PAGE_H - 44),
                color=(0.7, 0.7, 0.7),
                width=0.5,
            )
            continue
        if role == "page_number":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, PAGE_H - 54), text, font=regular, fontsize=9)
            writer.write_text(page, morph=morph)
            continue

        if role == "title":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, y), text, font=font, fontsize=size)
            writer.write_text(page, morph=morph)
            page.draw_line(
                pymupdf.Point(MARGIN_X, y + 6),
                pymupdf.Point(PAGE_W - MARGIN_X, y + 6),
                color=(0.55, 0.55, 0.55),
                width=1.0,
            )
            y += size + 16
            continue

        if role == "section_heading":
            y += 6
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, y), text, font=font, fontsize=12)
            writer.write_text(page, morph=morph)
            y += 18
            continue

        if role in {"list", "list_item"}:
            bullet = "• " if kind == "list_item" else ""
            for line in _wrap(bullet + text, max_chars):
                writer = pymupdf.TextWriter(page.rect)
                writer.append((MARGIN_X + 8, y), line, font=regular, fontsize=10.5)
                writer.write_text(page, morph=morph)
                y += 15
            y += 2
            continue

        if role == "key_value":
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, y), text, font=regular, fontsize=10.5)
            writer.write_text(page, morph=morph)
            y += 16
            continue

        # table / table_row / paragraph
        if kind in {"table", "table_row"} or role in {"table", "table_row"}:
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X + 4, y), text, font=font, fontsize=9.5)
            writer.write_text(page, morph=morph)
            y += 14
            if kind == "table":
                page.draw_line(
                    pymupdf.Point(MARGIN_X, y - 3),
                    pymupdf.Point(PAGE_W - MARGIN_X, y - 3),
                    color=(0.4, 0.4, 0.4),
                    width=0.8,
                )
                y += 4
            continue

        for line in _wrap(text, max_chars):
            writer = pymupdf.TextWriter(page.rect)
            writer.append((MARGIN_X, y), line, font=regular, fontsize=10.5)
            writer.write_text(page, morph=morph)
            y += 15
        y += 6


def render_sample_pdf(path: Path, sample: dict[str, Any]) -> None:
    """Render one sample definition to a PDF at ``path``."""

    if pymupdf is None:  # pragma: no cover
        raise RuntimeError("PyMuPDF is required to generate samples: pip install pymupdf")

    regular, bold = _fonts()
    document = pymupdf.open()
    page = document.new_page(width=PAGE_W, height=PAGE_H)

    morph = _morph_for(float(sample.get("skew_deg", 0.0)))

    layout = sample["layout"]
    blocks = sample["blocks"]
    if layout == "two_columns":
        _render_blocks_two_column(page, blocks, regular=regular, bold=bold, morph=morph)
    else:
        _render_blocks_single_column(page, blocks, regular=regular, bold=bold, morph=morph)

    document.set_metadata(
        {
            "title": sample["reading"][0][:80] if sample["reading"] else sample["filename"],
            "author": "OpenDoc AI synthetic generator",
            "subject": f"Synthetic {sample['category']} sample",
            "keywords": f"synthetic, {sample['language']}, {sample['category']}",
            "creator": GENERATOR,
            "producer": "PyMuPDF",
        }
    )
    try:
        document.subset_fonts()
    except Exception:  # pragma: no cover
        pass
    document.save(str(path), garbage=4, deflate=True)
    document.close()


# ---------------------------------------------------------------------------
# Manifest + orchestration
# ---------------------------------------------------------------------------


def sample_to_manifest_entry(sample: dict[str, Any]) -> dict[str, Any]:
    """Convert a sample definition into a schema-valid manifest entry."""

    return {
        "id": sample["id"],
        "path": sample["filename"],
        "split": sample["split"],
        "license": "synthetic",
        "source": GENERATOR,
        "document_type": sample["document_type"],
        "category": sample["category"],
        "language": sample["language"],
        "ground_truth_text": sample["ground_truth_text"],
        "ground_truth_fields": sample["fields"],
    }


def generate(
    out_dir: Path | str,
    manifest_path: Path | str | None = None,
) -> Path:
    """Write the 12 varied PDFs and their manifest; return the manifest path."""

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    entries: list[dict[str, Any]] = []
    for sample in build_samples():
        render_sample_pdf(out / sample["filename"], sample)
        entries.append(sample_to_manifest_entry(sample))

    manifest: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "name": "opendoc-synthetic-varied",
        "description": (
            "Twelve fictional PDFs covering multi-column, borderless/dense tables, "
            "header/footer, vi-en mixed and slightly skewed layouts. "
            "Contains no real personal data."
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
        default=repo_root / "datasets" / "samples" / "varied",
        help="Directory for generated PDFs (default: datasets/samples/varied).",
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
    print(f"generated {count} varied PDFs in {Path(args.out_dir).resolve()}")
    print(f"manifest: {manifest_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
