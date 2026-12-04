# Annotation Guidelines

Version: 1.0  
Last updated: 2026-12-04

This document defines annotation standards for the OpenDoc AI dataset. All annotators must read this before labeling documents.

---

## 1. Class Definitions

### 1.1 Element Types

| Class | Definition | Example |
|---|---|---|
| `title` | Main document title, typically largest font | "BÁO CÁO TÀI CHÍNH 2026" |
| `section_heading` | Subsection headers | "1. Giới thiệu", "Phụ lục A" |
| `paragraph` | Continuous prose block | Body text paragraphs |
| `list` | Ordered or unordered list container | Numbered steps, bullet points |
| `list_item` | Single list entry | "- Mục một", "1. Bước đầu tiên" |
| `table` | Tabular data with rows/columns | Invoice line items, data grids |
| `table_row` | One horizontal row in a table | Header row, data row |
| `table_cell` | Single cell within a table | "Tổng cộng", "1.500.000" |
| `figure` | Charts, diagrams, illustrations | Bar chart, flowchart |
| `image` | Photographs, logos, icons | Company logo, product photo |
| `caption` | Descriptive text for figure/image/table | "Hình 1: Sơ đồ tổ chức" |
| `formula` | Mathematical expressions | "E = mc²", "∑(x_i - μ)²" |
| `header` | Repeated top-of-page content | Company name, document title |
| `footer` | Repeated bottom-of-page content | Page numbers, disclaimers |
| `footnote` | Bottom-of-page notes referenced by superscript | "¹ Nguồn: Bộ Tài chính" |
| `page_number` | Page numbering indicator | "Trang 3/15", "- 5 -" |
| `key_value` | Structured field pairs | "Mã số thuế: 0123456789" |
| `unknown` | Unclassifiable content | Decorative elements, watermarks |

### 1.2 Document Categories

| Category | Description | Benchmark Group (§15.3) |
|---|---|---|
| `digital_pdf` | Native PDF with embedded text | Digital PDF |
| `scanned_pdf` | Rasterized PDF from scanner | Scanned PDF |
| `low_resolution` | Scan ≤150 DPI or heavily compressed | Low-resolution scan |
| `rotated_skewed` | Documents with rotation or skew | Rotated/skewed documents |
| `multi_column` | Two or more text columns | Multi-column papers |
| `dense_table` | Tables with many rows/columns | Documents with dense tables |
| `borderless_table` | Tables without visible grid lines | Borderless tables |
| `form_key_value` | Forms with labeled fields | Forms/key-value |
| `vietnamese_diacritics` | Vietnamese text with full diacritics | Vietnamese with diacritics |
| `vi_en_mixed` | Mixed Vietnamese and English | Vietnamese-English mixed text |
| `with_charts` | Documents containing charts/graphs | Images, charts, captions |
| `with_headers_footers` | Documents with repeated headers/footers | Headers/footers/footnotes |

---

## 2. Coordinate Convention

### 2.1 Canonical Frame

All bounding boxes use **one canonical coordinate frame** (ADR-001):

- **Origin**: Top-left corner of the CropBox
- **Y-axis**: Points downward
- **Units**: Normalized to [0, 1] relative to page dimensions

### 2.2 Normalized Coordinates

Every bbox is stored as `normalized_0_1` with `origin: top_left`:

```json
{
  "x0": 0.08,
  "y0": 0.12,
  "x1": 0.92,
  "y1": 0.18,
  "coordinate_space": "normalized_0_1",
  "origin": "top_left"
}
```

- `x0, y0`: Top-left corner of the element
- `x1, y1`: Bottom-right corner of the element
- All values must satisfy: `0.0 ≤ x0 ≤ x1 ≤ 1.0` and `0.0 ≤ y0 ≤ y1 ≤ 1.0`

### 2.3 Denormalization

To convert normalized coordinates to page points:

```
x_points = x_normalized × page_width
y_points = y_normalized × page_height
```

Where `page_width` and `page_height` are the **rotated CropBox dimensions**.

### 2.4 Handling Transforms

Adapters must invert all transforms before writing bbox:

1. **Render scale**: Divide by DPI ratio
2. **Rotation**: Apply inverse rotation matrix
3. **Deskew**: Apply inverse deskew angle
4. **CropBox offset**: Subtract CropBox origin

