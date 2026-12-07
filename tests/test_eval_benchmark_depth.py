"""Depth tests for the eval-benchmark area (Phase 3.7 field KIE evaluation).

First-pass coverage lives in ``tests/test_eval_fields.py`` (normalize_value /
field_scores / groundedness) and ``tests/test_field_benchmark_script.py``
(benchmark helpers + 2-row real-dataset report).  This module targets the
edges those passes missed:

* empty inputs — blank text, ``None`` mappings, empty gold helpers,
  zero-limit runs, empty reports;
* unicode / Vietnamese — NFD vs NFC, ``VNĐ``/``đ`` amounts, embedded
  Vietnamese dates, 2-digit years, invalid dates, Vietnamese field names,
  report round-trips with ``ensure_ascii=False``;
* feature-flag off path — ``OPENDOC_LLM_PROVIDER`` unset keeps the
  benchmark offline; ``prefer_kie`` regex mode; KIE unavailable falls back
  to stdlib; partial KIE results merge over the stdlib baseline;
* error contracts — loader ``FileNotFoundError`` messages and the CLI
  ``ERROR:`` / exit-code 1 shape (this area has no HTTP surface, so the
  API error envelope does not apply; the no-routes guard below documents
  that nothing eval-related is mounted on the control-plane app, which is
  the applicable form of workspace isolation / authz for an offline
  library + CLI area).

Everything runs offline: no network, no LLM, no heavy dependencies.
"""

from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT / "benchmarks"))

import run_field_benchmark as fib  # noqa: E402

from opendoc_ai.eval.fields import field_scores, normalize_value  # noqa: E402
from opendoc_ai.eval.groundedness import (  # noqa: E402
    evaluate_kie_run,
    grounded,
    hallucination_rate,
)


# ---------------------------------------------------------------------------
# Tiny synthetic dataset helpers (no reference subsets required)
# ---------------------------------------------------------------------------


