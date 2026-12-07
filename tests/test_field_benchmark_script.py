"""Tests for the field-level KIE benchmark script (Phase 3.7 evidence).

Imports the main helpers from ``benchmarks/run_field_benchmark.py`` and runs
them on a 2-row subset of the CORD + SROIE reference datasets in-process.
The suite must stay green offline (no network, no LLM).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

import run_field_benchmark as fib  # noqa: E402

CORD_DIR = REPO_ROOT / "datasets" / "reference" / "cord"
SROIE_DIR = REPO_ROOT / "datasets" / "reference" / "sroie"
HAS_CORD = CORD_DIR.is_dir() and any(CORD_DIR.glob("*.json"))
HAS_SROIE = SROIE_DIR.is_dir() and any(SROIE_DIR.glob("*.json"))


# ---------------------------------------------------------------------------
# Loading + gold/text helpers
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_CORD, reason="CORD reference subset missing")
def test_load_cord_samples_two_row_subset() -> None:
    samples = fib.load_cord_samples(CORD_DIR, limit=2)
    assert len(samples) == 2
    for sample in samples:
        assert set(sample) == {"id", "text", "gold"}
        assert sample["id"]
        assert isinstance(sample["text"], str)
        assert isinstance(sample["gold"], dict)
        # Every gold value is a non-empty string.
        assert all(isinstance(v, str) and v for v in sample["gold"].values())


@pytest.mark.skipif(not HAS_SROIE, reason="SROIE reference subset missing")
def test_load_sroie_samples_two_row_subset() -> None:
    samples = fib.load_sroie_samples(SROIE_DIR, limit=2)
    assert len(samples) == 2
    for sample in samples:
        assert set(sample) == {"id", "text", "gold"}
        # SROIE four-field gold always includes company/total at minimum
        # for the first two train rows in the reference subset.
        assert "total" in sample["gold"] or "company" in sample["gold"]


@pytest.mark.skipif(not HAS_CORD, reason="CORD reference subset missing")
def test_flatten_cord_gold_uses_canonical_fields() -> None:
    gold = fib.flatten_cord_gold(
        {
            "total": {"total_price": "91000", "cashprice": "91000", "menuqty_cnt": "1"},
            "sub_total": {"subtotal_price": "10"},
        }
    )
    assert gold == {"total": "91000", "cash": "91000", "subtotal": "10"}


@pytest.mark.skipif(not HAS_SROIE, reason="SROIE reference subset missing")
def test_sroie_gold_joins_multi_line_address() -> None:
    gold = fib.sroie_gold(
        [
            {"label": "company", "text": "ACME SDN BHD"},
            {"label": "address", "text": "NO.1 JALAN X,"},
            {"label": "address", "text": "81100 JOHOR"},
            {"label": "date", "text": "01/01/2018"},
            {"label": "total", "text": "RM 10.00"},
            {"label": "other", "text": "IGNORED"},
        ]
    )
    assert gold["company"] == "ACME SDN BHD"
    assert gold["address"] == "NO.1 JALAN X, 81100 JOHOR"
    assert gold["date"] == "01/01/2018"
    assert gold["total"] == "RM 10.00"
    assert "other" not in gold


# ---------------------------------------------------------------------------
# Prediction + scoring helpers
# ---------------------------------------------------------------------------


def test_predict_fields_offline_regex_baseline() -> None:
    text = (
        "BOOK TA SDN BHD\n"
        "DATE: 25/12/2018\n"
        "TOTAL:\n"
        "9.00\n"
    )
    pred = fib.predict_fields(text, prefer_kie=False)
    assert "total" in pred
    assert "date" in pred
    assert "company" in pred
    assert "25/12/2018" in pred["date"]


def test_values_match_strips_currency_and_whitespace() -> None:
    assert fib.values_match("total", "RM 33.90", "33.90")
    assert fib.values_match("total", "Rp. 111,000", "111,000")
    assert fib.values_match("date", "25/12/2018 8:13:39 PM", "25/12/2018")
    assert not fib.values_match("total", "10.00", "11.00")


def test_score_fields_counts_wrong_value_as_fp_and_fn() -> None:
    scored = fib.score_fields({"total": "10.00"}, {"total": "11.00", "date": "01/01/2018"})
    assert scored["tp"] == 0
    assert scored["fp"] == 1  # wrong total
    assert scored["fn"] == 2  # wrong total + missed date
    assert scored["precision"] == 0.0
    assert scored["recall"] == 0.0


def test_score_fields_perfect_match() -> None:
    scored = fib.score_fields(
        {"total": "9.00", "company": "ACME"},
        {"total": "9.00", "company": "ACME"},
    )
    assert scored["tp"] == 2
    assert scored["fp"] == 0
    assert scored["fn"] == 0
    assert scored["f1"] == 1.0


# ---------------------------------------------------------------------------
# End-to-end in-process run on a 2-row subset
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not (HAS_CORD and HAS_SROIE),
    reason="CORD + SROIE reference subsets required",
)
def test_run_field_benchmark_two_row_subset_report_keys(tmp_path: Path) -> None:
    report = fib.run_field_benchmark(
        cord_dir=CORD_DIR,
        sroie_dir=SROIE_DIR,
        report_dir=tmp_path,
        date_str="2026-12-06",
        limit=2,
        prefer_kie=True,
        write=True,
    )

    # Top-level report keys
    for key in (
        "benchmark",
        "generated_at",
        "date",
        "mode",
        "offline",
        "datasets",
        "field_scores",
        "samples",
    ):
        assert key in report, f"missing report key: {key}"

    assert report["benchmark"] == "field-eval"
    assert report["date"] == "2026-12-06"
    assert report["offline"] is True

    # field_scores shape (overall)
    fs = report["field_scores"]
    for key in ("samples", "precision", "recall", "f1", "exact_match_rate", "per_field", "tp", "fp", "fn"):
        assert key in fs, f"missing field_scores key: {key}"
    assert fs["samples"] == 4  # 2 CORD + 2 SROIE
    assert 0.0 <= fs["precision"] <= 1.0
    assert 0.0 <= fs["recall"] <= 1.0
    assert 0.0 <= fs["f1"] <= 1.0

    # Per-dataset field_scores
    assert set(report["datasets"]) == {"cord", "sroie"}
    for name, entry in report["datasets"].items():
        assert entry["sample_count"] == 2, name
        assert "field_scores" in entry
        assert entry["field_scores"]["samples"] == 2

    # Per-sample records
    assert len(report["samples"]) == 4
    for sample in report["samples"]:
        for key in ("id", "dataset", "pred", "gold", "tp", "fp", "fn", "f1"):
            assert key in sample, f"missing sample key: {key}"
        assert sample["dataset"] in {"cord", "sroie"}

    # Report files written
    json_path = tmp_path / "field-eval-2026-12-06.json"
    md_path = tmp_path / "field-eval-2026-12-06.md"
    assert json_path.is_file()
    assert md_path.is_file()

    on_disk = json.loads(json_path.read_text(encoding="utf-8"))
    assert "field_scores" in on_disk
    assert on_disk["field_scores"]["samples"] == 4

    md = md_path.read_text(encoding="utf-8")
    assert "Field-level KIE benchmark" in md
    assert "precision" in md.lower()


@pytest.mark.skipif(
    not (HAS_CORD and HAS_SROIE),
    reason="CORD + SROIE reference subsets required",
)
def test_summary_table_mentions_both_datasets() -> None:
    report = fib.run_field_benchmark(
        cord_dir=CORD_DIR,
        sroie_dir=SROIE_DIR,
        report_dir=REPO_ROOT / "benchmarks" / "reports",
        date_str="2026-12-06",
        limit=2,
        prefer_kie=False,
        write=False,
    )
    table = fib.format_summary_table(report)
    assert "cord" in table
    assert "sroie" in table
    assert "overall" in table
    assert "f1" in table


@pytest.mark.skipif(not HAS_CORD, reason="CORD reference subset missing")
def test_cord_text_reconstruction_is_nonempty() -> None:
    samples = fib.load_cord_samples(CORD_DIR, limit=1)
    assert samples[0]["text"].strip()
    # Reading-order reconstruction should surface a TOTAL-like line for most rows.
    assert "TOTAL" in samples[0]["text"].upper() or "total" in samples[0]["text"]