Raw engine coordinates (if retained) go in `attributes.raw_bbox` for debugging.

---

## 3. Examples

### 3.1 Positive Examples

**Example 1: Invoice with table**

```
Document: invoice_001.pdf
Elements:
  - title: "HÓA ĐƠN BÁN HÀNG" (bbox: [0.08, 0.05, 0.92, 0.09])
  - key_value: "Số hóa đơn: HD-2026-0001" (bbox: [0.08, 0.12, 0.50, 0.15])
  - table: Line items (bbox: [0.08, 0.25, 0.92, 0.65])
    - table_row: Header row
      - table_cell: "Mặt hàng"
      - table_cell: "Số lượng"
      - table_cell: "Đơn giá"
    - table_row: Data row
      - table_cell: "Dịch vụ tư vấn"
      - table_cell: "1"
      - table_cell: "3.000.000"
  - footer: "Tài liệu tổng hợp..." (bbox: [0.08, 0.92, 0.92, 0.95])
```

**Example 2: Multi-column report**

```
Document: report_001.pdf
Elements:
  - title: "BÁO CÁO TỔNG KẾT" (bbox: [0.08, 0.05, 0.92, 0.10])
  - paragraph: Left column text (bbox: [0.08, 0.15, 0.48, 0.85])
  - paragraph: Right column text (bbox: [0.52, 0.15, 0.92, 0.85])
```

### 3.2 Negative Examples

**Do NOT annotate:**

- Blank margins or whitespace
- Decorative lines without semantic meaning
- Watermarks (mark as `unknown` if they interfere with text)
- Scanner artifacts or noise

---

## 4. Uncertain Label Policy

When an element's class is ambiguous:

1. **Mark as `uncertain`** in the `confidence` field:
   ```json
   {
     "type": "paragraph",
     "confidence": {
       "value": null,
       "kind": "uncertain",
       "calibrated": false
     }
   }
   ```

2. **Add a note** in `attributes.annotation_note`:
   ```json
   {
     "attributes": {
       "annotation_note": "Could be section_heading or title; font size ambiguous"
     }
   }
   ```

3. **Do NOT guess**. Flag for adjudication during review.

Common uncertain cases:

- Small text that could be `caption` or `footnote`
- Numbers that could be `page_number` or part of `paragraph`
- Tables without visible borders (use context to decide `table` vs `list`)

---

## 5. Double-Annotation Protocol

To measure inter-annotator agreement:

### 5.1 Sampling

- **10% of documents** are double-annotated by two independent annotators
- Stratified sampling across all document categories
- Priority: complex layouts (multi-column, dense tables, borderless tables)

### 5.2 Agreement Metrics

Compute Cohen's κ or Krippendorff's α for:

- **Element type classification**: Do both annotators assign the same `type`?
- **Bbox overlap**: IoU ≥ 0.8 for matching elements
- **Reading order**: Pairwise accuracy of element sequence

Target agreement thresholds:

| Metric | Minimum | Target |
|---|---|---|
| Type classification (κ) | 0.75 | 0.85 |
| Bbox IoU (mean) | 0.80 | 0.90 |
| Reading order (pairwise %) | 90% | 95% |

### 5.3 Adjudication

When agreement falls below threshold:

1. **Third annotator** (senior reviewer) examines both annotations
2. **Consensus meeting** to resolve systematic disagreements
3. **Update guidelines** if ambiguity is recurring
4. **Re-annotate** affected documents

---

## 6. Versioning

- Dataset version: `opendoc-synthetic-vi-v1.0`
- Guidelines version: `1.0`
- Schema version: `1.0` (see `datasets/manifests/schema.json`)

All changes to guidelines require:

1. Version bump (semantic versioning)
2. Changelog entry
3. Re-annotation of affected samples (if material change)

---

## 7. Quick Reference

| Question | Answer |
|---|---|
| What coordinate frame? | `normalized_0_1`, origin `top_left` |
| How to handle rotation? | Invert transform before writing bbox |
| Uncertain element? | Mark `confidence.kind: "uncertain"`, do not guess |
| Table without borders? | Annotate as `table` if semantic structure exists |
| Header/footer repeated? | Annotate once per page with `type: header` or `footer` |
| Mixed language document? | Annotate normally; `language: "vi-en"` in manifest |

---

For questions or clarification, open an issue in the repository.
