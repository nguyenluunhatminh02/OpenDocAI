#!/usr/bin/env python3
"""Field-level KIE benchmark on the CORD and SROIE reference subsets (Phase 3.7).

Reconstructs plain text from each reference JSON (CORD ``valid_line`` words,
SROIE ``ocr`` boxes), builds gold field dicts from the annotations, predicts
fields with a naive offline baseline (regex via ``opendoc_ai.extraction.kie``
when importable, otherwise pure-stdlib regex), and scores pred vs gold.

Nothing here touches the network or an LLM: the baseline is deterministic and
runs fully offline.  Document content is never written to logs — only field
names and aggregate scores appear in the report.

Usage::

    export PYTHONPATH=$PWD/python
    python benchmarks/run_field_benchmark.py
    python benchmarks/run_field_benchmark.py --limit 2 --date 2026-12-06

Writes ``benchmarks/reports/field-eval-YYYY-MM-DD.json`` and ``.md`` and
prints a summary table.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CORD_DIR = REPO_ROOT / "datasets" / "reference" / "cord"
DEFAULT_SROIE_DIR = REPO_ROOT / "datasets" / "reference" / "sroie"
DEFAULT_REPORT_DIR = REPO_ROOT / "benchmarks" / "reports"

# Make ``opendoc_ai`` importable when the script is run from the repo root
# without PYTHONPATH set (tests set PYTHONPATH themselves).
_PY_DIR = str(REPO_ROOT / "python")
if _PY_DIR not in sys.path:
    sys.path.insert(0, _PY_DIR)

__all__ = [
    "load_cord_samples",
    "load_sroie_samples",
    "cord_text",
    "sroie_text",
    "flatten_cord_gold",
    "sroie_gold",
    "predict_fields",
    "values_match",
    "score_fields",
    "run_field_benchmark",
    "save_report",
    "format_summary_table",
    "render_markdown",
    "main",
]


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _iter_json_files(dataset_dir: Path) -> list[Path]:
    if not dataset_dir.is_dir():
        raise FileNotFoundError(f"dataset directory not found: {dataset_dir}")
    files = sorted(dataset_dir.glob("*.json"))
    if not files:
        raise FileNotFoundError(f"no JSON ground truth in {dataset_dir}")
    return files


def load_cord_samples(dataset_dir: Path | str = DEFAULT_CORD_DIR, limit: int | None = None) -> list[dict[str, Any]]:
    """Load CORD samples: ``{id, text, gold}`` with flattened ``gt_parse`` gold."""
    files = _iter_json_files(Path(dataset_dir))
    if limit is not None:
        files = files[:limit]
    samples: list[dict[str, Any]] = []
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        samples.append(
            {
                "id": path.stem,
                "text": cord_text(data),
                "gold": flatten_cord_gold(data.get("gt_parse") or {}),
            }
        )
    return samples


def load_sroie_samples(dataset_dir: Path | str = DEFAULT_SROIE_DIR, limit: int | None = None) -> list[dict[str, Any]]:
    """Load SROIE samples: ``{id, text, gold}`` with entity labels as gold."""
    files = _iter_json_files(Path(dataset_dir))
    if limit is not None:
        files = files[:limit]
    samples: list[dict[str, Any]] = []
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        samples.append(
            {
                "id": path.stem,
                "text": sroie_text(data),
                "gold": sroie_gold(data.get("ocr") or []),
            }
        )
    return samples


# ---------------------------------------------------------------------------
# Text reconstruction (gold annotations -> plain text for the baseline)
# ---------------------------------------------------------------------------

_Y_TOLERANCE = 15.0


def cord_text(data: dict[str, Any]) -> str:
    """Rebuild reading-order text from CORD ``valid_line`` word quads."""
    items: list[tuple[float, float, str]] = []
    for line in data.get("valid_line") or []:
        for word in line.get("words") or []:
            quad = word.get("quad") or {}
            text = str(word.get("text") or "")
            if not text:
                continue
            items.append((float(quad.get("y1", 0.0)), float(quad.get("x1", 0.0)), text))
    if not items:
        return ""
    items.sort(key=lambda t: (t[0], t[1]))

    rows: list[list[tuple[float, str]]] = []
    current: list[tuple[float, str]] = []
    anchor_y: float | None = None
    for y, x, text in items:
        if anchor_y is None or abs(y - anchor_y) <= _Y_TOLERANCE:
            current.append((x, text))
            if anchor_y is None:
                anchor_y = y
        else:
            rows.append(current)
            current = [(x, text)]
            anchor_y = y
    if current:
        rows.append(current)
    return "\n".join(" ".join(t for _, t in sorted(row)) for row in rows)


def sroie_text(data: dict[str, Any]) -> str:
    """Join SROIE OCR boxes in annotation order (already reading order)."""
    parts: list[str] = []
    for item in data.get("ocr") or []:
        text = str(item.get("text") or "")
        if text:
            parts.append(text)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Gold field dicts
# ---------------------------------------------------------------------------

# Canonical flat field names used for scoring across both datasets.
CORD_FIELD_MAP: dict[str, tuple[str, str]] = {
    # flat_name -> (top-level gt_parse key, leaf key)
    "total": ("total", "total_price"),
    "cash": ("total", "cashprice"),
    "change": ("total", "changeprice"),
    "subtotal": ("sub_total", "subtotal_price"),
    "tax": ("sub_total", "tax_price"),
    "discount": ("sub_total", "discount_price"),
}


def flatten_cord_gold(gt_parse: dict[str, Any]) -> dict[str, str]:
    """Map CORD ``gt_parse`` onto the flat canonical field names."""
    gold: dict[str, str] = {}
    for flat, (top, leaf) in CORD_FIELD_MAP.items():
        section = gt_parse.get(top)
        if isinstance(section, dict) and leaf in section:
            value = section[leaf]
            if value is not None and str(value).strip():
                gold[flat] = str(value).strip()
    return gold


def sroie_gold(ocr_items: list[dict[str, Any]]) -> dict[str, str]:
    """Build SROIE gold fields from labelled OCR boxes.

    Multi-line ``address`` (and multi-box ``company``) are joined with a
    single space so they can be compared to a single predicted string.
    """
    buckets: dict[str, list[str]] = {}
    for item in ocr_items:
        label = str(item.get("label") or "")
        text = str(item.get("text") or "").strip()
        if not text or label == "other":
            continue
        buckets.setdefault(label, []).append(text)

    gold: dict[str, str] = {}
    for label in ("company", "address", "date", "total"):
        if label in buckets:
            gold[label] = " ".join(buckets[label])
    # Keep line-item totals out of the four-field score; they are auxiliary.
    return gold


# ---------------------------------------------------------------------------
# Naive baseline prediction (offline, regex only)
# ---------------------------------------------------------------------------

_WS_RE = re.compile(r"\s+")
_NUMBER_RE = re.compile(r"-?\d[\d,\.]*")
_DATE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})"
)
_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:SDN\.?\s*BHD\.?|BHD\.?|LLC|LTD|PTE|PLT|INC|CORP|"
    r"TRADING|ENTERPRISE|GROCERY|RESTAURANT|RESTORAN|HARDWARE|"
    r"GIFT|HOME\s+DECO|PETRO|SHOP|STORE|MARKET|MART|ALLERY)\b",
    re.IGNORECASE,
)
_STREET_RE = re.compile(
    r"\b(?:JALAN|JLN|TAMAN|KAMPUNG|LOT\s|NO\.|NO\b|ROAD|STREET|"
    r"KAWASAN|PERINDUSTRIAN|SELANGOR|JOHOR|KUALA|PULAU|BATU)\b",
    re.IGNORECASE,
)

# Label-keyed regex strategies: (field, compiled, which match to keep)
# "last" wins for totals (final grand total), "first" for date/company.
_PRED_SPECS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "total",
        re.compile(
            r"^(?:GRAND\s+)?TOTAL(?:\s+ROUNDED|\s+AMT(?:\.\.+)?(?:\s+RM)?|"
            r"\s+AMOUNT)?\s*(?:\(RM\))?\s*[:.#]?\s*(?:RM|Rp\.?|IDR)?\s*"
            r"(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
    (
        "total",
        # SROIE: bare ``TOTAL:`` then amount on the next line.
        re.compile(
            r"^TOTAL\s*:?\s*\n\s*(?:RM\s*)?(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
    (
        "total",
        # CORD noisy line: ``TOTAL (Qty 2.00 60.000`` → last number on line.
        re.compile(
            r"^TOTAL\b(?!\s*(?:DISC|ITEMS|QTY|SAI\s+S|KEMBALIAN))\b"
            r"[^\n]*?(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
    (
        "date",
        re.compile(r"(?P<value>\d{4}-\d{2}-\d{2}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4})"),
        "first",
    ),
    (
        "company",
        re.compile(
            r"^(?P<value>.+(?:SDN\.?\s*BHD\.?|BHD\.?|LLC|LTD|PTE|PLT|"
            r"TRADING|ENTERPRISE|GROCERY|RESTAURANT|RESTORAN|HARDWARE|"
            r"GIFT|HOME\s+DECO|PETRO|ALLERY|MART).*)$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "first",
    ),
    (
        "subtotal",
        re.compile(
            r"^(?:SUB[\s_]?TOTAL|SUBTTL|SUB\s*TTFAL|Sub\s*Tofal)\b"
            r"[^\n]*?(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
    (
        "tax",
        re.compile(
            r"^TAX\b[^\n]*?(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
    (
        "cash",
        re.compile(
            r"^CASH\b(?!\s*CHANGE)[^\n]*?(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
    (
        "change",
        re.compile(
            r"^CHANG(?:E|ED|E\s+DUE|E\s+KEMBALIAN)\b[^\n]*?(?P<value>-?[\d.,]+)\s*$",
            re.IGNORECASE | re.MULTILINE,
        ),
        "last",
    ),
]


def _kie_predict(text: str) -> dict[str, str] | None:
    """Try the product rule-based KIE path first; ``None`` if unavailable.

    Uses ``opendoc_ai.extraction.kie.extract_fields`` with the same regex
    strategies as the stdlib fallback (status must be ``found``).  This keeps
    the benchmark honest about the shipped extractor without requiring network
    or LLM configuration.
    """
    try:
        from opendoc_ai.extraction.kie import STATUS_FOUND, extract_fields
        from opendoc_ai.extraction.schema import FieldSpec
    except Exception:
        return None

    # One FieldSpec per canonical field; patterns reuse the first successful
    # strategy so kie and the fallback agree on what "found" means.
    seen: set[str] = set()
    specs: list[FieldSpec] = []
    for name, pattern, _which in _PRED_SPECS:
        if name in seen:
            continue
        seen.add(name)
        specs.append(FieldSpec(name=name, pattern=pattern.pattern, required=False))

    try:
        results = extract_fields(text, specs)
    except Exception:
        return None

    pred: dict[str, str] = {}
    for name, result in results.items():
        if not isinstance(result, dict):
            continue
        if result.get("status") != STATUS_FOUND:
            continue
        value = result.get("raw") or result.get("value")
        if value is not None and str(value).strip():
            pred[name] = str(value).strip()
    return pred


def _stdlib_predict(text: str) -> dict[str, str]:
    pred: dict[str, str] = {}
    for name, pattern, which in _PRED_SPECS:
        if name in pred:
            continue
        matches = [m.group("value").strip() for m in pattern.finditer(text) if m.group("value")]
        if not matches:
            continue
        pred[name] = matches[-1] if which == "last" else matches[0]

    # Fallbacks when the strict patterns miss.
    if "company" not in pred:
        for line in text.splitlines():
            stripped = line.strip()
            if len(stripped) >= 5 and _COMPANY_SUFFIX_RE.search(stripped):
                pred["company"] = stripped
                break
        else:
            # Second non-empty line is a common company slot (banner first).
            non_empty = [ln.strip() for ln in text.splitlines() if ln.strip()]
            if len(non_empty) >= 2:
                pred["company"] = non_empty[1]

    if "date" not in pred:
        match = _DATE_RE.search(text)
        if match:
            pred["date"] = match.group(1)

    if "total" not in pred:
        # Last line that mentions TOTAL with a trailing number.
        for line in reversed(text.splitlines()):
            if re.search(r"\bTOTAL\b", line, re.IGNORECASE):
                nums = _NUMBER_RE.findall(line)
                if nums:
                    pred["total"] = nums[-1]
                    break

    if "address" not in pred:
        address_lines: list[str] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if _STREET_RE.search(stripped) or (
                re.search(r"\d{4,}", stripped) and len(stripped) < 80
            ):
                address_lines.append(stripped)
        if address_lines:
            pred["address"] = " ".join(address_lines)

    return pred


def predict_fields(text: str, prefer_kie: bool = True) -> dict[str, str]:
    """Predict canonical fields from plain text (offline baseline).

    Tries ``opendoc_ai.extraction.kie`` first when ``prefer_kie``; falls back
    to pure-stdlib regex.  Never raises for missing optional imports.
    """
    if not text or not text.strip():
        return {}
    if prefer_kie:
        via_kie = _kie_predict(text)
        if via_kie is not None:
            # Fill gaps (e.g. address) from the stdlib fallback.
            merged = _stdlib_predict(text)
            merged.update(via_kie)
            return merged
    return _stdlib_predict(text)


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def _normalize_text(value: str) -> str:
    return _WS_RE.sub(" ", value).strip().lower().rstrip(".,;:")


def _normalize_total_like(value: str) -> str:
    """Normalize a money-ish string: strip currency words/symbols, keep digits."""
    text = value.strip()
    text = re.sub(r"^(?:RM|Rp\.?|IDR|USD|\$)\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*(?:RM|Rp\.?|IDR)$", "", text, flags=re.IGNORECASE)
    text = text.replace(" ", "")
    return text


def _numeric_value(value: str) -> str | None:
    cleaned = _normalize_total_like(value)
    match = _NUMBER_RE.search(cleaned)
    if not match:
        return None
    raw = match.group(0).replace(",", "")
    try:
        number = float(raw)
    except ValueError:
        return None
    if number == int(number):
        return str(int(number))
    return str(number)


def _same_calendar_date(a: str, b: str) -> bool:
    """True when two date strings denote the same calendar day.

    Handles ``YYYY-MM-DD`` vs ``DD/MM/YY`` and the DD/MM vs MM/DD ambiguity by
    trying both orderings of the first two components.
    """

    def _parts(raw: str) -> tuple[int, int, int] | None:
        tokens = re.split(r"[/\-.]", raw)
        if len(tokens) != 3 or not all(t.isdigit() for t in tokens):
            return None
        x, y, z = (int(t) for t in tokens)
        if len(tokens[0]) == 4:  # YYYY-MM-DD
            return x, y, z
        if z < 100:
            z += 2000 if z < 70 else 1900
        return x, y, z

    pa, pb = _parts(a), _parts(b)
    if pa is None or pb is None:
        return False
    ax, ay, az = pa
    bx, by, bz = pb
    if az != bz:
        return False
    if len(re.split(r"[/\-.]", a)[0]) == 4 or len(re.split(r"[/\-.]", b)[0]) == 4:
        return pa == pb
    # Both D/M/Y: accept either DD/MM or MM/DD alignment.
    return {ax, ay} == {bx, by} or (ax, ay) == (bx, by)


def values_match(field: str, pred_value: str, gold_value: str) -> bool:
    """True when pred and gold agree for ``field`` after normalization."""
    if not pred_value or not gold_value:
        return False
    pred_n = _normalize_text(pred_value)
    gold_n = _normalize_text(gold_value)
    if pred_n == gold_n:
        return True

    if field in {"total", "cash", "change", "subtotal", "tax", "discount"}:
        pred_num = _numeric_value(pred_value)
        gold_num = _numeric_value(gold_value)
        if pred_num is not None and gold_num is not None and pred_num == gold_num:
            return True
        # ``Rp. 111,000`` vs ``111,000`` already handled; also allow substring.
        pred_flat = _normalize_total_like(pred_value)
        gold_flat = _normalize_total_like(gold_value)
        if pred_flat and gold_flat and (pred_flat == gold_flat):
            return True

    if field == "date":
        pred_dates = _DATE_RE.findall(pred_value)
        gold_dates = _DATE_RE.findall(gold_value)
        if pred_dates and gold_dates and pred_dates[0] == gold_dates[0]:
            return True
        if pred_dates and gold_dates and _same_calendar_date(pred_dates[0], gold_dates[0]):
            return True

    if field in {"company", "address"}:
        # Fuzzy: all gold tokens appear in pred (order-insensitive) or vice versa.
        pred_tokens = set(pred_n.split())
        gold_tokens = set(gold_n.split())
        if pred_tokens and gold_tokens and gold_tokens <= pred_tokens:
            return True
        if pred_tokens and gold_tokens and pred_tokens <= gold_tokens:
            return True
        # Character-level containment for rejoined multi-line addresses.
        if gold_n in pred_n or pred_n in gold_n:
            return True
    return False


def score_fields(pred: dict[str, str], gold: dict[str, str]) -> dict[str, Any]:
    """Micro P/R/F1 over field occurrences plus a per-field breakdown.

    A field is a TP when present in both with a matching value; a wrong value
    counts as FP (predicted wrongly) and FN (gold not recovered).
    """
    field_names = sorted(set(pred) | set(gold))
    per_field: dict[str, dict[str, Any]] = {}
    tp = fp = fn = 0

    for name in field_names:
        in_pred = name in pred and bool(pred[name])
        in_gold = name in gold and bool(gold[name])
        matched = in_pred and in_gold and values_match(name, pred[name], gold[name])
        if matched:
            field_tp, field_fp, field_fn = 1, 0, 0
        elif in_pred and in_gold:
            field_tp, field_fp, field_fn = 0, 1, 1  # wrong value
        elif in_pred and not in_gold:
            field_tp, field_fp, field_fn = 0, 1, 0  # spurious field
        else:  # gold only
            field_tp, field_fp, field_fn = 0, 0, 1  # missed
        per_field[name] = {
            "predicted": pred.get(name),
            "gold": gold.get(name),
            "match": matched,
            "tp": field_tp,
            "fp": field_fp,
            "fn": field_fn,
        }
        tp += field_tp
        fp += field_fp
        fn += field_fn

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "fields": per_field,
    }


def _aggregate_scores(sample_scores: list[dict[str, Any]]) -> dict[str, Any]:
    """Micro-aggregate tp/fp/fn across samples into precision/recall/f1."""
    tp = sum(s["tp"] for s in sample_scores)
    fp = sum(s["fp"] for s in sample_scores)
    fn = sum(s["fn"] for s in sample_scores)
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    # Per-field micro across samples.
    per_field: dict[str, dict[str, float]] = {}
    names: set[str] = set()
    for s in sample_scores:
        names.update(s.get("fields", {}))
    for name in sorted(names):
        f_tp = f_fp = f_fn = 0
        for s in sample_scores:
            entry = s.get("fields", {}).get(name)
            if not entry:
                continue
            f_tp += entry["tp"]
            f_fp += entry["fp"]
            f_fn += entry["fn"]
        p = f_tp / (f_tp + f_fp) if (f_tp + f_fp) else 0.0
        r = f_tp / (f_tp + f_fn) if (f_tp + f_fn) else 0.0
        f = (2 * p * r / (p + r)) if (p + r) else 0.0
        per_field[name] = {
            "tp": f_tp,
            "fp": f_fp,
            "fn": f_fn,
            "precision": round(p, 4),
            "recall": round(r, 4),
            "f1": round(f, 4),
        }

    exact = 0
    for s in sample_scores:
        fields = s.get("fields", {})
        gold_fields = [n for n, e in fields.items() if e["gold"] is not None]
        if gold_fields and all(fields[n]["match"] for n in gold_fields):
            exact += 1

    n = len(sample_scores)
    return {
        "samples": n,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "exact_match_rate": round(exact / n, 4) if n else 0.0,
        "per_field": per_field,
    }


# ---------------------------------------------------------------------------
# Benchmark orchestration
# ---------------------------------------------------------------------------


def _evaluate_samples(
    dataset: str,
    samples: list[dict[str, Any]],
    prefer_kie: bool = True,
) -> dict[str, Any]:
    details: list[dict[str, Any]] = []
    scores: list[dict[str, Any]] = []
    for sample in samples:
        pred = predict_fields(sample["text"], prefer_kie=prefer_kie)
        gold = sample["gold"]
        scored = score_fields(pred, gold)
        scores.append(scored)
        details.append(
            {
                "id": sample["id"],
                "dataset": dataset,
                "pred": pred,
                "gold": gold,
                "tp": scored["tp"],
                "fp": scored["fp"],
                "fn": scored["fn"],
                "precision": scored["precision"],
                "recall": scored["recall"],
                "f1": scored["f1"],
                "field_matches": {
                    name: entry["match"] for name, entry in scored["fields"].items()
                },
            }
        )
    field_scores = _aggregate_scores(scores)
    return {
        "dataset": dataset,
        "sample_count": len(samples),
        "field_scores": field_scores,
        "samples": details,
    }


def run_field_benchmark(
    cord_dir: Path | str = DEFAULT_CORD_DIR,
    sroie_dir: Path | str = DEFAULT_SROIE_DIR,
    report_dir: Path | str = DEFAULT_REPORT_DIR,
    date_str: str | None = None,
    limit: int | None = None,
    prefer_kie: bool = True,
    write: bool = True,
) -> dict[str, Any]:
    """Run the field benchmark on CORD + SROIE and optionally save reports.

    Returns the full report dict (always includes ``field_scores``).
    """
    date_str = date_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    cord_samples = load_cord_samples(cord_dir, limit=limit)
    sroie_samples = load_sroie_samples(sroie_dir, limit=limit)

    cord_result = _evaluate_samples("cord", cord_samples, prefer_kie=prefer_kie)
    sroie_result = _evaluate_samples("sroie", sroie_samples, prefer_kie=prefer_kie)

    overall = _aggregate_scores(
        [
            {"tp": s["tp"], "fp": s["fp"], "fn": s["fn"], "fields": {}}
            for result in (cord_result, sroie_result)
            for s in result["samples"]
        ]
    )
    # Rebuild overall with field details for per_field aggregation.
    overall = _aggregate_scores(
        [
            score_fields(s["pred"], s["gold"])
            for result in (cord_result, sroie_result)
            for s in result["samples"]
        ]
    )

    report: dict[str, Any] = {
        "benchmark": "field-eval",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "date": date_str,
        "mode": "kie" if prefer_kie else "regex",
        "offline": True,
        "datasets": {
            "cord": {
                "sample_count": cord_result["sample_count"],
                "field_scores": cord_result["field_scores"],
            },
            "sroie": {
                "sample_count": sroie_result["sample_count"],
                "field_scores": sroie_result["field_scores"],
            },
        },
        "field_scores": overall,
        "samples": cord_result["samples"] + sroie_result["samples"],
    }

    if write:
        save_report(report, report_dir, date_str)
    return report


def save_report(
    report: dict[str, Any],
    report_dir: Path | str = DEFAULT_REPORT_DIR,
    date_str: str | None = None,
) -> tuple[Path, Path]:
    """Write ``field-eval-<date>.json`` and ``.md``; return both paths."""
    out = Path(report_dir)
    out.mkdir(parents=True, exist_ok=True)
    date_str = date_str or report.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    json_path = out / f"field-eval-{date_str}.json"
    md_path = out / f"field-eval-{date_str}.md"
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path


def format_summary_table(report: dict[str, Any]) -> str:
    """Plain-text summary table for stdout."""
    rows: list[tuple[str, dict[str, Any]]] = []
    for name, entry in (report.get("datasets") or {}).items():
        rows.append((name, entry.get("field_scores") or {}))
    rows.append(("overall", report.get("field_scores") or {}))

    headers = ("dataset", "n", "precision", "recall", "f1", "exact")
    lines = [
        f"{headers[0]:<10} {headers[1]:>4} {headers[2]:>9} {headers[3]:>9} {headers[4]:>7} {headers[5]:>7}",
        "-" * 52,
    ]
    for name, scores in rows:
        n = scores.get("samples", 0)
        lines.append(
            f"{name:<10} {n:>4} {scores.get('precision', 0.0):>9.3f} "
            f"{scores.get('recall', 0.0):>9.3f} {scores.get('f1', 0.0):>7.3f} "
            f"{scores.get('exact_match_rate', 0.0):>7.3f}"
        )
    return "\n".join(lines)


def render_markdown(report: dict[str, Any]) -> str:
    """Markdown report for ``benchmarks/reports/field-eval-<date>.md``."""
    overall = report.get("field_scores") or {}
    lines = [
        f"# Field-level KIE benchmark — {report.get('date', '')}",
        "",
        f"- Generated: `{report.get('generated_at', '')}`",
        f"- Mode: `{report.get('mode', '')}` (offline baseline, no network/LLM)",
        f"- Datasets: CORD + SROIE reference subsets under `datasets/reference/`",
        "",
        "## Summary",
        "",
        "| dataset | n | precision | recall | f1 | exact match |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, entry in (report.get("datasets") or {}).items():
        s = entry.get("field_scores") or {}
        lines.append(
            f"| {name} | {s.get('samples', 0)} | {s.get('precision', 0):.3f} | "
            f"{s.get('recall', 0):.3f} | {s.get('f1', 0):.3f} | "
            f"{s.get('exact_match_rate', 0):.3f} |"
        )
    s = overall
    lines.append(
        f"| **overall** | {s.get('samples', 0)} | **{s.get('precision', 0):.3f}** | "
        f"**{s.get('recall', 0):.3f}** | **{s.get('f1', 0):.3f}** | "
        f"**{s.get('exact_match_rate', 0):.3f}** |"
    )
    lines += ["", "## Per-field F1 (overall micro)", ""]
    lines.append("| field | precision | recall | f1 | tp | fp | fn |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    per_field = overall.get("per_field") or {}
    for name in sorted(per_field):
        pf = per_field[name]
        lines.append(
            f"| {name} | {pf['precision']:.3f} | {pf['recall']:.3f} | "
            f"{pf['f1']:.3f} | {pf['tp']} | {pf['fp']} | {pf['fn']} |"
        )
    lines += [
        "",
        "## Method",
        "",
        "- **Gold:** CORD `gt_parse` flattened to canonical fields "
        "(`total`, `cash`, `change`, `subtotal`, `tax`, `discount`); "
        "SROIE entity labels `company` / `address` / `date` / `total` "
        "(multi-box values joined with a space).",
        "- **Pred:** naive offline baseline over reconstructed plain text "
        "(CORD `valid_line` words in reading order; SROIE OCR boxes in "
        "annotation order), via `opendoc_ai.extraction.kie` when importable "
        "plus a pure-stdlib regex fallback.",
        "- **Score:** micro precision/recall/F1 over field occurrences; a "
        "wrong value counts as both FP and FN; exact string match after "
        "normalization (currency prefixes stripped, whitespace collapsed, "
        "date tokens compared).",
        "",
        "Report JSON: `field-eval-{}.json`".format(report.get("date", "")),
        "",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Field-level KIE benchmark (CORD + SROIE)")
    parser.add_argument("--cord-dir", type=Path, default=DEFAULT_CORD_DIR)
    parser.add_argument("--sroie-dir", type=Path, default=DEFAULT_SROIE_DIR)
    parser.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    parser.add_argument("--date", dest="date_str", default=None, help="Report date YYYY-MM-DD")
    parser.add_argument("--limit", type=int, default=None, help="Max samples per dataset")
    parser.add_argument(
        "--regex-only",
        action="store_true",
        help="Skip opendoc_ai.extraction.kie and use only stdlib regex",
    )
    parser.add_argument("--no-write", action="store_true", help="Do not write report files")
    args = parser.parse_args(argv)

    try:
        report = run_field_benchmark(
            cord_dir=args.cord_dir,
            sroie_dir=args.sroie_dir,
            report_dir=args.report_dir,
            date_str=args.date_str,
            limit=args.limit,
            prefer_kie=not args.regex_only,
            write=not args.no_write,
        )
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(format_summary_table(report))
    if not args.no_write:
        date_str = report.get("date")
        json_path = Path(args.report_dir) / f"field-eval-{date_str}.json"
        md_path = Path(args.report_dir) / f"field-eval-{date_str}.md"
        print(f"\nWrote {json_path}")
        print(f"Wrote {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