def _mini_cord_dir(tmp_path: Path, *, with_total: bool = False) -> Path:
    """Two minimal CORD-shaped JSON files; optionally one with a TOTAL line."""
    directory = tmp_path / "cord"
    directory.mkdir(parents=True, exist_ok=True)
    if with_total:
        payloads = [
            {
                "valid_line": [
                    {
                        "words": [
                            {"text": "TOTAL", "quad": {"y1": 0.0, "x1": 0.0}},
                            {"text": "9.00", "quad": {"y1": 0.0, "x1": 50.0}},
                        ]
                    }
                ]
            },
            {"valid_line": []},
        ]
    else:
        payloads = [{"valid_line": []}, {"valid_line": []}]
    for index, payload in enumerate(payloads):
        (directory / f"sample_{index}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
    return directory


def _mini_sroie_dir(tmp_path: Path) -> Path:
    """Two minimal SROIE-shaped JSON files with empty OCR."""
    directory = tmp_path / "sroie"
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(2):
        (directory / f"sample_{index}.json").write_text(
            json.dumps({"ocr": []}), encoding="utf-8"
        )
    return directory


# ---------------------------------------------------------------------------
# Empty inputs
# ---------------------------------------------------------------------------


class TestEmptyInputs:
    def test_predict_fields_empty_and_whitespace_return_empty(self) -> None:
        assert fib.predict_fields("") == {}
        assert fib.predict_fields("   \n\t  ") == {}
        # The empty guard fires before the KIE preference is consulted.
        assert fib.predict_fields("", prefer_kie=True) == {}
        assert fib.predict_fields("", prefer_kie=False) == {}

    def test_score_fields_empty_mappings_are_all_zero(self) -> None:
        scored = fib.score_fields({}, {})
        assert scored["tp"] == 0
        assert scored["fp"] == 0
        assert scored["fn"] == 0
        assert scored["precision"] == 0.0
        assert scored["recall"] == 0.0
        assert scored["f1"] == 0.0
        assert scored["fields"] == {}

    def test_gold_helpers_tolerate_empty_inputs(self) -> None:
        assert fib.flatten_cord_gold({}) == {}
        assert fib.sroie_gold([]) == {}
        # Auxiliary labels alone never produce gold fields.
        assert fib.sroie_gold([{"label": "other", "text": "IGNORED"}]) == {}
        assert fib.cord_text({}) == ""
        assert fib.sroie_text({}) == ""

    def test_values_match_empty_operands_are_false(self) -> None:
        assert fib.values_match("total", "", "10.00") is False
        assert fib.values_match("total", "10.00", "") is False
        assert fib.values_match("date", "", "") is False
        assert fib.values_match("company", "", "ACME") is False

    def test_empty_report_renders_without_error(self) -> None:
        table = fib.format_summary_table({})
        assert "overall" in table
        assert "0.000" in table

        md = fib.render_markdown({})
        assert md.startswith("# Field-level KIE benchmark")
        assert "| **overall** |" in md

    def test_field_scores_none_mappings_match_empty(self) -> None:
        # ``field_scores`` accepts falsy (None) mappings, not just {}.
        result = field_scores(None, None)
        assert result["fields"] == {}
        assert result["micro"]["f1"] == 0.0
        assert result["macro"]["f1"] == 0.0

    def test_field_scores_empty_string_value_is_presence_only(self) -> None:
        # A key present with an empty value counts for presence P/R but can
        # never be an exact/normalised value match against real gold.
        result = field_scores({"total": ""}, {"total": "10.00"})
        detail = result["fields"]["total"]
        assert detail["pred_present"] is True
        assert detail["gold_present"] is True
        assert detail["exact_match"] is False
        assert detail["normalized_match"] is False
        assert result["micro"]["precision"] == 1.0
        assert result["micro"]["recall"] == 1.0
        assert result["micro"]["exact_match_rate"] == 0.0
        assert result["micro"]["normalized_match_rate"] == 0.0

    def test_score_fields_blank_prediction_counts_as_missed(self) -> None:
        # ``score_fields`` treats falsy predicted values as absent, so a
        # blank prediction against real gold is a pure false negative.
        scored = fib.score_fields({"a": ""}, {"a": "x"})
        assert scored["tp"] == 0
        assert scored["fp"] == 0
        assert scored["fn"] == 1
        assert scored["precision"] == 0.0
        assert scored["recall"] == 0.0

        scored_none = fib.score_fields({"a": None}, {"a": "x"})
        assert scored_none["fn"] == 1
        assert scored_none["fp"] == 0

    def test_evaluate_kie_run_empty_everything(self) -> None:
        report = evaluate_kie_run({}, {}, [])
        assert report["groundedness"] == {}
        assert report["hallucination_rate"] == 0.0
        assert report["summary"] == {
            "micro_f1": 0.0,
            "normalized_match_rate": 0.0,
            "hallucination_rate": 0.0,
            "field_count": 0,
        }

    def test_hallucination_rate_skips_none_and_blank_values(self) -> None:
        # Only non-empty values are counted: None / "" / whitespace are
        # skipped, never treated as hallucinations.
        fields = {"a": None, "b": "", "c": "   "}
        assert hallucination_rate(fields, ["evidence"]) == 0.0

        # When a real value exists it is the only one counted.
        mixed = {"a": None, "b": "  ", "c": "X"}
        assert hallucination_rate(mixed, ["evidence"]) == 1.0
        assert hallucination_rate(mixed, ["evidence X"]) == 0.0

    def test_grounded_empty_value_with_empty_evidence(self) -> None:
        # Nothing to hallucinate wins over missing evidence.
        assert grounded("", []) is True
        assert grounded(None, []) is True
        assert grounded("   ", []) is True

    def test_loaders_limit_zero_returns_empty(self, tmp_path: Path) -> None:
        cord_dir = _mini_cord_dir(tmp_path)
        sroie_dir = _mini_sroie_dir(tmp_path)
        assert fib.load_cord_samples(cord_dir, limit=0) == []
        assert fib.load_sroie_samples(sroie_dir, limit=0) == []

    def test_run_field_benchmark_limit_zero(self, tmp_path: Path) -> None:
        report = fib.run_field_benchmark(
            cord_dir=_mini_cord_dir(tmp_path),
            sroie_dir=_mini_sroie_dir(tmp_path),
            report_dir=tmp_path / "reports",
            date_str="2026-12-06",
            limit=0,
            write=False,
        )
        assert report["field_scores"]["samples"] == 0
        assert report["field_scores"]["f1"] == 0.0
        assert report["datasets"]["cord"]["sample_count"] == 0
        assert report["datasets"]["sroie"]["sample_count"] == 0
        assert report["samples"] == []

    def test_run_field_benchmark_empty_content_samples(self, tmp_path: Path) -> None:
        # End-to-end over documents with no text and no gold: the report
        # must stay well-formed (zeros, not crashes or NaN).
        report = fib.run_field_benchmark(
            cord_dir=_mini_cord_dir(tmp_path),
            sroie_dir=_mini_sroie_dir(tmp_path),
            report_dir=tmp_path / "reports",
            date_str="2026-12-06",
            write=False,
        )
        assert report["field_scores"]["samples"] == 4  # 2 cord + 2 sroie
        assert report["field_scores"]["tp"] == 0
        assert report["field_scores"]["fp"] == 0
        assert report["field_scores"]["fn"] == 0
        assert report["field_scores"]["f1"] == 0.0
        assert report["datasets"]["cord"]["sample_count"] == 2
        assert report["datasets"]["sroie"]["sample_count"] == 2
        assert len(report["samples"]) == 4
        for sample in report["samples"]:
            assert sample["pred"] == {}
            assert sample["gold"] == {}


# ---------------------------------------------------------------------------
# Unicode / Vietnamese
# ---------------------------------------------------------------------------


class TestUnicodeVietnamese:
    def test_nfd_nfc_variants_normalise_match_but_not_exact(self) -> None:
        nfd = unicodedata.normalize("NFD", "Tổng công ty")
        nfc = unicodedata.normalize("NFC", "Tổng công ty")
        assert nfd != nfc  # the two code-point sequences really differ

        result = field_scores({"vendor": nfd}, {"vendor": nfc})
        detail = result["fields"]["vendor"]
        assert detail["exact_match"] is False
        assert detail["normalized_match"] is True
        assert result["micro"]["exact_match_rate"] == 0.0
        assert result["micro"]["normalized_match_rate"] == 1.0

    def test_normalize_value_vietnamese_dong_suffixes(self) -> None:
        assert normalize_value("1.100.000 VNĐ") == normalize_value("1100000")
        assert normalize_value("1.500.000 đ") == normalize_value("1500000")
        assert normalize_value("1.100.000 VNĐ") == "1100000"

    def test_normalize_value_dates_inside_vietnamese_phrases(self) -> None:
        # Slash date embedded in a longer Vietnamese sentence.
        assert normalize_value("hóa đơn ngày 15/03/2026") == "2026-03-15"
        # Two-digit year: 00-69 -> 20xx.
        assert normalize_value("15/03/26") == "2026-03-15"
        # Out-of-range day is not a date; falls through unchanged.
        assert normalize_value("32/01/2026") == "32/01/2026"

    def test_normalize_value_non_string_numeric_types(self) -> None:
        assert normalize_value(123) == "123"
        assert normalize_value(1.5) == "1.5"
        assert normalize_value(0) == "0"

    def test_field_scores_vietnamese_field_name_and_amount(self) -> None:
        result = field_scores(
            {"tổng_tiền": "1.100.000 VNĐ"},
            {"tổng_tiền": "1100000"},
        )
        detail = result["fields"]["tổng_tiền"]
        assert detail["normalized_match"] is True
        assert detail["exact_match"] is False
        assert result["micro"]["normalized_match_rate"] == 1.0

    def test_predict_fields_vietnamese_receipt_text(self) -> None:
        text = (
            "CÔNG TY TNHH HOA SEN\n"
            "Ngày: 15/03/2026\n"
            "Tổng cộng: 1.100.000 VNĐ\n"
        )
        pred = fib.predict_fields(text, prefer_kie=False)
        assert "date" in pred
        assert "15/03/2026" in pred["date"]

    def test_values_match_company_is_case_insensitive(self) -> None:
        assert fib.values_match(
            "company", "Công ty TNHH Hoa Sen", "công ty tnhh hoa sen"
        )

    def test_grounded_vietnamese_numeric_amount(self) -> None:
        # Plain digits vs Vietnamese-grouped amount: numeric equivalence,
        # not substring.
        assert grounded("1100000", ["Tổng cộng 1.100.000 VND"]) is True
        # ...and still False when the amounts differ.
        assert grounded("1100001", ["Tổng cộng 1.100.000 VND"]) is False

    def test_grounded_date_equivalent_in_vietnamese_evidence(self) -> None:
        assert grounded("2026-03-15", ["ngày 15/03/2026"]) is True
        assert grounded("2026-03-16", ["ngày 15/03/2026"]) is False

    def test_save_report_preserves_vietnamese_content(self, tmp_path: Path) -> None:
        report = {
            "benchmark": "field-eval",
            "date": "2026-12-06",
            "generated_at": "2026-12-06T00:00:00+00:00",
            "mode": "regex",
            "offline": True,
            "datasets": {
                "sroie": {
                    "sample_count": 1,
                    "field_scores": {
                        "samples": 1,
                        "precision": 1.0,
                        "recall": 1.0,
                        "f1": 1.0,
                        "exact_match_rate": 1.0,
                        "per_field": {},
                        "tp": 1,
                        "fp": 0,
                        "fn": 0,
                    },
                }
            },
            "field_scores": {
                "samples": 1,
                "precision": 1.0,
                "recall": 1.0,
                "f1": 1.0,
                "exact_match_rate": 1.0,
                "per_field": {
                    "tổng_tiền": {
                        "precision": 1.0,
                        "recall": 1.0,
                        "f1": 1.0,
                        "tp": 1,
                        "fp": 0,
                        "fn": 0,
                    }
                },
                "tp": 1,
                "fp": 0,
                "fn": 0,
            },
            "samples": [
                {
                    "id": "vn_001",
                    "dataset": "sroie",
                    "pred": {"company": "Công ty TNHH Hoa Sen"},
                    "gold": {"company": "Công ty TNHH Hoa Sen"},
                    "tp": 1,
                    "fp": 0,
                    "fn": 0,
                    "precision": 1.0,
                    "recall": 1.0,
                    "f1": 1.0,
                }
            ],
        }
        json_path, md_path = fib.save_report(report, tmp_path, "2026-12-06")

        raw = json_path.read_text(encoding="utf-8")
        # ensure_ascii=False: Vietnamese survives as literal UTF-8, not \uXXXX.
        assert "Công ty TNHH Hoa Sen" in raw
        on_disk = json.loads(raw)
        assert on_disk["samples"][0]["gold"]["company"] == "Công ty TNHH Hoa Sen"

        md = md_path.read_text(encoding="utf-8")
        assert "tổng_tiền" in md


# ---------------------------------------------------------------------------
# Feature-flag off paths (OPENDOC_LLM_PROVIDER unset / prefer_kie toggles)
# ---------------------------------------------------------------------------


class TestFeatureFlagOffPaths:
    def test_run_benchmark_stays_offline_without_llm_provider(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The eval-benchmark path must be a no-op for LLM config: with the
        # provider flag unset the run completes and reports offline=True.
        monkeypatch.delenv("OPENDOC_LLM_PROVIDER", raising=False)

        report = fib.run_field_benchmark(
            cord_dir=_mini_cord_dir(tmp_path, with_total=True),
            sroie_dir=_mini_sroie_dir(tmp_path),
            report_dir=tmp_path / "reports",
            date_str="2026-12-06",
            prefer_kie=True,
            write=False,
        )
        assert report["offline"] is True
        assert report["mode"] == "kie"
        # The synthetic TOTAL line is recovered by the offline baseline.
        cord_sample = next(
            s for s in report["samples"] if s["dataset"] == "cord"
        )
        assert cord_sample["pred"].get("total") == "9.00"

    def test_regex_only_mode_reports_regex_mode(self, tmp_path: Path) -> None:
        report = fib.run_field_benchmark(
            cord_dir=_mini_cord_dir(tmp_path),
            sroie_dir=_mini_sroie_dir(tmp_path),
            report_dir=tmp_path / "reports",
            date_str="2026-12-06",
            prefer_kie=False,
            write=False,
        )
        assert report["mode"] == "regex"
        assert report["offline"] is True

    def test_kie_unavailable_falls_back_to_stdlib(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Simulate the product KIE path being unavailable (import failure
        # path returns None): the stdlib regex baseline still predicts.
        monkeypatch.setattr(fib, "_kie_predict", lambda _text: None)
        text = "BOOK TA SDN BHD\nDATE: 25/12/2018\nTOTAL:\n9.00\n"
        pred = fib.predict_fields(text, prefer_kie=True)
        assert pred.get("total") == "9.00"
        assert "25/12/2018" in pred.get("date", "")

    def test_kie_results_merge_over_stdlib_baseline(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # KIE wins for keys it finds; stdlib fills the gaps (address etc.).
        monkeypatch.setattr(
            fib, "_kie_predict", lambda _text: {"total": "7.00"}
        )
        text = "ACME SDN BHD\nDATE: 25/12/2018\nTOTAL:\n9.00\n"
        pred = fib.predict_fields(text, prefer_kie=True)
        assert pred["total"] == "7.00"  # KIE value overrides stdlib
        assert "25/12/2018" in pred["date"]  # stdlib gap-fill survives
        assert pred["company"] == "ACME SDN BHD"


# ---------------------------------------------------------------------------
# Error contracts (CLI/loader — this area exposes no HTTP envelope)
# ---------------------------------------------------------------------------


class TestErrorContracts:
    @pytest.mark.parametrize("loader", [fib.load_cord_samples, fib.load_sroie_samples])
    def test_loader_missing_directory_raises(
        self, loader, tmp_path: Path
    ) -> None:
        with pytest.raises(FileNotFoundError, match="dataset directory not found"):
            loader(tmp_path / "does-not-exist")

    @pytest.mark.parametrize("loader", [fib.load_cord_samples, fib.load_sroie_samples])
    def test_loader_empty_directory_raises(self, loader, tmp_path: Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(FileNotFoundError, match="no JSON ground truth"):
            loader(empty)

    def test_main_missing_dataset_exits_1_with_error_line(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = fib.main(
            [
                "--cord-dir",
                "/nonexistent-cord-dir",
                "--sroie-dir",
                "/nonexistent-sroie-dir",
                "--no-write",
            ]
        )
        assert rc == 1
        captured = capsys.readouterr()
        assert captured.err.startswith("ERROR:")
        assert "dataset directory not found" in captured.err
        # Nothing partial is written on failure.
        assert captured.out == ""

    def test_main_success_with_mini_datasets_prints_table(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        rc = fib.main(
            [
                "--cord-dir",
                str(_mini_cord_dir(tmp_path)),
                "--sroie-dir",
                str(_mini_sroie_dir(tmp_path)),
                "--regex-only",
                "--no-write",
                "--date",
                "2026-12-06",
            ]
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "overall" in out
        assert "cord" in out
        assert "sroie" in out


# ---------------------------------------------------------------------------
# Workspace isolation / authz: applicable form for an offline-only area
# ---------------------------------------------------------------------------


class TestNoHttpSurface:
    def test_app_exposes_no_eval_or_benchmark_routes(self) -> None:
        """Eval-benchmark is library + CLI only: nothing is mounted on the
        control-plane app, so there is no workspace-scoped or authz-free
        HTTP surface to misuse.  If a route is ever added here it must go
        through the existing require_authorization / error-envelope
        patterns and this guard must be updated deliberately.
        """
        import opendoc_ai.api.app as api_app

        def _walk(routes):
            for route in routes:
                path = getattr(route, "path", None)
                if path:
                    yield path
                inner = getattr(route, "original_router", None)
                if inner is not None:
                    yield from _walk(getattr(inner, "routes", []))

        paths = list(_walk(api_app.app.routes))
        offenders = sorted(
            p for p in paths if "eval" in p.lower() or "benchmark" in p.lower()
        )
        assert offenders == [], f"eval/benchmark must not be HTTP-exposed: {offenders}"
